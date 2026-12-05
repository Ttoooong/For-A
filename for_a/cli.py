"""命令行入口。

    for-a quote  --codes 600519,000001          # 单次取数
    for-a check                                # 各数据源连通性自检
    for-a announcements --code 600519          # 查公告
    for-a watch --config config.yaml           # 常驻监控
    for-a semi refresh --config config.yaml    # 采集一轮产业数据
    for-a semi chain                           # 产业链全景与公司映射
    for-a semi report                          # 生成研究日报
    for-a semi serve                           # 启动 Web 看板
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
from .semi.collector import SemiCollector
from .semi.report import SemiReportBuilder
from .semi.seed import seed
from .semi.storage import SemiStorage
from .semi.web import create_semi_app
from .sources import build_source
from .sources.cninfo import CninfoSource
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


# ---------- 半导体产业情报 ----------


def _semi_storage(config: Config) -> SemiStorage:
    storage = SemiStorage(config.storage.path)
    seed(storage)
    return storage


def _semi_hosts(config: Config) -> dict:
    hosts = config.semi.hosts
    return {
        "push2": list(hosts.push2),
        "datacenter": list(hosts.datacenter),
        "trendforce": list(hosts.trendforce),
        "wsts": list(hosts.wsts),
        "ths": list(hosts.ths),
        "stats_gov": list(hosts.stats_gov),
    }


def cmd_semi_refresh(args: argparse.Namespace) -> int:
    """采集一轮产业数据。"""
    config = load_config(args.config)
    storage = _semi_storage(config)
    client = HttpClient(timeout=args.timeout, min_interval=args.interval)
    sources = [s.strip() for s in args.sources.split(",")] if args.sources else None

    collector = SemiCollector(
        storage=storage,
        http=client,
        hosts=_semi_hosts(config),
        codes=config.semi.codes,
        capture_dir=config.semi.capture_dir or None,
    )
    try:
        results = collector.run(sources)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        storage.close()
        return 2

    print(f"\n{'数据源':<26}{'状态':<8}{'观测':>7}{'价格':>7}{'新闻':>7}{'耗时':>10}")
    print("-" * 72)
    for name, result in results.items():
        status = "正常" if result.ok else "失败"
        print(
            f"{name:<26}{status:<8}{len(result.observations):>7}"
            f"{len(result.prices):>7}{len(result.news):>7}{result.duration_ms:>8}ms"
        )
        if not result.ok and result.error:
            print(f"    {result.error[:100]}")

    failed = [n for n, r in results.items() if not r.ok]
    total_obs = sum(len(r.observations) for r in results.values())
    total_news = sum(len(r.news) for r in results.values())
    print("-" * 72)
    print(
        f"共 {len(results)} 个源，成功 {len(results) - len(failed)}，"
        f"失败 {len(failed)}，观测 {total_obs} 条，新闻 {total_news} 条"
    )
    if failed:
        print(f"失败源: {', '.join(failed)}")
    storage.close()
    return 0


def cmd_semi_chain(args: argparse.Namespace) -> int:
    """打印产业链全景与公司映射。"""
    config = load_config(args.config)
    storage = _semi_storage(config)

    def walk(nodes, depth: int) -> None:
        for node in nodes:
            if args.segment and args.segment not in (node["code"], node["name"]):
                if not node["children"]:
                    continue
            indent = "  " * depth
            indicators = storage.indicators_for_segment(node["code"])
            companies = storage.companies(node["code"])
            extra = ""
            if indicators or companies:
                extra = f"  指标 {len(indicators)}，公司 {len(companies)}"
            print(f"{indent}{node['name']} [{node['code']}]{extra}")
            if node["children"]:
                walk(node["children"], depth + 1)

    print("\n半导体产业链全景")
    print("=" * 60)
    walk(storage.segment_tree(), 0)

    if args.segment:
        print(f"\n环节 {args.segment} 的指标")
        print("-" * 60)
        for indicator in storage.indicators_for_segment(args.segment):
            note = f"  # {indicator['notes']}" if indicator["notes"] else ""
            print(f"  {indicator['code']:<38}{indicator['name']}  [{indicator['tier']}]{note}")
        print(f"\n环节 {args.segment} 的公司")
        print("-" * 60)
        for company in storage.companies(args.segment):
            print(f"  {company['code']:<14}{company['name']:<12}{company['market']}  {company['chain_role']}")

    storage.close()
    return 0


def cmd_semi_report(args: argparse.Namespace) -> int:
    """生成并输出研究日报。"""
    config = load_config(args.config)
    storage = _semi_storage(config)
    builder = SemiReportBuilder(storage)
    report = builder.build(args.date)
    if not args.no_save:
        storage.save_report(report)
    print(report.markdown)
    storage.close()
    return 0


def cmd_semi_serve(args: argparse.Namespace) -> int:
    """启动 Web 看板。"""
    config = load_config(args.config)
    try:
        import uvicorn
    except ImportError:
        print("缺少 uvicorn，请先安装: pip install 'uvicorn[standard]'", file=sys.stderr)
        return 2
    host = args.host or config.semi.web_host
    port = args.port or config.semi.web_port
    print(f"半导体产业情报看板: http://{host}:{port}")
    uvicorn.run(create_semi_app(config), host=host, port=port, log_level="info")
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

    semi = sub.add_parser("semi", help="半导体产业情报")
    semi_sub = semi.add_subparsers(dest="semi_command", required=True)

    s_refresh = semi_sub.add_parser("refresh", help="采集一轮产业数据")
    s_refresh.add_argument("--config", help="配置文件路径（YAML）")
    s_refresh.add_argument("--sources", help="只跑指定源，逗号分隔")
    s_refresh.add_argument("--timeout", type=float, default=20.0)
    s_refresh.add_argument("--interval", type=float, default=0.5, help="最小请求间隔（秒）")
    s_refresh.set_defaults(func=cmd_semi_refresh)

    s_chain = semi_sub.add_parser("chain", help="打印产业链全景与公司映射")
    s_chain.add_argument("--config", help="配置文件路径（YAML）")
    s_chain.add_argument("--segment", help="只看某个环节")
    s_chain.set_defaults(func=cmd_semi_chain)

    s_report = semi_sub.add_parser("report", help="生成研究日报")
    s_report.add_argument("--config", help="配置文件路径（YAML）")
    s_report.add_argument("--date", help="报告日期 YYYY-MM-DD，默认今天")
    s_report.add_argument("--no-save", action="store_true", help="只输出不落库")
    s_report.set_defaults(func=cmd_semi_report)

    s_serve = semi_sub.add_parser("serve", help="启动 Web 看板")
    s_serve.add_argument("--config", help="配置文件路径（YAML）")
    s_serve.add_argument("--host", help="监听地址，默认 127.0.0.1")
    s_serve.add_argument("--port", type=int, help="监听端口，默认 8848")
    s_serve.set_defaults(func=cmd_semi_serve)

    return parser


def main(argv: List[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    _setup_logging(args.verbose)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
