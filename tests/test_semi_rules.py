"""半导体规则引擎测试。"""
from __future__ import annotations

from datetime import datetime

import pytest

from for_a.models import Alert
from for_a.semi.models import (
    Observation,
    PERIOD_ACTUAL,
    Price,
    SourceStatus,
    TIER_PROXY,
)
from for_a.semi.rules import SEMI_RULE_NAMES, build_semi_rule, build_semi_rules
from for_a.semi.rules.base import (
    SemiRuleContext,
    make_semi_alert,
    percentile_rank,
    streak_direction,
)
from for_a.semi.rules.price import SemiPriceSpikeRule, SemiPriceTrendRule
from for_a.semi.rules.sector import (
    SemiCapitalOutflowRule,
    SemiProfitDeteriorationRule,
    SemiSourceFailureRule,
    SemiValuationExtremeRule,
)
from for_a.semi.storage import SemiStorage


# ---- 辅助函数 ----

def _ctx(storage=None):
    return SemiRuleContext(storage=storage or SemiStorage(":memory:"), now=datetime.now())


def _obs(indicator_code, period, value, unit="%", source="test", tier=TIER_PROXY):
    return Observation(
        indicator_code=indicator_code,
        period=period,
        period_type=PERIOD_ACTUAL,
        value=value,
        unit=unit,
        source=source,
        tier=tier,
    )


def _price(variety, price, quoted_at, change_pct=None, unit="USD"):
    return Price(
        variety=variety,
        price=price,
        unit=unit,
        change_pct=change_pct,
        source="test",
        quoted_at=quoted_at,
    )


def _periods(n, start_year=2022):
    """生成 n 个递增的月度周期字符串。"""
    periods = []
    year, month = start_year, 1
    for _ in range(n):
        periods.append(f"{year}-{month:02d}")
        month += 1
        if month > 12:
            month = 1
            year += 1
    return periods


# ---- make_semi_alert ----

def test_make_semi_alert():
    alert = make_semi_alert("test_rule", "测试消息", "warning", {"key": "value"})
    assert isinstance(alert, Alert)
    assert alert.rule == "test_rule"
    assert alert.code == "SEMI"
    assert alert.name == "半导体"
    assert alert.message == "测试消息"
    assert alert.level == "warning"
    assert alert.payload == {"key": "value"}
    assert alert.quote_time is None


# ---- streak_direction ----

def test_streak_direction_up():
    assert streak_direction([1, 2, 3, 4]) == "up"


def test_streak_direction_down():
    assert streak_direction([4, 3, 2, 1]) == "down"


def test_streak_direction_none():
    assert streak_direction([1, 3, 2, 4]) is None


def test_streak_direction_less_than_3():
    assert streak_direction([1, 2]) is None
    assert streak_direction([1]) is None
    assert streak_direction([]) is None


# ---- percentile_rank ----

def test_percentile_rank_sufficient():
    history = list(range(20))
    result = percentile_rank(10, history)
    assert result is not None
    assert isinstance(result, float)
    assert 0 <= result <= 100
    assert result == 50.0


def test_percentile_rank_insufficient():
    history = list(range(19))
    assert percentile_rank(10, history) is None


# ---- build_semi_rules ----

def test_build_semi_rules_count():
    rules = build_semi_rules()
    assert len(rules) == 6


def test_build_semi_rule_each_name():
    for name in SEMI_RULE_NAMES:
        rule = build_semi_rule(name)
        assert rule is not None
        assert hasattr(rule, "evaluate")


def test_build_semi_rule_unknown_name():
    with pytest.raises(KeyError):
        build_semi_rule("nonexistent_rule")


# ---- SemiPriceTrendRule ----

