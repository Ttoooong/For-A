"""产业级规则基类。

与 ``for_a.rules`` 的差别：产业规则没有单一股票标的，而是围绕「指标」和「板块」。
所以这里不强制依赖 :class:`~for_a.models.Quote`，而是提供
:func:`make_semi_alert` 直接构造告警，并约定 ``code`` 字段放指标码/板块码。

告警最终仍然走 ``for_a.alerts`` 的既有出口（控制台/飞书/钉钉/企微），零改动复用。
"""

from __future__ import annotations

import abc
from dataclasses import dataclass
from datetime import datetime
from typing import List, Optional

from ...models import Alert
from ..storage import SemiStorage


@dataclass
class SemiRuleContext:
    """产业规则执行上下文。"""

    storage: SemiStorage
    now: datetime
    price_trend_streak: int = 3
    price_trend_threshold_pct: float = 2.0
    price_spike_threshold_pct: float = 8.0
    valuation_percentile: float = 90.0
    capital_outflow_yi: float = -50.0
    source_failure_count: int = 3


class SemiRule(abc.ABC):
    """产业级规则基类。"""

    name: str = "semi_rule"
    level: str = "info"

    @abc.abstractmethod
    def evaluate(self, ctx: SemiRuleContext) -> List[Alert]:
        """返回命中的告警列表（未命中返回空列表）。"""


def make_semi_alert(
    rule: str,
    code: str,
    name: str,
    message: str,
    level: str = "info",
    payload: Optional[dict] = None,
    now: Optional[datetime] = None,
) -> Alert:
    """构造产业级告警。

    ``code`` 放指标码或板块码，``name`` 放人类可读名称。
    """
    return Alert(
        rule=rule,
        code=code,
        name=name,
        message=message,
        level=level,
        quote_time=now,
        payload=payload or {},
    )


def streak_direction(values: List[float]) -> tuple[int, str]:
    """判断末尾的连续同向变动。

    返回 ``(连续期数, 方向)``，方向为 ``"up"`` / ``"down"`` / ``"flat"``。
    序列为空时返回 ``(0, "flat")``。
    """
    if len(values) < 2:
        return 0, "flat"
    last = values[-1]
    previous = values[-2]
    if last == previous:
        return 0, "flat"
    direction = "up" if last > previous else "down"
    streak = 1
    for i in range(len(values) - 1, 0, -1):
        current, prior = values[i], values[i - 1]
        if current == prior:
            break
        step = "up" if current > prior else "down"
        if step != direction:
            break
        streak += 1
    return streak, direction


def percentile_rank(values: List[float], target: float) -> Optional[float]:
    """求 ``target`` 在 ``values`` 中的分位（0~100）。

    数据不足 20 个点时返回 ``None`` —— 样本太少时的分位没有统计意义，
    宁可不给结论，也不要给一个看起来精确的假数字。
    """
    if len(values) < 20:
        return None
    below = sum(1 for item in values if item < target)
    equal = sum(1 for item in values if item == target)
    return (below + equal * 0.5) / len(values) * 100.0
