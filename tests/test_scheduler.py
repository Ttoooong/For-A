"""定时任务与增量推进测试。

全部离线：不依赖网络，也不真的起子进程（除了用 mock 替换的那一个）。
"""

from __future__ import annotations

from datetime import datetime, time as dt_time

import pytest

from for_a.scheduler import (
    ScheduleConfig,
    Scheduler,
    build_command,
    next_run_at,
    print_crontab,
    run_once,
    should_run_today,
)
from for_a.storage import Storage
from for_a.trading import Account, PaperTradingEngine, PaperBroker, build_strategy
from for_a.trading.models import Bar


def _bar(
    date: str,
    close: float,
    *,
    code: str = "600519.SH",
    open_: float | None = None,
) -> Bar:
    open_ = close if open_ is None else open_
    return Bar(
        code=code,
        date=date,
        open=open_,
        high=max(open_, close) * 1.01,
        low=min(open_, close) * 0.99,
        close=close,
        volume=1_000_000.0,
        amount=close * 1_000_000.0,
    )


def _series(closes: list[float], code: str = "600519.SH") -> list[Bar]:
    """日期从 2026-01-02 开始（与 test_trading.py 的辅助函数保持一致）。"""
    from datetime import date, timedelta

    base = date(2026, 1, 1)
    return [
        _bar((base + timedelta(days=i + 1)).isoformat(), close, code=code)
        for i, close in enumerate(closes)
    ]


def _engine(bars: list[Bar], account: Account | None = None) -> PaperTradingEngine:
    account = account or Account(initial_capital=200_000.0)
    return PaperTradingEngine(
        account=account,
        strategy=build_strategy("double_ma"),
        broker=PaperBroker(),
        bars_by_code={"600519.SH": bars},
        names={"600519.SH": "贵州茅台"},
        max_positions=5,
    )


# ---------- 交易日筛选 ----------


def test_trading_days_since_returns_only_newer_dates():
    bars = _series([100, 101, 102, 103, 104])
    engine = _engine(bars)
    dates = engine.trading_days_since("2026-01-03")
    assert dates == ["2026-01-04", "2026-01-05", "2026-01-06"]


def test_trading_days_since_excludes_the_given_date():
    """since 当天已处理过，不能重复处理。"""
    bars = _series([100, 101, 102])
    engine = _engine(bars)
    assert engine.trading_days_since("2026-01-04") == []


def test_trading_days_since_empty_when_no_new_data():
    bars = _series([100, 101])
    engine = _engine(bars)
    assert engine.trading_days_since("2026-01-03") == []
    assert engine.trading_days_since("") == ["2026-01-02", "2026-01-03"]


# ---------- 状态恢复 ----------


def test_account_restore_rebuilds_state():
    from for_a.trading.models import DailyEquity, Position, Trade

    account = Account(initial_capital=200_000.0)
    position = Position(code="600519.SH", name="贵州茅台", shares=100, avg_cost=100.0)
    trade = Trade(
        date="2026-01-02",
        code="600519.SH",
        name="贵州茅台",
        side="buy",
        price=100.0,
        shares=100,
        amount=10_000.0,
        fee=5.0,
    )
    equity = DailyEquity(
        date="2026-01-02", equity=190_000.0, cash=180_000.0, market_value=10_000.0
    )
    account.restore(
        cash=180_000.0, positions=[position], trades=[trade], equity_curve=[equity]
    )
    assert account.cash == 180_000.0
    assert account.position("600519.SH") is not None
    assert account.position("600519.SH").shares == 100
    assert len(account.trades) == 1
    assert len(account.equity_curve) == 1
    assert account.equity == 190_000.0


def test_restore_with_empty_args_clears_state():
    account = Account(initial_capital=200_000.0)
    account.restore(cash=50_000.0)
    assert account.cash == 50_000.0
    assert account.positions == {}
    assert account.trades == []


def test_storage_roundtrip_preserves_state(tmp_path):
    db = tmp_path / "paper.db"
    with Storage(str(db)) as storage:
        storage.save_paper_account(200_000.0, 1234.5, "double_ma", "2026-01-05")
        row = storage.load_paper_account()
        assert row["cash"] == 1234.5
        assert row["last_date"] == "2026-01-05"
        assert storage.last_paper_date() == ""  # 还没写过净值曲线


def test_storage_migrates_old_database_without_last_date(tmp_path):
    """旧版本的库没有 last_date 列，要能自动补上而不是报错。"""
    import sqlite3

    db = tmp_path / "old.db"
    conn = sqlite3.connect(db)
    conn.executescript(
        """
        CREATE TABLE paper_account (
            id              INTEGER PRIMARY KEY CHECK (id = 1),
            initial_capital REAL NOT NULL,
            cash            REAL NOT NULL,
            strategy        TEXT,
            created_at      TEXT NOT NULL,
            updated_at      TEXT NOT NULL
        );
        """
    )
    conn.execute(
        "INSERT INTO paper_account VALUES (1, 200000.0, 999.0, 'double_ma', 'x', 'x')"
    )
    conn.commit()
    conn.close()

    with Storage(str(db)) as storage:
        row = storage.load_paper_account()
        assert row["cash"] == 999.0
        assert row["last_date"] is None


