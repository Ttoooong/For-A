"""把半导体看板渲染为静态 HTML 站点。

供 ``for-a semi update`` 与演示脚本复用：读取存储 → 渲染全部页面 →
把站内绝对链接改写为静态文件名，输出到目标目录。
"""

from __future__ import annotations

import os
import re
import shutil
from pathlib import Path
from typing import Dict

from fastapi.testclient import TestClient

from .storage import SemiStorage
from .taxonomy import COMPANIES, SEGMENTS
from .web import create_semi_app

_STATIC_SRC = Path(__file__).resolve().parent / "web" / "static"

_APP_JS = """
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


def fix_links(html: str) -> str:
    """把动态路由链接改写为静态文件名。"""
    html = re.sub(r'(src|href)="/static/', r'\1="static/', html)
    html = re.sub(r'href="/company/([^"]+)"', r'href="company_\1.html"', html)
    html = re.sub(r'href="/chain\?segment=([^"]+)"', r'href="chain_segment_\1.html"', html)
    html = re.sub(r'href="/price\?variety=([^"]+)"', r'href="price_variety_\1.html"', html)
    html = re.sub(r'href="/report\?date=([^"]+)"', r'href="report.html"', html)
    html = html.replace('href="/"', 'href="index.html"')
    html = html.replace('href="/price"', 'href="price.html"')
    html = html.replace('href="/chain"', 'href="chain.html"')
    html = html.replace('href="/alerts"', 'href="alerts.html"')
    html = html.replace('href="/report"', 'href="report.html"')
    html = html.replace('data-path="/"', 'data-path="index.html"')
    html = html.replace('data-path="/price"', 'data-path="price.html"')
    html = html.replace('data-path="/chain"', 'data-path="chain.html"')
    html = html.replace('data-path="/alerts"', 'data-path="alerts.html"')
    html = html.replace('data-path="/report"', 'data-path="report.html"')
    html = html.replace(
        'window.location.href = "/price?variety=" + encodeURIComponent(varietyInput.value.trim());',
        'window.location.href = "price_variety_" + encodeURIComponent(varietyInput.value.trim()) + ".html";',
    )
    return html


def _variety_list(storage: SemiStorage) -> list:
    """从最新价格快照中取出全部品种代码。"""
    seen = []
    for row in storage.prices(limit=2000) or []:
        variety = row.get("variety")
        if variety and variety not in seen:
            seen.append(variety)
    return seen


def render_static_site(
    storage: SemiStorage,
    output_dir: str,
    static_src: Path | None = None,
) -> Dict[str, int]:
    """渲染整站，返回文件数与字节数。"""
    if os.path.exists(output_dir):
        shutil.rmtree(output_dir)
    os.makedirs(os.path.join(output_dir, "static"), exist_ok=True)

    client = TestClient(create_semi_app(storage))

    def render_page(path: str, filename: str) -> None:
        resp = client.get(path)
        if resp.status_code != 200:
            return
        html = fix_links(resp.text)
        with open(os.path.join(output_dir, filename), "w", encoding="utf-8") as fh:
            fh.write(html)

    render_page("/", "index.html")
    render_page("/price", "price.html")
    render_page("/chain", "chain.html")
    render_page("/alerts", "alerts.html")
    render_page("/report", "report.html")
    for seg_code in SEGMENTS:
        render_page(f"/chain?segment={seg_code}", f"chain_segment_{seg_code}.html")
    for company_code in COMPANIES:
        render_page(f"/company/{company_code}", f"company_{company_code}.html")
    for variety in _variety_list(storage):
        render_page(f"/price?variety={variety}", f"price_variety_{variety}.html")

    src = static_src or _STATIC_SRC
    static_dst = os.path.join(output_dir, "static")
    shutil.copy(str(src / "style.css"), os.path.join(static_dst, "style.css"))
    with open(os.path.join(static_dst, "app.js"), "w", encoding="utf-8") as fh:
        fh.write(_APP_JS)

    files = 0
    total_bytes = 0
    for root, _, filenames in os.walk(output_dir):
        for name in filenames:
            files += 1
            total_bytes += os.path.getsize(os.path.join(root, name))
    return {"files": files, "bytes": total_bytes}
