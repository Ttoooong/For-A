"""半导体产业情报看板：抓取公开数据并生成静态站点。"""

from __future__ import annotations

import html
import json
import os
import re
import sqlite3
import time
from datetime import datetime, timedelta, timezone

import requests

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")
CST = timezone(timedelta(hours=8))
STOCKS = [("688981", "中芯国际", "晶圆代工"), ("002371", "北方华创", "设备"),
          ("603501", "豪威集团", "CIS/模拟"), ("603986", "兆易创新", "存储/MCU"),
          ("688012", "中微公司", "刻蚀"), ("688008", "澜起科技", "内存接口"),
          ("688126", "沪硅产业", "硅片"), ("688347", "华虹公司", "晶圆代工"),
          ("600584", "长电科技", "封测"), ("002156", "通富微电", "封测"),
          ("300661", "圣邦股份", "模拟"), ("300782", "卓胜微", "射频"),
          ("300223", "北京君正", "存储/SoC"), ("600460", "士兰微", "功率"),
          ("600745", "闻泰科技", "功率/ODM"), ("600703", "三安光电", "化合物"),
          ("688072", "拓荆科技", "薄膜"), ("688082", "盛美上海", "清洗"),
          ("300666", "江丰电子", "靶材"), ("688120", "华海清科", "CMP")]
INDICES = [("sh000001", "上证指数"), ("sz399006", "创业板指"), ("sh000688", "科创50")]
US = [("usNVDA", "英伟达"), ("usAMD", "超威半导体"), ("usTSM", "台积电"),
      ("usMU", "美光科技"), ("usAVGO", "博通")]
BOARDS = [("pt02GN2116", "半导体产业"), ("pt02003891", "芯片概念")]
URLS = {
    "wsts": "https://www.wsts.org/76/Global-Semiconductor-Market-More-Than-Doubles-to-18T-in-2026-Projected-to-Reach-26T-in-2027",
    "dram": "https://www.trendforce.com/price/dram/dram_spot",
    "nand": "https://www.trendforce.com/price/flash/flash_spot",
    "em_sector": "https://push2.eastmoney.com/api/qt/clist/get",
    "em_fc": "https://datacenter-web.eastmoney.com/api/data/v1/get",
    "em_news": "https://np-listapi.eastmoney.com/comm/web/getFastNewsList",
    "sina_news": "https://zhibo.sina.com.cn/api/zhibo/feed",
    "tx_q": "https://qt.gtimg.cn/q=",
    "tx_k": "https://proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get",
    "sina_k": "https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/CN_MarketData.getKLineData",
}


class Err(RuntimeError):
    pass


def fetch(url, **kw):
    retries = kw.pop("retries", 2)
    timeout = kw.pop("timeout", 15)
    headers = {"User-Agent": UA, "Accept": "*/*", **kw.pop("headers", {})}
    last = None
    for i in range(retries):
        try:
            r = requests.get(url, timeout=timeout, headers=headers, **kw)
            if r.status_code >= 400:
                raise Err(f"HTTP {r.status_code}")
            return r
        except Exception as exc:  # noqa: BLE001
            last = exc
            time.sleep(0.5 * (i + 1))
    raise Err(f"{url.split('/')[2]}: {last}")


def fnum(v, d=0.0):
    try:
        t = str(v).replace(",", "").strip()
        return d if not t or t in {"-", "--", "—"} else float(t)
    except (TypeError, ValueError):
        return d


def text(raw):
    raw = re.sub(r"<(script|style).*?</\1>", " ", raw, flags=re.S | re.I)
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", raw))).strip()


def pct(s):
    m = re.search(r"(-?[\d.]+)\s*%", s)
    if not m:
        return 0.0
    v = float(m.group(1))
    return -abs(v) if ("▼" in s or "down" in s.lower()) else abs(v) if ("▲" in s or "up" in s.lower()) else v


