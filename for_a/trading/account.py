"""模拟账户：现金、持仓、成交记录与净值曲线。"""

from __future__ import annotations

from typing import Dict, List, Optional

from .models import DailyEquity, Position, Trade


class Account:
    """模拟账户。

    只做记账，成交与否由 :mod:`for_a.trading.broker` 判定。
    """

    def __init__(self, initial_capital: float = 200_000.0) -> None:
        if initial_capital <= 0:
            raise ValueError(f"初始本金必须大于 0，当前 {initial_capital}")
        self.initial_capital = initial_capital
        self.cash = initial_capital
        self.positions: Dict[str, Position] = {}
        self.trades: List[Trade] = []
        self.equity_curve: List[DailyEquity] = []

    # ---------- 估值 ----------

    @property
    def market_value(self) -> float:
        """持仓市值。"""
        return sum(p.market_value for p in self.positions.values())

    @property
    def equity(self) -> float:
        """总权益 = 现金 + 持仓市值。"""
        return self.cash + self.market_value

    @property
    def total_pnl(self) -> float:
        return self.equity - self.initial_capital

    @property
    def total_return_pct(self) -> float:
        if self.initial_capital <= 0:
            return 0.0
        return self.total_pnl / self.initial_capital * 100.0

    def position(self, code: str) -> Optional[Position]:
        return self.positions.get(code)

    def holdings(self) -> List[Position]:
        return list(self.positions.values())

    # ---------- 成交记账 ----------

    def apply_buy(self, trade: Trade) -> None:
        """买入记账：现金减少，持仓成本更新。

        买入的股票当日被锁定（T+1），由 :meth:`unlock` 在下一交易日释放。
        """
        self.cash -= trade.amount + trade.fee
        existing = self.positions.get(trade.code)
        if existing is None:
            self.positions[trade.code] = Position(
                code=trade.code,
                name=trade.name,
                shares=trade.shares,
                avg_cost=(trade.amount + trade.fee) / trade.shares if trade.shares else 0.0,
                last_price=trade.price,
                locked_shares=trade.shares,
            )
        else:
            total_shares = existing.shares + trade.shares
            total_cost = existing.shares * existing.avg_cost + trade.amount + trade.fee
            existing.shares = total_shares
            existing.avg_cost = total_cost / total_shares if total_shares else 0.0
            existing.last_price = trade.price
            existing.locked_shares += trade.shares
        self.trades.append(trade)

    def apply_sell(self, trade: Trade) -> None:
        """卖出记账：现金增加，持仓股数减少。

        卖出股数按**可卖数**截断，避免超额卖出凭空多出现金。
        """
        existing = self.positions.get(trade.code)
        if existing is None:
            raise ValueError(f"{trade.code} 无持仓，无法卖出")
        shares = min(trade.shares, existing.sellable_shares)
        if shares <= 0:
            raise ValueError(
                f"{trade.code} 可卖股数为 0（T+1 锁定或无持仓），无法卖出"
            )
        amount = trade.price * shares
        self.cash += amount - trade.fee
        existing.shares -= shares
        existing.last_price = trade.price
        if existing.shares <= 0:
            del self.positions[trade.code]
        self.trades.append(trade)

    def unlock(self) -> None:
        """解锁 T+1 冻结的股数。

        每个交易日开始时调用：昨日买入的部分今日可以卖出。
        """
        for position in self.positions.values():
            position.locked_shares = 0

    def restore(
        self,
        cash: float,
        positions: Optional[List[Position]] = None,
        trades: Optional[List[Trade]] = None,
        equity_curve: Optional[List[DailyEquity]] = None,
    ) -> None:
        """从持久化状态恢复账户。

        定时任务每天跑一次时，靠这个把上次的现金/持仓/成交/净值接上，
        而不是每次都从初始本金重新开始。
        """
        self.cash = cash
        self.positions = {}
        for position in positions or []:
            self.positions[position.code] = Position(
                code=position.code,
                name=position.name,
                shares=position.shares,
                avg_cost=position.avg_cost,
                last_price=position.last_price or position.avg_cost,
                locked_shares=position.locked_shares,
            )
        self.trades = list(trades or [])
        self.equity_curve = list(equity_curve or [])

    # ---------- 净值快照 ----------

    def snapshot(self, date: str) -> DailyEquity:
        """记录某日收盘后的账户状态。"""
        item = DailyEquity(
            date=date,
            equity=self.equity,
            cash=self.cash,
            market_value=self.market_value,
            positions={
                code: Position(
                    code=p.code,
                    name=p.name,
                    shares=p.shares,
                    avg_cost=p.avg_cost,
                    last_price=p.last_price,
                    locked_shares=p.locked_shares,
                )
                for code, p in self.positions.items()
            },
        )
        self.equity_curve.append(item)
        return item

    def mark_to_market(self, prices: Dict[str, float]) -> None:
        """用最新价格刷新持仓市值。

        没有覆盖到的标的保持原值——停牌股按前收盘价估值，与交易所口径一致。
        """
        for code, position in self.positions.items():
            price = prices.get(code)
            if price:
                position.last_price = price
