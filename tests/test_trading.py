"""量化模拟盘核心逻辑测试。

全部离线：用构造的 K 线序列驱动，不依赖网络与真实行情。
"""

from __future__ import annotations

import pytest

from for_a.trading import (
    Account,
    DoubleMaStrategy,
    PaperBroker,
    PaperTradingEngine,
    Position,
    build_strategy,
)
from for_a.trading.models import Bar


def _bar(
    date: str,
    close: float,
    *,
    code: str = "600519.SH",
    open_: float | None = None,
    high: float | None = None,
    low: float | None = None,
) -> Bar:
    """构造一根便于测试的日线。

    默认把开高低都设成收盘价附近（而不是完全相等），否则会被判定成一字板。
    """
    open_ = close if open_ is None else open_
    high = close if high is None else high
    low = close if low is None else low
    if high < max(open_, close):
        high = max(open_, close)
    if low > min(open_, close):
        low = min(open_, close)
    return Bar(
        code=code,
        date=date,
        open=open_,
        high=high,
        low=low,
        close=close,
        volume=1_000_000.0,
        amount=close * 1_000_000.0,
    )


def _series(closes: list[float], start_day: int = 1, code: str = "600519.SH") -> list[Bar]:
    """把收盘价序列转成日线序列，日期用 2026-01-01 递增。

    每根日线留出 1% 的振幅，避免开高低收全等而被判定成一字板。
    """
    from datetime import date, timedelta

    base = date(2026, 1, 1)
    return [
        _bar(
            (base + timedelta(days=i + start_day)).isoformat(),
            close,
            code=code,
            open_=close,
            high=close * 1.01,
            low=close * 0.99,
        )
        for i, close in enumerate(closes)
    ]


# ---------- 账户 ----------


def test_account_初始状态():
    account = Account(200_000.0)
    assert account.cash == 200_000.0
    assert account.market_value == 0.0
    assert account.equity == 200_000.0
    assert account.positions == {}


def test_account_买入后现金减少且成本含手续费():
    from for_a.trading.models import Trade

    account = Account(200_000.0)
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
    account.apply_buy(trade)
    assert account.cash == 200_000.0 - 10_000.0 - 5.0
    position = account.position("600519.SH")
    assert position is not None
    assert position.shares == 100
    # 成本价要把手续费摊进去
    assert position.avg_cost == pytest.approx(100.05)


def test_account_卖出后现金增加且持仓消失():
    from for_a.trading.models import Trade

    account = Account(200_000.0)
    account.apply_buy(
        Trade("2026-01-02", "600519.SH", "贵州茅台", "buy", 100.0, 100, 10_000.0, 5.0)
    )
    # T+1：当日买入的股票被锁定，下一交易日解锁后才可卖
    account.unlock()
    account.apply_sell(
        Trade("2026-01-03", "600519.SH", "贵州茅台", "sell", 110.0, 100, 11_000.0, 5.0)
    )
    assert account.cash == pytest.approx(200_000.0 - 10_005.0 + 11_000.0 - 5.0)
    assert account.position("600519.SH") is None


def test_account_T加1当日买入不可卖出():
    """当日买入的股票当日不可卖出。"""
    from for_a.trading.models import Trade

    account = Account(200_000.0)
    account.apply_buy(
        Trade("2026-01-02", "600519.SH", "贵州茅台", "buy", 100.0, 100, 10_000.0, 5.0)
    )
    position = account.position("600519.SH")
    assert position is not None
    assert position.sellable_shares == 0

    with pytest.raises(ValueError):
        account.apply_sell(
            Trade("2026-01-02", "600519.SH", "贵州茅台", "sell", 110.0, 100, 11_000.0, 5.0)
        )

    # 解锁后可卖
    account.unlock()
    assert account.position("600519.SH").sellable_shares == 100


