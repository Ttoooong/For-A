"""中文财经快讯采集器（东财快讯 + 东财搜索 + 同花顺快讯）与东财公告。

三个中文源合并成一个采集器，按标题去重后只保留半导体相关条目：

* **东财快讯** ``newsapi.eastmoney.com/kuaixun/v1/getlist_102_ajaxResult_50_1_.html``
  返回的是 ``var ajaxResult={...}`` 这种 **JS 变量赋值**，不是纯 JSON，
  必须先剥掉 ``var ajaxResult=`` 前缀再 ``json.loads``。
* **东财搜索** ``search-api-web.eastmoney.com/search/jsonp`` 是 **JSONP**：
  回调名固定是 ``x``，返回 ``x({...})``，需要剥掉外层括号再解析。
  这是免费中文源里**唯一能按关键词过滤**的入口。
* **同花顺快讯** ``news.10jqka.com.cn/tapp/news/push/stock/`` 返回**真正的 JSON**，
  其中 ``source`` 字段是**原始发布方**（如「证券时报网」），不是聚合方名 ——
  这个字段要写进 ``source_name``，聚合方名放在 tier/tags 里。

公告单独成类（:class:`EastmoneyAnnouncementSource`）：它是上市公司层面的**官方披露**，
权威等级比快讯高一个级别，所以 tier 用 ``official``。
"""

from __future__ import annotations

import html as html_lib
import json
import logging
import re
from datetime import datetime
from typing import Dict, List, Optional, Tuple
from urllib.parse import quote

from ..models import TIER_INDUSTRY_PRESS, TIER_OFFICIAL, News
from ..taxonomy import COMPANIES, SEMI_KEYWORDS
from .base import CollectContext, CollectResult, SemiSource

logger = logging.getLogger(__name__)

#: 东财快讯。需要 ``Referer: https://kuaixun.eastmoney.com/``。
EM_KUAIXUN_URL = "https://newsapi.eastmoney.com/kuaixun/v1/getlist_102_ajaxResult_50_1_.html"
EM_KUAIXUN_REFERER = "https://kuaixun.eastmoney.com/"
#: 东财搜索（JSONP）。回调名固定为 ``x``。
EM_SEARCH_URL = "https://search-api-web.eastmoney.com/search/jsonp"
EM_SEARCH_REFERER = "https://so.eastmoney.com/"
#: 同花顺快讯。
THS_KUAIXUN_URL = "https://news.10jqka.com.cn/tapp/news/push/stock/"
#: 东财公告。
EM_ANN_URL = "https://np-anotice-stock.eastmoney.com/api/security/ann"

#: 东财搜索的默认关键词。半导体是核心词，其余补充几个高频相关词。
DEFAULT_KEYWORDS = ("半导体", "存储芯片", "晶圆")

#: 6 位 A 股代码。用于从正文里抽股票代码。
_STOCK_CODE_RE = re.compile(r"(?<![0-9])([0-9]{6})(?![0-9])")

#: 命中的关键词里，英文的按大小写不敏感处理。
_LATIN_KEYWORDS = {word for word in SEMI_KEYWORDS if word.isascii()}
_CJK_KEYWORDS = [word for word in SEMI_KEYWORDS if not word.isascii()]

#: taxonomy 里出现的公司名 -> 公司码，用于把新闻里的公司名映射成实体。
_COMPANY_NAMES: Dict[str, str] = {
    company.name: company.code for company in COMPANIES if company.name
}


def _clean(text: str) -> str:
    """去标签、解 HTML 实体、压空白。

    东财搜索的返回里标题被 ``<em>`` 高亮标签包着，必须先剥掉再入库。
    """
    without_tags = re.sub(r"<[^>]+>", "", text or "")
    return re.sub(r"\s+", " ", html_lib.unescape(without_tags)).strip()


def match_keywords(text: str) -> List[str]:
    """统计命中的半导体关键词。英文关键词忽略大小写。"""
    lowered = text.lower()
    hits: List[str] = []
    for word in _LATIN_KEYWORDS:
        if word.lower() in lowered:
            hits.append(word)
    for word in _CJK_KEYWORDS:
        if word in text:
            hits.append(word)
    return hits


def extract_entities(text: str) -> List[str]:
    """从正文里抽实体：6 位股票代码 + taxonomy 里已知的公司名。"""
    entities: List[str] = []
    for code in _STOCK_CODE_RE.findall(text):
        # 排除明显不是股票代码的（日期片段等）：A 股代码不以 0 开头之外都常见，
        # 这里只做去重，不做过度校验 —— 错的代码宁可让人工看一眼，也不要丢掉。
        if code not in entities:
            entities.append(code)
    for name, code in _COMPANY_NAMES.items():
        if name in text and code not in entities:
            entities.append(code)
    return entities


