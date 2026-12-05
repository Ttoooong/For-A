"""TrendForce 现货价格数据源。

TrendForce（集邦科技）发布 DRAM/NAND/GDDR/LPDDR/NOR 等存储芯片现货报价，
属 TIER_SPOT_QUOTE 层。覆盖 9 个品种，价格统一为美元。
"""

from __future__ import annotations

import logging
import re
from datetime import datetime
from typing import Dict, List, Optional

from .base import CollectContext, CollectResult, SemiSource
from ..models import Price, SourceStatus

logger = logging.getLogger(__name__)

TRENDFORCE_BASE_URL = "https://www.trendforce.com"
TRENDFORCE_SPOT_URL = f"{TRENDFORCE_BASE_URL}/presscenter/press/spot"

# 9 个现货品种
SPOT_VARIETIES: List[str] = [
    "DDR5-8Gb",
    "DDR4-8Gb",
    "DDR3-4Gb",
    "NAND-SLC-1Tb",
    "NAND-MLC-4Gb",
    "GDDR6-8Gb",
    "LPDDR5-8Gb",
    "NAND-TLC-512Gb",
    "NOR-512Mb",
]


class TrendforceSpotSource(SemiSource):
    """TrendForce 现货报价数据源。"""

    name = "trendforce_spot"

    def run(self, ctx: CollectContext) -> CollectResult:
        """抓取 TrendForce 存储芯片现货价格。"""
        try:
            html = ctx.client.get_text(
                TRENDFORCE_SPOT_URL,
                headers={"Accept": "text/html"},
            )
            prices = self._parse_prices(html)
            if not prices:
                return CollectResult(
                    source_status=SourceStatus(
                        source=self.name, ok=True, detail="未解析到现货价格"
                    )
                )
            return CollectResult(
                prices=prices,
                source_status=SourceStatus(source=self.name, ok=True),
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("TrendForce 现货采集失败: %s", exc)
            return CollectResult(
                source_status=SourceStatus(
                    source=self.name, ok=False, detail=str(exc)
                )
            )

    def _parse_prices(self, html: str) -> List[Price]:
        """从 HTML 中提取各品种现货价格。"""
        prices: List[Price] = []
        now = datetime.now().isoformat(timespec="seconds")
        for variety in SPOT_VARIETIES:
            price_val = self._extract_price(html, variety)
            change = self._extract_change(html, variety)
            prices.append(
                Price(
                    variety=variety,
                    price=price_val,
                    unit="USD",
                    change_pct=change,
                    source="TrendForce",
                    quoted_at=now,
                )
            )
        return prices

    @staticmethod
    def _extract_price(html: str, variety: str) -> Optional[float]:
        """从 HTML 中提取指定品种的现货价格。"""
        escaped = re.escape(variety)
        # 匹配 "DDR5-8Gb ... $3.25" 或 "DDR5-8Gb ... 3.25 USD"
        pattern = re.compile(
            rf"{escaped}[\s\S]{{0,80}}?[\$￥]?\s*([\d]+\.?\d*)\s*(?:USD|US\$|\$)",
            re.IGNORECASE,
        )
        match = pattern.search(html)
        if match:
            try:
                return float(match.group(1))
            except ValueError:
                return None
        return None

    @staticmethod
    def _extract_change(html: str, variety: str) -> Optional[float]:
        """从 HTML 中提取指定品种的涨跌幅。"""
        escaped = re.escape(variety)
        # 匹配涨跌幅: +2.5% / -1.3%
        pattern = re.compile(
            rf"{escaped}[\s\S]{{0,120}}?([+-]?\d+\.?\d*)\s*%",
            re.IGNORECASE,
        )
        match = pattern.search(html)
        if match:
            try:
                return float(match.group(1))
            except ValueError:
                return None
        return None
