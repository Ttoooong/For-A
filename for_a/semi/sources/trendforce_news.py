"""TrendForce 新闻稿采集器（press release）。

TrendForce 新闻中心的正文是**免费可读的**，比付费墙里的合约价更有价值：新闻稿正文里
会直接写出「3Q26 全球 DRAM 产业营收环比 +24.5% 至 US$192.6 billion」这类带口径的数字。

关键事实与坑：

1. **列表页只有 5 条/页**，翻页参数是 ``?page=1|2|3``；文章 URL 形如
   ``/presscenter/news/YYYYMMDD-NNNNN.html``，**日期就在文件名前缀里**，不用另找
   发布时间字段。
2. **正文在 ``<article class="col-md-8 col-sm-12 presscenter">`` 容器里**，页面还有
   「Previous Article / Next Article」等噪声段落，解析时必须限定在这个容器内，
   否则会把相邻文章的标题混进正文。
3. **正文数字的量级有时自相矛盾**。实测 20261201-13333 写「3Q26 DRAM 产业营收
   US$192.6 billion」，而 WSTS 同期给出的 2026 **全年** DRAM 口径约 1.02 万亿美元，
   单季度不可能超过全年总量。这类数字必须原样留存（``raw_text``）+ 打上
   ``unit_basis_suspect`` 标记，不能默默当成事实写进序列。

因此本模块的策略是：**正文里识别到数字就抽成观测值，但只要量级超过常识上界，
就带 ``unit_basis_suspect`` 标记**，把判断权留给使用者与人工复核。
"""

from __future__ import annotations

import html as html_lib
import logging
import re
from datetime import datetime
from typing import Dict, List, Optional, Tuple

from ..models import (
    FLAG_UNIT_BASIS_SUSPECT,
    TIER_INDUSTRY_PRESS,
    News,
    Observation,
)
from ..taxonomy import SEMI_KEYWORDS
from .base import CollectContext, CollectResult, SemiSource

logger = logging.getLogger(__name__)

LIST_PATH = "/presscenter/news"
ARTICLE_PATH = "/presscenter/news/{slug}.html"

#: 列表页每页 5 篇。翻页深度有限，够用即可。
PAGE_SIZE = 5
MAX_PAGES = 3

#: 正文容器。正文之外还有面包屑、上下篇导航等噪声，必须限定在容器内解析。
_ARTICLE_RE = re.compile(
    r'<article class="col-md-8[^"]*"[^>]*>(.*?)</article>', re.S | re.I
)
#: 页面自带的正文标题。取不到就退回用 ``<title>``。
_H1_RE = re.compile(r"<h1[^>]*>(.*?)</h1>", re.S | re.I)
_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.S | re.I)
#: 列表页里的文章链接。文件名形如 ``20261201-13333``（日期 + 序号）。
_LINK_RE = re.compile(
    r'href="(/presscenter/news/(\d{8}-\d+)\.html)"', re.I
)
_TAG_RE = re.compile(r"<[^>]+>")
_SCRIPT_RE = re.compile(r"<script.*?</script>", re.S | re.I)
_STYLE_RE = re.compile(r"<style.*?</style>", re.S | re.I)

#: 季度写法：``3Q26`` / ``Q3 2026`` / ``2026Q3``。
_QUARTER_PATTERNS = (
    re.compile(r"\b([1-4])Q\s?(\d{2})\b"),
    re.compile(r"\bQ([1-4])\s?(\d{4})\b"),
    re.compile(r"\b(\d{4})Q([1-4])\b"),
)

#: 金额单位 -> 折算成美元后的倍率。
_UNIT_SCALE = {
    "billion": 1_000_000_000.0,
    "bn": 1_000_000_000.0,
    "trillion": 1_000_000_000_000.0,
    "million": 1_000_000.0,
    "mn": 1_000_000.0,
}

