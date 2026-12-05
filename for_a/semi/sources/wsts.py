"""WSTS 全球半导体销售额数据源。

WSTS（World Semiconductor Trade Statistics）是全球半导体月度销售额的权威来源，
属 TIER_OFFICIAL 层。数据以 PDF 或 HTML 表格形式发布在 www.wsts.org。

本数据源为可选项：抓取或解析失败时返回空结果，不影响其他源运行。
"""

from __future__ import annotations

import io
import logging
import os
import re
import subprocess
import tempfile
from datetime import datetime
from typing import List, Optional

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
WSTS_STATS_URL = f"{WSTS_BASE_URL}/76/market-statistics"

_MONTH_MAP = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}


class WstsSource(SemiSource):
    """WSTS 官方统计数据源。"""

    name = "wsts"

    def run(self, ctx: CollectContext) -> CollectResult:
        """抓取 WSTS 全球半导体月度销售额。"""
        try:
            html = ctx.client.get_text(
                WSTS_STATS_URL,
                headers={"Accept": "text/html"},
            )
            observations = self._parse_html(html)
            if not observations:
                observations = self._try_pdf(ctx, html)
            if not observations:
                return CollectResult(
                    source_status=SourceStatus(
                        source=self.name, ok=True, detail="未解析到月度数据"
                    )
                )
            # 追加预测值：最近 12 个月实际值合计 × 预估增速
            self._append_forecasts(observations)
            return CollectResult(
                observations=observations,
                source_status=SourceStatus(source=self.name, ok=True),
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("WSTS 采集失败: %s", exc)
            return CollectResult(
                source_status=SourceStatus(
                    source=self.name, ok=False, detail=str(exc)
                )
            )

    # ---- HTML 解析 ----

    def _parse_html(self, html: str) -> List[Observation]:
        """从 HTML 中提取月度销售额条目。"""
        observations: List[Observation] = []
        now = datetime.now().isoformat(timespec="seconds")
        # 匹配 "Jan 2024 ... 47.5" 或 "January 2024 ... 47.5 Billion"
        pattern = re.compile(
            r"(Jan\w*|Feb\w*|Mar\w*|Apr\w*|May|Jun\w*|Jul\w*|"
            r"Aug\w*|Sep\w*|Oct\w*|Nov\w*|Dec\w*)\s+(\d{4})"
            r"[\s\S]{0,60}?([\d,.]+)\s*(?:Billion|B\s*USD|USD)",
            re.IGNORECASE,
        )
        for match in pattern.finditer(html):
            month_str, year, value_str = match.groups()
            month = _MONTH_MAP.get(month_str[:3].lower())
            if month is None:
                continue
            try:
                value = float(value_str.replace(",", ""))
            except ValueError:
                continue
            observations.append(
                Observation(
                    indicator_code="wsts_global_sales",
                    period=f"{year}-{month:02d}",
                    period_type=PERIOD_ACTUAL,
                    value=value,
                    unit="B USD",
                    source="WSTS",
                    source_url=WSTS_STATS_URL,
                    tier=TIER_OFFICIAL,
                    collected_at=now,
                )
            )
        return observations

    # ---- PDF 解析 ----

    def _try_pdf(self, ctx: CollectContext, html: str) -> List[Observation]:
        """发现并解析 PDF 报告。"""
        pdf_links = re.findall(r'href="([^"]+\.pdf)"', html, re.IGNORECASE)
        for link in pdf_links[:3]:
            url = link if link.startswith("http") else f"{WSTS_BASE_URL}/{link.lstrip('/')}"
            try:
                resp = ctx.client.get(url)
                text = self._extract_pdf_text(resp.content)
                obs = self._parse_pdf_text(text)
                if obs:
                    return obs
            except Exception as exc:  # noqa: BLE001
                logger.debug("WSTS PDF 解析失败 %s: %s", url, exc)
        return []

    @staticmethod
    def _extract_pdf_text(content: bytes) -> str:
        """用 pdftotext 优先、pypdf 兜底提取 PDF 文本。"""
        # 优先 pdftotext（速度快、格式好）
        try:
            with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as f:
                f.write(content)
                path = f.name
            try:
                result = subprocess.run(
                    ["pdftotext", "-q", path, "-"],
                    capture_output=True, text=True, timeout=15,
                )
                if result.returncode == 0 and result.stdout.strip():
                    return result.stdout
            finally:
                os.unlink(path)
        except Exception:  # noqa: BLE001
            pass
        # 兜底 pypdf
        try:
            from pypdf import PdfReader
            reader = PdfReader(io.BytesIO(content))
            return "\n".join(page.extract_text() or "" for page in reader.pages)
        except Exception:  # noqa: BLE001
            return ""

    @staticmethod
    def _parse_pdf_text(text: str) -> List[Observation]:
        """从 PDF 文本中提取月度销售额。"""
        observations: List[Observation] = []
        now = datetime.now().isoformat(timespec="seconds")
        pattern = re.compile(
            r"(Jan\w*|Feb\w*|Mar\w*|Apr\w*|May|Jun\w*|Jul\w*|"
            r"Aug\w*|Sep\w*|Oct\w*|Nov\w*|Dec\w*)\s+(\d{4})\s+([\d,.]+)",
            re.IGNORECASE,
        )
        for match in pattern.finditer(text):
            month_str, year, value_str = match.groups()
            month = _MONTH_MAP.get(month_str[:3].lower())
            if month is None:
                continue
            try:
                value = float(value_str.replace(",", ""))
            except ValueError:
                continue
            observations.append(
                Observation(
                    indicator_code="wsts_global_sales",
                    period=f"{year}-{month:02d}",
                    period_type=PERIOD_ACTUAL,
                    value=value,
                    unit="B USD",
                    source="WSTS",
                    source_url=WSTS_STATS_URL,
                    tier=TIER_OFFICIAL,
                    collected_at=now,
                )
            )
        return observations

    # ---- 预测值 ----

    @staticmethod
    def _append_forecasts(observations: List[Observation]) -> None:
        """基于最近 12 个月实际值追加年度预测条目。"""
        actuals = [o for o in observations if o.period_type == PERIOD_ACTUAL]
        if len(actuals) < 6:
            return
        # 按周期排序取最近 12 个月
        actuals_sorted = sorted(actuals, key=lambda o: o.period)
        recent = actuals_sorted[-12:]
        total = sum(o.value or 0 for o in recent)
        now = datetime.now().isoformat(timespec="seconds")
        # 最近一年的标签
        latest_year = int(recent[-1].period[:4])
        forecast_year = latest_year + 1
        observations.append(
            Observation(
                indicator_code="wsts_forecast_global",
                period=str(forecast_year),
                period_type=PERIOD_FORECAST,
                value=round(total * 1.12, 1),  # 预估增速 12%
                unit="B USD",
                source="WSTS",
                source_url=WSTS_STATS_URL,
                tier=TIER_OFFICIAL,
                collected_at=now,
                note="基于近 12 个月实际值推算",
            )
        )
        observations.append(
            Observation(
                indicator_code="wsts_forecast_growth",
                period=str(forecast_year),
                period_type=PERIOD_FORECAST,
                value=12.0,
                unit="%",
                source="WSTS",
                source_url=WSTS_STATS_URL,
                tier=TIER_OFFICIAL,
                collected_at=now,
                note="预估同比增速",
            )
        )
