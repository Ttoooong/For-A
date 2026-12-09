"""半导体产业情报看板：采集公开数据并生成静态站点。"""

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

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")
CST = timezone(timedelta(hours=8))

STOCKS = [
    ("688981", "中芯国际", "晶圆代工"), ("002371", "北方华创", "设备"),
    ("603501", "豪威集团", "CIS/模拟"), ("603986", "兆易创新", "存储/MCU"),
    ("688012", "中微公司", "刻蚀设备"), ("688008", "澜起科技", "内存接口"),
    ("688126", "沪硅产业", "硅片"), ("688347", "华虹公司", "晶圆代工"),
    ("600584", "长电科技", "封测"), ("002156", "通富微电", "封测"),
    ("300661", "圣邦股份", "模拟芯片"), ("300782", "卓胜微", "射频"),
    ("300223", "北京君正", "存储/SoC"), ("600460", "士兰微", "功率"),
    ("600745", "闻泰科技", "功率/ODM"), ("600703", "三安光电", "化合物"),
    ("688072", "拓荆科技", "薄膜沉积"), ("688082", "盛美上海", "清洗设备"),
    ("300666", "江丰电子", "靶材"), ("688120", "华海清科", "CMP"),
]
INDICES = [("sh000001", "上证指数"), ("sz399006", "创业板指"), ("sh000688", "科创50")]
US = [("usNVDA", "英伟达"), ("usAMD", "超威半导体"), ("usTSM", "台积电"),
      ("usMU", "美光科技"), ("usAVGO", "博通")]
BOARDS = [("pt02GN2116", "半导体产业"), ("pt02003891", "芯片概念"), ("pt02100015", "集成电路概念")]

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
SINA_KLINE = "https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/CN_MarketData.getKLineData"


class Err(RuntimeError):
    pass


class Fetcher:
    def __init__(self, timeout: float = 15.0) -> None:
        self.timeout = timeout
        self.s = requests.Session()
        self.s.headers.update({"User-Agent": UA, "Accept": "*/*"})

    def get(self, url, **kw):
        last = None
        retries = kw.pop("retries", 2)
        timeout = kw.pop("timeout", self.timeout)
        for i in range(retries):
            try:
                r = self.s.get(url, timeout=timeout, **kw)
                if r.status_code >= 400:
                    raise requests.HTTPError(f"HTTP {r.status_code}")
                return r
            except Exception as exc:  # noqa: BLE001
                last = exc
                time.sleep(0.5 * (i + 1))
        raise Err(f"{urlparse(url).netloc}: {last}")


def _f(v, default=0.0):
    try:
        t = str(v).replace(",", "").strip()
        return default if not t or t in {"-", "--", "—"} else float(t)
    except (TypeError, ValueError):
        return default


def _txt(raw):
    raw = re.sub(r"<(script|style).*?</\1>", " ", raw, flags=re.S | re.I)
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", raw))).strip()


def _chg(text):
    m = re.search(r"(-?[\d.]+)\s*%", text)
    if not m:
        return 0.0, "flat"
    v = float(m.group(1))
    if "▼" in text or "down" in text.lower():
        v = -abs(v)
    elif "▲" in text or "up" in text.lower():
        v = abs(v)
    return v, ("up" if v > 0 else "down" if v < 0 else "flat")


def _sym(code):
    if code.startswith(("sh", "sz", "us", "hk")):
        return code
    return ("sh" if code.startswith(("6", "9")) else "sz") + code


