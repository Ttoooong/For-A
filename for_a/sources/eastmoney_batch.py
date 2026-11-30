"""东方财富**批量**行情适配器（``push2/ulist.np/get``）。

与 :mod:`for_a.sources.eastmoney` 的单股接口相比，批量接口是高频轮询的关键：

* 单次请求可取最多 100 只股票，耗时约 20ms；
* 字段带 ``fltt=2`` 后已是最终值，无需 ÷100；
* 顺带返回行业（f100）、地域（f102）、概念（f103）标签与主力净流入（f62），
  这些是自选股参考信息的**零成本来源**。

单股接口 ``push2/stock/get`` 每次只能取一只，100 只自选股要 100 次请求，
在秒级轮询下必然被限流，因此批量接口是本项目的默认主源。
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Dict, List, Optional

from ..http import HttpClient
from ..models import Quote, eastmoney_secid
from .base import QuoteSource

logger = logging.getLogger(__name__)

ENDPOINT = "/api/qt/ulist.np/get"
REFERER = "https://quote.eastmoney.com/"

# 与单股源同样的镜像降级策略
HOSTS = (
    "https://push2.eastmoney.com",
    "https://push2delay.eastmoney.com",
    "https://82.push2.eastmoney.com",
    "https://48.push2.eastmoney.com",
)

# 服务端单次上限 100 只，超出需要分批
MAX_BATCH = 100

FIELDS = ",".join(
    [
        "f2",  # 最新价
        "f3",  # 涨跌幅 %
        "f4",  # 涨跌额
        "f5",  # 成交量（手）
        "f6",  # 成交额（元）
        "f8",  # 换手率 %
        "f12",  # 代码
        "f13",  # 市场（0 深 / 1 沪）
        "f14",  # 名称
        "f15",  # 最高
        "f16",  # 最低
        "f17",  # 今开
        "f18",  # 昨收
        "f20",  # 总市值（元）
        "f21",  # 流通市值（元）
        "f23",  # 市净率
        "f62",  # 主力净流入（元）
        "f100",  # 所属行业
        "f102",  # 地域板块
        "f103",  # 概念板块（逗号分隔）
        "f124",  # 行情时间戳（Unix 秒）
    ]
)

_MARKET_BY_FLAG = {0: "SZ", 1: "SH"}


def _to_float(value: object) -> float:
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0.0


def _to_str(value: object) -> str:
    return "" if value in (None, "-") else str(value)


def parse_batch_item(item: dict) -> Optional[Quote]:
    """把批量接口的一条记录转成 :class:`Quote`。"""
    digits = _to_str(item.get("f12"))
    if not digits:
        return None

    flag = item.get("f13")
    market = _MARKET_BY_FLAG.get(int(flag)) if isinstance(flag, (int, float)) else None
    if market is None:
        return None

    quote_time = None
    ts = item.get("f124")
    if ts:
        try:
            quote_time = datetime.fromtimestamp(float(ts))
        except (TypeError, ValueError, OSError):
            quote_time = None

    concepts_raw = _to_str(item.get("f103"))
    concepts = [c for c in concepts_raw.split(",") if c]

    return Quote(
        code=f"{digits}.{market}",
        name=_to_str(item.get("f14")),
        price=_to_float(item.get("f2")),
        prev_close=_to_float(item.get("f18")),
        open=_to_float(item.get("f17")),
        high=_to_float(item.get("f15")),
        low=_to_float(item.get("f16")),
        volume=_to_float(item.get("f5")) * 100,
        amount=_to_float(item.get("f6")),
        change=_to_float(item.get("f4")),
        change_pct=_to_float(item.get("f3")),
        turnover=_to_float(item.get("f8")),
        pb=_to_float(item.get("f23")),
        total_mv=_to_float(item.get("f20")),
        float_mv=_to_float(item.get("f21")),
        quote_time=quote_time,
        source="eastmoney_batch",
        industry=_to_str(item.get("f100")),
        region=_to_str(item.get("f102")),
        concepts=concepts,
        main_net_inflow=_to_float(item.get("f62")),
    )


class EastmoneyBatchSource(QuoteSource):
    """批量行情源。"""

    name = "eastmoney_batch"

    def __init__(self, client: HttpClient, hosts: tuple[str, ...] = HOSTS) -> None:
        self.client = client
        self.hosts = list(hosts)

    def _get(self, secids: str) -> dict:
        params = {"secids": secids, "fields": FIELDS, "fltt": 2, "invt": 2}
        last_error: Optional[Exception] = None
        for host in self.hosts:
            try:
                payload = self.client.get_json(
                    f"{host}{ENDPOINT}",
                    params=params,
                    headers={"Referer": REFERER},
                )
            except Exception as exc:  # noqa: BLE001
                last_error = exc
                logger.warning("东财批量镜像 %s 请求失败: %s", host, exc)
                continue
            if payload.get("data"):
                return payload
            last_error = RuntimeError(f"{host} 返回空 data")
        raise RuntimeError(f"东财所有镜像均失败: {last_error}")

    def fetch(self, codes: List[str]) -> Dict[str, Quote]:
        """批量拉取行情。自动按 :data:`MAX_BATCH` 分批。"""
        result: Dict[str, Quote] = {}
        if not codes:
            return result

        for start in range(0, len(codes), MAX_BATCH):
            chunk = codes[start : start + MAX_BATCH]
            secids = ",".join(eastmoney_secid(code) for code in chunk)
            try:
                payload = self._get(secids)
            except Exception as exc:  # noqa: BLE001 —— 单批失败不影响其它批次
                logger.error("东财批量拉取失败 (%d 只): %s", len(chunk), exc)
                continue
            for item in (payload.get("data") or {}).get("diff", []):
                quote = parse_batch_item(item)
                if quote is not None:
                    result[quote.code] = quote
        return result
