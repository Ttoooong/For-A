"""腾讯历史日线适配器（``newfqkline``）。

项目原有的腾讯源只提供**实时快照**，而策略需要**按日期排列的日线序列**。
这里复用同一家腾讯的数据服务，只是换了一个接口。

报文形态::

    {"code": 0, "data": {"sh600519": {"qfqday": [
        ["2026-12-08", "1535.00", "1502.00", "1535.00", "1502.00",
         "40335.00", {}, "0.32", "611400.00", ""],
        ...
    ]}}}

每行的字段顺序为::

    日期, 开盘, 收盘, 最高, 最低, 成交量(手), {}, 换手率%, 成交额(万)

注意成交量单位是**手**、成交额单位是**万**，而本项目统一用**股**和**元**，
解析时要换算。
"""

from __future__ import annotations

import logging
import re
from typing import Dict, List, Optional

from ..http import HttpClient
from ..models import normalize_code, tencent_symbol
from ..trading.models import Bar

logger = logging.getLogger(__name__)

ENDPOINT = "https://proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get"

# 复权口径。qfq=前复权，hfq=后复权，none=不复权。
# 前复权把历史价格对齐到当前价位，策略算均线时不会被除权跳空干扰。
ADJUSTMENTS = ("qfq", "hfq", "none")

# 日期必须是 YYYY-MM-DD，单纯判断长度会把 "not-a-date" 这种也放过去
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

_ROW_DATE = 0
_ROW_OPEN = 1
_ROW_CLOSE = 2
_ROW_HIGH = 3
_ROW_LOW = 4
_ROW_VOLUME_HAND = 5
_ROW_AMOUNT_WAN = 8


def _to_float(raw: object) -> float:
    try:
        return float(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0.0


def parse_kline_rows(symbol: str, rows: List[list]) -> List[Bar]:
    """把腾讯 K 线行转成 :class:`Bar` 列表。

    ``symbol`` 形如 ``sh600519``。解析失败的行会被跳过，不影响其它行。
    """
    market = symbol[:2].upper()
    code = f"{symbol[2:]}.{market}"
    bars: List[Bar] = []
    for row in rows:
        if not isinstance(row, (list, tuple)) or len(row) <= _ROW_AMOUNT_WAN:
            continue
        date = str(row[_ROW_DATE]).strip()
        if not _DATE_RE.match(date):
            continue
        close = _to_float(row[_ROW_CLOSE])
        open_ = _to_float(row[_ROW_OPEN])
        high = _to_float(row[_ROW_HIGH])
        low = _to_float(row[_ROW_LOW])
        if close <= 0 or open_ <= 0:
            continue
        bars.append(
            Bar(
                code=code,
                date=date,
                open=open_,
                high=high,
                low=low,
                close=close,
                # 腾讯的成交量是手，成交额是万元
                volume=_to_float(row[_ROW_VOLUME_HAND]) * 100,
                amount=_to_float(row[_ROW_AMOUNT_WAN]) * 10_000,
            )
        )
    return bars


def parse_kline_payload(symbol: str, payload: dict, adjust: str = "") -> List[Bar]:
    """解析 ``newfqkline`` 的 JSON 响应，返回按日期升序的日线。

    复权后的序列在 ``qfqday`` / ``hfqday`` 键下，不复权则在 ``day`` 键下。

    ``adjust`` 是**请求的**复权口径。返回值里优先用响应实际使用的键来标注，
    避免请求 hfq 却拿到 qfq 数据时口径被错误标记。
    """
    data = payload.get("data")
    if not isinstance(data, dict):
        return []
    item = data.get(symbol)
    if not isinstance(item, dict):
        return []

    rows: Optional[List[list]] = None
    used = ""
    for key, kind in (("qfqday", "qfq"), ("hfqday", "hfq"), ("day", "none")):
        candidate = item.get(key)
        if isinstance(candidate, list) and candidate:
            rows = candidate
            used = kind
            break
    if not rows:
        return []

    bars = parse_kline_rows(symbol, rows)
    for bar in bars:
        bar.adjust = used or adjust
    bars.sort(key=lambda b: b.date)
    return bars


class TencentKlineSource:
    """历史日线源。接口与 :class:`~for_a.sources.base.QuoteSource` 不同，
    因为历史数据的语义是"一条时间序列"而非"一个快照"。
    """

    name = "tencent_kline"

    def __init__(
        self,
        client: HttpClient,
        adjust: str = "qfq",
        count: int = 120,
        drop_unclosed: bool = True,
    ) -> None:
        if adjust not in ADJUSTMENTS:
            raise ValueError(f"未知复权口径: {adjust}，可选: {', '.join(ADJUSTMENTS)}")
        self.client = client
        self.adjust = adjust
        self.count = max(1, count)
        self.drop_unclosed = drop_unclosed

    def fetch(self, code: str) -> List[Bar]:
        """拉取单只股票的日线序列。失败返回空列表。"""
        symbol = tencent_symbol(normalize_code(code))
        # 不复权时腾讯不认 "none"，用空字符串表达
        adjust_param = "" if self.adjust == "none" else self.adjust
        params = {"param": f"{symbol},day,,,{self.count},{adjust_param}"}
        try:
            payload = self.client.get_json(ENDPOINT, params=params)
        except Exception as exc:  # noqa: BLE001 —— 单个代码失败不应中断整轮
            logger.warning("腾讯日线 %s 请求失败: %s", code, exc)
            return []

        bars = parse_kline_payload(symbol, payload, self.adjust)
        self._mark_unclosed(symbol, payload, bars)
        if self.drop_unclosed:
            bars = [b for b in bars if b.is_closed]
        return bars

    @staticmethod
    def _mark_unclosed(symbol: str, payload: dict, bars: List[Bar]) -> None:
        """标记最后一根是否为"今日未收盘"的盘中 bar。

        腾讯的日线接口会把**当日**的实时数据也放进序列里（成交量是当日累计值，
        价格还在变）。这根 bar 不是结算价，用它算净值或算均线都会失真。
        """
        if not bars:
            return
        data = payload.get("data")
        item = data.get(symbol) if isinstance(data, dict) else None
        qt = item.get("qt") if isinstance(item, dict) else None
        # qt[sym] 是 [市场, 名称, 代码, 现价, 昨收, 今开, 成交量(手), ...]
        if not isinstance(qt, dict) or symbol not in qt:
            return
        snapshot = qt[symbol]
        if not isinstance(snapshot, list) or len(snapshot) < 31:
            return
        # 腾讯的 qt 时间戳形如 "20261209093606"
        stamp = str(snapshot[30]).strip()
        if len(stamp) < 8 or not stamp[:8].isdigit():
            return
        today = f"{stamp[:4]}-{stamp[4:6]}-{stamp[6:8]}"
        if bars[-1].date == today:
            bars[-1].is_closed = False

    def fetch_many(self, codes: List[str]) -> Dict[str, List[Bar]]:
        """逐只拉取日线。

        腾讯的 K 线接口不支持在一个请求里用 ``;`` 拼接多个代码（返回结构会变），
        因此只能逐只请求——用现成的限流与退避机制兜住失败即可。
        """
        result: Dict[str, List[Bar]] = {}
        for code in codes:
            bars = self.fetch(code)
            if bars:
                result[code] = bars
        return result