def test_price_trend_rule_monotonic_up():
    storage = SemiStorage(":memory:")
    storage.save_prices([
        _price("DDR5-8Gb", 1.0, "2024-01-01"),
        _price("DDR5-8Gb", 2.0, "2024-01-02"),
        _price("DDR5-8Gb", 3.0, "2024-01-03"),
        _price("DDR5-8Gb", 4.0, "2024-01-04"),
    ])
    rule = SemiPriceTrendRule()
    alerts = rule.evaluate(_ctx(storage))
    assert len(alerts) == 1
    assert alerts[0].code == "SEMI"
    assert "DDR5-8Gb" in alerts[0].message
    assert "上涨" in alerts[0].message
    storage.close()


def test_price_trend_rule_monotonic_down():
    storage = SemiStorage(":memory:")
    storage.save_prices([
        _price("DDR5-8Gb", 4.0, "2024-01-01"),
        _price("DDR5-8Gb", 3.0, "2024-01-02"),
        _price("DDR5-8Gb", 2.0, "2024-01-03"),
        _price("DDR5-8Gb", 1.0, "2024-01-04"),
    ])
    rule = SemiPriceTrendRule()
    alerts = rule.evaluate(_ctx(storage))
    assert len(alerts) == 1
    assert "下跌" in alerts[0].message
    storage.close()


def test_price_trend_rule_random():
    storage = SemiStorage(":memory:")
    storage.save_prices([
        _price("DDR5-8Gb", 1.0, "2024-01-01"),
        _price("DDR5-8Gb", 3.0, "2024-01-02"),
        _price("DDR5-8Gb", 2.0, "2024-01-03"),
        _price("DDR5-8Gb", 4.0, "2024-01-04"),
    ])
    rule = SemiPriceTrendRule()
    alerts = rule.evaluate(_ctx(storage))
    assert alerts == []
    storage.close()


def test_price_trend_rule_empty():
    storage = SemiStorage(":memory:")
    rule = SemiPriceTrendRule()
    alerts = rule.evaluate(_ctx(storage))
    assert alerts == []
    storage.close()


# ---- SemiPriceSpikeRule ----

def test_price_spike_rule_large_change():
    storage = SemiStorage(":memory:")
    storage.save_prices([
        _price("DDR5-8Gb", 3.5, "2024-01-01", change_pct=15.0),
    ])
    rule = SemiPriceSpikeRule()
    alerts = rule.evaluate(_ctx(storage))
    assert len(alerts) == 1
    assert "DDR5-8Gb" in alerts[0].message
    assert alerts[0].level == "warning"
    storage.close()


def test_price_spike_rule_small_change():
    storage = SemiStorage(":memory:")
    storage.save_prices([
        _price("DDR5-8Gb", 3.5, "2024-01-01", change_pct=5.0),
    ])
    rule = SemiPriceSpikeRule()
    alerts = rule.evaluate(_ctx(storage))
    assert alerts == []
    storage.close()


def test_price_spike_rule_empty():
    storage = SemiStorage(":memory:")
    rule = SemiPriceSpikeRule()
    alerts = rule.evaluate(_ctx(storage))
    assert alerts == []
    storage.close()


# ---- SemiValuationExtremeRule ----

def test_valuation_extreme_high():
    storage = SemiStorage(":memory:")
    history_periods = _periods(20)
    for p in history_periods:
        storage.save_observations([_obs("sector_pe", p, 30.0, unit="")])
    storage.save_observations([_obs("sector_pe", "2024-06", 100.0, unit="")])
    rule = SemiValuationExtremeRule()
    alerts = rule.evaluate(_ctx(storage))
    assert len(alerts) == 1
    assert "偏高" in alerts[0].message
    storage.close()


def test_valuation_extreme_low():
    storage = SemiStorage(":memory:")
    history_periods = _periods(20)
    for p in history_periods:
        storage.save_observations([_obs("sector_pe", p, 50.0, unit="")])
    storage.save_observations([_obs("sector_pe", "2024-06", 5.0, unit="")])
    rule = SemiValuationExtremeRule()
    alerts = rule.evaluate(_ctx(storage))
    assert len(alerts) == 1
    assert "偏低" in alerts[0].message
    storage.close()


