"""SemiStorage 的离线 pytest 测试（不触网）。

用 ``tmp_path`` 下的临时 SQLite 库，灌入种子数据与少量合成观测值，
逐一验证 SemiStorage 的公开方法：环节树、指标、观测值幂等写入、
期间类型过滤、现货价序列、公司映射、新闻、源健康、日报与采集批次。
"""

from __future__ import annotations

from datetime import datetime

import pytest

from for_a.semi.models import (
    CompanyIndicatorLink,
    LINKAGE_BENEFICIARY,
    News,
    Observation,
    Price,
    Report,
    SourceStatus,
)
from for_a.semi.seed import seed
from for_a.semi.storage import SemiStorage


# ------------------------------------------------------------------ helpers


def _seeded_storage(tmp_path) -> SemiStorage:
    """创建一个全新临时库并灌入种子数据。"""
    storage = SemiStorage(str(tmp_path / "test.db"))
    seed(storage)
    return storage


# ------------------------------------------------------------------ segments


def test_segments_nonempty(tmp_path):
    storage = _seeded_storage(tmp_path)
    rows = storage.segments()
    assert len(rows) > 0
    # 每行应有 code / name 字段
    assert all(row["code"] for row in rows)
    assert all(row["name"] for row in rows)
    storage.close()


def test_segment_tree_nested(tmp_path):
    storage = _seeded_storage(tmp_path)
    tree = storage.segment_tree()
    assert isinstance(tree, list)
    assert len(tree) > 0
    # 根节点 level == 1
    for root in tree:
        assert root["level"] == 1
        assert "children" in root
    # 至少有一个根节点拥有子节点
    has_child = any(len(root["children"]) > 0 for root in tree)
    assert has_child
    storage.close()


# ----------------------------------------------------------------- indicators


def test_indicators_seeded(tmp_path):
    storage = _seeded_storage(tmp_path)
    rows = storage.indicators()
    assert len(rows) > 0
    assert all(row["code"] for row in rows)
    storage.close()


def test_indicator_by_code(tmp_path):
    storage = _seeded_storage(tmp_path)
    row = storage.indicator("price.dram.ddr5_16gb_spot")
    assert row is not None
    assert row["code"] == "price.dram.ddr5_16gb_spot"


def test_indicator_nonexistent_returns_none(tmp_path):
    storage = _seeded_storage(tmp_path)
    assert storage.indicator("does.not.exist") is None
    storage.close()


# ------------------------------------------------------------- observations


def _make_obs(period: str = "2026-12-01", period_type: str = "actual") -> Observation:
    return Observation(
        indicator_code="price.dram.ddr5_16gb_spot",
        period=period,
        period_type=period_type,
        value_num=8.5,
        value_text="8.5 USD",
        unit="USD",
        raw_text="DDR5 均价 8.5",
        source_name="TrendForce",
        source_url="https://www.trendforce.com/price/dram/dram_spot",
        tier="spot_quote",
        confidence=0.9,
        retrieved_at=datetime(2026, 12, 1, 10, 0, 0),
    )


def test_observation_insert_and_retrieve(tmp_path):
    storage = _seeded_storage(tmp_path)
    n = storage.save_observations([_make_obs()])
    assert n == 1

    rows = storage.observations("price.dram.ddr5_16gb_spot")
    assert len(rows) == 1
    assert rows[0]["value_num"] == pytest.approx(8.5)
    assert rows[0]["period_type"] == "actual"

    latest = storage.latest_observations()
    assert any(r["indicator_code"] == "price.dram.ddr5_16gb_spot" for r in latest)

    cov = storage.observation_coverage()
    assert "price.dram.ddr5_16gb_spot" in cov
    assert cov["price.dram.ddr5_16gb_spot"]["count"] == 1
    storage.close()


def test_observation_idempotent(tmp_path):
    storage = _seeded_storage(tmp_path)
    obs = _make_obs()
    storage.save_observations([obs])
    storage.save_observations([obs])  # same indicator_code + period + period_type
    rows = storage.observations("price.dram.ddr5_16gb_spot")
    assert len(rows) == 1  # INSERT OR REPLACE → no duplicate
    storage.close()


def test_observation_period_type_filter(tmp_path):
    storage = _seeded_storage(tmp_path)
    storage.save_observations([
        _make_obs(period="2026-11-01", period_type="actual"),
        _make_obs(period="2026-11-01", period_type="forecast"),
    ])

    actual_rows = storage.observations("price.dram.ddr5_16gb_spot", period_type="actual")
    assert len(actual_rows) == 1
    assert actual_rows[0]["period_type"] == "actual"

    forecast_rows = storage.observations("price.dram.ddr5_16gb_spot", period_type="forecast")
    assert len(forecast_rows) == 1
    assert forecast_rows[0]["period_type"] == "forecast"
    storage.close()


# ------------------------------------------------------------------- prices