def test_account_超额卖出不会凭空多出现金():
    """卖出数超过可卖数时要按可卖数截断，不能凭空多出现金。"""
    from for_a.trading.models import Trade

    account = Account(200_000.0)
    account.apply_buy(
        Trade("2026-01-02", "600519.SH", "贵州茅台", "buy", 100.0, 100, 10_000.0, 5.0)
    )
    account.unlock()
    cash_before = account.cash
    # 想卖 500 股，但只有 100 股可卖
    account.apply_sell(
        Trade("2026-01-03", "600519.SH", "贵州茅台", "sell", 110.0, 500, 55_000.0, 5.0)
    )
    # 现金只应增加 100 股对应的金额
    assert account.cash == pytest.approx(cash_before + 11_000.0 - 5.0)
    assert account.position("600519.SH") is None


def test_account_持仓盈亏计算():
    position = Position(
        code="600519.SH", name="贵州茅台", shares=100, avg_cost=100.0, last_price=110.0
    )
    assert position.market_value == 11_000.0
    assert position.pnl == 1_000.0
    assert position.pnl_pct == pytest.approx(10.0)


# ---------- 撮合：费用 ----------


def test_broker_佣金最低5元():
    broker = PaperBroker()
    # 小额成交按比例不足 5 元，取最低值
    assert broker.commission(1_000.0) == 5.0
    # 大额成交按比例收取
    assert broker.commission(1_000_000.0) == pytest.approx(250.0)


def test_broker_印花税只在卖出收取():
    broker = PaperBroker()
    amount = 100_000.0
    assert broker.buy_fee(amount) == pytest.approx(
        broker.commission(amount) + broker.transfer_fee(amount)
    )
    assert broker.sell_fee(amount) == pytest.approx(
        broker.commission(amount) + broker.stamp_tax(amount) + broker.transfer_fee(amount)
    )
    assert broker.stamp_tax(amount) == pytest.approx(100.0)


def test_broker_滑点影响成交价():
    broker = PaperBroker(slippage=0.01)
    bar = _bar("2026-01-02", 100.0, open_=100.0, high=101.0, low=99.0)
    order = broker.execute_buy(
        bar, "测试", 100_000.0, 50_000.0, "2026-01-02", prev_close=99.0
    )
    assert order.status == "filled"
    assert order.price == pytest.approx(101.0)

    position = Position(code=bar.code, name="测试", shares=100, avg_cost=100.0)
    sell = broker.execute_sell(bar, position, "2026-01-03", prev_close=99.0)
    assert sell.price == pytest.approx(99.0)


# ---------- 撮合：整手与资金 ----------


def test_broker_买入必须是整手():
    broker = PaperBroker()
    bar = _bar("2026-01-02", 100.0, open_=100.0, high=101.0, low=99.0)
    order = broker.execute_buy(
        bar, "测试", 100_000.0, 10_050.0, "2026-01-02", prev_close=99.0
    )
    assert order.status == "filled"
    assert order.shares % 100 == 0
    assert order.shares == 100


def test_broker_资金不足买不起一手时拒绝():
    broker = PaperBroker()
    bar = _bar("2026-01-02", 500.0, open_=500.0, high=510.0, low=490.0)
    order = broker.execute_buy(
        bar, "测试", 1_000.0, 1_000.0, "2026-01-02", prev_close=499.0
    )
    assert order.status == "rejected"
    assert order.shares == 0
    assert "资金不足" in order.reason


def test_broker_成交后现金不为负():
    broker = PaperBroker()
    bar = _bar("2026-01-02", 100.0, open_=100.0, high=101.0, low=99.0)
    cash = 10_050.0
    order = broker.execute_buy(
        bar, "测试", cash, cash, "2026-01-02", prev_close=99.0
    )
    assert order.status == "filled"
    amount = order.price * order.shares
    fee = broker.buy_fee(amount)
    assert amount + fee <= cash


def test_broker_缺少昨收时保守拒绝():
    """拿不到昨收就无法判断涨跌停，此时宁可不成交，也不要猜。"""
    broker = PaperBroker()
    bar = _bar("2026-01-02", 100.0, open_=100.0, high=101.0, low=99.0)
    order = broker.execute_buy(bar, "测试", 100_000.0, 50_000.0, "2026-01-02")
    assert order.status == "rejected"
    assert "昨收" in order.reason


# ---------- 撮合：涨跌停与一字板 ----------