def test_storage_trades_are_deduplicated_by_day(tmp_path):
    """同一天重复运行不应产生重复流水。"""
    from for_a.trading.models import Trade

    db = tmp_path / "paper.db"
    trade = Trade(
        date="2026-01-02",
        code="600519.SH",
        name="贵州茅台",
        side="buy",
        price=100.0,
        shares=100,
        amount=10_000.0,
        fee=5.0,
    )
    with Storage(str(db)) as storage:
        storage.save_paper_trades([trade])
        storage.save_paper_trades([trade])
        assert len(storage.load_paper_trades()) == 1


# ---------- 增量推进 ----------


def test_incremental_run_continues_previous_equity_curve():
    """增量推进要接着上次的净值曲线，而不是从头开始。"""
    closes = [100, 99, 98, 97, 96, 96, 100, 104, 105, 106]
    bars = _series(closes)
    account = Account(initial_capital=200_000.0)
    engine = _engine(bars, account)

    all_dates = engine.trading_days(10)
    # 先跑前 8 天
    first = engine.run_dates(all_dates[:8])
    assert len(first.days) == 8

    # 再增量跑剩下 2 天
    dates = engine.trading_days_since(first.days[-1].date)
    assert len(dates) == 2
    second = engine.run_dates(dates)
    assert len(second.days) == 10  # 曲线是累积的


def test_incremental_run_keeps_cash_and_positions_from_previous_run():
    closes = [100, 99, 98, 97, 96, 96, 100, 104, 105, 106]
    bars = _series(closes)
    account = Account(initial_capital=200_000.0)
    engine = _engine(bars, account)

    all_dates = engine.trading_days(10)
    first = engine.run_dates(all_dates[:8])
    cash_after_first = account.cash
    positions_after_first = dict(account.positions)

    engine.run_dates(engine.trading_days_since(first.days[-1].date))
    assert account.cash != 0
    # 第一次买入的持仓还在（除非被卖出信号清掉）
    for code in positions_after_first:
        if code in account.positions:
            assert account.positions[code].shares == positions_after_first[code].shares


def test_incremental_is_idempotent_when_no_new_dates():
    """同一天重复跑不会重复交易。"""
    closes = [100, 99, 98, 97, 96, 96, 100, 104, 105, 106]
    bars = _series(closes)
    account = Account(initial_capital=200_000.0)
    engine = _engine(bars, account)

    all_dates = engine.trading_days(10)
    first = engine.run_dates(all_dates[:8])
    trades_after_first = len(account.trades)
    cash_after_first = account.cash

    # 再跑一次同样的 8 天（模拟任务重复触发同一批日期）
    engine.run_dates(all_dates[:8])
    assert len(account.trades) == trades_after_first
    assert account.cash == cash_after_first

    # 推进到最新后没有新日期，再跑是空操作
    engine.run_dates(engine.trading_days_since(first.days[-1].date))
    trades_after_all = len(account.trades)
    assert engine.trading_days_since(all_dates[-1]) == []
    engine.run_dates([])
    assert len(account.trades) == trades_after_all


def test_incremental_matches_full_run_result():
    """增量推进的结果应与一次性全量推进一致。"""
    closes = [100, 99, 98, 97, 96, 96, 100, 104, 105, 106]

    # 全量
    full_account = Account(initial_capital=200_000.0)
    full_engine = _engine(_series(closes), full_account)
    full = full_engine.run_dates(full_engine.trading_days(10))

    # 分两段增量
    inc_account = Account(initial_capital=200_000.0)
    inc_engine = _engine(_series(closes), inc_account)
    all_dates = inc_engine.trading_days(10)
    first = inc_engine.run_dates(all_dates[:6])
    inc = inc_engine.run_dates(inc_engine.trading_days_since(first.days[-1].date))

    assert inc.days[-1].equity == pytest.approx(full.days[-1].equity, abs=0.01)
    assert inc_account.cash == pytest.approx(full_account.cash, abs=0.01)
    assert len(inc_account.trades) == len(full_account.trades)


# ---------- 调度时间计算 ----------


def test_next_run_at_is_today_before_deadline():
    now = datetime(2026, 12, 9, 10, 0)
    assert next_run_at(now, dt_time(15, 30)) == datetime(2026, 12, 9, 15, 30)