def sym(code):
    return code if code.startswith(("sh", "sz", "us")) else ("sh" if code[0] in "69" else "sz") + code


def parse_q(s, parts):
    if len(parts) < 35:
        return None
    ti = next((i for i, p in enumerate(parts) if re.match(r"^(\d{14}|\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})$", p)), None)
    if ti is None or len(parts) <= ti + 4:
        return None
    return {"symbol": s, "code": parts[2], "name": parts[1], "price": fnum(parts[3]),
            "change": fnum(parts[ti + 2]), "turnover": fnum(parts[37]) if len(parts) > 38 else None}


def get_wsts():
    page = fetch(URLS["wsts"]).text
    t = text(page)
    title = (re.search(r"<title>([^<]+)</title>", page, re.I) or [None, "WSTS"])[1].strip()
    nums = re.findall(r"\$([\d.]+)T", title)
    g = re.search(r"(\d+)\s+percent\s+in\s+2026[^.]*?USD\s+([\d.]+)\s+trillion", t, re.I)
    mem = re.search(r"Memory[^.]{0,140}?(\d+)\s+percent[^.]{0,140}?USD\s+([\d.]+)\s+trillion", t, re.I)
    lg = re.search(r"Logic[^.]{0,160}?(\d+)\s+percent\s+to\s+USD\s+([\d,]+)\s+billion", t, re.I)
    if not nums and not g:
        raise Err("WSTS 解析失败")
    a = t.find("WSTS organization has released")
    return {"title": title, "summary": t[a:a + 500] if a >= 0 else t[:500],
            "m26": f"${nums[0]}T" if nums else (f"${g.group(2)}T" if g else "—"),
            "m27": f"${nums[1]}T" if len(nums) > 1 else "—", "g26": f"+{g.group(1)}%" if g else "—",
            "mg": f"+{mem.group(1)}%" if mem else "—", "ms": f"${mem.group(2)}T" if mem else "—",
            "lg": f"+{lg.group(1)}%" if lg else "—", "ls": f"${lg.group(2)}B" if lg else "—"}


def get_spot(cat, url):
    page = fetch(url).text
    upd = re.search(r"Last Update\s*([0-9\-: ]+\(GMT\+8\))", page, re.I)
    stamp = upd.group(1).strip() if upd else ""
    out = []
    for row in re.findall(r"<tr>(.*?)</tr>", page, re.S):
        cells = [text(c) for c in re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)]
        if len(cells) < 6 or not cells[0] or "updated on" in cells[0].lower():
            continue
        hi, lo, avg, ch = (cells[1], cells[2], cells[5], cells[6]) if len(cells) >= 7 else (cells[1], cells[2], cells[3], cells[4])
        if re.search(r"\d", avg):
            out.append({"cat": cat, "item": cells[0], "high": fnum(hi), "low": fnum(lo), "avg": fnum(avg), "chg": pct(ch), "stamp": stamp})
    return out


def get_trendforce():
    items, errs, upd = [], [], {}
    for cat, key in (("DRAM", "dram"), ("NAND", "nand")):
        try:
            p = get_spot(cat, URLS[key])
            if p:
                items += p
                upd[cat] = p[0]["stamp"]
            else:
                errs.append(f"{cat} 无有效行")
        except Exception as e:  # noqa: BLE001
            errs.append(f"{cat}: {e}")
    if not items:
        raise Err("；".join(errs) or "TrendForce 为空")
    return {"items": list({(i["cat"], i["item"]): i for i in items}.values()), "upd": upd, "errs": errs}


