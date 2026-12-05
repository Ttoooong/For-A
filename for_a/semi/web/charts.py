"""看板图表渲染：纯 Python 生成内联 SVG，无前端依赖。

所有图表都以字符串返回，模板中用 ``|safe`` 直接输出。
"""

from __future__ import annotations

import html
from typing import Dict, List, Sequence, Tuple

_PALETTE = ["#2563eb", "#dc2626", "#059669", "#d97706", "#7c3aed", "#0891b2"]


def _fmt(value: float) -> str:
    """数值格式化：大数用千分位，小数保留两位。"""
    if abs(value) >= 1000:
        return f"{value:,.0f}"
    if abs(value) >= 10:
        return f"{value:.1f}"
    return f"{value:.2f}"


def line_chart(
    series: List[Dict],
    width: int = 660,
    height: int = 220,
    unit: str = "",
) -> str:
    """多序列折线图。

    ``series`` 元素形如 ``{"name": "DRAM", "data": [(label, value), ...]}``，
    颜色缺省时按调色板自动分配。数据不足 2 个点时返回提示。
    """
    clean: List[Dict] = []
    for idx, item in enumerate(series):
        points = [
            (str(label), float(value))
            for label, value in (item.get("data") or [])
            if value is not None
        ]
        if not points:
            continue
        clean.append({
            "name": item.get("name") or f"序列{idx + 1}",
            "color": item.get("color") or _PALETTE[idx % len(_PALETTE)],
            "points": points,
        })
    if not clean or sum(len(s["points"]) for s in clean) < 2:
        return '<p class="empty-hint">数据不足，暂无法绘制趋势图</p>'

    values = [v for s in clean for _, v in s["points"]]
    vmin, vmax = min(values), max(values)
    if vmax == vmin:
        vmax, vmin = vmax * 1.1 + 1, vmin * 0.9
    pad = (vmax - vmin) * 0.08
    vmin, vmax = vmin - pad, vmax + pad

    left, right, top, bottom = 52, 14, 26, 26
    plot_w = width - left - right
    plot_h = height - top - bottom

    def y_of(value: float) -> float:
        return top + (vmax - value) / (vmax - vmin) * plot_h

    parts: List[str] = [
        f'<svg class="chart" viewBox="0 0 {width} {height}" '
        f'role="img" aria-label="趋势图" preserveAspectRatio="xMidYMid meet">'
    ]
    # 网格与纵轴刻度
    for frac in (0.0, 0.5, 1.0):
        y = top + plot_h * frac
        value = vmax - (vmax - vmin) * frac
        parts.append(
            f'<line x1="{left}" y1="{y:.1f}" x2="{width - right}" y2="{y:.1f}" '
            f'stroke="#e5e7eb" stroke-width="1"/>'
        )
        parts.append(
            f'<text x="{left - 6}" y="{y + 4:.1f}" text-anchor="end" '
            f'font-size="10" fill="#6b7280">{_fmt(value)}</text>'
        )
    # 折线与端点
    for s in clean:
        pts = s["points"]
        count = len(pts)
        coords = []
        for i, (_, value) in enumerate(pts):
            x = left + (plot_w * i / max(1, count - 1))
            coords.append((x, y_of(value)))
        color = s["color"]
        if len(coords) > 1:
            path = " ".join(f"{x:.1f},{y:.1f}" for x, y in coords)
            parts.append(
                f'<polyline points="{path}" fill="none" stroke="{color}" '
                f'stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>'
            )
        lx, ly = coords[-1]
        last_value = pts[-1][1]
        parts.append(f'<circle cx="{lx:.1f}" cy="{ly:.1f}" r="3.2" fill="{color}"/>')
        parts.append(
            f'<text x="{min(lx + 6, width - right)}" y="{max(ly - 6, top + 10):.1f}" '
            f'font-size="10" fill="{color}">{_fmt(last_value)}</text>'
        )
        # 首尾横轴标签
        first_label = pts[0][0]
        last_label = pts[-1][0]
        parts.append(
            f'<text x="{left}" y="{height - 6}" text-anchor="start" '
            f'font-size="10" fill="#9ca3af">{html.escape(first_label)}</text>'
        )
        parts.append(
            f'<text x="{width - right}" y="{height - 6}" text-anchor="end" '
            f'font-size="10" fill="#9ca3af">{html.escape(last_label)}</text>'
        )
        break  # 横轴标签只画一次

    # 图例
    legend_x = left
    for idx, s in enumerate(clean):
        parts.append(
            f'<circle cx="{legend_x}" cy="12" r="4" fill="{s["color"]}"/>'
            f'<text x="{legend_x + 8}" y="15" font-size="11" fill="#374151">'
            f'{html.escape(s["name"])}</text>'
        )
        legend_x += max(90, len(s["name"]) * 13 + 34)
        if legend_x > width - 80:
            break
    if unit:
        parts.append(
            f'<text x="{width - right}" y="15" text-anchor="end" '
            f'font-size="10" fill="#9ca3af">单位：{html.escape(unit)}</text>'
        )
    parts.append("</svg>")
    return "".join(parts)


