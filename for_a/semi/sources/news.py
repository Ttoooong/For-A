"""东方财富 7x24 快讯数据源。

从东财快讯接口拉取最新财经快讯，用 SEMI_KEYWORDS 过滤半导体相关条目，
与新浪快讯、TrendForce 新闻形成互补。
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import List

from .base import CollectContext, CollectResult, SemiSource
from .trendforce_news import TrendforceNewsSource
from ..models import News, SourceStatus
from ..taxonomy import match_semi_keywords

logger = logging.getLogger(__name__)

_KUAIXUN_URL = (
    "https://newsapi.eastmoney.com/kuaixun/v1/"
    "getlist_102_ajaxResult_50_1_.html"
)
_REFERER = "https://finance.eastmoney.com/"


class NewsSource(SemiSource):
    """东方财富快讯数据源。"""

    name = "news"

    def run(self, ctx: CollectContext) -> CollectResult:
        try:
            text = ctx.client.get_text(
                _KUAIXUN_URL,
                headers={"Referer": _REFERER},
            )
            payload = self._parse_js(text)
        except Exception as exc:  # noqa: BLE001
            logger.warning("东财快讯采集失败: %s", exc)
            return CollectResult(
                source_status=SourceStatus(source=self.name, ok=False, detail=str(exc))
            )
        items = payload.get("LivesList") or []
        news = self._filter(items)
        if not news:
            return CollectResult(
                source_status=SourceStatus(
                    source=self.name, ok=True, detail="未匹配到半导体快讯"
                )
            )
        return CollectResult(
            news=news,
            source_status=SourceStatus(
                source=self.name, ok=True, detail=f"{len(news)} 条快讯"
            ),
        )

    @staticmethod
    def _parse_js(text: str) -> dict:
        """解析 var ajaxResult={...}; 形式的响应。"""
        start = text.find("{")
        end = text.rfind("}")
        if start < 0 or end <= start:
            return {}
        return json.loads(text[start:end + 1])

    @staticmethod
    def _filter(items: List[dict]) -> List[News]:
        seen: set = set()
        news: List[News] = []
        for item in items:
            title = str(item.get("title") or "").strip()
            if not title or title in seen:
                continue
            haystack = title + " " + str(item.get("digest") or "")
            matched = match_semi_keywords(haystack)
            if not matched:
                continue
            seen.add(title)
            news.append(News(
                title=title,
                url=str(item.get("url_w") or item.get("url_unique") or ""),
                source="东方财富",
                published_at=str(item.get("showtime") or "")
                or datetime.now().isoformat(timespec="seconds"),
                tags=matched,
                segment_codes=TrendforceNewsSource._match_segments(title),
            ))
        return news
