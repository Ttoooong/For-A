"""逐日推进引擎：把日线序列回放成一段"每天自动买卖"的模拟交易。

**避免未来函数**是这个模块存在的唯一理由，必须说清楚规则：

* 第 T 日生成信号时，策略只能看到 **截至 T-1 日收盘** 的 K 线；
* 信号在 **T 日开盘** 成交（T 日开盘价对 T 日的信号是可知的价格）；
* 当日收盘价用于计算当日净值。

任何一条被打破，回测结果就会系统性地好看。
"""

from __future__ import annotations

import logging
from typing import Dict, List, Optional

from .account import Account
from .broker import PaperBroker
from .models import Bar, PaperResult, Signal
from .strategies import Strategy

logger = logging.getLogger(__name__)


class PaperTradingEngine:
    """按交易日推进的模拟盘引擎。"""

    def __init__(
        self,
        account: Account,
        strategy: Strategy,
        broker: PaperBroker,
        bars_by_code: Dict[str, List[Bar]],
        names: Optional[Dict[str, str]] = None,
        max_positions: int = 5,
    ) -> None:
        self.account = account
        self.strategy = strategy
        self.broker = broker
        self.bars_by_code = bars_by_code
        self.names = names or {}
        self.max_positions = max(1, max_positions)

    # ---------- 交易日轴 ----------

    def trading_days(self, days: int) -> List[str]:
        """取最近 ``days`` 个交易日（以有数据的标的的日期并集为准）。"""
        all_dates: set[str] = set()
        for bars in self.bars_by_code.values():
            all_dates.update(b.date for b in bars)
        if not all_dates:
            return []
        return sorted(all_dates)[-days:]

    def trading_days_since(self, since: str = "") -> List[str]:
        """取 ``since`` **之后**的所有交易日（不含 ``since`` 当天）。

        定时任务用这个做增量推进：已经处理过的日期不再重复跑。
        """
        all_dates: set[str] = set()
        for bars in self.bars_by_code.values():
            all_dates.update(b.date for b in bars)
        if not all_dates:
            return []
        return sorted(d for d in all_dates if d > since)

    def _bar_on(self, code: str, date: str) -> Optional[Bar]:
        for bar in self.bars_by_code.get(code, []):
            if bar.date == date:
                return bar
        return None

    def _closed_bar_on(self, code: str, date: str) -> Optional[Bar]:
        """取当日**已收盘**的 bar。

        盘中未收盘的 bar 不是结算价，不能用来估值或撮合。
        """
        bar = self._bar_on(code, date)
        if bar is None or not bar.is_closed:
            return None
        return bar

    def _history_on(self, code: str, date: str) -> List[Bar]:
        """截至 ``date`` **之前**（不含当日）的 K 线序列。"""
        return [b for b in self.bars_by_code.get(code, []) if b.date < date]

    def _prev_close(self, code: str, date: str) -> Optional[float]:
        """前一日收盘价。判断涨跌停必须用它，不能拿当日开盘价反推。"""
        history = self._history_on(code, date)
        return history[-1].close if history else None

    # ---------- 资金分配 ----------

    def _target_amount(
        self, equity: float, weight: float, cash: float, slots: int
    ) -> float:
        """按目标权重计算可投入金额，并受可用现金约束。

        ``weight`` 为 0 表示策略没有指定权重，此时按**当前可用的仓位名额**均分，
        而不是固定按 ``1/max_positions``——否则买入信号少于名额时会有大量资金闲置，
        系统性低估回测收益。
        """
        if weight > 0:
            budget = equity * min(weight, 1.0)
        else:
            budget = equity / max(1, slots)
        return min(budget, cash)

    def _name_of(self, code: str) -> str:
        return self.names.get(code, code)

    # ---------- 主循环 ----------

    def run(self, days: int = 7) -> PaperResult:
        """推进 ``days`` 个交易日，返回完整结果。"""
        return self.run_dates(self.trading_days(days))

    def run_dates(self, dates: List[str]) -> PaperResult:
        """按给定的交易日序列推进。

        回放和定时增量走的是同一条路径，区别只在于传入的 ``dates``：
        回放传"最近 N 个交易日"，定时任务传"上次处理之后的交易日"。
        """
        result = PaperResult(
            initial_capital=self.account.initial_capital,
            strategy_name=self.strategy.name,
            symbols=list(self.bars_by_code.keys()),
        )

        if not dates:
            result.errors["engine"] = "没有可用的日线数据"
            return result

        traded_codes: set[str] = set()

        for date in dates:
            self.strategy.reset()
            # T+1：昨日买入的股票今日解锁可卖
            self.account.unlock()
            equity = self.account.equity

            # ---- 1. 收集当日的可交易标的与信号 ----
            signals: List[Signal] = []
            for code in sorted(self.bars_by_code.keys()):
                bar = self._closed_bar_on(code, date)
                if bar is None:
                    result.skipped.append(f"{date} {code} 无当日已收盘行情")
                    continue
                history = self._history_on(code, date)
                position = self.account.position(code)
                try:
                    signal = self.strategy.generate(history, position)
                except Exception as exc:  # noqa: BLE001 —— 单个标的出错不应中断整轮
                    logger.warning("%s %s 策略异常: %s", date, code, exc)
                    continue
                if signal is not None:
                    signals.append(signal)

            # ---- 2. 先执行卖出，释放资金 ----
            sell_signals = [s for s in signals if s.action == "sell"]
            buy_signals = [s for s in signals if s.action == "buy"]

            for signal in sell_signals:
                position = self.account.position(signal.code)
                if position is None:
                    continue
                bar = self._closed_bar_on(signal.code, date)
                if bar is None:
                    continue
                order = self.broker.execute_sell(
                    bar,
                    position,
                    date,
                    signal.reason,
                    prev_close=self._prev_close(signal.code, date),
                )
                if order.status != "filled":
                    logger.info("%s 卖出被拒 %s: %s", date, signal.code, order.reason)
                    continue
                pnl = (order.price - position.avg_cost) * order.shares
                trade = self.broker.to_trade(order, self._name_of(signal.code), pnl)
                trade.date = date
                self.account.apply_sell(trade)
                traded_codes.add(signal.code)

            # ---- 3. 再执行买入 ----
            # 持仓数已达上限时，只保留最早的买入信号
            available_slots = self.max_positions - len(self.account.positions)
            if available_slots <= 0:
                buy_signals = []
            else:
                buy_signals = buy_signals[:available_slots]

            for index, signal in enumerate(buy_signals):
                bar = self._closed_bar_on(signal.code, date)
                if bar is None:
                    continue
                if self.account.position(signal.code) is not None:
                    continue
                # 剩余名额按"还能买几笔"动态计算，资金不会被闲置
                remaining = len(buy_signals) - index
                amount = self._target_amount(
                    equity, signal.target_weight, self.account.cash, remaining
                )
                order = self.broker.execute_buy(
                    bar,
                    self._name_of(signal.code),
                    self.account.cash,
                    amount,
                    date,
                    signal.reason,
                    prev_close=self._prev_close(signal.code, date),
                )
                if order.status != "filled":
                    logger.info("%s 买入被拒 %s: %s", date, signal.code, order.reason)
                    continue
                trade = self.broker.to_trade(order, self._name_of(signal.code))
                trade.date = date
                self.account.apply_buy(trade)
                traded_codes.add(signal.code)

            # ---- 4. 按当日收盘价估值并记录净值 ----
            # 停牌标的当日没有 bar，市值沿用最后成交价（与交易所一致：停牌按前收盘估值）
            prices = {
                code: bar.close
                for code in self.bars_by_code
                if (bar := self._closed_bar_on(code, date)) is not None
            }
            self.account.mark_to_market(prices)
            self.account.snapshot(date)

        result.days = list(self.account.equity_curve)
        result.trades = list(self.account.trades)
        result.symbols = sorted(traded_codes) or list(self.bars_by_code.keys())
        return result
