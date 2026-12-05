"""东方财富业绩预告数据源。

从东财 datacenter 拉取 A 股半导体公司的业绩预告（净利润区间与同比增速区间），
生成 period_type=forecast 的观测值，严格与实际财报值分开存放。
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Dict, List, Optional

from .base import CollectContext, CollectResult, SemiSource
from ..models import Observation, PERIOD_FORECAST, SourceStatus, TIER_PROXY
from ..taxonomy import COMPANIES

logger = logging.getLogger(__name__)

_HOST = "https://datacenter-web.eastmoney.com"
_ENDPOINT = "/api/data/v1/get"
_REFERER = "https://data.eastmoney.com/"
_REPORT_NAME = "RPT_PUBLIC_OP_NEWPREDICT"


class ForecastSource(SemiSource):
    """A 股半导体公司业绩预告数据源。"""

    name = "forecast"

    def run(self, ctx: CollectContext) -> CollectResult:
        codes = [
            code for code, info in COMPANIES.items()
            if info.get("market") == "A"
        ]
        if not codes:
            return CollectResult(
                source_status=SourceStatus(source=self.name, ok=True, detail="无 A 股公司")
            )
        code_list = ",".join(f'"{c}"' for c in codes)
        params = {
            "reportName": _REPORT_NAME,
            "columns": "ALL",
            "pageSize": "200",
            "pageNumber": "1",
            "sortColumns": "NOTICE_DATE",
            "sortTypes": "-1",
            "filter": f"(SECURITY_CODE in ({code_list}))",
        }
        try:
            payload = ctx.client.get_json(
                f"{_HOST}{_ENDPOINT}",
                params=params,
                headers={"Referer": _REFERER},
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("业绩预告采集失败: %s", exc)
            return CollectResult(
                source_status=SourceStatus(source=self.name, ok=False, detail=str(exc))
            )

        result = (payload or {}).get("result") or {}
        rows = result.get("data") or []
        observations = self._parse_rows(rows)
        if not observations:
            return CollectResult(
                source_status=SourceStatus(
                    source=self.name, ok=True, detail="未获取到业绩预告"
                )
            )
        return CollectResult(
            observations=observations,
            source_status=SourceStatus(
                source=self.name, ok=True, detail=f"{len(observations)} 条预告"
            ),
        )

    def _parse_rows(self, rows: List[dict]) -> List[Observation]:
        now = datetime.now().isoformat(timespec="seconds")
        seen: set = set()
        observations: List[Observation] = []
        for row in rows:
            code = str(row.get("SECURITY_CODE") or "")
            if not code or code in seen:
                continue
            seen.add(code)
            name = COMPANIES.get(code, {}).get("name") or str(
                row.get("SECURITY_NAME_ABBR") or ""
            )
            period = _period_from_report_date(str(row.get("REPORT_DATE") or ""))
            if not period:
                continue
            amount = _midpoint(row.get("PREDICT_AMT_LOWER"), row.get("PREDICT_AMT_UPPER"))
            growth = _midpoint(row.get("ADD_AMP_LOWER"), row.get("ADD_AMP_UPPER"))
            if amount is not None:
                observations.append(Observation(
                    indicator_code="company_forecast_profit",
                    period=period,
                    period_type=PERIOD_FORECAST,
                    value=round(amount / 1e8, 2),
                    unit="亿",
                    source="东方财富",
                    source_url=f"{_HOST}{_ENDPOINT}",
                    tier=TIER_PROXY,
                    collected_at=now,
                    note=name,
                ))
            if growth is not None:
                observations.append(Observation(
                    indicator_code="company_forecast_profit_growth",
                    period=period,
                    period_type=PERIOD_FORECAST,
                    value=round(growth, 2),
                    unit="%",
                    source="东方财富",
                    source_url=f"{_HOST}{_ENDPOINT}",
                    tier=TIER_PROXY,
                    collected_at=now,
                    note=name,
                ))
        return observations


def _midpoint(lower: object, upper: object) -> Optional[float]:
    """取区间中值；只有单边时用单边。"""
    lo = _to_float(lower)
    hi = _to_float(upper)
    if lo is not None and hi is not None:
        return (lo + hi) / 2
    return lo if lo is not None else hi


def _period_from_report_date(raw: str) -> str:
    """把 2026-12-31 转成 2026Q4，便于展示与排序。"""
    if len(raw) < 10:
        return ""
    try:
        year = int(raw[:4])
        month = int(raw[5:7])
    except (TypeError, ValueError):
        return ""
    quarter = (month - 1) // 3 + 1
    if quarter < 1 or quarter > 4:
        return ""
    return f"{year}Q{quarter}"


def _to_float(raw: object) -> Optional[float]:
    if raw in (None, "-", ""):
        return None
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None