def _extract_search_articles(text: str) -> List[dict]:
    """从 JSONP 响应里取出 ``cmsArticleWebOld`` 文章列表。

    返回空列表表示响应不对（陈旧缓存 / 结构变化），调用方据此触发降级。
    """
    data = _strip_jsonp(text)
    if not isinstance(data, dict):
        return []
    result_block = data.get("result")
    if not isinstance(result_block, dict):
        return []
    articles = result_block.get("cmsArticleWebOld")
    if not isinstance(articles, list):
        return []
    return [row for row in articles if isinstance(row, dict)]


def _fetch_jsonp_via_urllib(url: str, timeout: float = 25.0) -> str:
    """用标准库 ``urllib.request`` 再取一次 JSONP。

    某些沙箱的出网代理会按 **TLS 指纹**做缓存：``requests``/``urllib3``
    的指纹命中了别的接口（东财搜索页自己的 JSONP 请求）的陈旧缓存，
    返回一个与关键词完全无关的响应（回调名变成 jQuery 生成的
    ``jQuery35108723733748578402_...``，结果集里是 ``passportWeb``）。
    ``urllib.request`` 的 TLS 指纹不同，能拿到正确响应。

    所以这里做成**降级**：只有当主通道返回的响应里找不到
    ``cmsArticleWebOld`` 时才启用，避免正常情况下多打一次请求。
    """
    import urllib.request

    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
            "Referer": EM_SEARCH_REFERER,
        },
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read().decode("utf-8", errors="ignore")


def _parse_em_kuaixun(payload: str) -> List[dict]:
    """解析东财快讯返回的 ``var ajaxResult={...}``。"""
    text = payload.strip()
    if not text:
        return []
    match = re.search(r"=\s*(\{.*\})\s*;?\s*$", text, re.S)
    if not match:
        return []
    try:
        data = json.loads(match.group(1))
    except json.JSONDecodeError as exc:
        logger.warning("东财快讯 JSON 解析失败: %s", exc)
        return []
    if not isinstance(data, dict):
        return []
    lives = data.get("LivesList")
    return lives if isinstance(lives, list) else []


def _strip_jsonp(text: str) -> Optional[dict]:
    """剥掉 JSONP 外层回调包装，返回内部 JSON 对象。"""
    stripped = (text or "").strip()
    if not stripped:
        return None
    start = stripped.find("(")
    end = stripped.rfind(")")
    if start < 0 or end <= start:
        return None
    try:
        return json.loads(stripped[start + 1:end])
    except json.JSONDecodeError as exc:
        logger.warning("JSONP 解析失败: %s", exc)
        return None


def _build_search_param(keyword: str, page_index: int, page_size: int) -> str:
    """构造东财搜索的 ``param`` 参数（URL 编码前的 JSON）。"""
    payload = {
        "uid": "",
        "keyword": keyword,
        "type": ["cmsArticleWebOld"],
        "client": "web",
        "clientVersion": "curr",
        "param": {
            "cmsArticleWebOld": {
                "searchScope": "default",
                "sort": "default",
                "pageIndex": page_index,
                "pageSize": page_size,
                "preTag": "<em>",
                "postTag": "</em>",
            }
        },
    }
    return json.dumps(payload, ensure_ascii=False)


def _parse_time(text: str) -> Optional[datetime]:
    """解析 ``2026-12-05 09:10:33`` 这类时间。"""
    text = (text or "").strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(text[: len(fmt) + 6], fmt)
        except ValueError:
            continue
    match = re.match(r"(\d{4})-(\d{2})-(\d{2})", text)
    if match:
        try:
            return datetime(*(int(part) for part in match.groups()))
        except ValueError:
            return None
    return None


