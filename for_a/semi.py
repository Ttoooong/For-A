"""半导体产业情报看板：公开数据采集 + SQLite 快照 + 静态站点生成。

数据源均为公开页面/接口，单源失败不影响整体渲染，失败项会记录在
payload["failed_sources"] 中并在页面上以警示块展示。
"""

from __future__ import annotations

import gzip
import html
import json
import os
import re
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
)
CST = timezone(timedelta(hours=8))

# 观察池：20 只 A 股半导体核心标的
STOCKS = [
    ("688981", "中芯国际"),
    ("002371", "北方华创"),
    ("603501", "豪威集团"),
    ("603986", "兆易创新"),
    ("688012", "中微公司"),
    ("688008", "澜起科技"),
    ("688126", "沪硅产业"),
    ("688347", "华虹公司"),
    ("600584", "长电科技"),
    ("002156", "通富微电"),
    ("300661", "圣邦股份"),
    ("300782", "卓胜微"),
    ("300223", "北京君正"),
    ("600460", "士兰微"),
    ("600745", "闻泰科技"),
    ("600703", "三安光电"),
    ("688072", "拓荆科技"),
    ("688082", "盛美上海"),
    ("300666", "江丰电子"),
    ("688120", "华海清科"),
]

INDICES = [
    ("sh000001", "上证指数"),
    ("sz399006", "创业板指"),
    ("sh000688", "科创50"),
]

US = [
    ("usNVDA", "英伟达"),
    ("usAMD", "AMD"),
    ("usTSM", "台积电"),
    ("usMU", "美光"),
    ("usAVGO", "博通"),
]

# 腾讯板块备用（东财 push2 在沙箱内常被阻断）
BOARDS = [
    ("pt02GN2116", "半导体产业"),
    ("pt02003891", "芯片概念"),
]

SECTOR_KEYWORDS = ("半导体", "芯片", "集成电路")

URLS = {
    "wsts": "https://www.wsts.org/76/Recent-News-Release",
    "dram": "https://www.trendforce.com/price/dram/dram_spot",
    "nand": "https://www.trendforce.com/price/flash/flash_spot",
    "em_sector": "https://push2.eastmoney.com/api/qt/clist/get",
    "em_forecast": "https://datacenter-web.eastmoney.com/api/data/v1/get",
    "qt": "https://qt.gtimg.cn/q=",
    "kline": "https://proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get",
    "sina_kline": "https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/CN_MarketData.getKLineData",
    "sina_news": "https://zhibo.sina.com.cn/api/zhibo/feed",
    "em_news": "https://np-listapi.eastmoney.com/comm/web/getFastNewsList",
}


class Err(Exception):
    """采集失败。"""


# --------------------------------------------------------------------------- #
# HTTP / 解析工具
# --------------------------------------------------------------------------- #
def _get(url: str, params=None, ref: str | None = None, retries: int = 2, timeout: float = 15.0) -> bytes:
    if params:
        sep = "&" if "?" in url else "?"
        url = url + sep + urllib.parse.urlencode(params)
    headers = {
        "User-Agent": UA,
        "Accept": "*/*",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        "Accept-Encoding": "gzip",
        "Connection": "close",
    }
    if ref:
        headers["Referer"] = ref
    last = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
                if (resp.headers.get("Content-Encoding") or "").lower() == "gzip":
                    raw = gzip.decompress(raw)
                return raw
        except Exception as exc:  # noqa: BLE001
            last = exc
            if attempt < retries:
                time.sleep(0.4 * (attempt + 1))
    raise Err(f"{type(last).__name__}: {last}")


