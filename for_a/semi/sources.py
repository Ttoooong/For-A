"""半导体产业情报看板的公开数据源采集。

每个采集函数只负责取数并返回结构化结果；失败统一抛出 ``SourceError``，
由上层管道记录为“失败的数据源”，不影响其余数据渲染。
"""

from __future__ import annotations

import re
import time
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.parse import urlparse

import requests

DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

# ---------------------------------------------------------------------------
# 半导体观察池（A 股，代码 / 名称 / 环节）
# ---------------------------------------------------------------------------
SEMI_STOCKS: List[Tuple[str, str, str]] = [
    ("688981", "中芯国际", "晶圆代工"),
    ("002371", "北方华创", "半导体设备"),
    ("603501", "豪威集团", "CIS/模拟"),
    ("603986", "兆易创新", "存储/MCU"),
    ("688012", "中微公司", "刻蚀设备"),
    ("688008", "澜起科技", "内存接口"),
    ("688126", "沪硅产业", "硅片"),
    ("688347", "华虹公司", "晶圆代工"),
    ("600584", "长电科技", "封装测试"),
    ("002156", "通富微电", "封装测试"),
    ("300661", "圣邦股份", "模拟芯片"),
    ("300782", "卓胜微", "射频芯片"),
    ("300223", "北京君正", "存储/SoC"),
    ("600460", "士兰微", "功率半导体"),
    ("600745", "闻泰科技", "功率/ODM"),
    ("600703", "三安光电", "化合物半导体"),
    ("688072", "拓荆科技", "薄膜沉积"),
    ("688082", "盛美上海", "清洗设备"),
    ("300666", "江丰电子", "溅射靶材"),
    ("688120", "华海清科", "CMP 设备"),
]

INDEX_SYMBOLS: List[Tuple[str, str]] = [
    ("sh000001", "上证指数"),
    ("sz399006", "创业板指"),
    ("sh000688", "科创50"),
]

US_SYMBOLS: List[Tuple[str, str]] = [
    ("usNVDA", "英伟达"),
    ("usAMD", "超威半导体"),
    ("usTSM", "台积电"),
    ("usMU", "美光科技"),
    ("usAVGO", "博通"),
]

# 腾讯概念板块：半导体产业 > 芯片概念 > 集成电路概念（按优先级降级）
TENCENT_SEMI_BOARDS: List[Tuple[str, str]] = [
    ("pt02GN2116", "半导体产业"),
    ("pt02003891", "芯片概念"),
    ("pt02100015", "集成电路概念"),
]

WSTS_URL = (
    "https://www.wsts.org/76/"
    "Global-Semiconductor-Market-More-Than-Doubles-to-18T-in-2026-"
    "Projected-to-Reach-26T-in-2027"
)
DRAM_SPOT_URL = "https://www.trendforce.com/price/dram/dram_spot"
NAND_SPOT_URL = "https://www.trendforce.com/price/flash/flash_spot"
EM_SECTOR_URL = "https://push2.eastmoney.com/api/qt/clist/get"
EM_FORECAST_URL = "https://datacenter-web.eastmoney.com/api/data/v1/get"
EM_FASTNEWS_URL = "https://np-listapi.eastmoney.com/comm/web/getFastNewsList"
SINA_FEED_URL = "https://zhibo.sina.com.cn/api/zhibo/feed"
TENCENT_QUOTE_URL = "https://qt.gtimg.cn/q="
TENCENT_KLINE_URL = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"


class SourceError(RuntimeError):
    """单个数据源采集失败。"""