# ---------------------------------------------------------------- 量级上界
#
#: **为什么要设上界**：新闻稿正文里的金额单位经常与常识不符。最典型的是
#: 20261201-13333 里的一句「global DRAM industry revenue rose 24.5% QoQ to
#: more than US$192.6 billion in the third quarter」。
#:
#: 这句话**在文章内部是自洽的**（三星 728 亿 / 37.8% 份额 ≈ 1926 亿，
#: SK 海力士 553.4 亿 / 28.7% ≈ 1928 亿，彼此对得上），
#: 但它与 **WSTS 官方预测**对不上：WSTS 给出的 2026 年**全年** Memory 口径
#: 只有 1.02 万亿美元（US$M 口径 1,023,261），而 DRAM 只是 Memory 的子集。
#: 1926 亿/季度年化约 7700 亿，意味着 DRAM 要占 Memory 全年的 75% 以上，
#: 明显不合常理 —— 极可能是「百万美元」被写成了「billion」。
#:
#: 结论：系统**不能默默断言**这类数字。于是本模块的做法是：
#: 1) 原句完整留存到 ``raw_text``，解析后的数值照常入库；
#: 2) 对**明显越界**的量级打 ``unit_basis_suspect`` 标记，交人工复核。
#:
#: 阈值怎么定才既不漏抓又不误伤？单季度 Memory 类（DRAM+NAND）产业营收
#: 的合理上界按「WSTS 全年 Memory 预测的四分之一」估：1.02 万亿 / 4 ≈ 2550 亿，
#: 取整为 **2500 亿美元**。正常单季度产业营收远低于此值，
#: 超过它的基本可以断定单位或口径有问题。
#: 阈值写成常量而不是魔法数字，便于使用者按自己的口径认知调整。
MAX_QUARTERLY_REVENUE_USD = 250_000_000_000.0

#: **单家厂商单季度营收的合理上界（美元）**。用于识别「厂商级数字被当成
#: 产业总量」的误判（例如把「NAND 全年 2027 4193 亿美元」当成季度数）。
MAX_SINGLE_VENDOR_QUARTERLY_USD = 100_000_000_000.0

#: **WSTS 官方预测的 2026 年全年 Memory 市场规模（美元）**。
#: 来源：WSTS Autumn 2026 预测 PDF 里 ``Memory`` 行的 2026 列 = 1,023,261 US$M。
#: 用它做「交叉源量级校验」的基准：新闻稿里的单季度 DRAM/NAND 产业营收
#: 年化后不应接近甚至超过 Memory 全年（DRAM 只是 Memory 的子集）。
WSTS_MEMORY_2026_USD = 1_023_261_000_000.0

#: **单季度产业营收占「Memory 全年」的比例上界（按年化口径）**。
#:
#: 单季度数字要**年化**（×4）后再与 Memory 全年比。理由：单季度只占全年的
#: 四分之一左右很正常，但年化之后 DRAM 不应接近 Memory 全年规模。
#:
#: 取 50%：DRAM 占 Memory 的 50% 已经算偏高（NAND 也要占一大块，
#: HBM 还被算在 DRAM 里），超过就说明数字与 WSTS 官方预测对不上。
#:
#: 实测用例：新闻稿称 3Q26 DRAM 产业营收 US$192.6 billion，
#: 年化 192.6 × 4 = 770.4 亿…即 7704 亿美元，
#: 除以 WSTS 的 Memory 全年 10232.61 亿美元 ≈ 75% > 50%，
#: 因此该数字被标记为 ``unit_basis_suspect``。
QUARTERLY_VS_ANNUAL_MEMORY_LIMIT = 0.5

#: **厂商金额之和 / 产业总营收** 超过该比例即判定口径存疑。
#: 正常情况下前五大厂商合计约占产业总营收的 80%~90%（DRAM 前三约 95%），
#: 达到 95% 以上就说明「产业总量」这一侧的数字与厂商明细对不上。
VENDOR_SUM_RATIO_LIMIT = 0.95

#: **CSP 资本开支（年度累计）的合理上界（美元）**。按九家头部云厂商合计，
#: 一年 1.46 万亿美元已属极端乐观，超过 3 万亿美元明显不合理。
MAX_CSP_CAPEX_USD = 3_000_000_000_000.0

