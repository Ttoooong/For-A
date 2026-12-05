"""TrendForce 存储现货价格数据源。

解析 TrendForce 的 DRAM / NAND Flash 现货价格页（Session Average 与涨跌幅），
属 TIER_SPOT_QUOTE 层。覆盖 DRAM 颗粒、模组、GDDR 与 NAND 晶圆/卡片等品种。
"""

from __future__ import annotations

import html as html_lib
import logging
import re
from datetime import datetime
from typing import Dict, List, Optional, Tuple

from .base import CollectContext, CollectResult, SemiSource
from ..models import Price, SourceStatus

logger = logging.getLogger(__name__)

DRAM_URL = "https://www.trendforce.com/price/dram"
FLASH_URL = "https://www.trendforce.com/price/flash"

# 各页面中属于「现货」的表格下标（0 起）；合约价格表不计入现货口径
_SPOT_TABLES: Dict[str, set] = {
    DRAM_URL: {0, 2, 3, 4},
    FLASH_URL: {0, 2, 3},
}

# TrendForce 展示名 -> 统一品种代码（用于价格序列与静态页文件名）
_ALIASES: Dict[str, str] = {
    "DDR5 16Gb (2Gx8) 4800/5600": "DDR5-16Gb",
    "DDR5 16Gb (2Gx8) eTT": "DDR5-16Gb-eTT",
    "DDR4 16Gb (2Gx8) 3200": "DDR4-16Gb",
    "DDR4 16Gb (2Gx8) eTT": "DDR4-16Gb-eTT",
    "DDR4 8Gb (1Gx8) 3200": "DDR4-8Gb",
    "DDR4 8Gb (1Gx8) eTT": "DDR4-8Gb-eTT",
    "DDR3 4Gb 512Mx8 1600/1866": "DDR3-4Gb",
    "DDR5 8GB SO-DIMM": "DDR5-SODIMM-8GB",
    "DDR4 16GB SO-DIMM": "DDR4-SODIMM-16GB",
    "DDR4 8GB SO-DIMM": "DDR4-SODIMM-8GB",
    "DDR5 UDIMM 16GB 4800/5600": "DDR5-UDIMM-16GB",
    "DDR5 RDIMM 32GB 4800/5600": "DDR5-RDIMM-32GB",
    "DDR4 UDIMM 16GB 3200": "DDR4-UDIMM-16GB",
    "GDDR5 8Gb": "GDDR5-8Gb",
    "GDDR6 8Gb": "GDDR6-8Gb",
    "SLC 2Gb 256MBx8": "NAND-SLC-2Gb",
    "SLC 1Gb 128MBx8": "NAND-SLC-1Gb",
    "MLC 64Gb 8GBx8": "NAND-MLC-64Gb",
    "MLC 32Gb 4GBx8": "NAND-MLC-32Gb",
    "NAND 128Gb 16Gx8 MLC": "NAND-MLC-128Gb",
    "NAND 64Gb 8Gx8 MLC": "NAND-64Gb-MLC",
    "NAND 32Gb 4Gx8 MLC": "NAND-32Gb-MLC",
    "512Gb TLC": "NAND-TLC-512Gb",
    "256Gb TLC": "NAND-TLC-256Gb",
    "128Gb TLC": "NAND-TLC-128Gb",
    "MicroSD 16GB": "MicroSD-16GB",
    "MicroSD 32GB": "MicroSD-32GB",
    "MicroSD 64GB": "MicroSD-64GB",
    "MicroSD 128GB": "MicroSD-128GB",
}


class TrendforceSpotSource(SemiSource):
    """TrendForce 存储现货报价数据源。"""

    name = "trendforce_spot"

    def run(self, ctx: CollectContext) -> CollectResult:
        """抓取 DRAM 与 NAND Flash 现货价格。"""
        prices: List[Price] = []
        errors: List[str] = []
        for url in (DRAM_URL, FLASH_URL):
            try:
                html = ctx.client.get_text(url, headers={"Accept": "text/html"})
                prices.extend(self._parse_page(html, url))
            except Exception as exc:  # noqa: BLE001
                logger.warning("TrendForce 现货页失败 %s: %s", url, exc)
                errors.append(f"{url}: {exc}")
        if not prices:
            detail = "未解析到现货价格" + (f"（{'; '.join(errors)}）" if errors else "")
            return CollectResult(
                source_status=SourceStatus(source=self.name, ok=False, detail=detail)
            )
        return CollectResult(
            prices=prices,
            source_status=SourceStatus(source=self.name, ok=True, detail=f"{len(prices)} 个品种"),
        )

    def _parse_page(self, html: str, url: str) -> List[Price]:
        """解析单页中的现货价格表。"""
        category = "NAND现货" if url == FLASH_URL else "DRAM现货"
        accepted = _SPOT_TABLES.get(url, set())
        tables = re.findall(r"<table[\s\S]*?</table>", html)
        now = datetime.now().isoformat(timespec="seconds")
        prices: List[Price] = []
        seen: set = set()
        for idx, table in enumerate(tables):
            if idx not in accepted:
                continue
            for variety, avg, change in self._parse_rows(table):
                code = _ALIASES.get(variety) or _slug(variety)
                if not code or code in seen:
                    continue
                seen.add(code)
                prices.append(Price(
                    variety=code,
                    price=avg,
                    unit="USD",
                    change_pct=change,
                    source="TrendForce",
                    quoted_at=now,
                    note=category,
                ))
        return prices

    @staticmethod
    def _parse_rows(table_html: str) -> List[Tuple[str, Optional[float], Optional[float]]]:
        """从一张价格表提取 (品种名, 现货均价, 涨跌幅%)。"""
        rows: List[Tuple[str, Optional[float], Optional[float]]] = []
        for row_html in re.findall(r"<tr[^>]*>([\s\S]*?)</tr>", table_html):
            cells = re.findall(r"<td[^>]*>([\s\S]*?)</td>", row_html)
            if len(cells) < 3:
                continue
            name = _plain(cells[0])
            if not name:
                continue
            nums: List[float] = []
            for cell in cells[1:]:
                text = _plain(cell)
                if re.fullmatch(r"-?\d+(?:\.\d+)?", text):
                    nums.append(float(text))
            if len(nums) < 3:
                continue
            # 依次为 Daily High / Daily Low / Session High / Session Low / Session Average
            avg = nums[4] if len(nums) >= 5 else nums[-1]
            change = None
            for cell in cells:
                text = _plain(cell)
                m = re.search(r"([+-]?\d+(?:\.\d+)?)\s*%", text)
                if m:
                    change = float(m.group(1))
                    break
            rows.append((name, avg, change))
        return rows


def _plain(cell_html: str) -> str:
    """去掉标签与多余空白，得到单元格纯文本。"""
    text = re.sub(r"<[^>]+>", " ", cell_html)
    text = html_lib.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def _slug(name: str) -> str:
    """未知品种名的兜底编码：仅保留字母数字，短横线连接。"""
    return re.sub(r"[^0-9A-Za-z]+", "-", name).strip("-")
