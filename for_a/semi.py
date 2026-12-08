"""半导体产业情报看板：公开数据采集 + 静态站点生成（单文件实现）。"""

from __future__ import annotations

import html
import json
import os
import re
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import requests

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
CST = timezone(timedelta(hours=8))

STOCKS: List[Tuple[str, str, str]] = [
    ("688981", "中芯国际", "晶圆代工"), ("002371", "北方华创", "半导体设备"),
    ("603501", "豪威集团", "CIS/模拟"), ("603986", "兆易创新", "存储/MCU"),
    ("688012", "中微公司", "刻蚀设备"), ("688008", "澜起科技", "内存接口"),
    ("688126", "沪硅产业", "硅片"), ("688347", "华虹公司", "晶圆代工"),
    ("600584", "长电科技", "封装测试"), ("002156", "通富微电", "封装测试"),
    ("300661", "圣邦股份", "模拟芯片"), ("300782", "卓胜微", "射频芯片"),
    ("300223", "北京君正", "存储/SoC"), ("600460", "士兰微", "功率半导体"),
    ("600745", "闻泰科技", "功率/ODM"), ("600703", "三安光电", "化合物半导体"),
    ("688072", "拓荆科技", "薄膜沉积"), ("688082", "盛美上海", "清洗设备"),
    ("300666", "江丰电子", "溅射靶材"), ("688120", "华海清科", "CMP 设备"),
]
INDICES = [("sh000001", "上证指数"), ("sz399006", "创业板指"), ("sh000688", "科创50")]
US = [("usNVDA", "英伟达"), ("usAMD", "超威半导体"), ("usTSM", "台积电"),
      ("usMU", "美光科技"), ("usAVGO", "博通")]
BOARDS = [("pt02GN2116", "半导体产业"), ("pt02003891", "芯片概念"),
          ("pt02100015", "集成电路概念")]

WSTS_URL = ("https://www.wsts.org/76/Global-Semiconductor-Market-More-Than-Doubles-to-18T-in-2026"
            "-Projected-to-Reach-26T-in-2027")
DRAM_URL = "https://www.trendforce.com/price/dram/dram_spot"
NAND_URL = "https://www.trendforce.com/price/flash/flash_spot"
EM_SECTOR = "https://push2.eastmoney.com/api/qt/clist/get"
EM_FORECAST = "https://datacenter-web.eastmoney.com/api/data/v1/get"
EM_NEWS = "https://np-listapi.eastmoney.com/comm/web/getFastNewsList"
SINA_NEWS = "https://zhibo.sina.com.cn/api/zhibo/feed"
TX_QUOTE = "https://qt.gtimg.cn/q="
TX_KLINE = "https://proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get"
SINA_KLINE = ("https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/"
              "CN_MarketData.getKLineData")


class SourceError(RuntimeError):
    pass


