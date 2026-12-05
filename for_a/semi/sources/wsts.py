"""WSTS 全球半导体市场预测采集器。

关键事实与坑：

1. **网页上的预测表是 PNG 图片，不是 HTML 表格**。``https://www.wsts.org/76/Recent-News-Release``
   只给出新闻稿与 PDF 链接，真正的数字在官方 PDF 里。
2. **PDF 解析走两级降级**：
   * 优先用 ``pdftotext -layout``（保留列对齐，是这种数字表格唯一可靠的解析方式）；
   * 环境里没有 ``pdftotext`` 时退回 ``pypdf``（可选依赖，**不写进硬依赖**，
     导入失败就明确报「PDF 解析不可用」，而不是悄悄跳过整个源）。
3. **这是半年一次的预测，不是已实现的月度销售额**。因此 ``period_type`` 恒为
   ``forecast``，绝不与实际值混进同一条序列。
4. **不同预测版本（Spring / Autumn）会给出不同的数字**，直接用「年份」当期间会让
   新版本覆盖旧版本。所以期间编码成 ``2026@2026-12``：
   ``年份@预测版本年月``，既保留「预测的是哪一年」，又能区分版本。
"""

from __future__ import annotations

import logging
import os
import re
import subprocess
import tempfile
from datetime import datetime
from typing import Dict, List, Optional, Tuple

from ..models import TIER_OFFICIAL, Observation
from .base import CollectContext, CollectResult, SemiSource

logger = logging.getLogger(__name__)

NEWS_PATH = "/76/Recent-News-Release"
ARCHIVE_PATH = "/76/PRESS-ARCHIVE"

#: 兜底用的官方 PDF（2026 年秋季预测版）。列表页扫不到 PDF 时用它。
FALLBACK_PDF_URL = (
    "https://www.wsts.org/esraCMS/extension/media/f/WST/7884/"
    "WSTS-Autumn-FC-Release-2026-12-01-draft.pdf"
)

#: PDF 链接特征：URL 里带 ``FC-Release`` 的是**预测**版本（半年度），
#: 其它 ``.pdf``（如 Q2-Release）是季度实际统计，不是本模块要的预测表。
_PDF_LINK_RE = re.compile(r'href="([^"]+\.pdf[^"]*)"', re.I)
#: 从新闻列表页 / 归档页里找预测版 PDF：路径含 ``FC-Release``。
_FORECAST_PDF_RE = re.compile(r'href="([^"]*FC-Release[^"]*\.pdf)"', re.I)
#: 预测版本识别：``Spring 2026`` / ``Autumn 2026`` / ``December 1, 2026``。
_SEASON_RE = re.compile(r"\b(Spring|Autumn)\s+(20\d{2})\b", re.I)
_DATE_RE = re.compile(r"(January|February|March|April|May|June|July|August|September|October|November|December)\s+(\d{1,2}),\s*(20\d{2})")

#: WSTS 表格行标签 -> 指标码。**只映射 taxonomy 里已存在的指标码**，
#: 地区行（Americas / Europe / Japan / Asia Pacific）与
#: Integrated Circuits 行本轮不映射（taxonomy 里没有对应指标码）。
#:
#: 注意 ``Total World - $M`` 与 ``Total Products - $M`` 是**同一口径的两行**
#: （前者按地区汇总，后者按产品类别汇总，总额相等），只能收一行，
#: 否则同一个 (指标, 期间) 会出现两条重复观测。这里只收 ``Total World``。
_ROW_TO_INDICATOR: Dict[str, str] = {
    "total world - $m": "wsts.total.market",
    "memory": "wsts.memory.market",
    "logic": "wsts.logic.market",
    "micro": "wsts.micro.market",
    "analog": "wsts.analog.market",
    "discrete semiconductors": "wsts.discrete.market",
    "optoelectronics": "wsts.opto.market",
    "sensors": "wsts.sensor.market",
}