class EastmoneyNewsSource(SemiSource):
    """中文财经快讯合并源：东财快讯 + 东财关键词搜索 + 同花顺快讯。"""

    name = "eastmoney_news"
    tier = TIER_INDUSTRY_PRESS

    def collect(self, ctx: CollectContext) -> CollectResult:
        result = CollectResult(source_name=self.name, tier=self.tier)
        try:
            return self._collect(ctx, result)
        except Exception as exc:  # noqa: BLE001 —— 单源失败必须被隔离
            logger.warning("东财快讯采集失败: %s", exc)
            result.ok = False
            result.error = f"东财快讯采集异常: {exc}"
            return result

    def _collect(self, ctx: CollectContext, result: CollectResult) -> CollectResult:
        items: List[dict] = []
        items.extend(self._fetch_em_kuaixun(ctx))
        items.extend(self._fetch_em_search(ctx))
        items.extend(self._fetch_ths_kuaixun(ctx))

        seen_titles = set()
        seen_ids = set()
        published_count = 0
        for item in items:
            title = _clean(item.get("title", ""))
            if not title:
                continue
            body = _clean(item.get("body", ""))
            # 去重：先按标题，再按 id
            if title in seen_titles:
                continue
            keywords = match_keywords(f"{title} {body}")
            if not keywords:
                # 与半导体无关的条目直接丢弃
                continue
            seen_titles.add(title)
            news_id = str(item.get("id") or "")
            if not news_id:
                news_id = str(abs(hash(title)) % (10**16))
            # id 前缀源名，避免不同源之间撞号
            full_id = f"{self.name}:{news_id}"
            if full_id in seen_ids:
                continue
            seen_ids.add(full_id)
            published_count += 1
            result.news.append(
                News(
                    id=full_id,
                    title=title,
                    body=body,
                    url=item.get("url", ""),
                    published_at=item.get("published_at"),
                    source_name=item.get("source_name", "") or "东方财富",
                    tier=TIER_INDUSTRY_PRESS,
                    tags=",".join(keywords),
                    entities=",".join(extract_entities(f"{title} {body}")),
                    relevance=float(len(keywords)),
                )
            )

        result.ok = published_count > 0
        if not result.ok:
            result.error = "未采集到任何半导体相关的快讯（三个中文源都没有命中关键词的条目）"
        return result

    # ------------------------------------------------------------ 各源拉取

    def _fetch_em_kuaixun(self, ctx: CollectContext) -> List[dict]:
        """东财快讯。"""
        try:
            payload = ctx.http.get_text(
                EM_KUAIXUN_URL,
                encoding="utf-8",
                headers={"Referer": EM_KUAIXUN_REFERER},
            )
        except Exception as exc:  # noqa: BLE001 —— 单个源失败不影响其它源
            logger.warning("东财快讯抓取失败: %s", exc)
            return []
        ctx.capture("eastmoney_news_kuaixun", payload)
        items: List[dict] = []
        for row in _parse_em_kuaixun(payload):
            title = _clean(str(row.get("title") or ""))
            digest = _clean(str(row.get("digest") or ""))
            items.append(
                {
                    "id": str(row.get("newsid") or row.get("id") or ""),
                    "title": title,
                    "body": digest,
                    "url": str(row.get("url_w") or row.get("url_m") or ""),
                    "published_at": _parse_time(str(row.get("showtime") or "")),
                    "source_name": "东方财富",
                }
            )
        return items

    def _fetch_em_search(self, ctx: CollectContext) -> List[dict]:
        """东财关键词搜索（JSONP）。"""
        keywords = ctx.hosts.get("news_keywords") or list(DEFAULT_KEYWORDS)
        items: List[dict] = []
        for keyword in keywords:
            param = _build_search_param(str(keyword), 1, 20)
            url = f"{EM_SEARCH_URL}?cb=x&param={quote(param)}"
            try:
                text = ctx.http.get_text(
                    url, encoding="utf-8", headers={"Referer": EM_SEARCH_REFERER}
                )
            except Exception as exc:  # noqa: BLE001 —— 单个关键词失败不影响其它关键词
                logger.warning("东财搜索抓取失败 %s: %s", keyword, exc)
                continue
            articles = _extract_search_articles(text)
            if not articles:
                # 主通道命中了出网代理的陈旧缓存，换 TLS 指纹再试一次
                try:
                    text = _fetch_jsonp_via_urllib(url)
                except Exception as exc:  # noqa: BLE001 —— 降级失败就放弃该关键词
                    logger.warning("东财搜索降级请求失败 %s: %s", keyword, exc)
                    continue
                articles = _extract_search_articles(text)
                if not articles:
                    logger.warning("东财搜索未取到 cmsArticleWebOld 结果: %s", keyword)
                    continue
            ctx.capture(f"eastmoney_news_search_{keyword}", text)
            for row in articles:
                if not isinstance(row, dict):
                    continue
                items.append(
                    {
                        "id": str(row.get("code") or ""),
                        "title": _clean(str(row.get("title") or "")),
                        "body": _clean(str(row.get("content") or "")),
                        "url": str(row.get("url") or ""),
                        "published_at": _parse_time(str(row.get("date") or "")),
                        "source_name": str(row.get("mediaName") or "") or "东方财富",
                    }
                )
        return items

    def _fetch_ths_kuaixun(self, ctx: CollectContext) -> List[dict]:
        """同花顺快讯。"""
        params = {"page": "1", "tag": "", "track": "website", "pagesize": "50"}
        try:
            payload = ctx.http.get_json(
                THS_KUAIXUN_URL, params=params, headers={"Referer": "https://news.10jqka.com.cn/"}
            )
        except Exception as exc:  # noqa: BLE001 —— 单个源失败不影响其它源
            logger.warning("同花顺快讯抓取失败: %s", exc)
            return []
        ctx.capture("eastmoney_news_ths", json.dumps(payload, ensure_ascii=False)[:200000])
        if not isinstance(payload, dict):
            return []
        data = payload.get("data")
        if not isinstance(data, dict):
            return []
        entries = data.get("list")
        if not isinstance(entries, list):
            return []
        items: List[dict] = []
        for row in entries:
            if not isinstance(row, dict):
                continue
            published = None
            ctime = str(row.get("ctime") or "")
            if ctime.isdigit():
                try:
                    published = datetime.fromtimestamp(int(ctime))
                except (ValueError, OSError, OverflowError):
                    published = None
            # 同花顺的 source 字段是**原始发布方**（如「证券时报网」），
            # 聚合方是同花顺 —— 前者写进 source_name，后者进 tags。
            publisher = str(row.get("source") or "").strip()
            items.append(
                {
                    "id": str(row.get("id") or row.get("seq") or ""),
                    "title": _clean(str(row.get("title") or "")),
                    "body": _clean(str(row.get("digest") or row.get("short") or "")),
                    "url": str(row.get("url") or ""),
                    "published_at": published,
                    "source_name": publisher or "同花顺",
                    "aggregator": "同花顺",
                }
            )
        return items


