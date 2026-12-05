"""板块与源健康类产业规则。

板块规则用的都是 A 股口径的**代理指标**，所以消息里必须标明代理性质 ——
它们反映的是 A 股半导体板块，不能直接当成全球半导体景气度。
"""

from __future__ import annotations

import logging
from typing import List

from ...models import Alert
from .base import (
    SemiRule,
    SemiRuleContext,
    make_semi_alert,
    percentile_rank,
)

logger = logging.getLogger(__name__)


class ValuationExtremeRule(SemiRule):
    """板块估值处于自身历史极端分位。

    用的是系统自己累积的日频估值序列。分位样本不足时不下结论。
    """

    name = "semi_valuation_extreme"
    level = "warning"

    def evaluate(self, ctx: SemiRuleContext) -> List[Alert]:
        alerts: List[Alert] = []
        for code in ("sector.semi.pe_ttm", "sector.semi.pb_mrq"):
            indicator = ctx.storage.indicator(code)
            if indicator is None:
                continue
            rows = ctx.storage.observations(code, period_type="actual")
            points = [r["value_num"] for r in rows if r["value_num"] is not None]
            if len(points) < 20:
                continue
            latest = points[-1]
            rank = percentile_rank(points, latest)
            if rank is None:
                continue
            if rank >= ctx.valuation_percentile:
                side = "high"
                word = "高于"
            elif rank <= 100.0 - ctx.valuation_percentile:
                side = "low"
                word = "低于"
            else:
                continue
            message = (
                f"{indicator['name']} {latest} {indicator['unit']}，"
                f"{word}自身历史 {rank:.0f}% 分位"
                f"（样本 {len(points)} 个交易日，A 股板块口径）"
            )
            alerts.append(
                make_semi_alert(
                    rule=self.name,
                    code=code,
                    name=indicator["name"],
                    message=message,
                    level=self.level,
                    payload={
                        "indicator": code,
                        "percentile": round(rank, 2),
                        "percentile_side": side,
                        "latest": latest,
                        "series_length": len(points),
                        "period": rows[-1]["period"],
                    },
                    now=ctx.now,
                )
            )
        return alerts


class ProfitDeteriorationRule(SemiRule):
    """板块盈利同比恶化。

    毛利率同比下滑超过 5 个百分点是重点：它说明「价格上行没有传导到利润」，
    或者「需求没有兑现」。这是区分涨价周期与需求爆发的关键观察点。
    """

    name = "semi_profit_deterioration"
    level = "warning"

    #: 毛利率同比恶化多少个百分点算异常。
    THRESHOLD_PCT = 5.0

    def evaluate(self, ctx: SemiRuleContext) -> List[Alert]:
        alerts: List[Alert] = []
        for code in (
            "sector.semi.gross_margin",
            "sector.semi.revenue_yoy",
        ):
            indicator = ctx.storage.indicator(code)
            if indicator is None:
                continue
            rows = ctx.storage.observations(code, period_type="actual")
            points = [r["value_num"] for r in rows if r["value_num"] is not None]
            if len(points) < 2:
                continue
            latest = points[-1]
            previous = points[-2]
            delta = latest - previous
            # 毛利率看绝对百分点差；营收同比看降幅。
            if code.endswith("gross_margin"):
                worsened = delta <= -self.THRESHOLD_PCT
                unit_text = f"{delta:+.2f} 个百分点"
            else:
                worsened = delta <= -self.THRESHOLD_PCT
                unit_text = f"{delta:+.2f}%"
            if not worsened:
                continue
            message = (
                f"{indicator['name']} 由 {previous}{indicator['unit']} 变为 "
                f"{latest}{indicator['unit']}（{unit_text}），"
                f"需核对价格是否已传导到利润"
            )
            alerts.append(
                make_semi_alert(
                    rule=self.name,
                    code=code,
                    name=indicator["name"],
                    message=message,
                    level=self.level,
                    payload={
                        "indicator": code,
                        "period": rows[-1]["period"],
                        "previous": previous,
                        "latest": latest,
                        "delta": round(delta, 4),
                        "series_length": len(points),
                    },
                    now=ctx.now,
                )
            )
        return alerts


class CapitalOutflowRule(SemiRule):
    """板块资金大幅净流出。

    同花顺是唯一免费的板块级资金流来源，所以只在它可用时才有意义。
    """

    name = "semi_capital_outflow"
    level = "warning"

    def evaluate(self, ctx: SemiRuleContext) -> List[Alert]:
        alerts: List[Alert] = []
        code = "sector.semi.capital_flow"
        indicator = ctx.storage.indicator(code)
        if indicator is None:
            return alerts
        rows = ctx.storage.observations(code, period_type="actual")
        points = [r["value_num"] for r in rows if r["value_num"] is not None]
        if not points:
            return alerts
        latest = points[-1]
        if latest > ctx.capital_outflow_yi:
            return alerts
        message = (
            f"{indicator['name']} {latest} {indicator['unit']}，"
            f"超过净流出阈值 {ctx.capital_outflow_yi}（A 股板块口径）"
        )
        alerts.append(
            make_semi_alert(
                rule=self.name,
                code=code,
                name=indicator["name"],
                message=message,
                level=self.level,
                payload={
                    "indicator": code,
                    "period": rows[-1]["period"],
                    "latest": latest,
                    "threshold": ctx.capital_outflow_yi,
                    "series_length": len(points),
                },
                now=ctx.now,
            )
        )
        return alerts


class SourceFailureRule(SemiRule):
    """数据源健康告警。

    数据源连续失败时必须让人知道 —— 否则看板上「没数据」会被误读成
    「行业没动静」，这是研究系统最危险的静默失败。
    """

    name = "semi_source_failure"
    level = "warning"

    def evaluate(self, ctx: SemiRuleContext) -> List[Alert]:
        alerts: List[Alert] = []
        for row in ctx.storage.source_status():
            failures = row["consecutive_failures"]
            if failures < ctx.source_failure_count:
                continue
            message = (
                f"数据源 {row['source_name']} 连续失败 {failures} 次："
                f"{row['last_error'][:120]}"
            )
            alerts.append(
                make_semi_alert(
                    rule=self.name,
                    code=row["source_name"],
                    name=row["source_name"],
                    message=message,
                    level=self.level,
                    payload={
                        "source": row["source_name"],
                        "consecutive_failures": failures,
                        "error": row["last_error"][:300],
                    },
                    now=ctx.now,
                )
            )
        return alerts
