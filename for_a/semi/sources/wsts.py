"""WSTS 全球半导体销售额数据源。

WSTS（World Semiconductor Trade Statistics）是全球半导体销售额的权威统计机构，
属 TIER_OFFICIAL 层。官网新闻稿同时给出半年度实际值与年度预测值，
本数据源分别写入 actual / forecast，绝不混列。
"""

from __future__ import annotations

import html as html_lib
import logging
import re
from datetime import datetime
from typing import List, Optional, Tuple

from .base import CollectContext, CollectResult, SemiSource
from ..models import (
    PERIOD_ACTUAL,
    PERIOD_FORECAST,
    Observation,
    SourceStatus,
    TIER_OFFICIAL,
)

logger = logging.getLogger(__name__)

WSTS_BASE_URL = "https://www.wsts.org"
WSTS_RELEASE_URL = f"{WSTS_BASE_URL}/76/Recent-News-Release"


class WstsSource(SemiSource):
    """WSTS 官方统计数据源。"""

    name = "wsts"

    def run(self, ctx: CollectContext) -> CollectResult:
        try:
            html = ctx.client.get_text(
                WSTS_RELEASE_URL,
                headers={"Accept": "text/html"},
            )
            text = _plain(html)
            observations = self._parse(text)
            if not observations:
                return CollectResult(
                    source_status=SourceStatus(
                        source=self.name, ok=True, detail="未解析到销售额数据"
                    )
                )
            return CollectResult(
                observations=observations,
                source_status=SourceStatus(
                    source=self.name, ok=True, detail=f"{len(observations)} 条统计"
                ),
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("WSTS 采集失败: %s", exc)
            return CollectResult(
                source_status=SourceStatus(source=self.name, ok=False, detail=str(exc))
            )

    def _parse(self, text: str) -> List[Observation]:
        now = datetime.now().isoformat(timespec="seconds")
        observations: List[Observation] = []

        # 半年度实际值：... reached 702 billion US dollars in the first half of 2026
        sales = re.search(
            r"reached\s+\$?([\d,]+(?:\.\d+)?)\s*billion US dollars in the "
            r"(first|second) half of\s+(\d{4})",
            text,
            re.IGNORECASE,
        )
        period: Optional[str] = None
        if sales:
            value = _to_float(sales.group(1))
            half = "H1" if sales.group(2).lower() == "first" else "H2"
            period = f"{sales.group(3)}{half}"
            if value is not None:
                observations.append(_obs(
                    "wsts_global_sales", period, PERIOD_ACTUAL, value, "B USD", now,
                    "WSTS 半年度全球半导体销售额",
                ))
        # 同比增速
        growth = re.search(
            r"([\d.]+)\s*percent increase year-over-year", text, re.IGNORECASE
        )
        if growth and period:
            value = _to_float(growth.group(1))
            if value is not None:
                observations.append(_obs(
                    "wsts_global_growth", period, PERIOD_ACTUAL, value, "%", now,
                    "WSTS 半年度同比增速",
                ))

        # 年度预测：$1.8T in 2026 / $2.6T in 2027
        for amount, year in re.findall(r"\$([\d.]+)\s*T\b[^.]{0,40}?(\d{4})", text):
            value = _to_float(amount)
            if value is None:
                continue
            observations.append(_obs(
                "wsts_forecast_global", f"{year}", PERIOD_FORECAST,
                round(value * 1000, 1), "B USD", now, "WSTS 年度市场预测",
            ))
        # 去重（同一周期只保留一条）
        deduped: dict = {}
        for obs in observations:
            deduped[(obs.indicator_code, obs.period, obs.period_type)] = obs
        return list(deduped.values())


def _obs(
    code: str, period: str, period_type: str, value: float,
    unit: str, now: str, note: str,
) -> Observation:
    return Observation(
        indicator_code=code,
        period=period,
        period_type=period_type,
        value=value,
        unit=unit,
        source="WSTS",
        source_url=WSTS_RELEASE_URL,
        tier=TIER_OFFICIAL,
        collected_at=now,
        note=note,
    )


def _plain(html: str) -> str:
    text = re.sub(r"<script[\s\S]*?</script>", " ", html)
    text = re.sub(r"<style[\s\S]*?</style>", " ", text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html_lib.unescape(text)
    return re.sub(r"\s+", " ", text)


def _to_float(raw: str) -> Optional[float]:
    try:
        return float(raw.replace(",", ""))
    except (TypeError, ValueError):
        return None