def bar_chart(
    items: Sequence[Tuple[str, float]],
    width: int = 660,
    bar_height: int = 22,
    unit: str = "",
) -> str:
    """横向条形图，支持正负值（以 0 为基线）。"""
    rows = [(str(label), float(value)) for label, value in items]
    if not rows:
        return '<p class="empty-hint">暂无数据</p>'
    max_abs = max(abs(v) for _, v in rows) or 1.0
    label_w, value_w = 170, 70
    plot_w = width - label_w - value_w
    height = len(rows) * bar_height + 12
    zero_x = label_w + plot_w / 2

    parts: List[str] = [
        f'<svg class="chart" viewBox="0 0 {width} {height}" '
        f'role="img" aria-label="条形图" preserveAspectRatio="xMidYMid meet">'
    ]
    for idx, (label, value) in enumerate(rows):
        y = idx * bar_height + 6
        bar_w = abs(value) / max_abs * (plot_w / 2)
        color = "#dc2626" if value >= 0 else "#059669"
        if value >= 0:
            x, w = zero_x, bar_w
        else:
            x, w = zero_x - bar_w, bar_w
        parts.append(
            f'<text x="{label_w - 8}" y="{y + 15}" text-anchor="end" '
            f'font-size="11" fill="#374151">{html.escape(label)}</text>'
        )
        parts.append(
            f'<rect x="{x:.1f}" y="{y + 4}" width="{max(w, 1):.1f}" '
            f'height="{bar_height - 8}" rx="2" fill="{color}" opacity="0.85"/>'
        )
        parts.append(
            f'<text x="{zero_x + plot_w / 2 + 6}" y="{y + 15}" font-size="10" '
            f'fill="#6b7280">{_fmt(value)}{html.escape(unit)}</text>'
        )
    parts.append("</svg>")
    return "".join(parts)


def sparkline(
    points: Sequence[Tuple[str, float]],
    width: int = 130,
    height: int = 34,
) -> str:
    """迷你走势线，用于表格内展示价格轨迹。"""
    values = [float(v) for _, v in points if v is not None]
    if len(values) < 2:
        return '<span class="spark-empty">—</span>'
    vmin, vmax = min(values), max(values)
    if vmax == vmin:
        vmax, vmin = vmax + 1, vmin - 1
    pad = 2
    usable_w = width - pad * 2
    usable_h = height - pad * 2

    def xy(i: int, value: float) -> Tuple[float, float]:
        x = pad + usable_w * i / (len(values) - 1)
        y = pad + usable_h * (vmax - value) / (vmax - vmin)
        return x, y

    coords = [xy(i, v) for i, v in enumerate(values)]
    path = " ".join(f"{x:.1f},{y:.1f}" for x, y in coords)
    color = "#dc2626" if values[-1] >= values[0] else "#059669"
    last_x, last_y = coords[-1]
    return (
        f'<svg class="spark" viewBox="0 0 {width} {height}" '
        f'role="img" aria-label="迷你走势">'
        f'<polyline points="{path}" fill="none" stroke="{color}" '
        f'stroke-width="1.6" stroke-linejoin="round" stroke-linecap="round"/>'
        f'<circle cx="{last_x:.1f}" cy="{last_y:.1f}" r="2" fill="{color}"/>'
        f'</svg>'
    )