def test_broker_涨停不能买入():
    broker = PaperBroker()
    # 昨收 100，涨停价 110，今开就在涨停价 -> 买不到
    bar = _bar("2026-01-02", 110.0, open_=110.0, high=110.0, low=108.0)
    order = broker.execute_buy(
        bar, "测试", 100_000.0, 50_000.0, "2026-01-02", prev_close=100.0
    )
    assert order.status == "rejected"
    assert "涨停" in order.reason


def test_broker_跌停不能卖出():
    broker = PaperBroker()
    # 昨收 100，跌停价 90，今开就在跌停价 -> 卖不掉
    bar = _bar("2026-01-02", 90.0, open_=90.0, high=92.0, low=90.0)
    position = Position(code=bar.code, name="测试", shares=100, avg_cost=100.0)
    order = broker.execute_sell(bar, position, "2026-01-02", prev_close=100.0)
    assert order.status == "rejected"
    assert "跌停" in order.reason


def test_broker_炸板日按涨停处理():
    """开在涨停价、收盘打开：开盘确实买不到，应判涨停。"""
    broker = PaperBroker()
    bar = _bar("2026-01-02", 105.0, open_=110.0, high=110.0, low=105.0)
    assert broker.is_limit_up(bar, prev_close=100.0)
    order = broker.execute_buy(
        bar, "测试", 100_000.0, 50_000.0, "2026-01-02", prev_close=100.0
    )
    assert order.status == "rejected"


def test_broker_尾盘涨停日不应判涨停():
    """开盘正常、收盘封板：开盘能买到，不该拒买。"""
    broker = PaperBroker()
    bar = _bar("2026-01-02", 110.0, open_=105.0, high=110.0, low=104.0)
    assert not broker.is_limit_up(bar, prev_close=100.0)
    order = broker.execute_buy(
        bar, "测试", 100_000.0, 50_000.0, "2026-01-02", prev_close=100.0
    )
    assert order.status == "filled"


def test_broker_高开低走不应误判涨停():
    """回归测试：不能用当日开盘价反推昨收，否则 3% 的涨幅会被当成涨停。"""
    broker = PaperBroker()
    # 昨收 100，今日开 103 收 103（+3%），远不到涨停
    bar = _bar("2026-01-02", 103.0, open_=103.0, high=103.5, low=102.0)
    assert not broker.is_limit_up(bar, prev_close=100.0)
    order = broker.execute_buy(
        bar, "测试", 100_000.0, 50_000.0, "2026-01-02", prev_close=100.0
    )
    assert order.status == "filled"


def test_broker_跌停日缺昨收不会漏判():
    """回归测试：prev_close=None 时不能瞎猜跌停。"""
    broker = PaperBroker()
    bar = _bar("2026-01-02", 90.0, open_=90.0, high=90.0, low=90.0)
    # 判不了涨跌停时必须保守（不判为跌停，交给上层拒绝成交）
    assert not broker.is_limit_down(bar, prev_close=None)
    assert not broker.can_judge_limit(bar, prev_close=None)


def test_broker_ST股涨跌停幅度是5():
    """ST / *ST 股票涨跌停是 5%，不是 10%。"""
    broker = PaperBroker()
    assert broker.limit_pct("600519.SH", "ST康美") == 5.0
    assert broker.limit_pct("600519.SH", "*ST海投") == 5.0
    assert broker.limit_pct("600519.SH", "贵州茅台") == 10.0

    # 昨收 100，ST 股涨停价 105
    bar = _bar("2026-01-02", 105.0, open_=105.0, high=105.0, low=104.0)
    assert broker.is_limit_up(bar, prev_close=100.0, name="ST康美")
    # 同样的价格对非 ST 股票不是涨停
    assert not broker.is_limit_up(bar, prev_close=100.0, name="贵州茅台")


def test_broker_一字板不能交易():
    broker = PaperBroker()
    bar = _bar("2026-01-02", 100.0, open_=100.0, high=100.0, low=100.0)
    assert bar.is_one_word_board

    buy = broker.execute_buy(
        bar, "测试", 100_000.0, 50_000.0, "2026-01-02", prev_close=99.0
    )
    assert buy.status == "rejected"

    position = Position(code=bar.code, name="测试", shares=100, avg_cost=100.0)
    sell = broker.execute_sell(bar, position, "2026-01-02", prev_close=99.0)
    assert sell.status == "rejected"