class EastmoneyAnnouncementSource(SemiSource):
    """东财上市公司公告（官方披露）。"""

    name = "eastmoney_ann"
    tier = TIER_OFFICIAL

    #: 公告详情页地址模板。``art_code`` 形如 ``AN202611301832218992``。
    DETAIL_URL = "https://data.eastmoney.com/notices/detail/{code}/{stock_code}.html"

    def collect(self, ctx: CollectContext) -> CollectResult:
        result = CollectResult(source_name=self.name, tier=self.tier)
        try:
            return self._collect(ctx, result)
        except Exception as exc:  # noqa: BLE001 —— 单源失败必须被隔离
            logger.warning("东财公告采集失败: %s", exc)
            result.ok = False
            result.error = f"东财公告采集异常: {exc}"
            return result

    def _collect(self, ctx: CollectContext, result: CollectResult) -> CollectResult:
        # 关注的股票清单由调用方通过 ctx.hosts["codes"] 传入
        codes = ctx.hosts.get("codes") or []
        if not codes:
            result.ok = False
            result.error = "未配置关注股票清单（ctx.hosts['codes']），东财公告无从采集"
            return result

        published_count = 0
        for code in codes:
            digits = str(code).split(".")[0]
            params = {
                "sr": "-1",
                "page_size": "20",
                "page_index": "1",
                "ann_type": "A",
                "client_source": "web",
                "stock_list": digits,
            }
            try:
                payload = ctx.http.get_json(EM_ANN_URL, params=params)
            except Exception as exc:  # noqa: BLE001 —— 单只股票失败不影响其它
                logger.warning("东财公告抓取失败 %s: %s", digits, exc)
                continue
            ctx.capture(f"eastmoney_ann_{digits}", json.dumps(payload, ensure_ascii=False)[:200000])
            if not isinstance(payload, dict):
                continue
            data = payload.get("data")
            if not isinstance(data, dict):
                continue
            entries = data.get("list")
            if not isinstance(entries, list):
                continue
            for row in entries:
                if not isinstance(row, dict):
                    continue
                title = _clean(str(row.get("title") or row.get("title_ch") or ""))
                if not title:
                    continue
                art_code = str(row.get("art_code") or "")
                columns = row.get("columns")
                column_names = []
                if isinstance(columns, list):
                    column_names = [
                        _clean(str(item.get("column_name") or ""))
                        for item in columns
                        if isinstance(item, dict)
                    ]
                codes_info = row.get("codes")
                stock_name = ""
                if isinstance(codes_info, list) and codes_info:
                    first = codes_info[0]
                    if isinstance(first, dict):
                        stock_name = str(first.get("short_name") or "")
                published = _parse_time(str(row.get("notice_date") or row.get("display_time") or ""))
                url = self.DETAIL_URL.format(code=art_code, stock_code=digits)
                # tags 里带上公告类别（column_name），便于按类别筛选
                tags = ",".join([item for item in column_names if item])
                result.news.append(
                    News(
                        id=f"{self.name}:{art_code}",
                        title=title,
                        body="",
                        url=url,
                        published_at=published,
                        source_name=stock_name or "东方财富",
                        tier=TIER_OFFICIAL,
                        tags=tags,
                        entities=digits,
                        relevance=float(len(column_names)),
                    )
                )
                published_count += 1

        result.ok = published_count > 0
        if not result.ok:
            result.error = "未取到任何上市公司公告"
        return result
