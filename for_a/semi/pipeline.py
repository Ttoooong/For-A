"""看板更新管道：采集 -> 落库 -> 渲染静态站点。"""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from . import sources as S
from .render import render_site
from .storage import save_snapshot

CST = timezone(timedelta(hours=8))


def _now_text() -> str:
    return datetime.now(CST).strftime("%Y-%m-%d %H:%M:%S")


def _try_source(
    records: Dict[str, Dict[str, Any]], key: str, label: str, func
) -> Optional[Any]:
    started = time.monotonic()
    try:
        data = func()
        records[key] = {"label": label, "ok": True, "error": "", "data": data}
        print(f"  [正常] {label} ({time.monotonic() - started:.1f}s)")
        return data
    except Exception as exc:  # noqa: BLE001 - 单源失败不阻断整体
        message = str(exc) or exc.__class__.__name__
        records[key] = {"label": label, "ok": False, "error": message, "data": None}
        print(f"  [失败] {label} ({time.monotonic() - started:.1f}s): {message}")
        return None


def run_update(db_path: str, out_dir: str, timeout: float = 15.0) -> int:
    print(f"[1/3] 采集公开数据（timeout={timeout}s）")
    fetcher = S.Fetcher(timeout=timeout)
    records: Dict[str, Dict[str, Any]] = {}
    partial_notes: List[str] = []

    wsts = _try_source(records, "wsts", "WSTS 官方统计", lambda: S.fetch_wsts(fetcher))
    trendforce = _try_source(
        records, "trendforce", "TrendForce 现货", lambda: S.fetch_trendforce(fetcher)
    )

    # 板块：东财优先，失败自动切换腾讯概念板块
    sector_started = time.monotonic()
    try:
        sector = S.fetch_sector(fetcher)
        label = f"半导体板块（{sector.get('provider')}）"
        records["sector"] = {"label": label, "ok": True, "error": "", "data": sector}
        print(f"  [正常] {label}：{sector.get('name')} ({time.monotonic() - sector_started:.1f}s)")
        if sector.get("note"):
            partial_notes.append(str(sector["note"]))
            print(f"  [降级] {sector['note']}")
    except Exception as exc:  # noqa: BLE001
        message = str(exc) or exc.__class__.__name__
        records["sector"] = {
            "label": "半导体板块",
            "ok": False,
            "error": message,
            "data": None,
        }
        sector = None
        print(f"  [失败] 半导体板块 ({time.monotonic() - sector_started:.1f}s): {message}")

    forecasts = _try_source(
        records,
        "forecasts",
        "东财业绩预告",
        lambda: S.fetch_eastmoney_forecasts(
            fetcher, [code for code, _, _ in S.SEMI_STOCKS]
        ),
    ) or []

    quote_symbols = (
        [symbol for symbol, _ in S.INDEX_SYMBOLS]
        + [S.tencent_symbol(code) for code, _, _ in S.SEMI_STOCKS]
        + [symbol for symbol, _ in S.US_SYMBOLS]
    )
    quotes = _try_source(
        records,
        "quotes",
        "腾讯行情",
        lambda: S.fetch_tencent_quotes(fetcher, quote_symbols),
    ) or []

    klines: Dict[str, List[Dict[str, Any]]] = {}
    kline_errors: List[str] = []
    kline_started = time.monotonic()
    for code, name, _ in S.SEMI_STOCKS:
        try:
            klines[code] = S.fetch_tencent_kline(fetcher, S.tencent_symbol(code), days=90)
        except Exception as exc:  # noqa: BLE001
            kline_errors.append(f"{name}({code}): {exc}")
    if klines:
        records["kline"] = {"label": "腾讯90日K线", "ok": True, "error": "", "data": klines}
        if kline_errors:
            print(f"  [降级] 腾讯90日K线 成功 {len(klines)} 只，失败 {len(kline_errors)} 只")
        else:
            print(f"  [正常] 腾讯90日K线 ({time.monotonic() - kline_started:.1f}s)")
    else:
        records["kline"] = {
            "label": "腾讯90日K线",
            "ok": False,
            "error": "; ".join(kline_errors) or "全部失败",
            "data": None,
        }
        print(f"  [失败] 腾讯90日K线: {records['kline']['error']}")

    sina_news = _try_source(
        records, "sina_news", "新浪快讯", lambda: S.fetch_sina_news(fetcher, 40)
    ) or []
    em_news = _try_source(
        records, "em_news", "东财快讯", lambda: S.fetch_eastmoney_news(fetcher, 40)
    ) or []

    by_symbol = {quote["symbol"]: quote for quote in quotes}
    indices = [by_symbol[symbol] for symbol, _ in S.INDEX_SYMBOLS if symbol in by_symbol]
    us_quotes = [by_symbol[symbol] for symbol, _ in S.US_SYMBOLS if symbol in by_symbol]
    stock_items: List[Dict[str, Any]] = []
    for code, name, segment in S.SEMI_STOCKS:
        quote = by_symbol.get(S.tencent_symbol(code))
        stock_items.append(
            {
                "code": code,
                "name": (quote or {}).get("name") or name,
                "segment": segment,
                "quote": quote,
            }
        )
    stocks = [item["quote"] for item in stock_items if item.get("quote")]

    seen: set[str] = set()
    merged_news: List[Dict[str, Any]] = []
    for item in sina_news + em_news:
        title = str(item.get("title", "")).strip()
        if not title or title in seen:
            continue
        seen.add(title)
        merged_news.append(item)
    merged_news.sort(key=lambda item: str(item.get("time", "")), reverse=True)

    if kline_errors:
        partial_notes.append(
            f"腾讯90日K线部分失败（{len(kline_errors)}/{len(S.SEMI_STOCKS)}）："
            + "；".join(kline_errors[:5])
        )
    if (trendforce or {}).get("partial_errors"):
        partial_notes.append("TrendForce 部分子页失败：" + "；".join(trendforce["partial_errors"]))

    payload: Dict[str, Any] = {
        "generated_at": _now_text(),
        "wsts": wsts,
        "trendforce": trendforce,
        "sector": sector,
        "forecasts": forecasts,
        "indices": indices,
        "stocks": stocks,
        "stock_items": stock_items,
        "us": us_quotes,
        "klines": klines,
        "news": merged_news,
        "sources": {
            key: {"label": value["label"], "ok": value["ok"], "error": value["error"]}
            for key, value in records.items()
        },
    }

    ok_sources = [value["label"] for value in records.values() if value["ok"]]
    failed_sources = [
        f"{value['label']}：{value['error']}" for value in records.values() if not value["ok"]
    ]
    payload["failed_sources"] = failed_sources
    payload["partial_notes"] = partial_notes

    print("[2/3] 写入 SQLite 快照")
    try:
        stats = save_snapshot(db_path, payload, ok_sources, failed_sources)
        print(
            f"  快照已写入 {db_path}（K线历史 {stats['quote_history']} 行，快讯 {stats['news_items']} 条）"
        )
        payload["db_path"] = db_path
        payload["db_stats"] = stats
    except Exception as exc:  # noqa: BLE001
        print(f"  [警告] 写入数据库失败：{exc}")

    print("[3/3] 生成静态站点")
    try:
        index_path = render_site(payload, out_dir)
        print(f"  已生成 {index_path}")
    except Exception as exc:  # noqa: BLE001
        print(f"  [错误] 渲染失败：{exc}")
        return 1

    if not ok_sources:
        print("  [错误] 所有数据源均失败，站点仅包含占位内容")
        return 1

    if failed_sources or partial_notes:
        print("  本次失败/降级的数据源：")
        for line in failed_sources + partial_notes:
            print(f"    - {line}")
    print(
        f"  数据源：成功 {len(ok_sources)} / 失败 {len(failed_sources)}；"
        f"快讯 {len(merged_news)} 条；成分股行情 {len(stocks)} 只"
    )
    return 0
