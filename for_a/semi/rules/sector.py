"""板块类规则：估值极值、盈利恶化、资金流出、数据源故障。"""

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


class SemiValuationExtremeRule(SemiRule):
    """板块估值极值告警。

    检查 sector_pe 是否处于历史最高/最低 10% 分位，
    需要 20 条以上历史数据才能计算百分位。
    """

    name = "semi_valuation_extreme"
    level = "warning"

    def evaluate(self, ctx: SemiRuleContext) -> List[Alert]:
        alerts: List[Alert] = []
        obs = ctx.storage.observations("sector_pe", limit=100)
        # 按 period DESC 返回，第一条为最新
        values = [
            o["value"] for o in obs
            if o.get("value") is not None
        ]
        if not values:
            return alerts
        latest = values[0]
        history = values[1:]
        pct = percentile_rank(latest, history)
        if pct is None:
            return alerts
        if pct >= 90:
            message = (
                f"半导体板块PE {latest:.2f}，处于历史 {pct:.0f}% 分位，"
                f"估值偏高（前10%极值区）"
            )
            alerts.append(
                make_semi_alert(
                    self.name, message, self.level,
                    {"pe": latest, "percentile": round(pct, 1), "zone": "high"},
                )
            )
        elif pct <= 10:
            message = (
                f"半导体板块PE {latest:.2f}，处于历史 {pct:.0f}% 分位，"
                f"估值偏低（后10%极值区）"
            )
            alerts.append(
                make_semi_alert(
                    self.name, message, self.level,
                    {"pe": latest, "percentile": round(pct, 1), "zone": "low"},
                )
            )
        return alerts


class SemiProfitDeteriorationRule(SemiRule):
    """板块盈利恶化告警。

    检查 sector_gross_margin 是否环比下降超过 3 个百分点。
    """

    name = "semi_profit_deterioration"
    level = "warning"

    def evaluate(self, ctx: SemiRuleContext) -> List[Alert]:
        alerts: List[Alert] = []
        obs = ctx.storage.observations("sector_gross_margin", limit=10)
        values = [
            o["value"] for o in obs
            if o.get("value") is not None
        ]
        if len(values) < 2:
            return alerts
        current = values[0]
        previous = values[1]
        drop = previous - current
        if drop > 3:
            message = (
                f"半导体板块毛利率环比下降 {drop:.2f} 个百分点，"
                f"从 {previous:.2f}% 降至 {current:.2f}%"
            )
            alerts.append(
                make_semi_alert(
                    self.name, message, self.level,
                    {
                        "current_margin": current,
                        "previous_margin": previous,
                        "drop_pp": round(drop, 2),
                    },
                )
            )
        return alerts


class SemiCapitalOutflowRule(SemiRule):
    """板块主力资金大幅流出告警。

    检查 sector_net_inflow 最新值，若为负且绝对值超过 10 亿则告警。
    """

    name = "semi_capital_outflow"
    level = "info"

    def evaluate(self, ctx: SemiRuleContext) -> List[Alert]:
        alerts: List[Alert] = []
        obs = ctx.storage.observations("sector_net_inflow", limit=1)
        if not obs:
            return alerts
        value = obs[0].get("value")
        if value is None:
            return alerts
        if value < 0 and abs(value) > 10:
            message = (
                f"半导体板块主力资金净流出 {abs(value):.2f} 亿，"
                f"超过 10 亿阈值"
            )
            alerts.append(
                make_semi_alert(
                    self.name, message, self.level,
                    {"net_inflow": value, "period": obs[0].get("period", "")},
                )
            )
        return alerts


class SemiSourceFailureRule(SemiRule):
    """数据源故障告警。

    检查 source_status 中是否有 ok=False 的数据源，
    命中时逐条生成 warning 级告警。
    """

    name = "semi_source_failure"
    level = "warning"

    def evaluate(self, ctx: SemiRuleContext) -> List[Alert]:
        alerts: List[Alert] = []
        statuses = ctx.storage.source_status()
        if not statuses:
            return alerts
        for s in statuses:
            if s.get("ok"):
                continue
            source = s.get("source", "")
            detail = s.get("detail", "")
            checked_at = s.get("checked_at", "")
            message = f"数据源 {source} 异常：{detail or '未知原因'}（检查时间 {checked_at}）"
            alerts.append(
                make_semi_alert(
                    self.name, message, self.level,
                    {"source": source, "detail": detail, "checked_at": checked_at},
                )
            )
        return alerts
