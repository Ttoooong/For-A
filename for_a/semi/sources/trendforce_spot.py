"""TrendForce 现货价采集器。

三个关键事实，都必须靠代码解决而不是靠猜：

1. **所有 ``/price/*`` 子路径返回的是同一个 SPA 页面**，里面同时含 DRAM 颗粒、
   Module、GDDR 等多张表。所以不能按 URL 猜表格内容，必须**按表头关键词 + 条目名**
   在解析结果里定位目标表。
2. **各表表头并不一致**：颗粒表是 ``Daily High / Daily Low / Session Average /
   Session Change``，模组表是 ``Session High / Session Low / Session Average /
   Average Change``，而 ``Weekly High`` 只出现在周报价表里。所以列名必须**逐表**匹配，
   不能写死一套全局列名。
3. **历史价格在会员墙内**（``/member/redirect/priceChart`` 返回 403，页面标注
   "Silver Membership: Only USD 4K/year"）。本模块只能拿到「当前时点」快照，
   时间序列靠本系统每天自己累积。

涨跌列带 HTML 实体（``&#9660; -0.80 %``），去标签后仍需解实体才能取到数值。
单位在 HTML 里没有声明（JS 中为 ``currency='USD'``），属推断结果，标记待复核。
"""

from __future__ import annotations

import html as html_lib
import logging
import re
from datetime import datetime
from typing import Dict, List, Optional, Tuple

from ..models import TIER_SPOT_QUOTE, Price
from ..taxonomy import PRICE_ITEM_TO_INDICATOR
from .base import CollectContext, CollectResult, SemiSource

logger = logging.getLogger(__name__)

DRAM_PATH = "/price/dram/dram_spot"
FLASH_PATH = "/price/flash/flash_spot"

#: 我们关心的条目名 -> 分类。条目名与 TrendForce 页面上的写法一致。
WANTED_ITEMS: Dict[str, str] = {
    "DDR5 16Gb (2Gx8) 4800/5600": "dram",
    "DDR5 16Gb (2Gx8) eTT": "dram",
    "DDR4 16Gb (2Gx8) 3200": "dram",
    "DDR4 8Gb (1Gx8) 3200": "dram",
    "DDR3 4Gb 512Mx8 1600/1866": "dram",
    "DDR5 8GB SO-DIMM": "module",
    "GDDR6 8Gb": "gddr",
    "SLC 2Gb 256MBx8": "nand",
    "MLC 64Gb 8GBx8": "nand",
    "NAND 128Gb 16Gx8 MLC": "nand",
    "NAND 64Gb 8Gx8 MLC": "nand",
    "NAND 32Gb 4Gx8 MLC": "nand",
}

#: 各类别可接受的均价列名（按优先级）。颗粒表与模组表列名不同。
_AVG_COLUMNS = ("Session Average", "Average")
#: 各类别可接受的涨跌列名。
_CHANGE_COLUMNS = ("Session Change", "Average Change")
#: 高低价列名候选。
_HIGH_COLUMNS = ("Daily High", "Weekly High", "Session High")
_LOW_COLUMNS = ("Daily Low", "Weekly Low", "Session Low")

_TAG_RE = re.compile(r"<[^>]+>")


def _clean(text: str) -> str:
    """去标签、解 HTML 实体、压空白。"""
    return re.sub(r"\s+", " ", html_lib.unescape(_TAG_RE.sub(" ", text))).strip()


def _to_float(text: str) -> Optional[float]:
    """把 ``▼ -0.80 %`` 这类文本转成数值。

    涨跌列会带箭头符号（``&#9660;`` / ``&#9650;``），解析实体后仍有非数字前缀，
    所以先剥离所有非数字字符再取值。
    """
    text = text.replace(",", "").replace("%", "").replace("$", "").strip()
    if not text or text in {"-", "--", "N/A", "—", "–"}:
        return None
    # 只保留数字、小数点与负号
    cleaned = re.sub(r"[^0-9.\-]", "", text)
    if not cleaned or cleaned in {"-", ".", "-."}:
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None


