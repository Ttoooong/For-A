#!/usr/bin/env python
"""渲染半导体看板为静态 HTML 站点。"""

from __future__ import annotations

import os
import re
import shutil
from datetime import datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from for_a.semi.models import News, Observation, Price
from for_a.semi.report import SemiReportBuilder
from for_a.semi.seed import seed
from for_a.semi.storage import SemiStorage
from for_a.semi.taxonomy import COMPANIES, SEGMENTS
from for_a.semi.web import create_semi_app

OUTPUT_DIR = "/tmp/semi_static"
STATIC_SRC = Path(__file__).resolve().parent / "for_a" / "semi" / "web" / "static"


def fix_links(html: str) -> str:
    # 静态文件路径
    html = re.sub(r'(src|href)="/static/', r'\1="static/', html)
    # 公司链接: /company/XXX → company_XXX.html
    html = re.sub(r'href="/company/([^"]+)"', r'href="company_\1.html"', html)
    # 产业链环节链接: /chain?segment=XXX → chain_segment_XXX.html
    html = re.sub(r'href="/chain\?segment=([^"]+)"', r'href="chain_segment_\1.html"', html)
    # 价格品种链接: /price?variety=XXX → price_variety_XXX.html
    html = re.sub(r'href="/price\?variety=([^"]+)"', r'href="price_variety_\1.html"', html)
    # 日报日期链接: /report?date=XXX → report.html
    html = re.sub(r'href="/report\?date=([^"]+)"', r'href="report.html"', html)
    # 精确匹配链接
    html = html.replace('href="/"', 'href="index.html"')
    html = html.replace('href="/price"', 'href="price.html"')
    html = html.replace('href="/chain"', 'href="chain.html"')
    html = html.replace('href="/alerts"', 'href="alerts.html"')
    html = html.replace('href="/report"', 'href="report.html"')
    # 修复 data-path 属性
    html = html.replace('data-path="/"', 'data-path="index.html"')
    html = html.replace('data-path="/price"', 'data-path="price.html"')
    html = html.replace('data-path="/chain"', 'data-path="chain.html"')
    html = html.replace('data-path="/alerts"', 'data-path="alerts.html"')
    html = html.replace('data-path="/report"', 'data-path="report.html"')
    # 修复 JS 中的价格品种跳转
    html = html.replace(
        'window.location.href = "/price?variety=" + encodeURIComponent(varietyInput.value.trim());',
        'window.location.href = "price_variety_" + encodeURIComponent(varietyInput.value.trim()) + ".html";',
    )
    return html


