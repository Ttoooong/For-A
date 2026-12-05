"""新浪财经 7x24 快讯数据源。

拉取新浪财经直播流，用 SEMI_KEYWORDS 过滤半导体相关快讯，
补充东财搜索之外的实时新闻覆盖。
"""

from __future__ import annotations

import html as html_lib
import logging
import re
from datetime import datetime
from typing import List

from .base import CollectContext, CollectResult, SemiSource
from .trendforce_news import TrendforceNewsSource
from ..models import News, SourceStatus
from ..taxonomy import match_semi_keywords

logger = logging.getLogger(__name__)

_FEED_URL = "https://zhibo.sina.com.cn/api/zhibo/feed"
_PARAMS = {
    "page": "1",
    "page_size": "100",
    "zhibo_id": "152",
    "tag_id": "0",
    "dire": "f",
    "dpc": "1",
}


class SinaNewsSource(SemiSource):
    """新浪财经 7x24 半导体快讯数据源。"""

    name = "sina_news"

    def run(self, ctx: CollectContext) -> CollectResult:
        try:
            payload = ctx.client.get_json(
                _FEED_URL,
                params=_PARAMS,
                headers={"Referer": "https://finance.sina.com.cn/7x24/"},
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("新浪快讯采集失败: %s", exc)
            return CollectResult(
                source_status=SourceStatus(source=self.name, ok=False, detail=str(exc))
            )
        items = (
            ((payload or {}).get("result") or {})
            .get("data", {})
            .get("feed", {})
            .get("list", [])
        )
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
    def _filter(items: List[dict]) -> List[News]:
        seen: set = set()
        news: List[News] = []
        for item in items:
            raw_text = str(item.get("rich_text") or "")
            title = _plain(raw_text)
            if not title or title in seen:
                continue
            matched = match_semi_keywords(title)
            if not matched:
                continue
            seen.add(title)
            news.append(News(
                title=title,
                url=str(item.get("docurl") or "https://finance.sina.com.cn/7x24/"),
                source="新浪财经",
                published_at=str(item.get("create_time") or "")
                or datetime.now().isoformat(timespec="seconds"),
                tags=matched,
                segment_codes=TrendforceNewsSource._match_segments(title),
            ))
        return news


def _plain(text: str) -> str:
    """去掉 HTML 标签与多余空白。"""
    text = re.sub(r"<[^>]+>", "", html_lib.unescape(text))
    return re.sub(r"\s+", " ", text).strip()