def test_valuation_extreme_normal():
    storage = SemiStorage(":memory:")
    history_periods = _periods(20)
    for i, p in enumerate(history_periods):
        storage.save_observations([_obs("sector_pe", p, 20.0 if i < 10 else 60.0, unit="")])
    storage.save_observations([_obs("sector_pe", "2024-06", 40.0, unit="")])
    rule = SemiValuationExtremeRule()
    alerts = rule.evaluate(_ctx(storage))
    assert alerts == []
    storage.close()


def test_valuation_extreme_insufficient():
    storage = SemiStorage(":memory:")
    periods = _periods(10)
    for p in periods:
        storage.save_observations([_obs("sector_pe", p, 30.0, unit="")])
    storage.save_observations([_obs("sector_pe", "2024-06", 100.0, unit="")])
    rule = SemiValuationExtremeRule()
    alerts = rule.evaluate(_ctx(storage))
    assert alerts == []
    storage.close()


# ---- SemiProfitDeteriorationRule ----

def test_profit_deterioration_large_drop():
    storage = SemiStorage(":memory:")
    storage.save_observations([
        _obs("sector_gross_margin", "2024-02", 30.0, unit="%"),
        _obs("sector_gross_margin", "2024-01", 35.0, unit="%"),
    ])
    rule = SemiProfitDeteriorationRule()
    alerts = rule.evaluate(_ctx(storage))
    assert len(alerts) == 1
    assert "毛利率" in alerts[0].message
    storage.close()


def test_profit_deterioration_small_drop():
    storage = SemiStorage(":memory:")
    storage.save_observations([
        _obs("sector_gross_margin", "2024-02", 33.0, unit="%"),
        _obs("sector_gross_margin", "2024-01", 35.0, unit="%"),
    ])
    rule = SemiProfitDeteriorationRule()
    alerts = rule.evaluate(_ctx(storage))
    assert alerts == []
    storage.close()


# ---- SemiCapitalOutflowRule ----

def test_capital_outflow_large_negative():
    storage = SemiStorage(":memory:")
    storage.save_observations([
        _obs("sector_net_inflow", "2024-01", -15.0, unit="亿"),
    ])
    rule = SemiCapitalOutflowRule()
    alerts = rule.evaluate(_ctx(storage))
    assert len(alerts) == 1
    assert "流出" in alerts[0].message
    storage.close()


def test_capital_outflow_positive():
    storage = SemiStorage(":memory:")
    storage.save_observations([
        _obs("sector_net_inflow", "2024-01", 10.0, unit="亿"),
    ])
    rule = SemiCapitalOutflowRule()
    alerts = rule.evaluate(_ctx(storage))
    assert alerts == []
    storage.close()


# ---- SemiSourceFailureRule ----

def test_source_failure_failed():
    storage = SemiStorage(":memory:")
    storage.save_source_status(SourceStatus(source="wsts", ok=False, detail="timeout"))
    rule = SemiSourceFailureRule()
    alerts = rule.evaluate(_ctx(storage))
    assert len(alerts) == 1
    assert "wsts" in alerts[0].message
    storage.close()


def test_source_failure_all_ok():
    storage = SemiStorage(":memory:")
    storage.save_source_status(SourceStatus(source="wsts", ok=True, detail="ok"))
    rule = SemiSourceFailureRule()
    alerts = rule.evaluate(_ctx(storage))
    assert alerts == []
    storage.close()


# ---- 所有规则空存储 ----

@pytest.mark.parametrize("rule_class", [
    SemiPriceTrendRule,
    SemiPriceSpikeRule,
    SemiValuationExtremeRule,
    SemiProfitDeteriorationRule,
    SemiCapitalOutflowRule,
    SemiSourceFailureRule,
])
def test_rule_empty_storage(rule_class):
    storage = SemiStorage(":memory:")
    ctx = SemiRuleContext(storage=storage, now=datetime.now())
    rule = rule_class()
    alerts = rule.evaluate(ctx)
    assert alerts == []
    storage.close()
