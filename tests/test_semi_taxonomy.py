"""种子数据（taxonomy.py）的离线结构校验。

不触网：只检查人工整理的产业事实是否自洽——环节层级、指标口径、
公司映射、不可得标注，以及 seed() 能否把这些事实原样落库。
"""

from __future__ import annotations

import pytest

from for_a.semi.models import (
    LINKAGE_BENCHMARK,
    LINKAGE_BENEFICIARY,
    LINKAGE_COST_BEARER,
    LINKAGE_EXPOSURE,
    TIERS,
    TIER_UNAVAILABLE,
)
from for_a.semi.seed import seed
from for_a.semi.storage import SemiStorage
from for_a.semi.taxonomy import (
    COMPANY_INDICATORS,
    COMPANIES,
    INDICATORS,
    SEGMENTS,
    SEMI_BOARD_CODES,
    SEMI_KEYWORDS,
)

#: 六个免费拿不到、显式标注为 unavailable 的指标码。
UNAVAILABLE_INDICATOR_CODES = {
    "price.dram.contract",        # DRAM 合约价
    "price.hbm.quote",             # HBM 报价
    "price.foundry.wafer",         # 晶圆代工价格
    "price.adv_package.quote",     # 先进封装报价
    "price.silicon_wafer.12inch",  # 12 英寸硅片价格
    "equip.billings",              # 全球半导体设备销售额
}

VALID_LINKAGES = {
    LINKAGE_BENEFICIARY,
    LINKAGE_COST_BEARER,
    LINKAGE_EXPOSURE,
    LINKAGE_BENCHMARK,
}


# ---------------------------------------------------------------- 产业链环节


def test_segments_expected_count():
    assert len(SEGMENTS) == 34


def test_segments_have_required_fields():
    for seg in SEGMENTS:
        assert seg.code, f"segment missing code: {seg}"
        assert seg.name, f"segment {seg.code} missing name"
        assert isinstance(seg.level, int) and seg.level >= 1
        assert isinstance(seg.parent_code, str) or seg.parent_code is None


def test_segments_no_duplicate_codes():
    codes = [s.code for s in SEGMENTS]
    assert len(codes) == len(set(codes))


def test_segments_parent_codes_reference_existing():
    codes = {s.code for s in SEGMENTS}
    for seg in SEGMENTS:
        if seg.parent_code:
            assert seg.parent_code in codes, (
                f"segment {seg.code} parent_code {seg.parent_code} not found"
            )


def test_segments_root_have_no_parent():
    for seg in SEGMENTS:
        if seg.level == 1:
            assert seg.parent_code in (None, "")


# ---------------------------------------------------------------- 指标定义


def test_indicators_expected_count():
    assert len(INDICATORS) == 42


def test_indicators_no_duplicate_codes():
    codes = [i.code for i in INDICATORS]
    assert len(codes) == len(set(codes))


def test_indicators_segment_code_exists():
    segment_codes = {s.code for s in SEGMENTS}
    for ind in INDICATORS:
        assert ind.segment_code in segment_codes, (
            f"indicator {ind.code} segment_code {ind.segment_code} not in SEGMENTS"
        )


def test_indicators_tier_valid():
    for ind in INDICATORS:
        assert ind.tier in TIERS, (
            f"indicator {ind.code} has invalid tier {ind.tier!r}"
        )


def test_unavailable_indicators_present_and_marked():
    by_code = {i.code: i for i in INDICATORS}
    for code in UNAVAILABLE_INDICATOR_CODES:
        assert code in by_code, f"missing unavailable indicator {code}"
        assert by_code[code].tier == TIER_UNAVAILABLE, (
            f"{code} should be marked unavailable"
        )


def test_unavailable_indicators_exactly_six():
    unavailable = {i.code for i in INDICATORS if i.tier == TIER_UNAVAILABLE}
    assert unavailable == UNAVAILABLE_INDICATOR_CODES


# ---------------------------------------------------------------- 公司档案


def test_companies_expected_count():
    assert len(COMPANIES) == 33


def test_companies_no_duplicate_codes():
    codes = [c.code for c in COMPANIES]
    assert len(codes) == len(set(codes))


def test_companies_have_required_fields():
    for comp in COMPANIES:
        assert comp.code, f"company missing code: {comp}"
        assert comp.name, f"company {comp.code} missing name"
        assert comp.market, f"company {comp.code} missing market"


def test_a_share_companies_have_dot_in_code():
    for comp in COMPANIES:
        if comp.market == "A":
            assert "." in comp.code, (
                f"A-share company {comp.code} code should contain '.'"
            )


# ---------------------------------------------------------------- 公司 ↔ 指标


def test_linkage_references_valid_indicator():
    indicator_codes = {i.code for i in INDICATORS}
    for link in COMPANY_INDICATORS:
        assert link.indicator_code in indicator_codes, (
            f"linkage indicator {link.indicator_code} not in INDICATORS"
        )


def test_linkage_references_valid_company():
    company_codes = {c.code for c in COMPANIES}
    for link in COMPANY_INDICATORS:
        assert link.company_code in company_codes, (
            f"linkage company {link.company_code} not in COMPANIES"
        )


def test_linkage_type_valid():
    for link in COMPANY_INDICATORS:
        assert link.linkage in VALID_LINKAGES, (
            f"linkage {link.company_code}->{link.indicator_code} "
            f"has invalid type {link.linkage!r}"
        )


def test_linkage_sensitivity_is_number():
    for link in COMPANY_INDICATORS:
        assert isinstance(link.sensitivity, (int, float)), (
            f"linkage {link.company_code}->{link.indicator_code} "
            f"sensitivity is not a number"
        )


def test_linkage_non_empty():
    assert len(COMPANY_INDICATORS) > 0


# ---------------------------------------------------------------- 板块与关键词


def test_semi_board_codes_non_empty():
    assert len(SEMI_BOARD_CODES) > 0
    for code in SEMI_BOARD_CODES:
        assert isinstance(code, str) and code, "board code must be a non-empty string"


def test_semi_keywords_non_empty():
    assert len(SEMI_KEYWORDS) > 0
    for kw in SEMI_KEYWORDS:
        assert isinstance(kw, str) and kw, "keyword must be a non-empty string"


# ---------------------------------------------------------------- seed()


def test_seed_persists_taxonomy(tmp_path):
    storage = SemiStorage(str(tmp_path / "test.db"))
    try:
        seed(storage)

        assert len(storage.segments()) == len(SEGMENTS)
        assert len(storage.indicators()) == len(INDICATORS)
        assert len(storage.companies()) == len(COMPANIES)

        # 关联行数应与种子映射一致；company_links 会 JOIN 指标表，
        # 指标已全部落库，故逐公司汇总即为全部映射条数。
        total_links = sum(
            len(storage.company_links(c.code)) for c in COMPANIES
        )
        assert total_links == len(COMPANY_INDICATORS)
    finally:
        storage.close()


def test_seed_is_idempotent(tmp_path):
    storage = SemiStorage(str(tmp_path / "test.db"))
    try:
        seed(storage)
        seg_n = len(storage.segments())
        ind_n = len(storage.indicators())
        comp_n = len(storage.companies())

        seed(storage)  # 再灌一次不应产生重复行
        assert len(storage.segments()) == seg_n
        assert len(storage.indicators()) == ind_n
        assert len(storage.companies()) == comp_n
    finally:
        storage.close()
