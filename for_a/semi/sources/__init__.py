"""半导体数据源注册。"""

from __future__ import annotations

import logging
from typing import Dict, List, Optional, Type

from ...http import HttpClient
from .base import CollectContext, CollectResult, SemiSource, safe_run
from .eastmoney import EastmoneySource
from .forecast import ForecastSource
from .market import MarketSource
from .news import NewsSource
from .sector import SectorSource
from .sina_news import SinaNewsSource
from .trendforce_news import TrendforceNewsSource
from .trendforce_spot import TrendforceSpotSource
from .wsts import WstsSource

logger = logging.getLogger(__name__)

SOURCE_NAMES: List[str] = [
    "wsts",
    "trendforce_spot",
    "trendforce_news",
    "sina_news",
    "market",
    "sector",
    "news",
    "eastmoney",
    "forecast",
]

_REGISTRY: Dict[str, Type[SemiSource]] = {
    "wsts": WstsSource,
    "trendforce_spot": TrendforceSpotSource,
    "trendforce_news": TrendforceNewsSource,
    "sina_news": SinaNewsSource,
    "market": MarketSource,
    "sector": SectorSource,
    "news": NewsSource,
    "eastmoney": EastmoneySource,
    "forecast": ForecastSource,
}


def build_source(name: str, client: HttpClient, host_map: Optional[dict] = None) -> SemiSource:
    """按名称构造数据源实例。

    数据源自身不持有客户端，统一从 :class:`CollectContext` 获取。
    ``client`` 与 ``host_map`` 保留在签名中以兼容调用方传参。
    """
    if name not in _REGISTRY:
        raise ValueError(f"未知数据源: {name}，可选: {', '.join(SOURCE_NAMES)}")
    return _REGISTRY[name]()


__all__ = [
    "CollectContext",
    "CollectResult",
    "SemiSource",
    "safe_run",
    "build_source",
    "SOURCE_NAMES",
]
