"""价格类产业规则。

用户方法论里最关键的一条纪律是「价格、销量、收入不能混为一谈」。
所以这些规则只看**价格序列**本身，不掺销量或营收，触发时也只陈述价格事实。

两个提醒：
* 现货价没有免费历史，序列靠系统自己每天累积。序列太短时不下结论 ——
  三期以下只能叫「异动」，不能叫「趋势」。
* 阈值是「值得看一眼」的门槛，不是买卖信号。
"""

from __future__ import annotations

import logging
from typing import List

from ...models import Alert
from .base import SemiRule, SemiRuleContext, make_semi_alert, streak_direction

logger = logging.getLogger(__name__)

#: 现货价类指标的标识前缀。只有这些指标参与价格趋势判断。
_PRICE_PREFIX = "price."


class PriceTrendRule(SemiRule):
    """现货价连续同向变动。

    连续 N 期同向且累计幅度超过阈值时告警。这是最接近「周期拐点」的信号，
    但现货价灵敏、易受短期供需扰动，所以只标 warning。
    """

    name = "semi_price_trend"
    level = "warning"

    def evaluate(self, ctx: SemiRuleContext) -> List[Alert]:
        alerts: List[Alert] = []
        for indicator in ctx.storage.indicators(enabled_only=True):
            if not indicator["code"].startswith(_PRICE_PREFIX):
                continue
            if indicator["tier"] == "unavailable":
                continue
            rows = ctx.storage.observations(indicator["code"], period_type="actual")
            points = [r["value_num"] for r in rows if r["value_num"] is not None]
            if len(points) < ctx.price_trend_streak:
                continue
            streak, direction = streak_direction(points)
            if streak < ctx.price_trend_streak:
                continue
            base = points[-1 - ctx.price_trend_streak]
            latest = points[-1]
            if not base:
                continue
            change_pct = (latest - base) / abs(base) * 100.0
            if abs(change_pct) < ctx.price_trend_threshold_pct:
                continue
            word = "连续上涨" if direction == "up" else "连续下跌"
            message = (
                f"{indicator['name']} {word} {streak} 期"
                f"（累计 {change_pct:+.2f}%，最新 {latest} {indicator['unit']}）"
            )
            alerts.append(
                make_semi_alert(
                    rule=self.name,
                    code=indicator["code"],
                    name=indicator["name"],
                    message=message,
                    level=self.level,
                    payload={
                        "indicator": indicator["code"],
                        "streak": streak,
                        "direction": direction,
                        "change_pct": round(change_pct, 4),
                        "latest": latest,
                        "period": rows[-1]["period"],
                        "series_length": len(points),
                        "tier": indicator["tier"],
                    },
                    now=ctx.now,
                )
            )
        return alerts


class PriceSpikeRule(SemiRule):
    """单期价格异动。

    单期幅度超过阈值可能是供需突变（如停产、涨价函），也可能是页面数据错误，
    所以级别设为 critical 但消息里标明来源与原始值，方便人工复核。
    """

    name = "semi_price_spike"
    level = "critical"

    def evaluate(self, ctx: SemiRuleContext) -> List[Alert]:
        alerts: List[Alert] = []
        for indicator in ctx.storage.indicators(enabled_only=True):
            if not indicator["code"].startswith(_PRICE_PREFIX):
                continue
            if indicator["tier"] == "unavailable":
                continue
            rows = ctx.storage.observations(indicator["code"], period_type="actual")
            points = [r["value_num"] for r in rows if r["value_num"] is not None]
            if len(points) < 2:
                continue
            base = points[-2]
            latest = points[-1]
            if not base:
                continue
            change_pct = (latest - base) / abs(base) * 100.0
            if abs(change_pct) < ctx.price_spike_threshold_pct:
                continue
            message = (
                f"{indicator['name']} 单期变动 {change_pct:+.2f}%"
                f"（{base} → {latest} {indicator['unit']}），需人工复核"
            )
            alerts.append(
                make_semi_alert(
                    rule=self.name,
                    code=indicator["code"],
                    name=indicator["name"],
                    message=message,
                    level=self.level,
                    payload={
                        "indicator": indicator["code"],
                        "period": rows[-1]["period"],
                        "change_pct": round(change_pct, 4),
                        "previous": base,
                        "latest": latest,
                        "series_length": len(points),
                        "source_url": indicator["source_url"],
                        "tier": indicator["tier"],
                    },
                    now=ctx.now,
                )
            )
        return alerts