def _txt(url: str, params=None, ref=None, timeout: float = 15.0, encoding: str | None = None) -> str:
    raw = _get(url, params=params, ref=ref, timeout=timeout)
    if encoding:
        return raw.decode(encoding, errors="replace")
    for enc in ("utf-8", "gbk"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _json(url: str, params=None, ref=None, timeout: float = 15.0):
    text = _txt(url, params=params, ref=ref, timeout=timeout).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise Err(f"JSON 解析失败: {exc}") from exc


def _t(s: str) -> str:
    """HTML 片段转纯文本。"""
    if not s:
        return ""
    s = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", s)
    s = re.sub(r"(?s)<[^>]+>", " ", s)
    s = html.unescape(s)
    s = s.replace("\xa0", " ")
    return re.sub(r"\s+", " ", s).strip()


def _n(v, digits: int = 2) -> str:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return "-"
    return f"{f:.{digits}f}"


def _pct(v) -> str:
    """把 "▼1.23" / "+1.23" / 1.23 统一成带符号百分数。"""
    try:
        f = float(str(v).replace("▼", "-").replace("▲", "").replace("%", "").strip())
    except (TypeError, ValueError):
        return "-"
    return f"{f:+.2f}%"


def _sym(code: str) -> str:
    if code.startswith(("6", "9")):
        return "sh" + code
    return "sz" + code


def _q(sym: str, parts) -> dict:
    """腾讯行情行解析。"""
    price = None
    try:
        price = float(parts[3])
    except (IndexError, ValueError):
        price = None
    change = pct = None
    stamp_idx = None
    for i, p in enumerate(parts):
        if re.fullmatch(r"\d{14}", p or ""):
            stamp_idx = i
            break
    if stamp_idx is not None:
        if stamp_idx + 2 < len(parts):
            change, pct = parts[stamp_idx + 1], parts[stamp_idx + 2]
    if pct is None and price and len(parts) > 4:
        try:
            prev = float(parts[4])
            if prev:
                pct = (price / prev - 1) * 100
        except (ValueError, IndexError):
            pass
    try:
        pct_v = float(str(pct).replace("%", ""))
    except (TypeError, ValueError):
        pct_v = None
    return {
        "symbol": sym,
        "name": parts[1] if len(parts) > 1 else sym,
        "code": parts[2] if len(parts) > 2 else sym,
        "price": price,
        "pct": round(pct_v, 2) if pct_v is not None else None,
    }


# --------------------------------------------------------------------------- #
# 采集：WSTS
# --------------------------------------------------------------------------- #
def get_wsts() -> dict:
    page = _txt(URLS["wsts"], ref="https://www.wsts.org/")
    text = _t(page)

    items = []
    seen = set()
    for m in re.finditer(r'(?is)<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>', page):
        href, inner = m.group(1), _t(m.group(2))
        if len(inner) < 14 or inner in seen:
            continue
        if not re.search(r"(WSTS|semiconductor|forecast|billion|market)", inner, re.I):
            continue
        if href.startswith("/"):
            href = "https://www.wsts.org" + href
        seen.add(inner)
        items.append({"title": inner, "url": href})
        if len(items) >= 6:
            break

    summary = ""
    m = re.search(r"[^.]{0,120}(?:billion|trillion)[^.]{0,160}\.", text, re.I)
    if m:
        summary = m.group(0).strip()
    if not summary:
        sums = re.findall(r"\$\s?\d+(?:\.\d+)?\s?(?:billion|trillion)", text, re.I)
        if sums:
            summary = "页面提及市场规模：" + "、".join(sums[:4])

    inline = re.findall(r"(?:20\d{2})[^.]{0,80}?(?:percent|%)[^.]{0,60}", text, re.I)

    if not items and not summary:
        raise Err("WSTS 页面未解析出有效内容")

    return {
        "items": items,
        "summary": summary,
        "growth": [x.strip() for x in inline[:3]],
        "updated": _wsts_date(text),
    }


def _wsts_date(text: str) -> str:
    m = re.search(r"(\d{1,2}\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+20\d{2})", text, re.I)
    return m.group(1) if m else ""


# --------------------------------------------------------------------------- #
# 采集：TrendForce 现货
# --------------------------------------------------------------------------- #
def _tables(page: str):
    out = []
    for tm in re.finditer(r"(?is)<table[^>]*>(.*?)</table>", page):
        rows = []
        for rm in re.finditer(r"(?is)<tr[^>]*>(.*?)</tr>", tm.group(1)):
            cells = [_t(c) for c in re.findall(r"(?is)<t[dh][^>]*>(.*?)</t[dh]>", rm.group(1))]
            cells = [c for c in cells if c]
            if cells:
                rows.append(cells)
        if len(rows) >= 2:
            out.append(rows)
    return out


def _num_like(s: str) -> bool:
    return bool(re.fullmatch(r"[-+]?\d+(?:\.\d+)?", s.replace(",", "").strip()))


def get_spot(cat: str, url: str) -> dict:
    page = _txt(url, ref="https://www.trendforce.com/price")
    tables = _tables(page)
    if not tables:
        raise Err(f"{cat} 页面未找到价格表")

    best = max(tables, key=lambda rows: sum(1 for r in rows if len(r) >= 4))
    header = []
    body_rows = []
    if best and sum(1 for c in best[0] if _num_like(c)) <= 1:
        header = best[0][:6]
        body_rows = best[1:]
    else:
        body_rows = best

    items = []
    for r in body_rows:
        if len(r) < 4:
            continue
        if not any(_num_like(c) for c in r):
            continue
        items.append(r[:6])
        if len(items) >= 14:
            break

    if not items:
        raise Err(f"{cat} 价格表为空")

    head = header if header else ["项目", "最高", "最低", "均价", "涨跌", "幅度"]
    mm = re.search(r"Last Update\s*([0-9]{4}-[0-9]{2}-[0-9]{2}[^<]{0,20})", _t(page))
    upd = mm.group(1).strip() if mm else ""
    return {"cat": cat, "head": head, "items": items, "updated": upd}


def get_trendforce() -> dict:
    res = {"dram": None, "nand": None, "errs": []}
    for key, label, url in (("dram", "DRAM", URLS["dram"]), ("nand", "NAND Flash", URLS["nand"])):
        try:
            res[key] = get_spot(label, url)
        except Exception as exc:  # noqa: BLE001
            res["errs"].append(f"TrendForce {label} 现货：{exc}")
    if not res["dram"] and not res["nand"]:
        raise Err("；".join(res["errs"]) or "TrendForce 现货全部失败")
    return res


# --------------------------------------------------------------------------- #
# 采集：板块（东财 → 腾讯降级）
# --------------------------------------------------------------------------- #
def _em_sector() -> list:
    params = {
        "pn": 1,
        "pz": 200,
        "po": 1,
        "np": 1,
        "fltt": 2,
        "invt": 2,
        "fid": "f3",
        "fs": "m:90+t:2",
        "fields": "f2,f3,f12,f14",
        "ut": "bd1d9ddb04089700cf9c27f6f7426281",
    }
    data = _json(URLS["em_sector"], params=params, ref="https://quote.eastmoney.com/")
    diff = ((data or {}).get("data") or {}).get("diff") or []
    rows = []
    for d in diff:
        name = str(d.get("f14") or "")
        if not any(k in name for k in SECTOR_KEYWORDS):
            continue
        rows.append(
            {
                "name": name,
                "code": str(d.get("f12") or ""),
                "pct": round(float(d.get("f3") or 0), 2),
                "price": d.get("f2"),
            }
        )
    if not rows:
        raise Err("东财板块返回空数据")
    rows.sort(key=lambda x: x["pct"], reverse=True)
    return rows


def _tx_sector() -> list:
    syms = [b[0] for b in BOARDS]
    text = _txt(URLS["qt"] + ",".join(syms), ref="https://gu.qq.com/", encoding="gbk")
    rows = []
    for line in text.splitlines():
        if "=" not in line:
            continue
        body = line.split("=", 1)[1].strip().strip(";").strip('"')
        parts = body.split("~")
        if len(parts) < 6 or not parts[1]:
            continue
        pct = None
        for cand in parts[5:8]:
            if re.fullmatch(r"[-+]?\d+(?:\.\d+)?", cand or ""):
                try:
                    val = float(cand)
                except ValueError:
                    continue
                if abs(val) < 30:
                    pct = val
                    break
        if pct is None:
            for cand in parts:
                if cand.endswith("%"):
                    try:
                        pct = float(cand[:-1])
                        break
                    except ValueError:
                        continue
        if pct is None:
            continue
        price = None
        try:
            price = float(parts[3])
        except (IndexError, ValueError):
            pass
        rows.append(
            {"name": parts[1], "code": parts[2] if len(parts) > 2 else "", "pct": round(pct, 2), "price": price}
        )
    if not rows:
        raise Err("腾讯板块返回空数据")
    rows.sort(key=lambda x: x["pct"], reverse=True)
    return rows


def get_sector() -> dict:
    try:
        rows = _em_sector()
        return {"rows": rows, "provider": "东方财富", "note": ""}
    except Exception as exc:  # noqa: BLE001
        fail = f"{type(exc).__name__ if not isinstance(exc, Err) else 'Err'}: {exc}"
        rows = _tx_sector()
        return {
            "rows": rows,
            "provider": "腾讯（降级）",
            "note": f"东财板块不可用（{fail}），已自动降级为腾讯板块行情。",
        }


# --------------------------------------------------------------------------- #
# 采集：东财业绩预告
# --------------------------------------------------------------------------- #
def get_forecasts() -> dict:
    params = {
        "reportName": "RPT_PUBLIC_OP_NEWPREDICT",
        "columns": "ALL",
        "pageNumber": 1,
        "pageSize": 50,
        "sortColumns": "NOTICE_DATE",
        "sortTypes": -1,
        "source": "WEB",
        "client": "WEB",
    }
    data = _json(URLS["em_forecast"], params=params, ref="https://data.eastmoney.com/")
    rows = ((data or {}).get("result") or {}).get("data") or []
    if not rows:
        raise Err("业绩预告返回空数据")

    codes = {c for c, _ in STOCKS}
    picked = []
    for r in rows:
        code = str(r.get("SECURITY_CODE") or "")
        name = str(r.get("SECURITY_NAME_ABBR") or "")
        blob = f"{name}{r.get('PREDICT_CONTENT') or ''}{r.get('INDUSTRY_NAME') or ''}"
        if code in codes or any(k in blob for k in SECTOR_KEYWORDS + ("晶圆", "封测", "存储", "光刻")):
            picked.append(r)
    if not picked:
        picked = rows[:12]
        picked_note = "未匹配到半导体标的，展示全市场最新预告"
    else:
        picked_note = ""
    return {"rows": picked[:15], "note": picked_note}


# --------------------------------------------------------------------------- #
# 采集：腾讯行情 / K 线
# --------------------------------------------------------------------------- #
def get_quotes() -> dict:
    a_syms = [_sym(c) for c, _ in STOCKS]
    idx_syms = [s for s, _ in INDICES]
    us_syms = [s for s, _ in US]
    text = _txt(URLS["qt"] + ",".join(a_syms + idx_syms + us_syms), ref="https://gu.qq.com/", encoding="gbk")

    found = {}
    for line in text.splitlines():
        if "v_" not in line or "=" not in line:
            continue
        sym = line.split("v_", 1)[1].split("=", 1)[0].strip()
        body = line.split("=", 1)[1].strip().strip(";").strip('"')
        parts = body.split("~")
        if len(parts) < 4:
            continue
        found[sym] = _q(sym, parts)

    stocks = [found.get(_sym(c)) or {"symbol": _sym(c), "name": n, "code": c, "price": None, "pct": None} for c, n in STOCKS]
    indices = [found.get(s) or {"symbol": s, "name": n, "price": None, "pct": None} for s, n in INDICES]
    us = [found.get(s) or {"symbol": s, "name": n, "price": None, "pct": None} for s, n in US]

    if not any(x.get("price") for x in stocks):
        raise Err("腾讯行情未返回有效报价")
    return {"stocks": stocks, "indices": indices, "us": us}


def get_kline(sym: str, days: int = 90) -> list:
    try:
        data = _json(
            URLS["kline"],
            params={"param": f"{sym},day,,,{days},qfq"},
            ref="https://gu.qq.com/",
        )
        node = ((data or {}).get("data") or {}).get(sym) or {}
        rows = node.get("qfqday") or node.get("day") or []
        out = []
        for r in rows:
            if len(r) >= 3:
                try:
                    out.append((str(r[0])[:10], float(r[2])))
                except (TypeError, ValueError):
                    continue
        if out:
            return out
    except Exception:  # noqa: BLE001
        pass

    raw = _txt(
        URLS["sina_kline"],
        params={"symbol": sym, "scale": 240, "ma": "no", "datalen": days},
        ref="https://finance.sina.com.cn/",
    )
    try:
        rows = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise Err(f"K 线解析失败: {exc}") from exc
    out = []
    for r in rows or []:
        try:
            out.append((str(r.get("day"))[:10], float(r.get("close"))))
        except (TypeError, ValueError):
            continue
    if not out:
        raise Err("K 线为空")
    return out


# --------------------------------------------------------------------------- #
# 采集：快讯
# --------------------------------------------------------------------------- #
def get_sina_news() -> list:
    data = _json(
        URLS["sina_news"],
        params={"page": 1, "page_size": 30, "zhibo_id": 152, "tag_id": 0, "dire": "f", "dpc": 1},
        ref="https://finance.sina.com.cn/7x24/",
    )
    lst = (((data or {}).get("result") or {}).get("data") or {}).get("feed", {}).get("list") or []
    out = []
    for it in lst:
        title = _t(str(it.get("rich_text") or ""))
        if not title:
            continue
        out.append(
            {
                "id": "sina-" + str(it.get("id") or title[:16]),
                "ts": str(it.get("create_time") or ""),
                "source": "新浪财经",
                "title": title[:180],
                "url": str(it.get("docurl") or ""),
            }
        )
    if not out:
        raise Err("新浪 7x24 无数据")
    return out


def get_em_news() -> list:
    data = _json(
        URLS["em_news"],
        params={
            "client": "web",
            "biz": "web_news_col",
            "fastColumn": "102",
            "sortEnd": "",
            "order": 1,
            "needInteractData": 0,
            "pageIndex": 1,
            "pageSize": 30,
            "req_trace": str(int(time.time() * 1000)),
        },
        ref="https://kuaixun.eastmoney.com/",
    )
    lst = ((data or {}).get("data") or {}).get("fastNewsList") or []
    out = []
    for it in lst:
        title = _t(str(it.get("title") or it.get("summary") or ""))
        if not title:
            continue
        link = str(it.get("url") or it.get("uniqueUrl") or "")
        if not link and it.get("code"):
            link = f"https://finance.eastmoney.com/a/{it['code']}.html"
        out.append(
            {
                "id": "em-" + str(it.get("code") or title[:16]),
                "ts": str(it.get("showTime") or ""),
                "source": "东方财富",
                "title": title[:180],
                "url": link,
            }
        )
    if not out:
        raise Err("东财快讯无数据")
    return out


# --------------------------------------------------------------------------- #
# 渲染
# --------------------------------------------------------------------------- #
def e(v) -> str:
    return html.escape("" if v is None else str(v))


def dc(v) -> str:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return "flat"
    if f > 0:
        return "up"
    if f < 0:
        return "down"
    return "flat"


def pcell(v) -> str:
    cls = dc(v)
    return f'<span class="{cls}">{e(_pct(v))}</span>'


def spark(vals) -> str:
    vals = [float(v) for v in vals if isinstance(v, (int, float)) or str(v).replace(".", "", 1).lstrip("-").isdigit()]
    if len(vals) < 2:
        return ""
    w, h = 140, 34
    lo, hi = min(vals), max(vals)
    rng = (hi - lo) or 1.0
    pts = []
    for i, v in enumerate(vals):
        x = 1 + i * (w - 2) / (len(vals) - 1)
        y = h - 2 - (v - lo) / rng * (h - 4)
        pts.append(f"{x:.1f},{y:.1f}")
    color = "#f2555a" if vals[-1] >= vals[0] else "#2fbf8f"
    return (
        f'<svg class="sp" viewBox="0 0 {w} {h}" width="{w}" height="{h}" '
        f'preserveAspectRatio="none"><polyline points="{" ".join(pts)}" fill="none" '
        f'stroke="{color}" stroke-width="1.4" stroke-linejoin="round"/></svg>'
    )


def _table(head, body, empty: str = "暂无数据") -> str:
    if not body:
        return f'<div class="empty">{e(empty)}</div>'
    th = "".join(f"<th>{e(h)}</th>" for h in head)
    rows = []
    for r in body:
        tds = []
        for c in r:
            tds.append(f"<td>{c}</td>")
        rows.append("<tr>" + "".join(tds) + "</tr>")
    return (
        '<div class="tw"><table><thead><tr>'
        + th
        + "</tr></thead><tbody>"
        + "".join(rows)
        + "</tbody></table></div>"
    )


CSS = """
:root{--bg:#0a1120;--panel:#111c30;--line:#1e2f4a;--txt:#dbe6f5;--dim:#8198b8;
--up:#f2555a;--down:#2fbf8f;--acc:#4a9eff;}
*{box-sizing:border-box}
body{margin:0;background:radial-gradient(1200px 600px at 20% -10%,#16233b 0%,#0a1120 55%) fixed;
color:var(--txt);font:14px/1.6 -apple-system,"PingFang SC","Microsoft YaHei",Segoe UI,sans-serif}
.wrap{max-width:1180px;margin:0 auto;padding:26px 18px 60px}
header{display:flex;flex-wrap:wrap;align-items:flex-end;justify-content:space-between;gap:10px;
padding-bottom:16px;border-bottom:1px solid var(--line)}
h1{margin:0;font-size:23px;letter-spacing:.5px}
h1 span{color:var(--acc)}
.sub{color:var(--dim);font-size:12px;margin-top:6px}
.chips{display:flex;flex-wrap:wrap;gap:8px;margin:16px 0 6px}
.chip{font-size:12px;padding:4px 10px;border-radius:999px;border:1px solid var(--line);
background:#0e1a2c;color:var(--dim)}
.chip.ok{color:#8fe0bb;border-color:#1f4d3c;background:#0d2119}
.chip.bad{color:#ffb4b7;border-color:#5a2630;background:#26131a}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:12px;margin:18px 0 6px}
.kpi{background:linear-gradient(180deg,#132038,#0f1a2c);border:1px solid var(--line);
border-radius:12px;padding:14px 16px}
.kpi .k{color:var(--dim);font-size:12px}
.kpi .v{font-size:22px;font-weight:600;margin-top:6px;letter-spacing:.4px}
.kpi .d{font-size:12px;color:var(--dim);margin-top:2px}
section{background:var(--panel);border:1px solid var(--line);border-radius:14px;
padding:18px 18px 14px;margin-top:18px}
h2{margin:0 0 12px;font-size:15px;font-weight:600;display:flex;align-items:center;gap:8px}
h2::before{content:"";width:3px;height:14px;background:var(--acc);border-radius:2px}
.tw{overflow-x:auto}
table{width:100%;border-collapse:collapse;font-size:13px}
th,td{padding:8px 10px;border-bottom:1px solid rgba(30,47,74,.7);text-align:left;white-space:nowrap}
th{color:var(--dim);font-weight:500;font-size:12px;background:#0e1929}
tbody tr:hover{background:rgba(74,158,255,.06)}
.up{color:var(--up)}.down{color:var(--down)}.flat{color:var(--dim)}
.sp{display:block}
.empty{color:var(--dim);font-size:13px;padding:10px 2px}
.list{list-style:none;margin:0;padding:0}
.list li{padding:9px 0;border-bottom:1px dashed rgba(30,47,74,.8);display:flex;gap:10px}
.list li:last-child{border-bottom:0}
.list time{color:var(--dim);font-size:12px;min-width:74px}
.list a{color:var(--txt);text-decoration:none}
.list a:hover{color:var(--acc)}
.tag{font-size:11px;color:var(--dim);border:1px solid var(--line);border-radius:6px;padding:0 6px;margin-left:auto;white-space:nowrap}
.warn{border:1px solid #5a2630;background:#22131a;color:#ffc3c5;border-radius:12px;
padding:12px 14px;margin-top:16px;font-size:13px}
.warn b{color:#ff9ea3}
.note{border:1px solid #4a3a1c;background:#221c10;color:#efd9a6;border-radius:12px;
padding:10px 14px;margin-top:12px;font-size:13px}
.two{display:grid;grid-template-columns:1fr 1fr;gap:18px}
@media(max-width:860px){.two{grid-template-columns:1fr}}
.sum{background:#0e1a2c;border:1px solid var(--line);border-radius:10px;padding:12px 14px;
font-size:13px;color:#c3d4ea;margin-bottom:12px}
footer{margin-top:26px;color:var(--dim);font-size:12px;line-height:1.8;border-top:1px solid var(--line);padding-top:14px}
"""


def render(p: dict, out_dir: str) -> str:
    os.makedirs(out_dir, exist_ok=True)
    gen = p.get("generated_at") or datetime.now(CST).strftime("%Y-%m-%d %H:%M:%S")
    failed = p.get("failed_sources") or []
    notes = p.get("partial_notes") or []
    srcs = p.get("sources") or []

    stocks = p.get("stock_items") or []
    ups = sum(1 for s in stocks if (s.get("pct") or 0) > 0)
    downs = sum(1 for s in stocks if (s.get("pct") or 0) < 0)
    flat = len(stocks) - ups - downs
    lead = max(stocks, key=lambda s: s.get("pct") or -999, default=None)
    kc = next((i for i in (p.get("indices") or []) if "科创" in (i.get("name") or "")), None)
    nv = next((u for u in (p.get("us") or []) if "英伟达" in (u.get("name") or "")), None)
    news_n = len(p.get("news") or [])

    def kpi(k, v, d="", cls=""):
        return f'<div class="kpi"><div class="k">{e(k)}</div><div class="v {cls}">{v}</div><div class="d">{e(d)}</div></div>'

    kpis = [
        kpi("观察池涨跌", f'<span class="up">{ups}</span> / <span class="down">{downs}</span>',
            f"平盘 {flat} · 共 {len(stocks)} 只"),
        kpi("领涨标的", e(lead["name"]) if lead else "-",
            pcell(lead.get("pct")) if lead else "无数据"),
        kpi("科创50", _n(kc.get("price")) if kc else "-",
            _pct(kc.get("pct")) if kc else "无数据",
            dc(kc.get("pct")) if kc else ""),
        kpi("英伟达", _n(nv.get("price")) if nv else "-",
            _pct(nv.get("pct")) if nv else "无数据",
            dc(nv.get("pct")) if nv else ""),
        kpi("市场快讯", str(news_n), "新浪 + 东财去重后条数"),
    ]

    chips = "".join(
        f'<span class="chip {"ok" if s.get("ok") else "bad"}">{e(s.get("label"))}'
        f' · {"正常" if s.get("ok") else "失败"}</span>'
        for s in srcs
    )

    # WSTS
    w = p.get("wsts") or {}
    wsts_html = ""
    if w:
        if w.get("summary"):
            wsts_html += f'<div class="sum">{e(w["summary"])}</div>'
        body = []
        for it in (w.get("items") or []):
            body.append([f'<a href="{e(it.get("url"))}" target="_blank" rel="noopener" style="color:var(--txt)">{e(it.get("title"))}</a>'])
        wsts_html += _table(["WSTS 新闻标题"], body, "未解析到新闻条目")
        if w.get("growth"):
            wsts_html += '<div class="sub">增速线索：' + e("；".join(w["growth"])) + "</div>"
    else:
        wsts_html = '<div class="empty">WSTS 数据不可用</div>'

    # 板块
    sec = p.get("sector") or {}
    sec_body = []
    for r in (sec.get("rows") or []):
        sec_body.append([e(r.get("name")), e(r.get("code") or "-"), pcell(r.get("pct")), e(_n(r.get("price"))) if r.get("price") is not None else "-"])
    sec_html = _table(["板块", "代码", "涨跌幅", "最新"], sec_body, "板块数据不可用")
    if sec.get("note"):
        sec_html += f'<div class="note">{e(sec["note"])}</div>'

    # 指数 & 海外
    idx_body = [[e(i.get("name")), e(_n(i.get("price"))), pcell(i.get("pct"))] for i in (p.get("indices") or [])]
    us_body = [[e(i.get("name")), e(_n(i.get("price"))), pcell(i.get("pct"))] for i in (p.get("us") or [])]
    idx_html = _table(["指数", "点位", "涨跌幅"], idx_body, "指数数据不可用")
    us_html = _table(["美股标的", "价格", "涨跌幅"], us_body, "海外数据不可用")

    # 观察池
    pool_body = []
    for s in stocks:
        sp = spark((s.get("spark") or []))
        pool_body.append(
            [
                e(s.get("code")),
                e(s.get("name")),
                e(_n(s.get("price"))),
                pcell(s.get("pct")),
                sp or '<span class="flat">-</span>',
                e(s.get("kline_note") or ""),
            ]
        )
    pool_html = _table(["代码", "名称", "现价", "涨跌幅", "近90日", "备注"], pool_body, "行情数据不可用")

    # 现货
    tf = p.get("trendforce") or {}

    def spot_block(node, label):
        if not node:
            return f'<h2>{e(label)} 现货</h2><div class="empty">数据不可用</div>'
        rows = []
        for r in node.get("items") or []:
            cells = []
            for i, c in enumerate(r):
                if i == 0:
                    cells.append(e(c))
                elif _num_like(str(c)):
                    cells.append(e(c))
                else:
                    cells.append(pcell(c) if str(c).startswith(("▼", "▲", "-", "+")) else e(c))
            rows.append(cells + [""] * (len(node["head"]) - len(cells)))
        html_ = f'<h2>{e(label)} 现货</h2>'
        if node.get("updated"):
            html_ += f'<div class="sub" style="margin:-6px 0 10px">Last Update {e(node["updated"])}</div>'
        html_ += _table(node["head"], rows, "现货数据不可用")
        return html_

    dram_html = spot_block(tf.get("dram"), "DRAM")
    nand_html = spot_block(tf.get("nand"), "NAND Flash")

    # 业绩预告
    fc = p.get("forecasts") or {}
    fc_body = []
    for r in (fc.get("rows") or []):
        lo, hi = r.get("ADD_AMP_LOWER"), r.get("ADD_AMP_UPPER")
        rng = "-"
        if lo is not None or hi is not None:
            rng = f"{_n(lo, 0)}% ~ {_n(hi, 0)}%"
        fc_body.append(
            [
                e(r.get("SECURITY_CODE")),
                e(r.get("SECURITY_NAME_ABBR")),
                e(r.get("PREDICT_TYPE") or "-"),
                e(rng),
                e((r.get("PREDICT_CONTENT") or "-")[:46]),
                e(str(r.get("NOTICE_DATE") or "")[:10]),
            ]
        )
    fc_html = _table(["代码", "名称", "预告类型", "变动幅度", "预告摘要", "公告日"], fc_body, "业绩预告不可用")
    if fc.get("note"):
        fc_html += f'<div class="note">{e(fc["note"])}</div>'

    # 快讯
    news_li = []
    for it in (p.get("news") or [])[:40]:
        ts = str(it.get("ts") or "")
        hm = ts[11:16] if len(ts) >= 16 else ts[-5:]
        day = ts[5:10] if len(ts) >= 10 else ""
        title = e(it.get("title"))
        link = it.get("url")
        body = f'<a href="{e(link)}" target="_blank" rel="noopener">{title}</a>' if link else title
        news_li.append(
            f'<li><time>{e(day)} {e(hm)}</time><div>{body}</div>'
            f'<span class="tag">{e(it.get("source"))}</span></li>'
        )
    news_html = '<ul class="list">' + "".join(news_li) + "</ul>" if news_li else '<div class="empty">快讯不可用</div>'

    warn_html = ""
    if failed:
        warn_html = '<div class="warn"><b>以下数据源本次抓取失败，页面以其余数据渲染：</b><br>' + "<br>".join(
            e(x) for x in failed
        ) + "</div>"

    doc = f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8"/>
<meta name="viewport" content="width=device-width,initial-scale=1"/>
<title>半导体产业情报看板</title><style>{CSS}</style></head>
<body><div class="wrap">
<header>
  <div>
    <h1>半导体产业情报<span>看板</span></h1>
    <div class="sub">WSTS · TrendForce 现货 · 板块与业绩预告 · 行情与 90 日走势 · 7x24 快讯</div>
  </div>
  <div class="sub">生成时间 {e(gen)} (UTC+8)</div>
</header>
<div class="chips">{chips}</div>
<div class="kpis">{"".join(kpis)}</div>
{warn_html}
<section><h2>WSTS 行业展望</h2>{wsts_html}</section>
<section><h2>板块表现（{e(sec.get("provider") or "未知源")}）</h2>{sec_html}</section>
<section class="two"><div><h2>A 股指数</h2>{idx_html}</div><div><h2>海外映射</h2>{us_html}</div></section>
<section><h2>观察池 · 20 只核心标的</h2>{pool_html}</section>
<section class="two"><div>{dram_html}</div><div>{nand_html}</div></section>
<section><h2>业绩预告</h2>{fc_html}</section>
<section><h2>7x24 快讯</h2>{news_html}</section>
<footer>
数据来源：WSTS 官网、TrendForce 现货页、东方财富/腾讯财经公开接口、新浪财经 7x24。<br>
本页面由自动化脚本生成，仅用于产业信息跟踪，不构成任何投资建议。个别数据源异常时页面仍会以可用数据渲染。
</footer>
</div></body></html>"""

    path = os.path.join(out_dir, "index.html")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(doc)
    return path


# --------------------------------------------------------------------------- #
# 存储
# --------------------------------------------------------------------------- #
def _init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS snapshots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            generated_at TEXT NOT NULL,
            payload TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS quote_history (
            code TEXT NOT NULL,
            date TEXT NOT NULL,
            close REAL,
            PRIMARY KEY (code, date)
        );
        CREATE TABLE IF NOT EXISTS news_items (
            id TEXT PRIMARY KEY,
            ts TEXT,
            source TEXT,
            title TEXT,
            url TEXT,
            digest TEXT
        );
        """
    )
    conn.commit()


