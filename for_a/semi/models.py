"""半导体产业情报的领域模型。

这些 dataclass 只描述「事实」，不含计算逻辑；指标计算放在 rules/ 与 report/。
所有模型都带溯源字段，因为免费公开数据的可信度必须能被使用者一眼看出。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Dict, List, Optional

# 数据来源层级。数值越小越权威，用于在界面上分级展示。
TIER_OFFICIAL = "official"           # 官方统计或协会原文（WSTS、统计局）
TIER_INDUSTRY_PRESS = "industry_press"  # 行业媒体正文（TrendForce 新闻稿）
TIER_SPOT_QUOTE = "spot_quote"       # 行情报价快照（现货价）
TIER_PROXY = "proxy"                 # 代理/推导指标（板块盈利、估值分位）
TIER_UNAVAILABLE = "unavailable"     # 付费墙内，免费不可得

TIERS = (TIER_OFFICIAL, TIER_INDUSTRY_PRESS, TIER_SPOT_QUOTE, TIER_PROXY, TIER_UNAVAILABLE)

# 期间类型。预测值绝不能与实际值混进同一条序列。
PERIOD_ACTUAL = "actual"
PERIOD_FORECAST = "forecast"

# 观测值上的异常标记，逗号分隔存储。
FLAG_UNIT_BASIS_SUSPECT = "unit_basis_suspect"  # 量级与常识不符，需人工复核
FLAG_STALE = "stale"                              # 源侧时间戳偏旧
FLAG_MANUAL = "manual"                            # 人工标注，非采集所得

# 公司与指标的关联类型。
LINKAGE_BENEFICIARY = "beneficiary"    # 指标上行时受益
LINKAGE_COST_BEARER = "cost_bearer"    # 指标上行时成本承压
LINKAGE_EXPOSURE = "exposure"          # 景气度相关但不直接受益
LINKAGE_BENCHMARK = "benchmark"        # 板块/行业整体基准


@dataclass(slots=True)
class Segment:
    """产业链环节。"""

    code: str
    name: str
    level: int = 1
    parent_code: Optional[str] = None
    sort_order: int = 0
    description: str = ""


@dataclass(slots=True)
class Indicator:
    """指标定义。``tier`` 决定它在界面上的权威等级。"""

    code: str
    name: str
    segment_code: str
    product: str = ""
    unit: str = ""
    value_type: str = "level"  # level | pct | currency | count
    tier: str = TIER_PROXY
    source_name: str = ""
    source_url: str = ""
    freq: str = ""
    enabled: bool = True
    notes: str = ""


@dataclass(slots=True)
class Observation:
    """一次指标观测。``raw_text`` 保存原始表述，供人工复核。"""

    indicator_code: str
    period: str
    period_type: str = PERIOD_ACTUAL
    value_num: Optional[float] = None
    value_text: str = ""
    unit: str = ""
    raw_text: str = ""
    source_name: str = ""
    source_url: str = ""
    tier: str = TIER_PROXY
    confidence: float = 1.0
    flags: str = ""
    retrieved_at: Optional[datetime] = None

    @property
    def flag_list(self) -> List[str]:
        return [item for item in self.flags.split(",") if item]


@dataclass(slots=True)
class Price:
    """现货价快照。

    TrendForce 的历史价格在付费墙内，因此本表靠每日快照自己累积序列；
    ``quote_time`` 取自页面自带的更新时间，不是本地抓取时间。
    """

    item: str
    category: str
    high: Optional[float] = None
    low: Optional[float] = None
    avg: Optional[float] = None
    change_pct: Optional[float] = None
    currency: str = "USD"
    quote_time: str = ""
    source_url: str = ""
    retrieved_at: Optional[datetime] = None


@dataclass(slots=True)
class Company:
    """产业链上的公司（全球，含 A/港/美/日/韩/欧）。"""

    code: str
    name: str
    market: str = "A"
    segment_code: str = ""
    chain_role: str = ""
    products: str = ""
    competitors: str = ""
    board_codes: str = ""
    notes: str = ""


@dataclass(slots=True)
class CompanyIndicatorLink:
    """公司与指标的关联。``sensitivity`` 是人工评级，不是计算结果。"""

    company_code: str
    indicator_code: str
    linkage: str = LINKAGE_EXPOSURE
    sensitivity: float = 0.5
    rationale: str = ""


@dataclass(slots=True)
class News:
    """产业新闻。"""

    id: str
    title: str
    body: str = ""
    url: str = ""
    published_at: Optional[datetime] = None
    source_name: str = ""
    tier: str = TIER_INDUSTRY_PRESS
    tags: str = ""
    entities: str = ""
    relevance: float = 0.0


@dataclass(slots=True)
class SourceStatus:
    """单个数据源的健康状况。

    采集器之间彼此隔离，一个源失败不允许拖垮整轮刷新。
    """

    source_name: str
    last_ok_at: Optional[str] = None
    last_error: str = ""
    consecutive_failures: int = 0
    last_duration_ms: int = 0
    obs_count: int = 0


@dataclass(slots=True)
class Report:
    """每日研究简报。"""

    report_date: str
    markdown: str = ""
    sections: List[Dict[str, object]] = field(default_factory=list)
    generated_at: Optional[datetime] = None