#: 表格里的年份列。用列位置识别，避免把同比增速列当成金额列。
_YEAR_RE = re.compile(r"\b(20\d{2})\b")
#: 数值行：一行里至少要有若干个「数字,数字」组。
_ROW_NUM_RE = re.compile(r"-?[\d,]+(?:\.\d+)?")


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def _discover_pdf_url(ctx: CollectContext, host: str) -> Tuple[str, str]:
    """在新闻列表页 / 归档页里找最新的预测版 PDF。

    返回 ``(pdf_url, 版本说明)``。找不到就返回兜底常量。
    """
    headers = {"Referer": f"https://{host}/"}
    candidates: List[str] = []
    for path in (NEWS_PATH, ARCHIVE_PATH):
        url = f"https://{host}{path}"
        try:
            html = ctx.http.get_text(url, encoding="utf-8", headers=headers)
        except Exception as exc:  # noqa: BLE001 —— 单页失败不影响其它页
            logger.warning("WSTS 页面抓取失败 %s: %s", path, exc)
            continue
        ctx.capture(f"wsts_{path.strip('/').replace('/', '_')}", html)
        found = _FORECAST_PDF_RE.findall(html)
        for item in found:
            if item.startswith("/"):
                item = f"https://{host}{item}"
            if item not in candidates:
                candidates.append(item)
    if candidates:
        return candidates[0], "列表页扫描"
    return FALLBACK_PDF_URL, "兜底常量"


def _pdf_text_via_pdftotext(url: str) -> Optional[str]:
    """用 ``pdftotext -layout`` 解析 PDF。环境没有该命令时返回 ``None``。"""
    binary = "pdftotext"
    try:
        with tempfile.TemporaryDirectory() as tmp_dir:
            pdf_path = os.path.join(tmp_dir, "doc.pdf")
            txt_path = os.path.join(tmp_dir, "doc.txt")
            # 先把 PDF 落到本地；-layout 保留列对齐，数字表格必须用它
            import requests  # 局部导入：仅本降级路径需要

            resp = requests.get(url, timeout=30, headers={"User-Agent": "Mozilla/5.0"})
            resp.raise_for_status()
            with open(pdf_path, "wb") as fp:
                fp.write(resp.content)
            proc = subprocess.run(
                [binary, "-layout", pdf_path, txt_path],
                capture_output=True,
                timeout=60,
            )
            if proc.returncode != 0 or not os.path.exists(txt_path):
                logger.warning("pdftotext 解析失败 %s: %s", url, proc.stderr[:200])
                return None
            with open(txt_path, "r", encoding="utf-8", errors="ignore") as fp:
                return fp.read()
    except FileNotFoundError:
        logger.info("环境无 pdftotext，改用 pypdf 降级解析")
        return None
    except Exception as exc:  # noqa: BLE001 —— 解析失败由调用方降级处理
        logger.warning("pdftotext 路径异常 %s: %s", url, exc)
        return None


def _pdf_text_via_pypdf(url: str) -> Optional[str]:
    """用可选依赖 ``pypdf`` 解析 PDF。没有该依赖时返回 ``None``。"""
    try:
        import pypdf  # 可选依赖，缺失时由调用方报错
    except ImportError:
        logger.info("环境无 pypdf，无法解析 PDF")
        return None
    try:
        import io

        import requests

        resp = requests.get(url, timeout=30, headers={"User-Agent": "Mozilla/5.0"})
        resp.raise_for_status()
        reader = pypdf.PdfReader(io.BytesIO(resp.content))
        return "\n".join(page.extract_text() or "" for page in reader.pages)
    except Exception as exc:  # noqa: BLE001 —— 解析失败由调用方报错
        logger.warning("pypdf 解析失败 %s: %s", url, exc)
        return None


def extract_pdf_text(url: str) -> Tuple[str, str]:
    """两级降级抽取 PDF 文本。返回 ``(文本, 使用的解析器)``。

    两者都不可用时返回 ``("", "")``，调用方据此给出明确的错误说明。
    """
    text = _pdf_text_via_pdftotext(url)
    if text:
        return text, "pdftotext"
    text = _pdf_text_via_pypdf(url)
    if text:
        return text, "pypdf"
    return "", ""


