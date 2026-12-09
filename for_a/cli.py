"""命令行入口。

    for-a quote  --codes 600519,000001          # 单次取数
    for-a check                                # 各数据源连通性自检
    for-a announcements --code 600519          # 查公告
    for-a watch --config config.yaml           # 常驻监控
    for-a paper --days 7                       # 量化模拟盘（7 天回放）
    for-a paper --daily                        # 量化模拟盘（增量推进，定时任务用）
    for-a schedule --config config.yaml        # 定时任务：每天自动交易
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from typing import Dict, List

from .aggregator import Aggregator
from .config import Config, load_config
from .http import HttpClient
from .models import normalize_code
from .scheduler import (
    ScheduleConfig,
    Scheduler,
    install_cron,
    print_crontab,
    remove_cron,
    run_once,
)
from .sources import build_kline_source, build_source
from .sources.cninfo import CninfoSource
from .storage import Storage
from .trading import (
    Account,
    PaperBroker,
    PaperTradingEngine,
    build_strategy,
    render_console,
    render_markdown,
)
from .watch import Watcher


def _setup_logging(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s | %(message)s",
        datefmt="%H:%M:%S",
    )


def _parse_codes(raw: str) -> List[str]:
    codes = []
    for item in raw.replace("，", ",").split(","):
        item = item.strip()
        if item:
            codes.append(normalize_code(item))
    return codes


def cmd_quote(args: argparse.Namespace) -> int:
    codes = _parse_codes(args.codes)
    if not codes:
        print("未指定 --codes", file=sys.stderr)
        return 2

    client = HttpClient(timeout=args.timeout, min_interval=args.interval)
    source_names = [args.source] if args.source else ["eastmoney", "tencent", "sina"]
    aggregator = Aggregator(
        client=client,
        primary=source_names[0],
        verify=source_names[1:],
    )
    aggregated = aggregator.fetch(codes)

    print(f"\n{'代码':<12}{'名称':<10}{'现价':>10}{'涨跌幅':>9}{'换手%':>8}{'时间':>10}  源")
    print("-" * 78)
    for code in codes:
        item = aggregated.get(code)
        if not item or not item.ok:
            print(f"{code:<12}{'获取失败':<10} {item.errors if item else ''}")
            continue
        quote = item.quote
        assert quote is not None
        stamp = quote.quote_time.strftime("%H:%M:%S") if quote.quote_time else "-"
        flag = ""
        if item.divergence > 0.005:
            flag = f"  ⚠分歧 {item.divergence * 100:.2f}%"
        print(
            f"{quote.code:<12}{quote.name:<10}{quote.price:>10.2f}"
            f"{quote.change_pct:>8.2f}%{quote.turnover:>8.2f}{stamp:>10}  {quote.source}{flag}"
        )
    aggregator.close()
    return 0


def cmd_check(args: argparse.Namespace) -> int:
    client = HttpClient(timeout=args.timeout)
    targets = [
        ("tencent", ["600519"]),
        ("sina", ["600519"]),
        ("eastmoney", ["600519"]),
        ("cninfo", ["600519"]),
    ]
    print(f"{'数据源':<12}{'状态':<8}说明")
    print("-" * 60)
    failed = 0
    for name, codes in targets:
        try:
            source = build_source(name, client)
            if name == "cninfo":
                result = source.fetch(codes)  # type: ignore[attr-defined]
                count = sum(len(v) for v in result.values())
                detail = f"公告 {count} 条"
            else:
                quotes = source.fetch(codes)  # type: ignore[attr-defined]
                quote = next(iter(quotes.values()), None)
                detail = (
                    f"{quote.name} {quote.price:.2f} ({quote.source})"
                    if quote
                    else "无数据"
                )
            print(f"{name:<12}{'正常':<8}{detail}")
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"{name:<12}{'异常':<8}{exc}")
    return 1 if failed else 0


def cmd_announcements(args: argparse.Namespace) -> int:
    client = HttpClient(timeout=args.timeout)
    source = CninfoSource(client)
    if args.code:
        codes = _parse_codes(args.code)
        mapping = source.fetch(codes, page_size=args.limit)
        items = [ann for anns in mapping.values() for ann in anns]
    else:
        items = source.fetch_recent(page_size=args.limit)
    for ann in items:
        print(f"[{ann.publish_time:%Y-%m-%d %H:%M}] {ann.code} {ann.name} {ann.title}")
        print(f"    {ann.url}")
    print(f"\n共 {len(items)} 条")
    return 0


def cmd_watch(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    if args.codes:
        config.watchlist = _parse_codes(args.codes)
    if args.interval:
        config.poll.interval_seconds = args.interval
    if not config.watchlist:
        print("自选股列表为空，请在 config.yaml 中配置 watchlist 或用 --codes 指定", file=sys.stderr)
        return 2
    watcher = Watcher(config)
    try:
        watcher.run_forever()
    except KeyboardInterrupt:
        watcher.close()
    return 0


def cmd_paper(args: argparse.Namespace) -> int:
    """量化模拟盘：拉历史日线，逐日推进策略，输出结果。

    两种模式：

    * 默认（回放）—— 从初始本金重新跑最近 N 个交易日，结果可复现；
    * ``--daily``（增量）—— 从库里恢复上次的状态，只推进新出现的交易日，
      净值曲线逐日累积。定时任务用这个模式。
    """
    config = load_config(args.config)
    trading = config.trading

    if args.codes:
        symbols = _parse_codes(args.codes)
    else:
        symbols = [normalize_code(item) for item in trading.symbols]
    if not symbols:
        print("没有可模拟的标的，请用 --codes 指定", file=sys.stderr)
        return 2

    initial_capital = args.capital if args.capital else trading.initial_capital

    # 策略参数：命令行覆盖配置文件
    strategy_params = {
        "fast": trading.strategy.fast,
        "slow": trading.strategy.slow,
        "lookback": trading.strategy.lookback,
        "ma_window": trading.strategy.ma_window,
        "stop_loss_pct": trading.strategy.stop_loss_pct,
    }
    for key in ("fast", "slow", "lookback", "ma_window", "stop_loss_pct"):
        value = getattr(args, key, None)
        if value is not None:
            strategy_params[key] = value
    strategy_name = args.strategy or trading.strategy.name

    try:
        strategy = build_strategy(strategy_name, **strategy_params)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    max_positions = args.max_positions or trading.max_positions
    adjust = args.adjust or trading.adjust
    history_days = args.history_days or trading.history_days

    client = HttpClient(
        timeout=config.sources.timeout,
        min_interval=config.sources.min_interval,
    )
    source = build_kline_source(
        "tencent_kline", client, adjust=adjust, count=history_days
    )

    print(f"正在拉取 {len(symbols)} 只标的的日线数据（复权口径: {adjust}）...")
    bars_by_code = source.fetch_many(symbols)
    if not bars_by_code:
        print("日线数据拉取失败，请检查网络或数据源", file=sys.stderr)
        return 1

    failed = [s for s in symbols if s not in bars_by_code]
    if failed:
        print(f"以下标的没有取到数据，已跳过: {', '.join(failed)}", file=sys.stderr)

    # 股票名称：用实时行情源补齐，报告里只有代码可读性太差
    names: Dict[str, str] = {}
    try:
        realtime = build_source("tencent", client)
        for code, quote in realtime.fetch(list(bars_by_code.keys())).items():
            names[code] = quote.name
    except Exception as exc:  # noqa: BLE001 —— 拿不到名字不影响主流程
        print(f"股票名称获取失败，将只显示代码: {exc}", file=sys.stderr)

    broker = PaperBroker(
        commission_rate=trading.commission_rate,
        min_commission=trading.min_commission,
        stamp_tax_rate=trading.stamp_tax_rate,
        transfer_fee_rate=trading.transfer_fee_rate,
        slippage=args.slippage if args.slippage is not None else trading.slippage,
    )

    # ---- 增量模式：从库里恢复上次的状态 ----
    account = Account(initial_capital=initial_capital)
    resumed_from = ""
    if args.daily:
        with Storage(config.storage.path) as storage:
            account_row = storage.load_paper_account()
            if account_row is not None:
                account.restore(
                    cash=account_row["cash"] or initial_capital,
                    positions=storage.load_paper_positions(),
                    trades=storage.load_paper_trades(),
                    equity_curve=storage.load_all_paper_equity(),
                )
                resumed_from = storage.last_paper_date()
                if account_row["strategy"] and account_row["strategy"] != strategy_name:
                    print(
                        f"提示: 库里的策略是 {account_row['strategy']}，"
                        f"本次用 {strategy_name}",
                        file=sys.stderr,
                    )
            else:
                print(
                    "没有找到历史模拟盘状态，本次从初始本金开始",
                    file=sys.stderr,
                )

    engine = PaperTradingEngine(
        account=account,
        strategy=strategy,
        broker=broker,
        bars_by_code=bars_by_code,
        names=names,
        max_positions=max_positions,
    )

    if args.daily:
        # 只推进"上次处理之后"的交易日，没新交易日就什么都不做
        dates = engine.trading_days_since(resumed_from)
        if not dates:
            print(
                f"没有新的交易日（已处理到 {resumed_from or '无'}），本次不推进。"
            )
            return 0
        print(
            f"增量模式：从 {resumed_from or '无'} 之后推进 "
            f"{len(dates)} 个交易日（{dates[0]} ~ {dates[-1]}）"
        )
        result = engine.run_dates(dates)
    else:
        days = args.days or 7
        print(f"以初始本金 {initial_capital:,.0f} 元回放最近 {days} 个交易日...")
        result = engine.run(days=days)

    print()
    print(render_console(result, show_trades=not args.no_trades))

    # 落盘：日线与账户状态，便于后续查看或接续运行
    if not args.no_save:
        with Storage(config.storage.path) as storage:
            for bars in bars_by_code.values():
                storage.save_bars(bars)
            storage.save_paper_account(
                initial_capital,
                account.cash,
                strategy_name,
                last_date=result.days[-1].date if result.days else resumed_from,
            )
            storage.save_paper_positions(account.holdings())
            storage.save_paper_trades(account.trades)
            storage.save_paper_equity(result.days)
        print(f"\n模拟盘状态已保存到 {config.storage.path}")

    if args.report:
        with open(args.report, "w", encoding="utf-8") as fp:
            fp.write(render_markdown(result))
        print(f"Markdown 报告已写入 {args.report}")

    return 0


def cmd_schedule(args: argparse.Namespace) -> int:
    """定时任务：每天到点自动跑一次模拟盘（增量模式）。"""
    # 打印/安装 crontab 不需要读配置内容，配置文件缺失也不该报错
    schedule = ScheduleConfig()
    if args.config and os.path.exists(args.config):
        schedule = load_config(args.config).schedule

    run_at = args.run_at or schedule.run_at
    weekdays_only = schedule.weekdays_only
    if args.weekdays is not None:
        weekdays_only = args.weekdays
    log_dir = args.log_dir or schedule.log_dir
    report_path = args.report_dir or schedule.report_path

    # ---- 只打印配置，不执行 ----
    if args.print_crontab:
        print(print_crontab(args.config, run_at))
        return 0
    if args.install_cron:
        return install_cron(print_crontab(args.config, run_at))
    if args.remove_cron:
        return remove_cron()

    try:
        parsed = ScheduleConfig.from_dict(
            {
                "run_at": run_at,
                "weekdays_only": weekdays_only,
                "log_dir": log_dir,
                "report_path": report_path,
            }
        ).parsed_time
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    # ---- 立刻跑一次（用于验证链路是否通）----
    if args.once:
        code = run_once(
            config_path=args.config,
            strategy=args.strategy,
            codes=args.codes,
            report=report_path or None,
        )
        return code

    scheduler = Scheduler(
        run_at=parsed,
        weekdays_only=weekdays_only,
        log_dir=log_dir,
        config_path=args.config,
        strategy=args.strategy,
        codes=args.codes,
        report_path=report_path,
    )
    try:
        scheduler.run_forever()
    except KeyboardInterrupt:
        pass
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="for-a", description="A 股信息监控平台"
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="输出调试日志")
    sub = parser.add_subparsers(dest="command", required=True)

    quote = sub.add_parser("quote", help="拉取一次行情快照")
    quote.add_argument("--codes", required=True, help="逗号分隔的代码，如 600519,000001")
    quote.add_argument("--source", help="指定主数据源：tencent / sina / eastmoney")
    quote.add_argument("--timeout", type=float, default=10.0)
    quote.add_argument("--interval", type=float, default=0.5, help="最小请求间隔（秒）")
    quote.set_defaults(func=cmd_quote)

    check = sub.add_parser("check", help="自检各数据源连通性")
    check.add_argument("--timeout", type=float, default=10.0)
    check.set_defaults(func=cmd_check)

    ann = sub.add_parser("announcements", help="查询公告")
    ann.add_argument("--code", help="按代码查询，留空则返回全市场最新")
    ann.add_argument("--limit", type=int, default=10)
    ann.add_argument("--timeout", type=float, default=15.0)
    ann.set_defaults(func=cmd_announcements)

    watch = sub.add_parser("watch", help="常驻监控")
    watch.add_argument("--config", help="配置文件路径（YAML）")
    watch.add_argument("--codes", help="覆盖配置里的自选股列表")
    watch.add_argument("--interval", type=int, help="覆盖轮询间隔（秒）")
    watch.set_defaults(func=cmd_watch)

    paper = sub.add_parser("paper", help="量化模拟盘：按策略自动买卖")
    paper.add_argument("--config", help="配置文件路径（YAML）")
    paper.add_argument("--days", type=int, help="回放多少个交易日（默认 7）")
    paper.add_argument(
        "--daily",
        action="store_true",
        help="增量模式：恢复上次状态，只推进新交易日（定时任务用这个）",
    )
    paper.add_argument("--codes", help="逗号分隔的标的，覆盖配置里的列表")
    paper.add_argument("--capital", type=float, help="初始本金（默认 200000）")
    paper.add_argument("--strategy", help="策略名：double_ma / momentum")
    paper.add_argument("--fast", type=int, help="快线周期")
    paper.add_argument("--slow", type=int, help="慢线周期")
    paper.add_argument("--lookback", type=int, help="动量策略回看窗口")
    paper.add_argument("--ma-window", dest="ma_window", type=int, help="均线窗口")
    paper.add_argument(
        "--stop-loss-pct", dest="stop_loss_pct", type=float, help="止损百分比"
    )
    paper.add_argument("--max-positions", dest="max_positions", type=int, help="最大持仓数")
    paper.add_argument("--slippage", type=float, help="滑点（比例，如 0.001）")
    paper.add_argument("--adjust", help="复权口径：qfq / hfq / none")
    paper.add_argument("--history-days", dest="history_days", type=int, help="拉取多少根日线")
    paper.add_argument("--report", help="把 Markdown 报告写到指定路径")
    paper.add_argument(
        "--no-trades", dest="no_trades", action="store_true", help="不显示交易流水"
    )
    paper.add_argument(
        "--no-save", dest="no_save", action="store_true", help="不落盘模拟盘状态"
    )
    paper.set_defaults(func=cmd_paper)

    sched = sub.add_parser("schedule", help="定时任务：每天自动跑一次模拟盘")
    sched.add_argument("--config", help="配置文件路径（YAML）")
    sched.add_argument("--run-at", dest="run_at", help="每天执行时刻 HH:MM（默认 15:30）")
    sched.add_argument("--strategy", help="覆盖策略名")
    sched.add_argument("--codes", help="覆盖标的列表")
    sched.add_argument("--log-dir", dest="log_dir", help="运行日志目录")
    sched.add_argument("--report-dir", dest="report_dir", help="Markdown 报告输出目录")
    sched.add_argument(
        "--weekdays",
        dest="weekdays",
        action="store_true",
        default=None,
        help="只在工作日执行（默认开）",
    )
    sched.add_argument(
        "--once",
        action="store_true",
        help="立刻跑一次就退出（用于验证链路）",
    )
    sched.add_argument(
        "--print-crontab",
        dest="print_crontab",
        action="store_true",
        help="打印等价的 crontab 配置",
    )
    sched.add_argument(
        "--install-cron",
        dest="install_cron",
        action="store_true",
        help="把 crontab 条目装到当前用户",
    )
    sched.add_argument(
        "--remove-cron",
        dest="remove_cron",
        action="store_true",
        help="移除本项目的 crontab 条目",
    )
    sched.set_defaults(func=cmd_schedule)

    return parser


def main(argv: List[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    _setup_logging(args.verbose)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
