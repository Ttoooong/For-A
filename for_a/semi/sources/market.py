"""市场行情数据源（指数 + 个股）。

- 全球指数与 A 股半导体板块：东方财富 push2 批量接口（单次请求）；
- 个股最新价：腾讯行情批量接口（A 股 + 美股，单次请求）。

行情属于市场估值层（TIER_MARKET），不是产业价格，不能与现货价混用。
"""

from __future__ import annotations

import logging
import re
from datetime import datetime
from typing import Dict, List, Optional

from .base import CollectContext, CollectResult, SemiSource
from ..models import Observation, PERIOD_ACTUAL, SourceStatus, TIER_MARKET
from ..taxonomy import COMPANIES

logger = logging.getLogger(__name__)

_INDEX_HOST = "https://push2test.eastmoney.com"
_INDEX_PATH = "/api/qt/ulist.np/get"
_TENCENT_URL = "https://qt.gtimg.cn/q="
_KLINE_URL = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"
_HISTORY_DAYS = 90

# A 股指数历史K线（腾讯代码 -> 指标代码）
_A_INDEX_HISTORY: Dict[str, str] = {
    "sh000001": "market_index_sse",
    "sz399006": "market_index_cyb",
    "sh000688": "market_index_kc50",
}

# 东财 secid -> 指标代码
_INDEX_SECIDS: Dict[str, str] = {
    "100.NDX": "market_index_ndx",
    "100.SPX": "market_index_spx",
    "100.DJIA": "market_index_djia",
    "100.TWII": "market_index_twii",
    "100.HSI": "market_index_hsi",
    "1.000001": "market_index_sse",
    "0.399006": "market_index_cyb",
    "1.000688": "market_index_kc50",
    "90.BK1036": "market_index_semi",
}
# 东财返回的 f12 代码 -> 指标代码
_INDEX_CODE_MAP = {
    "NDX": "market_index_ndx",
    "SPX": "market_index_spx",
    "DJIA": "market_index_djia",
    "TWII": "market_index_twii",
    "HSI": "market_index_hsi",
    "000001": "market_index_sse",
    "399006": "market_index_cyb",
    "000688": "market_index_kc50",
    "BK1036": "market_index_semi",
}


