"""TrendForce 产业新闻数据源。

从 TrendForce（集邦科技）抓取半导体产业新闻，生成 News 对象，
并基于新闻关键词分析生成产业趋势观测值（TIER_INDUSTRY_PRESS）。
"""

from __future__ import annotations

import logging
import re
from datetime import datetime
from typing import List, Optional

from .base import CollectContext, CollectResult, SemiSource
from ..models import (
    News,
    Observation,
    PERIOD_ACTUAL,
    SourceStatus,
    TIER_INDUSTRY_PRESS,
)

logger = logging.getLogger(__name__)

TRENDFORCE_BASE_URL = "https://www.trendforce.com"
TRENDFORCE_NEWS_URL = f"{TRENDFORCE_BASE_URL}/news/"

# 新闻关键词 -> 产业链环节码
_SEGMENT_KEYWORDS = {
    "DRAM": ["foundry_memory"],
    "DDR": ["foundry_memory"],
    "NAND": ["foundry_memory"],
    "HBM": ["foundry_memory", "terminal_ai"],
    "AI": ["terminal_ai"],
    "GPU": ["terminal_ai", "design_logic"],
    "foundry": ["foundry_logic"],
    "packaging": ["osat_advanced"],
    "etch": ["equipment_etch"],
    "litho": ["equipment_litho"],
    "wafer": ["material_silicon"],
    "power": ["design_power"],
    "IGBT": ["design_power"],
    "SiC": ["design_power"],
    "GaN": ["design_power"],
}


class TrendforceNewsSource(SemiSource):
    """TrendForce 产业新闻数据源。"""

    name = "trendforce_news"

    def run(self, ctx: CollectContext) -> CollectResult:
        """抓取 TrendForce 半导体产业新闻。"""
        try:
            html = ctx.client.get_text(
                TRENDFORCE_NEWS_URL,
                headers={"Accept": "text/html"},
            )
            news_list = self._parse_news(html)
            observations = self._news_to_observations(news_list)
            if not news_list:
                return CollectResult(
                    source_status=SourceStatus(
                        source=self.name, ok=True, detail="未解析到新闻"
                    )
                )
            return CollectResult(
                news=news_list,
                observations=observations,
                source_status=SourceStatus(source=self.name, ok=True),
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("TrendForce 新闻采集失败: %s", exc)
            return CollectResult(
                source_status=SourceStatus(
                    source=self.name, ok=False, detail=str(exc)
                )
            )

    def _parse_news(self, html: str) -> List[News]:
        """从新闻列表页提取文章链接与标题。"""
        news_list: List[News] = []
        pattern = re.compile(
            r'href="(https://www\.trendforce\.com/news/(\d{4})/(\d{2})/(\d{2})/[^"#]+)"',
            re.IGNORECASE,
        )
        seen_urls = set()
        for match in pattern.finditer(html):
            url, year, month, day = match.group(1), match.group(2), match.group(3), match.group(4)
            if url in seen_urls:
                continue
            # 标题在链接后的 h3/h4 中
            tail = html[match.end(): match.end() + 1200]
            title_match = re.search(r"<h[34][^>]*>([\s\S]*?)</h[34]>", tail)
            if not title_match:
                continue
            title = re.sub(r"<[^>]+>", " ", title_match.group(1))
            title = re.sub(r"\s+", " ", title).strip()
            if len(title) < 8 or "{{" in title or "$item" in title:
                continue
            segment_codes = self._match_segments(title)
            news_list.append(
                News(
                    title=title,
                    url=url,
                    source="TrendForce",
                    published_at=f"{year}-{month}-{day}T00:00:00",
                    tags=self._extract_tags(title),
                    segment_codes=segment_codes,
                )
            )
            seen_urls.add(url)
            if len(news_list) >= 40:
                break
        return news_list

    @staticmethod
    def _is_semi_related(title: str) -> bool:
        """判断标题是否与半导体相关。"""
        semi_hints = (
            "semiconductor", "chip", "DRAM", "NAND", "HBM", "wafer",
            "foundry", "packaging", "etch", "litho", "GPU", "memory",
            "power", "IGBT", "SiC", "GaN", "IC", "EDA",
        )
        lower = title.lower()
        return any(hint.lower() in lower for hint in semi_hints)

    @staticmethod
    def _match_segments(title: str) -> List[str]:
        """根据标题关键词匹配产业链环节。"""
        segments: List[str] = []
        for keyword, segs in _SEGMENT_KEYWORDS.items():
            if keyword.lower() in title.lower():
                for seg in segs:
                    if seg not in segments:
                        segments.append(seg)
        return segments

    @staticmethod
    def _extract_tags(title: str) -> List[str]:
        """从标题中提取标签。"""
        tags: List[str] = []
        for keyword in _SEGMENT_KEYWORDS:
            if keyword.lower() in title.lower():
                tags.append(keyword)
        return tags

    @staticmethod
    def _news_to_observations(news_list: List[News]) -> List[Observation]:
        """从新闻集合生成产业趋势观测值。"""
        observations: List[Observation] = []
        now = datetime.now().isoformat(timespec="seconds")
        period = datetime.now().strftime("%Y-%m")
        # 统计各环节新闻热度，生成热度观测值
        segment_counts: dict = {}
        for n in news_list:
            for seg in n.segment_codes:
                segment_counts[seg] = segment_counts.get(seg, 0) + 1
        for seg, count in segment_counts.items():
            observations.append(
                Observation(
                    indicator_code=f"news_heat_{seg}",
                    period=period,
                    period_type=PERIOD_ACTUAL,
                    value=float(count),
                    unit="条",
                    source="TrendForce",
                    source_url=TRENDFORCE_NEWS_URL,
                    tier=TIER_INDUSTRY_PRESS,
                    collected_at=now,
                    note=f"{seg} 环节新闻热度",
                )
            )
        return observations