# ---------------------------------------------------------------------------
# HTTP 层
# ---------------------------------------------------------------------------
class Fetcher:
    """轻量 HTTP 客户端：按域名限速、少量重试，失败快速抛出。"""

    def __init__(self, timeout: float = 15.0, min_interval: float = 0.15) -> None:
        self.timeout = timeout
        self.min_interval = max(0.0, min_interval)
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": DEFAULT_UA, "Accept": "*/*"})
        self._last: Dict[str, float] = {}

    def _wait(self, host: str) -> None:
        if self.min_interval <= 0:
            return
        last = self._last.get(host, 0.0)
        delta = time.monotonic() - last
        if delta < self.min_interval:
            time.sleep(self.min_interval - delta)
        self._last[host] = time.monotonic()

    def get(
        self,
        url: str,
        *,
        params: Optional[Dict[str, Any]] = None,
        headers: Optional[Dict[str, str]] = None,
        retries: int = 2,
        timeout: Optional[float] = None,
    ) -> requests.Response:
        host = urlparse(url).netloc
        last_error: Optional[Exception] = None
        for attempt in range(max(1, retries)):
            self._wait(host)
            try:
                resp = self.session.get(
                    url,
                    params=params,
                    headers=headers,
                    timeout=timeout or self.timeout,
                )
                if resp.status_code >= 400:
                    raise requests.HTTPError(f"HTTP {resp.status_code}")
                return resp
            except Exception as exc:  # noqa: BLE001 - 统一转为 SourceError
                last_error = exc
                if attempt + 1 < retries:
                    time.sleep(0.6 * (attempt + 1))
        raise SourceError(f"{host} 请求失败: {last_error}")


# ---------------------------------------------------------------------------
# 工具函数
# ---------------------------------------------------------------------------
def _fnum(value: Any, default: float = 0.0) -> float:
    try:
        text = str(value).replace(",", "").strip()
        if not text or text in {"-", "--", "—"}:
            return default
        return float(text)
    except (TypeError, ValueError):
        return default


def _strip_tags(raw: str) -> str:
    import html as html_lib

    raw = re.sub(r"<script.*?</script>", " ", raw, flags=re.S | re.I)
    raw = re.sub(r"<style.*?</style>", " ", raw, flags=re.S | re.I)
    text = re.sub(r"<[^>]+>", " ", raw)
    text = html_lib.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def _parse_change(text: str) -> Tuple[float, str]:
    match = re.search(r"(-?[\d.]+)\s*%", text)
    if not match:
        return 0.0, "flat"
    value = float(match.group(1))
    if "▼" in text or "down" in text.lower():
        value = -abs(value)
    elif "▲" in text or "up" in text.lower():
        value = abs(value)
    direction = "up" if value > 0 else ("down" if value < 0 else "flat")
    return value, direction


def tencent_symbol(code: str) -> str:
    code = code.strip()
    if code.startswith(("sh", "sz", "us", "hk")):
        return code
    if code.startswith(("6", "9")):
        return "sh" + code
    return "sz" + code


# ---------------------------------------------------------------------------
# 1) WSTS
# ---------------------------------------------------------------------------
def fetch_wsts(fetcher: Fetcher) -> Dict[str, Any]:
    resp = fetcher.get(WSTS_URL)
    page = resp.text
    text = _strip_tags(page)
    if "2026" not in text:
        raise SourceError("WSTS 页面未包含 2026 市场数据")

    title_match = re.search(r"<title>([^<]+)</title>", page, re.I)
    title = title_match.group(1).strip() if title_match else "WSTS 2026 秋季预测"

    title_nums = re.findall(r"\$([\d.]+)T", title)
    market_2026 = title_nums[0] if title_nums else ""
    market_2027 = title_nums[1] if len(title_nums) > 1 else ""

    growth_match = re.search(
        r"grow(?:s|th)?\s+by\s+(\d+)\s+percent\s+in\s+2026,\s+reaching\s+USD\s+([\d.]+)\s+trillion",
        text,
        re.I,
    )
    growth_2026 = growth_match.group(1) if growth_match else ""
    if not market_2026 and growth_match:
        market_2026 = growth_match.group(2)

    memory_match = re.search(
        r"Memory segment[^.]{0,120}?grow\s+by\s+approximately\s+(\d+)\s+percent[^.]{0,120}?"
        r"surpassing\s+USD\s+([\d.]+)\s+trillion",
        text,
        re.I,
    )
    memory_growth = memory_match.group(1) if memory_match else ""
    memory_size = memory_match.group(2) if memory_match else ""

    logic_match = re.search(
        r"Logic[^.]{0,160}?growing\s+by\s+(\d+)\s+percent\s+to\s+USD\s+([\d,]+)\s+billion",
        text,
        re.I,
    )
    logic_growth = logic_match.group(1) if logic_match else ""
    logic_size = logic_match.group(2) if logic_match else ""

    if not growth_2026 and not market_2026:
        raise SourceError("WSTS 数据解析失败")

    anchor = text.find("WSTS organization has released")
    summary = text[anchor : anchor + 620] if anchor >= 0 else text[:620]

    return {
        "title": title,
        "url": WSTS_URL,
        "summary": summary,
        "market_2026": f"${market_2026}T" if market_2026 else "—",
        "market_2027": f"${market_2027}T" if market_2027 else "—",
        "growth_2026": f"+{growth_2026}%" if growth_2026 else "—",
        "memory_growth": f"+{memory_growth}%" if memory_growth else "—",
        "memory_size": f"${memory_size}T" if memory_size else "—",
        "logic_growth": f"+{logic_growth}%" if logic_growth else "—",
        "logic_size": f"${logic_size}B" if logic_size else "—",
    }


# ---------------------------------------------------------------------------
# 2) TrendForce DRAM / NAND 现货
# ---------------------------------------------------------------------------
def _parse_trendforce_spot(page: str, category: str) -> List[Dict[str, Any]]:
    updates = re.search(r"Last Update\s*([0-9\-: ]+\(GMT\+8\))", page, re.I)
    last_update = updates.group(1).strip() if updates else ""
    items: List[Dict[str, Any]] = []
    rows = re.findall(r"<tr>(.*?)</tr>", page, re.S)
    for row in rows:
        cells = re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)
        if len(cells) < 6:
            continue
        values = [_strip_tags(cell) for cell in cells]
        name = values[0]
        if not name or "updated on" in name.lower():
            continue
        if len(cells) >= 7:
            high, low, avg, change_text = values[1], values[2], values[5], values[6]
        else:
            high, low, avg, change_text = values[1], values[2], values[3], values[4]
        change, direction = _parse_change(change_text)
        if not re.search(r"\d", avg):
            continue
        items.append(
            {
                "category": category,
                "item": name,
                "high": _fnum(high),
                "low": _fnum(low),
                "avg": _fnum(avg),
                "change_pct": change,
                "direction": direction,
                "last_update": last_update,
            }
        )
    return items


def fetch_trendforce(fetcher: Fetcher) -> Dict[str, Any]:
    items: List[Dict[str, Any]] = []
    updates: Dict[str, str] = {}
    errors: List[str] = []

    for category, url in (("DRAM", DRAM_SPOT_URL), ("NAND", NAND_SPOT_URL)):
        try:
            resp = fetcher.get(url)
            parsed = _parse_trendforce_spot(resp.text, category)
            if parsed:
                items.extend(parsed)
                updates[category] = parsed[0].get("last_update", "")
            else:
                errors.append(f"{category} 无有效行")
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{category}: {exc}")

    if not items:
        raise SourceError("；".join(errors) or "TrendForce 现货为空")

    deduped: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for item in items:
        deduped[(item["category"], item["item"])] = item

    return {"items": list(deduped.values()), "updates": updates, "partial_errors": errors}


# ---------------------------------------------------------------------------
# 3) 半导体板块：东财优先，腾讯概念板块兜底
# ---------------------------------------------------------------------------
def fetch_eastmoney_sector(fetcher: Fetcher) -> Dict[str, Any]:
    params = {
        "pn": 1,
        "pz": 300,
        "po": 1,
        "np": 1,
        "fltt": 2,
        "invt": 2,
        "fid": "f3",
        "fs": "m:90+t:2",
        "fields": "f2,f3,f12,f14,f20,f8",
    }
    resp = fetcher.get(
        EM_SECTOR_URL,
        params=params,
        headers={"Referer": "https://quote.eastmoney.com/"},
        retries=1,
        timeout=6.0,
    )
    payload = resp.json()
    rows = ((payload.get("data") or {}).get("diff")) or []
    if not rows:
        raise SourceError("东财板块接口返回空数据")
    board = None
    for row in rows:
        name = str(row.get("f14", ""))
        if "半导体" in name or "芯片" in name or "集成电路" in name:
            board = row
            break
    if board is None:
        raise SourceError("未找到半导体板块")
    return {
        "provider": "东方财富",
        "name": board.get("f14"),
        "code": board.get("f12"),
        "change_pct": _fnum(board.get("f3")),
        "turnover": _fnum(board.get("f8")),
        "market_cap": _fnum(board.get("f20")),
    }


def fetch_tencent_sector(fetcher: Fetcher) -> Dict[str, Any]:
    """腾讯概念板块行情：东财 push2 不可用时的稳定兜底。"""
    symbols = [code for code, _ in TENCENT_SEMI_BOARDS]
    resp = fetcher.get(
        TENCENT_QUOTE_URL + ",".join(symbols),
        headers={"Referer": "https://gu.qq.com/"},
    )
    text = resp.content.decode("gbk", errors="ignore")
    parsed: Dict[str, Dict[str, Any]] = {}
    for match in re.finditer(r'v_([a-zA-Z0-9]+)="([^"]*)"', text):
        quote = _parse_tencent_quote(match.group(1), match.group(2).split("~"))
        if quote:
            parsed[quote["symbol"]] = quote

    for symbol, fallback_name in TENCENT_SEMI_BOARDS:
        quote = parsed.get(symbol)
        if quote and quote.get("price"):
            return {
                "provider": "腾讯板块",
                "name": quote.get("name") or fallback_name,
                "code": quote.get("code"),
                "change_pct": _fnum(quote.get("change_pct")),
                "price": _fnum(quote.get("price")),
                "time": quote.get("time"),
            }
    raise SourceError("腾讯板块行情返回为空")


def fetch_sector(fetcher: Fetcher) -> Dict[str, Any]:
    """先试东财，失败后自动切换腾讯板块，保证板块数据可用。"""
    try:
        sector = fetch_eastmoney_sector(fetcher)
        sector["note"] = ""
        return sector
    except Exception as em_exc:  # noqa: BLE001
        sector = fetch_tencent_sector(fetcher)
        sector["note"] = f"东财 push2 不可用，已自动切换腾讯板块（{em_exc}）"
        return sector


# ---------------------------------------------------------------------------
# 4) 东财业绩预告
# ---------------------------------------------------------------------------
def fetch_eastmoney_forecasts(
    fetcher: Fetcher, codes: Iterable[str]
) -> List[Dict[str, Any]]:
    code_list = list(dict.fromkeys(codes))
    filter_expr = "(SECURITY_CODE in (" + ",".join(f'"{c}"' for c in code_list) + "))"
    params = {
        "reportName": "RPT_PUBLIC_OP_NEWPREDICT",
        "columns": (
            "SECURITY_CODE,SECURITY_NAME_ABBR,NOTICE_DATE,REPORT_DATE,"
            "PREDICT_FINANCE,FORECAST_STATE,PREDICT_RATIO_LOWER,PREDICT_RATIO_UPPER"
        ),
        "pageNumber": 1,
        "pageSize": 400,
        "sortTypes": -1,
        "sortColumns": "NOTICE_DATE",
        "filter": filter_expr,
    }
    resp = fetcher.get(EM_FORECAST_URL, params=params, retries=2)
    payload = resp.json()
    if not payload.get("success"):
        raise SourceError(payload.get("message") or "东财业绩预告接口失败")
    rows = ((payload.get("result") or {}).get("data")) or []
    if not rows:
        raise SourceError("东财业绩预告为空")

    grouped: Dict[str, Dict[str, Any]] = {}
    for row in rows:
        code = str(row.get("SECURITY_CODE", ""))
        notice = str(row.get("NOTICE_DATE", ""))[:10]
        report = str(row.get("REPORT_DATE", ""))[:10]
        key = (notice, report)
        bucket = grouped.get(code)
        if bucket is None or key > bucket["key"]:
            grouped[code] = {"key": key, "code": code, "rows": [row]}
        elif key == bucket["key"]:
            bucket["rows"].append(row)

    state_map = {
        "increase": "预增",
        "reduction": "预减",
        "turnaround": "扭亏",
        "loss": "首亏",
        "continue_loss": "续亏",
        "uncertain": "不确定",
    }
    results: List[Dict[str, Any]] = []
    for code, bucket in grouped.items():
        metrics = bucket["rows"]
        preferred = next(
            (
                m
                for m in metrics
                if "归属于上市公司股东的净利润" in str(m.get("PREDICT_FINANCE", ""))
            ),
            metrics[0],
        )
        state = state_map.get(
            str(preferred.get("FORECAST_STATE", "")),
            str(preferred.get("FORECAST_STATE", "")),
        )
        results.append(
            {
                "code": code,
                "name": preferred.get("SECURITY_NAME_ABBR", ""),
                "notice_date": bucket["key"][0],
                "report_date": bucket["key"][1],
                "metric": preferred.get("PREDICT_FINANCE", ""),
                "state": state,
                "ratio_lower": _fnum(preferred.get("PREDICT_RATIO_LOWER")),
                "ratio_upper": _fnum(preferred.get("PREDICT_RATIO_UPPER")),
            }
        )
    results.sort(key=lambda item: item["notice_date"], reverse=True)
    return results


# ---------------------------------------------------------------------------
# 5) 腾讯行情
# ---------------------------------------------------------------------------
def _parse_tencent_quote(symbol: str, parts: List[str]) -> Optional[Dict[str, Any]]:
    if len(parts) < 35:
        return None
    time_index = None
    for index, part in enumerate(parts):
        if re.match(r"^\d{14}$", part) or re.match(
            r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$", part
        ):
            time_index = index
            break
    if time_index is None or len(parts) <= time_index + 4:
        return None

    turnover = None
    if len(parts) > 38 and re.match(r"^-?[\d.]+$", parts[37]):
        turnover = _fnum(parts[37])

    return {
        "symbol": symbol,
        "code": parts[2],
        "name": parts[1],
        "price": _fnum(parts[3]),
        "prev_close": _fnum(parts[4]),
        "change": _fnum(parts[time_index + 1]),
        "change_pct": _fnum(parts[time_index + 2]),
        "high": _fnum(parts[time_index + 3]),
        "low": _fnum(parts[time_index + 4]),
        "turnover": turnover,
        "time": parts[time_index],
        "is_us": symbol.startswith("us"),
    }


def fetch_tencent_quotes(
    fetcher: Fetcher, symbols: Iterable[str]
) -> List[Dict[str, Any]]:
    symbol_list = list(dict.fromkeys(symbols))
    if not symbol_list:
        raise SourceError("未指定行情代码")
    resp = fetcher.get(
        TENCENT_QUOTE_URL + ",".join(symbol_list),
        headers={"Referer": "https://gu.qq.com/"},
    )
    text = resp.content.decode("gbk", errors="ignore")
    quotes: List[Dict[str, Any]] = []
    for match in re.finditer(r'v_([a-zA-Z0-9]+)="([^"]*)"', text):
        quote = _parse_tencent_quote(match.group(1), match.group(2).split("~"))
        if quote:
            quotes.append(quote)
    if not quotes:
        raise SourceError("腾讯行情返回为空")
    return quotes


# ---------------------------------------------------------------------------
# 6) 腾讯 90 日 K 线
# ---------------------------------------------------------------------------
def fetch_tencent_kline(
    fetcher: Fetcher, symbol: str, days: int = 90
) -> List[Dict[str, Any]]:
    params = {"param": f"{symbol},day,,,{days},qfq"}
    resp = fetcher.get(
        TENCENT_KLINE_URL, params=params, headers={"Referer": "https://gu.qq.com/"}
    )
    payload = resp.json()
    block = ((payload.get("data") or {}).get(symbol)) or {}
    rows = block.get("qfqday") or block.get("day") or []
    points: List[Dict[str, Any]] = []
    for row in rows:
        if len(row) < 6:
            continue
        points.append(
            {
                "date": row[0],
                "open": _fnum(row[1]),
                "close": _fnum(row[2]),
                "high": _fnum(row[3]),
                "low": _fnum(row[4]),
                "volume": _fnum(row[5]),
            }
        )
    if not points:
        raise SourceError(f"{symbol} K 线为空")
    return points


# ---------------------------------------------------------------------------
# 7) 新浪 7x24 快讯
# ---------------------------------------------------------------------------
def fetch_sina_news(fetcher: Fetcher, limit: int = 40) -> List[Dict[str, Any]]:
    params = {
        "page": 1,
        "page_size": limit,
        "zhibo_id": 152,
        "tag_id": 0,
        "dire": "f",
        "dpc": 1,
        "type": 0,
    }
    resp = fetcher.get(SINA_FEED_URL, params=params)
    payload = resp.json()
    items = (
        ((payload.get("result") or {}).get("data") or {}).get("feed", {}).get("list")
        or []
    )
    news: List[Dict[str, Any]] = []
    for item in items:
        text = _strip_tags(str(item.get("rich_text", "")))
        if not text:
            continue
        news.append(
            {
                "id": f"sina-{item.get('id')}",
                "source": "新浪",
                "title": text,
                "time": str(item.get("create_time", "")),
                "url": "https://finance.sina.com.cn/7x24/",
            }
        )
    if not news:
        raise SourceError("新浪快讯返回为空")
    return news


# ---------------------------------------------------------------------------
# 8) 东财 7x24 快讯
# ---------------------------------------------------------------------------
def fetch_eastmoney_news(fetcher: Fetcher, limit: int = 40) -> List[Dict[str, Any]]:
    params = {
        "client": "web",
        "biz": "web_news_col",
        "fastColumn": 102,
        "sortEnd": "",
        "pageSize": limit,
        "req_trace": "1",
    }
    resp = fetcher.get(EM_FASTNEWS_URL, params=params)
    payload = resp.json()
    if str(payload.get("code")) not in {"1", "0"}:
        raise SourceError(payload.get("message") or "东财快讯接口失败")
    items = ((payload.get("data") or {}).get("fastNewsList")) or []
    news: List[Dict[str, Any]] = []
    for item in items:
        text = _strip_tags(str(item.get("summary") or item.get("title") or ""))
        if not text:
            continue
        news.append(
            {
                "id": f"em-{item.get('code')}",
                "source": "东财",
                "title": text,
                "time": str(item.get("showTime", "")),
                "url": "https://kuaixun.eastmoney.com/",
            }
        )
    if not news:
        raise SourceError("东财快讯返回为空")
    return news
