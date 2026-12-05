"""半导体产业情报看板的数据访问层。

把「从库里取数 + 补上可信度标签」的活儿集中在这里，让 ``app.py`` 只管路由与渲染。

这一层最重要的职责是**不让薄数据看起来像厚数据**：
* 每个指标都带上来源层级（tier）与序列覆盖区间；
* 序列不足 3 期时显式标记「数据积累中」；
* 不可得的指标单独成一组，不混进正常表格里。

所有返回给 API 的结构都是纯 dict/list —— ``sqlite3.Row`` 不能直接 JSON 序列化。
"""

from __future__ import annotations

import logging
import re
import sqlite3
import threading
from datetime import datetime
from typing import Any, Dict, List, Optional

from ..models import (
    LINKAGE_BENEFICIARY,
    LINKAGE_BENCHMARK,
    LINKAGE_COST_BEARER,
    LINKAGE_EXPOSURE,
    PERIOD_ACTUAL,
    PERIOD_FORECAST,
    TIER_UNAVAILABLE,
)
from ..report import LINKAGE_LABELS, TIER_LABELS
from ..rules import SEMI_RULE_NAMES, build_semi_rule
from ..rules.base import SemiRuleContext, streak_direction
from ..storage import SemiStorage

logger = logging.getLogger(__name__)

#: 关联类型的中文名（与日报共用一份，避免两处说法不一致）。
LINKAGE_LABELS = dict(LINKAGE_LABELS)

#: 序列长度低于此值时，界面必须显式提示「数据积累中 / 仅供参考」。
MIN_SERIES_LENGTH = 3

#: 关联类型的展示顺序：受益在前，承压在后。
LINKAGE_ORDER: Dict[str, int] = {
    LINKAGE_BENEFICIARY: 0,
    LINKAGE_EXPOSURE: 1,
    LINKAGE_BENCHMARK: 2,
    LINKAGE_COST_BEARER: 3,
}


def tier_label(tier: str) -> str:
    """来源层级的中文名。"""
    return TIER_LABELS.get(tier, tier)


def row_to_dict(row: Optional[sqlite3.Row]) -> Optional[dict]:
    """``sqlite3.Row`` 转普通 dict。``None`` 原样返回。"""
    if row is None:
        return None
    return {key: row[key] for key in row.keys()}


def rows_to_dicts(rows: List[sqlite3.Row]) -> List[dict]:
    """批量转换。"""
    return [row_to_dict(row) for row in rows]


def coverage_text(count: int, first: str, last: str) -> str:
    """序列覆盖区间的展示文本，例如 ``3 期 · 覆盖 2026-12-01 ~ 2026-12-03``。"""
    if not count:
        return "序列 0 期 · 覆盖 —"
    span = f"{first} ~ {last}" if first and last else (first or last or "—")
    return f"序列 {count} 期 · 覆盖 {span}"


def _escape_html(text: str) -> str:
    """HTML 转义。"""
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&#39;")
    )


def _inline(text: str) -> str:
    """行内 Markdown（链接、加粗、行内代码）转 HTML。"""
    out = _escape_html(text)
    # 行内代码
    out = re.sub(r"`([^`]+)`", r"<code>\1</code>", out)
    # 链接：[文字](地址)
    out = re.sub(
        r"\[([^\]]+)\]\((https?://[^)\s]+)\)",
        r'<a href="\2" rel="noreferrer noopener" target="_blank">\1</a>',
        out,
    )
    # 加粗
    out = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", out)
    return out