def get_sector():
    try:
        p = {"pn": 1, "pz": 300, "po": 1, "np": 1, "fltt": 2, "invt": 2, "fid": "f3",
             "fs": "m:90+t:2", "fields": "f2,f3,f12,f14"}
        rows = ((fetch(URLS["em_sector"], params=p, headers={"Referer": "https://quote.eastmoney.com/"},
                       retries=1, timeout=6).json().get("data") or {}).get("diff")) or []
        for r in rows:
            if any(k in str(r.get("f14")) for k in ("半导体", "芯片", "集成电路")):
                return {"provider": "东方财富", "name": r["f14"], "chg": fnum(r.get("f3")), "note": ""}
        raise Err("无匹配板块")
    except Exception as e:  # noqa: BLE001
        t = fetch(URLS["tx_q"] + ",".join(c for c, _ in BOARDS), headers={"Referer": "https://gu.qq.com/"}).content.decode("gbk", "ignore")
        qs = {}
        for m in re.finditer(r'v_([a-zA-Z0-9]+)="([^"]*)"', t):
            q = parse_q(m.group(1), m.group(2).split("~"))
            if q:
                qs[q["symbol"]] = q
        for s, name in BOARDS:
            if qs.get(s) and qs[s]["price"]:
                return {"provider": "腾讯板块", "name": qs[s]["name"] or name, "chg": qs[s]["change"],
                        "note": f"东财 push2 不可用，已自动切换（{e}）"}
        raise Err("腾讯板块为空")


def get_forecasts():
    codes = ",".join(f'"{c}"' for c, _, _ in STOCKS)
    p = {"reportName": "RPT_PUBLIC_OP_NEWPREDICT",
         "columns": "SECURITY_CODE,SECURITY_NAME_ABBR,REPORT_DATE,PREDICT_FINANCE,FORECAST_STATE,PREDICT_RATIO_LOWER,PREDICT_RATIO_UPPER",
         "pageNumber": 1, "pageSize": 400, "sortTypes": -1, "sortColumns": "REPORT_DATE",
         "filter": f"(SECURITY_CODE in ({codes}))"}
    rows = ((fetch(URLS["em_fc"], params=p).json().get("result") or {}).get("data")) or []
    if not rows:
        raise Err("业绩预告为空")
    m = {"increase": "预增", "reduction": "预减", "turnaround": "扭亏", "loss": "首亏", "continue_loss": "续亏"}
    seen, out = set(), []
    for r in sorted(rows, key=lambda x: str(x.get("REPORT_DATE")), reverse=True):
        c = r["SECURITY_CODE"]
        if c in seen:
            continue
        seen.add(c)
        out.append({"code": c, "name": r.get("SECURITY_NAME_ABBR"), "period": str(r.get("REPORT_DATE"))[:10],
                    "metric": r.get("PREDICT_FINANCE"), "state": m.get(str(r.get("FORECAST_STATE")), "—"),
                    "lo": fnum(r.get("PREDICT_RATIO_LOWER")), "hi": fnum(r.get("PREDICT_RATIO_UPPER"))})
    return out


def get_quotes():
    syms = [s for s, _ in INDICES] + [sym(c) for c, _, _ in STOCKS] + [s for s, _ in US]
    t = fetch(URLS["tx_q"] + ",".join(syms), headers={"Referer": "https://gu.qq.com/"}).content.decode("gbk", "ignore")
    out = [q for m in re.finditer(r'v_([a-zA-Z0-9]+)="([^"]*)"', t) if (q := parse_q(m.group(1), m.group(2).split("~")))]
    if not out:
        raise Err("腾讯行情为空")
    return out


def get_kline(s, days=90):
    try:
        p = fetch(f"{URLS['tx_k']}?param={s},day,,,{days},qfq", headers={"Referer": "https://gu.qq.com/"}).json()
        b = ((p.get("data") or {}).get(s)) or {}
        out = [{"date": r[0], "close": fnum(r[2])} for r in (b.get("qfqday") or b.get("day") or []) if len(r) >= 6]
        if out:
            return out
    except Exception:  # noqa: BLE001
        pass
    rows = fetch(URLS["sina_k"], params={"symbol": s, "scale": 240, "ma": "no", "datalen": days},
                 headers={"Referer": "https://finance.sina.com.cn/"}).json()
    out = [{"date": r.get("day"), "close": fnum(r.get("close"))} for r in rows or [] if r.get("day")]
    if not out:
        raise Err(f"{s} K线为空")
    return out


