"""结果展示：把模拟盘运行结果渲染成控制台表格或 Markdown 报告。"""

from __future__ import annotations

from typing import List, Optional

from .models import PaperResult


def _fmt_money(value: float) -> str:
    return f"{value:,.2f}"


def _fmt_signed(value: float) -> str:
    return f"{value:+,.2f}"


def render_console(result: PaperResult, show_trades: bool = True) -> str:
    """渲染控制台报告。"""
    lines: List[str] = []
    bar = "=" * 78

    lines.append(bar)
    lines.append("量化模拟盘 · 模拟账户运行结果")
    lines.append(bar)

    # ---- 摘要 ----
    lines.append("")
    lines.append("【账户摘要】")
    lines.append(f"  策略            : {result.strategy_name}")
    if not result.has_result:
        # 没有跑出结果时不要渲染成 -100% 收益，那是个误导性结论
        lines.append(f"  初始本金        : {_fmt_money(result.initial_capital)} 元")
        lines.append("  运行结果        : 无（没有跑出任何交易日）")
        for key, message in result.errors.items():
            lines.append(f"  错误            : {key}: {message}")
        lines.append("")
        lines.append(bar)
        return "\n".join(lines)

    lines.append(f"  初始本金        : {_fmt_money(result.initial_capital)} 元")
    lines.append(f"  期末权益        : {_fmt_money(result.final_equity)} 元")
    lines.append(f"  总盈亏          : {_fmt_signed(result.total_pnl)} 元")
    lines.append(f"  总收益率        : {result.total_return_pct:+.2f}%")
    lines.append(f"  最大回撤        : {result.max_drawdown_pct:.2f}%")
    lines.append(
        f"  成交笔数        : {len(result.trades)} 笔"
        f"（买 {result.buy_count} / 卖 {result.sell_count}）"
    )
    lines.append(f"  累计手续费      : {_fmt_money(result.total_fee)} 元")
    lines.append(f"  交易标的        : {', '.join(result.symbols)}")
    lines.append(f"  运行天数        : {len(result.days)} 个交易日")

    if result.errors:
        lines.append("")
        lines.append("【错误】")
        for key, message in result.errors.items():
            lines.append(f"  {key}: {message}")

    # ---- 净值曲线 ----
    lines.append("")
    lines.append("【净值曲线】")
    header = (
        f"  {'日期':<12}{'权益':>14}{'当日盈亏':>13}"
        f"{'累计收益率':>12}{'现金':>14}{'持仓市值':>14}"
    )
    lines.append(header)
    lines.append("  " + "-" * (len(header) - 2))

    prev_equity = result.initial_capital
    for day in result.days:
        delta = day.equity - prev_equity
        cumulative = (
            (day.equity - result.initial_capital) / result.initial_capital * 100.0
            if result.initial_capital > 0
            else 0.0
        )
        lines.append(
            f"  {day.date:<12}{_fmt_money(day.equity):>14}"
            f"{_fmt_signed(delta):>13}{cumulative:>11.2f}%"
            f"{_fmt_money(day.cash):>14}{_fmt_money(day.market_value):>14}"
        )
        prev_equity = day.equity

    # ---- 期末持仓 ----
    if result.days:
        last = result.days[-1]
        lines.append("")
        lines.append(f"【期末持仓】（{last.date} 收盘）")
        if not last.positions:
            lines.append("  空仓")
        else:
            header = (
                f"  {'代码':<12}{'名称':<12}{'股数':>8}{'成本价':>10}"
                f"{'现价':>10}{'市值':>13}{'盈亏':>12}{'收益率':>9}"
            )
            lines.append(header)
            lines.append("  " + "-" * (len(header) - 2))
            for position in sorted(
                last.positions.values(), key=lambda p: p.market_value, reverse=True
            ):
                lines.append(
                    f"  {position.code:<12}{position.name:<12}{position.shares:>8}"
                    f"{position.avg_cost:>10.2f}{position.last_price:>10.2f}"
                    f"{_fmt_money(position.market_value):>13}"
                    f"{_fmt_signed(position.pnl):>12}{position.pnl_pct:>8.2f}%"
                )
            total_cost = sum(p.cost_value for p in last.positions.values())
            total_value = sum(p.market_value for p in last.positions.values())
            total_pnl = total_value - total_cost
            total_pct = total_pnl / total_cost * 100.0 if total_cost > 0 else 0.0
            lines.append(
                f"  {'合计':<24}"
                f"{sum(p.shares for p in last.positions.values()):>8}"
                f"{'':>10}{'':>10}{_fmt_money(total_value):>13}"
                f"{_fmt_signed(total_pnl):>12}{total_pct:>8.2f}%"
            )

    # ---- 交易流水 ----
    lines.append("")
    lines.append("【交易流水】")
    if not show_trades:
        lines.append("  （已用 --no-trades 隐藏）")
    elif result.trades:
        header = (
            f"  {'日期':<12}{'代码':<12}{'名称':<10}{'方向':>6}"
            f"{'价格':>10}{'股数':>8}{'金额':>13}{'费用':>9}{'盈亏':>12}  原因"
        )
        lines.append(header)
        lines.append("  " + "-" * (len(header) - 2))
        for trade in result.trades:
            direction = "买入" if trade.side == "buy" else "卖出"
            lines.append(
                f"  {trade.date:<12}{trade.code:<12}{trade.name:<10}{direction:>6}"
                f"{trade.price:>10.2f}{trade.shares:>8}"
                f"{_fmt_money(trade.amount):>13}{trade.fee:>9.2f}"
                f"{_fmt_signed(trade.pnl):>12}  {trade.reason}"
            )
    else:
        lines.append("  本次运行没有产生任何成交")

    # ---- 声明 ----
    lines.append("")
    lines.append(bar)
    lines.append(
        "注：本结果基于历史数据回放，用于策略学习与流程演示，"
        "不代表未来收益，不构成投资建议。"
    )
    lines.append(bar)
    return "\n".join(lines)


