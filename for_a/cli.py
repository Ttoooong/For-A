"""命令行入口。

    for-a quote  --codes 600519,000001          # 单次取数
    for-a check                                # 各数据源连通性自检
    for-a announcements --code 600519          # 查公告
    for-a watch --config config.yaml           # 常驻监控
"""

from __future__ import annotations

import argparse
import logging
import sys
from typing import List

from .aggregator import Aggregator
from .config import Config, load_config
from .http import HttpClient
from .models import normalize_code
from .sources import build_source
from .sources.cninfo import CninfoSource
from .watch import Watcher

# 半导体模块（延迟导入，避免未安装 fastapi 时影响基础命令）
def _semi_imports():
    from .semi.storage import SemiStorage
    from .semi.seed import seed
    from .semi.collector import SemiCollector
    from .semi.report import SemiReportBuilder
    return SemiStorage, seed, SemiCollector, SemiReportBuilder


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


def cmd_semi_refresh(args: argparse.Namespace) -> int:
    """半导体数据采集。"""
    SemiStorage, seed_fn, SemiCollector, _ = _semi_imports()
    storage = SemiStorage(args.db)
    seed_fn(storage)
    client = HttpClient(timeout=args.timeout)
    collector = SemiCollector(storage=storage, client=client)
    summary = collector.collect_all()
    print("半导体数据采集完成：")
    for name, info in summary.items():
        status = "✓" if info["ok"] else "✗"
        print(f"  {status} {name}: obs={info['observations']} prices={info['prices']} news={info['news']}")
    storage.close()
    return 0


def cmd_semi_chain(args: argparse.Namespace) -> int:
    """查看产业链映射。"""
    SemiStorage, seed_fn, _, _ = _semi_imports()
    storage = SemiStorage(args.db)
    seed_fn(storage)
    tree = storage.segment_tree()
    for cat in tree:
        print(f"\n【{cat['name']}】")
        for seg in cat["children"]:
            print(f"  {seg['code']}: {seg['name']} — {seg.get('description', '')}")
    storage.close()
    return 0


def cmd_semi_report(args: argparse.Namespace) -> int:
    """生成半导体产业日报。"""
    from datetime import datetime
    SemiStorage, seed_fn, _, SemiReportBuilder = _semi_imports()
    storage = SemiStorage(args.db)
    seed_fn(storage)
    builder = SemiReportBuilder(storage)
    date = args.date or datetime.now().strftime("%Y-%m-%d")
    report = builder.build(date=date)
    storage.save_report(report)
    print(report.markdown)
    storage.close()
    return 0


def cmd_semi_serve(args: argparse.Namespace) -> int:
    """启动 Web 看板，可选后台自动采集。"""
    import threading
    import time
    from datetime import datetime

    import uvicorn

    SemiStorage, seed_fn, SemiCollector, SemiReportBuilder = _semi_imports()
    from .semi.web import create_semi_app

    storage = SemiStorage(args.db, check_same_thread=False)
    seed_fn(storage)

    interval = max(0, int(getattr(args, "interval", 0) or 0))
    if interval > 0:
        def _refresh_loop() -> None:
            first = True
            while True:
                try:
                    worker = SemiStorage(args.db)
                    collector = SemiCollector(
                        storage=worker,
                        client=HttpClient(timeout=20, min_interval=0.5),
                    )
                    summary = collector.collect_all(include_history=first)
                    ok = sum(1 for info in summary.values() if info["ok"])
                    report = SemiReportBuilder(worker).build(
                        date=datetime.now().strftime("%Y-%m-%d")
                    )
                    worker.save_report(report)
                    worker.close()
                    print(f"[自动采集] {ok}/{len(summary)} 个数据源成功")
                except Exception as exc:  # noqa: BLE001
                    print(f"[自动采集] 失败：{exc}")
                first = False
                time.sleep(interval)

        threading.Thread(target=_refresh_loop, daemon=True).start()
        print(f"后台自动采集已启动：每 {interval} 秒一轮")

    app = create_semi_app(storage)
    uvicorn.run(app, host=args.host, port=args.port)
    return 0


def cmd_semi_update(args: argparse.Namespace) -> int:
    """采集数据并生成静态看板站点（供定时任务/部署使用）。"""
    from datetime import datetime

    SemiStorage, seed_fn, SemiCollector, SemiReportBuilder = _semi_imports()
    from .semi.site import render_static_site

    storage = SemiStorage(args.db, check_same_thread=False)
    seed_fn(storage)

    if not args.no_collect:
        client = HttpClient(timeout=args.timeout, min_interval=0.3)
        collector = SemiCollector(storage=storage, client=client)
        summary = collector.collect_all(include_history=not args.skip_history)
        print("半导体数据采集完成：")
        for name, info in summary.items():
            status = "✓" if info["ok"] else "✗"
            print(
                f"  {status} {name}: obs={info['observations']} "
                f"prices={info['prices']} news={info['news']}"
            )

    report = SemiReportBuilder(storage).build(
        date=datetime.now().strftime("%Y-%m-%d")
    )
    storage.save_report(report)

    stats = render_static_site(storage, args.out)
    print(
        f"静态站点已生成：{args.out}"
        f"（{stats['files']} 个文件，{stats['bytes'] / 1024:.1f} KB）"
    )
    storage.close()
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

    # ---- 半导体模块 ----
    semi = sub.add_parser("semi", help="半导体产业情报")
    semi_sub = semi.add_subparsers(dest="semi_command", required=True)

    semi_refresh = semi_sub.add_parser("refresh", help="采集半导体数据")
    semi_refresh.add_argument("--db", default="for_a.db", help="数据库路径")
    semi_refresh.add_argument("--timeout", type=float, default=15.0)
    semi_refresh.set_defaults(func=cmd_semi_refresh)

    semi_chain = semi_sub.add_parser("chain", help="查看产业链映射")
    semi_chain.add_argument("--db", default="for_a.db")
    semi_chain.set_defaults(func=cmd_semi_chain)

    semi_report = semi_sub.add_parser("report", help="生成产业日报")
    semi_report.add_argument("--db", default="for_a.db")
    semi_report.add_argument("--date", help="指定日期（YYYY-MM-DD），默认今天")
    semi_report.set_defaults(func=cmd_semi_report)

    semi_serve = semi_sub.add_parser("serve", help="启动 Web 看板")
    semi_serve.add_argument("--db", default="for_a.db")
    semi_serve.add_argument("--host", default="0.0.0.0")
    semi_serve.add_argument("--port", type=int, default=8000)
    semi_serve.add_argument(
        "--interval", type=int, default=1800,
        help="后台自动采集间隔（秒），0 表示关闭",
    )
    semi_serve.set_defaults(func=cmd_semi_serve)

    semi_update = semi_sub.add_parser(
        "update", help="采集并生成静态看板站点（定时更新用）"
    )
    semi_update.add_argument("--db", default="for_a.db")
    semi_update.add_argument("--out", default="/tmp/semi_static", help="静态站点输出目录")
    semi_update.add_argument("--timeout", type=float, default=15.0)
    semi_update.add_argument(
        "--skip-history", action="store_true", help="跳过历史K线回补"
    )
    semi_update.add_argument(
        "--no-collect", action="store_true", help="仅用现有数据重新渲染"
    )
    semi_update.set_defaults(func=cmd_semi_update)

    return parser


def main(argv: List[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    _setup_logging(args.verbose)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
