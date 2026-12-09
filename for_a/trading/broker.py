"""撮合模拟：决定一笔委托能不能成交、成交多少、收多少费用。

这些约束直接决定回测结果可不可信，缺一条就会高估收益：

* **佣金** 万 2.5，最低 5 元，双边收取
* **印花税** 千 1，仅卖出收取
* **过户费** 万 0.1，双边收取
* **整手** 买入必须是 100 股整数倍
* **涨跌停** 涨停不能买、跌停不能卖（主板 10%、双创 20%、北交所 30%、ST 股 5%）
* **一字板** 全天封死在一个价位视为无法成交
* **T+1** 当日买入的股票当日不能卖
"""

from __future__ import annotations

import logging
from typing import Optional

from ..models import guess_limit_pct
from .models import Bar, Order, Position, Trade

logger = logging.getLogger(__name__)

LOT_SIZE = 100


class PaperBroker:
    """按 A 股规则模拟撮合。"""

    def __init__(
        self,
        commission_rate: float = 0.00025,
        min_commission: float = 5.0,
        stamp_tax_rate: float = 0.001,
        transfer_fee_rate: float = 0.00001,
        slippage: float = 0.0,
    ) -> None:
        if slippage < 0:
            raise ValueError(f"滑点不能为负: {slippage}")
        self.commission_rate = commission_rate
        self.min_commission = min_commission
        self.stamp_tax_rate = stamp_tax_rate
        self.transfer_fee_rate = transfer_fee_rate
        self.slippage = slippage

    # ---------- 费用 ----------

    def commission(self, amount: float) -> float:
        """佣金：按成交额比例，最低 5 元。"""
        if amount <= 0:
            return 0.0
        return max(self.min_commission, amount * self.commission_rate)

    def stamp_tax(self, amount: float) -> float:
        """印花税：仅卖出收取。"""
        return amount * self.stamp_tax_rate if amount > 0 else 0.0

    def transfer_fee(self, amount: float) -> float:
        """过户费：双边收取。"""
        return amount * self.transfer_fee_rate if amount > 0 else 0.0

    def buy_fee(self, amount: float) -> float:
        """买入费用：佣金 + 过户费。"""
        return self.commission(amount) + self.transfer_fee(amount)

    def sell_fee(self, amount: float) -> float:
        """卖出费用：佣金 + 印花税 + 过户费。"""
        return (
            self.commission(amount)
            + self.stamp_tax(amount)
            + self.transfer_fee(amount)
        )

    # ---------- 涨跌停 ----------

    @staticmethod
    def limit_pct(code: str, name: str = "") -> float:
        """该标的的涨跌停幅度（%）。

        ST / *ST 股票是 5%，需要股票名称才能判断；其余按板块推断。
        """
        upper = (name or "").upper().replace(" ", "")
        if "ST" in upper:
            return 5.0
        return guess_limit_pct(code)

    def _limit_prices(
        self, bar: Bar, prev_close: Optional[float] = None, name: str = ""
    ) -> tuple[float, float]:
        """推算涨跌停价。

        ``prev_close`` 是**前一日收盘价**。前复权序列里相邻两日的收盘价是同口径的，
        可以直接比较；但绝不能拿当日开盘价反推昨收——"高开低走"会被误判成涨停。
        """
        if prev_close is None or prev_close <= 0:
            # 拿不到昨收就无法可靠判断涨跌停，返回 0 表示"判不了"，
            # 由调用方按保守策略处理（拒绝成交），而不是猜一个数出来。
            return 0.0, 0.0
        pct = self.limit_pct(bar.code, name)
        return prev_close * (1 + pct / 100.0), prev_close * (1 - pct / 100.0)

    def is_limit_up(
        self, bar: Bar, prev_close: Optional[float] = None, name: str = ""
    ) -> bool:
        """开盘价是否触及涨停。

        判据用**开盘价**而不是收盘价，因为本模块在开盘成交：
        * 炸板日（开在涨停价、收盘打开）——开盘确实买不到，应判涨停；
        * 尾盘涨停日（开盘正常、收盘封板）——开盘能买到，不该判涨停。
        """
        limit_up, _ = self._limit_prices(bar, prev_close, name)
        if limit_up <= 0:
            return False
        return bar.open >= limit_up * (1 - 1e-4)

    def is_limit_down(
        self, bar: Bar, prev_close: Optional[float] = None, name: str = ""
    ) -> bool:
        """开盘价是否触及跌停。"""
        _, limit_down = self._limit_prices(bar, prev_close, name)
        if limit_down <= 0:
            return False
        return bar.open <= limit_down * (1 + 1e-4)

    def can_judge_limit(
        self, bar: Bar, prev_close: Optional[float] = None, name: str = ""
    ) -> bool:
        """是否有足够的昨收数据来判断涨跌停。"""
        limit_up, limit_down = self._limit_prices(bar, prev_close, name)
        return limit_up > 0 and limit_down > 0

    # ---------- 撮合 ----------

    def _fill_price(self, bar: Bar, side: str) -> float:
        """成交价：默认用开盘价，叠加滑点。"""
        price = bar.open if bar.open > 0 else bar.close
        if side == "buy":
            return price * (1 + self.slippage)
        return price * (1 - self.slippage)

    def execute_buy(
        self,
        bar: Bar,
        name: str,
        cash: float,
        target_amount: float,
        date: str,
        reason: str = "",
        prev_close: Optional[float] = None,
    ) -> Order:
        """买入撮合。

        ``target_amount`` 是期望投入金额，引擎按可用现金与整手规则下最终手数。
        """
        if bar.is_one_word_board:
            return Order(
                code=bar.code,
                side="buy",
                price=bar.open,
                shares=0,
                status="rejected",
                reason="一字板，全天封板无法买入",
            )
        if not self.can_judge_limit(bar, prev_close, name):
            # 没有昨收就无法判断涨跌停，保守起见不成交，避免高估收益
            return Order(
                code=bar.code,
                side="buy",
                price=bar.open,
                shares=0,
                status="rejected",
                reason="缺少昨收数据，无法判断涨跌停，不成交",
            )
        if self.is_limit_up(bar, prev_close, name):
            return Order(
                code=bar.code,
                side="buy",
                price=bar.open,
                shares=0,
                status="rejected",
                reason="涨停，无法买入",
            )

        price = self._fill_price(bar, "buy")
        if price <= 0:
            return Order(
                code=bar.code,
                side="buy",
                price=price,
                shares=0,
                status="rejected",
                reason="价格无效",
            )

        budget = min(target_amount, cash)
        # 预留手续费空间，避免成交后现金为负
        shares = int(budget / (price * (1 + self.commission_rate * 2)))
        shares = (shares // LOT_SIZE) * LOT_SIZE
        if shares <= 0:
            return Order(
                code=bar.code,
                side="buy",
                price=price,
                shares=0,
                status="rejected",
                reason=f"资金不足，买不起 1 手（需要约 {price * LOT_SIZE:.0f} 元）",
            )

        amount = price * shares
        fee = self.buy_fee(amount)
        if amount + fee > cash:
            # 费用挤出后买不起，再减一手
            shares -= LOT_SIZE
            if shares <= 0:
                return Order(
                    code=bar.code,
                    side="buy",
                    price=price,
                    shares=0,
                    status="rejected",
                    reason=f"资金不足，买不起 1 手（需要约 {price * LOT_SIZE:.0f} 元）",
                )
            amount = price * shares
            fee = self.buy_fee(amount)

        return Order(
            code=bar.code,
            side="buy",
            price=price,
            shares=shares,
            status="filled",
            reason=reason,
        )

    def execute_sell(
        self,
        bar: Bar,
        position: Position,
        date: str,
        reason: str = "",
        prev_close: Optional[float] = None,
    ) -> Order:
        """卖出撮合：全部清仓。"""
        if position.shares <= 0:
            return Order(
                code=bar.code,
                side="sell",
                price=bar.close,
                shares=0,
                status="rejected",
                reason="无持仓",
            )
        if position.sellable_shares <= 0:
            return Order(
                code=bar.code,
                side="sell",
                price=bar.close,
                shares=0,
                status="rejected",
                reason="T+1 限制：当日买入的股票当日不可卖出",
            )
        if bar.is_one_word_board:
            return Order(
                code=bar.code,
                side="sell",
                price=bar.open,
                shares=0,
                status="rejected",
                reason="一字板，全天封板无法卖出",
            )
        if not self.can_judge_limit(bar, prev_close, position.name):
            return Order(
                code=bar.code,
                side="sell",
                price=bar.open,
                shares=0,
                status="rejected",
                reason="缺少昨收数据，无法判断涨跌停，不成交",
            )
        if self.is_limit_down(bar, prev_close, position.name):
            return Order(
                code=bar.code,
                side="sell",
                price=bar.open,
                shares=0,
                status="rejected",
                reason="跌停，无法卖出",
            )

        price = self._fill_price(bar, "sell")
        if price <= 0:
            return Order(
                code=bar.code,
                side="sell",
                price=price,
                shares=0,
                status="rejected",
                reason="价格无效",
            )

        return Order(
            code=bar.code,
            side="sell",
            price=price,
            shares=position.sellable_shares,
            status="filled",
            reason=reason,
        )

    # ---------- 成交转流水 ----------

    def to_trade(self, order: Order, name: str, pnl: float = 0.0) -> Trade:
        """把成交单转成账户流水。"""
        amount = order.price * order.shares
        fee = self.buy_fee(amount) if order.side == "buy" else self.sell_fee(amount)
        return Trade(
            date="",
            code=order.code,
            name=name,
            side=order.side,
            price=order.price,
            shares=order.shares,
            amount=amount,
            fee=fee,
            pnl=pnl,
            reason=order.reason,
        )