#: **AI 服务器出货增速的合理区间（%）**。增速超过 ±200% 基本是口径错乱。
MAX_SHIPMENT_GROWTH_PCT = 200.0


def _clean(text: str) -> str:
    """去标签、解 HTML 实体、压空白。"""
    return re.sub(r"\s+", " ", html_lib.unescape(_TAG_RE.sub(" ", text))).strip()


def _strip_noise(html: str) -> str:
    """去掉脚本与样式，保留可读文本。"""
    without = _SCRIPT_RE.sub(" ", html)
    without = _STYLE_RE.sub(" ", without)
    return without


def _extract_article_body(html: str) -> Tuple[str, str]:
    """从文章页 HTML 中取出 ``(标题, 正文)``。

    只取 ``<article class="col-md-8...">`` 容器；若容器匹配不到（页面改版），
    退回整页去标签，并在日志里提示，避免静默产出空正文。

    标题必须从**容器内**取：页面顶部还有一个 ``<h1>Press Center</h1>``，
    直接对整页找第一个 ``<h1>`` 会拿到它。正文里第一行往往就是标题，
    这里把它从正文里剔除，避免同一句话既是标题又是「包含数字的句子」。
    """
    match = _ARTICLE_RE.search(html)
    if match:
        body_html = match.group(1)
    else:
        logger.warning("TrendForce 文章页未匹配到正文容器，按整页降级解析")
        body_html = html

    title = ""
    container_h1 = _H1_RE.search(body_html)
    if container_h1:
        title = _clean(container_h1.group(1))
    if not title:
        title_tag = _TITLE_RE.search(html)
        if title_tag:
            title = _clean(title_tag.group(1))

    body_html = _strip_noise(body_html)
    body_html = re.sub(r"<(h1|h2|h3|p|li|br|div)[^>]*>", "\n", body_html, flags=re.I)
    text = _TAG_RE.sub(" ", body_html)
    text = html_lib.unescape(text)
    lines = [_clean(line) for line in text.split("\n")]
    lines = [line for line in lines if line]
    # 正文首行若与标题重复（常见），去掉它
    if title and lines and lines[0] == title:
        lines = lines[1:]
    # 正文开头有几行元信息：发布日期 / 分类（Semiconductors）/ 发布方（TrendForce）。
    # 这些行不含实质内容，却会被当成句子参与数字抽取，
    # 导致「1 December 2026」被拼进第一句。逐行剔除。
    while lines and _is_meta_line(lines[0]):
        lines = lines[1:]
    # 正文末尾有「Previous Article / For more information ...」等站内导航，
    # 它们不是正文，会把相邻文章的标题带进来。逐行剔除。
    while lines and _is_nav_line(lines[-1]):
        lines = lines[:-1]
    return title, "\n".join(lines)


#: 正文开头的元信息行：日期、分类、发布方。
_META_DATE_RE = re.compile(
    r"^\d{1,2}\s+(January|February|March|April|May|June|July|August|September|"
    r"October|November|December)\s+\d{4}$"
)
#: 正文末尾的站内导航行。
_NAV_MARKERS = (
    "previous article",
    "next article",
    "for more information on trendforce",
    "for more on the latest technology industry news",
    "report page",
    "leave a message",
)


def _is_meta_line(line: str) -> bool:
    """判断一行是不是正文开头的元信息（日期 / 分类 / 发布方）。"""
    stripped = line.strip()
    if not stripped:
        return True
    if _META_DATE_RE.match(stripped):
        return True
    if stripped in ("Semiconductors", "TrendForce", "Press Center", "Research"):
        return True
    return False


def _is_nav_line(line: str) -> bool:
    """判断一行是不是正文末尾的站内导航。"""
    lowered = line.strip().lower()
    if not lowered:
        return True
    return any(marker in lowered for marker in _NAV_MARKERS)


def parse_article_date(slug: str) -> Optional[datetime]:
    """从 URL 文件名 ``20261201-13333`` 里解析日期。"""
    match = re.match(r"(\d{4})(\d{2})(\d{2})", slug)
    if not match:
        return None
    year, month, day = (int(part) for part in match.groups())
    try:
        return datetime(year, month, day)
    except ValueError:
        return None