def render_markdown(result: PaperResult) -> str:
    """渲染 Markdown 报告。"""
    lines: List[str] = []
    lines.append("# 量化模拟盘运行报告")
    lines.append("")
    lines.append(f"- 策略：`{result.strategy_name}`")

    if not result.has_result:
        lines.append(f"- 初始本金：{_fmt_money(result.initial_capital)} 元")
        lines.append("- **本次运行没有产生任何结果**")
        for key, message in result.errors.items():
            lines.append(f"- 错误：{key}: {message}")
        lines.append("")
        return "\n".join(lines)

    lines.append(f"- 初始本金：{_fmt_money(result.initial_capital)} 元")
    lines.append(f"- 期末权益：**{_fmt_money(result.final_equity)} 元**")
    lines.append(
        f"- 总盈亏：**{_fmt_signed(result.total_pnl)} 元**"
        f"（{result.total_return_pct:+.2f}%）"
    )
    lines.append(f"- 最大回撤：{result.max_drawdown_pct:.2f}%")
    lines.append(
        f"- 成交笔数：{len(result.trades)} 笔，"
        f"累计手续费 {_fmt_money(result.total_fee)} 元"
    )
    lines.append("")

    lines.append("## 净值曲线")
    lines.append("")
    lines.append("| 日期 | 权益 | 当日盈亏 | 累计收益率 | 现金 | 持仓市值 |")
    lines.append("| --- | ---: | ---: | ---: | ---: | ---: |")
    prev_equity = result.initial_capital
    for day in result.days:
        delta = day.equity - prev_equity
        cumulative = (
            (day.equity - result.initial_capital) / result.initial_capital * 100.0
            if result.initial_capital > 0
            else 0.0
        )
        lines.append(
            f"| {day.date} | {_fmt_money(day.equity)} | {_fmt_signed(delta)} | "
            f"{cumulative:+.2f}% | {_fmt_money(day.cash)} | "
            f"{_fmt_money(day.market_value)} |"
        )
        prev_equity = day.equity
    lines.append("")

    if result.days:
        last = result.days[-1]
        lines.append(f"## 期末持仓（{last.date} 收盘）")
        lines.append("")
        if not last.positions:
            lines.append("空仓")
        else:
            lines.append("| 代码 | 名称 | 股数 | 成本价 | 现价 | 市值 | 盈亏 | 收益率 |")
            lines.append("| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |")
            for position in sorted(
                last.positions.values(), key=lambda p: p.market_value, reverse=True
            ):
                lines.append(
                    f"| {position.code} | {position.name} | {position.shares} | "
                    f"{position.avg_cost:.2f} | {position.last_price:.2f} | "
                    f"{_fmt_money(position.market_value)} | "
                    f"{_fmt_signed(position.pnl)} | {position.pnl_pct:+.2f}% |"
                )
        lines.append("")

    lines.append("## 交易流水")
    lines.append("")
    if result.trades:
        lines.append(
            "| 日期 | 代码 | 名称 | 方向 | 价格 | 股数 | 金额 | 费用 | 盈亏 | 原因 |"
        )
        lines.append(
            "| --- | --- | --- | --- | ---: | ---: | ---: | ---: | ---: | --- |"
        )
        for trade in result.trades:
            direction = "买入" if trade.side == "buy" else "卖出"
            lines.append(
                f"| {trade.date} | {trade.code} | {trade.name} | {direction} | "
                f"{trade.price:.2f} | {trade.shares} | {_fmt_money(trade.amount)} | "
                f"{trade.fee:.2f} | {_fmt_signed(trade.pnl)} | {trade.reason} |"
            )
    else:
        lines.append("本次运行没有产生任何成交")
    lines.append("")

    lines.append("---")
    lines.append("")
    lines.append(
        "> 本结果基于历史数据回放，用于策略学习与流程演示，"
        "不代表未来收益，不构成投资建议。"
    )
    return "\n".join(lines)


def render(result: PaperResult, fmt: str = "console", path: Optional[str] = None) -> str:
    """按格式渲染，并可选写入文件。"""
    text = render_markdown(result) if fmt == "markdown" else render_console(result)
    if path:
        with open(path, "w", encoding="utf-8") as fp:
            fp.write(text)
    return text
