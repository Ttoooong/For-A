"""半导体模块 SQLite 存储层测试。"""
from __future__ import annotations

import threading

from for_a.semi.models import (
    News,
    Observation,
    PERIOD_ACTUAL,
    Price,
    Report,
    SourceStatus,
    TIER_PROXY,
)
from for_a.semi.seed import seed
from for_a.semi.storage import SemiStorage
from for_a.semi.taxonomy import SEGMENTS

# 42 个基础指标 + 每个环节一个新闻热度指标
_EXPECTED_INDICATORS = 42 + len(SEGMENTS)


# ---- 辅助函数 ----

def _obs(indicator_code, period, value, unit="B USD", source="test", tier=TIER_PROXY):
    return Observation(
        indicator_code=indicator_code,
        period=period,
        period_type=PERIOD_ACTUAL,
        value=value,
        unit=unit,
        source=source,
        tier=tier,
    )


def _price(variety, price, quoted_at, change_pct=None, unit="USD"):
    return Price(
        variety=variety,
        price=price,
        unit=unit,
        change_pct=change_pct,
        source="test",
        quoted_at=quoted_at,
    )


# ---- 创建与种子 ----

def test_storage_creation():
    storage = SemiStorage(":memory:")
    assert storage.segments() == []
    assert storage.indicators() == []
    storage.close()


def test_seed_populates():
    storage = SemiStorage(":memory:")
    count = seed(storage)
    assert count > 0
    assert len(storage.segments()) == 34
    assert len(storage.indicators()) == _EXPECTED_INDICATORS
    assert len(storage.companies()) >= 30
    links = storage.company_links("688981")
    assert len(links) >= 2
    storage.close()


# ---- 产业链环节 ----

def test_segments_returns_list_of_dicts():
    storage = SemiStorage(":memory:")
    seed(storage)
    segments = storage.segments()
    assert isinstance(segments, list)
    assert len(segments) == 34
    for s in segments:
        assert isinstance(s, dict)
        assert "code" in s
        assert "name" in s
        assert "category" in s
    storage.close()


def test_segment_tree_nested():
    storage = SemiStorage(":memory:")
    seed(storage)
    tree = storage.segment_tree()
    assert isinstance(tree, list)
    assert len(tree) > 0
    for node in tree:
        assert "children" in node
        assert isinstance(node["children"], list)
        assert len(node["children"]) > 0
    storage.close()


# ---- 指标 ----

def test_indicators_and_indicator():
    storage = SemiStorage(":memory:")
    seed(storage)
    indicators = storage.indicators()
    assert isinstance(indicators, list)
    assert len(indicators) == _EXPECTED_INDICATORS

    obs = storage.indicator("wsts_global_sales")
    assert obs is not None
    assert obs["code"] == "wsts_global_sales"
    assert obs["name"] == "全球半导体销售额"

    assert storage.indicator("NONEXISTENT") is None
    storage.close()


# ---- 观测值 ----

def test_save_and_get_observations():
    storage = SemiStorage(":memory:")
    observations = [
        _obs("wsts_global_sales", "2024-01", 50.0),
        _obs("wsts_global_sales", "2024-02", 52.0),
        _obs("sector_pe", "2024-01", 35.0, unit=""),
    ]
    count = storage.save_observations(observations)
    assert count == 3

    result = storage.observations("wsts_global_sales")
    assert len(result) == 2
    # DESC by period → 2024-02 first
    assert result[0]["period"] == "2024-02"
    assert result[0]["value"] == 52.0
    storage.close()


def test_latest_observations():
    storage = SemiStorage(":memory:")
    storage.save_observations([
        _obs("wsts_global_sales", "2024-01", 50.0),
        _obs("wsts_global_sales", "2024-02", 52.0),
        _obs("wsts_global_sales", "2024-03", 55.0),
        _obs("sector_pe", "2024-01", 30.0, unit=""),
        _obs("sector_pe", "2024-02", 35.0, unit=""),
    ])
    latest = storage.latest_observations()
    assert len(latest) == 2
    periods = {o["indicator_code"]: o["period"] for o in latest}
    assert periods["wsts_global_sales"] == "2024-03"
    assert periods["sector_pe"] == "2024-02"
    storage.close()


def test_observation_coverage():
    storage = SemiStorage(":memory:")
    seed(storage)
    storage.save_observations([
        _obs("wsts_global_sales", "2024-01", 50.0),
        _obs("wsts_global_sales", "2024-02", 52.0),
        _obs("sector_pe", "2024-01", 35.0, unit=""),
    ])
    coverage = storage.observation_coverage()
    assert isinstance(coverage, list)
    assert len(coverage) == _EXPECTED_INDICATORS
    cov_map = {c["code"]: c for c in coverage}
    assert cov_map["wsts_global_sales"]["count"] == 2
    assert cov_map["wsts_global_sales"]["latest_period"] == "2024-02"
    assert cov_map["sector_pe"]["count"] == 1
    storage.close()


# ---- 现货价格 ----

