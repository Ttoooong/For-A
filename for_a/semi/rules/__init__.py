"""产业规则注册表。"""

from __future__ import annotations

from typing import Dict, List

from .base import SemiRule, SemiRuleContext
from .price import PriceSpikeRule, PriceTrendRule
from .sector import (
    CapitalOutflowRule,
    ProfitDeteriorationRule,
    SourceFailureRule,
    ValuationExtremeRule,
)

#: 规则名 -> 规则类。
SEMI_RULE_REGISTRY: Dict[str, type[SemiRule]] = {
    "semi_price_trend": PriceTrendRule,
    "semi_price_spike": PriceSpikeRule,
    "semi_valuation_extreme": ValuationExtremeRule,
    "semi_profit_deterioration": ProfitDeteriorationRule,
    "semi_capital_outflow": CapitalOutflowRule,
    "semi_source_failure": SourceFailureRule,
}

SEMI_RULE_NAMES: List[str] = list(SEMI_RULE_REGISTRY)

__all__ = [
    "SEMI_RULE_NAMES",
    "SEMI_RULE_REGISTRY",
    "SemiRule",
    "SemiRuleContext",
    "build_semi_rule",
]


def build_semi_rule(name: str) -> SemiRule:
    """按名字构造规则实例。名字不存在时抛 ``KeyError``。"""
    return SEMI_RULE_REGISTRY[name]()