def match_keywords(text: str) -> List[str]:
    """统计命中的半导体关键词。英文关键词忽略大小写。"""
    lowered = text.lower()
    hits: List[str] = []
    for keyword in SEMI_KEYWORDS:
        if keyword.isascii():
            if keyword.lower() in lowered:
                hits.append(keyword)
        elif keyword in text:
            hits.append(keyword)
    return hits


def _parse_quarter(text: str) -> Optional[str]:
    """从正文里找季度，返回 ``2026Q3``。"""
    for pattern in _QUARTER_PATTERNS:
        match = pattern.search(text)
        if not match:
            continue
        groups = match.groups()
        if len(groups) == 2:
            first, second = groups
            if len(first) == 1:  # 3Q26
                year = 2000 + int(second)
                quarter = int(first)
            elif len(second) == 1:  # Q3 2026
                year = int(first)
                quarter = int(second)
            else:  # 2026Q3
                year = int(first)
                quarter = int(second)
        else:
            continue
        if 1 <= quarter <= 4:
            return f"{year}Q{quarter}"
    return None


# ---------------------------------------------------------------- 数字抽取

#: 金额句式：``US$192.6 billion`` / ``$72.8 billion`` / ``US$1.46 trillion``。
_AMOUNT_RE = re.compile(
    r"(?:US\$|USD|\$)\s*([0-9][0-9,]*(?:\.[0-9]+)?)\s*"
    r"(billion|bn|trillion|million|mn)",
    re.I,
)
#: 百分比：``+24.5% QoQ`` / ``10-15% QoQ`` / ``-20%``。
_PCT_RE = re.compile(r"([+-]?[0-9]+(?:\.[0-9]+)?)\s*%")


def _parse_amount_usd(sentence: str) -> Optional[float]:
    """把句子里的第一个金额折算成美元。"""
    match = _AMOUNT_RE.search(sentence)
    if not match:
        return None
    number = float(match.group(1).replace(",", ""))
    scale = _UNIT_SCALE.get(match.group(2).lower())
    if scale is None:
        return None
    return number * scale


def _parse_pct(sentence: str) -> Optional[float]:
    """取句子里的第一个百分比数值。"""
    match = _PCT_RE.search(sentence)
    if not match:
        return None
    try:
        return float(match.group(1))
    except ValueError:
        return None


def _split_sentences(body: str) -> List[str]:
    """按句号切句。趋势新闻稿句子较长，切分只用于定位数字所在句。"""
    parts = re.split(r"(?<=[.!?])\s+", body.replace("\n", " "))
    return [part.strip() for part in parts if part.strip()]


def _period_for(body: str, published: Optional[datetime]) -> str:
    """确定观测期间：正文里能解析出季度就用季度，否则退回文章日期的月份。"""
    quarter = _parse_quarter(body)
    if quarter:
        return quarter
    if published is not None:
        return published.strftime("%Y-%m")
    return ""


def _detect_indicator(sentence: str, title: str) -> Optional[str]:
    """判断一句话讲的是哪类指标。返回指标码或 ``None``。"""
    blob = f"{title} {sentence}"
    lowered = blob.lower()
    sentence_lowered = sentence.lower()
    # CapEx 优先判定：NAND/DRAM 的「产业 CapEx」句子里也常出现 revenue 字样，
    # 若先判 revenue 就会把 CapEx 数字错记成营收。
    if "capex" in lowered or "capital expenditure" in lowered:
        # 只有**云厂商**的 CapEx 才是 ``industry.csp.capex``。
        # NAND/DRAM 产业自己的 CapEx 是另一个口径，硬塞进来会污染 CSP 序列。
        # 这里只看**句子本身**是否提到 CSP / cloud / hyperscaler ——
        # 标题里往往同时出现 CSP 与 NAND，不能拿标题判断。
        if any(marker in sentence_lowered
               for marker in ("csp", "cloud", "hyperscaler")):
            return "industry.csp.capex"
        return None
    if "dram" in lowered and ("revenue" in lowered or "billion" in lowered):
        return "industry.dram.quarterly_revenue"
    if "nand" in lowered and ("revenue" in lowered or "billion" in lowered):
        return "industry.nand.quarterly_revenue"
    if "ai server" in lowered and ("shipment" in lowered or "growth" in lowered):
        return "industry.ai_server.shipment_growth"
    return None


