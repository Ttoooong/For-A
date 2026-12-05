"""半导体看板 Web 应用测试。"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from for_a.semi.models import (
    News,
    Observation,
    PERIOD_ACTUAL,
    Price,
    Report,
    TIER_PROXY,
)
from for_a.semi.seed import seed
from for_a.semi.storage import SemiStorage
from for_a.semi.web.app import create_semi_app


@pytest.fixture
def seeded_app():
    storage = SemiStorage(":memory:", check_same_thread=False)
    seed(storage)
    storage.save_prices([
        Price(variety="DDR5-8Gb", price=3.5, unit="USD", change_pct=5.0,
              source="test", quoted_at="2024-01-01"),
        Price(variety="DDR5-8Gb", price=3.6, unit="USD", change_pct=2.0,
              source="test", quoted_at="2024-01-02"),
    ])
    storage.save_observations([
        Observation(indicator_code="wsts_global_sales", period="2024-01",
                    period_type=PERIOD_ACTUAL, value=50.0, unit="B USD",
                    source="test", tier=TIER_PROXY),
    ])
    storage.save_news([
        News(title="测试新闻", url="http://example.com", source="test",
             published_at="2024-01-01"),
    ])
    storage.save_report(Report(
        date="2024-12-05", title="半导体产业日报 2024-12-05",
        markdown="# 测试日报内容", created_at="2024-12-05T10:00:00",
    ))
    app = create_semi_app(storage)
    yield app
    storage.close()


@pytest.fixture
def empty_app():
    storage = SemiStorage(":memory:", check_same_thread=False)
    app = create_semi_app(storage)
    yield app
    storage.close()


# ---- 首页 ----

def test_dashboard_200(seeded_app):
    client = TestClient(seeded_app)
    response = client.get("/")
    assert response.status_code == 200


def test_dashboard_contains_keyword(seeded_app):
    client = TestClient(seeded_app)
    response = client.get("/")
    assert "半导体" in response.text or "市场趋势" in response.text


# ---- 价格监控 ----

def test_price_page_200(seeded_app):
    client = TestClient(seeded_app)
    response = client.get("/price")
    assert response.status_code == 200


def test_price_with_variety(seeded_app):
    client = TestClient(seeded_app)
    response = client.get("/price", params={"variety": "DDR5-8Gb"})
    assert response.status_code == 200


# ---- 产业链映射 ----

def test_chain_page_200(seeded_app):
    client = TestClient(seeded_app)
    response = client.get("/chain")
    assert response.status_code == 200


def test_chain_with_segment(seeded_app):
    client = TestClient(seeded_app)
    response = client.get("/chain", params={"segment": "foundry_logic"})
    assert response.status_code == 200


# ---- 异常预警 ----

def test_alerts_page_200(seeded_app):
    client = TestClient(seeded_app)
    response = client.get("/alerts")
    assert response.status_code == 200


# ---- 日报 ----

def test_report_page_no_data(empty_app):
    client = TestClient(empty_app)
    response = client.get("/report")
    assert response.status_code == 200


def test_report_page_with_data(seeded_app):
    client = TestClient(seeded_app)
    response = client.get("/report", params={"date": "2024-12-05"})
    assert response.status_code == 200
    assert "测试日报内容" in response.text


# ---- 公司详情 ----

def test_company_existing(seeded_app):
    client = TestClient(seeded_app)
    response = client.get("/company/688981")
    assert response.status_code == 200
    assert "中芯国际" in response.text


def test_company_nonexistent(seeded_app):
    client = TestClient(seeded_app)
    response = client.get("/company/NONEXISTENT")
    assert response.status_code == 200
    assert "未找到" in response.text


# ---- JSON API ----

def test_api_sources(seeded_app):
    client = TestClient(seeded_app)
    response = client.get("/api/sources")
    assert response.status_code == 200
    assert isinstance(response.json(), list)


def test_api_observations(seeded_app):
    client = TestClient(seeded_app)
    response = client.get("/api/observations/wsts_global_sales")
    assert response.status_code == 200
    data = response.json()
    assert isinstance(data, list)


def test_api_prices(seeded_app):
    client = TestClient(seeded_app)
    response = client.get("/api/prices/DDR5-8Gb")
    assert response.status_code == 200
    data = response.json()
    assert isinstance(data, list)


# ---- 空数据库路由 ----

def test_empty_db_dashboard(empty_app):
    client = TestClient(empty_app)
    response = client.get("/")
    assert response.status_code == 200


def test_empty_db_price(empty_app):
    client = TestClient(empty_app)
    response = client.get("/price")
    assert response.status_code == 200


def test_empty_db_chain(empty_app):
    client = TestClient(empty_app)
    response = client.get("/chain")
    assert response.status_code == 200


def test_empty_db_alerts(empty_app):
    client = TestClient(empty_app)
    response = client.get("/alerts")
    assert response.status_code == 200


def test_empty_db_report(empty_app):
    client = TestClient(empty_app)
    response = client.get("/report")
    assert response.status_code == 200


# ---- 静态文件 ----

def test_static_css(seeded_app):
    client = TestClient(seeded_app)
    response = client.get("/static/style.css")
    assert response.status_code == 200


def test_static_js(seeded_app):
    client = TestClient(seeded_app)
    response = client.get("/static/app.js")
    assert response.status_code == 200