def _detect_vintage(text: str) -> str:
    """识别预测版本，返回 ``YYYY-MM``。识别不到就用当前月份。"""
    season = _SEASON_RE.search(text)
    date = _DATE_RE.search(text)
    if date:
        month = date.group(1)
        year = date.group(3)
        month_map = {
            "January": 1, "February": 2, "March": 3, "April": 4,
            "May": 5, "June": 6, "July": 7, "August": 8,
            "September": 9, "October": 10, "November": 11, "December": 12,
        }
        return f"{year}-{month_map.get(month, 1):02d}"
    if season:
        year = season.group(2)
        return f"{year}-06" if season.group(1).lower() == "spring" else f"{year}-12"
    return datetime.now().strftime("%Y-%m")


def _parse_table(text: str) -> List[Tuple[str, List[float]]]:
    """从 PDF 文本里解析出 ``(行标签, 各年金额)``。

    PDF 表格的排版是「标签 + N 个金额列（US$M）+ N 个同比增速列」。
    两组都是纯数字，靠顺序猜有风险，但**列位置在表头与数据行之间并不对齐**
    （表头缩进比数据行多，``pdftotext -layout`` 对齐的是各列右端），
    所以按位置切也不可靠。

    折中做法：**先按空白把数据行切成 token**，标签是第一个纯文本 token，
    其后全是数字 token。金额列一定排在同比列之前（表结构固定），
    所以取前 N 个数字 token 即为各年金额；N 由表头的年份列数决定。
    这比按字符位置切稳得多，也比「先验的同比列识别」简单。
    """
    header = _detect_header(text)
    if header is None:
        return []
    years, _columns = header
    column_count = len(years)

    rows: List[Tuple[str, List[float]]] = []
    for line in text.split("\n"):
        if not line.strip():
            continue
        tokens = line.split()
        if len(tokens) < 1 + column_count:
            continue
        # 行标签可能含多个 token（``Total World - $M`` / ``Discrete Semiconductors``），
        # 且里面带 ``$`` 与 ``-``。这里从左往右吃掉「非纯数字」的 token 作为标签，
        # 直到遇到第一个能当数字解析的 token 为止。
        label_parts: List[str] = []
        index = 0
        while index < len(tokens):
            token = tokens[index]
            try:
                float(token.replace(",", ""))
                break
            except ValueError:
                label_parts.append(token)
                index += 1
        if not label_parts:
            continue
        label = _clean(" ".join(label_parts)).lower()
        # 标签必须以字母开头，否则是正文行
        if not label[0].isalpha():
            continue
        numbers: List[float] = []
        for token in tokens[index:]:
            try:
                numbers.append(float(token.replace(",", "")))
            except ValueError:
                break
        if len(numbers) < column_count:
            continue
        rows.append((label, numbers[:column_count]))
    return rows


def _slice_column(line: str, start: int, end: int) -> str:
    """按列起始位置从数据行里切出片段。

    PDF 表格用空格对齐，各列的**起始位置**在表头与数据行之间是对齐的。
    但列宽不能按表头的年份宽度算 —— 表头只有 4 个字符宽，而金额可能是
    ``1,803,240``（9 个字符）。所以从列起点向后一直取到空白为止，
    才能拿到完整的数字（含千分位逗号）。
    """
    if start >= len(line):
        return ""
    chunk = line[start:]
    # 取到下一个空白为止（金额本身不含空格）
    stop = len(chunk)
    for index, char in enumerate(chunk):
        if char.isspace():
            stop = index
            break
    return chunk[:stop]


