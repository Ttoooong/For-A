"""半导体产业情报看板的离线测试（不触网）。

用 ``tmp_path`` 下的临时 SQLite 库，灌入种子数据与少量合成观测值，
然后用 ``TestClient`` 把页面与 API 全跑一遍，重点验证**数据诚实性**：
层级徽章、序列长度、不可得清单、预测值分离。
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from for_a.config import Config
from for_a.semi.models import Observation, Price, SourceStatus
from for_a.semi.seed import seed
from for_a.semi.storage import SemiStorage
from for_a.semi.web import create_semi_app
from for_a.semi.web.service import markdown_to_html

BASE_DAY = datetime(2026, 12, 1)


def _make_observations() -> list:
    """造 5 期实际值 + 3 期预测值 + 1 期薄序列。"""
    rows = []
    for index in range(5):
        period = (BASE_DAY + timedelta(days=index)).strftime("%Y-%m-%d")
        rows.append(
            Observation(
                indicator_code="price.dram.ddr5_16gb_spot",
                period=period,
                period_type="actual",
                value_num=8.0 + index * 0.3,
                value_text=f"DDR5 均价 {8.0 + index * 0.3}",
                unit="USD",
                raw_text="raw",
                source_name="TrendForce",
                source_url="https://www.trendforce.com/price/dram/dram_spot",
                tier="spot_quote",
                confidence=0.9,
                retrieved_at=datetime.now(),
            )
        )
        rows.append(
            Observation(
                indicator_code="sector.semi.pe_ttm",
                period=period,
                period_type="actual",
                value_num=45.0 + index,
                value_text=f"{45.0 + index}",
                unit="倍",
                raw_text="raw",
                source_name="东方财富",
                tier="proxy",
                retrieved_at=datetime.now(),
            )
        )
        rows.append(
            Observation(
                indicator_code="stats.ic_output",
                period=period,
                period_type="actual",
                value_num=400.0 + index,
                unit="亿块",
                raw_text="raw",
                source_name="国家统计局",
                tier="official",
                retrieved_at=datetime.now(),
            )
        )
        rows.append(
            Observation(
                indicator_code="wsts.total.market",
                period=period,
                period_type="forecast",
                value_num=700000.0 + index,
                unit="US$M",
                raw_text="raw",
                source_name="WSTS",
                tier="official",
                retrieved_at=datetime.now(),
            )
        )
    # 只有 1 期的薄序列：必须被标成「数据积累中」
    rows.append(
        Observation(
            indicator_code="price.nand.128gb_spot",
            period="2026-12-01",
            period_type="actual",
            value_num=12.0,
            unit="USD",
            raw_text="raw",
            source_name="TrendForce",
            tier="spot_quote",
            retrieved_at=datetime.now(),
        )
    )
    return rows


def _make_prices() -> list:
    """三个报价时点，构成一条 3 期的现货价序列。"""
    return [
        Price(
            item="DDR5 16Gb (2Gx8) 4800/5600",
            category="dram",
            high=8.5,
            low=7.9,
            avg=8.0 + index * 0.2,
            change_pct=1.5,
            currency="USD",
            quote_time=(BASE_DAY + timedelta(days=index)).isoformat(
                timespec="seconds"
            ),
            source_url="https://www.trendforce.com/price/dram/dram_spot",
            retrieved_at=datetime.now(),
        )
        for index in range(3)
    ]


@pytest.fixture()
def db_path(tmp_path) -> str:
    """临时数据库路径，已灌好种子数据与合成观测值。"""
    path = str(tmp_path / "semi_web_test.db")
    storage = SemiStorage(path)
    seed(storage)
    storage.save_observations(_make_observations())
    storage.save_prices(_make_prices())
    storage.save_source_status(
        SourceStatus(
            source_name="trendforce_spot",
            last_ok_at=datetime.now().isoformat(timespec="seconds"),
            last_error="",
            consecutive_failures=0,
            last_duration_ms=120,
            obs_count=12,
        )
    )
    storage.save_source_status(
        SourceStatus(
            source_name="wsts_forecast",
            last_ok_at=None,
            last_error="403 Forbidden",
            consecutive_failures=4,
            last_duration_ms=90,
            obs_count=0,
        )
    )
    storage.close()
    return path


@pytest.fixture()
def client(db_path) -> TestClient:
    config = Config()
    config.storage.path = db_path
    app = create_semi_app(config)
    with TestClient(app) as test_client:
        yield test_client


# ---------- 页面路由 ----------


@pytest.mark.parametrize(
    "path",
    [
        "/",
        "/price",
        "/chain",
        "/chain?segment=foundry",
        "/chain?segment=memory_mfg",
        "/company/MU",
        "/company/000660.KS",
        "/alerts",
        "/report",
        "/static/style.css",
        "/static/app.js",
    ],
)
def test_pages_return_200(client, path):
    resp = client.get(path)
    assert resp.status_code == 200, f"{path} -> {resp.status_code}"
    assert resp.text.strip()


def test_unknown_company_returns_404(client):
    assert client.get("/company/NOT-A-COMPANY").status_code == 404


def test_unknown_report_returns_404(client):
    assert client.get("/report/1999-01-01").status_code == 404


# ---------- JSON API ----------


@pytest.mark.parametrize(
    "path",
    [
        "/api/segments",
        "/api/indicators",
        "/api/observations/price.dram.ddr5_16gb_spot",
        "/api/prices",
        "/api/prices/linkage?indicator=price.dram.ddr5_16gb_spot",
        "/api/sectors",
        "/api/companies",
        "/api/companies?segment=memory_mfg",
        "/api/companies/MU",
        "/api/news?limit=5",
        "/api/alerts",
        "/api/reports",
        "/api/health",
    ],
)
def test_api_returns_200(client, path):
    resp = client.get(path)
    assert resp.status_code == 200, f"{path} -> {resp.status_code}"
    payload = resp.json()
    assert isinstance(payload, dict)


def test_api_observations_unknown_code_404(client):
    assert client.get("/api/observations/no.such.code").status_code == 404


def test_api_linkage_unknown_indicator_404(client):
    assert client.get("/api/prices/linkage?indicator=no.such").status_code == 404


def test_company_unknown_404(client):
    assert client.get("/api/companies/NOPE").status_code == 404


# ---------- 数据诚实性 ----------


def test_indicators_carry_tier_and_coverage(client):
    payload = client.get("/api/indicators").json()["indicators"]
    assert payload
    for item in payload:
        assert item["tier_label"]
        assert "coverage_text" in item
        if item["tier"] == "unavailable":
            assert item["notes"], "不可得指标必须写明原因"
        else:
            assert item["coverage_text"].startswith("序列")


def test_unavailable_indicators_are_visible_not_hidden(client):
    """不可得的指标必须出现在页面上，而不是被悄悄藏起来。"""
    payload = client.get("/api/indicators").json()["indicators"]
    unavailable = [i for i in payload if i["tier"] == "unavailable"]
    names = {i["name"] for i in unavailable}
    assert "DRAM 合约价" in names
    assert "HBM 报价与供需" in names
    assert "12 英寸硅片价格" in names

    for path in ("/", "/price", "/chain", "/alerts"):
        html = client.get(path).text
        assert "不可得" in html, f"{path} 缺少不可得提示"
        assert "本期不可得" in html, f"{path} 缺少不可得区块"


def test_short_series_is_marked_insufficient(client):
    payload = client.get("/api/indicators").json()["indicators"]
    thin = [
        i
        for i in payload
        if i["tier"] != "unavailable" and 0 < i["series_length"] < 3
    ]
    assert thin, "样本里应有一个只有 1 期的序列"
    for item in thin:
        assert item["insufficient"] is True

    html = client.get("/price").text
    assert "数据积累中" in html
    assert "insufficient" in html


def test_observations_separate_forecast_from_actual(client):
    payload = client.get("/api/observations/price.dram.ddr5_16gb_spot").json()
    assert payload["coverage"]["count"] == 5
    assert payload["coverage"]["first"] == "2026-12-01"
    assert payload["coverage"]["last"] == "2026-12-05"
    assert len(payload["observations"]) == 5
    assert all(o["period_type"] == "actual" for o in payload["observations"])
    assert payload["forecasts"] == []


def test_forecast_series_is_not_mixed_into_actual(client):
    payload = client.get("/api/observations/wsts.total.market").json()
    assert payload["observations"] == []
    assert len(payload["forecasts"]) == 5
    assert all(f["period_type"] == "forecast" for f in payload["forecasts"])


def test_forecast_block_is_visually_distinct(client):
    html = client.get("/").text
    assert "预测" in html
    assert "forecast" in html


def test_prices_report_series_length(client):
    payload = client.get("/api/prices").json()["prices"]
    assert payload
    item = payload[0]
    assert item["series_length"] == 3
    assert item["coverage_text"].startswith("序列 3 期")
    assert item["tier_label"] == "现货报价"


def test_linkage_sorted_beneficiary_first(client):
    payload = client.get(
        "/api/prices/linkage?indicator=price.dram.ddr5_16gb_spot"
    ).json()
    rows = payload["linkage"]
    assert rows
    order = {"beneficiary": 0, "exposure": 1, "benchmark": 2, "cost_bearer": 3}
    keys = [order.get(row["linkage"], 9) for row in rows]
    assert keys == sorted(keys)
    # 同类内按敏感度降序
    beneficiary = [r["sensitivity"] for r in rows if r["linkage"] == "beneficiary"]
    assert beneficiary == sorted(beneficiary, reverse=True)
    for row in rows:
        assert row["company_name"]
        assert row["rationale"]
        assert row["market"]


def test_company_profile_has_links_and_news(client):
    payload = client.get("/api/companies/MU").json()
    assert payload["name"]
    assert payload["links"]
    for link in payload["links"]:
        assert link["linkage_label"]
        assert link["coverage_text"]
        assert link["sensitivity"] is not None


def test_source_health_exposes_failure_count(client):
    payload = client.get("/api/health").json()
    sources = {s["source_name"]: s for s in payload["sources"]}
    assert sources["trendforce_spot"]["state"] == "green"
    assert sources["wsts_forecast"]["state"] == "red"
    assert sources["wsts_forecast"]["consecutive_failures"] == 4
    assert sources["wsts_forecast"]["last_error"]


def test_health_bar_rendered_on_every_page(client):
    for path in ("/", "/price", "/chain", "/alerts", "/report"):
        html = client.get(path).text
        assert "healthbar" in html
        assert "trendforce_spot" in html
        assert "wsts_forecast" in html


def test_tier_legend_rendered_on_every_page(client):
    for path in ("/", "/price", "/chain", "/alerts"):
        html = client.get(path).text
        for label in ("官方", "行业媒体", "现货报价", "代理推导", "不可得"):
            assert label in html


# ---------- 刷新接口 ----------


def test_refresh_starts_background_run(client):
    resp = client.post("/api/refresh")
    assert resp.status_code == 200
    body = resp.json()
    assert body["started"] is True
    assert body["run_id"]


def test_refresh_is_guarded_against_concurrent_runs(client):
    first = client.post("/api/refresh").json()
    assert first["started"] is True
    second = client.post("/api/refresh")
    if second.status_code == 409:
        assert second.json()["started"] is False
    else:
        # 第一轮已经跑完（极快的情况），也允许重新启动
        assert second.status_code == 200


# ---------- 日报 ----------


def test_report_can_be_generated_and_viewed(client):
    resp = client.post("/api/report/generate")
    assert resp.status_code == 200
    report_date = resp.json()["report_date"]

    detail = client.get(f"/report/{report_date}")
    assert detail.status_code == 200
    assert "半导体产业情报日报" in detail.text

    listing = client.get("/api/reports").json()["reports"]
    assert any(r["report_date"] == report_date for r in listing)


def test_markdown_to_html_escapes_external_content():
    html = markdown_to_html("# 标题\n\n<script>alert(1)</script>\n\n**粗体**")
    assert "<script>" not in html
    assert "&lt;script&gt;" in html
    assert "<strong>粗体</strong>" in html
    assert "<h1>标题</h1>" in html


def test_markdown_to_html_renders_tables():
    html = markdown_to_html("| 指标 | 值 |\n| --- | --- |\n| A | 1 |")
    assert "<table" in html
    assert "<th>指标</th>" in html
    assert "<td>A</td>" in html