def markdown_to_html(markdown_text: str) -> str:
    """把日报 Markdown 转成 HTML。

    只支持日报生成器实际会用到的语法子集：标题、段落、表格、引用、列表、
    分隔线、粗体、链接、行内代码。刻意不引第三方库 —— 看板是单文件离线部署的，
    多一个依赖就多一个装不上的理由。
    """
    lines = (markdown_text or "").splitlines()
    html: List[str] = []
    index = 0
    total = len(lines)

    while index < total:
        line = lines[index].rstrip()
        stripped = line.strip()

        if not stripped:
            index += 1
            continue

        # 分隔线
        if re.fullmatch(r"-{3,}", stripped):
            html.append("<hr>")
            index += 1
            continue

        # 标题
        heading = re.match(r"^(#{1,6})\s+(.*)$", stripped)
        if heading:
            level = len(heading.group(1))
            html.append(f"<h{level}>{_inline(heading.group(2))}</h{level}>")
            index += 1
            continue

        # 引用
        if stripped.startswith(">"):
            html.append(f"<blockquote>{_inline(stripped.lstrip('> ').strip())}</blockquote>")
            index += 1
            continue

        # 表格：当前行是表头且下一行是分隔行
        if (
            stripped.startswith("|")
            and index + 1 < total
            and re.fullmatch(r"\|[\s:\-|]+\|", lines[index + 1].strip())
        ):
            headers = _split_row(stripped)
            index += 2
            body: List[List[str]] = []
            while index < total and lines[index].strip().startswith("|"):
                body.append(_split_row(lines[index].strip()))
                index += 1
            html.append("<table class=\"grid md-table\"><thead><tr>")
            for cell in headers:
                html.append(f"<th>{_inline(cell)}</th>")
            html.append("</tr></thead><tbody>")
            for row in body:
                html.append("<tr>")
                for cell in row:
                    html.append(f"<td>{_inline(cell)}</td>")
                html.append("</tr>")
            html.append("</tbody></table>")
            continue

        # 列表
        if re.match(r"^[-*]\s+", stripped):
            html.append("<ul>")
            while index < total and re.match(r"^[-*]\s+", lines[index].strip()):
                item = re.sub(r"^[-*]\s+", "", lines[index].strip())
                html.append(f"<li>{_inline(item)}</li>")
                index += 1
            html.append("</ul>")
            continue

        # 段落：把连续非空行并成一段
        paragraph = [stripped]
        index += 1
        while index < total and lines[index].strip():
            nxt = lines[index].strip()
            if (
                nxt.startswith("#")
                or nxt.startswith(">")
                or nxt.startswith("|")
                or re.fullmatch(r"-{3,}", nxt)
                or re.match(r"^[-*]\s+", nxt)
            ):
                break
            paragraph.append(nxt)
            index += 1
        html.append(f"<p>{_inline(' '.join(paragraph))}</p>")

    return "\n".join(html)


def _split_row(row: str) -> List[str]:
    """拆 Markdown 表格 行。"""
    cells = row.strip().strip("|").split("|")
    return [cell.strip().replace("\\|", "|") for cell in cells]


def synchronized(method):
    """给查询方法加锁。

    看板的同步路由跑在 FastAPI 的线程池里，同一个 SQLite 连接可能被多个线程
    同时用到。SQLite 本身对同连接是串行的，但为了避免「读一半被写打断」，
    这里用一把可重入锁把整段查询包起来。
    """

    def wrapper(self, *args, **kwargs):
        with self.lock:
            return method(self, *args, **kwargs)

    wrapper.__name__ = method.__name__
    wrapper.__doc__ = method.__doc__
    return wrapper