class WstsForecastSource(SemiSource):
    """WSTS 全球半导体市场规模预测（半年一次，PDF 原文）。"""

    name = "wsts_forecast"
    tier = TIER_OFFICIAL

    def collect(self, ctx: CollectContext) -> CollectResult:
        result = CollectResult(source_name=self.name, tier=self.tier)
        try:
            return self._collect(ctx, result)
        except Exception as exc:  # noqa: BLE001 —— 单源失败必须被隔离
            logger.warning("WSTS 预测采集失败: %s", exc)
            result.ok = False
            result.error = f"WSTS 预测采集异常: {exc}"
            return result

    def _collect(self, ctx: CollectContext, result: CollectResult) -> CollectResult:
        host = ctx.host("wsts", "www.wsts.org")
        pdf_url, how = _discover_pdf_url(ctx, host)
        logger.info("WSTS 预测 PDF: %s (%s)", pdf_url, how)

        text, parser = extract_pdf_text(pdf_url)
        if not text:
            result.ok = False
            result.error = (
                "PDF 解析不可用：环境中既没有 pdftotext 命令，也没有安装可选依赖 pypdf，"
                "无法解析 WSTS 官方预测 PDF（本源只此一个入口，网页上的表是图片无法解析）"
            )
            return result
        ctx.capture("wsts_forecast_pdf_text", text)

        vintage = _detect_vintage(text)
        rows = _parse_table(text)
        if not rows:
            result.ok = False
            result.error = "PDF 文本已提取但未解析出预测表格行（PDF 版式可能已变化）"
            return result

        # 表头年份：2025 / 2026 / 2027。表里出现的第一个年份通常是上一年（已有实际值），
        # 后面才是预测年。这里全部按预测处理 —— 本源只发布预测口径。
        years = _detect_years(text)
        retrieved = ctx.now or datetime.now()
        matched = 0
        for label, values in rows:
            indicator = _ROW_TO_INDICATOR.get(label)
            if indicator is None:
                continue
            matched += 1
            for year, value in zip(years, values):
                if year is None or value <= 0:
                    continue
                # 期间编码 ``年份@预测版本年月``：既标明预测的是哪一年，
                # 又让 Spring / Autumn 两个版本互不覆盖。
                period = f"{year}@{vintage}"
                result.observations.append(
                    Observation(
                        indicator_code=indicator,
                        period=period,
                        # 半年一次的预测值，**不是**已实现销售额，恒为 forecast
                        period_type="forecast",
                        value_num=float(value),
                        value_text=str(int(value)) if float(value).is_integer() else str(value),
                        unit="US$M",
                        raw_text=f"{label} {year}: {value:,.0f} US$M（{vintage} 预测版）",
                        source_name="WSTS",
                        source_url=pdf_url,
                        tier=TIER_OFFICIAL,
                        retrieved_at=retrieved,
                    )
                )

        if matched == 0:
            result.ok = False
            result.error = "PDF 表格已解析，但未匹配到任何已知指标行（行标签可能已变化）"
            return result
        result.ok = bool(result.observations)
        if not result.ok:
            result.error = "WSTS 预测表未产出任何观测值"
        return result


def _detect_header(text: str) -> Optional[Tuple[List[int], List[Tuple[int, int]]]]:
    """定位预测表的表头行，返回 ``(年份列表, 各列的字符区间)``。

    表头形如 ``2025  2026  2027   2025  2026  2027``：
    左边一组是金额列（US$M），右边一组是同比增速列。两组的**空白间隔并不大**
    （列宽只有 4 个字符），靠间隔切不开 —— 真正的信号是**年份序列重复出现**：
    ``[2025, 2026, 2027]`` 出现两次时，前一半就是金额列。
    """
    best: Optional[Tuple[List[int], List[Tuple[int, int]]]] = None
    for line in text.split("\n"):
        matches = list(_YEAR_RE.finditer(line))
        if len(matches) < 4:
            continue
        years = [int(item.group(1)) for item in matches]
        # 找重复的年份序列：年份序列的后半段与前半段相同
        split_at = 0
        for index in range(1, len(years)):
            if years[index:] == years[: len(years) - index]:
                split_at = index
                break
        if split_at < 2:
            continue
        amount_matches = matches[:split_at]
        amount_years = [int(item.group(1)) for item in amount_matches]
        if best is None or len(amount_years) > len(best[0]):
            columns = [(item.start(), item.end()) for item in amount_matches]
            best = (amount_years, columns)
    return best


def _detect_years(text: str) -> List[int]:
    """表头里的金额列年份顺序（2025 / 2026 / 2027）。"""
    header = _detect_header(text)
    if header is None:
        return []
    return header[0]
