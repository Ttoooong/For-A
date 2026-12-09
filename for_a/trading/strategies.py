"""策略层：把行情序列翻译成买卖信号。

沿用 :mod:`for_a.rules` 的设计思路——基类定义接口，具体策略实现
``generate``，再由注册表统一构造。区别在于规则产出的是告警，
策略产出的是**带方向的交易信号**。

策略只能看到"截至昨日收盘"的历史，引擎负责保证这一点，避免未来函数。
"""

from __future__ import annotations

import abc
from typing import List, Optional, Type

from .models import Bar, Position, Signal


class Strategy(abc.ABC):
    """日频交易策略。"""

    name: str = "strategy"

    @abc.abstractmethod
    def generate(
        self,
        history: List[Bar],
        position: Optional[Position],
    ) -> Optional[Signal]:
        """产生一个信号；返回 ``None`` 表示本日不操作。"""

    def reset(self) -> None:
        """重置内部状态（逐日推进时每个交易周期开始前调用）。"""


class DoubleMaStrategy(Strategy):
    """双均线趋势跟踪。

    短均线上穿长均线（金叉）买入，下穿（死叉）卖出。趋势策略在震荡市里
    会被反复打脸，这是策略本身的性质，不是实现问题。

    ``max_positions`` 限制同时持有的标的数，配合引擎的资金分配。
    """

    name = "double_ma"

    def __init__(self, fast: int = 5, slow: int = 20, max_positions: int = 5) -> None:
        if fast >= slow:
            raise ValueError(f"快线周期({fast})必须小于慢线周期({slow})")
        if fast < 1:
            raise ValueError(f"快线周期({fast})必须大于 0")
        self.fast = fast
        self.slow = slow
        self.max_positions = max(1, max_positions)

    def _ma(self, closes: List[float], window: int) -> Optional[float]:
        if len(closes) < window:
            return None
        return sum(closes[-window:]) / window

    def generate(
        self,
        history: List[Bar],
        position: Optional[Position],
    ) -> Optional[Signal]:
        # slow_prev 需要 slow+1 根历史才能算出
        if len(history) < self.slow + 1:
            return None

        closes = [b.close for b in history]
        fast_now = self._ma(closes, self.fast)
        slow_now = self._ma(closes, self.slow)
        fast_prev = self._ma(closes[:-1], self.fast)
        slow_prev = self._ma(closes[:-1], self.slow)
        if None in (fast_now, slow_now, fast_prev, slow_prev):
            return None

        price = history[-1].close
        held = position is not None and position.shares > 0

        # 金叉：快线从下向上穿越慢线
        if fast_prev <= slow_prev and fast_now > slow_now:
            if held:
                return None
            return Signal(
                code=history[-1].code,
                action="buy",
                price=price,
                reason=f"金叉 MA{self.fast}({fast_now:.2f}) 上穿 MA{self.slow}({slow_now:.2f})",
            )

        # 死叉：快线从上向下穿越慢线
        if fast_prev >= slow_prev and fast_now < slow_now:
            if not held:
                return None
            return Signal(
                code=history[-1].code,
                action="sell",
                price=price,
                reason=f"死叉 MA{self.fast}({fast_now:.2f}) 下穿 MA{self.slow}({slow_now:.2f})",
            )

        return None


class MomentumStrategy(Strategy):
    """动量突破：涨跌幅创新高且站上均线时买入，跌破均线时卖出。

    与双均线相比，对"横盘后放量"的行情更敏感一些。
    """

    name = "momentum"

    def __init__(
        self,
        lookback: int = 10,
        ma_window: int = 20,
        stop_loss_pct: float = 8.0,
    ) -> None:
        if lookback < 2:
            raise ValueError(f"回看窗口({lookback})必须至少为 2")
        self.lookback = lookback
        self.ma_window = ma_window
        self.stop_loss_pct = stop_loss_pct

    def generate(
        self,
        history: List[Bar],
        position: Optional[Position],
    ) -> Optional[Signal]:
        if len(history) < max(self.lookback, self.ma_window) + 1:
            return None

        closes = [b.close for b in history]
        ma = sum(closes[-self.ma_window :]) / self.ma_window
        price = closes[-1]
        code = history[-1].code

        if position is not None and position.shares > 0:
            # 跌破均线或触发止损就清仓
            if price < ma:
                return Signal(
                    code=code,
                    action="sell",
                    price=price,
                    reason=f"收盘价 {price:.2f} 跌破 MA{self.ma_window}({ma:.2f})",
                )
            if position.avg_cost > 0:
                drop = (price - position.avg_cost) / position.avg_cost * 100.0
                if drop <= -abs(self.stop_loss_pct):
                    return Signal(
                        code=code,
                        action="sell",
                        price=price,
                        reason=f"触发止损 {self.stop_loss_pct:.1f}%（持仓收益 {drop:.2f}%）",
                    )
            return None

        window = closes[-self.lookback :]
        # 与"前 lookback 日的最高价"比较，窗口已含当日故取前 lookback-1 日
        prior_high = max(window[:-1]) if len(window) > 1 else window[0]
        if price >= prior_high and price > ma:
            gain = (price - closes[-self.lookback - 1]) / closes[-self.lookback - 1] * 100.0
            return Signal(
                code=code,
                action="buy",
                price=price,
                reason=(
                    f"突破 {self.lookback} 日新高 {price:.2f}，"
                    f"站上 MA{self.ma_window}({ma:.2f})，区间涨幅 {gain:.2f}%"
                ),
            )
        return None


STRATEGY_NAMES = ("double_ma", "momentum")

_REGISTRY: dict[str, Type[Strategy]] = {
    DoubleMaStrategy.name: DoubleMaStrategy,
    MomentumStrategy.name: MomentumStrategy,
}


def build_strategy(name: str, **params) -> Strategy:
    """按名称与参数构造策略（与 ``build_rules`` 同风格）。"""
    if name not in _REGISTRY:
        raise ValueError(f"未知策略: {name}，可选: {', '.join(STRATEGY_NAMES)}")
    cls = _REGISTRY[name]
    valid = cls.__init__.__code__.co_varnames[1:]
    filtered = {k: v for k, v in params.items() if k in valid and v is not None}
    try:
        return cls(**filtered)
    except TypeError as exc:
        raise ValueError(f"策略 {name} 参数无效: {exc}") from exc
