"""半导体规则注册表。"""

from __future__ import annotations

import logging
from typing import Dict, List, Optional

from .base import SemiRule, SemiRuleContext
from .price import SemiPriceSpikeRule, SemiPriceTrendRule
from .sector import (
    SemiCapitalOutflowRule,
    SemiProfitDeteriorationRule,
    SemiSourceFailureRule,
    SemiValuationExtremeRule,
)

logger = logging.getLogger(__name__)

# 规则名 -> 规则类
SEMI_RULE_REGISTRY: Dict[str, type] = {
    "semi_price_trend": SemiPriceTrendRule,
    "semi_price_spike": SemiPriceSpikeRule,
    "semi_valuation_extreme": SemiValuationExtremeRule,
    "semi_profit_deterioration": SemiProfitDeteriorationRule,
    "semi_capital_outflow": SemiCapitalOutflowRule,
    "semi_source_failure": SemiSourceFailureRule,
}

SEMI_RULE_NAMES: List[str] = list(SEMI_RULE_REGISTRY.keys())


def build_semi_rule(name: str, **kwargs) -> SemiRule:
    """按名称构造单条半导体规则。"""
    if name not in SEMI_RULE_REGISTRY:
        raise KeyError(f"未注册的半导体规则: {name}")
    return SEMI_RULE_REGISTRY[name](**kwargs)


def build_semi_rules(config: Optional[dict] = None) -> List[SemiRule]:
    """构造全部已注册的半导体规则列表。

    config 参数预留用于未来按配置启停规则，当前默认全部启用。
    """
    return [cls() for cls in SEMI_RULE_REGISTRY.values()]


__all__ = [
    "SemiRule",
    "SemiRuleContext",
    "SEMI_RULE_REGISTRY",
    "SEMI_RULE_NAMES",
    "build_semi_rule",
    "build_semi_rules",
]
