"""半导体领域模型与常量。

核心纪律：
- 价格、销量、收入不能混为一谈 → 分别用 Price / Observation(value+unit) 表达；
- 预测值绝不与实际值混列 → Observation.period_type 区分 actual / forecast；
- 数据不可得须显式标注 → tier=TIER_UNAVAILABLE。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional

# ---- 数据源分层 ----
TIER_OFFICIAL = "official"              # WSTS/SEMI 官方统计
TIER_INDUSTRY_PRESS = "industry_press"  # TrendForce/集邦 产业新闻
TIER_SPOT_QUOTE = "spot_quote"          # TrendForce 现货报价
TIER_PROXY = "proxy"                    # 东财板块估值/财务等代理指标
TIER_MARKET = "market"                  # 指数/个股行情（市场估值，不是产业价格）
TIER_UNAVAILABLE = "unavailable"        # 数据不可得，显式标注

TIER_RANK = {
    TIER_OFFICIAL: 0,
    TIER_INDUSTRY_PRESS: 1,
    TIER_SPOT_QUOTE: 2,
    TIER_PROXY: 3,
    TIER_MARKET: 4,
    TIER_UNAVAILABLE: 5,
}

# ---- 传导链联动类型 ----
LINKAGE_BENEFICIARY = "beneficiary"   # 受益：指标上行→企业盈利改善
LINKAGE_COST_BEARER = "cost_bearer"    # 承压：指标上行→企业成本增加
LINKAGE_EXPOSURE = "exposure"          # 敞口：指标波动→企业收入波动
LINKAGE_BENCHMARK = "benchmark"        # 基准：估值锚定

# ---- 区分实际值与预测值 ----
PERIOD_ACTUAL = "actual"
PERIOD_FORECAST = "forecast"


@dataclass(slots=True)
class Observation:
    """一条产业指标观测值。"""

    indicator_code: str
    period: str               # "2024Q3" / "2024-11"
    period_type: str          # PERIOD_ACTUAL | PERIOD_FORECAST
    value: Optional[float]
    unit: str
    source: str
    source_url: str = ""
    tier: str = TIER_PROXY
    collected_at: str = ""
    note: str = ""


@dataclass(slots=True)
class News:
    """一条产业新闻。"""

    title: str
    url: str
    source: str
    published_at: str
    tags: List[str] = field(default_factory=list)
    segment_codes: List[str] = field(default_factory=list)
    summary: str = ""


@dataclass(slots=True)
class Price:
    """一条现货价格快照。"""

    variety: str              # "DDR5-8Gb" / "NAND-256Gb"
    price: Optional[float]
    unit: str                 # "USD"
    change_pct: Optional[float] = None
    source: str = ""
    quoted_at: str = ""
    note: str = ""


@dataclass(slots=True)
class SourceStatus:
    """数据源健康状态。"""

    source: str
    ok: bool
    detail: str = ""
    checked_at: str = ""


@dataclass(slots=True)
class Report:
    """一份半导体产业日报。"""

    date: str                 # "2024-12-05"
    title: str
    markdown: str
    created_at: str = ""
