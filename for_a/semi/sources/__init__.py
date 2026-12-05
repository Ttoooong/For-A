"""产业数据采集器注册表。

与 ``for_a.sources`` 同样的风格：按名字注册，CLI 可以用 ``--sources`` 只跑指定源。
每个源彼此隔离，单源失败不影响其它源。
"""

from __future__ import annotations

from typing import Dict, List

from .base import CollectContext, CollectResult, SemiSource
from .eastmoney import (
    EastmoneyFinancialsSource,
    EastmoneyFundamentalsSource,
    EastmoneyValuationSource,
)
from .news import EastmoneyAnnouncementSource, EastmoneyNewsSource
from .sector import EastmoneySectorSource, TongHuaShunSectorSource
from .trendforce_news import TrendForceNewsSource
from .trendforce_spot import TrendForceSpotSource
from .wsts import WstsForecastSource

#: 源名 -> 采集器类。按采集顺序排列：便宜的、稳定的先跑。
SOURCE_REGISTRY: Dict[str, type[SemiSource]] = {
    "trendforce_spot": TrendForceSpotSource,
    "trendforce_news": TrendForceNewsSource,
    "wsts_forecast": WstsForecastSource,
    "eastmoney_sector": EastmoneySectorSource,
    "ths_sector": TongHuaShunSectorSource,
    "eastmoney_fundamentals": EastmoneyFundamentalsSource,
    "eastmoney_valuation": EastmoneyValuationSource,
    "eastmoney_financials": EastmoneyFinancialsSource,
    "eastmoney_news": EastmoneyNewsSource,
    "eastmoney_ann": EastmoneyAnnouncementSource,
}

SOURCE_NAMES: List[str] = list(SOURCE_REGISTRY)

__all__ = [
    "SOURCE_NAMES",
    "SOURCE_REGISTRY",
    "CollectContext",
    "CollectResult",
    "SemiSource",
    "build_source",
]


def build_source(name: str) -> SemiSource:
    """按名字构造采集器实例。名字不存在时抛 ``KeyError``。"""
    return SOURCE_REGISTRY[name]()
