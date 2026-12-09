"""量化模拟盘的领域模型。

单位约定与 :mod:`for_a.models` 保持一致：价格单位 **元**，成交量单位 **股**，
成交额单位 **元**。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional


@dataclass(slots=True)
class Bar:
    """一根日线。

    ``adjust`` 显式记录复权口径（``qfq`` 前复权 / ``hfq`` 后复权 / ``none`` 不复权），
    避免"复权口径必须显式声明"这条约束在回测里被悄悄丢掉。

    ``is_closed`` 表示这根日线是否已经收盘。今日的日线是**盘中实时**的，
    成交量与价格都还在变，把它当作已收盘的结算价算净值会失真。
    """

    code: str
    date: str
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0
    amount: float = 0.0
    adjust: str = "qfq"
    is_closed: bool = True

    @property
    def is_one_word_board(self) -> bool:
        """一字板：开高低收完全相同，全天封在同一个价位。

        这种日子挂单基本成交不了，回测里按"不可成交"处理。
        """
        return self.open > 0 and self.high == self.low == self.close == self.open


@dataclass(slots=True)
class Signal:
    """策略信号。

    ``action`` 取 ``buy`` / ``sell`` / ``hold``；``target_weight`` 是目标仓位占比
    （0~1），引擎据此分配资金。0 表示由引擎按剩余名额均分。
    """

    code: str
    action: str
    price: float
    reason: str = ""
    target_weight: float = 0.0


@dataclass(slots=True)
class Order:
    """一笔委托（撮合后的结果）。"""

    code: str
    side: str  # buy | sell
    price: float
    shares: int
    status: str = "filled"  # filled | rejected
    reason: str = ""


@dataclass(slots=True)
class Position:
    """持仓。

    ``locked_shares`` 是 T+1 冻结的股数：当日买入的部分当日不可卖出，
    次一交易日自动解锁。
    """

    code: str
    name: str
    shares: int
    avg_cost: float
    last_price: float = 0.0
    locked_shares: int = 0

    @property
    def market_value(self) -> float:
        return self.shares * self.last_price

    @property
    def cost_value(self) -> float:
        return self.shares * self.avg_cost

    @property
    def sellable_shares(self) -> int:
        """当前可卖出的股数。"""
        return max(0, self.shares - self.locked_shares)

    @property
    def pnl(self) -> float:
        return self.market_value - self.cost_value

    @property
    def pnl_pct(self) -> float:
        """持仓收益率（%）。"""
        if self.avg_cost <= 0:
            return 0.0
        return (self.last_price - self.avg_cost) / self.avg_cost * 100.0


@dataclass(slots=True)
class Trade:
    """一笔成交。"""

    date: str
    code: str
    name: str
    side: str  # buy | sell
    price: float
    shares: int
    amount: float
    fee: float
    pnl: float = 0.0
    reason: str = ""


@dataclass(slots=True)
class DailyEquity:
    """某一交易日收盘后的账户快照。"""

    date: str
    equity: float
    cash: float
    market_value: float
    positions: Dict[str, Position] = field(default_factory=dict)


@dataclass(slots=True)
class PaperResult:
    """一次模拟盘运行的完整结果。"""

    initial_capital: float
    strategy_name: str
    symbols: List[str]
    days: List[DailyEquity] = field(default_factory=list)
    trades: List[Trade] = field(default_factory=list)
    skipped: List[str] = field(default_factory=list)
    errors: Dict[str, str] = field(default_factory=dict)

    @property
    def final_equity(self) -> float:
        """期末权益。没有跑出任何一天时返回初始本金，而不是 0。"""
        if not self.days:
            return self.initial_capital
        return self.days[-1].equity

    @property
    def has_result(self) -> bool:
        """是否真的跑出了结果。"""
        return bool(self.days)

    @property
    def total_pnl(self) -> float:
        return self.final_equity - self.initial_capital

    @property
    def total_return_pct(self) -> float:
        if self.initial_capital <= 0:
            return 0.0
        return self.total_pnl / self.initial_capital * 100.0

    @property
    def max_drawdown_pct(self) -> float:
        """最大回撤（%），基于每日收盘权益序列。"""
        if not self.days:
            return 0.0
        peak = self.days[0].equity
        worst = 0.0
        for item in self.days:
            peak = max(peak, item.equity)
            if peak > 0:
                worst = min(worst, (item.equity - peak) / peak * 100.0)
        return worst

    @property
    def total_fee(self) -> float:
        return sum(t.fee for t in self.trades)

    @property
    def buy_count(self) -> int:
        return sum(1 for t in self.trades if t.side == "buy")

    @property
    def sell_count(self) -> int:
        return sum(1 for t in self.trades if t.side == "sell")
