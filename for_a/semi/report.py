"""半导体产业日报生成器。"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Dict, List, Optional

from .models import (
    LINKAGE_BENCHMARK,
    LINKAGE_BENEFICIARY,
    LINKAGE_COST_BEARER,
    LINKAGE_EXPOSURE,
    Report,
    TIER_INDUSTRY_PRESS,
    TIER_MARKET,
    TIER_OFFICIAL,
    TIER_PROXY,
    TIER_SPOT_QUOTE,
    TIER_UNAVAILABLE,
)
from .storage import SemiStorage

logger = logging.getLogger(__name__)

# 数据源分层标签
TIER_LABELS: Dict[str, str] = {
    TIER_OFFICIAL: "官方统计",
    TIER_INDUSTRY_PRESS: "产业新闻",
    TIER_SPOT_QUOTE: "现货报价",
    TIER_PROXY: "代理指标",
    TIER_MARKET: "市场行情",
    TIER_UNAVAILABLE: "数据不可得",
}

# 传导链联动类型标签
LINKAGE_LABELS: Dict[str, str] = {
    LINKAGE_BENEFICIARY: "受益",
    LINKAGE_COST_BEARER: "承压",
    LINKAGE_EXPOSURE: "敞口",
    LINKAGE_BENCHMARK: "基准",
}

# 传导映射章节展示的关键指标
_KEY_INDICATORS = [
    "wsts_global_sales",
    "wsts_global_growth",
    "wsts_memory_sales",
    "dram_spot_price",
    "nand_spot_price",
    "sector_pe",
    "sector_gross_margin",
]

# 估值与盈利章节展示的指标
_VALUATION_INDICATORS = [
    ("sector_pe", "板块PE"),
    ("sector_pb", "板块PB"),
    ("sector_gross_margin", "板块毛利率"),
    ("sector_net_inflow", "板块主力资金净流入"),
]


class SemiReportBuilder:
    """半导体产业日报生成器。

    生成包含 6 个章节的 Markdown 日报：
    周期定位、价格监控、传导映射、估值与盈利、产业新闻、数据质量。
    """

    def __init__(self, storage: SemiStorage) -> None:
        self.storage = storage

    def build(self, date: Optional[str] = None) -> Report:
        """生成半导体产业日报。"""
        date = date or datetime.now().strftime("%Y-%m-%d")
        title = f"半导体产业日报 {date}"
        chapters: List[str] = []
        for builder in (
            self._chapter_cycle,
            self._chapter_price,
            self._chapter_linkage,
            self._chapter_valuation,
            self._chapter_news,
            self._chapter_quality,
        ):
            try:
                chapters.append(builder())
            except Exception:  # noqa: BLE001
                logger.warning("生成日报章节 %s 失败", builder.__name__, exc_info=True)
                chapters.append(f"## {builder._chapter_title}\n\n> 本章节生成失败。\n")
        markdown = "\n\n".join(chapters)
        return Report(
            date=date,
            title=title,
            markdown=markdown,
            created_at=datetime.now().isoformat(timespec="seconds"),
        )

    # ---- 第一章：周期定位 ----

    def _chapter_cycle(self) -> str:
        self._chapter_title = "1. 周期定位"
        lines = ["## 1. 周期定位", ""]
        sales = self.storage.observations("wsts_global_sales", limit=12)
        growth = self.storage.observations("wsts_global_growth", limit=12)
        forecast_sales = self.storage.observations("wsts_forecast_global", limit=5)
        forecast_growth = self.storage.observations("wsts_forecast_growth", limit=5)

        if sales:
            lines.append("### 全球半导体销售额（实际）")
            lines.append("")
            lines.append("| 周期 | 销售额(B USD) | 同比增长率(%) |")
            lines.append("|------|-------------|-------------|")
            growth_map = {
                g["period"]: g.get("value")
                for g in growth
                if g.get("value") is not None
            }
            for o in sales[:6]:
                period = o.get("period", "")
                value = o.get("value", "")
                g = growth_map.get(period, "")
                lines.append(f"| {period} | {value} | {g} |")
            lines.append("")

        if forecast_sales:
            lines.append("### WSTS 市场预测")
            lines.append("")
            lines.append("| 周期 | 预测销售额(B USD) | 预测增长率(%) |")
            lines.append("|------|------------------|-------------|")
            fg_map = {
                g["period"]: g.get("value")
                for g in forecast_growth
                if g.get("value") is not None
            }
            for o in forecast_sales:
                period = o.get("period", "")
                value = o.get("value", "")
                g = fg_map.get(period, "")
                lines.append(f"| {period} | {value} | {g} |")
            lines.append("")

        if not sales and not forecast_sales:
            lines.append("> 暂无 WSTS 官方统计数据。")
            lines.append("")

        return "\n".join(lines)

    # ---- 第二章：价格监控 ----

    def _chapter_price(self) -> str:
        self._chapter_title = "2. 价格监控"
        lines = ["## 2. 价格监控", ""]
        all_prices = self.storage.prices(limit=1000)
        if not all_prices:
            lines.append("> 暂无现货价格数据。")
            lines.append("")
            return "\n".join(lines)

        varieties = list(dict.fromkeys(
            p["variety"] for p in all_prices if p.get("variety")
        ))

        # 最新报价表
        lines.append("### 最新现货报价")
        lines.append("")
        lines.append("| 品种 | 最新价 | 单位 | 涨跌幅(%) | 报价时间 |")
        lines.append("|------|--------|------|----------|---------|")
        for variety in varieties:
            latest = self.storage.prices(variety=variety, limit=1)
            if not latest:
                continue
            p = latest[0]
            lines.append(
                f"| {variety} | {p.get('price', '')} | {p.get('unit', '')} "
                f"| {p.get('change_pct', '')} | {p.get('quoted_at', '')} |"
            )
        lines.append("")

        # 趋势分析
        lines.append("### 价格趋势分析")
        lines.append("")
        lines.append("| 品种 | 最近报价数 | 最新价 | 趋势 |")
        lines.append("|------|----------|--------|------|")
        for variety in varieties:
            series = self.storage.price_series(variety, limit=20)
            values = [
                p["price"] for p in series
                if p.get("price") is not None
            ]
            if not values:
                lines.append(f"| {variety} | 0 | - | - |")
                continue
            trend = self._trend_label(values)
            lines.append(
                f"| {variety} | {len(values)} | {values[-1]} | {trend} |"
            )
        lines.append("")

        return "\n".join(lines)

    # ---- 第三章：传导映射 ----

    def _chapter_linkage(self) -> str:
        self._chapter_title = "3. 传导映射"
        lines = ["## 3. 传导映射", ""]
        has_data = False
        for ind_code in _KEY_INDICATORS:
            obs = self.storage.observations(ind_code, limit=1)
            if not obs or obs[0].get("value") is None:
                continue
            links = self.storage.linkage_for_indicator(ind_code)
            if not links:
                continue
            has_data = True
            ind_info = self.storage.indicator(ind_code)
            ind_name = ind_info["name"] if ind_info else ind_code
            value = obs[0]["value"]
            unit = obs[0].get("unit", "")
            lines.append(f"### {ind_name}（{value} {unit}）")
            lines.append("")
            lines.append("| 公司 | 市场 | 联动类型 | 敏感度 | 逻辑 |")
            lines.append("|------|------|---------|--------|------|")
            for link in links[:10]:
                company_name = link.get("company_name", "")
                market = link.get("market", "")
                linkage = LINKAGE_LABELS.get(
                    link.get("linkage", ""), link.get("linkage", "")
                )
                sensitivity = link.get("sensitivity", "")
                rationale = link.get("rationale", "")
                lines.append(
                    f"| {company_name} | {market} | {linkage} "
                    f"| {sensitivity} | {rationale} |"
                )
            lines.append("")

        if not has_data:
            lines.append("> 暂无传导映射数据。")
            lines.append("")

        return "\n".join(lines)

    # ---- 第四章：估值与盈利 ----

    def _chapter_valuation(self) -> str:
        self._chapter_title = "4. 估值与盈利"
        lines = ["## 4. 估值与盈利", ""]
        lines.append("| 指标 | 最新值 | 单位 | 周期 |")
        lines.append("|------|--------|------|------|")
        has_data = False
        for code, label in _VALUATION_INDICATORS:
            obs = self.storage.observations(code, limit=1)
            if not obs:
                continue
            has_data = True
            value = obs[0].get("value", "")
            unit = obs[0].get("unit", "")
            period = obs[0].get("period", "")
            lines.append(f"| {label} | {value} | {unit} | {period} |")
        lines.append("")

        if not has_data:
            lines.insert(-1, "> 暂无估值与盈利数据。")

        return "\n".join(lines)

    # ---- 第五章：产业新闻 ----

    def _chapter_news(self) -> str:
        self._chapter_title = "5. 产业新闻"
        lines = ["## 5. 产业新闻", ""]
        news = self.storage.news(limit=10)
        if not news:
            lines.append("> 暂无产业新闻。")
            lines.append("")
            return "\n".join(lines)
        lines.append("| 发布时间 | 来源 | 标题 |")
        lines.append("|---------|------|------|")
        for n in news:
            published = n.get("published_at", "")
            source = n.get("source", "")
            title = n.get("title", "")
            lines.append(f"| {published} | {source} | {title} |")
        lines.append("")
        return "\n".join(lines)

    # ---- 第六章：数据质量 ----

    def _chapter_quality(self) -> str:
        self._chapter_title = "6. 数据质量"
        lines = ["## 6. 数据质量", ""]

        # 数据源健康状态
        statuses = self.storage.source_status()
        lines.append("### 数据源健康状态")
        lines.append("")
        if statuses:
            lines.append("| 数据源 | 状态 | 详情 | 检查时间 |")
            lines.append("|--------|------|------|---------|")
            for s in statuses:
                ok = "正常" if s.get("ok") else "异常"
                lines.append(
                    f"| {s.get('source', '')} | {ok} "
                    f"| {s.get('detail', '')} | {s.get('checked_at', '')} |"
                )
        else:
            lines.append("> 暂无数据源健康状态记录。")
        lines.append("")

        # 数据不可得指标
        indicators = self.storage.indicators()
        unavailable = [
            i for i in indicators if i.get("tier") == TIER_UNAVAILABLE
        ]
        lines.append("### 数据不可得指标")
        lines.append("")
        if unavailable:
            lines.append("| 指标代码 | 指标名称 | 数据源 | 说明 |")
            lines.append("|---------|---------|--------|------|")
            for i in unavailable:
                lines.append(
                    f"| {i.get('code', '')} | {i.get('name', '')} "
                    f"| {i.get('source', '')} | 数据不可得 |"
                )
        else:
            lines.append("> 暂无不可得指标。")
        lines.append("")

        return "\n".join(lines)

    # ---- 工具方法 ----

    @staticmethod
    def _trend_label(values: List[float]) -> str:
        """根据价格序列尾部趋势返回中文标签。"""
        n = len(values)
        if n < 3:
            return "数据不足"
        if values[-1] > values[-2] > values[-3]:
            return "上涨"
        if values[-1] < values[-2] < values[-3]:
            return "下跌"
        if values[-1] > values[-2]:
            return "震荡偏强"
        if values[-1] < values[-2]:
            return "震荡偏弱"
        return "持平"