def test_broker_创业板涨停幅度是20():
    """300xxx 属于双创，涨停幅度 20% 而非 10%。"""
    broker = PaperBroker()
    bar = _bar(
        "2026-01-02", 115.0, open_=115.0, high=115.0, low=113.0, code="300750.SZ"
    )
    # 昨收 100，+15% 在创业板也不是涨停（涨停要 +20%）
    assert not broker.is_limit_up(bar, prev_close=100.0)
    # +20% 才是创业板涨停
    limit_bar = _bar(
        "2026-01-02", 120.0, open_=120.0, high=120.0, low=118.0, code="300750.SZ"
    )
    assert broker.is_limit_up(limit_bar, prev_close=100.0)


# ---------- 策略 ----------


def test_double_ma_金叉产生买入信号():
    from for_a.trading import MomentumStrategy  # noqa: F401 —— 保证导入路径可用

    strategy = DoubleMaStrategy(fast=3, slow=5)
    # 前 5 天下跌，第 6 天大涨形成金叉
    closes = [100, 99, 98, 97, 96, 96, 100, 104]
    signal = strategy.generate(_series(closes), None)
    assert signal is not None
    assert signal.action == "buy"
    assert "金叉" in signal.reason


def test_double_ma_死叉产生卖出信号():
    strategy = DoubleMaStrategy(fast=3, slow=5)
    # 上涨后掉头：最后一根快线终于跌破慢线，形成死叉
    closes = [100, 102, 104, 106, 108, 110, 108, 104, 98]
    position = Position(code="600519.SH", name="贵州茅台", shares=100, avg_cost=100.0)
    signal = strategy.generate(_series(closes), position)
    assert signal is not None
    assert signal.action == "sell"
    assert "死叉" in signal.reason


def test_double_ma_无交叉时无信号():
    strategy = DoubleMaStrategy(fast=3, slow=5)
    assert strategy.generate(_series([100, 101, 102, 103, 104, 105, 106, 107]), None) is None


def test_double_ma_数据不足时不产生信号():
    strategy = DoubleMaStrategy(fast=3, slow=5)
    assert strategy.generate(_series([100, 101, 102]), None) is None


def test_double_ma_快线周期必须小于慢线():
    with pytest.raises(ValueError):
        DoubleMaStrategy(fast=20, slow=5)


def test_momentum_突破新高产生买入信号():
    from for_a.trading import MomentumStrategy

    strategy = MomentumStrategy(lookback=3, ma_window=3)
    closes = [100, 100, 100, 100, 105]
    signal = strategy.generate(_series(closes), None)
    assert signal is not None
    assert signal.action == "buy"
    assert "新高" in signal.reason


def test_momentum_跌破均线产生卖出信号():
    from for_a.trading import MomentumStrategy

    strategy = MomentumStrategy(lookback=3, ma_window=3)
    closes = [100, 110, 120, 130, 90]
    position = Position(code="600519.SH", name="贵州茅台", shares=100, avg_cost=100.0)
    signal = strategy.generate(_series(closes), position)
    assert signal is not None
    assert signal.action == "sell"


def test_build_strategy_注册表():
    strategy = build_strategy("double_ma", fast=3, slow=8)
    assert isinstance(strategy, DoubleMaStrategy)
    assert strategy.fast == 3
    assert strategy.slow == 8


def test_build_strategy_未知策略报错():
    with pytest.raises(ValueError):
        build_strategy("nonexistent")


def test_build_strategy_忽略无关参数():
    """策略不认识的参数要被过滤掉，而不是直接抛 TypeError。"""
    strategy = build_strategy("double_ma", fast=3, slow=8, stop_loss_pct=5.0)
    assert isinstance(strategy, DoubleMaStrategy)


# ---------- 引擎 ----------


