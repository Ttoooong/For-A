"""半导体 Web 服务层：在 SemiStorage 之上封装视图数据。"""
from __future__ import annotations

import re
import threading
from functools import wraps
from typing import Any, Callable, Dict, List, Optional

from ..models import TIER_UNAVAILABLE
from ..storage import SemiStorage


def _lock(method: Callable) -> Callable:
    """线程安全装饰器：串行化对存储的访问。"""

    @wraps(method)
    def wrapper(self: "SemiWebService", *args: Any, **kwargs: Any) -> Any:
        with self._lock:
            return method(self, *args, **kwargs)

    return wrapper


def markdown_to_html(md: str) -> str:
    """简易 Markdown → HTML 转换，无外部依赖。

    支持：# / ## / ### 标题、**粗体**、- 列表、| 表格、空行分段。
    """
    if not md:
        return ""
    lines = md.split("\n")
    out: List[str] = []
    in_list = False
    in_table = False
    table_rows: List[List[str]] = []

    def flush_table() -> None:
        nonlocal in_table, table_rows
        if not table_rows:
            in_table = False
            return
        out.append('<table class="md-table">')
        for idx, row in enumerate(table_rows):
            tag = "th" if idx == 0 else "td"
            cells = "".join(f"<{tag}>{c}</{tag}>" for c in row)
            out.append(f"<tr>{cells}</tr>")
        out.append("</table>")
        table_rows = []
        in_table = False

    def flush_list() -> None:
        nonlocal in_list
        if in_list:
            out.append("</ul>")
            in_list = False

    for raw in lines:
        line = raw.rstrip()
        # 表格行（含 |）
        if line.startswith("|") and line.endswith("|"):
            flush_list()
            in_table = True
            cells = [c.strip() for c in line.strip("|").split("|")]
            # 跳过分隔行 |---|---|
            if all(re.fullmatch(r":?-{2,}:?", c) for c in cells):
                continue
            table_rows.append(cells)
            continue
        if in_table:
            flush_table()
        # 标题
        m = re.match(r"^(#{1,3})\s+(.*)$", line)
        if m:
            flush_list()
            level = len(m.group(1))
            out.append(f"<h{level}>{m.group(2)}</h{level}>")
            continue
        # 列表项
        m = re.match(r"^[-*]\s+(.*)$", line)
        if m:
            if not in_list:
                out.append("<ul>")
                in_list = True
            out.append(f"<li>{m.group(1)}</li>")
            continue
        # 空行 → 段落分隔
        if not line.strip():
            flush_list()
            continue
        # 普通段落
        flush_list()
        text = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", line)
        out.append(f"<p>{text}</p>")
    flush_list()
    flush_table()
    return "\n".join(out)


