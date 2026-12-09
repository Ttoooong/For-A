"""量化模拟盘。

从行情序列出发，模拟一个账户按策略每天自动买卖的全过程。
"""

from .account import Account
from .broker import PaperBroker
from .engine import PaperTradingEngine
from .models import (
    Bar,
    DailyEquity,
    Order,
    PaperResult,
    Position,
    Signal,
    Trade,
)
from .report import render, render_console, render_markdown
from .strategies import (
    DoubleMaStrategy,
    MomentumStrategy,
    Strategy,
    build_strategy,
)

__all__ = [
    "Account",
    "Bar",
    "DailyEquity",
    "DoubleMaStrategy",
    "MomentumStrategy",
    "Order",
    "PaperBroker",
    "PaperResult",
    "PaperTradingEngine",
    "Position",
    "Signal",
    "Strategy",
    "Trade",
    "build_strategy",
    "render",
    "render_console",
    "render_markdown",
]
