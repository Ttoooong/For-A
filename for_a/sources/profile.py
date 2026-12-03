"""个股基本面资料源（东方财富 F10）。

F10 是东财的"个股档案"接口，三条链路各自提供不同维度：

* ``CompanySurvey/PageAjax``  —— 公司概况：全称、三级行业分类、经营范围、员工数、注册地
* ``IndustryAnalysis/PageAjax`` —— 行业对比：同业估值、杜邦分解、与沪深300的市场表现对比
* ``BusinessAnalysis/PageAjax`` —— 主营构成与经营评述

这些数据按报告期更新，变动极慢，因此调用方应当按天缓存，不要每轮都拉。
北交所个股在 F10 无数据，返回空结果。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import List, Optional

from ..http import HttpClient
from ..models import split_code

logger = logging.getLogger(__name__)

BASE = "https://emweb.securities.eastmoney.com/PC_HSF10"
REFERER = "https://emweb.securities.eastmoney.com/"

COMPANY_URL = f"{BASE}/CompanySurvey/PageAjax"
INDUSTRY_URL = f"{BASE}/IndustryAnalysis/PageAjax"
BUSINESS_URL = f"{BASE}/BusinessAnalysis/PageAjax"

# F10 的 code 参数要带交易所前缀，与内部统一的 "600519.SH" 不同
_F10_PREFIX = {"SH": "SH", "SZ": "SZ", "BJ": ""}


@dataclass
class CompanyProfile:
    """个股基本面档案。"""

    code: str
    name: str = ""
    full_name: str = ""
    industry: str = ""  # 三级行业分类，如 "食品饮料-饮料-白酒"
    industry_chain: str = ""
    security_type: str = ""
    province: str = ""
    employees: int = 0
    business_scope: str = ""
    description: str = ""
    listing_date: str = ""
    # 行业对比
    peer_count: int = 0
    peers: List[dict] = field(default_factory=list)
    valuation_vs_industry: List[dict] = field(default_factory=list)
    market_performance: List[dict] = field(default_factory=list)
    # 主营构成
    main_business: List[dict] = field(default_factory=list)
    business_review: str = ""

    def to_dict(self) -> dict:
        return {
            "code": self.code,
            "name": self.name,
            "full_name": self.full_name,
            "industry": self.industry,
            "industry_chain": self.industry_chain,
            "security_type": self.security_type,
            "province": self.province,
            "employees": self.employees,
            "business_scope": self.business_scope,
            "description": self.description,
            "listing_date": self.listing_date,
            "peer_count": self.peer_count,
            "peers": self.peers,
            "valuation_vs_industry": self.valuation_vs_industry,
            "market_performance": self.market_performance,
            "main_business": self.main_business,
            "business_review": self.business_review,
        }


def _as_int(value: object) -> int:
    try:
        return int(float(value))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0


def _to_percent(value: object) -> float:
    """把小数比例转成百分数。接口返回 0.86 表示 86%。"""
    try:
        return round(float(value) * 100, 2)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0.0


class ProfileSource:
    """拉取个股基本面资料。"""

    name = "profile"

    def __init__(self, client: HttpClient) -> None:
        self.client = client

    def _get_json(self, url: str, code: str) -> dict:
        digits, market = split_code(code)
        prefix = _F10_PREFIX.get(market, "")
        if not prefix:
            # 北交所 F10 无数据
            return {}
        try:
            return self.client.get_json(
                url, params={"code": f"{prefix}{digits}"}, headers={"Referer": REFERER}
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("F10 请求失败 %s %s: %s", url, code, exc)
            return {}

    def fetch(self, code: str) -> Optional[CompanyProfile]:
        """拉取个股完整基本面档案。任一环节失败都返回已有信息，不抛异常。"""
        company = self._get_json(COMPANY_URL, code)
        if not company:
            return None

        jbzl = company.get("jbzl") or []
        if not jbzl:
            return None
        base = jbzl[0]

        profile = CompanyProfile(
            code=code,
            name=str(base.get("SECURITY_NAME_ABBR") or ""),
            full_name=str(base.get("ORG_NAME") or ""),
            industry=str(base.get("EM2016") or ""),
            security_type=str(base.get("SECURITY_TYPE") or ""),
            province=str(base.get("PROVINCE") or ""),
            employees=_as_int(base.get("EMP_NUM")),
            business_scope=str(base.get("BUSINESS_SCOPE") or ""),
            description=str(base.get("ORG_PROFILE") or "").strip(),
            listing_date=str(base.get("LISTING_DATE") or ""),
        )
        # EM2016 形如 "食品饮料-饮料-白酒"，拆出主行业
        if "-" in profile.industry:
            profile.industry_chain = profile.industry.split("-")[0]

        industry = self._get_json(INDUSTRY_URL, code)
        if industry:
            peers = industry.get("czxbj") or []
            profile.peers = peers[:12]
            profile.peer_count = len(peers)
            profile.valuation_vs_industry = list(industry.get("gsgm_hypj") or [])[:6]
            profile.market_performance = industry.get("scbx") or []

        business = self._get_json(BUSINESS_URL, code)
        if business:
            # MBI_RATIO 是小数比例（0.86 表示 86%），这里统一转成百分数
            profile.main_business = [
                {
                    "item": row.get("ITEM_NAME") or "",
                    "report_date": str(row.get("REPORT_DATE") or "")[:10],
                    "income": row.get("MAIN_BUSINESS_INCOME") or "",
                    "ratio": _to_percent(row.get("MBI_RATIO")),
                }
                for row in (business.get("zygcfx") or [])[:20]
            ]
            reviews = business.get("jyps") or []
            if reviews:
                profile.business_review = str(reviews[0].get("BUSINESS_REVIEW") or "").strip()

        return profile