class Fetcher:
    def __init__(self, timeout: float = 15.0) -> None:
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": UA, "Accept": "*/*"})

    def get(self, url: str, *, params=None, headers=None, retries=2, timeout=None):
        last: Optional[Exception] = None
        for attempt in range(max(1, retries)):
            try:
                resp = self.session.get(url, params=params, headers=headers,
                                        timeout=timeout or self.timeout)
                if resp.status_code >= 400:
                    raise requests.HTTPError(f"HTTP {resp.status_code}")
                return resp
            except Exception as exc:  # noqa: BLE001
                last = exc
                if attempt + 1 < retries:
                    time.sleep(0.6 * (attempt + 1))
        raise SourceError(f"{urlparse(url).netloc} 请求失败: {last}")


def _f(value: Any, default: float = 0.0) -> float:
    try:
        text = str(value).replace(",", "").strip()
        return default if not text or text in {"-", "--", "—"} else float(text)
    except (TypeError, ValueError):
        return default


def _txt(raw: str) -> str:
    raw = re.sub(r"<script.*?</script>", " ", raw, flags=re.S | re.I)
    raw = re.sub(r"<style.*?</style>", " ", raw, flags=re.S | re.I)
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", raw))).strip()


def _pct_change(text: str) -> Tuple[float, str]:
    m = re.search(r"(-?[\d.]+)\s*%", text)
    if not m:
        return 0.0, "flat"
    value = float(m.group(1))
    if "▼" in text or "down" in text.lower():
        value = -abs(value)
    elif "▲" in text or "up" in text.lower():
        value = abs(value)
    return value, ("up" if value > 0 else "down" if value < 0 else "flat")


def _sym(code: str) -> str:
    return code if code.startswith(("sh", "sz", "us", "hk")) else (
        "sh" + code if code.startswith(("6", "9")) else "sz" + code)


def _parse_quote(symbol: str, parts: List[str]) -> Optional[Dict[str, Any]]:
    if len(parts) < 35:
        return None
    ti = next((i for i, p in enumerate(parts)
               if re.match(r"^\d{14}$", p) or re.match(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$", p)), None)
    if ti is None or len(parts) <= ti + 4:
        return None
    turnover = _f(parts[37]) if len(parts) > 38 and re.match(r"^-?[\d.]+$", parts[37]) else None
    return {"symbol": symbol, "code": parts[2], "name": parts[1], "price": _f(parts[3]),
            "prev_close": _f(parts[4]), "change": _f(parts[ti + 1]), "change_pct": _f(parts[ti + 2]),
            "high": _f(parts[ti + 3]), "low": _f(parts[ti + 4]), "turnover": turnover,
            "time": parts[ti], "is_us": symbol.startswith("us")}


# ------------------------------ 数据源 ------------------------------
def wsts(f: Fetcher) -> Dict[str, Any]:
    page = f.get(WSTS_URL).text
    text = _txt(page)
    if "2026" not in text:
        raise SourceError("WSTS 页面未包含 2026 数据")
    title = (re.search(r"<title>([^<]+)</title>", page, re.I) or [None, "WSTS 预测"])[1].strip()
    nums = re.findall(r"\$([\d.]+)T", title)
    growth = re.search(r"grow(?:s|th)?\s+by\s+(\d+)\s+percent\s+in\s+2026[^.]*?USD\s+([\d.]+)\s+trillion", text, re.I)
    memory = re.search(r"Memory[^.]{0,140}?(\d+)\s+percent[^.]{0,140}?USD\s+([\d.]+)\s+trillion", text, re.I)
    logic = re.search(r"Logic[^.]{0,160}?(\d+)\s+percent\s+to\s+USD\s+([\d,]+)\s+billion", text, re.I)
    if not nums and not growth:
        raise SourceError("WSTS 解析失败")
    anchor = text.find("WSTS organization has released")
    return {
        "title": title, "summary": text[anchor:anchor + 620] if anchor >= 0 else text[:620],
        "m26": f"${nums[0]}T" if nums else (f"${growth.group(2)}T" if growth else "—"),
        "m27": f"${nums[1]}T" if len(nums) > 1 else "—",
        "g26": f"+{growth.group(1)}%" if growth else "—",
        "mg": f"+{memory.group(1)}%" if memory else "—",
        "ms": f"${memory.group(2)}T" if memory else "—",
        "lg": f"+{logic.group(1)}%" if logic else "—",
        "ls": f"${logic.group(2)}B" if logic else "—",
    }


def _spot(page: str, category: str) -> List[Dict[str, Any]]:
    upd = re.search(r"Last Update\s*([0-9\-: ]+\(GMT\+8\))", page, re.I)
    stamp = upd.group(1).strip() if upd else ""
    out = []
    for row in re.findall(r"<tr>(.*?)</tr>", page, re.S):
        cells = re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)
        if len(cells) < 6:
            continue
        vals = [_txt(c) for c in cells]
        name = vals[0]
        if not name or "updated on" in name.lower():
            continue
        if len(cells) >= 7:
            high, low, avg, chg = vals[1], vals[2], vals[5], vals[6]
        else:
            high, low, avg, chg = vals[1], vals[2], vals[3], vals[4]
        if not re.search(r"\d", avg):
            continue
        change, direction = _pct_change(chg)
        out.append({"category": category, "item": name, "high": _f(high), "low": _f(low),
                    "avg": _f(avg), "change_pct": change, "direction": direction, "stamp": stamp})
    return out


def trendforce(f: Fetcher) -> Dict[str, Any]:
    items, updates, errors = [], {}, []
    for cat, url in (("DRAM", DRAM_URL), ("NAND", NAND_URL)):
        try:
            parsed = _spot(f.get(url).text, cat)
            if parsed:
                items.extend(parsed)
                updates[cat] = parsed[0].get("stamp", "")
            else:
                errors.append(f"{cat} 无有效行")
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{cat}: {exc}")
    if not items:
        raise SourceError("；".join(errors) or "TrendForce 现货为空")
    uniq = {(i["category"], i["item"]): i for i in items}
    return {"items": list(uniq.values()), "updates": updates, "errors": errors}


def em_sector(f: Fetcher) -> Dict[str, Any]:
    params = {"pn": 1, "pz": 300, "po": 1, "np": 1, "fltt": 2, "invt": 2, "fid": "f3",
              "fs": "m:90+t:2", "fields": "f2,f3,f12,f14,f20,f8"}
    rows = ((f.get(EM_SECTOR, params=params, headers={"Referer": "https://quote.eastmoney.com/"},
                    retries=1, timeout=6.0).json().get("data") or {}).get("diff")) or []
    for row in rows:
        if any(k in str(row.get("f14", "")) for k in ("半导体", "芯片", "集成电路")):
            return {"provider": "东方财富", "name": row.get("f14"), "code": row.get("f12"),
                    "change_pct": _f(row.get("f3")), "note": ""}
    raise SourceError("东财板块接口无可用数据")


def tx_sector(f: Fetcher) -> Dict[str, Any]:
    text = f.get(TX_QUOTE + ",".join(c for c, _ in BOARDS),
                 headers={"Referer": "https://gu.qq.com/"}).content.decode("gbk", "ignore")
    parsed = {}
    for m in re.finditer(r'v_([a-zA-Z0-9]+)="([^"]*)"', text):
        q = _parse_quote(m.group(1), m.group(2).split("~"))
        if q:
            parsed[q["symbol"]] = q
    for symbol, fallback in BOARDS:
        q = parsed.get(symbol)
        if q and q.get("price"):
            return {"provider": "腾讯板块", "name": q.get("name") or fallback,
                    "code": q.get("code"), "change_pct": _f(q.get("change_pct")),
                    "note": "东财 push2 不可用，已自动切换"}
    raise SourceError("腾讯板块行情为空")


def sector(f: Fetcher) -> Dict[str, Any]:
    try:
        return em_sector(f)
    except Exception as em_exc:  # noqa: BLE001
        data = tx_sector(f)
        data["note"] = f"东财 push2 不可用，已自动切换（{em_exc}）"
        return data


def forecasts(f: Fetcher) -> List[Dict[str, Any]]:
    codes = [c for c, _, _ in STOCKS]
    flt = "(SECURITY_CODE in (" + ",".join(f'"{c}"' for c in codes) + "))"
    params = {"reportName": "RPT_PUBLIC_OP_NEWPREDICT",
              "columns": "SECURITY_CODE,SECURITY_NAME_ABBR,NOTICE_DATE,REPORT_DATE,PREDICT_FINANCE,FORECAST_STATE,PREDICT_RATIO_LOWER,PREDICT_RATIO_UPPER",
              "pageNumber": 1, "pageSize": 400, "sortTypes": -1, "sortColumns": "NOTICE_DATE", "filter": flt}
    payload = f.get(EM_FORECAST, params=params).json()
    rows = ((payload.get("result") or {}).get("data")) or []
    if not rows:
        raise SourceError("东财业绩预告为空")
    grouped: Dict[str, Dict[str, Any]] = {}
    for row in rows:
        code = str(row.get("SECURITY_CODE", ""))
        key = (str(row.get("NOTICE_DATE", ""))[:10], str(row.get("REPORT_DATE", ""))[:10])
        if code not in grouped or key > grouped[code]["key"]:
            grouped[code] = {"key": key, "rows": [row]}
        elif key == grouped[code]["key"]:
            grouped[code]["rows"].append(row)
    smap = {"increase": "预增", "reduction": "预减", "turnaround": "扭亏", "loss": "首亏",
            "continue_loss": "续亏", "uncertain": "不确定"}
    out = []
    for code, bucket in grouped.items():
        rows2 = bucket["rows"]
        row = next((r for r in rows2 if "归属于上市公司股东的净利润" in str(r.get("PREDICT_FINANCE", ""))), rows2[0])
        out.append({"code": code, "name": row.get("SECURITY_NAME_ABBR", ""),
                    "report_date": bucket["key"][1], "metric": row.get("PREDICT_FINANCE", ""),
                    "state": smap.get(str(row.get("FORECAST_STATE", "")), str(row.get("FORECAST_STATE", ""))),
                    "lower": _f(row.get("PREDICT_RATIO_LOWER")), "upper": _f(row.get("PREDICT_RATIO_UPPER"))})
    out.sort(key=lambda x: x["report_date"], reverse=True)
    return out


def quotes(f: Fetcher) -> List[Dict[str, Any]]:
    symbols = [s for s, _ in INDICES] + [_sym(c) for c, _, _ in STOCKS] + [s for s, _ in US]
    text = f.get(TX_QUOTE + ",".join(symbols), headers={"Referer": "https://gu.qq.com/"}).content.decode("gbk", "ignore")
    out = []
    for m in re.finditer(r'v_([a-zA-Z0-9]+)="([^"]*)"', text):
        q = _parse_quote(m.group(1), m.group(2).split("~"))
        if q:
            out.append(q)
    if not out:
        raise SourceError("腾讯行情为空")
    return out


def kline(f: Fetcher, symbol: str, days: int = 90) -> List[Dict[str, Any]]:
    try:
        url = f"{TX_KLINE}?param={symbol},day,,,{days},qfq"
        payload = f.get(url, headers={"Referer": "https://gu.qq.com/"}).json()
        block = ((payload.get("data") or {}).get(symbol)) or {}
        out = [{"date": r[0], "open": _f(r[1]), "close": _f(r[2]), "high": _f(r[3]),
                "low": _f(r[4]), "volume": _f(r[5])}
               for r in (block.get("qfqday") or block.get("day") or []) if len(r) >= 6]
        if out:
            return out
    except Exception:  # noqa: BLE001 - 腾讯不可用时走新浪兜底
        pass
    rows = f.get(SINA_KLINE, params={"symbol": symbol, "scale": 240, "ma": "no", "datalen": days},
                 headers={"Referer": "https://finance.sina.com.cn/"}).json()
    out = [{"date": r.get("day"), "open": _f(r.get("open")), "close": _f(r.get("close")),
            "high": _f(r.get("high")), "low": _f(r.get("low")), "volume": _f(r.get("volume"))}
           for r in (rows or []) if r.get("day")]
    if not out:
        raise SourceError(f"{symbol} K线为空")
    return out


def sina_news(f: Fetcher) -> List[Dict[str, Any]]:
    payload = f.get(SINA_NEWS, params={"page": 1, "page_size": 40, "zhibo_id": 152, "tag_id": 0,
                                       "dire": "f", "dpc": 1, "type": 0}).json()
    items = (((payload.get("result") or {}).get("data") or {}).get("feed") or {}).get("list") or []
    out = []
    for it in items:
        text = _txt(str(it.get("rich_text", "")))
        if text:
            out.append({"id": f"sina-{it.get('id')}", "source": "新浪", "title": text,
                        "time": str(it.get("create_time", "")), "url": "https://finance.sina.com.cn/7x24/"})
    if not out:
        raise SourceError("新浪快讯为空")
    return out


def em_news(f: Fetcher) -> List[Dict[str, Any]]:
    payload = f.get(EM_NEWS, params={"client": "web", "biz": "web_news_col", "fastColumn": 102,
                                     "sortEnd": "", "pageSize": 40, "req_trace": "1"}).json()
    items = ((payload.get("data") or {}).get("fastNewsList")) or []
    out = []
    for it in items:
        text = _txt(str(it.get("summary") or it.get("title") or ""))
        if text:
            out.append({"id": f"em-{it.get('code')}", "source": "东财", "title": text,
                        "time": str(it.get("showTime", "")), "url": "https://kuaixun.eastmoney.com/"})
    if not out:
        raise SourceError("东财快讯为空")
    return out


# ------------------------------ 存储 ------------------------------
SCHEMA = """
CREATE TABLE IF NOT EXISTS snapshots(id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT,
 ok_sources TEXT, failed_sources TEXT, payload TEXT);
CREATE TABLE IF NOT EXISTS quote_history(code TEXT, date TEXT, close REAL, volume REAL, PRIMARY KEY(code,date));
CREATE TABLE IF NOT EXISTS news_items(id TEXT PRIMARY KEY, source TEXT, title TEXT, url TEXT, published_at TEXT);
"""


def save_db(path: str, payload: Dict[str, Any], ok: List[str], failed: List[str]) -> None:
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    conn = sqlite3.connect(path)
    try:
        conn.executescript(SCHEMA)
        conn.execute("INSERT INTO snapshots(created_at,ok_sources,failed_sources,payload) VALUES(?,?,?,?)",
                     (payload["generated_at"], str(ok), str(failed), json.dumps(payload, ensure_ascii=False)))
        for code, points in (payload.get("klines") or {}).items():
            conn.executemany("INSERT OR REPLACE INTO quote_history VALUES(?,?,?,?)",
                             [(code, p["date"], p["close"], p["volume"]) for p in points])
        conn.executemany("INSERT OR IGNORE INTO news_items VALUES(?,?,?,?,?)",
                         [(n["id"], n["source"], n["title"], n["url"], n["time"]) for n in payload.get("news", [])])
        conn.commit()
    finally:
        conn.close()


# ------------------------------ 渲染 ------------------------------
def _esc(v: Any) -> str:
    return html.escape("" if v is None else str(v), quote=True)


def _dc(v: float) -> str:
    return "up" if v > 0 else "down" if v < 0 else "flat"


def _spark(values: List[float]) -> str:
    if len(values) < 2:
        return "<span class='muted'>—</span>"
    lo, hi = min(values), max(values)
    span = hi - lo or max(abs(hi) * .01, 1e-6)
    n, w, h = len(values), 150, 38
    pts = " ".join(f"{1.5 + i * (w - 3) / (n - 1):.1f},{(h - 2) - (v - lo) / span * (h - 5):.1f}"
                   for i, v in enumerate(values))
    color = "#ff5a5f" if values[-1] >= values[0] else "#26c281"
    lx, ly = w - 1.5, (h - 2) - (values[-1] - lo) / span * (h - 5)
    return (f"<svg class='spark' viewBox='0 0 {w} {h}' preserveAspectRatio='none'>"
            f"<polyline points='{pts}' fill='none' stroke='{color}' stroke-width='1.6'/>"
            f"<circle cx='{lx:.1f}' cy='{ly:.1f}' r='2' fill='{color}'/></svg>")


def render(payload: Dict[str, Any], out: str) -> str:
    w, tf, sec, fc = payload.get("wsts") or {}, payload.get("trendforce") or {}, payload.get("sector"), payload.get("forecasts") or []
    idx, us, items = payload.get("indices") or [], payload.get("us") or [], payload.get("stock_items") or []
    kl, news = payload.get("klines") or {}, payload.get("news") or []
    ch = [_f(q.get("change_pct")) for q in payload.get("stocks") or []]
    avg = sum(ch) / len(ch) if ch else 0
    up, down = sum(1 for v in ch if v > 0), sum(1 for v in ch if v < 0)

    chips = "".join(
        f"<span class='chip {'ok' if m['ok'] else 'fail'}'>{_esc(m['label'])}<b>{'正常' if m['ok'] else '失败'}</b></span>"
        for m in payload.get("sources", {}).values())
    kpis = "".join(
        f"<div class='kpi'><div class='kl'>{_esc(a)}</div><div class='kv {c}'>{_esc(b)}</div><div class='kn'>{_esc(d)}</div></div>"
        for a, b, c, d in [
            ("WSTS 2026 全球市场", w.get("m26", "—"), "accent", f"同比 {w.get('g26','—')}"),
            ("WSTS 2027 预测", w.get("m27", "—"), "accent", "秋季预测"),
            ("2026 Memory", w.get("ms", "—"), "up", f"同比 {w.get('mg','—')}"),
            ("2026 Logic", w.get("ls", "—"), "up", f"同比 {w.get('lg','—')}"),
            ("成分股平均涨跌", f"{avg:+.2f}%", _dc(avg), f"涨 {up} / 跌 {down}")])

    def qrow(q):
        c = _f(q.get("change_pct"))
        to = q.get("turnover")
        return (f"<tr><td class='name'>{_esc(q.get('name'))}</td><td class='mono'>{_esc(q.get('code'))}</td>"
                f"<td class='num'>{_f(q.get('price')):,.2f}</td><td class='num {_dc(c)}'>{c:+.2f}%</td>"
                f"<td class='num muted'>{f'{to:.2f}%' if isinstance(to,(int,float)) else '—'}</td></tr>")

    def srow(it):
        q = it.get("quote") or {}
        c = _f(q.get("change_pct"))
        closes = [p["close"] for p in kl.get(it["code"], [])]
        rng = f"{(closes[-1]-closes[0])/closes[0]*100:+.1f}%" if len(closes) >= 2 and closes[0] else "—"
        rc = _dc((closes[-1] - closes[0]) / closes[0] * 100) if len(closes) >= 2 and closes[0] else "flat"
        return (f"<tr><td class='name'>{_esc(it['name'])}<span class='tag'>{_esc(it['segment'])}</span></td>"
                f"<td class='mono'>{_esc(it['code'])}</td><td class='num'>{_f(q.get('price')):,.2f}</td>"
                f"<td class='num {_dc(c)}'>{c:+.2f}%</td><td class='num {rc}'>{rng}</td><td>{_spark(closes)}</td></tr>")

    def spot(cat):
        rows = [x for x in tf.get("items", []) if x["category"] == cat]
        if not rows:
            return "<div class='empty'>暂无数据</div>"
        return ("<table class='grid'><thead><tr><th>品种</th><th class='num'>High</th><th class='num'>Low</th>"
                "<th class='num'>均价</th><th class='num'>涨跌</th></tr></thead><tbody>" + "".join(
                    f"<tr><td class='name'>{_esc(x['item'])}</td><td class='num'>{x['high']:,.2f}</td>"
                    f"<td class='num'>{x['low']:,.2f}</td><td class='num'>{x['avg']:,.3f}</td>"
                    f"<td class='num {x['direction']}'>{x['change_pct']:+.2f}%</td></tr>" for x in rows) + "</tbody></table>")

    def frow(x):
        c = _dc(x["lower"])
        ratio = f"{x['lower']:+.1f}%" if abs(x["upper"] - x["lower"]) < .001 else f"{x['lower']:+.1f}% ~ {x['upper']:+.1f}%"
        return (f"<tr><td class='name'>{_esc(x['name'])}<span class='tag pred'>预测</span></td>"
                f"<td class='mono'>{_esc(x['code'])}</td><td class='mono'>{_esc(x['report_date'])}</td>"
                f"<td>{_esc(x['metric'])}</td><td>{_esc(x['state'])}</td><td class='num {c}'>{ratio}</td></tr>")

    kws = ["半导体", "芯片", "存储", "HBM", "算力", "AI", "晶圆", "光刻", "先进封装", "国产替代", "涨价", "英伟达", "台积电"]
    heat = sorted([(k, sum(1 for n in news if k.lower() in n["title"].lower())) for k in kws], key=lambda p: -p[1])
    heat = [h for h in heat if h[1] > 0]
    mx = max([h[1] for h in heat], default=1)
    heat_html = "".join(f"<div class='hr'><span>{_esc(k)}</span><span class='ht'><i style='width:{v/mx*100:.1f}%'></i></span><b>{v}</b></div>" for k, v in heat)
    news_html = "".join(
        f"<li><span class='src'>{_esc(n['source'])}</span><a href='{_esc(n['url'])}' target='_blank'>{_esc(n['title'])}</a>"
        f"<em>{_esc(n['time'][5:16])}</em></li>" for n in news[:40])

    note = (f"{sec.get('provider')}「{sec.get('name')}」：{_f(sec.get('change_pct')):+.2f}%"
            + ("（东财接口不可用，已自动切换）" if sec.get("note") else "")) if sec else "板块数据不可用"
    warn = ""
    if payload.get("failed_sources") or payload.get("partial_notes"):
        warn = "<div class='warn'><b>本次失败/降级的数据源</b><ul>" + "".join(
            f"<li>{_esc(x)}</li>" for x in (payload.get("failed_sources") or []) + (payload.get("partial_notes") or [])) + "</ul></div>"

    css = """
:root{--bg:#080e1a;--pn:#0f1a2d;--pn2:#12203a;--bd:#1e3050;--tx:#e8eef8;--mu:#8aa0c0;--ac:#4cc9f0;--up:#ff5a5f;--dn:#26c281}
*{box-sizing:border-box}body{margin:0;background:radial-gradient(1200px 600px at 10% -10%,#13294b,transparent 60%),radial-gradient(900px 500px at 110% 0%,#0d3b4a,transparent 55%),var(--bg);color:var(--tx);font:14px/1.55 -apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif}
a{color:inherit;text-decoration:none}.wrap{max-width:1280px;margin:0 auto;padding:26px 20px 56px}
.hero{display:flex;justify-content:space-between;align-items:flex-end;gap:12px;flex-wrap:wrap}.brand{display:flex;gap:12px;align-items:center}
.logo{width:44px;height:44px;border-radius:12px;background:linear-gradient(135deg,#4cc9f0,#3a6ff7 60%,#7b2ff7);display:flex;align-items:center;justify-content:center;font-weight:800;color:#04101f;font-size:20px}
h1{font-size:25px;margin:0}.sub,.stamp{color:var(--mu);font-size:12px}.chips{display:flex;flex-wrap:wrap;gap:8px;margin:14px 0 20px}
.chip{font-size:12px;padding:4px 10px;border:1px solid var(--bd);border-radius:99px;background:var(--pn);color:var(--mu)}.chip.ok b{color:var(--dn);margin-left:5px}.chip.fail b{color:var(--up);margin-left:5px}
.kpis{display:grid;grid-template-columns:repeat(5,1fr);gap:12px}.kpi{background:linear-gradient(180deg,var(--pn2),var(--pn));border:1px solid var(--bd);border-radius:14px;padding:14px 16px;position:relative;overflow:hidden}
.kpi:before{content:"";position:absolute;left:0;top:0;bottom:0;width:3px;background:linear-gradient(#4cc9f0,#7b2ff7)}.kl{font-size:12px;color:var(--mu)}.kv{font-size:25px;font-weight:700;margin:5px 0 2px}.kv.accent{color:var(--ac)}.kv.up{color:var(--up)}.kv.down{color:var(--dn)}.kn{font-size:12px;color:var(--mu)}
.card{background:linear-gradient(180deg,rgba(18,32,58,.92),rgba(15,26,45,.94));border:1px solid var(--bd);border-radius:14px;padding:16px 18px;margin-top:14px}
.card h2{font-size:15px;margin:0 0 10px;display:flex;gap:8px;align-items:center}.card h2:before{content:"";width:6px;height:6px;border-radius:50%;background:var(--ac);box-shadow:0 0 10px var(--ac)}
.g2{display:grid;grid-template-columns:1.3fr .7fr;gap:14px;margin-top:14px}.g2 .card{margin:0}.narr{color:#c8d6ea;font-size:13px}.narr b{color:#fff}
table{width:100%;border-collapse:collapse;font-size:13px}th{color:var(--mu);font-weight:500;font-size:12px;text-align:left;padding:7px 9px;border-bottom:1px solid var(--bd)}
td{padding:8px 9px;border-bottom:1px solid rgba(30,48,80,.55)}tr:last-child td{border-bottom:0}.num{text-align:right;font-variant-numeric:tabular-nums}
.up{color:var(--up)}.down{color:var(--dn)}.flat,.muted{color:var(--mu)}.mono{font:12px ui-monospace,Menlo,Consolas,monospace;color:var(--mu)}
.name{font-weight:600}.tag{font-size:10px;color:var(--mu);border:1px solid var(--bd);border-radius:5px;padding:0 5px;margin-left:6px;font-weight:400}.tag.pred{color:#f5a623;border-color:#5c4520}
.spark{width:150px;height:38px}.t2{display:grid;grid-template-columns:1fr 1fr;gap:16px}.subh{font-size:12px;color:var(--mu);margin-bottom:8px}
.warn{border:1px solid #5c4520;background:#201a0e;color:#f0d49a;border-radius:12px;padding:10px 14px;font-size:12.5px;margin-top:14px}.warn ul{margin:6px 0 0;padding-left:18px}
.hr{display:grid;grid-template-columns:80px 1fr 30px;gap:10px;align-items:center;font-size:12.5px;margin-bottom:6px}.ht{height:8px;background:#0b1628;border:1px solid #16253d;border-radius:99px;overflow:hidden}.ht i{display:block;height:100%;background:linear-gradient(90deg,#2b6cb0,#4cc9f0)}
ul.news{list-style:none;margin:8px 0 0;padding:0;max-height:460px;overflow:auto}ul.news li{display:flex;gap:9px;padding:8px 2px;border-bottom:1px solid rgba(30,48,80,.5);font-size:13px}ul.news a{flex:1}ul.news em{font-style:normal;color:var(--mu);font-size:11px;white-space:nowrap}
.src{font-size:10px;padding:0 6px;border-radius:4px;background:#132b45;color:#9fd7ff;height:18px;line-height:18px}.empty{color:var(--mu);padding:12px}
footer{margin-top:24px;color:#6f86a6;font-size:12px;border-top:1px solid var(--bd);padding-top:14px}
@media(max-width:1000px){.kpis{grid-template-columns:repeat(2,1fr)}.g2,.t2{grid-template-columns:1fr}.wrap{padding:18px 12px 40px}}
"""

    doc = f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>半导体产业情报看板</title><style>{css}</style></head><body><div class="wrap">
<div class="hero"><div class="brand"><div class="logo">S</div><div><h1>半导体产业情报看板</h1>
<div class="sub">WSTS · TrendForce 现货 · 业绩预告 · 腾讯行情与 90 日 K 线 · 新浪/东财快讯</div></div></div>
<div class="stamp">数据更新时间<br><b>{_esc(payload['generated_at'])}</b></div></div>
<div class="chips">{chips}</div><section class="kpis">{kpis}</section>{warn}
<div class="g2"><div class="card"><h2>WSTS 最新展望</h2><div class="narr">{_esc(w.get('summary') or '暂无数据')}</div>
<div class="subh" style="margin-top:8px">来源：WSTS 官方新闻稿 · {_esc(w.get('title',''))}</div></div>
<div class="card"><h2>半导体板块与成分股</h2><div class="subh">{_esc(note)}</div><div class="narr">
 <b>平均涨跌：</b><span class="{_dc(avg)}">{avg:+.2f}%</span><br><b>上涨 / 下跌：</b>{up} / {down}<br>
 <b>领涨：</b>{_esc('、'.join(f"{x['name']} {_f((x.get('quote') or {}).get('change_pct')):+.2f}%" for x in sorted([i for i in items if i.get('quote')], key=lambda i: -_f((i.get('quote') or {}).get('change_pct')))[:3]) or '—')}<br>
 <b>领跌：</b>{_esc('、'.join(f"{x['name']} {_f((x.get('quote') or {}).get('change_pct')):+.2f}%" for x in sorted([i for i in items if i.get('quote')], key=lambda i: _f((i.get('quote') or {}).get('change_pct')))[:3]) or '—')}</div></div></div>
<div class="card"><h2>指数与海外同业（腾讯行情）</h2><table><thead><tr><th>名称</th><th>代码</th><th class="num">现价</th><th class="num">涨跌幅</th><th class="num">换手率</th></tr></thead>
<tbody>{''.join(qrow(q) for q in idx + us) or "<tr><td colspan='5' class='empty'>暂无数据</td></tr>"}</tbody></table></div>
<div class="card"><h2>半导体观察池 · 行情与 90 日走势</h2><table><thead><tr><th>名称 / 环节</th><th>代码</th><th class="num">现价</th><th class="num">今日涨跌</th><th class="num">90日区间</th><th>走势</th></tr></thead>
<tbody>{''.join(srow(i) for i in items) or "<tr><td colspan='6' class='empty'>暂无数据</td></tr>"}</tbody></table></div>
<div class="card"><h2>TrendForce 现货价格</h2><div class="subh">DRAM 更新：{_esc(tf.get('updates',{}).get('DRAM','—'))}　|　NAND 更新：{_esc(tf.get('updates',{}).get('NAND','—'))}</div>
<div class="t2"><div><div class="subh">DRAM Spot</div>{spot('DRAM')}</div><div><div class="subh">NAND Flash Spot</div>{spot('NAND')}</div></div></div>
<div class="card"><h2>东财业绩预告（预测值）</h2><table><thead><tr><th>名称</th><th>代码</th><th>报告期</th><th>指标</th><th>类型</th><th class="num">同比变动</th></tr></thead>
<tbody>{''.join(frow(x) for x in fc) or "<tr><td colspan='6' class='empty'>暂无数据</td></tr>"}</tbody></table></div>
<div class="card"><h2>产业快讯热度</h2>{heat_html or "<div class='empty'>暂无快讯</div>"}
<h2 style="margin-top:14px">最新快讯（新浪 / 东财）</h2><ul class="news">{news_html or "<li class='empty'>暂无快讯</li>"}</ul></div>
<footer>公开接口自动采集，仅用于产业研究与技术演示，不构成投资建议。WSTS 为官方口径；TrendForce 为现货报价；业绩预告为东方财富预测口径，最终以公司公告为准。</footer>
</div></body></html>"""
    os.makedirs(out, exist_ok=True)
    path = os.path.join(out, "index.html")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(doc)
    return path


# ------------------------------ 管道 ------------------------------
def run_update(db_path: str, out_dir: str, timeout: float = 15.0) -> int:
    print(f"[1/3] 采集公开数据（timeout={timeout}s）")
    f = Fetcher(timeout)
    rec: Dict[str, Dict[str, Any]] = {}
    notes: List[str] = []

    def grab(key, label, fn):
        t = time.monotonic()
        try:
            data = fn()
            rec[key] = {"label": label, "ok": True, "error": ""}
            print(f"  [正常] {label} ({time.monotonic()-t:.1f}s)")
            return data
        except Exception as exc:  # noqa: BLE001
            rec[key] = {"label": label, "ok": False, "error": str(exc)}
            print(f"  [失败] {label}: {exc}")
            return None

    w = grab("wsts", "WSTS 官方统计", lambda: wsts(f))
    tfd = grab("trendforce", "TrendForce 现货", lambda: trendforce(f))
    ts = time.monotonic()
    try:
        sec = sector(f)
        rec["sector"] = {"label": f"半导体板块（{sec['provider']}）", "ok": True, "error": ""}
        print(f"  [正常] 半导体板块：{sec['name']} ({time.monotonic()-ts:.1f}s)")
        if sec.get("note"):
            notes.append(sec["note"])
            print(f"  [降级] {sec['note']}")
    except Exception as exc:  # noqa: BLE001
        sec = None
        rec["sector"] = {"label": "半导体板块", "ok": False, "error": str(exc)}
        print(f"  [失败] 半导体板块: {exc}")

    fcs = grab("forecasts", "东财业绩预告", lambda: forecasts(f)) or []
    qs = grab("quotes", "腾讯行情", lambda: quotes(f)) or []
    kls, kerr = {}, []
    for code, name, _ in STOCKS:
        try:
            kls[code] = kline(f, _sym(code))
        except Exception as exc:  # noqa: BLE001
            kerr.append(f"{name}: {exc}")
        time.sleep(0.12)
    if kls:
        rec["kline"] = {"label": "腾讯90日K线", "ok": True, "error": ""}
        print(f"  [{'降级' if kerr else '正常'}] 腾讯90日K线 成功 {len(kls)} 只" + (f"，失败 {len(kerr)} 只" if kerr else ""))
    else:
        rec["kline"] = {"label": "腾讯90日K线", "ok": False, "error": "全部失败"}
    sn = grab("sina_news", "新浪快讯", lambda: sina_news(f)) or []
    en = grab("em_news", "东财快讯", lambda: em_news(f)) or []
    if kerr:
        notes.append(f"腾讯90日K线部分失败（{len(kerr)}/{len(STOCKS)}）：" + "；".join(kerr[:3]))
    if (tfd or {}).get("errors"):
        notes.append("TrendForce 子页：" + "；".join(tfd["errors"]))

    by = {q["symbol"]: q for q in qs}
    items = [{"code": c, "name": (by.get(_sym(c)) or {}).get("name") or n, "segment": s, "quote": by.get(_sym(c))}
             for c, n, s in STOCKS]
    seen, news = set(), []
    for x in sn + en:
        if x["title"] not in seen:
            seen.add(x["title"])
            news.append(x)
    news.sort(key=lambda x: x["time"], reverse=True)

    payload = {"generated_at": datetime.now(CST).strftime("%Y-%m-%d %H:%M:%S"),
               "wsts": w, "trendforce": tfd, "sector": sec, "forecasts": fcs,
               "indices": [by[s] for s, _ in INDICES if s in by], "us": [by[s] for s, _ in US if s in by],
               "stocks": [i["quote"] for i in items if i["quote"]], "stock_items": items,
               "klines": kls, "news": news,
               "sources": {k: {"label": v["label"], "ok": v["ok"], "error": v["error"]} for k, v in rec.items()}}
    ok = [v["label"] for v in rec.values() if v["ok"]]
    failed = [f"{v['label']}：{v['error']}" for v in rec.values() if not v["ok"]]
    payload["failed_sources"], payload["partial_notes"] = failed, notes

    print("[2/3] 写入 SQLite 快照")
    try:
        save_db(db_path, payload, ok, failed)
        print(f"  快照已写入 {db_path}")
    except Exception as exc:  # noqa: BLE001
        print(f"  [警告] 写库失败：{exc}")
    print("[3/3] 生成静态站点")
    try:
        print(f"  已生成 {render(payload, out_dir)}")
    except Exception as exc:  # noqa: BLE001
        print(f"  [错误] 渲染失败：{exc}")
        return 1
    if not ok:
        print("  [错误] 所有数据源均失败")
        return 1
    if failed or notes:
        print("  本次失败/降级的数据源：")
        for x in failed + notes:
            print(f"    - {x}")
    print(f"  数据源：成功 {len(ok)} / 失败 {len(failed)}；快讯 {len(news)} 条；成分股 {len(payload['stocks'])} 只")
    return 0
