"""行情/公告数据源注册表。"""

from __future__ import annotations

from typing import Dict, Type

from .base import QuoteSource
from .cninfo import CninfoSource
from .eastmoney import EastmoneySource
from .sina import SinaSource
from .tencent import TencentSource
from .tencent_kline import TencentKlineSource

__all__ = [
    "QuoteSource",
    "TencentSource",
    "TencentKlineSource",
    "SinaSource",
    "EastmoneySource",
    "CninfoSource",
    "build_source",
    "build_kline_source",
    "SOURCE_NAMES",
    "KLINE_SOURCE_NAMES",
]

SOURCE_NAMES = ("tencent", "sina", "eastmoney", "cninfo")
KLINE_SOURCE_NAMES = ("tencent_kline",)


def build_source(name: str, client) -> QuoteSource:
    """按名称构造数据源实例。"""
    registry: Dict[str, Type[QuoteSource]] = {
        "tencent": TencentSource,
        "sina": SinaSource,
        "eastmoney": EastmoneySource,
        "cninfo": CninfoSource,
    }
    if name not in registry:
        raise ValueError(f"未知数据源: {name}，可选: {', '.join(SOURCE_NAMES)}")
    return registry[name](client)


def build_kline_source(name: str, client, adjust: str = "qfq", count: int = 120):
    """按名称构造历史日线源。

    日线源的接口与实时快照源不同（返回时间序列而非快照），所以单独注册。
    """
    registry = {"tencent_kline": TencentKlineSource}
    if name not in registry:
        raise ValueError(
            f"未知日线源: {name}，可选: {', '.join(KLINE_SOURCE_NAMES)}"
        )
    return registry[name](client, adjust=adjust, count=count)