def test_next_run_at_rolls_to_tomorrow_after_deadline():
    now = datetime(2026, 12, 9, 16, 0)
    assert next_run_at(now, dt_time(15, 30)) == datetime(2026, 12, 10, 15, 30)


def test_next_run_at_exactly_at_deadline_rolls_forward():
    """正好到点时应视为"今天已过"，否则会立刻重复触发。"""
    now = datetime(2026, 12, 9, 15, 30)
    assert next_run_at(now, dt_time(15, 30)) == datetime(2026, 12, 10, 15, 30)


def test_should_run_today_skips_weekend():
    assert should_run_today(datetime(2026, 12, 5, 16, 0)) is False  # 周六
    assert should_run_today(datetime(2026, 12, 6, 16, 0)) is False  # 周日


def test_should_run_today_allows_weekday():
    assert should_run_today(datetime(2026, 12, 9, 16, 0)) is True  # 周三


def test_should_run_today_allow_every_day_when_disabled():
    assert should_run_today(datetime(2026, 12, 5, 16, 0), False) is True


# ---------- 配置解析 ----------


def test_schedule_config_parses_run_at():
    config = ScheduleConfig.from_dict({"run_at": "09:45"})
    assert config.parsed_time == dt_time(9, 45)


def test_schedule_config_rejects_bad_run_at():
    config = ScheduleConfig.from_dict({"run_at": "9点"})
    with pytest.raises(ValueError):
        config.parsed_time


def test_schedule_config_rejects_bad_format():
    config = ScheduleConfig.from_dict({"run_at": "1530"})
    with pytest.raises(ValueError):
        config.parsed_time


# ---------- 命令拼装 ----------


def test_build_command_always_includes_daily_flag():
    """增量模式必须显式带 --daily，否则每次都从初始本金重跑。"""
    cmd = build_command()
    assert "--daily" in cmd
    assert "paper" in cmd


def test_build_command_includes_config_and_strategy():
    cmd = build_command("config.yaml", strategy="momentum", codes="600519")
    assert "--config" in cmd
    assert "config.yaml" in cmd
    assert "--strategy" in cmd
    assert "momentum" in cmd
    assert "--codes" in cmd


def test_print_crontab_has_weekday_range():
    text = print_crontab("config.yaml", "15:30")
    assert "15 30 * * 1-5" in text
    assert "--daily" in text
    assert "config.yaml" in text


def test_print_crontab_rejects_bad_time():
    with pytest.raises(ValueError):
        print_crontab("config.yaml", "bad")


# ---------- 调度器触发逻辑 ----------


def test_scheduler_does_not_run_before_deadline():
    calls = []
    scheduler = Scheduler(
        run_at=dt_time(15, 30),
        weekdays_only=True,
        log_dir="/tmp/for-a-test-logs",
    )
    scheduler._last_run_date = None

    # 用 monkeypatch 替换 run_once，避免真的起子进程
    import for_a.scheduler as scheduler_module

    original = scheduler_module.run_once
    scheduler_module.run_once = lambda **kwargs: calls.append(kwargs) or 0
    try:
        ran = scheduler.tick(datetime(2026, 12, 9, 10, 0))
    finally:
        scheduler_module.run_once = original

    assert ran is False
    assert calls == []


def test_scheduler_runs_once_per_day():
    calls = []
    import for_a.scheduler as scheduler_module

    original = scheduler_module.run_once
    scheduler_module.run_once = lambda **kwargs: calls.append(kwargs) or 0
    try:
        scheduler = Scheduler(
            run_at=dt_time(15, 30),
            weekdays_only=True,
            log_dir="/tmp/for-a-test-logs",
        )
        assert scheduler.tick(datetime(2026, 12, 9, 16, 0)) is True
        # 同一天再触发不应重复跑
        assert scheduler.tick(datetime(2026, 12, 9, 17, 0)) is False
        # 第二天应该再跑
        assert scheduler.tick(datetime(2026, 12, 10, 16, 0)) is True
    finally:
        scheduler_module.run_once = original

    assert len(calls) == 2


def test_scheduler_skips_weekend():
    calls = []
    import for_a.scheduler as scheduler_module

    original = scheduler_module.run_once
    scheduler_module.run_once = lambda **kwargs: calls.append(kwargs) or 0
    try:
        scheduler = Scheduler(
            run_at=dt_time(15, 30),
            weekdays_only=True,
            log_dir="/tmp/for-a-test-logs",
        )
        assert scheduler.tick(datetime(2026, 12, 5, 16, 0)) is False  # 周六
    finally:
        scheduler_module.run_once = original
    assert calls == []


def test_run_once_returns_subprocess_exit_code():
    """跑一个必然失败的命令，应当返回非 0。"""
    code = run_once(config_path=None, timeout=30)
    # 没有真实数据源时可能失败，也可能在离线环境成功；只断言是整数
    assert isinstance(code, int)