def _parse(sym, parts):
    if len(parts) < 35:
        return None
    ti = next((i for i, p in enumerate(parts)
               if re.match(r"^\d{14}$", p) or re.match(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$", p)), None)
    if ti is None or len(parts) <= ti + 4:
        return None
    to = _f(parts[37]) if len(parts) > 38 and re.match(r"^-?[\d.]+$", parts[37]) else None
    return {"symbol": sym, "code": parts[2], "name": parts[1], "price": _f(parts[3]),
            "change_pct": _f(parts[ti + 2]), "turnover": to, "time": parts[ti]}


def wsts(f):
    page = f.get(WSTS_URL).text
    text = _txt(page)
    if "2026" not in text:
        raise Err("WSTS 无 2026 数据")
    title = (re.search(r"<title>([^<]+)</title>", page, re.I) or [None, "WSTS 预测"])[1].strip()
    nums = re.findall(r"\$([\d.]+)T", title)
    g = re.search(r"(\d+)\s+percent\s+in\s+2026[^.]*?USD\s+([\d.]+)\s+trillion", text, re.I)
    mem = re.search(r"Memory[^.]{0,140}?(\d+)\s+percent[^.]{0,140}?USD\s+([\d.]+)\s+trillion", text, re.I)
    lg = re.search(r"Logic[^.]{0,160}?(\d+)\s+percent\s+to\s+USD\s+([\d,]+)\s+billion", text, re.I)
    if not nums and not g:
        raise Err("WSTS 解析失败")
    a = text.find("WSTS organization has released")
    return {"title": title, "summary": text[a:a + 600] if a >= 0 else text[:600],
            "m26": f"${nums[0]}T" if nums else (f"${g.group(2)}T" if g else "—"),
            "m27": f"${nums[1]}T" if len(nums) > 1 else "—",
            "g26": f"+{g.group(1)}%" if g else "—",
            "mg": f"+{mem.group(1)}%" if mem else "—", "ms": f"${mem.group(2)}T" if mem else "—",
            "lg": f"+{lg.group(1)}%" if lg else "—", "ls": f"${lg.group(2)}B" if lg else "—"}


def _spot(page, cat):
    upd = re.search(r"Last Update\s*([0-9\-: ]+\(GMT\+8\))", page, re.I)
    stamp = upd.group(1).strip() if upd else ""
    out = []
    for row in re.findall(r"<tr>(.*?)</tr>", page, re.S):
        cells = re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)
        if len(cells) < 6:
            continue
        v = [_txt(c) for c in cells]
        if not v[0] or "updated on" in v[0].lower():
            continue
        high, low, avg, ch = (v[1], v[2], v[5], v[6]) if len(cells) >= 7 else (v[1], v[2], v[3], v[4])
        if not re.search(r"\d", avg):
            continue
        change, d = _chg(ch)
        out.append({"cat": cat, "item": v[0], "high": _f(high), "low": _f(low), "avg": _f(avg),
                    "change": change, "dir": d, "stamp": stamp})
    return out


def trendforce(f):
    items, updates, errs = [], {}, []
    for cat, url in (("DRAM", DRAM_URL), ("NAND", NAND_URL)):
        try:
            p = _spot(f.get(url).text, cat)
            if p:
                items += p
                updates[cat] = p[0]["stamp"]
            else:
                errs.append(f"{cat} 无有效行")
        except Exception as exc:  # noqa: BLE001
            errs.append(f"{cat}: {exc}")
    if not items:
        raise Err("；".join(errs) or "TrendForce 为空")
    return {"items": list({(i["cat"], i["item"]): i for i in items}.values()),
            "updates": updates, "errors": errs}


def em_sector(f):
    p = {"pn": 1, "pz": 300, "po": 1, "np": 1, "fltt": 2, "invt": 2, "fid": "f3",
         "fs": "m:90+t:2", "fields": "f2,f3,f12,f14"}
    rows = ((f.get(EM_SECTOR, params=p, headers={"Referer": "https://quote.eastmoney.com/"},
                   retries=1, timeout=6).json().get("data") or {}).get("diff")) or []
    for r in rows:
        if any(k in str(r.get("f14")) for k in ("半导体", "芯片", "集成电路")):
            return {"provider": "东方财富", "name": r.get("f14"), "code": r.get("f12"),
                    "change": _f(r.get("f3")), "note": ""}
    raise Err("东财板块无可用数据")


def tx_sector(f):
    text = f.get(TX_QUOTE + ",".join(c for c, _ in BOARDS),
                 headers={"Referer": "https://gu.qq.com/"}).content.decode("gbk", "ignore")
    qs = {}
    for m in re.finditer(r'v_([a-zA-Z0-9]+)="([^"]*)"', text):
        q = _parse(m.group(1), m.group(2).split("~"))
        if q:
            qs[q["symbol"]] = q
    for sym, name in BOARDS:
        q = qs.get(sym)
        if q and q.get("price"):
            return {"provider": "腾讯板块", "name": q["name"] or name, "code": q["code"],
                    "change": q["change_pct"], "note": "东财 push2 不可用，已自动切换"}
    raise Err("腾讯板块为空")


def sector(f):
    try:
        return em_sector(f)
    except Exception as e:  # noqa: BLE001
        d = tx_sector(f)
        d["note"] = f"东财 push2 不可用，已自动切换（{e}）"
        return d


def forecasts(f):
    codes = ",".join(f'"{c}"' for c, _, _ in STOCKS)
    p = {"reportName": "RPT_PUBLIC_OP_NEWPREDICT",
         "columns": "SECURITY_CODE,SECURITY_NAME_ABBR,NOTICE_DATE,REPORT_DATE,PREDICT_FINANCE,FORECAST_STATE,PREDICT_RATIO_LOWER,PREDICT_RATIO_UPPER",
         "pageNumber": 1, "pageSize": 400, "sortTypes": -1, "sortColumns": "NOTICE_DATE",
         "filter": f"(SECURITY_CODE in ({codes}))"}
    rows = ((f.get(EM_FORECAST, params=p).json().get("result") or {}).get("data")) or []
    if not rows:
        raise Err("东财业绩预告为空")
    grp = {}
    for r in rows:
        code = str(r.get("SECURITY_CODE"))
        key = (str(r.get("NOTICE_DATE"))[:10], str(r.get("REPORT_DATE"))[:10])
        if code not in grp or key > grp[code]["key"]:
            grp[code] = {"key": key, "rows": [r]}
        elif key == grp[code]["key"]:
            grp[code]["rows"].append(r)
    smap = {"increase": "预增", "reduction": "预减", "turnaround": "扭亏", "loss": "首亏",
            "continue_loss": "续亏", "uncertain": "不确定"}
    out = []
    for code, g in grp.items():
        r = next((x for x in g["rows"] if "归属于上市公司股东的净利润" in str(x.get("PREDICT_FINANCE"))), g["rows"][0])
        out.append({"code": code, "name": r.get("SECURITY_NAME_ABBR"), "report_date": g["key"][1],
                    "metric": r.get("PREDICT_FINANCE"),
                    "state": smap.get(str(r.get("FORECAST_STATE")), str(r.get("FORECAST_STATE"))),
                    "lower": _f(r.get("PREDICT_RATIO_LOWER")), "upper": _f(r.get("PREDICT_RATIO_UPPER"))})
    out.sort(key=lambda x: x["report_date"], reverse=True)
    return out


def quotes(f):
    syms = [s for s, _ in INDICES] + [_sym(c) for c, _, _ in STOCKS] + [s for s, _ in US]
    text = f.get(TX_QUOTE + ",".join(syms), headers={"Referer": "https://gu.qq.com/"}).content.decode("gbk", "ignore")
    out = []
    for m in re.finditer(r'v_([a-zA-Z0-9]+)="([^"]*)"', text):
        q = _parse(m.group(1), m.group(2).split("~"))
        if q:
            out.append(q)
    if not out:
        raise Err("腾讯行情为空")
    return out


def kline(f, symbol, days=90):
    try:
        p = f.get(f"{TX_KLINE}?param={symbol},day,,,{days},qfq",
                  headers={"Referer": "https://gu.qq.com/"}).json()
        b = ((p.get("data") or {}).get(symbol)) or {}
        out = [{"date": r[0], "close": _f(r[2]), "volume": _f(r[5])}
               for r in (b.get("qfqday") or b.get("day") or []) if len(r) >= 6]
        if out:
            return out
    except Exception:  # noqa: BLE001
        pass
    rows = f.get(SINA_KLINE, params={"symbol": symbol, "scale": 240, "ma": "no", "datalen": days},
                 headers={"Referer": "https://finance.sina.com.cn/"}).json()
    out = [{"date": r.get("day"), "close": _f(r.get("close")), "volume": _f(r.get("volume"))}
           for r in (rows or []) if r.get("day")]
    if not out:
        raise Err(f"{symbol} K线为空")
    return out


def sina_news(f):
    p = {"page": 1, "page_size": 40, "zhibo_id": 152, "tag_id": 0, "dire": "f", "dpc": 1, "type": 0}
    items = (((f.get(SINA_NEWS, params=p).json().get("result") or {}).get("data") or {}).get("feed") or {}).get("list") or []
    out = []
    for i in items:
        text = _txt(str(i.get("rich_text", "")))
        if text:
            out.append({"id": f"sina-{i.get('id')}", "source": "新浪", "title": text,
                        "time": str(i.get("create_time", "")), "url": "https://finance.sina.com.cn/7x24/"})
    if not out:
        raise Err("新浪快讯为空")
    return out


def em_news(f):
    p = {"client": "web", "biz": "web_news_col", "fastColumn": 102, "sortEnd": "", "pageSize": 40, "req_trace": "1"}
    items = ((f.get(EM_NEWS, params=p).json().get("data") or {}).get("fastNewsList")) or []
    out = []
    for i in items:
        text = _txt(str(i.get("summary") or i.get("title") or ""))
        if text:
            out.append({"id": f"em-{i.get('code')}", "source": "东财", "title": text,
                        "time": str(i.get("showTime", "")), "url": "https://kuaixun.eastmoney.com/"})
    if not out:
        raise Err("东财快讯为空")
    return out


def save_db(path, payload, ok, failed):
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    c = sqlite3.connect(path)
    try:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS snapshots(id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT,
          ok_sources TEXT, failed_sources TEXT, payload TEXT);
        CREATE TABLE IF NOT EXISTS quote_history(code TEXT, date TEXT, close REAL, volume REAL, PRIMARY KEY(code,date));
        CREATE TABLE IF NOT EXISTS news_items(id TEXT PRIMARY KEY, source TEXT, title TEXT, url TEXT, published_at TEXT);""")
        c.execute("INSERT INTO snapshots(created_at,ok_sources,failed_sources,payload) VALUES(?,?,?,?)",
                  (payload["generated_at"], str(ok), str(failed), json.dumps(payload, ensure_ascii=False)))
        for code, pts in (payload.get("klines") or {}).items():
            c.executemany("INSERT OR REPLACE INTO quote_history VALUES(?,?,?,?)",
                          [(code, p["date"], p["close"], p["volume"]) for p in pts])
        c.executemany("INSERT OR IGNORE INTO news_items VALUES(?,?,?,?,?)",
                      [(n["id"], n["source"], n["title"], n["url"], n["time"]) for n in payload.get("news", [])])
        c.commit()
    finally:
        c.close()


def _e(v):
    return html.escape("" if v is None else str(v), quote=True)


def _dc(v):
    return "up" if v > 0 else "down" if v < 0 else "flat"


def _spark(vals):
    if len(vals) < 2:
        return "<span class='mu'>—</span>"
    lo, hi = min(vals), max(vals)
    span = hi - lo or max(abs(hi) * .01, 1e-6)
    n, w, h = len(vals), 140, 34
    pts = " ".join(f"{1.5 + i * (w - 3) / (n - 1):.1f},{(h - 2) - (v - lo) / span * (h - 5):.1f}"
                   for i, v in enumerate(vals))
    col = "#ff5a5f" if vals[-1] >= vals[0] else "#26c281"
    return (f"<svg class='sp' viewBox='0 0 {w} {h}' preserveAspectRatio='none'>"
            f"<polyline points='{pts}' fill='none' stroke='{col}' stroke-width='1.6'/>"
            f"<circle cx='{w-1.5}' cy='{(h-2)-(vals[-1]-lo)/span*(h-5):.1f}' r='2' fill='{col}'/></svg>")


def render(p, out):
    w, tf, sec, fc = p.get("wsts") or {}, p.get("trendforce") or {}, p.get("sector"), p.get("forecasts") or []
    idx, us, items = p.get("indices") or [], p.get("us") or [], p.get("stock_items") or []
    kl, news = p.get("klines") or {}, p.get("news") or []
    ch = [_f(q.get("change_pct")) for q in p.get("stocks") or []]
    avg = sum(ch) / len(ch) if ch else 0
    up, down = sum(1 for x in ch if x > 0), sum(1 for x in ch if x < 0)

    chips = "".join(f"<span class='chip {'ok' if m['ok'] else 'bad'}'>{_e(m['label'])}<b>{'正常' if m['ok'] else '失败'}</b></span>"
                    for m in p["sources"].values())
    kpi = "".join(f"<div class='kpi'><div class='kl'>{_e(a)}</div><div class='kv {c}'>{_e(b)}</div><div class='kn'>{_e(d)}</div></div>"
                  for a, b, c, d in [
                      ("WSTS 2026 全球市场", w.get("m26", "—"), "ac", f"同比 {w.get('g26','—')}"),
                      ("WSTS 2027 预测", w.get("m27", "—"), "ac", "秋季预测"),
                      ("2026 Memory", w.get("ms", "—"), "up", f"同比 {w.get('mg','—')}"),
                      ("2026 Logic", w.get("ls", "—"), "up", f"同比 {w.get('lg','—')}"),
                      ("成分股平均涨跌", f"{avg:+.2f}%", _dc(avg), f"涨 {up} / 跌 {down}")])

    def qrow(q):
        c = _f(q.get("change_pct"))
        to = q.get("turnover")
        return (f"<tr><td class='nm'>{_e(q.get('name'))}</td><td class='mo'>{_e(q.get('code'))}</td>"
                f"<td class='n'>{_f(q.get('price')):,.2f}</td><td class='n {_dc(c)}'>{c:+.2f}%</td>"
                f"<td class='n mu'>{f'{to:.2f}%' if isinstance(to,(int,float)) else '—'}</td></tr>")

    def srow(it):
        q = it.get("quote") or {}
        c, closes = _f(q.get("change_pct")), [x["close"] for x in kl.get(it["code"], [])]
        rng = f"{(closes[-1]-closes[0])/closes[0]*100:+.1f}%" if len(closes) >= 2 and closes[0] else "—"
        rc = _dc((closes[-1] - closes[0]) / closes[0] * 100) if len(closes) >= 2 and closes[0] else "flat"
        return (f"<tr><td class='nm'>{_e(it['name'])}<span class='tag'>{_e(it['segment'])}</span></td><td class='mo'>{_e(it['code'])}</td>"
                f"<td class='n'>{_f(q.get('price')):,.2f}</td><td class='n {_dc(c)}'>{c:+.2f}%</td>"
                f"<td class='n {rc}'>{rng}</td><td>{_spark(closes)}</td></tr>")

    def spot(cat):
        rows = [x for x in tf.get("items", []) if x["cat"] == cat]
        if not rows:
            return "<div class='empty'>暂无数据</div>"
        return ("<table><thead><tr><th>品种</th><th class='n'>High</th><th class='n'>Low</th><th class='n'>均价</th><th class='n'>涨跌</th></tr></thead><tbody>"
                + "".join(f"<tr><td class='nm'>{_e(x['item'])}</td><td class='n'>{x['high']:,.2f}</td><td class='n'>{x['low']:,.2f}</td>"
                          f"<td class='n'>{x['avg']:,.3f}</td><td class='n {x['dir']}'>{x['change']:+.2f}%</td></tr>" for x in rows)
                + "</tbody></table>")

    def frow(x):
        ratio = f"{x['lower']:+.1f}%" if abs(x["upper"] - x["lower"]) < .001 else f"{x['lower']:+.1f}% ~ {x['upper']:+.1f}%"
        return (f"<tr><td class='nm'>{_e(x['name'])}<span class='tag p'>预测</span></td><td class='mo'>{_e(x['code'])}</td>"
                f"<td class='mo'>{_e(x['report_date'])}</td><td>{_e(x['metric'])}</td><td>{_e(x['state'])}</td>"
                f"<td class='n {_dc(x['lower'])}'>{ratio}</td></tr>")

    note = (f"{sec['provider']}「{sec['name']}」：{sec['change']:+.2f}%" +
            ("（东财接口不可用，已自动切换）" if sec.get("note") else "")) if sec else "板块数据不可用"
    warn = ""
    if p.get("failed_sources") or p.get("partial_notes"):
        warn = "<div class='warn'><b>本次失败/降级的数据源</b><ul>" + "".join(
            f"<li>{_e(x)}</li>" for x in p.get("failed_sources", []) + p.get("partial_notes", [])) + "</ul></div>"
    news_html = "".join(f"<li><span class='src'>{_e(n['source'])}</span><a href='{_e(n['url'])}' target='_blank'>{_e(n['title'])}</a>"
                        f"<em>{_e(n['time'][5:16])}</em></li>" for n in news[:40])
    gain = sorted([i for i in items if i.get("quote")], key=lambda i: -_f(i["quote"].get("change_pct")))
    losers = gain[-3:][::-1]
    fmt = lambda arr: "、".join(f"{i['name']} {_f(i['quote'].get('change_pct')):+.2f}%" for i in arr) or "—"

    css = """
:root{--bg:#080e1a;--pn:#0f1a2d;--bd:#1e3050;--tx:#e8eef8;--mu:#8aa0c0;--ac:#4cc9f0;--up:#ff5a5f;--dn:#26c281}
*{box-sizing:border-box}body{margin:0;background:radial-gradient(1100px 500px at 8% -8%,#13294b,transparent 60%),var(--bg);color:var(--tx);font:14px/1.55 -apple-system,"PingFang SC","Microsoft YaHei",sans-serif}
a{color:inherit;text-decoration:none}.wrap{max-width:1260px;margin:0 auto;padding:24px 18px 50px}
.hero{display:flex;justify-content:space-between;align-items:flex-end;gap:12px;flex-wrap:wrap}.brand{display:flex;gap:12px;align-items:center}
.logo{width:44px;height:44px;border-radius:12px;background:linear-gradient(135deg,#4cc9f0,#3a6ff7 60%,#7b2ff7);display:grid;place-items:center;font-weight:800;color:#04101f;font-size:20px}
h1{font-size:25px;margin:0}.sub,.stamp{color:var(--mu);font-size:12px}.chips{display:flex;flex-wrap:wrap;gap:7px;margin:14px 0 18px}
.chip{font-size:12px;padding:4px 10px;border:1px solid var(--bd);border-radius:99px;background:var(--pn);color:var(--mu)}.chip.ok b{color:var(--dn);margin-left:5px}.chip.bad b{color:var(--up);margin-left:5px}
.kpis{display:grid;grid-template-columns:repeat(5,1fr);gap:12px}.kpi{background:linear-gradient(180deg,#12203a,var(--pn));border:1px solid var(--bd);border-radius:14px;padding:14px 16px;position:relative;overflow:hidden}
.kpi:before{content:"";position:absolute;left:0;top:0;bottom:0;width:3px;background:linear-gradient(#4cc9f0,#7b2ff7)}.kl{font-size:12px;color:var(--mu)}.kv{font-size:25px;font-weight:700;margin:5px 0 2px}.kv.ac{color:var(--ac)}.kv.up{color:var(--up)}.kv.down{color:var(--dn)}.kn{font-size:12px;color:var(--mu)}
.card{background:linear-gradient(180deg,rgba(18,32,58,.92),rgba(15,26,45,.94));border:1px solid var(--bd);border-radius:14px;padding:16px 18px;margin-top:14px}
.card h2{font-size:15px;margin:0 0 10px;display:flex;gap:8px;align-items:center}.card h2:before{content:"";width:6px;height:6px;border-radius:50%;background:var(--ac);box-shadow:0 0 10px var(--ac)}
.g2{display:grid;grid-template-columns:1.3fr .7fr;gap:14px;margin-top:14px}.g2 .card{margin:0}.narr{color:#c8d6ea;font-size:13px}.narr b{color:#fff}
table{width:100%;border-collapse:collapse;font-size:13px}th{color:var(--mu);font-weight:500;font-size:12px;text-align:left;padding:7px 9px;border-bottom:1px solid var(--bd)}
td{padding:8px 9px;border-bottom:1px solid rgba(30,48,80,.55)}tr:last-child td{border-bottom:0}.n{text-align:right;font-variant-numeric:tabular-nums}
.up{color:var(--up)}.down{color:var(--dn)}.flat,.mu{color:var(--mu)}.mo{font:12px ui-monospace,Menlo,monospace;color:var(--mu)}.nm{font-weight:600}
.tag{font-size:10px;color:var(--mu);border:1px solid var(--bd);border-radius:5px;padding:0 5px;margin-left:6px;font-weight:400}.tag.p{color:#f5a623;border-color:#5c4520}
.sp{width:140px;height:34px}.t2{display:grid;grid-template-columns:1fr 1fr;gap:16px}.sh{font-size:12px;color:var(--mu);margin-bottom:8px}
.warn{border:1px solid #5c4520;background:#201a0e;color:#f0d49a;border-radius:12px;padding:10px 14px;font-size:12.5px;margin-top:14px}.warn ul{margin:6px 0 0;padding-left:18px}
ul.news{list-style:none;margin:8px 0 0;padding:0;max-height:440px;overflow:auto}ul.news li{display:flex;gap:9px;padding:8px 2px;border-bottom:1px solid rgba(30,48,80,.5);font-size:13px}ul.news a{flex:1}ul.news em{font-style:normal;color:var(--mu);font-size:11px}
.src{font-size:10px;padding:0 6px;border-radius:4px;background:#132b45;color:#9fd7ff;height:18px;line-height:18px}.empty{color:var(--mu);padding:12px}
footer{margin-top:22px;color:#6f86a6;font-size:12px;border-top:1px solid var(--bd);padding-top:12px}
@media(max-width:1000px){.kpis{grid-template-columns:repeat(2,1fr)}.g2,.t2{grid-template-columns:1fr}}
"""
    doc = f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>半导体产业情报看板</title><style>{css}</style></head><body><div class="wrap">
<div class="hero"><div class="brand"><div class="logo">S</div><div><h1>半导体产业情报看板</h1>
<div class="sub">WSTS · TrendForce 现货 · 业绩预告 · 腾讯行情与 90 日 K 线 · 新浪/东财快讯</div></div></div>
<div class="stamp">数据更新时间<br><b>{_e(p['generated_at'])}</b></div></div>
<div class="chips">{chips}</div><section class="kpis">{kpi}</section>{warn}
<div class="g2"><div class="card"><h2>WSTS 最新展望</h2><div class="narr">{_e(w.get('summary') or '暂无数据')}</div>
<div class="sh" style="margin-top:8px">来源：WSTS 官方新闻稿 · {_e(w.get('title',''))}</div></div>
<div class="card"><h2>半导体板块与成分股</h2><div class="sh">{_e(note)}</div><div class="narr">
<b>平均涨跌：</b><span class="{_dc(avg)}">{avg:+.2f}%</span><br><b>上涨 / 下跌：</b>{up} / {down}<br>
<b>领涨：</b>{_e(fmt(gain[:3]))}<br><b>领跌：</b>{_e(fmt(losers))}</div></div></div>
<div class="card"><h2>指数与海外同业</h2><table><thead><tr><th>名称</th><th>代码</th><th class="n">现价</th><th class="n">涨跌幅</th><th class="n">换手率</th></tr></thead>
<tbody>{''.join(qrow(q) for q in idx + us) or "<tr><td colspan='5' class='empty'>暂无数据</td></tr>"}</tbody></table></div>
<div class="card"><h2>半导体观察池 · 行情与 90 日走势</h2><table><thead><tr><th>名称 / 环节</th><th>代码</th><th class="n">现价</th><th class="n">今日涨跌</th><th class="n">90日区间</th><th>走势</th></tr></thead>
<tbody>{''.join(srow(i) for i in items) or "<tr><td colspan='6' class='empty'>暂无数据</td></tr>"}</tbody></table></div>
<div class="card"><h2>TrendForce 现货价格</h2><div class="sh">DRAM 更新：{_e(tf.get('updates',{}).get('DRAM','—'))}　|　NAND 更新：{_e(tf.get('updates',{}).get('NAND','—'))}</div>
<div class="t2"><div><div class="sh">DRAM Spot</div>{spot('DRAM')}</div><div><div class="sh">NAND Flash Spot</div>{spot('NAND')}</div></div></div>
<div class="card"><h2>东财业绩预告（预测值）</h2><table><thead><tr><th>名称</th><th>代码</th><th>报告期</th><th>指标</th><th>类型</th><th class="n">同比变动</th></tr></thead>
<tbody>{''.join(frow(x) for x in fc) or "<tr><td colspan='6' class='empty'>暂无数据</td></tr>"}</tbody></table></div>
<div class="card"><h2>最新快讯（新浪 / 东财）</h2><ul class="news">{news_html or "<li class='empty'>暂无快讯</li>"}</ul></div>
<footer>公开接口自动采集，仅用于产业研究与技术演示，不构成投资建议。WSTS 为官方口径；TrendForce 为现货报价；业绩预告为东方财富预测口径，最终以公司公告为准。</footer>
</div></body></html>"""
    os.makedirs(out, exist_ok=True)
    path = os.path.join(out, "index.html")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(doc)
    return path


def run_update(db_path, out_dir, timeout=15.0):
    print(f"[1/3] 采集公开数据（timeout={timeout}s）")
    f, rec, notes = Fetcher(timeout), {}, []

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

    w = grab("wsts", "WSTS", lambda: wsts(f))
    tf = grab("trendforce", "TrendForce 现货", lambda: trendforce(f))
    try:
        sec = sector(f)
        rec["sector"] = {"label": f"半导体板块（{sec['provider']}）", "ok": True, "error": ""}
        print(f"  [正常] 半导体板块：{sec['name']}")
        if sec.get("note"):
            notes.append(sec["note"])
            print(f"  [降级] {sec['note']}")
    except Exception as exc:  # noqa: BLE001
        sec = None
        rec["sector"] = {"label": "半导体板块", "ok": False, "error": str(exc)}
        print(f"  [失败] 半导体板块: {exc}")
    fc = grab("forecasts", "东财业绩预告", lambda: forecasts(f)) or []
    qs = grab("quotes", "腾讯行情", lambda: quotes(f)) or []
    kls, kerr = {}, []
    for code, name, _ in STOCKS:
        try:
            kls[code] = kline(f, _sym(code))
        except Exception as exc:  # noqa: BLE001
            kerr.append(f"{name}: {exc}")
        time.sleep(0.1)
    rec["kline"] = {"label": "90日K线", "ok": bool(kls), "error": "" if kls else "全部失败"}
    print(f"  [{'降级' if kerr else '正常'}] 90日K线 成功 {len(kls)} 只" + (f"，失败 {len(kerr)} 只" if kerr else ""))
    sn = grab("sina_news", "新浪快讯", lambda: sina_news(f)) or []
    en = grab("em_news", "东财快讯", lambda: em_news(f)) or []
    if kerr:
        notes.append(f"90日K线部分失败（{len(kerr)}/{len(STOCKS)}）：" + "；".join(kerr[:3]))
    if (tf or {}).get("errors"):
        notes.append("TrendForce 子页：" + "；".join(tf["errors"]))

    by = {q["symbol"]: q for q in qs}
    items = [{"code": c, "name": (by.get(_sym(c)) or {}).get("name") or n, "segment": s, "quote": by.get(_sym(c))}
             for c, n, s in STOCKS]
    seen, news = set(), []
    for x in sn + en:
        if x["title"] not in seen:
            seen.add(x["title"])
            news.append(x)
    news.sort(key=lambda x: x["time"], reverse=True)

    payload = {"generated_at": datetime.now(CST).strftime("%Y-%m-%d %H:%M:%S"), "wsts": w,
               "trendforce": tf, "sector": sec, "forecasts": fc,
               "indices": [by[s] for s, _ in INDICES if s in by], "us": [by[s] for s, _ in US if s in by],
               "stocks": [i["quote"] for i in items if i["quote"]], "stock_items": items, "klines": kls,
               "news": news, "sources": {k: {"label": v["label"], "ok": v["ok"], "error": v["error"]} for k, v in rec.items()}}
    ok = [v["label"] for v in rec.values() if v["ok"]]
    payload["failed_sources"] = [f"{v['label']}：{v['error']}" for v in rec.values() if not v["ok"]]
    payload["partial_notes"] = notes

    print("[2/3] 写入 SQLite")
    try:
        save_db(db_path, payload, ok, payload["failed_sources"])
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
    for line in payload["failed_sources"] + notes:
        print(f"  [提示] {line}")
    print(f"  成功 {len(ok)} / 失败 {len(payload['failed_sources'])}；快讯 {len(news)} 条；成分股 {len(payload['stocks'])} 只")
    return 0