#: 描述**厂商级**数字的词。厂商级数字不能当产业总量收录。
_VENDOR_MARKERS = (
    "samsung",
    "sk hynix",
    "hynix",
    "micron",
    "kioxia",
    "san disk",
    "sandisk",
    "nanya",
    "winbond",
    "psmc",
    "hua hynix",
    "sk ",
)
#: 描述**产业总量**的词。
_INDUSTRY_MARKERS = (
    "industry revenue",
    "combined revenue",
    "total revenue",
    "market revenue",
    "industry's revenue",
    "industry revenue",
    "global dram",
    "global nand",
    "industry capex",
    "total capex",
    "combined capex",
)


def _is_vendor_level(sentence: str) -> bool:
    """判断一句话是不是在讲某一家厂商的数字。"""
    lowered = sentence.lower()
    return any(marker in lowered for marker in _VENDOR_MARKERS)


def _is_industry_level(sentence: str) -> bool:
    """判断一句话是不是在讲产业/市场总量。"""
    lowered = sentence.lower()
    return any(marker in lowered for marker in _INDUSTRY_MARKERS)


def _suspect_flag(indicator: str, value_num: Optional[float]) -> str:
    """按量级判断是否需要打 ``unit_basis_suspect`` 标记。

    这一步存在的原因：新闻稿正文里的金额单位经常与常识不符（例如把「百万美元」
    写成「billion」），而系统无法判断到底是笔误还是口径变化。与其默默采纳一个
    明显越界的数字，不如原样存下来并打标记，让使用者人工复核。
    """
    if value_num is None:
        return ""
    if indicator in ("industry.dram.quarterly_revenue", "industry.nand.quarterly_revenue"):
        if value_num > MAX_QUARTERLY_REVENUE_USD:
            return FLAG_UNIT_BASIS_SUSPECT
        # 跨源校验：与 WSTS 官方全年预测是否自洽
        if _cross_source_suspect(value_num):
            return FLAG_UNIT_BASIS_SUSPECT
    if indicator == "industry.csp.capex":
        if value_num > MAX_CSP_CAPEX_USD:
            return FLAG_UNIT_BASIS_SUSPECT
    if indicator == "industry.ai_server.shipment_growth":
        if abs(value_num) > MAX_SHIPMENT_GROWTH_PCT:
            return FLAG_UNIT_BASIS_SUSPECT
    return ""


def _vendor_sum_suspect(body: str, industry_total: float) -> bool:
    """文章内部的**交叉校验**：厂商金额之和是否接近甚至超过「产业总营收」。

    正文通常同时给出产业总量和前几家厂商的营收。如果厂商金额之和已经
    逼近总量（比如 98%），说明这两组数字至少有一组的口径有问题。

    注意口径：这里的「厂商金额之和」只统计**单季度**营收句子。
    正文里也有年度金额（例如 NAND 全年 4193 亿），如果混进来会把和放大，
    造成误判，所以要求句子里出现季度/单季字样才计入。
    """
    if industry_total <= 0:
        return False
    vendor_total = 0.0
    for sentence in _split_sentences(body):
        if not _is_vendor_level(sentence):
            continue
        lowered = sentence.lower()
        if "revenue" not in lowered:
            continue
        # 只统计明确是单季度口径的厂商金额
        if not any(marker in lowered for marker in ("third quarter", "fourth quarter",
                                                    "first quarter", "second quarter",
                                                    "3q", "4q", "1q", "2q")):
            continue
        amount = _parse_amount_usd(sentence)
        if amount is None:
            continue
        vendor_total += amount
    if vendor_total <= 0:
        return False
    return vendor_total / industry_total >= VENDOR_SUM_RATIO_LIMIT