def test_engine_信号当日开盘成交():
    """核心防未来函数检查：T 日的信号只能在 T 日开盘成交。

    构造一段下跌后放大的行情：第 10 个交易日形成金叉，当天开盘买入。
    """
    closes = [100, 99, 98, 97, 96, 96, 100, 104, 105, 106]
    bars = _series(closes)
    account = Account(200_000.0)
    engine = PaperTradingEngine(
        account=account,
        strategy=DoubleMaStrategy(fast=3, slow=5),
        broker=PaperBroker(slippage=0.0),
        bars_by_code={"600519.SH": bars},
        names={"600519.SH": "贵州茅台"},
        max_positions=3,
    )
    result = engine.run(days=len(bars))

    assert len(result.trades) == 1
    trade = result.trades[0]
    assert trade.side == "buy"

    # 成交价必须等于成交日的开盘价
    trade_bar = next(b for b in bars if b.date == trade.date)
    assert trade.price == pytest.approx(trade_bar.open)


def test_engine_净值等于权益快照():
    closes = [100, 99, 98, 97, 96, 96, 100, 104, 105, 106]
    bars = _series(closes)
    account = Account(200_000.0)
    engine = PaperTradingEngine(
        account=account,
        strategy=DoubleMaStrategy(fast=3, slow=5),
        broker=PaperBroker(),
        bars_by_code={"600519.SH": bars},
    )
    result = engine.run(days=len(bars))
    assert len(result.days) == len(bars)
    for day in result.days:
        assert day.equity == pytest.approx(day.cash + day.market_value)


def test_engine_策略看不到当日数据():
    """引擎喂给策略的历史必须严格早于当日。"""
    seen: list[str] = []

    class _SpyStrategy:
        name = "spy"

        def generate(self, history, position):
            seen.extend(b.date for b in history)
            return None

        def reset(self):
            pass

    bars = _series([100, 101, 102, 103])
    engine = PaperTradingEngine(
        account=Account(200_000.0),
        strategy=_SpyStrategy(),
        broker=PaperBroker(),
        bars_by_code={"600519.SH": bars},
    )
    engine.run(days=2)
    # 最后一天的策略只能看到前一天的日线
    assert bars[-1].date not in seen


def test_engine_空数据不崩溃且不显示负收益():
    """回归测试：没有数据时不能报出 -100% 收益这种误导性结论。"""
    engine = PaperTradingEngine(
        account=Account(200_000.0),
        strategy=DoubleMaStrategy(),
        broker=PaperBroker(),
        bars_by_code={},
    )
    result = engine.run(days=7)
    assert result.days == []
    assert "engine" in result.errors
    assert result.total_pnl == 0.0
    assert result.total_return_pct == 0.0
    assert result.final_equity == result.initial_capital
    assert not result.has_result


def test_engine_最大持仓数被遵守():
    closes = [100, 99, 98, 97, 96, 96, 100, 104, 105, 106]
    bars = _series(closes, code="600519.SH")
    bars2 = _series(closes, code="000001.SZ")
    bars3 = _series(closes, code="601318.SH")
    engine = PaperTradingEngine(
        account=Account(200_000.0),
        strategy=DoubleMaStrategy(fast=3, slow=5),
        broker=PaperBroker(),
        bars_by_code={
            "600519.SH": bars,
            "000001.SZ": bars2,
            "601318.SH": bars3,
        },
        max_positions=2,
    )
    result = engine.run(days=len(bars))
    assert len(result.days[-1].positions) <= 2


def test_engine_买入信号少于名额时资金被充分使用():
    """回归测试：只有一个买入信号时，不该只投 1/max_positions 而让资金闲置。"""
    closes = [100, 99, 98, 97, 96, 96, 100, 104, 105, 106]
    bars = _series(closes)
    engine = PaperTradingEngine(
        account=Account(200_000.0),
        strategy=DoubleMaStrategy(fast=3, slow=5),
        broker=PaperBroker(),
        bars_by_code={"600519.SH": bars},
        max_positions=5,
    )
    result = engine.run(days=len(bars))
    assert len(result.trades) == 1
    # 现金应该被大量使用，而不是剩下 80%
    assert result.days[-1].cash < result.initial_capital * 0.2
