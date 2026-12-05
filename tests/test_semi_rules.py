"""半导体产业规则引擎的离线测试（不触网）。

用 ``tmp_path`` 下的临时 SQLite 库，灌入种子数据与少量合成观测值，
验证规则注册表、工具函数以及各条产业规则的触发/不触发逻辑。
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from for_a.models import Alert
from for_a.semi.models import Observation, SourceStatus
from for_a.semi.rules import SEMI_RULE_NAMES, build_semi_rule
from for_a.semi.rules.base import (
    SemiRuleContext,
    make_semi_alert,
    percentile_rank,
    streak_direction,
)
from for_a.semi.seed import seed
from for_a.semi.storage import SemiStorage

NOW = datetime(2026, 12, 5, 10, 0, 0)

EXPECTED_RULE_NAMES = [
    "semi_price_trend",
    "semi_price_spike",
    "semi_valuation_extreme",
    "semi_profit_deterioration",
    "semi_capital_outflow",
    "semi_source_failure",
]


# ---------------------------------------------------------------- helpers


def _make_storage(tmp_path) -> SemiStorage:
    """创建临时 SQLite 库并灌入种子指标/公司数据（不含观测值）。"""
    path = str(tmp_path / "semi_rules_test.db")
    storage = SemiStorage(path)
    seed(storage)
    return storage


def _ctx(storage: SemiStorage, **kwargs) -> SemiRuleContext:
    return SemiRuleContext(storage=storage, now=NOW, **kwargs)


def _observations(
    code: str, values: list[float], unit: str = "USD", start: str = "2026-01-01"
) -> list[Observation]:
    """按递增日期构造一组实际值观测。"""
    base = datetime.strptime(start, "%Y-%m-%d")
    return [
        Observation(
            indicator_code=code,
            period=(base + timedelta(days=i)).strftime("%Y-%m-%d"),
            period_type="actual",
            value_num=v,
            unit=unit,
            raw_text="raw",
            source_name="test",
            retrieved_at=NOW,
        )
        for i, v in enumerate(values)
    ]


# ---------------------------------------------------------------- streak_direction


def test_streak_direction_ascending():
    assert streak_direction([1, 2, 3, 4]) == (4, "up")


def test_streak_direction_descending():
    assert streak_direction([4, 3, 2, 1]) == (4, "down")


def test_streak_direction_flat():
    assert streak_direction([2, 2, 2]) == (0, "flat")


def test_streak_direction_mixed_breaks_streak():
    # 末尾两期上涨，但前一对下跌 → 只计末尾连续 2 期 up
    assert streak_direction([1, 3, 2, 4]) == (2, "up")


def test_streak_direction_empty():
    assert streak_direction([]) == (0, "flat")


def test_streak_direction_single():
    assert streak_direction([5]) == (0, "flat")


# ---------------------------------------------------------------- percentile_rank


def test_percentile_rank_insufficient_samples_returns_none():
    """样本不足 20 个时返回 None。"""
    assert percentile_rank([1, 2, 3], 2) is None


def test_percentile_rank_above_all_is_100():
    """target 高于所有值 → 100。"""
    values = list(range(20))
    assert percentile_rank(values, 100) == 100.0


def test_percentile_rank_below_all_is_zero():
    """target 低于所有值 → 0。"""
    values = list(range(20))
    assert percentile_rank(values, -1) == 0.0


def test_percentile_rank_max_value():
    """target 恰为最大值 → (below + equal*0.5)/n*100 = 97.5。"""
    values = list(range(20))  # 0..19
    assert percentile_rank(values, 19) == 97.5


# ---------------------------------------------------------------- registry


def test_semi_rule_names_contains_six_expected():
    assert set(SEMI_RULE_NAMES) == set(EXPECTED_RULE_NAMES)
    assert len(SEMI_RULE_NAMES) == 6


@pytest.mark.parametrize("name", EXPECTED_RULE_NAMES)
def test_build_semi_rule_returns_rule(name):
    rule = build_semi_rule(name)
    assert rule.name == name
    assert hasattr(rule, "evaluate")


def test_build_unknown_rule_raises_keyerror():
    with pytest.raises(KeyError):
        build_semi_rule("nonexistent_rule")


# ---------------------------------------------------------------- make_semi_alert


def test_make_semi_alert_fields():
    alert = make_semi_alert(
        rule="semi_price_trend",
        code="price.dram.ddr5_16gb_spot",
        name="DDR5 16Gb 现货均价",
        message="测试消息",
        level="warning",
        payload={"streak": 3},
        now=NOW,
    )
    assert isinstance(alert, Alert)
    assert alert.rule == "semi_price_trend"
    assert alert.code == "price.dram.ddr5_16gb_spot"
    assert alert.name == "DDR5 16Gb 现货均价"
    assert alert.message == "测试消息"
    assert alert.level == "warning"
    assert alert.quote_time == NOW
    assert alert.payload == {"streak": 3}


def test_make_semi_alert_defaults():
    alert = make_semi_alert(rule="x", code="c", name="n", message="m")
    assert alert.level == "info"
    assert alert.payload == {}
    assert alert.quote_time is None


# ---------------------------------------------------------------- semi_price_trend


def test_price_trend_fires_on_consecutive_up(tmp_path):
    storage = _make_storage(tmp_path)
    # 4 期连续上涨，累计 15%（远超 streak=3、threshold=2% 门槛）
    storage.save_observations(
        _observations("price.dram.ddr5_16gb_spot", [10.0, 10.5, 11.0, 11.5])
    )
    ctx = _ctx(storage)
    rule = build_semi_rule("semi_price_trend")
    alerts = rule.evaluate(ctx)

    assert len(alerts) == 1
    a = alerts[0]
    assert a.rule == "semi_price_trend"
    assert a.code == "price.dram.ddr5_16gb_spot"
    assert a.level == "warning"
    assert "连续上涨" in a.message
    assert a.payload["direction"] == "up"
    assert a.payload["streak"] >= 3


def test_price_trend_insufficient_data_returns_empty(tmp_path):
    storage = _make_storage(tmp_path)
    # 仅 2 期，低于 streak=3 门槛
    storage.save_observations(
        _observations("price.dram.ddr5_16gb_spot", [10.0, 20.0])
    )
    ctx = _ctx(storage)
    rule = build_semi_rule("semi_price_trend")
    assert rule.evaluate(ctx) == []


# ---------------------------------------------------------------- semi_price_spike


def test_price_spike_fires_on_large_change(tmp_path):
    storage = _make_storage(tmp_path)
    # 10 → 12 = 20%（超过 8% 阈值）
    storage.save_observations(
        _observations("price.dram.ddr5_16gb_spot", [10.0, 12.0])
    )
    ctx = _ctx(storage)
    rule = build_semi_rule("semi_price_spike")
    alerts = rule.evaluate(ctx)

    assert len(alerts) == 1
    a = alerts[0]
    assert a.rule == "semi_price_spike"
    assert a.code == "price.dram.ddr5_16gb_spot"
    assert a.level == "critical"
    assert "单期变动" in a.message


def test_price_spike_no_fire_on_small_change(tmp_path):
    storage = _make_storage(tmp_path)
    # 10 → 10.5 = 5%（低于 8% 阈值）
    storage.save_observations(
        _observations("price.dram.ddr5_16gb_spot", [10.0, 10.5])
    )
    ctx = _ctx(storage)
    rule = build_semi_rule("semi_price_spike")
    assert rule.evaluate(ctx) == []


# ---------------------------------------------------------------- semi_valuation_extreme


def test_valuation_extreme_fires_on_high_percentile(tmp_path):
    storage = _make_storage(tmp_path)
    # 20 期估值序列，末值 19（历史最高），分位 97.5 ≥ 90
    values = [float(i) for i in range(20)]
    storage.save_observations(
        _observations("sector.semi.pe_ttm", values, unit="倍")
    )
    ctx = _ctx(storage)
    rule = build_semi_rule("semi_valuation_extreme")
    alerts = rule.evaluate(ctx)

    assert len(alerts) == 1
    a = alerts[0]
    assert a.rule == "semi_valuation_extreme"
    assert a.code == "sector.semi.pe_ttm"
    assert a.level == "warning"
    assert a.payload["percentile_side"] == "high"
    assert a.payload["percentile"] >= 90.0


def test_valuation_extreme_no_fire_on_middle_value(tmp_path):
    storage = _make_storage(tmp_path)
    # 末值 9.5 处于中位（~50 分位），不在极端区间
    values = [float(i) for i in range(19)] + [9.5]
    storage.save_observations(
        _observations("sector.semi.pe_ttm", values, unit="倍")
    )
    ctx = _ctx(storage)
    rule = build_semi_rule("semi_valuation_extreme")
    assert rule.evaluate(ctx) == []


# ---------------------------------------------------------------- semi_capital_outflow


def test_capital_outflow_fires_on_large_outflow(tmp_path):
    storage = _make_storage(tmp_path)
    # 净流出 -60 亿，低于阈值 -50
    storage.save_observations(
        _observations("sector.semi.capital_flow", [-60.0], unit="亿元")
    )
    ctx = _ctx(storage)
    rule = build_semi_rule("semi_capital_outflow")
    alerts = rule.evaluate(ctx)

    assert len(alerts) == 1
    a = alerts[0]
    assert a.rule == "semi_capital_outflow"
    assert a.code == "sector.semi.capital_flow"
    assert a.level == "warning"
    assert a.payload["latest"] == -60.0


def test_capital_outflow_no_fire_on_small_outflow(tmp_path):
    storage = _make_storage(tmp_path)
    # -30 亿未超过 -50 阈值
    storage.save_observations(
        _observations("sector.semi.capital_flow", [-30.0], unit="亿元")
    )
    ctx = _ctx(storage)
    rule = build_semi_rule("semi_capital_outflow")
    assert rule.evaluate(ctx) == []


# ---------------------------------------------------------------- semi_source_failure


def test_source_failure_fires_on_consecutive_failures(tmp_path):
    storage = _make_storage(tmp_path)
    storage.save_source_status(
        SourceStatus(
            source_name="trendforce_spot",
            last_error="connection timeout",
            consecutive_failures=5,
        )
    )
    ctx = _ctx(storage)
    rule = build_semi_rule("semi_source_failure")
    alerts = rule.evaluate(ctx)

    assert len(alerts) == 1
    a = alerts[0]
    assert a.rule == "semi_source_failure"
    assert a.code == "trendforce_spot"
    assert a.level == "warning"
    assert "连续失败" in a.message


def test_source_failure_no_fire_below_threshold(tmp_path):
    storage = _make_storage(tmp_path)
    storage.save_source_status(
        SourceStatus(
            source_name="trendforce_spot",
            last_error="connection timeout",
            consecutive_failures=1,
        )
    )
    ctx = _ctx(storage)
    rule = build_semi_rule("semi_source_failure")
    assert rule.evaluate(ctx) == []


# ---------------------------------------------------------------- semi_profit_deterioration


def test_profit_deterioration_fires_on_margin_decline(tmp_path):
    storage = _make_storage(tmp_path)
    # 毛利率 40 → 30，恶化 10 个百分点（≥ THRESHOLD_PCT=5）
    storage.save_observations(
        _observations("sector.semi.gross_margin", [40.0, 30.0], unit="%")
    )
    ctx = _ctx(storage)
    rule = build_semi_rule("semi_profit_deterioration")
    alerts = rule.evaluate(ctx)

    assert len(alerts) == 1
    a = alerts[0]
    assert a.rule == "semi_profit_deterioration"
    assert a.code == "sector.semi.gross_margin"
    assert a.level == "warning"