def test_save_and_get_prices():
    storage = SemiStorage(":memory:")
    prices = [
        _price("DDR5-8Gb", 3.5, "2024-01-01"),
        _price("DDR5-8Gb", 3.6, "2024-01-02"),
        _price("NAND-256Gb", 2.0, "2024-01-01"),
    ]
    count = storage.save_prices(prices)
    assert count == 3

    all_prices = storage.prices()
    assert len(all_prices) == 3

    ddr5 = storage.prices(variety="DDR5-8Gb")
    assert len(ddr5) == 2
    # DESC by quoted_at → 2024-01-02 first
    assert ddr5[0]["quoted_at"] == "2024-01-02"
    storage.close()


def test_price_series_chronological():
    storage = SemiStorage(":memory:")
    storage.save_prices([
        _price("DDR5-8Gb", 3.0, "2024-01-01"),
        _price("DDR5-8Gb", 3.5, "2024-01-02"),
        _price("DDR5-8Gb", 4.0, "2024-01-03"),
    ])
    series = storage.price_series("DDR5-8Gb")
    assert len(series) == 3
    # Chronological order (oldest first)
    assert series[0]["quoted_at"] == "2024-01-01"
    assert series[0]["price"] == 3.0
    assert series[-1]["quoted_at"] == "2024-01-03"
    assert series[-1]["price"] == 4.0
    storage.close()


# ---- 产业新闻 ----

def test_save_and_get_news():
    storage = SemiStorage(":memory:")
    news_items = [
        News(title="测试新闻1", url="http://example.com/1", source="test",
             published_at="2024-01-01"),
        News(title="测试新闻2", url="http://example.com/2", source="test",
             published_at="2024-01-02", tags=["存储"], segment_codes=["foundry_memory"]),
    ]
    count = storage.save_news(news_items)
    assert count == 2

    result = storage.news()
    assert len(result) == 2
    assert result[0]["title"] == "测试新闻2"

    memory_news = storage.news(segment_code="foundry_memory")
    assert len(memory_news) == 1
    assert memory_news[0]["title"] == "测试新闻2"
    storage.close()


# ---- 公司 ----

def test_companies_and_company():
    storage = SemiStorage(":memory:")
    seed(storage)
    companies = storage.companies()
    assert isinstance(companies, list)
    assert len(companies) >= 30

    company = storage.company("688981")
    assert company is not None
    assert company["name"] == "中芯国际"
    # company() parses segment_codes JSON → list
    assert isinstance(company["segment_codes"], list)
    assert "foundry_logic" in company["segment_codes"]

    assert storage.company("NONEXISTENT") is None
    storage.close()


def test_company_links():
    storage = SemiStorage(":memory:")
    seed(storage)
    links = storage.company_links("688981")
    assert len(links) >= 2
    for link in links:
        assert "indicator_name" in link
    storage.close()


def test_linkage_for_indicator():
    storage = SemiStorage(":memory:")
    seed(storage)
    links = storage.linkage_for_indicator("wsts_global_sales")
    assert len(links) >= 1
    for link in links:
        assert "company_name" in link
    storage.close()


# ---- 源健康状态 ----

def test_save_and_get_source_status():
    storage = SemiStorage(":memory:")
    storage.save_source_status(SourceStatus(source="wsts", ok=True, detail="ok"))
    storage.save_source_status(SourceStatus(source="trendforce", ok=False, detail="timeout"))

    statuses = storage.source_status()
    assert len(statuses) == 2
    status_map = {s["source"]: s for s in statuses}
    assert status_map["wsts"]["ok"] == 1
    assert status_map["trendforce"]["ok"] == 0
    storage.close()


# ---- 日报 ----

def test_save_and_get_report():
    storage = SemiStorage(":memory:")
    report = Report(
        date="2024-12-05",
        title="半导体产业日报 2024-12-05",
        markdown="# 测试日报\n\n内容",
        created_at="2024-12-05T10:00:00",
    )
    storage.save_report(report)

    retrieved = storage.report("2024-12-05")
    assert retrieved is not None
    assert retrieved["title"] == "半导体产业日报 2024-12-05"
    assert "# 测试日报" in retrieved["markdown"]

    reports = storage.reports()
    assert len(reports) == 1

    assert storage.report("2024-01-01") is None
    storage.close()


# ---- 采集批次 ----

def test_start_and_finish_run():
    storage = SemiStorage(":memory:")
    run_id = storage.start_run("wsts")
    assert run_id > 0

    storage.finish_run(run_id, ok=True, detail="success")

    runs = storage.runs()
    assert len(runs) == 1
    assert runs[0]["source"] == "wsts"
    assert runs[0]["ok"] == 1
    assert runs[0]["ended_at"] is not None
    storage.close()


# ---- check_same_thread ----

def test_check_same_thread_false():
    storage = SemiStorage(":memory:", check_same_thread=False)
    assert storage.segments() == []
    storage.close()


def test_check_same_thread_cross_thread():
    storage = SemiStorage(":memory:", check_same_thread=False)
    seed(storage)
    result = []

    def worker():
        result.append(len(storage.segments()))

    t = threading.Thread(target=worker)
    t.start()
    t.join()
    assert result[0] == 34
    storage.close()