def _cross_source_suspect(value_num: float) -> bool:
    """**跨源量级校验**：单季度产业营收与 WSTS 官方全年预测是否自洽。

    这是本模块最重要的兜底。新闻稿里的「3Q26 全球 DRAM 产业营收
    US$192.6 billion」在文章内部自洽（各厂商金额与份额对得上），
    但与 WSTS 官方预测**矛盾**：WSTS 的 2026 全年 Memory 只有 1.02 万亿美元，
    而 1926 亿/季度年化后约 7700 亿，相当于 Memory 全年的 75% ——
    DRAM 不可能占 Memory 的四分之三。

    单季度营收占 Memory 全年的比例超过 :data:`QUARTERLY_VS_ANNUAL_MEMORY_LIMIT`
    即判定为口径存疑。注意是**年化后**比较（单季度 × 4）——
    单季度本身占全年 1/4 是常态，年化后接近 Memory 全年才说明口径错了。

    这里刻意**只做标记、不改数值**：阈值本身是「合理区间」的近似，
    真实的市场结构会随 HBM/NAND 占比变化，硬改成拒绝入库会丢掉真数据。
    存疑的观测带 ``unit_basis_suspect`` 标记，由使用者决定采信与否。
    """
    if value_num <= 0:
        return False
    annualized = value_num * 4.0
    return annualized / WSTS_MEMORY_2026_USD > QUARTERLY_VS_ANNUAL_MEMORY_LIMIT


def _build_observation(
    indicator: str,
    sentence: str,
    title: str,
    period: str,
    url: str,
    retrieved: datetime,
) -> Optional[Observation]:
    """从一句话里构造观测值。数字取不到就返回 ``None``。"""
    value_num: Optional[float] = None
    unit = ""
    value_text = ""
    if indicator == "industry.ai_server.shipment_growth":
        value_num = _parse_pct(sentence)
        unit = "%"
        if value_num is not None:
            value_text = f"{value_num}%"
    else:
        value_num = _parse_amount_usd(sentence)
        unit = "USD"
        if value_num is not None:
            value_text = f"US${value_num:,.0f}"
    if value_num is None:
        return None
    return Observation(
        indicator_code=indicator,
        period=period,
        period_type="actual",
        value_num=value_num,
        value_text=value_text,
        unit=unit,
        # 原始句子完整留存，供人工复核口径与量级
        raw_text=sentence,
        source_name="TrendForce",
        source_url=url,
        tier=TIER_INDUSTRY_PRESS,
        flags=_suspect_flag(indicator, value_num),
        retrieved_at=retrieved,
    )


def extract_observations(
    body: str,
    title: str,
    period: str,
    url: str,
    retrieved: datetime,
) -> List[Observation]:
    """从正文抽取数值观测。

    逐句判断是否命中已知的指标口径；命中且能解析出数字才产出观测。
    收录原则：

    * **只收产业总量口径**：句子必须带 ``industry revenue`` / ``combined revenue``
      这类聚合措辞，或句子本身就是标题；厂商级数字（三星、SK 海力士的单家营收）
      不是产业总量，跳过。
    * **只收季度口径**：``quarterly_revenue`` 系列指标语义上就是单季度，
      遇到明确说「2027 全年 / annual / full-year」的句子要跳过 ——
      它们的量级差一个数量级，混进来会直接污染序列。
    * 同一指标在一篇里只保留第一句命中的，避免重复。
    * 收完之后再做一次**文章内交叉校验**：厂商金额之和逼近「产业总营收」时，
      给产业营收那条观测打 ``unit_basis_suspect`` 标记。
    """
    observations: List[Observation] = []
    seen: Dict[str, Observation] = {}
    annual_markers = (
        "full-year",
        "full year",
        "annual",
        "for the year",
        "year forecast",
        "revenue forecast",
        "year-end",
    )
    for sentence in _split_sentences(body):
        indicator = _detect_indicator(sentence, title)
        if indicator is None:
            continue
        lowered = sentence.lower()
        # 厂商级句子（点名 Samsung / SK hynix 等）不是产业总量，跳过
        if _is_vendor_level(sentence) and not _is_industry_level(sentence):
            continue
        # 明确是全年口径的数字，不能塞进季度指标
        if indicator in ("industry.dram.quarterly_revenue", "industry.nand.quarterly_revenue"):
            if any(marker in lowered for marker in annual_markers):
                continue
        if indicator in seen:
            continue
        obs = _build_observation(indicator, sentence, title, period, url, retrieved)
        if obs is None:
            continue
        seen[indicator] = obs
        observations.append(obs)

    # 文章内交叉校验：厂商金额之和 vs 产业总营收
    for obs in observations:
        if obs.indicator_code not in (
            "industry.dram.quarterly_revenue",
            "industry.nand.quarterly_revenue",
        ):
            continue
        if obs.value_num is None:
            continue
        if _vendor_sum_suspect(body, obs.value_num):
            obs.flags = FLAG_UNIT_BASIS_SUSPECT
    return observations