class MarketSource(SemiSource):
    """全球指数、半导体板块与重点公司股价数据源。"""

    name = "market"

    def run(self, ctx: CollectContext) -> CollectResult:
        observations: List[Observation] = []
        errors: List[str] = []
        try:
            observations.extend(self._fetch_indices(ctx))
        except Exception as exc:  # noqa: BLE001
            logger.warning("指数行情采集失败: %s", exc)
            errors.append(f"指数: {exc}")
        try:
            observations.extend(self._fetch_quotes(ctx))
        except Exception as exc:  # noqa: BLE001
            logger.warning("个股行情采集失败: %s", exc)
            errors.append(f"个股: {exc}")
        if ctx.include_history:
            try:
                observations.extend(self._fetch_history(ctx))
            except Exception as exc:  # noqa: BLE001
                logger.warning("历史K线采集失败: %s", exc)
                errors.append(f"K线: {exc}")
        if not observations:
            return CollectResult(
                source_status=SourceStatus(
                    source=self.name, ok=False,
                    detail="未获取到行情数据" + (f"（{'; '.join(errors)}）" if errors else ""),
                )
            )
        return CollectResult(
            observations=observations,
            source_status=SourceStatus(
                source=self.name, ok=True, detail=f"{len(observations)} 条行情"
            ),
        )

    # ---- 指数 ----

    def _fetch_indices(self, ctx: CollectContext) -> List[Observation]:
        params = {
            "secids": ",".join(_INDEX_SECIDS),
            "fields": "f2,f3,f12,f14",
        }
        payload = ctx.client.get_json(
            f"{_INDEX_HOST}{_INDEX_PATH}",
            params=params,
            headers={"Referer": "https://quote.eastmoney.com/"},
        )
        data = (payload or {}).get("data") or {}
        items = data.get("diff") or []
        now = datetime.now().isoformat(timespec="seconds")
        period = datetime.now().strftime("%Y-%m-%d")
        observations: List[Observation] = []
        for item in items:
            raw_code = str(item.get("f12") or "")
            indicator = _INDEX_CODE_MAP.get(raw_code)
            if not indicator:
                continue
            value = _scaled(item.get("f2"))
            if value is not None:
                observations.append(Observation(
                    indicator_code=indicator,
                    period=period,
                    period_type=PERIOD_ACTUAL,
                    value=value,
                    unit="点",
                    source="东方财富",
                    source_url=f"{_INDEX_HOST}{_INDEX_PATH}",
                    tier=TIER_MARKET,
                    collected_at=now,
                    note=str(item.get("f14") or ""),
                ))
            if raw_code == "BK1036":
                change = _scaled(item.get("f3"))
                if change is not None:
                    observations.append(Observation(
                        indicator_code="market_semi_change",
                        period=period,
                        period_type=PERIOD_ACTUAL,
                        value=change,
                        unit="%",
                        source="东方财富",
                        source_url=f"{_INDEX_HOST}{_INDEX_PATH}",
                        tier=TIER_MARKET,
                        collected_at=now,
                        note="半导体板块",
                    ))
        return observations

    # ---- 个股 ----

    def _fetch_quotes(self, ctx: CollectContext) -> List[Observation]:
        code_map: Dict[str, str] = {}
        symbols: List[str] = []
        for code, info in COMPANIES.items():
            symbol = _tencent_symbol(code, info.get("market", ""))
            if not symbol:
                continue
            symbols.append(symbol)
            code_map[symbol] = code
        if not symbols:
            return []
        text = ctx.client.get_text(
            _TENCENT_URL + ",".join(symbols),
            encoding="gbk",
            headers={"Referer": "https://gu.qq.com/"},
        )
        now = datetime.now().isoformat(timespec="seconds")
        period = datetime.now().strftime("%Y-%m-%d")
        observations: List[Observation] = []
        for match in _QUOTE_RE.finditer(text):
            symbol = match.group(1)
            fields = match.group(2).split("~")
            if len(fields) < 5:
                continue
            code = code_map.get(symbol)
            if not code:
                continue
            price = _to_float(fields[3])
            if price is None or price <= 0:
                continue
            observations.append(Observation(
                indicator_code=f"stock_price_{code}",
                period=period,
                period_type=PERIOD_ACTUAL,
                value=price,
                unit="本币",
                source="腾讯财经",
                source_url="https://gu.qq.com/",
                tier=TIER_MARKET,
                collected_at=now,
                note=COMPANIES[code].get("name", ""),
            ))
        return observations

    # ---- 历史K线（用于趋势图）----

    def _fetch_history(self, ctx: CollectContext) -> List[Observation]:
        """回补指数与公司的日线收盘价，供看板走势图使用。"""
        now = datetime.now().isoformat(timespec="seconds")
        targets: List[tuple] = []  # (symbol, indicator_code, name, fq)
        for symbol, indicator in _A_INDEX_HISTORY.items():
            targets.append((symbol, indicator, symbol, "qfq"))
        for code, info in COMPANIES.items():
            symbol = _tencent_symbol(code, info.get("market", ""))
            if not symbol:
                continue
            fq = "qfq" if info.get("market") == "A" else ""
            targets.append((symbol, f"stock_price_{code}", info.get("name", ""), fq))

        observations: List[Observation] = []
        for symbol, indicator, name, fq in targets:
            rows = self._fetch_kline(ctx, symbol, fq)
            for date, close in rows:
                observations.append(Observation(
                    indicator_code=indicator,
                    period=date,
                    period_type=PERIOD_ACTUAL,
                    value=close,
                    unit="本币",
                    source="腾讯财经",
                    source_url=_KLINE_URL,
                    tier=TIER_MARKET,
                    collected_at=now,
                    note=name,
                ))
        return observations

    @staticmethod
    def _fetch_kline(ctx: CollectContext, symbol: str, fq: str) -> List[tuple]:
        param = f"{symbol},day,,,{_HISTORY_DAYS},{fq}"
        payload = ctx.client.get_json(
            _KLINE_URL,
            params={"param": param},
            headers={"Referer": "https://gu.qq.com/"},
        )
        data = (payload or {}).get("data") or {}
        node = data.get(symbol) or {}
        rows = node.get("day") or node.get("qfqday") or []
        result: List[tuple] = []
        for row in rows:
            if len(row) < 3:
                continue
            close = _to_float(str(row[2]))
            if close is None or close <= 0:
                continue
            result.append((str(row[0]), close))
        return result


_QUOTE_RE = re.compile(r'v_([a-zA-Z0-9]+)="([^"]*)"')


def _tencent_symbol(code: str, market: str) -> Optional[str]:
    """把公司代码映射为腾讯行情符号；仅支持 A 股与美股。"""
    if market == "A":
        prefix = "sh" if code.startswith(("6", "9")) else "sz"
        return f"{prefix}{code}"
    if market == "US":
        return f"us{code}"
    return None


def _scaled(raw: object) -> Optional[float]:
    """东财价格字段放大 100 倍存储。"""
    if raw in (None, "-", ""):
        return None
    try:
        return round(float(raw) / 100.0, 2)
    except (TypeError, ValueError):
        return None


def _to_float(raw: str) -> Optional[float]:
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None
