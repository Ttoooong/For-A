"""半导体产业日报生成器测试。"""
from __future__ import annotations

from for_a.semi.models import (
    LINKAGE_BENCHMARK,
    LINKAGE_BENEFICIARY,
    LINKAGE_COST_BEARER,
    LINKAGE_EXPOSURE,
    Report,
    TIER_INDUSTRY_PRESS,
    TIER_MARKET,
    TIER_OFFICIAL,
    TIER_PROXY,
    TIER_SPOT_QUOTE,
    TIER_UNAVAILABLE,
)
from for_a.semi.report import LINKAGE_LABELS, TIER_LABELS, SemiReportBuilder
from for_a.semi.seed import seed
from for_a.semi.storage import SemiStorage


def test_build_returns_report():
    storage = SemiStorage(":memory:")
    seed(storage)
    builder = SemiReportBuilder(storage)
    report = builder.build("2024-12-05")
    assert isinstance(report, Report)
    assert report.date == "2024-12-05"
    assert report.title
    assert report.markdown
    storage.close()


def test_report_title():
    storage = SemiStorage(":memory:")
    seed(storage)
    builder = SemiReportBuilder(storage)
    report = builder.build("2024-12-05")
    assert "半导体产业日报" in report.title
    storage.close()


def test_report_chapter_headers():
    storage = SemiStorage(":memory:")
    seed(storage)
    builder = SemiReportBuilder(storage)
    report = builder.build("2024-12-05")
    headers = ["周期定位", "价格监控", "传导映射", "估值与盈利", "产业新闻", "数据质量"]
    for h in headers:
        assert h in report.markdown, f"missing chapter header: {h}"
    storage.close()


def test_report_mentions_unavailable():
    storage = SemiStorage(":memory:")
    seed(storage)
    builder = SemiReportBuilder(storage)
    report = builder.build("2024-12-05")
    assert "数据不可得" in report.markdown
    storage.close()


def test_report_empty_storage():
    storage = SemiStorage(":memory:")
    builder = SemiReportBuilder(storage)
    report = builder.build("2024-12-05")
    assert isinstance(report, Report)
    assert "半导体产业日报" in report.title
    assert "周期定位" in report.markdown
    assert "数据质量" in report.markdown
    storage.close()


def test_tier_labels():
    assert len(TIER_LABELS) == 6
    for tier in (
        TIER_OFFICIAL,
        TIER_INDUSTRY_PRESS,
        TIER_SPOT_QUOTE,
        TIER_PROXY,
        TIER_MARKET,
        TIER_UNAVAILABLE,
    ):
        assert tier in TIER_LABELS


def test_linkage_labels():
    assert len(LINKAGE_LABELS) == 4
    for linkage in (
        LINKAGE_BENEFICIARY,
        LINKAGE_COST_BEARER,
        LINKAGE_EXPOSURE,
        LINKAGE_BENCHMARK,
    ):
        assert linkage in LINKAGE_LABELS


def test_save_and_get_report_roundtrip():
    storage = SemiStorage(":memory:")
    seed(storage)
    builder = SemiReportBuilder(storage)
    report = builder.build("2024-12-05")
    storage.save_report(report)
    retrieved = storage.report("2024-12-05")
    assert retrieved is not None
    assert retrieved["title"] == report.title
    assert retrieved["markdown"] == report.markdown
    storage.close()