class SemiWebService:
    """半导体看板数据服务，封装 SemiStorage 的查询逻辑。"""

    def __init__(self, storage: SemiStorage) -> None:
        self.storage = storage
        self._lock = threading.Lock()

    # ---- 看板首页 ----

    @_lock
    def dashboard_data(self) -> dict:
        """首页市场趋势所需数据。"""
        indicators = self.storage.indicators() or []
        segments = self.storage.segments() or []
        companies = self.storage.companies() or []
        latest_obs = self.storage.latest_observations() or []
        news = self.storage.news(limit=10) or []
        source_status = self.storage.source_status() or []
        runs = self.storage.runs(limit=5) or []
        unavailable = [i for i in indicators if i.get("tier") == TIER_UNAVAILABLE]
        # 给每条观测值补上指标名称
        ind_map = {i["code"]: i for i in indicators}
        for obs in latest_obs:
            ind = ind_map.get(obs.get("indicator_code"))
            if ind:
                obs["indicator_name"] = ind.get("name", "")
            else:
                obs.setdefault("indicator_name", "")
        return {
            "latest_observations": latest_obs,
            "source_status": source_status,
            "runs": runs,
            "news": news,
            "segment_count": len(segments),
            "company_count": len(companies),
            "indicator_count": len(indicators),
            "unavailable_count": len(unavailable),
        }

    # ---- 价格监控 ----

    @_lock
    def price_data(self, variety: str = "") -> dict:
        """价格监控页数据。"""
        all_prices = self.storage.prices(limit=500) or []
        # 按 variety 分组取每个品种最新一条
        latest_by_variety: Dict[str, dict] = {}
        for p in all_prices:
            v = p.get("variety", "")
            if v and v not in latest_by_variety:
                latest_by_variety[v] = p
        varieties = list(latest_by_variety.keys())
        data: dict = {
            "latest_by_variety": latest_by_variety,
            "varieties": varieties,
            "variety": variety,
            "price_series": [],
        }
        if variety:
            data["price_series"] = self.storage.price_series(variety) or []
        return data

    # ---- 产业链映射 ----

    @_lock
    def chain_data(self, segment: str = "") -> dict:
        """产业链映射页数据。"""
        tree = self.storage.segment_tree() or []
        segments = self.storage.segments() or []
        data: dict = {
            "segment_tree": tree,
            "segments": segments,
            "segment": segment,
            "segment_info": None,
            "companies": [],
            "indicators": [],
            "linkages": [],
        }
        if not segment:
            return data
        # 当前环节信息
        seg_info = None
        for s in segments:
            if s.get("code") == segment:
                seg_info = s
                break
        data["segment_info"] = seg_info
        # 该环节下的公司
        import json as _json
        companies = self.storage.companies() or []
        seg_companies = []
        for c in companies:
            codes = c.get("segment_codes", "")
            try:
                code_list = _json.loads(codes) if codes else []
            except (ValueError, TypeError):
                code_list = []
            if segment in code_list:
                seg_companies.append(c)
        data["companies"] = seg_companies
        # 该环节下的指标
        indicators = self.storage.indicators() or []
        data["indicators"] = [i for i in indicators if i.get("segment_code") == segment]
        # 公司-指标联动：收集该公司集合涉及的联动记录
        linkages: List[dict] = []
        comp_codes = {c["code"] for c in seg_companies}
        for comp in seg_companies:
            links = self.storage.company_links(comp["code"]) or []
            linkages.extend(links)
        # 去重（同一条联动可能因为多公司出现）
        seen = set()
        deduped: List[dict] = []
        for lk in linkages:
            key = (lk.get("company_code"), lk.get("indicator_code"))
            if key not in seen:
                seen.add(key)
                deduped.append(lk)
        data["linkages"] = deduped
        return data

    # ---- 异常预警 ----

    @_lock
    def alerts_data(self) -> dict:
        """异常预警页数据。"""
        indicators = self.storage.indicators() or []
        unavailable = [i for i in indicators if i.get("tier") == TIER_UNAVAILABLE]
        return {
            "source_status": self.storage.source_status() or [],
            "runs": self.storage.runs(limit=20) or [],
            "unavailable_indicators": unavailable,
        }

    # ---- 产业日报 ----

    @_lock
    def report_data(self, date: str = "") -> dict:
        """产业日报页数据。"""
        reports = self.storage.reports(limit=30) or []
        report = None
        html = ""
        if date:
            report = self.storage.report(date)
        elif reports:
            report = reports[0]
        if report:
            html = markdown_to_html(report.get("markdown", ""))
        return {
            "reports": reports,
            "report": report,
            "report_html": html,
            "date": date,
        }

    # ---- 公司详情 ----

    @_lock
    def company_data(self, code: str) -> dict:
        """公司详情页数据。"""
        company = self.storage.company(code) if code else None
        links = self.storage.company_links(code) if code else [] or []
        # 公司所属环节信息
        segment_infos: List[dict] = []
        seg_codes = company.get("segment_codes", []) if company else []
        if seg_codes:
            all_segments = self.storage.segments() or []
            seg_map = {s["code"]: s for s in all_segments}
            segment_infos = [seg_map[sc] for sc in seg_codes if sc in seg_map]
        # 公司关联指标的最新观测值
        observations: List[dict] = []
        if links:
            for lk in links:
                ind_code = lk.get("indicator_code")
                if ind_code:
                    obs_list = self.storage.observations(ind_code, limit=1) or []
                    observations.extend(obs_list)
        return {
            "company": company,
            "company_links": links,
            "segments": segment_infos,
            "observations": observations,
        }
