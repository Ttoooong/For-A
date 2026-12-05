"""价格类规则：价格趋势、价格异动。"""

from __future__ import annotations

import logging
from typing import List

from ...models import Alert
from .base import (
    SemiRule,
    SemiRuleContext,
    make_semi_alert,
    streak_direction,
)

logger = logging.getLogger(__name__)


class SemiPriceTrendRule(SemiRule):
    """现货价格连续趋势告警。

    检查各品种最近 3 个及以上报价是否单调递增/递减，
    命中时生成 info 级告警。
    """

    name = "semi_price_trend"
    level = "info"

    def evaluate(self, ctx: SemiRuleContext) -> List[Alert]:
        alerts: List[Alert] = []
        # 获取所有品种
        all_prices = ctx.storage.prices(limit=1000)
        if not all_prices:
            return alerts
        varieties = list(dict.fromkeys(
            p["variety"] for p in all_prices if p.get("variety")
        ))
        for variety in varieties:
            try:
                series = ctx.storage.price_series(variety, limit=50)
            except Exception:  # noqa: BLE001
                logger.warning("获取品种 %s 价格序列失败", variety)
                continue
            values = [
                p["price"] for p in series
                if p.get("price") is not None
            ]
            if len(values) < 3:
                continue
            direction = streak_direction(values)
            if direction is None:
                continue
            last = series[-1]
            last_price = last.get("price")
            quoted_at = last.get("quoted_at", "")
            label = "上涨" if direction == "up" else "下跌"
            message = (
                f"{variety} 现货价格连续{label}（最近 {len(values)} 个报价），"
                f"最新价 {last_price} {last.get('unit', '')}（{quoted_at}）"
            )
            alerts.append(
                make_semi_alert(
                    self.name,
                    message,
                    self.level,
                    {
                        "variety": variety,
                        "direction": direction,
                        "last_price": last_price,
                        "quoted_at": quoted_at,
                    },
                )
            )
        return alerts


class SemiPriceSpikeRule(SemiRule):
    """现货价格单日异动告警。

    检查各品种最新报价的 change_pct，绝对值超过 10% 时生成 warning 级告警。
    """

    name = "semi_price_spike"
    level = "warning"

    def evaluate(self, ctx: SemiRuleContext) -> List[Alert]:
        alerts: List[Alert] = []
        all_prices = ctx.storage.prices(limit=1000)
        if not all_prices:
            return alerts
        varieties = list(dict.fromkeys(
            p["variety"] for p in all_prices if p.get("variety")
        ))
        for variety in varieties:
            latest = ctx.storage.prices(variety=variety, limit=1)
            if not latest:
                continue
            p = latest[0]
            change_pct = p.get("change_pct")
            if change_pct is None:
                continue
            if abs(change_pct) <= 10:
                continue
            direction = "上涨" if change_pct > 0 else "下跌"
            message = (
                f"{variety} 现货价格单日{direction} {change_pct:+.2f}%，"
                f"最新价 {p.get('price')} {p.get('unit', '')}"
            )
            alerts.append(
                make_semi_alert(
                    self.name,
                    message,
                    self.level,
                    {
                        "variety": variety,
                        "change_pct": change_pct,
                        "price": p.get("price"),
                        "quoted_at": p.get("quoted_at", ""),
                    },
                )
            )
        return alerts