class TrendForceNewsSource(SemiSource):
    """TrendForce 新闻稿：正文里的产业数字与半导体相关度。"""

    name = "trendforce_news"
    tier = TIER_INDUSTRY_PRESS

    def collect(self, ctx: CollectContext) -> CollectResult:
        result = CollectResult(source_name=self.name, tier=self.tier)
        try:
            return self._collect(ctx, result)
        except Exception as exc:  # noqa: BLE001 —— 单源失败必须被隔离
            logger.warning("TrendForce 新闻采集失败: %s", exc)
            result.ok = False
            result.error = f"TrendForce 新闻采集异常: {exc}"
            return result

    def _collect(self, ctx: CollectContext, result: CollectResult) -> CollectResult:
        host = ctx.host("trendforce", "www.trendforce.com")
        base = f"https://{host}"
        headers = {"Referer": f"{base}{LIST_PATH}"}
        retrieved = ctx.now or datetime.now()

        slugs: List[str] = []
        seen_slugs = set()
        for page in range(1, MAX_PAGES + 1):
            url = f"{base}{LIST_PATH}" if page == 1 else f"{base}{LIST_PATH}?page={page}"
            try:
                html = ctx.http.get_text(url, encoding="utf-8", headers=headers)
            except Exception as exc:  # noqa: BLE001 —— 单页失败不影响其它页
                logger.warning("TrendForce 新闻列表页抓取失败 page=%s: %s", page, exc)
                continue
            ctx.capture(f"trendforce_news_list_p{page}", html)
            for _, slug in _LINK_RE.findall(html):
                if slug not in seen_slugs:
                    seen_slugs.add(slug)
                    slugs.append(slug)

        if not slugs:
            result.ok = False
            result.error = "未从 TrendForce 新闻列表页解析到任何文章链接（页面结构可能已变化）"
            return result

        for slug in slugs:
            url = f"{base}{ARTICLE_PATH.format(slug=slug)}"
            try:
                html = ctx.http.get_text(url, encoding="utf-8", headers=headers)
            except Exception as exc:  # noqa: BLE001 —— 单篇失败不影响其它篇
                logger.warning("TrendForce 文章抓取失败 %s: %s", slug, exc)
                continue
            ctx.capture(f"trendforce_news_{slug}", html)

            title, body = _extract_article_body(html)
            if not title or not body:
                logger.warning("TrendForce 文章正文解析为空 %s", slug)
                continue
            published = parse_article_date(slug)
            keywords = match_keywords(f"{title}\n{body}")
            relevance = float(len(keywords))
            tags = ",".join(keywords)

            result.news.append(
                News(
                    # id 取自 URL 文件名（形如 20261201-13333），天然唯一且稳定
                    id=slug,
                    title=title,
                    body=body,
                    url=url,
                    published_at=published,
                    source_name="TrendForce",
                    tier=TIER_INDUSTRY_PRESS,
                    tags=tags,
                    entities="",
                    relevance=relevance,
                )
            )

            period = _period_for(body, published)
            for obs in extract_observations(body, title, period, url, retrieved):
                result.observations.append(obs)

        result.ok = bool(result.news)
        if not result.ok:
            result.error = "未解析到任何 TrendForce 新闻正文"
        return result
