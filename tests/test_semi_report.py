"""SemiReportBuilder 离线测试（不触网）。

用 tmp_path 下的临时 SQLite 库，灌入种子数据与少量合成观测值，
验证日报生成器的数据诚实性：预测值与实际值分离、序列长度、不可得清单。
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from for_a.semi.models import Observation
from for_a.semi.report import LINKAGE_LABELS, TIER_LABELS, SemiReportBuilder
from for_a.semi.seed import seed
from for_a.semi.storage import SemiStorage

BASE_DAY = datetime(2026, 12, 1)


def _seeded(tmp_path) -> SemiStorage:
    """创建并灌入种子数据的临时存储。"""
    storage = SemiStorage(str(tmp_path / "test.db"))
    seed(storage)
    return storage


# ---- build 基础行为 ----


def test_build_returns_report_with_seeded_data_only(tmp_path):
    """仅有种子数据（无任何观测值）时，build 不报错并返回完整 Report。"""
    storage = _seeded(tmp_path)
    builder = SemiReportBuilder(storage)
    report = builder.build("2026-12-05")
    assert report.report_date == "2026-12-05"
    assert report.generated_at is not None
    assert isinstance(report.markdown, str) and report.markdown
    assert len(report.sections) == 6
    titles = [s["title"] for s in report.sections]
    assert titles == ["周期定位", "价格监控", "传导映射", "估值与盈利", "产业新闻", "数据质量"]
    # 没有观测值时，各数据行应为空但不报错
    assert report.sections[0]["rows"] == []
    assert report.sections[1]["rows"] == []
    storage.close()


# ---- 周期定位：实际值 ----


def test_cycle_section_includes_actual_observation(tmp_path):
    """插入一条实际观测值后，周期定位章节应包含该指标。"""
    storage = _seeded(tmp_path)
    storage.save_observations(
        [
            Observation(
                indicator_code="stats.ic_output",
                period="2026-11",
                period_type="actual",
                value_num=420.0,
                value_text="420.0 亿块",
                unit="亿块",
                raw_text="raw",
                source_name="国家统计局",
                tier="official",
                retrieved_at=datetime.now(),
            )
        ]
    )
    builder = SemiReportBuilder(storage)
    cycle = builder._section_cycle()
    codes = [r["indicator"] for r in cycle["rows"]]
    assert "stats.ic_output" in codes
    row = next(r for r in cycle["rows"] if r["indicator"] == "stats.ic_output")
    assert row["value"] == "420.0 亿块"
    storage.close()


# ---- 预测值与实际值分离 ----


def test_forecast_and_actual_not_mixed(tmp_path):
    """同一指标插入实际值与预测值后，二者分列于 rows 与 forecasts，互不混入。"""
    storage = _seeded(tmp_path)
    storage.save_observations(
        [
            Observation(
                indicator_code="wsts.total.market",
                period="2026-11",
                period_type="actual",
                value_num=650000.0,
                value_text="ACTUAL_VALUE",
                unit="US$M",
                raw_text="raw",
                source_name="WSTS",
                tier="official",
                retrieved_at=datetime.now(),
            ),
            Observation(
                indicator_code="wsts.total.market",
                period="2026-12",
                period_type="forecast",
                value_num=700000.0,
                value_text="FORECAST_VALUE",
                unit="US$M",
                raw_text="raw",
                source_name="WSTS",
                tier="official",
                retrieved_at=datetime.now(),
            ),
        ]
    )
    builder = SemiReportBuilder(storage)
    cycle = builder._section_cycle()
    actual_values = [
        r["value"] for r in cycle["rows"] if r["indicator"] == "wsts.total.market"
    ]
    forecast_values = [
        r["value"] for r in cycle["forecasts"] if r["name"] == "全球半导体市场规模"
    ]
    # 实际值在 rows，预测值在 forecasts
    assert "ACTUAL_VALUE" in actual_values
    assert "FORECAST_VALUE" in forecast_values
    # 不互相混入
    assert "FORECAST_VALUE" not in actual_values
    assert "ACTUAL_VALUE" not in forecast_values
    storage.close()


def test_forecast_only_does_not_appear_in_actuals(tmp_path):
    """仅插入预测值时，预测值不出现在周期定位的实际值行中。"""
    storage = _seeded(tmp_path)
    storage.save_observations(
        [
            Observation(
                indicator_code="wsts.memory.market",
                period="2026-12",
                period_type="forecast",
                value_num=180000.0,
                value_text="FORECAST_ONLY",
                unit="US$M",
                raw_text="raw",
                source_name="WSTS",
                tier="official",
                retrieved_at=datetime.now(),
            ),
        ]
    )
    builder = SemiReportBuilder(storage)
    cycle = builder._section_cycle()
    actual_values = [r["value"] for r in cycle["rows"]]
    assert "FORECAST_ONLY" not in actual_values
    assert len(cycle["forecasts"]) >= 1
    storage.close()


# ---- 价格监控 ----


def test_price_section_shows_series_length_and_streak(tmp_path):
    """插入多期现货价观测值后，价格监控显示序列长度与连续方向。"""
    storage = _seeded(tmp_path)
    obs = []
    for i in range(3):
        period = (BASE_DAY + timedelta(days=i)).strftime("%Y-%m-%d")
        obs.append(
            Observation(
                indicator_code="price.dram.ddr5_16gb_spot",
                period=period,
                period_type="actual",
                value_num=8.0 + i * 0.3,
                unit="USD",
                raw_text="raw",
                source_name="TrendForce",
                tier="spot_quote",
                retrieved_at=datetime.now(),
            )
        )
    storage.save_observations(obs)
    builder = SemiReportBuilder(storage)
    price = builder._section_price()
    assert len(price["rows"]) >= 1
    row = next(
        r for r in price["rows"] if r["indicator"] == "price.dram.ddr5_16gb_spot"
    )
    assert row["series_length"] == 3
    assert row["direction"] == "up"
    assert row["streak"] == 3
    storage.close()


# ---- 数据质量：不可得指标 ----


def test_quality_section_lists_six_unavailable_indicators(tmp_path):
    """数据质量章节列出 6 个不可得指标（付费墙或源站不可访问）。"""
    storage = _seeded(tmp_path)
    builder = SemiReportBuilder(storage)
    quality = builder._section_quality()
    names = [u["name"] for u in quality["unavailable"]]
    assert len(quality["unavailable"]) == 6
    for expected in [
        "DRAM 合约价",
        "HBM 报价与供需",
        "晶圆代工价格",
        "先进封装报价",
        "12 英寸硅片价格",
        "全球半导体设备销售额",
    ]:
        assert expected in names
    storage.close()


# ---- 标签字典 ----


def test_tier_labels_contains_all_keys():
    """TIER_LABELS 必须覆盖全部五个来源层级。"""
    assert set(TIER_LABELS.keys()) == {
        "official",
        "industry_press",
        "spot_quote",
        "proxy",
        "unavailable",
    }


def test_linkage_labels_contains_all_keys():
    """LINKAGE_LABELS 必须覆盖全部四种关联类型。"""
    assert set(LINKAGE_LABELS.keys()) == {
        "beneficiary",
        "cost_bearer",
        "exposure",
        "benchmark",
    }


# ---- 完整 build：markdown 包含观测值与不可得清单 ----


def test_build_markdown_includes_observation_and_unavailable(tmp_path):
    """完整 build 后，markdown 中包含已插入的观测值与不可得指标名。"""
    storage = _seeded(tmp_path)
    storage.save_observations(
        [
            Observation(
                indicator_code="stats.ic_output",
                period="2026-11",
                period_type="actual",
                value_num=420.0,
                value_text="420.0 亿块",
                unit="亿块",
                raw_text="raw",
                source_name="国家统计局",
                tier="official",
                retrieved_at=datetime.now(),
            ),
        ]
    )
    builder = SemiReportBuilder(storage)
    report = builder.build("2026-12-05")
    md = report.markdown
    assert "420.0 亿块" in md
    # 不可得指标出现在数据质量章节
    assert "DRAM 合约价" in md
    assert "全球半导体设备销售额" in md
    storage.close()
