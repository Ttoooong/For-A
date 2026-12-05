"""每日研究简报生成。

这份简报的设计目标不是「好看」，而是**诚实**。它必须做到三件事：

1. 讲清楚当前处于周期哪个位置 —— 用可追溯的指标，而不是形容词；
2. 把「什么变了」和「谁受益谁受损」连起来 —— 这是整个系统最有价值的部分；
3. **自己声明哪些数据拿不到** —— DRAM 合约价、HBM 报价、晶圆代工价格都在付费墙内，
   如果不写出来，使用者会误以为数据是完整的。

第 3 点是刻意设计的。一个不说明自己盲区的研究系统比没有系统更危险。
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Dict, List, Optional

from .models import LINKAGE_BENEFICIARY, LINKAGE_COST_BEARER, Report
from .rules.base import streak_direction
from .storage import SemiStorage

logger = logging.getLogger(__name__)

#: 展示用的来源层级中文名。
TIER_LABELS = {
    "official": "官方",
    "industry_press": "行业媒体",
    "spot_quote": "现货报价",
    "proxy": "代理推导",
    "unavailable": "不可得",
}

#: 关联类型的中文名。
LINKAGE_LABELS = {
    "beneficiary": "受益",
    "cost_bearer": "成本承压",
    "exposure": "景气敞口",
    "benchmark": "基准",
}


def _fmt(value: Optional[float], digits: int = 2) -> str:
    if value is None:
        return "—"
    return f"{value:,.{digits}f}"


def _pct(value: Optional[float]) -> str:
    if value is None:
        return "—"
    return f"{value:+.2f}%"


class SemiReportBuilder:
    """日报生成器。"""

    def __init__(self, storage: SemiStorage) -> None:
        self.storage = storage

    # ---------- 各章节 ----------

    def _section_cycle(self) -> dict:
        """周期定位：各环节景气度指标一览。

        实际值与预测值分列 —— WSTS 是半年一次的预测，不能与已实现值混在一起看。
        """
        rows: List[dict] = []
        latest = {r["indicator_code"]: r for r in self.storage.latest_observations()}
        for indicator in self.storage.indicators(enabled_only=True):
            obs = latest.get(indicator["code"])
            if obs is None:
                continue
            rows.append(
                {
                    "segment": indicator["segment_code"],
                    "indicator": indicator["code"],
                    "name": indicator["name"],
                    "value": obs["value_text"] or _fmt(obs["value_num"]),
                    "period": obs["period"],
                    "tier": indicator["tier"],
                    "tier_label": TIER_LABELS.get(indicator["tier"], indicator["tier"]),
                    "source": indicator["source_name"],
                    "source_url": indicator["source_url"],
                }
            )
        forecasts = self._section_forecasts()
        return {
            "title": "周期定位",
            "rows": rows,
            "forecasts": forecasts,
            "note": "各环节景气度指标一览；预测值单列，不与已实现值混读",
        }

    def _section_forecasts(self) -> List[dict]:
        """宏观预测值。WSTS 半年一次更新，且属预测而非已实现收入。"""
        rows: List[dict] = []
        for indicator in self.storage.indicators(enabled_only=True):
            obs_rows = self.storage.observations(indicator["code"], period_type="forecast")
            if not obs_rows:
                continue
            latest = obs_rows[-1]
            rows.append(
                {
                    "name": indicator["name"],
                    "value": latest["value_text"] or _fmt(latest["value_num"]),
                    "unit": indicator["unit"],
                    "period": latest["period"],
                    "source": indicator["source_name"],
                    "source_url": indicator["source_url"],
                    "tier_label": TIER_LABELS.get(indicator["tier"], indicator["tier"]),
                }
            )
        return rows

    def _section_price(self) -> dict:
        """价格监控：现货价代理指标 + 序列长度。

        序列长度必须展示 —— 现货价没有免费历史，序列短意味着结论不可靠。
        """
        coverage = self.storage.observation_coverage()
        rows: List[dict] = []
        for indicator in self.storage.indicators(enabled_only=True):
            if not indicator["code"].startswith("price."):
                continue
            if indicator["tier"] == "unavailable":
                continue
            obs_rows = self.storage.observations(indicator["code"], period_type="actual")
            points = [r["value_num"] for r in obs_rows if r["value_num"] is not None]
            if not points:
                continue
            streak, direction = streak_direction(points)
            coverage_info = coverage.get(indicator["code"], {})
            rows.append(
                {
                    "indicator": indicator["code"],
                    "name": indicator["name"],
                    "avg": _fmt(points[-1]),
                    "unit": indicator["unit"],
                    "change_pct": _pct(
                        ((points[-1] - points[-2]) / abs(points[-2]) * 100.0)
                        if len(points) >= 2 and points[-2]
                        else None
                    ),
                    "streak": streak,
                    "direction": direction,
                    "series_length": coverage_info.get("count", len(points)),
                    "coverage_from": coverage_info.get("first", ""),
                    "coverage_to": coverage_info.get("last", ""),
                    "tier": indicator["tier"],
                    "tier_label": TIER_LABELS.get(indicator["tier"], indicator["tier"]),
                    "source_url": indicator["source_url"],
                }
            )
        rows.sort(key=lambda r: r["indicator"])
        return {
            "title": "价格监控",
            "rows": rows,
            "note": "现货价无免费历史，序列由本系统逐日累积；序列过短时结论不成立",
        }

    def _section_linkage(self) -> dict:
        """传导映射：哪些指标变了 → 谁受益、谁受损。"""
        rows: List[dict] = []
        latest = {r["indicator_code"]: r for r in self.storage.latest_observations()}
        for indicator in self.storage.indicators(enabled_only=True):
            if indicator["tier"] == "unavailable":
                continue
            links = self.storage.linkage_for_indicator(indicator["code"])
            if not links:
                continue
            obs = latest.get(indicator["code"])
            if obs is None:
                continue
            for link in links:
                rows.append(
                    {
                        "indicator": indicator["code"],
                        "indicator_name": indicator["name"],
                        "value": obs["value_text"] or _fmt(obs["value_num"]),
                        "period": obs["period"],
                        "company": link["name"],
                        "company_code": link["company_code"],
                        "market": link["market"],
                        "linkage": link["linkage"],
                        "linkage_label": LINKAGE_LABELS.get(link["linkage"], link["linkage"]),
                        "sensitivity": link["sensitivity"],
                        "rationale": link["rationale"],
                    }
                )
        # 受益在前、受损在后，同类按敏感度降序。
        order = {LINKAGE_BENEFICIARY: 0, "exposure": 1, "benchmark": 2, LINKAGE_COST_BEARER: 3}
        rows.sort(key=lambda r: (r["indicator"], order.get(r["linkage"], 9), -r["sensitivity"]))
        return {
            "title": "传导映射",
            "rows": rows,
            "note": "敏感度为人工标注的传导强度评级，非计算结果",
        }

    def _section_valuation(self) -> dict:
        """估值与盈利。"""
        rows: List[dict] = []
        latest = {r["indicator_code"]: r for r in self.storage.latest_observations()}
        for code in (
            "sector.semi.pe_ttm",
            "sector.semi.pb_mrq",
            "sector.semi.gross_margin",
            "sector.semi.revenue_yoy",
            "sector.semi.capital_flow",
            "sector.equipment.revenue_yoy",
            "sector.material.revenue_yoy",
            "sector.package.revenue_yoy",
        ):
            indicator = self.storage.indicator(code)
            obs = latest.get(code)
            if indicator is None or obs is None:
                continue
            rows.append(
                {
                    "indicator": code,
                    "name": indicator["name"],
                    "value": obs["value_text"] or _fmt(obs["value_num"]),
                    "period": obs["period"],
                    "unit": indicator["unit"],
                    "tier_label": TIER_LABELS.get(indicator["tier"], indicator["tier"]),
                    "source_url": indicator["source_url"],
                }
            )
        return {"title": "估值与盈利", "rows": rows, "note": "A 股板块口径的代理指标"}

    def _section_news(self, limit: int = 12) -> dict:
        """产业新闻。"""
        rows: List[dict] = []
        for item in self.storage.news(limit=limit):
            rows.append(
                {
                    "title": item["title"],
                    "published_at": item["published_at"],
                    "source": item["source_name"],
                    "url": item["url"],
                    "relevance": item["relevance"],
                    "tier_label": TIER_LABELS.get(item["tier"], item["tier"]),
                }
            )
        return {"title": "产业新闻", "rows": rows, "note": "命中半导体关键词的资讯"}

    def _section_quality(self) -> dict:
        """数据质量：源健康 + 不可得指标清单。"""
        sources = [
            {
                "source": row["source_name"],
                "last_ok_at": row["last_ok_at"] or "从未成功",
                "consecutive_failures": row["consecutive_failures"],
                "duration_ms": row["last_duration_ms"],
                "obs_count": row["obs_count"],
                "error": row["last_error"],
            }
            for row in self.storage.source_status()
        ]
        unavailable = [
            {
                "indicator": indicator["code"],
                "name": indicator["name"],
                "source_name": indicator["source_name"],
                "notes": indicator["notes"],
            }
            for indicator in self.storage.indicators(enabled_only=True)
            if indicator["tier"] == "unavailable"
        ]
        covered = {row["indicator_code"] for row in self.storage.latest_observations()}
        total = len(self.storage.indicators(enabled_only=True))
        # 公司级观测（company.xxx.*）不属于产业链指标，不计入覆盖率。
        covered_indicators = {
            code for code in covered if not code.startswith("company.")
        }
        return {
            "title": "数据质量",
            "sources": sources,
            "unavailable": unavailable,
            "covered": len(covered_indicators),
            "total": total,
            "note": "付费墙内与不可访问的指标无法采集，此处显式列出以免误读",
        }

    # ---------- 渲染 ----------

    def _render_table(self, headers: List[str], rows: List[List[str]]) -> str:
        if not rows:
            return "_本期无数据_\n"
        lines = ["| " + " | ".join(headers) + " |",
                 "| " + " | ".join("---" for _ in headers) + " |"]
        for row in rows:
            cells = [str(cell).replace("|", "\\|") for cell in row]
            lines.append("| " + " | ".join(cells) + " |")
        return "\n".join(lines) + "\n"

    def render_markdown(self, sections: List[dict], report_date: str) -> str:
        out: List[str] = [f"# 半导体产业情报日报 {report_date}", ""]

        for section in sections:
            out.append(f"## {section['title']}")
            out.append("")
            if section.get("note"):
                out.append(f"> {section['note']}")
                out.append("")

            title = section["title"]
            if title == "周期定位":
                out.append(
                    self._render_table(
                        ["指标", "最新值", "期间", "来源层级", "来源"],
                        [
                            [
                                r["name"],
                                r["value"],
                                r["period"],
                                r["tier_label"],
                                f"[{r['source']}]({r['source_url']})" if r["source_url"] else r["source"],
                            ]
                            for r in section["rows"]
                        ],
                    )
                )
                forecasts = section.get("forecasts") or []
                if forecasts:
                    out.append("**宏观预测值（不与已实现值混列）**\n")
                    out.append(
                        self._render_table(
                            ["指标", "预测值", "预测版本", "来源层级", "来源"],
                            [
                                [
                                    r["name"],
                                    f"{r['value']} {r['unit']}".strip(),
                                    r["period"],
                                    r["tier_label"],
                                    f"[{r['source']}]({r['source_url']})" if r["source_url"] else r["source"],
                                ]
                                for r in forecasts
                            ],
                        )
                    )
            elif title == "价格监控":
                out.append(
                    self._render_table(
                        ["指标", "最新均价", "涨跌", "连续", "序列长度", "覆盖区间", "来源层级"],
                        [
                            [
                                r["name"],
                                f"{r['avg']} {r['unit']}".strip(),
                                r["change_pct"],
                                f"{r['streak']} 期"
                                + ("涨" if r["direction"] == "up" else "跌" if r["direction"] == "down" else "")
                                if r["streak"]
                                else "—",
                                f"{r['series_length']} 期",
                                f"{r['coverage_from']} ~ {r['coverage_to']}".strip(" ~"),
                                r["tier_label"],
                            ]
                            for r in section["rows"]
                        ],
                    )
                )
            elif title == "传导映射":
                out.append(
                    self._render_table(
                        ["指标", "最新值", "关系", "公司", "市场", "敏感度", "传导逻辑"],
                        [
                            [
                                r["indicator_name"],
                                r["value"],
                                r["linkage_label"],
                                r["company"],
                                r["market"],
                                f"{r['sensitivity']:.2f}",
                                r["rationale"],
                            ]
                            for r in section["rows"]
                        ],
                    )
                )
            elif title == "估值与盈利":
                out.append(
                    self._render_table(
                        ["指标", "最新值", "期间", "来源层级"],
                        [
                            [r["name"], r["value"], r["period"], r["tier_label"]]
                            for r in section["rows"]
                        ],
                    )
                )
            elif title == "产业新闻":
                out.append(
                    self._render_table(
                        ["时间", "标题", "来源", "层级"],
                        [
                            [
                                r["published_at"],
                                f"[{r['title']}]({r['url']})" if r["url"] else r["title"],
                                r["source"],
                                r["tier_label"],
                            ]
                            for r in section["rows"]
                        ],
                    )
                )
            elif title == "数据质量":
                out.append(f"已覆盖指标 {section['covered']} / {section['total']} 个。\n")
                out.append("**数据源健康**\n")
                out.append(
                    self._render_table(
                        ["数据源", "最近成功", "连续失败", "产出条数", "错误"],
                        [
                            [
                                s["source"],
                                s["last_ok_at"],
                                s["consecutive_failures"],
                                s["obs_count"],
                                s["error"][:60],
                            ]
                            for s in section["sources"]
                        ],
                    )
                )
                out.append("**本期不可得的指标**（付费墙或源站不可访问）\n")
                out.append(
                    self._render_table(
                        ["指标", "应有来源", "原因"],
                        [
                            [u["name"], u["source_name"], u["notes"]]
                            for u in section["unavailable"]
                        ],
                    )
                )
            out.append("")

        out.append("---")
        out.append("")
        out.append(
            "*本简报由 for-a 半导体产业情报模块自动生成，仅作研究依据，不构成投资建议。*"
        )
        out.append(
            "*价格、销量、收入分别独立追踪，不做自动归因；产业链传导关系为人工标注。*"
        )
        return "\n".join(out)

    def build(self, report_date: Optional[str] = None) -> Report:
        """生成日报。``report_date`` 缺省用今天。"""
        today = datetime.now()
        date_str = report_date or today.strftime("%Y-%m-%d")
        sections = [
            self._section_cycle(),
            self._section_price(),
            self._section_linkage(),
            self._section_valuation(),
            self._section_news(),
            self._section_quality(),
        ]
        markdown = self.render_markdown(sections, date_str)
        return Report(
            report_date=date_str,
            markdown=markdown,
            sections=sections,
            generated_at=today,
        )