def _parse_tables(html: str) -> List[dict]:
    """把 HTML 里的 ``<table>`` 拆成 ``{headers, rows}`` 列表。"""
    tables: List[dict] = []
    for raw in re.findall(r"<table[^>]*>(.*?)</table>", html, re.S | re.I):
        header_match = re.search(r"<thead[^>]*>(.*?)</thead>", raw, re.S | re.I)
        body = raw
        headers: List[str] = []
        if header_match:
            body = raw.replace(header_match.group(1), "")
            headers = [
                _clean(cell)
                for cell in re.findall(r"<th[^>]*>(.*?)</th>", header_match.group(1), re.S | re.I)
            ]
        rows: List[List[str]] = []
        for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", body, re.S | re.I):
            cells = [
                _clean(cell)
                for cell in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", tr, re.S | re.I)
            ]
            if cells:
                rows.append(cells)
        if headers and rows:
            tables.append({"headers": headers, "rows": rows})
    return tables


def _pick(headers: List[str], row: List[str], candidates: Tuple[str, ...]) -> Optional[str]:
    """按候选列名依次取值，取第一个能解析成数值的。"""
    for name in candidates:
        if name not in headers:
            continue
        idx = headers.index(name)
        if idx >= len(row):
            continue
        parsed = _to_float(row[idx])
        if parsed is not None:
            return parsed
    return None


def parse_spot_prices(html: str, source_url: str) -> Tuple[List[Price], str]:
    """从现货价页面解析出价格条目。

    返回 ``(价格列表, 页面自带的更新时间)``。更新时间取不到时留空。
    """
    prices: List[Price] = []
    seen: set[str] = set()

    for table in _parse_tables(html):
        headers = table["headers"]
        if "Item" not in headers or "Session Average" not in headers:
            continue
        item_idx = headers.index("Item")
        for row in table["rows"]:
            if len(row) <= item_idx:
                continue
            item = row[item_idx]
            category = WANTED_ITEMS.get(item)
            if category is None or item in seen:
                continue
            seen.add(item)
            prices.append(
                Price(
                    item=item,
                    category=category,
                    high=_pick(headers, row, _HIGH_COLUMNS),
                    low=_pick(headers, row, _LOW_COLUMNS),
                    avg=_pick(headers, row, _AVG_COLUMNS),
                    change_pct=_pick(headers, row, _CHANGE_COLUMNS),
                    currency="USD",
                    quote_time="",
                    source_url=source_url,
                )
            )

    quote_time = ""
    match = re.search(r"Last Update[:\s]*([0-9]{4}-[0-9]{2}-[0-9]{2}[^<(]*)", _clean(html))
    if match:
        quote_time = match.group(1).strip()
    return prices, quote_time


class TrendForceSpotSource(SemiSource):
    """TrendForce DRAM / NAND 现货价。"""

    name = "trendforce_spot"
    tier = TIER_SPOT_QUOTE

    def collect(self, ctx: CollectContext) -> CollectResult:
        result = CollectResult(source_name=self.name, tier=self.tier)
        host = ctx.host("trendforce", "www.trendforce.com")
        base = f"https://{host}"
        headers = {"Referer": f"{base}/"}

        for path in (DRAM_PATH, FLASH_PATH):
            url = f"{base}{path}"
            try:
                page = ctx.http.get_text(url, encoding="utf-8", headers=headers)
            except Exception as exc:  # noqa: BLE001 —— 单页失败不影响其它页
                logger.warning("TrendForce 现货价页面抓取失败 %s: %s", path, exc)
                continue
            ctx.capture(f"trendforce_spot_{path.strip('/').replace('/', '_')}", page)

            prices, quote_time = parse_spot_prices(page, url)
            for price in prices:
                price.quote_time = quote_time or datetime.now().strftime("%Y-%m-%d %H:%M")
                price.retrieved_at = ctx.now or datetime.now()
                result.prices.append(price)

        if not result.prices:
            result.ok = False
            result.error = "未解析到任何现货价条目（页面结构可能已变化）"
            return result
        result.ok = True
        return result


def price_indicator_code(item: str) -> Optional[str]:
    """现货价条目 -> 指标码。"""
    return PRICE_ITEM_TO_INDICATOR.get(item)
