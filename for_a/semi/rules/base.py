"""半导体规则引擎基类与工具函数。"""

from __future__ import annotations

import abc
import logging
from dataclasses import dataclass
from datetime import datetime
from typing import List, Optional

from ...models import Alert
from ..storage import SemiStorage

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class SemiRuleContext:
    """半导体规则执行上下文。"""

    storage: SemiStorage
    now: datetime


class SemiRule(abc.ABC):
    """半导体产业规则基类。

    与行情规则不同，半导体规则不依赖单只股票的 Quote 快照，
    而是从 SemiStorage 读取产业指标、现货价格、新闻等数据。
    """

    name: str = "semi_rule"
    level: str = "info"

    @abc.abstractmethod
    def evaluate(self, ctx: SemiRuleContext) -> List[Alert]:
        """返回命中的告警列表（未命中返回空列表）。"""


def make_semi_alert(
    rule: str,
    message: str,
    level: str,
    payload: Optional[dict] = None,
) -> Alert:
    """构造半导体告警。

    半导体告警不绑定单只证券，code 固定为 ``SEMI``，name 固定为 ``半导体``，
    quote_time 固定为 ``None``（产业数据无实时行情时间戳）。
    """
    return Alert(
        rule=rule,
        code="SEMI",
        name="半导体",
        message=message,
        level=level,
        quote_time=None,
        payload=payload or {},
    )


def streak_direction(values: List[float]) -> Optional[str]:
    """判断尾部是否连续单调递增/递减（至少 3 个点）。

    从最后一个点开始向前寻找连续单调的方向，若连续单调点数 >= 3 则返回
    ``"up"`` 或 ``"down"``，否则返回 ``None``。
    """
    n = len(values)
    if n < 3:
        return None
    # 用最后两个点确定方向
    if values[-1] > values[-2]:
        direction = "up"
    elif values[-1] < values[-2]:
        direction = "down"
    else:
        return None
    streak = 2
    for i in range(n - 2, 0, -1):
        if direction == "up" and values[i] > values[i - 1]:
            streak += 1
        elif direction == "down" and values[i] < values[i - 1]:
            streak += 1
        else:
            break
    return direction if streak >= 3 else None


def percentile_rank(value: float, history: List[float]) -> Optional[float]:
    """计算 value 在 history 中的百分位排名（0-100）。

    返回值表示 history 中小于 value 的比例 × 100。
    历史样本不足 20 时返回 ``None``，避免百分位失真。
    """
    if len(history) < 20:
        return None
    below = sum(1 for v in history if v < value)
    return below / len(history) * 100
