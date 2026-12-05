"""东方财富半导体新闻数据源。

从东财搜索接口获取半导体相关新闻/公告，用 SEMI_KEYWORDS 过滤，
生成 News 对象。
"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime
from typing import List, Optional

from .base import CollectContext, CollectResult, SemiSource
from ..models import News, SourceStatus
from ..taxonomy import SEMI_KEYWORDS

logger = logging.getLogger(__name__)

_DEFAULT_HOST = "https://search-api-web.eastmoney.com"
_DEFAULT_MIRROR = "https://searchapi.eastmoney.com"
_ENDPOINT = "/search/jsonp"
_REFERER = "https://so.eastmoney.com/"


class NewsSource(SemiSource):
    """东方财富半导体新闻数据源。"""

    name = "news"

    def run(self, ctx: CollectContext) -> CollectResult:
        """搜索半导体相关新闻并用关键词过滤。"""
        try:
            host = ctx.host_map.get("news", _DEFAULT_HOST)
            mirror = ctx.mirror_map.get("news", _DEFAULT_MIRROR)
            news_list: List[News] = []
            # 取前几个关键词进行搜索
            for keyword in SEMI_KEYWORDS[:8]:
                items = self._search(ctx, host, mirror, keyword)
                for item in items:
                    news_list.append(item)
                if len(news_list) >= 50:
                    break
            # 去重
            seen = set()
            deduped: List[News] = []
            for n in news_list:
                if n.url in seen:
                    continue
                seen.add(n.url)
                deduped.append(n)
            if not deduped:
                return CollectResult(
                    source_status=SourceStatus(
                        source=self.name, ok=True, detail="未搜索到半导体新闻"
                    )
                )
            return CollectResult(
                news=deduped,
                source_status=SourceStatus(source=self.name, ok=True),
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("东财新闻采集失败: %s", exc)
            return CollectResult(
                source_status=SourceStatus(
                    source=self.name, ok=False, detail=str(exc)
                )
            )

    def _search(
        self,
        ctx: CollectContext,
        host: str,
        mirror: str,
        keyword: str,
    ) -> List[News]:
        """调用东财搜索接口，返回新闻列表。"""
        param = json.dumps({
            "keyword": keyword,
            "type": "cmsArticleWebOld",
            "pageIndex": 1,
            "pageSize": 10,
            "extra": "",
        })
        params = {"cb": "jQuery_callback", "param": param}
        for base_url in (host, mirror):
            try:
                text = ctx.client.get_text(
                    f"{base_url}{_ENDPOINT}",
                    params=params,
                    headers={"Referer": _REFERER},
                )
                payload = self._parse_jsonp(text)
                return self._parse_articles(payload, keyword)
            except Exception as exc:  # noqa: BLE001
                logger.debug("东财搜索 %s 镜像 %s 失败: %s", keyword, base_url, exc)
        return []

    @staticmethod
    def _parse_jsonp(text: str) -> dict:
        """解析 JSONP 响应，剥离回调包裹。"""
        start = text.find("(")
        end = text.rfind(")")
        if start >= 0 and end > start:
            return json.loads(text[start + 1:end])
        return json.loads(text)

    @staticmethod
    def _parse_articles(payload: dict, keyword: str) -> List[News]:
        """从搜索结果中提取新闻。"""
        news_list: List[News] = []
        data = payload.get("Data") or payload.get("data") or {}
        items = data.get("List") or data.get("list") or []
        if not items and isinstance(data, list):
            items = data
        for item in items:
            if not isinstance(item, dict):
                continue
            title = item.get("Title") or item.get("title") or ""
            url = item.get("Url") or item.get("url") or ""
            pub_date = item.get("Date") or item.get("date") or ""
            if not title:
                continue
            news_list.append(News(
                title=title,
                url=url,
                source="东方财富",
                published_at=pub_date or datetime.now().isoformat(timespec="seconds"),
                tags=[keyword],
            ))
        return news_list