def get_sina_news():
    p = {"page": 1, "page_size": 40, "zhibo_id": 152, "tag_id": 0, "dire": "f", "dpc": 1, "type": 0}
    items = (((fetch(URLS["sina_news"], params=p).json().get("result") or {}).get("data") or {}).get("feed") or {}).get("list") or []
    out = []
    for i in items:
        t = text(str(i.get("rich_text", "")))
        if t:
            out.append({"source": "新浪", "title": t, "time": str(i.get("create_time", "")), "url": "https://finance.sina.com.cn/7x24/"})
    if not out:
        raise Err("新浪快讯为空")
    return out


def get_em_news():
    p = {"client": "web", "biz": "web_news_col", "fastColumn": 102, "sortEnd": "", "pageSize": 40, "req_trace": "1"}
    items = ((fetch(URLS["em_news"], params=p).json().get("data") or {}).get("fastNewsList")) or []
    out = []
    for i in items:
        t = text(str(i.get("summary") or i.get("title") or ""))
        if t:
            out.append({"source": "东财", "title": t, "time": str(i.get("showTime", "")), "url": "https://kuaixun.eastmoney.com/"})
    if not out:
        raise Err("东财快讯为空")
    return out


def e(v):
    return html.escape("" if v is None else str(v), quote=True)


def dc(v):
    return "up" if v > 0 else "down" if v < 0 else "flat"


def spark(vals):
    if len(vals) < 2:
        return "—"
    lo, hi = min(vals), max(vals)
    span = hi - lo or max(abs(hi) * .01, 1e-6)
    n = len(vals)
    pts = " ".join(f"{i / (n - 1) * 138:.1f},{32 - (v - lo) / span * 28:.1f}" for i, v in enumerate(vals))
    col = "#ff5a5f" if vals[-1] >= vals[0] else "#26c281"
    return f"<svg width='140' height='34' viewBox='0 0 140 34' preserveAspectRatio='none'><polyline points='{pts}' fill='none' stroke='{col}' stroke-width='1.6'/></svg>"


