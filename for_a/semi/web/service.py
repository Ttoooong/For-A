"""半导体 Web 服务层：在 SemiStorage 之上封装视图数据。"""
from __future__ import annotations

import re
import threading
from functools import wraps
from typing import Any, Callable, Dict, List, Optional

from ..models import TIER_UNAVAILABLE, PERIOD_FORECAST
from ..storage import SemiStorage
from .charts import bar_chart, line_chart, sparkline

# 指数走势图展示的指标与颜色
_INDEX_SERIES = [
    ("market_index_kc50", "科创50", "#2563eb"),
    ("market_index_cyb", "创业板指", "#059669"),
    ("market_index_sse", "上证指数", "#d97706"),
]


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
        ind_map = {i["code"]: i for i in indicators}
        for obs in latest_obs:
            ind = ind_map.get(obs.get("indicator_code"))
            if ind:
                obs["indicator_name"] = ind.get("name", "")
            else:
                obs.setdefault("indicator_name", "")

        index_chart = self._index_chart()
        price_chart, dram_points, nand_points = self._price_chart()
        heat_chart = self._heat_chart(segments)
        kpis = self._kpis(indicators, companies, segments, dram_points, nand_points)
        updated = max(
            (str(o.get("collected_at") or "") for o in latest_obs),
            default="",
        )
        return {
            "latest_observations": latest_obs,
            "table_observations": [
                o for o in latest_obs if o.get("tier") != "market"
            ][:30],
            "source_status": source_status,
            "runs": runs,
            "news": news,
            "segment_count": len(segments),
            "company_count": len(companies),
            "indicator_count": len(indicators),
            "unavailable_count": len(unavailable),
            "kpis": kpis,
            "charts": {
                "index": index_chart,
                "price": price_chart,
                "heat": heat_chart,
            },
            "data_updated": updated.replace("T", " ")[:16],
        }

    # ---- 图表数据组装 ----

    def _obs_points(self, code: str, limit: int = 120) -> list:
        rows = self.storage.observations(code, limit=limit) or []
        return [
            (str(r.get("period") or ""), r.get("value"))
            for r in reversed(rows)
            if r.get("value") is not None
        ]

    def _latest(self, code: str) -> Optional[dict]:
        rows = self.storage.observations(code, limit=1) or []
        return rows[0] if rows else None

    def _index_chart(self) -> str:
        series = []
        for code, name, color in _INDEX_SERIES:
            points = self._obs_points(code, limit=90)
            if len(points) >= 2:
                series.append({"name": name, "color": color, "data": points})
        return line_chart(series, unit="点")

    def _price_chart(self):
        """按日聚合 DRAM / NAND 现货均价，返回 (SVG, DRAM点, NAND点)。"""
        rows = self.storage.prices(limit=5000) or []
        buckets: Dict[str, Dict[str, list]] = {}
        for row in rows:
            date = str(row.get("quoted_at") or "")[:10]
            price = row.get("price")
            if not date or price is None:
                continue
            note = row.get("note") or ""
            variety = row.get("variety") or ""
            if "DRAM" in note or variety.startswith(("DDR", "GDDR", "LPDDR")):
                buckets.setdefault(date, {}).setdefault("dram", []).append(float(price))
            elif "NAND" in note or variety.startswith(("NAND", "SLC", "MLC", "MicroSD")):
                buckets.setdefault(date, {}).setdefault("nand", []).append(float(price))
        dates = sorted(buckets)[-60:]
        dram, nand = [], []
        for date in dates:
            group = buckets[date]
            if group.get("dram"):
                dram.append((date, round(sum(group["dram"]) / len(group["dram"]), 3)))
            if group.get("nand"):
                nand.append((date, round(sum(group["nand"]) / len(group["nand"]), 3)))
        series = []
        if len(dram) >= 2:
            series.append({"name": "DRAM 均价", "color": "#2563eb", "data": dram})
        if len(nand) >= 2:
            series.append({"name": "NAND 均价", "color": "#d97706", "data": nand})
        return line_chart(series, unit="USD"), dram, nand

    def _heat_chart(self, segments: list) -> str:
        names = {s["code"]: s["name"] for s in segments}
        latest = self.storage.latest_observations() or []
        heat = []
        for obs in latest:
            code = str(obs.get("indicator_code") or "")
            if not code.startswith("news_heat_"):
                continue
            value = obs.get("value")
            if value is None:
                continue
            seg = code.replace("news_heat_", "")
            heat.append((names.get(seg, seg), float(value)))
        heat.sort(key=lambda item: item[1], reverse=True)
        return bar_chart(heat[:12], unit="条")

    def _kpis(self, indicators, companies, segments, dram, nand) -> list:
        kpis: List[dict] = []
        wsts = self._latest("wsts_global_sales")
        growth = self._latest("wsts_global_growth")
        if wsts and wsts.get("value") is not None:
            sub = str(wsts.get("period") or "")
            if growth and growth.get("value") is not None:
                sub += f" · 同比 {float(growth['value']):+.1f}%"
            kpis.append({
                "label": "全球半导体销售额",
                "value": f"{float(wsts['value']):,.0f}",
                "unit": wsts.get("unit") or "",
                "sub": sub,
                "tone": "neutral",
            })
        semi_change = self._latest("market_semi_change")
        if semi_change and semi_change.get("value") is not None:
            value = float(semi_change["value"])
            kpis.append({
                "label": "半导体板块涨跌幅",
                "value": f"{value:+.2f}",
                "unit": "%",
                "sub": str(semi_change.get("period") or ""),
                "tone": "up" if value >= 0 else "down",
            })
        kpis.append(self._price_kpi("DRAM 现货均价", dram))
        kpis.append(self._price_kpi("NAND 现货均价", nand))
        kpis.append({
            "label": "覆盖范围",
            "value": f"{len(indicators)} / {len(companies)}",
            "unit": "指标/公司",
            "sub": f"{len(segments)} 个产业链环节",
            "tone": "neutral",
        })
        return [k for k in kpis if k]

    @staticmethod
    def _price_kpi(label: str, points: list) -> dict:
        if not points:
            return {
                "label": label, "value": "—", "unit": "USD",
                "sub": "等待采集", "tone": "neutral",
            }
        last = points[-1][1]
        change = ""
        tone = "neutral"
        if len(points) >= 2 and points[-2][1]:
            pct = (last - points[-2][1]) / abs(points[-2][1]) * 100
            change = f"较上一日 {pct:+.2f}%"
            tone = "up" if pct >= 0 else "down"
        return {
            "label": label,
            "value": f"{last:.2f}",
            "unit": "USD",
            "sub": change or points[-1][0],
            "tone": tone,
        }

    # ---- 价格监控 ----

    @_lock
    def price_data(self, variety: str = "") -> dict:
        """价格监控页数据。"""
        all_prices = self.storage.prices(limit=2000) or []
        # 按 variety 分组取每个品种最新一条
        latest_by_variety: Dict[str, dict] = {}
        for p in all_prices:
            v = p.get("variety", "")
            if v and v not in latest_by_variety:
                latest_by_variety[v] = dict(p)
        # 为每个品种补迷你走势图
        for v, item in latest_by_variety.items():
            rows = self.storage.price_series(v, limit=30) or []
            points = [
                (str(r.get("quoted_at") or "")[:10], r.get("price"))
                for r in reversed(rows)
                if r.get("price") is not None
            ]
            item["spark"] = sparkline(points)
        varieties = sorted(
            latest_by_variety,
            key=lambda v: abs(latest_by_variety[v].get("change_pct") or 0),
            reverse=True,
        )
        data: dict = {
            "latest_by_variety": latest_by_variety,
            "varieties": varieties,
            "variety": variety,
            "price_series": [],
            "detail_chart": "",
        }
        if variety:
            rows = self.storage.price_series(variety) or []
            points = [
                (str(r.get("quoted_at") or "")[:10], r.get("price"))
                for r in reversed(rows)
                if r.get("price") is not None
            ]
            data["price_series"] = rows
            data["detail_chart"] = line_chart(
                [{"name": variety, "data": points}], unit="USD"
            )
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
            data["segment_heat"] = self._segment_heat_map()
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
        # 指标最新值与环境新闻热度
        for ind in data["indicators"]:
            rows = self.storage.observations(ind["code"], limit=1) or []
            ind["latest"] = rows[0] if rows else None
        heat = self.storage.observations(f"news_heat_{segment}", limit=1) or []
        data["segment_heat_value"] = heat[0].get("value") if heat else None
        return data

    def _segment_heat_map(self) -> Dict[str, float]:
        """各环节最新新闻热度，用于总览热力条。"""
        latest = self.storage.latest_observations() or []
        result: Dict[str, float] = {}
        for obs in latest:
            code = str(obs.get("indicator_code") or "")
            if code.startswith("news_heat_") and obs.get("value") is not None:
                result[code.replace("news_heat_", "")] = float(obs["value"])
        return result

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
        # 股价走势与业绩预告（预测值单独展示）
        points = self._obs_points(f"stock_price_{code}", limit=90)
        stock_chart = ""
        stock_price = None
        if len(points) >= 2:
            stock_chart = line_chart(
                [{"name": "股价", "data": points}], unit="本币"
            )
            stock_price = points[-1][1]
        name = company.get("name", "") if company else ""
        forecasts = [
            obs for obs in (self.storage.latest_observations() or [])
            if obs.get("period_type") == PERIOD_FORECAST and obs.get("note") == name
        ]
        return {
            "company": company,
            "company_links": links,
            "segments": segment_infos,
            "observations": observations,
            "stock_chart": stock_chart,
            "stock_price": stock_price,
            "forecasts": forecasts,
        }