def test_prices_and_price_series(tmp_path):
    storage = _seeded_storage(tmp_path)
    prices = [
        Price(
            item="DDR5 16Gb (2Gx8) 4800/5600",
            category="DRAM",
            high=9.0,
            low=8.0,
            avg=8.5,
            change_pct=1.2,
            currency="USD",
            quote_time="2026-12-01",
            source_url="https://www.trendforce.com/price/dram/dram_spot",
            retrieved_at=datetime(2026, 12, 1, 10, 0, 0),
        ),
        Price(
            item="DDR5 16Gb (2Gx8) 4800/5600",
            category="DRAM",
            high=9.5,
            low=8.5,
            avg=9.0,
            change_pct=0.6,
            currency="USD",
            quote_time="2026-12-02",
            source_url="https://www.trendforce.com/price/dram/dram_spot",
            retrieved_at=datetime(2026, 12, 2, 10, 0, 0),
        ),
    ]
    n = storage.save_prices(prices)
    assert n == 2

    all_prices = storage.prices()
    assert len(all_prices) == 2

    dram_prices = storage.prices(category="DRAM")
    assert len(dram_prices) == 2

    series = storage.price_series("DDR5 16Gb (2Gx8) 4800/5600")
    assert len(series) == 2
    # ordered by quote_time ascending
    assert series[0]["quote_time"] == "2026-12-01"
    assert series[1]["quote_time"] == "2026-12-02"
    storage.close()


# ---------------------------------------------------------------- companies


def test_company_and_links(tmp_path):
    storage = _seeded_storage(tmp_path)
    company = storage.company("000660.KS")
    assert company is not None
    assert company["name"] == "SK海力士"

    links = storage.company_links("000660.KS")
    assert len(links) > 0
    # link rows carry indicator_name from the join
    assert all("indicator_name" in link.keys() for link in links)
    storage.close()


def test_linkage_for_indicator(tmp_path):
    storage = _seeded_storage(tmp_path)
    rows = storage.linkage_for_indicator("price.dram.ddr5_16gb_spot")
    assert len(rows) > 0
    # each row should carry company info from the join
    assert all("name" in r.keys() for r in rows)
    # SK海力士 (000660.KS) is a beneficiary of DRAM spot price
    codes = [r["company_code"] for r in rows]
    assert "000660.KS" in codes
    storage.close()


# --------------------------------------------------------------------- news


def test_news_insert_and_retrieve(tmp_path):
    storage = _seeded_storage(tmp_path)
    news_item = News(
        id="news-001",
        title="DRAM 现货价连续上涨",
        body="DDR5 现货均价突破 9 美元",
        url="https://www.trendforce.com/presscenter/news/001",
        published_at=datetime(2026, 12, 1, 9, 0, 0),
        source_name="TrendForce",
        tier="industry_press",
        tags="DRAM,DDR5",
        entities="SK海力士,美光",
        relevance=0.8,
    )
    n = storage.save_news([news_item])
    assert n == 1

    rows = storage.news()
    assert len(rows) == 1
    assert rows[0]["title"] == "DRAM 现货价连续上涨"

    # limit parameter
    storage.save_news([
        News(id="news-002", title="NAND 价格企稳", published_at=datetime(2026, 12, 2)),
        News(id="news-003", title="HBM 需求强劲", published_at=datetime(2026, 12, 3)),
    ])
    limited = storage.news(limit=2)
    assert len(limited) == 2
    # ordered by published_at DESC → newest first
    assert limited[0]["id"] == "news-003"
    storage.close()


# ---------------------------------------------------------- source_status


def test_source_status_insert_and_retrieve(tmp_path):
    storage = _seeded_storage(tmp_path)
    status = SourceStatus(
        source_name="TrendForce",
        last_ok_at="2026-12-01T10:00:00",
        last_error="",
        consecutive_failures=0,
        last_duration_ms=350,
        obs_count=12,
    )
    storage.save_source_status(status)

    rows = storage.source_status()
    assert len(rows) == 1
    assert rows[0]["source_name"] == "TrendForce"
    assert rows[0]["obs_count"] == 12

    # upsert: update existing row
    updated = SourceStatus(
        source_name="TrendForce",
        last_ok_at="2026-12-02T10:00:00",
        last_error="timeout",
        consecutive_failures=1,
        last_duration_ms=5000,
        obs_count=13,
    )
    storage.save_source_status(updated)
    rows = storage.source_status()
    assert len(rows) == 1  # no duplicate
    assert rows[0]["consecutive_failures"] == 1
    assert rows[0]["last_error"] == "timeout"
    storage.close()


# ------------------------------------------------------------- reports


def test_reports_and_report_by_id(tmp_path):
    storage = _seeded_storage(tmp_path)
    report = Report(
        report_date="2026-12-01",
        markdown="# 日报\nDRAM 价格上涨",
        sections=[{"title": "行情", "body": "DDR5 涨价"}],
        generated_at=datetime(2026, 12, 1, 18, 0, 0),
    )
    storage.save_report(report)

    rows = storage.reports()
    assert len(rows) == 1
    assert rows[0]["report_date"] == "2026-12-01"

    single = storage.report("2026-12-01")
    assert single is not None
    assert "DRAM" in single["markdown"]


def test_report_nonexistent_returns_none(tmp_path):
    storage = _seeded_storage(tmp_path)
    assert storage.report("1999-01-01") is None
    storage.close()


# ---------------------------------------------------------------- runs


def test_runs_insert_and_retrieve(tmp_path):
    storage = _seeded_storage(tmp_path)
    storage.start_run("run-001")
    storage.finish_run("run-001", "ok", {"indicators": 10, "observations": 5})

    rows = storage.runs()
    assert len(rows) == 1
    assert rows[0]["run_id"] == "run-001"
    assert rows[0]["status"] == "ok"
    assert rows[0]["finished_at"] is not None
    storage.close()