class SemiWebService:
    """看板的数据查询门面。"""

    def __init__(self, storage: SemiStorage, lock: Optional[Any] = None) -> None:
        self.storage = storage
        self.lock = lock or threading.RLock()

    # ---------- 基础字典 ----------

    @synchronized
    def segments(self) -> List[dict]:
        """环节树。"""
        return self.storage.segment_tree()

    @synchronized
    def segment_list(self) -> List[dict]:
        """环节平铺列表（按 level/sort_order 排序）。"""
        return rows_to_dicts(self.storage.segments())

    @synchronized
    def segment_name(self, code: str) -> str:
        """按码取环节名，取不到就返回原码。"""
        for node in self.storage.segments():
            if node["code"] == code:
                return node["name"]
        return code

    # ---------- 指标 ----------

    @synchronized
    def indicators(self) -> List[dict]:
        """全部指标 + 最新值 + 覆盖区间 + 可得性。"""
        latest = {r["indicator_code"]: r for r in self.storage.latest_observations()}
        coverage = self.storage.observation_coverage()
        result: List[dict] = []
        for indicator in self.storage.indicators():
            obs = latest.get(indicator["code"])
            info = coverage.get(indicator["code"], {})
            count = int(info.get("count") or 0)
            result.append(
                {
                    "code": indicator["code"],
                    "name": indicator["name"],
                    "segment_code": indicator["segment_code"],
                    "segment_name": self.segment_name(indicator["segment_code"]),
                    "product": indicator["product"],
                    "unit": indicator["unit"],
                    "value_type": indicator["value_type"],
                    "tier": indicator["tier"],
                    "tier_label": tier_label(indicator["tier"]),
                    "source_name": indicator["source_name"],
                    "source_url": indicator["source_url"],
                    "freq": indicator["freq"],
                    "enabled": bool(indicator["enabled"]),
                    "notes": indicator["notes"],
                    "value": (obs["value_text"] or obs["value_num"]) if obs else None,
                    "value_num": obs["value_num"] if obs else None,
                    "period": obs["period"] if obs else "",
                    "series_length": count,
                    "coverage_first": info.get("first") or "",
                    "coverage_last": info.get("last") or "",
                    "coverage_text": coverage_text(
                        count, info.get("first") or "", info.get("last") or ""
                    ),
                    "insufficient": count < MIN_SERIES_LENGTH,
                    "has_value": obs is not None,
                }
            )
        return result

    @synchronized
    def indicator(self, code: str) -> Optional[dict]:
        """单个指标。"""
        indicator = self.storage.indicator(code)
        if indicator is None:
            return None
        for item in self.indicators():
            if item["code"] == code:
                return item
        return None

    @synchronized
    def observations(self, code: str) -> Optional[dict]:
        """指标的完整序列。实际值与预测值分开展示，互不混入。"""
        indicator = self.storage.indicator(code)
        if indicator is None:
            return None
        actual_rows = self.storage.observations(code, period_type=PERIOD_ACTUAL)
        forecast_rows = self.storage.observations(code, period_type=PERIOD_FORECAST)
        coverage = self.storage.observation_coverage().get(code, {})
        count = int(coverage.get("count") or len(actual_rows))
        return {
            "code": code,
            "name": indicator["name"],
            "unit": indicator["unit"],
            "tier": indicator["tier"],
            "tier_label": tier_label(indicator["tier"]),
            "source_name": indicator["source_name"],
            "source_url": indicator["source_url"],
            "notes": indicator["notes"],
            "segment_code": indicator["segment_code"],
            "segment_name": self.segment_name(indicator["segment_code"]),
            "coverage": {
                "count": count,
                "first": coverage.get("first") or "",
                "last": coverage.get("last") or "",
                "text": coverage_text(
                    count, coverage.get("first") or "", coverage.get("last") or ""
                ),
                "insufficient": count < MIN_SERIES_LENGTH,
            },
            "observations": rows_to_dicts(actual_rows),
            "forecasts": rows_to_dicts(forecast_rows),
        }

    @synchronized
    def forecasts(self) -> List[dict]:
        """预测值序列。

        预测值**永远不与实际值混在同一条序列里**。WSTS 每半年发布一次预测，
        如果和已实现收入画在同一张图上，读者会以为那是已发生的事。
        """
        result: List[dict] = []
        for indicator in self.storage.indicators(enabled_only=True):
            rows = self.storage.observations(
                indicator["code"], period_type=PERIOD_FORECAST
            )
            if not rows:
                continue
            result.append(
                {
                    "code": indicator["code"],
                    "name": indicator["name"],
                    "unit": indicator["unit"],
                    "tier": indicator["tier"],
                    "tier_label": tier_label(indicator["tier"]),
                    "source_name": indicator["source_name"],
                    "source_url": indicator["source_url"],
                    "segment_name": self.segment_name(indicator["segment_code"]),
                    "notes": indicator["notes"],
                    "points": [
                        {
                            "period": row["period"],
                            "value": row["value_text"] or row["value_num"],
                            "value_num": row["value_num"],
                            "source_name": row["source_name"],
                        }
                        for row in rows
                    ],
                }
            )
        return result

    @synchronized
    def unavailable_indicators(self) -> List[dict]:
        """本期不可得的指标（付费墙 / 源站不可访问）。"""
        result: List[dict] = []
        for indicator in self.storage.indicators():
            if indicator["tier"] != TIER_UNAVAILABLE:
                continue
            result.append(
                {
                    "code": indicator["code"],
                    "name": indicator["name"],
                    "segment_name": self.segment_name(indicator["segment_code"]),
                    "unit": indicator["unit"],
                    "tier": indicator["tier"],
                    "tier_label": tier_label(indicator["tier"]),
                    "source_name": indicator["source_name"],
                    "source_url": indicator["source_url"],
                    "notes": indicator["notes"],
                }
            )
        return result

    # ---------- 现货价 ----------

    @synchronized
    def prices(self) -> List[dict]:
        """当前价格快照 + 每个条目的序列长度。"""
        rows = self.storage.prices()
        latest: Dict[str, sqlite3.Row] = {}
        counts: Dict[str, int] = {}
        first: Dict[str, str] = {}
        last: Dict[str, str] = {}
        for row in rows:
            item = row["item"]
            counts[item] = counts.get(item, 0) + 1
            # 覆盖区间按「日期」粒度展示，与观测期口径一致。
            # quote_time 带时分秒，直接展示会变成 "2026-12-04 18:10"。
            day = str(row["quote_time"])[:10]
            if item not in first:
                first[item] = day
            last[item] = day
            current = latest.get(item)
            if current is None or str(row["quote_time"]) > str(current["quote_time"]):
                latest[item] = row

        result: List[dict] = []
        for item, row in sorted(latest.items()):
            count = counts.get(item, 0)
            series = self.storage.price_series(item)
            points = [r["avg"] for r in series if r["avg"] is not None]
            streak, direction = streak_direction(list(points))
            change_pct = row["change_pct"]
            if change_pct is None and len(points) >= 2 and points[-2]:
                change_pct = (points[-1] - points[-2]) / abs(points[-2]) * 100.0
            result.append(
                {
                    "item": item,
                    "category": row["category"],
                    "avg": row["avg"],
                    "high": row["high"],
                    "low": row["low"],
                    "change_pct": change_pct,
                    "currency": row["currency"],
                    "quote_time": row["quote_time"],
                    "source_url": row["source_url"],
                    "tier": "spot_quote",
                    "tier_label": tier_label("spot_quote"),
                    "series_length": count,
                    "coverage_first": first.get(item, ""),
                    "coverage_last": last.get(item, ""),
                    "coverage_text": coverage_text(
                        count, first.get(item, ""), last.get(item, "")
                    ),
                    "insufficient": count < MIN_SERIES_LENGTH,
                    "streak": streak,
                    "direction": direction,
                }
            )
        return result

    @synchronized
    def price_linkage(self, indicator_code: str) -> List[dict]:
        """某指标变动时受益/受损的公司清单。受益在前，同类按敏感度降序。"""
        links = self.storage.linkage_for_indicator(indicator_code)
        result: List[dict] = []
        for link in links:
            result.append(
                {
                    "company_code": link["company_code"],
                    "company_name": link["name"],
                    "market": link["market"],
                    "segment_code": link["segment_code"],
                    "segment_name": self.segment_name(link["segment_code"]),
                    "chain_role": link["chain_role"],
                    "linkage": link["linkage"],
                    "linkage_label": LINKAGE_LABELS.get(link["linkage"], link["linkage"]),
                    "sensitivity": link["sensitivity"],
                    "rationale": link["rationale"],
                }
            )
        result.sort(
            key=lambda item: (
                LINKAGE_ORDER.get(item["linkage"], 9),
                -(item["sensitivity"] or 0.0),
            )
        )
        return result

    # ---------- 板块 ----------

    @synchronized
    def sectors(self) -> List[dict]:
        """板块级（估值、盈利、资金流）指标。"""
        codes = (
            "sector.semi.index",
            "sector.semi.pe_ttm",
            "sector.semi.pb_mrq",
            "sector.semi.pe_percentile",
            "sector.semi.gross_margin",
            "sector.semi.revenue_yoy",
            "sector.semi.capital_flow",
            "sector.equipment.revenue_yoy",
            "sector.material.revenue_yoy",
            "sector.package.revenue_yoy",
        )
        by_code = {item["code"]: item for item in self.indicators()}
        result: List[dict] = []
        for code in codes:
            item = by_code.get(code)
            if item is None:
                continue
            result.append(item)
        return result

    @synchronized
    def board_metrics(self) -> List[dict]:
        """按环节归拢的板块/景气度视图。"""
        buckets: Dict[str, List[dict]] = {}
        for item in self.indicators():
            if item["tier"] == TIER_UNAVAILABLE:
                continue
            buckets.setdefault(item["segment_code"], []).append(item)
        result: List[dict] = []
        for segment in self.storage.segments():
            items = buckets.get(segment["code"])
            if not items:
                continue
            covered = [i for i in items if i["has_value"]]
            result.append(
                {
                    "code": segment["code"],
                    "name": segment["name"],
                    "level": segment["level"],
                    "parent_code": segment["parent_code"],
                    "description": segment["description"],
                    "indicator_count": len(items),
                    "covered_count": len(covered),
                    "coverage_ratio": (
                        len(covered) / len(items) if items else 0.0
                    ),
                    "indicators": items,
                }
            )
        return result

    # ---------- 公司 ----------

    @synchronized
    def companies(self, segment_code: Optional[str] = None) -> List[dict]:
        """公司列表。"""
        rows = self.storage.companies(segment_code)
        coverage = self.storage.observation_coverage()
        latest = {r["indicator_code"]: r for r in self.storage.latest_observations()}
        result: List[dict] = []
        for row in rows:
            links = self.storage.company_links(row["code"])
            counts = [int(coverage.get(l["indicator_code"], {}).get("count") or 0)
                      for l in links]
            result.append(
                {
                    "code": row["code"],
                    "name": row["name"],
                    "market": row["market"],
                    "segment_code": row["segment_code"],
                    "segment_name": self.segment_name(row["segment_code"]),
                    "chain_role": row["chain_role"],
                    "products": row["products"],
                    "competitors": row["competitors"],
                    "board_codes": row["board_codes"],
                    "notes": row["notes"],
                    "link_count": len(links),
                    "max_series_length": max(counts) if counts else 0,
                    "linked_indicator_count": len(
                        [l for l in links if l["indicator_code"] in latest]
                    ),
                }
            )
        return result

    @synchronized
    def company(self, code: str) -> Optional[dict]:
        """公司档案：基本信息 + 关联指标 + 最新观测值 + 相关新闻。"""
        row = self.storage.company(code)
        if row is None:
            return None
        coverage = self.storage.observation_coverage()
        latest = {r["indicator_code"]: r for r in self.storage.latest_observations()}
        links: List[dict] = []
        for link in self.storage.company_links(code):
            obs = latest.get(link["indicator_code"])
            info = coverage.get(link["indicator_code"], {})
            count = int(info.get("count") or 0)
            links.append(
                {
                    "indicator_code": link["indicator_code"],
                    "indicator_name": link["indicator_name"],
                    "unit": link["unit"],
                    "tier": link["tier"],
                    "tier_label": tier_label(link["tier"]),
                    "source_name": link["source_name"],
                    "source_url": link["source_url"],
                    "linkage": link["linkage"],
                    "linkage_label": LINKAGE_LABELS.get(
                        link["linkage"], link["linkage"]
                    ),
                    "sensitivity": link["sensitivity"],
                    "rationale": link["rationale"],
                    "value": (obs["value_text"] or obs["value_num"]) if obs else None,
                    "period": obs["period"] if obs else "",
                    "series_length": count,
                    "coverage_first": info.get("first") or "",
                    "coverage_last": info.get("last") or "",
                    "coverage_text": coverage_text(
                        count, info.get("first") or "", info.get("last") or ""
                    ),
                    "insufficient": count < MIN_SERIES_LENGTH,
                    "has_value": obs is not None,
                }
            )
        news = self._company_news(code)
        return {
            "code": row["code"],
            "name": row["name"],
            "market": row["market"],
            "segment_code": row["segment_code"],
            "segment_name": self.segment_name(row["segment_code"]),
            "chain_role": row["chain_role"],
            "products": row["products"],
            "competitors": row["competitors"],
            "board_codes": row["board_codes"],
            "notes": row["notes"],
            "links": links,
            "news": news,
        }

    def _company_news(self, code: str) -> List[dict]:
        """提到该公司的新闻。匹配公司名或代码。"""
        row = self.storage.company(code)
        name = row["name"] if row else ""
        result: List[dict] = []
        for item in self.storage.news(limit=200):
            haystack = f"{item['title']} {item['body']} {item['entities']}"
            if (name and name in haystack) or code in haystack:
                result.append(
                    {
                        "id": item["id"],
                        "title": item["title"],
                        "url": item["url"],
                        "published_at": item["published_at"],
                        "source_name": item["source_name"],
                        "tier": item["tier"],
                        "tier_label": tier_label(item["tier"]),
                        "relevance": item["relevance"],
                    }
                )
        result.sort(key=lambda item: str(item["published_at"]), reverse=True)
        return result[:20]

    # ---------- 新闻 ----------

    @synchronized
    def news(self, limit: int = 50, tag: Optional[str] = None) -> List[dict]:
        """近期新闻。"""
        rows = self.storage.news(limit=limit, tag=tag)
        result: List[dict] = []
        for row in rows:
            result.append(
                {
                    "id": row["id"],
                    "title": row["title"],
                    "body": row["body"],
                    "url": row["url"],
                    "published_at": row["published_at"],
                    "source_name": row["source_name"],
                    "tier": row["tier"],
                    "tier_label": tier_label(row["tier"]),
                    "tags": row["tags"],
                    "entities": row["entities"],
                    "relevance": row["relevance"],
                }
            )
        return result

    # ---------- 源健康 ----------

    @synchronized
    def source_health(self) -> List[dict]:
        """每个数据源的健康状况。"""
        result: List[dict] = []
        for row in self.storage.source_status():
            failures = int(row["consecutive_failures"] or 0)
            if failures >= 3:
                state = "red"
            elif failures > 0:
                state = "yellow"
            else:
                state = "green"
            result.append(
                {
                    "source_name": row["source_name"],
                    "last_ok_at": row["last_ok_at"] or "",
                    "consecutive_failures": failures,
                    "last_duration_ms": int(row["last_duration_ms"] or 0),
                    "obs_count": int(row["obs_count"] or 0),
                    "last_error": row["last_error"],
                    "state": state,
                }
            )
        return result

    # ---------- 告警 ----------

    @synchronized
    def recent_alerts(self) -> List[dict]:
        """近期告警。

        ``for_a.db`` 里的 ``alerts`` 表是**去重表**（``key`` + ``created_at``），
        并没有 rule/code/message 这些列 —— 告警正文只在投递那一刻存在。
        所以这里的做法是：把去重表里的历史键读出来（它记录了「哪些告警已经触发过、
        什么时候触发的」），同时**当场重跑产业规则**拿到告警正文，
        两者按 key 对齐。历史里出现但当前规则不再命中的告警也会保留，
        因为它说明数据曾经发生过异动。
        """
        history = self._alert_history()
        alerts: List[dict] = []
        seen: set = set()

        for alert in self._evaluate_rules():
            key = self._alert_key(alert)
            seen.add(key)
            history_item = history.get(key, {})
            alerts.append(
                {
                    "key": key,
                    "rule": alert.rule,
                    "code": alert.code,
                    "name": alert.name,
                    "message": alert.message,
                    "level": alert.level,
                    "quote_time": (
                        alert.quote_time.isoformat(timespec="seconds")
                        if alert.quote_time
                        else ""
                    ),
                    "payload": dict(alert.payload),
                    "first_seen": history_item.get("created_at", ""),
                    "active": True,
                }
            )

        # 历史里存在但当前未命中的告警：说明数据不再满足阈值，仍要如实展示。
        for key, item in history.items():
            if key in seen:
                continue
            alerts.append(
                {
                    "key": key,
                    "rule": item.get("rule", key.split(":")[0]),
                    "code": item.get("code", ""),
                    "name": item.get("name", ""),
                    "message": item.get("message", ""),
                    "level": item.get("level", "info"),
                    "quote_time": item.get("quote_time", ""),
                    "payload": {},
                    "first_seen": item.get("created_at", ""),
                    "active": False,
                }
            )

        alerts.sort(
            key=lambda item: (item["active"], item["first_seen"], item["rule"]),
            reverse=True,
        )
        return alerts

    def _evaluate_rules(self) -> List:
        """当场跑一遍产业规则，拿告警正文。"""
        ctx = SemiRuleContext(
            storage=self.storage,
            now=datetime.now(),
            price_trend_streak=3,
            price_trend_threshold_pct=2.0,
            price_spike_threshold_pct=8.0,
            valuation_percentile=90.0,
            capital_outflow_yi=-50.0,
            source_failure_count=3,
        )
        alerts: List = []
        for name in SEMI_RULE_NAMES:
            try:
                rule = build_semi_rule(name)
            except Exception as exc:  # noqa: BLE001 —— 单条规则失败不该拖垮整个页面
                logger.warning("构造产业规则 %s 失败: %s", name, exc)
                continue
            try:
                alerts.extend(rule.evaluate(ctx))
            except Exception as exc:  # noqa: BLE001 —— 同上
                logger.warning("产业规则 %s 执行失败: %s", name, exc)
        return alerts

    @staticmethod
    def _alert_key(alert) -> str:
        """与 ``for_a.watch.Watcher._alert_key`` 保持一致的去重键格式。"""
        rule = alert.rule
        if rule == "semi_price_trend":
            return (
                f"semi_price_trend:{alert.code}:"
                f"{alert.payload.get('indicator')}:{alert.payload.get('streak')}"
            )
        if rule == "semi_price_spike":
            return (
                f"semi_price_spike:{alert.code}:"
                f"{alert.payload.get('indicator')}:{alert.payload.get('period')}"
            )
        if rule == "semi_valuation_extreme":
            return f"semi_valuation_extreme:{alert.code}:{alert.payload.get('percentile_side')}"
        if rule in ("semi_profit_deterioration", "semi_capital_outflow"):
            return f"{rule}:{alert.code}:{alert.payload.get('period')}"
        if rule == "semi_source_failure":
            return f"semi_source_failure:{alert.code}:{alert.payload.get('source')}"
        return f"{rule}:{alert.code}"

    def _alert_history(self) -> Dict[str, dict]:
        """从 ``for_a.db`` 的 ``alerts`` 表读去重历史。

        表结构在不同版本间可能不同：老版本只有 ``key``/``created_at``，
        若存在 rule/code/name/message/level/quote_time 列则一并读出。
        读不到就返回空字典，不影响页面渲染。
        """
        try:
            from ...storage import Storage
        except ImportError:  # pragma: no cover —— 正常不会发生
            return {}
        storage = None
        try:
            storage = Storage(self.storage.path)
            columns = {
                row["name"]
                for row in storage.conn.execute("PRAGMA table_info(alerts)")
            }
            rows = storage.conn.execute(
                "SELECT * FROM alerts ORDER BY created_at DESC LIMIT 200"
            ).fetchall()
        except Exception as exc:  # noqa: BLE001 —— 历史告警读不到不应阻塞页面
            logger.warning("读取告警历史失败: %s", exc)
            return {}
        finally:
            if storage is not None:
                try:
                    storage.close()
                except Exception:  # noqa: BLE001 —— 关闭失败忽略
                    pass

        history: Dict[str, dict] = {}
        for row in rows:
            key = row["key"]
            item: Dict[str, Any] = {"created_at": row["created_at"]}
            for column in ("rule", "code", "name", "message", "level", "quote_time"):
                if column in columns:
                    item[column] = row[column]
            history[key] = item
        return history

    # ---------- 采集批次 ----------

    @synchronized
    def runs(self, limit: int = 20) -> List[dict]:
        """最近的采集批次。"""
        result: List[dict] = []
        for row in self.storage.runs(limit=limit):
            result.append(
                {
                    "run_id": row["run_id"],
                    "started_at": row["started_at"],
                    "finished_at": row["finished_at"] or "",
                    "status": row["status"],
                }
            )
        return result

    # ---------- 概览 ----------

    @synchronized
    def overview(self) -> dict:
        """看板顶部的覆盖率概览。"""
        indicators = self.indicators()
        total = len(indicators)
        unavailable = len(
            [i for i in indicators if i["tier"] == TIER_UNAVAILABLE]
        )
        covered = len([i for i in indicators if i["has_value"]])
        thin = len(
            [
                i
                for i in indicators
                if i["tier"] != TIER_UNAVAILABLE and i["series_length"] < MIN_SERIES_LENGTH
            ]
        )
        return {
            "indicator_total": total,
            "indicator_covered": covered,
            "indicator_unavailable": unavailable,
            "indicator_thin": thin,
            "price_items": len(self.prices()),
            "company_count": len(self.storage.companies()),
            "generated_at": datetime.now().isoformat(timespec="seconds"),
        }