def _save(db_path: str, payload: dict) -> None:
    d = os.path.dirname(os.path.abspath(db_path))
    if d:
        os.makedirs(d, exist_ok=True)
    conn = sqlite3.connect(db_path)
    try:
        _init_db(conn)
        conn.execute(
            "INSERT INTO snapshots(generated_at, payload) VALUES(?,?)",
            (payload["generated_at"], json.dumps(payload, ensure_ascii=False)),
        )
        hist = []
        for code, series in (payload.get("klines") or {}).items():
            for day, close in series:
                hist.append((code, day, close))
        if hist:
            conn.executemany(
                "INSERT OR REPLACE INTO quote_history(code, date, close) VALUES(?,?,?)", hist
            )
        news = [
            (n["id"], n.get("ts"), n.get("source"), n.get("title"), n.get("url"), "")
            for n in (payload.get("news") or [])
        ]
        if news:
            conn.executemany(
                "INSERT OR IGNORE INTO news_items(id, ts, source, title, url, digest) VALUES(?,?,?,?,?,?)",
                news,
            )
        conn.commit()
    finally:
        conn.close()


# --------------------------------------------------------------------------- #
# 主流程
# --------------------------------------------------------------------------- #
def run_update(db_path: str, out_dir: str, timeout: float = 15.0) -> int:
    recs = []
    failed = []
    notes = []

    def grab(key: str, label: str, fn):
        print(f"  · 抓取 {label} ...", end=" ", flush=True)
        try:
            data = fn()
            print("OK")
            recs.append({"key": key, "label": label, "ok": True})
            return data
        except Exception as exc:  # noqa: BLE001
            msg = f"{label}：{exc}"
            print("FAIL")
            failed.append(msg)
            recs.append({"key": key, "label": label, "ok": False})
            return None

    print("[1/3] 抓取公开数据源")
    wsts = grab("wsts", "WSTS 行业展望", get_wsts)
    trendforce = grab("trendforce", "TrendForce 现货", get_trendforce)
    if trendforce and trendforce.get("errs"):
        for x in trendforce["errs"]:
            notes.append(x)
    forecasts = grab("forecasts", "东财业绩预告", get_forecasts)
    quotes = grab("quotes", "腾讯行情", get_quotes)
    sina_news = grab("sina_news", "新浪 7x24", get_sina_news)
    em_news = grab("em_news", "东财快讯", get_em_news)

    sector = None
    print("  · 抓取 板块行情 ...", end=" ", flush=True)
    try:
        sector = get_sector()
        print("OK" if not sector.get("note") else "OK(降级)")
        recs.append({"key": "sector", "label": f"板块行情（{sector['provider']}）", "ok": True})
        if sector.get("note"):
            notes.append(sector["note"])
    except Exception as exc:  # noqa: BLE001
        print("FAIL")
        failed.append(f"板块行情：{exc}")
        recs.append({"key": "sector", "label": "板块行情", "ok": False})

    print("[2/3] 抓取个股 90 日 K 线")
    klines = {}
    kline_fail = 0
    stock_list = (quotes or {}).get("stocks") or [
        {"symbol": _sym(c), "code": c, "name": n, "price": None, "pct": None} for c, n in STOCKS
    ]
    for s in stock_list:
        sym = s.get("symbol") or _sym(s.get("code", ""))
        try:
            series = get_kline(sym, 90)
            klines[s.get("code") or sym] = series
        except Exception as exc:  # noqa: BLE001
            kline_fail += 1
            print(f"    - {sym} K 线失败: {exc}")
        time.sleep(0.1)
    if kline_fail == len(stock_list):
        failed.append("腾讯/新浪 K 线：全部标的失败")
    elif kline_fail:
        notes.append(f"K 线缺失 {kline_fail} 只（其余正常）")

    for s in stock_list:
        series = klines.get(s.get("code") or s.get("symbol")) or []
        s["spark"] = [c for _, c in series[-90:]]
        if series:
            s["kline_note"] = f"{series[0][0]} 起"
        elif kline_fail:
            s["kline_note"] = "K线缺失"

    print("[3/3] 合并快讯并渲染页面")
    merged = {}
    for n in (sina_news or []) + (em_news or []):
        key = n["title"]
        if key not in merged:
            merged[key] = n
    news = sorted(merged.values(), key=lambda x: x.get("ts") or "", reverse=True)[:80]

    generated_at = datetime.now(CST).strftime("%Y-%m-%d %H:%M:%S")
    payload = {
        "generated_at": generated_at,
        "wsts": wsts,
        "trendforce": trendforce or {},
        "sector": sector or {},
        "forecasts": forecasts or {},
        "indices": (quotes or {}).get("indices") or [],
        "us": (quotes or {}).get("us") or [],
        "stock_items": stock_list,
        "klines": klines,
        "news": news,
        "sources": recs,
        "failed_sources": failed,
        "partial_notes": notes,
    }

    try:
        _save(db_path, payload)
        print(f"  快照已写入 {db_path}")
    except Exception as exc:  # noqa: BLE001
        print(f"  [警告] 快照写入失败: {exc}")

    path = render(payload, out_dir)
    ok_n = sum(1 for r in recs if r["ok"])
    print(f"  成功 {ok_n} / 失败 {len(failed)} 个数据源；快讯 {len(news)} 条；成分股 {len(stock_list)} 只")
    for f in failed:
        print(f"  ! 失败: {f}")
    for n in notes:
        print(f"  ~ 提示: {n}")
    print(f"  静态站点: {path} ({os.path.getsize(path)} bytes)")

    return 0 if ok_n else 1