def render(p, out):
    w, tf, sec, fc = p.get("wsts") or {}, p.get("trendforce") or {}, p.get("sector"), p.get("forecasts") or []
    qs, items, news = p.get("quote_map", {}), p.get("stock_items") or [], p.get("news") or []
    kl = p.get("klines") or {}
    ch = [q["change"] for q in p.get("stocks") or []]
    avg = sum(ch) / len(ch) if ch else 0
    chips = "".join(f"<span class='chip {'ok' if m['ok'] else 'bad'}'>{e(m['label'])}<b>{'正常' if m['ok'] else '失败'}</b></span>" for m in p["sources"].values())
    kpi = "".join(f"<div class='kpi'><div class='kl'>{e(a)}</div><div class='kv {c}'>{e(b)}</div><div class='kn'>{e(d)}</div></div>" for a, b, c, d in [
        ("WSTS 2026 市场", w.get("m26", "—"), "ac", f"同比 {w.get('g26','—')}"), ("WSTS 2027 预测", w.get("m27", "—"), "ac", "秋季预测"),
        ("2026 Memory", w.get("ms", "—"), "up", f"同比 {w.get('mg','—')}"), ("2026 Logic", w.get("ls", "—"), "up", f"同比 {w.get('lg','—')}"),
        ("成分股平均", f"{avg:+.2f}%", dc(avg), f"涨 {sum(1 for x in ch if x>0)} / 跌 {sum(1 for x in ch if x<0)}")])

    def qr(q):
        return (f"<tr><td class='nm'>{e(q['name'])}</td><td class='mo'>{e(q['code'])}</td><td class='n'>{q['price']:,.2f}</td>"
                f"<td class='n {dc(q['change'])}'>{q['change']:+.2f}%</td></tr>")

    def sr(it):
        q = it.get("quote") or {}
        closes = [x["close"] for x in kl.get(it["code"], [])]
        rng = f"{(closes[-1]/closes[0]-1)*100:+.1f}%" if len(closes) > 1 and closes[0] else "—"
        return (f"<tr><td class='nm'>{e(it['name'])}<span class='tag'>{e(it['seg'])}</span></td><td class='mo'>{e(it['code'])}</td>"
                f"<td class='n'>{q.get('price', 0):,.2f}</td><td class='n {dc(q.get('change',0))}'>{q.get('change',0):+.2f}%</td>"
                f"<td class='n {dc((closes[-1]/closes[0]-1)*100 if len(closes)>1 and closes[0] else 0)}'>{rng}</td><td>{spark(closes)}</td></tr>")

    def sp(cat):
        rows = [x for x in tf.get("items", []) if x["cat"] == cat]
        if not rows:
            return "<div class='empty'>暂无数据</div>"
        return ("<table><thead><tr><th>品种</th><th class='n'>High</th><th class='n'>Low</th><th class='n'>均价</th><th class='n'>涨跌</th></tr></thead><tbody>"
                + "".join(f"<tr><td>{e(x['item'])}</td><td class='n'>{x['high']:,.2f}</td><td class='n'>{x['low']:,.2f}</td>"
                          f"<td class='n'>{x['avg']:,.3f}</td><td class='n {dc(x['chg'])}'>{x['chg']:+.2f}%</td></tr>" for x in rows) + "</tbody></table>")

    def fr(x):
        r = f"{x['lo']:+.1f}%" if abs(x["hi"] - x["lo"]) < .001 else f"{x['lo']:+.1f}% ~ {x['hi']:+.1f}%"
        return (f"<tr><td class='nm'>{e(x['name'])}</td><td class='mo'>{e(x['code'])}</td><td class='mo'>{e(x['period'])}</td>"
                f"<td>{e(x['metric'])}</td><td>{e(x['state'])}</td><td class='n {dc(x['lo'])}'>{r}</td></tr>")

    note = (f"{sec['provider']}「{sec['name']}」：{sec['chg']:+.2f}%" + ("（东财接口不可用，已自动切换）" if sec.get("note") else "")) if sec else "板块数据不可用"
    warn = ""
    if p["failed_sources"] or p["partial_notes"]:
        warn = "<div class='warn'><b>失败 / 降级的数据源</b><ul>" + "".join(f"<li>{e(x)}</li>" for x in p["failed_sources"] + p["partial_notes"]) + "</ul></div>"
    news_html = "".join(f"<li><span class='src'>{e(n['source'])}</span><a href='{e(n['url'])}' target='_blank'>{e(n['title'])}</a><em>{e(n['time'][5:16])}</em></li>" for n in news[:40])
    css = """*{box-sizing:border-box}body{margin:0;background:#080e1a;color:#e8eef8;font:14px/1.6 -apple-system,"PingFang SC","Microsoft YaHei",sans-serif}
.wrap{max-width:1240px;margin:auto;padding:22px 16px 46px}a{color:inherit;text-decoration:none}h1{font-size:24px;margin:0}.hdr{display:flex;justify-content:space-between;gap:10px;flex-wrap:wrap;align-items:flex-end}
.sub,.stamp{font-size:12px;color:#8aa0c0}.chips{display:flex;flex-wrap:wrap;gap:6px;margin:12px 0 16px}.chip{font-size:12px;padding:3px 9px;border:1px solid #1e3050;border-radius:99px;background:#0f1a2d;color:#8aa0c0}.chip b{margin-left:5px}.chip.ok b{color:#26c281}.chip.bad b{color:#ff5a5f}
.kpis{display:grid;grid-template-columns:repeat(5,1fr);gap:10px}.kpi{background:#111c30;border:1px solid #1e3050;border-left:3px solid #4cc9f0;border-radius:10px;padding:12px}.kl{font-size:12px;color:#8aa0c0}.kv{font-size:23px;font-weight:700;margin:4px 0}.kv.ac{color:#4cc9f0}.kv.up{color:#ff5a5f}.kv.down{color:#26c281}.kn{font-size:12px;color:#8aa0c0}
.card{background:#0f1a2d;border:1px solid #1e3050;border-radius:12px;padding:14px 16px;margin-top:12px}.card h2{font-size:15px;margin:0 0 8px;color:#cfe6ff}
.g2{display:grid;grid-template-columns:1.3fr .7fr;gap:12px}.g2 .card{margin:0}.narr{font-size:13px;color:#c8d6ea}
table{width:100%;border-collapse:collapse;font-size:13px}th{font-size:12px;color:#8aa0c0;font-weight:500;text-align:left;padding:6px 8px;border-bottom:1px solid #1e3050}
td{padding:7px 8px;border-bottom:1px solid #16253d}.n{text-align:right;font-variant-numeric:tabular-nums}.nm{font-weight:600}.mo{font:12px ui-monospace,monospace;color:#8aa0c0}
.up{color:#ff5a5f}.down{color:#26c281}.flat{color:#8aa0c0}.tag{font-size:10px;color:#8aa0c0;border:1px solid #1e3050;border-radius:4px;padding:0 4px;margin-left:5px;font-weight:400}
.t2{display:grid;grid-template-columns:1fr 1fr;gap:14px}.sh{font-size:12px;color:#8aa0c0;margin-bottom:6px}.warn{border:1px solid #5c4520;background:#201a0e;color:#f0d49a;border-radius:10px;padding:9px 12px;font-size:12.5px;margin-top:12px}.warn ul{margin:5px 0 0;padding-left:17px}
ul.news{list-style:none;margin:6px 0 0;padding:0;max-height:430px;overflow:auto}ul.news li{display:flex;gap:8px;padding:7px 2px;border-bottom:1px solid #16253d;font-size:13px}ul.news a{flex:1}ul.news em{font-style:normal;font-size:11px;color:#8aa0c0}
.src{font-size:10px;padding:0 5px;border-radius:4px;background:#132b45;color:#9fd7ff;height:17px;line-height:17px}.empty{color:#8aa0c0;padding:10px}
footer{margin-top:20px;color:#6f86a6;font-size:12px;border-top:1px solid #1e3050;padding-top:10px}@media(max-width:900px){.kpis{grid-template-columns:repeat(2,1fr)}.g2,.t2{grid-template-columns:1fr}}"""
    doc = f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>半导体产业情报看板</title><style>{css}</style></head><body><div class="wrap">
