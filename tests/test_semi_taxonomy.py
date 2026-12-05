"""半导体种子数据（taxonomy）完整性测试。"""
from __future__ import annotations

from for_a.semi.models import (
    LINKAGE_BENCHMARK,
    LINKAGE_BENEFICIARY,
    LINKAGE_COST_BEARER,
    LINKAGE_EXPOSURE,
    TIER_INDUSTRY_PRESS,
    TIER_MARKET,
    TIER_OFFICIAL,
    TIER_PROXY,
    TIER_SPOT_QUOTE,
    TIER_UNAVAILABLE,
)
from for_a.semi.taxonomy import (
    COMPANIES,
    COMPANY_INDICATORS,
    INDICATORS,
    SEGMENTS,
    SEMI_BOARD_CODES,
    SEMI_KEYWORDS,
)

_VALID_LINKAGES = {
    LINKAGE_BENEFICIARY,
    LINKAGE_COST_BEARER,
    LINKAGE_EXPOSURE,
    LINKAGE_BENCHMARK,
}


# ---- SEGMENTS ----

def test_segments_count():
    assert len(SEGMENTS) == 34


def test_segments_fields():
    for code, info in SEGMENTS.items():
        assert "name" in info, f"{code} missing name"
        assert "category" in info, f"{code} missing category"
        assert "parent" in info, f"{code} missing parent"
        assert "description" in info, f"{code} missing description"


def test_segments_categories():
    categories = {info["category"] for info in SEGMENTS.values()}
    assert categories == {"设计", "制造", "封测", "设备", "材料", "终端"}


def test_segment_names_nonempty():
    for code, info in SEGMENTS.items():
        assert info["name"], f"{code} has empty name"


# ---- INDICATORS ----

def test_indicators_count():
    # 基础指标 + 环节新闻热度 + 市场指数/股价 + 业绩预告
    assert len(INDICATORS) >= 42 + len(SEGMENTS)
    for code in (
        "market_index_sse",
        "market_semi_change",
        "company_forecast_profit",
        "stock_price_688981",
    ):
        assert code in INDICATORS


def test_indicators_fields():
    for code, info in INDICATORS.items():
        assert "name" in info, f"{code} missing name"
        assert "tier" in info, f"{code} missing tier"
        assert "unit" in info, f"{code} missing unit"


def test_indicators_all_tiers_present():
    tiers = {info["tier"] for info in INDICATORS.values()}
    for tier in (
        TIER_OFFICIAL,
        TIER_INDUSTRY_PRESS,
        TIER_SPOT_QUOTE,
        TIER_PROXY,
        TIER_MARKET,
        TIER_UNAVAILABLE,
    ):
        assert tier in tiers, f"tier {tier} not represented in INDICATORS"


def test_unavailable_indicators_count():
    unavailable = [
        code for code, info in INDICATORS.items()
        if info["tier"] == TIER_UNAVAILABLE
    ]
    assert len(unavailable) == 6


def test_unavailable_indicators_names():
    expected = {
        "dram_contract_price",
        "hbm_price",
        "foundry_price",
        "advanced_packaging_price",
        "silicon_wafer_12inch_price",
        "equipment_sales_global",
    }
    actual = {
        code for code, info in INDICATORS.items()
        if info["tier"] == TIER_UNAVAILABLE
    }
    assert actual == expected


def test_indicators_segment_codes_valid():
    for code, info in INDICATORS.items():
        seg = info.get("segment_code")
        if seg is not None:
            assert seg in SEGMENTS, f"indicator {code} references unknown segment {seg}"


# ---- COMPANIES ----

def test_companies_count():
    assert len(COMPANIES) >= 30


def test_companies_fields():
    for code, info in COMPANIES.items():
        assert "name" in info, f"{code} missing name"
        assert "market" in info, f"{code} missing market"
        assert "segment_codes" in info, f"{code} missing segment_codes"
        assert isinstance(info["segment_codes"], list)


def test_companies_markets():
    markets = {info["market"] for info in COMPANIES.values()}
    assert "A" in markets
    assert "TW" in markets
    assert "US" in markets


def test_company_segment_codes_valid():
    for code, info in COMPANIES.items():
        for sc in info["segment_codes"]:
            assert sc in SEGMENTS, f"{code} references unknown segment {sc}"


# ---- COMPANY_INDICATORS ----

def test_company_indicators_count():
    assert len(COMPANY_INDICATORS) >= 50


def test_company_indicators_fields():
    for link in COMPANY_INDICATORS:
        assert "company_code" in link
        assert "indicator_code" in link
        assert "linkage" in link
        assert "sensitivity" in link
        assert "rationale" in link


def test_company_indicators_company_codes_valid():
    for link in COMPANY_INDICATORS:
        assert link["company_code"] in COMPANIES, (
            f"unknown company {link['company_code']}"
        )


def test_company_indicators_indicator_codes_valid():
    # indicator_codes may be indicator codes or segment codes (terminal demand)
    all_codes = set(INDICATORS) | set(SEGMENTS)
    for link in COMPANY_INDICATORS:
        assert link["indicator_code"] in all_codes, (
            f"unknown indicator {link['indicator_code']}"
        )


def test_company_indicators_linkages_valid():
    for link in COMPANY_INDICATORS:
        assert link["linkage"] in _VALID_LINKAGES, (
            f"invalid linkage {link['linkage']}"
        )


def test_company_indicators_sensitivity_range():
    for link in COMPANY_INDICATORS:
        s = link.get("sensitivity", 0.5)
        assert 0 <= s <= 1, f"sensitivity {s} out of range for {link}"


# ---- SEMI_BOARD_CODES ----

def test_semi_board_codes():
    assert isinstance(SEMI_BOARD_CODES, dict)
    assert len(SEMI_BOARD_CODES) > 0


# ---- SEMI_KEYWORDS ----

def test_semi_keywords():
    assert isinstance(SEMI_KEYWORDS, list)
    assert len(SEMI_KEYWORDS) > 0
    assert "半导体" in SEMI_KEYWORDS