def main() -> None:
    # 清理输出目录
    if os.path.exists(OUTPUT_DIR):
        shutil.rmtree(OUTPUT_DIR)
    os.makedirs(os.path.join(OUTPUT_DIR, "static"), exist_ok=True)

    # ---- 创建存储 + 种子数据 ----
    storage = SemiStorage(":memory:", check_same_thread=False)
    seed(storage)

    now = datetime.now()
    now_str = now.isoformat(timespec="seconds")

    # WSTS 月度销售额
    wsts_data = [
        ("2024-01", 47.6), ("2024-02", 45.2), ("2024-03", 48.8),
        ("2024-04", 51.2), ("2024-05", 49.8), ("2024-06", 50.5),
        ("2024-07", 52.3), ("2024-08", 54.1), ("2024-09", 53.7),
        ("2024-10", 55.2), ("2024-11", 54.9),
    ]
    obs = []
    for period, value in wsts_data:
        obs.append(Observation(
            indicator_code="wsts_global_sales", period=period, period_type="actual",
            value=value, unit="B USD", source="WSTS", tier="official", collected_at=now_str,
        ))
    # 预测值
    obs.append(Observation(
        indicator_code="wsts_forecast_global", period="2025", period_type="forecast",
        value=697.0, unit="B USD", source="WSTS", tier="official", collected_at=now_str,
    ))
    obs.append(Observation(
        indicator_code="wsts_forecast_growth", period="2025", period_type="forecast",
        value=11.2, unit="%", source="WSTS", tier="official", collected_at=now_str,
    ))
    # 增长率
    obs.append(Observation(
        indicator_code="wsts_global_growth", period="2024-11", period_type="actual",
        value=2.3, unit="%", source="WSTS", tier="official", collected_at=now_str,
    ))
    # 细分品类
    for ind_code, value, seg_code in [
        ("wsts_logic_sales", 20.5, "foundry_logic"),
        ("wsts_memory_sales", 12.3, "foundry_memory"),
        ("wsts_analog_sales", 8.7, "design_analog"),
        ("wsts_mos_micro_sales", 15.2, "design_logic"),
        ("wsts_discrete_sales", 3.8, "design_power"),
        ("wsts_opto_sales", 4.4, "design_rf"),
    ]:
        obs.append(Observation(
            indicator_code=ind_code, period="2024-11", period_type="actual",
            value=value, unit="B USD", source="WSTS", tier="official", collected_at=now_str,
        ))

    # 板块代理指标
    for ind_code, value, unit in [
        ("sector_pe", 45.2, ""), ("sector_pb", 3.8, ""),
        ("sector_gross_margin", 28.5, "%"), ("sector_debt_ratio", 42.3, "%"),
        ("sector_net_inflow", -15.3, "亿"), ("sector_revenue_growth", 12.5, "%"),
        ("sector_net_profit_growth", 8.7, "%"), ("sector_turnover_rate", 3.2, "%"),
        ("sector_rise_count", 45, "家"), ("sector_fall_count", 67, "家"),
        ("sector_market_cap", 32580.0, "亿"),
    ]:
        obs.append(Observation(
            indicator_code=ind_code, period="2024-12-05", period_type="actual",
            value=value, unit=unit, source="东方财富", tier="proxy", collected_at=now_str,
        ))

    # 个股指标（部分公司）
    for code in ["688981", "688012", "603501", "603986", "600584", "688256"]:
        for ind_code, value in [
            ("company_revenue", 45.2 + hash(code) % 100),
            ("company_net_profit", 3.5 + hash(code) % 10),
            ("company_gross_margin", 20.0 + hash(code) % 20),
            ("company_pe", 30.0 + hash(code) % 50),
            ("company_roe", 5.0 + hash(code) % 15),
            ("company_debt_ratio", 30.0 + hash(code) % 30),
        ]:
            obs.append(Observation(
                indicator_code=ind_code, period="2024Q3", period_type="actual",
                value=value, unit="", source="东方财富", tier="proxy", collected_at=now_str,
            ))
    storage.save_observations(obs)

    # 现货价格（5 天数据，用于趋势展示）
    varieties = {
        "DDR5-8Gb": 2.85, "DDR4-8Gb": 1.92, "DDR3-4Gb": 1.35,
        "NAND-SLC-1Tb": 3.45, "NAND-MLC-4Gb": 2.10, "GDDR6-8Gb": 5.20,
        "LPDDR5-8Gb": 2.45, "NAND-TLC-512Gb": 4.80, "NOR-512Mb": 0.85,
    }
    trends = {"DDR5-8Gb": 1, "DDR4-8Gb": 1, "DDR3-4Gb": -1, "NAND-SLC-1Tb": 1,
              "NAND-MLC-4Gb": 1, "GDDR6-8Gb": 1, "LPDDR5-8Gb": -1,
              "NAND-TLC-512Gb": 1, "NOR-512Mb": -1}
    for i in range(5):
        day = (now - timedelta(days=4 - i)).strftime("%Y-%m-%d")
        prices = []
        for v, base_price in varieties.items():
            direction = trends.get(v, 1)
            price = round(base_price * (1 + direction * i * 0.02), 2)
            pct = round(direction * 2.0, 1)
            prices.append(Price(
                variety=v, price=price, unit="USD", change_pct=pct,
                source="TrendForce", quoted_at=day,
            ))
        storage.save_prices(prices)

    # 产业新闻
    news_items = [
        ("DRAM现货价连涨三周，存储涨价周期确认", ["DRAM", "存储"], ["foundry_memory"]),
        ("台积电3nm产能满载，AI芯片代工需求强劲", ["台积电", "AI"], ["foundry_logic", "terminal_ai"]),
        ("中微公司刻蚀设备获大单，国产设备渗透率提升", ["刻蚀", "设备"], ["equipment_etch"]),
        ("全球半导体销售额连续三月正增长，周期复苏信号明确", ["WSTS", "周期"], []),
        ("长电科技先进封装产能扩张，Chiplet需求驱动", ["封装", "Chiplet"], ["osat_advanced"]),
        ("美光HBM3E量产，AI存储需求持续高景气", ["HBM", "美光"], ["foundry_memory", "terminal_ai"]),
        ("英伟达Blackwell平台出货超预期，台积电CoWoS产能紧张", ["英伟达", "CoWoS"], ["terminal_ai", "foundry_logic"]),
    ]
    for idx, (title, tags, segs) in enumerate(news_items):
        pub_time = (now - timedelta(hours=idx * 3)).isoformat(timespec="seconds")
        storage.save_news([News(
            title=title, url=f"https://example.com/news/{idx}",
            source="TrendForce", published_at=pub_time,
            tags=tags, segment_codes=segs,
        )])

    # 生成日报
    today = now.strftime("%Y-%m-%d")
    report = SemiReportBuilder(storage).build(date=today)
    storage.save_report(report)

    # ---- 创建应用 + 渲染页面 ----
    app = create_semi_app(storage)
    client = TestClient(app)

    def render_page(path: str, filename: str) -> None:
        resp = client.get(path)
        if resp.status_code != 200:
            print(f"  WARN: {path} returned {resp.status_code}")
            return
        html = fix_links(resp.text)
        filepath = os.path.join(OUTPUT_DIR, filename)
        with open(filepath, "w", encoding="utf-8") as f:
            f.write(html)
        print(f"  {path} -> {filename} ({len(html)} bytes)")

    # 主页面
    print("渲染主页面...")
    render_page("/", "index.html")
    render_page("/price", "price.html")
    render_page("/chain", "chain.html")
    render_page("/alerts", "alerts.html")
    render_page("/report", "report.html")

    # 产业链环节页面
    print("渲染产业链环节页面...")
    for seg_code in SEGMENTS:
        render_page(f"/chain?segment={seg_code}", f"chain_segment_{seg_code}.html")

    # 公司页面
    print("渲染公司页面...")
    for company_code in COMPANIES:
        render_page(f"/company/{company_code}", f"company_{company_code}.html")

    # 价格品种页面
    print("渲染价格品种页面...")
    for v in varieties:
        render_page(f"/price?variety={v}", f"price_variety_{v}.html")

    # 复制静态文件
    print("复制静态文件...")
    static_dst = os.path.join(OUTPUT_DIR, "static")
    shutil.copy(str(STATIC_SRC / "style.css"), os.path.join(static_dst, "style.css"))

    # 自定义 app.js（适配静态站点导航高亮）
    app_js = """
/* 半导体看板前端脚本 —— 静态站点版 */
(function () {
  "use strict";
  var path = window.location.pathname.split("/").pop() || "index.html";
  var links = document.querySelectorAll(".nav-links a");
  links.forEach(function (link) {
    var dataPath = link.getAttribute("data-path");
    if (path === dataPath || (dataPath === "chain.html" && path.indexOf("chain_") === 0)) {
      link.classList.add("active");
    }
  });
  var varietyInput = document.getElementById("variety-input");
  if (varietyInput) {
    varietyInput.addEventListener("keydown", function (e) {
      if (e.key === "Enter" && varietyInput.value.trim()) {
        window.location.href = "price_variety_" + encodeURIComponent(varietyInput.value.trim()) + ".html";
      }
    });
  }
})();
"""
    with open(os.path.join(static_dst, "app.js"), "w", encoding="utf-8") as f:
        f.write(app_js)

    # 统计
    total = sum(len(files) for _, _, files in os.walk(OUTPUT_DIR))
    total_size = sum(os.path.getsize(os.path.join(r, f)) for r, _, fs in os.walk(OUTPUT_DIR) for f in fs)
    print(f"\n渲染完成: {total} 个文件, {total_size / 1024:.1f} KB")
    print(f"输出目录: {OUTPUT_DIR}")


if __name__ == "__main__":
    main()