<div class="hdr"><div><h1>半导体产业情报看板</h1><div class="sub">WSTS · TrendForce 现货 · 业绩预告 · 腾讯行情与 90 日 K 线 · 新浪/东财快讯</div></div><div class="stamp">更新时间<br><b>{e(p['generated_at'])}</b></div></div>
<div class="chips">{chips}</div><section class="kpis">{kpi}</section>{warn}
<div class="g2" style="margin-top:12px"><div class="card"><h2>WSTS 最新展望</h2><div class="narr">{e(w.get('summary') or '暂无数据')}</div><div class="sh" style="margin-top:6px">来源：WSTS 官方新闻稿</div></div>
<div class="card"><h2>半导体板块与成分股</h2><div class="sh">{e(note)}</div><div class="narr"><b>平均涨跌：</b><span class="{dc(avg)}">{avg:+.2f}%</span><br><b>上涨 / 下跌：</b>{sum(1 for x in ch if x>0)} / {sum(1 for x in ch if x<0)}<br><b>领涨：</b>{e('、'.join(f"{i['name']} {(i.get('quote') or {}).get('change',0):+.2f}%" for i in sorted(items,key=lambda i:-(i.get('quote') or {}).get('change',0))[:3]))}</div></div></div>
<div class="card"><h2>指数与海外同业</h2><table><thead><tr><th>名称</th><th>代码</th><th class="n">现价</th><th class="n">涨跌幅</th></tr></thead><tbody>{''.join(qr(q) for q in p.get('indices',[])+p.get('us',[])) or "<tr><td colspan='4' class='empty'>暂无数据</td></tr>"}</tbody></table></div>
<div class="card"><h2>半导体观察池 · 行情与 90 日走势</h2><table><thead><tr><th>名称 / 环节</th><th>代码</th><th class="n">现价</th><th class="n">今日涨跌</th><th class="n">90日区间</th><th>走势</th></tr></thead><tbody>{''.join(sr(i) for i in items) or "<tr><td colspan='6' class='empty'>暂无数据</td></tr>"}</tbody></table></div>
<div class="card"><h2>TrendForce 现货</h2><div class="sh">DRAM 更新：{e(tf.get('upd',{}).get('DRAM','—'))}　|　NAND 更新：{e(tf.get('upd',{}).get('NAND','—'))}</div><div class="t2"><div>{sp('DRAM')}</div><div>{sp('NAND')}</div></div></div>
<div class="card"><h2>东财业绩预告（预测值）</h2><table><thead><tr><th>名称</th><th>代码</th><th>报告期</th><th>指标</th><th>类型</th><th class="n">同比变动</th></tr></thead><tbody>{''.join(fr(x) for x in fc) or "<tr><td colspan='6' class='empty'>暂无数据</td></tr>"}</tbody></table></div>
<div class="card"><h2>最新快讯（新浪 / 东财）</h2><ul class="news">{news_html or "<li class='empty'>暂无快讯</li>"}</ul></div>
<footer>公开接口自动采集，仅用于产业研究与技术演示，不构成投资建议。业绩预告为东方财富预测口径，最终以公司公告为准。</footer></div></body></html>"""
    os.makedirs(out, exist_ok=True)
    path = os.path.join(out, "index.html")
    open(path, "w", encoding="utf-8").write(doc)
    return path


def run_update(db_path, out_dir, timeout=15.0):
    print(f"[1/3] 采集公开数据（timeout={timeout}s）")
    rec, notes, data = {}, [], {}

    def grab(key, label, fn):
        t = time.monotonic()
        try:
            data[key] = fn()
            rec[key] = {"label": label, "ok": True, "error": ""}
            print(f"  [正常] {label} ({time.monotonic()-t:.1f}s)")
        except Exception as exc:  # noqa: BLE001
            data[key] = None
            rec[key] = {"label": label, "ok": False, "error": str(exc)}
            print(f"  [失败] {label}: {exc}")

    grab("wsts", "WSTS", get_wsts)
    grab("trendforce", "TrendForce 现货", get_trendforce)
    try:
        data["sector"] = get_sector()
        rec["sector"] = {"label": f"半导体板块（{data['sector']['provider']}）", "ok": True, "error": ""}
        print(f"  [正常] 半导体板块：{data['sector']['name']}")
        if data["sector"].get("note"):
            notes.append(data["sector"]["note"])
            print(f"  [降级] {data['sector']['note']}")
    except Exception as exc:  # noqa: BLE001
        data["sector"] = None
        rec["sector"] = {"label": "半导体板块", "ok": False, "error": str(exc)}
        print(f"  [失败] 半导体板块: {exc}")
    grab("forecasts", "东财业绩预告", get_forecasts)
    grab("quotes", "腾讯行情", get_quotes)
    kls, kerr = {}, []
    for code, name, _ in STOCKS:
        try:
            kls[code] = get_kline(sym(code))
        except Exception as exc:  # noqa: BLE001
            kerr.append(f"{name}: {exc}")
        time.sleep(0.1)
    data["klines"] = kls
    rec["kline"] = {"label": "90日K线", "ok": bool(kls), "error": "" if kls else "全部失败"}
    print(f"  [{'降级' if kerr else '正常'}] 90日K线 成功 {len(kls)} 只" + (f"，失败 {len(kerr)} 只" if kerr else ""))
    grab("sina_news", "新浪快讯", get_sina_news)
    grab("em_news", "东财快讯", get_em_news)
    if kerr:
        notes.append(f"90日K线部分失败（{len(kerr)}/{len(STOCKS)}）：" + "；".join(kerr[:3]))
    if (data.get("trendforce") or {}).get("errs"):
        notes.append("TrendForce 子页：" + "；".join(data["trendforce"]["errs"]))

    qs = data.get("quotes") or []
    qmap = {q["symbol"]: q for q in qs}
    items = [{"code": c, "name": (qmap.get(sym(c)) or {}).get("name") or n, "seg": s, "quote": qmap.get(sym(c))} for c, n, s in STOCKS]
    for it in items:
        it["code"] = it["code"]
    stocks = [qmap[sym(c)] for c, _, _ in STOCKS if sym(c) in qmap]
    seen, news = set(), []
    for x in (data.get("sina_news") or []) + (data.get("em_news") or []):
        if x["title"] not in seen:
            seen.add(x["title"])
            news.append(x)
    news.sort(key=lambda x: x["time"], reverse=True)

    payload = {"generated_at": datetime.now(CST).strftime("%Y-%m-%d %H:%M:%S"), "wsts": data.get("wsts"),
               "trendforce": data.get("trendforce"), "sector": data.get("sector"), "forecasts": data.get("forecasts") or [],
               "indices": [qmap[s] for s, _ in INDICES if s in qmap], "us": [qmap[s] for s, _ in US if s in qmap],
               "stocks": stocks, "stock_items": items, "quote_map": qmap, "klines": kls, "news": news,
               "sources": {k: {"label": v["label"], "ok": v["ok"], "error": v["error"]} for k, v in rec.items()}}
    ok = [v["label"] for v in rec.values() if v["ok"]]
    payload["failed_sources"] = [f"{v['label']}：{v['error']}" for v in rec.values() if not v["ok"]]
    payload["partial_notes"] = notes

    print("[2/3] 写入 SQLite")
    try:
        os.makedirs(os.path.dirname(os.path.abspath(db_path)) or ".", exist_ok=True)
        c = sqlite3.connect(db_path)
        c.executescript("""CREATE TABLE IF NOT EXISTS snapshots(id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT, ok TEXT, failed TEXT, payload TEXT);
CREATE TABLE IF NOT EXISTS quote_history(code TEXT, date TEXT, close REAL, PRIMARY KEY(code,date));
CREATE TABLE IF NOT EXISTS news_items(id INTEGER PRIMARY KEY AUTOINCREMENT, source TEXT, title TEXT, time TEXT);""")
        c.execute("INSERT INTO snapshots(created_at,ok,failed,payload) VALUES(?,?,?,?)",
                  (payload["generated_at"], str(ok), str(payload["failed_sources"]), json.dumps(payload, ensure_ascii=False)))
        for code, pts in kls.items():
            c.executemany("INSERT OR REPLACE INTO quote_history VALUES(?,?,?)", [(code, x["date"], x["close"]) for x in pts])
        c.executemany("INSERT INTO news_items(source,title,time) VALUES(?,?,?)", [(n["source"], n["title"], n["time"]) for n in news])
        c.commit()
        c.close()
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
        return 1
    for x in payload["failed_sources"] + notes:
        print(f"  [提示] {x}")
    print(f"  成功 {len(ok)} / 失败 {len(payload['failed_sources'])}；快讯 {len(news)} 条；成分股 {len(stocks)} 只")
    return 0
