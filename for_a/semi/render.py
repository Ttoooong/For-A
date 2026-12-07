"""静态看板渲染：把采集结果输出为单文件 HTML（内联样式与 SVG）。"""

from __future__ import annotations

import html
import os
from typing import Any, Dict, List, Sequence

UP = "#ff5a5f"
DOWN = "#26c281"
FLAT = "#8fa3bf"


def _esc(value: Any) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def _fnum(value: Any, default: float = 0.0) -> float:
    try:
        text = str(value).replace(",", "").strip()
        if not text or text in {"-", "--", "—"}:
            return default
        return float(text)
    except (TypeError, ValueError):
        return default


def _direction(value: float) -> str:
    if value > 0:
        return "up"
    if value < 0:
        return "down"
    return "flat"


def _fmt_pct(value: float) -> str:
    return f"{value:+.2f}%"


def _fmt_num(value: float, digits: int = 2) -> str:
    if value is None:
        return "—"
    return f"{value:,.{digits}f}"


def _sparkline(closes: Sequence[float], width: int = 150, height: int = 38) -> str:
    values = [float(v) for v in closes if v is not None]
    if len(values) < 2:
        return '<span class="muted">—</span>'
    low, high = min(values), max(values)
    span = high - low
    if span <= 0:
        span = max(abs(high) * 0.01, 1e-6)
    points: List[str] = []
    count = len(values)
    for index, value in enumerate(values):
        x = 1.5 + index * (width - 3) / (count - 1)
        y = (height - 2) - ((value - low) / span) * (height - 5)
        points.append(f"{x:.1f},{y:.1f}")
    color = UP if values[-1] >= values[0] else DOWN
    last_x = 1.5 + (count - 1) * (width - 3) / (count - 1)
    last_y = (height - 2) - ((values[-1] - low) / span) * (height - 5)
    return (
        f'<svg class="spark" viewBox="0 0 {width} {height}" preserveAspectRatio="none" '
        f'role="img" aria-label="90日走势">'
        f'<polyline points="{" ".join(points)}" fill="none" stroke="{color}" '
        f'stroke-width="1.6" stroke-linejoin="round" stroke-linecap="round"/>'
        f'<circle cx="{last_x:.1f}" cy="{last_y:.1f}" r="2.1" fill="{color}"/>'
        f"</svg>"
    )


def _bar(label: str, value: int, max_value: int) -> str:
    width = 0 if max_value <= 0 else max(3.0, value / max_value * 100)
    return (
        f'<div class="heat-row"><span class="heat-label">{_esc(label)}</span>'
        f'<span class="heat-track"><span class="heat-fill" style="width:{width:.1f}%"></span></span>'
        f'<span class="heat-value">{value}</span></div>'
    )


def _quote_row(quote: Dict[str, Any]) -> str:
    change = _fnum(quote.get("change_pct"))
    cls = _direction(change)
    turnover = quote.get("turnover")
    turnover_text = f"{turnover:.2f}%" if isinstance(turnover, (int, float)) else "—"
    return (
        f"<tr><td class='name'>{_esc(quote.get('name'))}</td>"
        f"<td class='mono'>{_esc(quote.get('code'))}</td>"
        f"<td class='num'>{_fmt_num(_fnum(quote.get('price')))}</td>"
        f"<td class='num {cls}'>{_fmt_pct(change)}</td>"
        f"<td class='num muted'>{turnover_text}</td></tr>"
    )


def _stock_row(item: Dict[str, Any], klines: Dict[str, List[Dict[str, Any]]]) -> str:
    quote = item.get("quote") or {}
    code = item["code"]
    change = _fnum(quote.get("change_pct"))
    cls = _direction(change)
    closes = [point.get("close") for point in klines.get(code, [])]
    spark = _sparkline([c for c in closes if c is not None])
    range_text = "—"
    if len(closes) >= 2 and closes[0]:
        range_pct = (closes[-1] - closes[0]) / closes[0] * 100
        range_text = f"{range_pct:+.1f}%"
        range_cls = _direction(range_pct)
    else:
        range_cls = "flat"
    price = _fmt_num(_fnum(quote.get("price"))) if quote else "—"
    return (
        f"<tr><td class='name'>{_esc(item['name'])}<span class='tag'>{_esc(item['segment'])}</span></td>"
        f"<td class='mono'>{_esc(code)}</td>"
        f"<td class='num'>{price}</td>"
        f"<td class='num {cls}'>{_fmt_pct(change) if quote else '—'}</td>"
        f"<td class='num {range_cls}'>{range_text}</td>"
        f"<td class='spark-cell'>{spark}</td></tr>"
    )


def _spot_table(items: List[Dict[str, Any]], category: str) -> str:
    rows = [item for item in items if item.get("category") == category]
    if not rows:
        return f'<div class="empty">暂无 {_esc(category)} 现货数据</div>'
    body = []
    for item in rows:
        change = _fnum(item.get("change_pct"))
        cls = _direction(change)
        body.append(
            f"<tr><td class='name'>{_esc(item.get('item'))}</td>"
            f"<td class='num'>{_fmt_num(_fnum(item.get('high')))}</td>"
            f"<td class='num'>{_fmt_num(_fnum(item.get('low')))}</td>"
            f"<td class='num strong'>{_fmt_num(_fnum(item.get('avg')), 3)}</td>"
            f"<td class='num {cls}'>{_fmt_pct(change)}</td></tr>"
        )
    return (
        "<table class='grid'><thead><tr><th>品种</th><th class='num'>High</th>"
        "<th class='num'>Low</th><th class='num'>均价</th><th class='num'>涨跌</th></tr></thead>"
        f"<tbody>{''.join(body)}</tbody></table>"
    )


def _forecast_rows(forecasts: List[Dict[str, Any]]) -> str:
    if not forecasts:
        return "<tr><td colspan='6' class='empty'>暂无业绩预告数据</td></tr>"
    rows = []
    for item in forecasts:
        lower = _fnum(item.get("ratio_lower"))
        upper = _fnum(item.get("ratio_upper"))
        ratio_text = (
            f"{lower:+.1f}%" if abs(upper - lower) < 0.001 else f"{lower:+.1f}% ~ {upper:+.1f}%"
        )
        cls = _direction(lower)
        rows.append(
            f"<tr><td class='name'>{_esc(item.get('name'))}"
            f"<span class='tag predict'>预测</span></td>"
            f"<td class='mono'>{_esc(item.get('code'))}</td>"
            f"<td class='mono'>{_esc(item.get('report_date'))}</td>"
            f"<td>{_esc(item.get('metric'))}</td>"
            f"<td><span class='badge'>{_esc(item.get('state'))}</span></td>"
            f"<td class='num {cls}'>{ratio_text}</td></tr>"
        )
    return "".join(rows)


def _news_rows(news: List[Dict[str, Any]], limit: int = 40) -> str:
    if not news:
        return "<li class='empty'>暂无快讯</li>"
    rows = []
    for item in news[:limit]:
        title = _esc(item.get("title"))
        url = _esc(item.get("url") or "#")
        source_cls = "em" if item.get("source") == "东财" else "sina"
        rows.append(
            f"<li class='news-item'><span class='news-source {source_cls}'>"
            f"{_esc(item.get('source'))}</span>"
            f"<a href='{url}' target='_blank' rel='noopener'>{title}</a>"
            f"<span class='news-time'>{_esc(str(item.get('time',''))[5:16])}</span></li>"
        )
    return "".join(rows)


def _status_chips(sources: Dict[str, Dict[str, Any]]) -> str:
    chips = []
    for key, meta in sources.items():
        ok = meta.get("ok")
        error = meta.get("error") or ""
        cls = "ok" if ok else "fail"
        state = "正常" if ok else "失败"
        detail = "" if ok else f" · {_esc(str(error)[:80])}"
        chips.append(
            f"<span class='chip {cls}' title='{_esc(str(error))}'>{_esc(meta.get('label', key))}"
            f"<b>{state}</b>{detail}</span>"
        )
    return "".join(chips)


def render_site(payload: Dict[str, Any], out_dir: str) -> str:
    generated_at = payload.get("generated_at", "")
    sources = payload.get("sources", {})
    wsts = payload.get("wsts") or {}
    trendforce = payload.get("trendforce") or {}
    forecast_list = payload.get("forecasts") or []
    indices = payload.get("indices") or []
    stocks = payload.get("stocks") or []
    us_quotes = payload.get("us") or []
    klines = payload.get("klines") or {}
    news = payload.get("news") or []
    sector = payload.get("sector")
    stock_items = payload.get("stock_items") or []

    changes = [_fnum(q.get("change_pct")) for q in stocks if q]
    avg_change = sum(changes) / len(changes) if changes else 0.0
    up_count = sum(1 for value in changes if value > 0)
    down_count = sum(1 for value in changes if value < 0)
    flat_count = len(changes) - up_count - down_count

    keywords = [
        "半导体", "芯片", "存储", "HBM", "算力", "AI", "晶圆", "光刻",
        "先进封装", "国产替代", "涨价", "英伟达", "台积电",
    ]
    heat = []
    for keyword in keywords:
        count = sum(1 for item in news if keyword.lower() in str(item.get("title", "")).lower())
        if count:
            heat.append((keyword, count))
    heat.sort(key=lambda pair: pair[1], reverse=True)
    max_heat = max((count for _, count in heat), default=1)

    kpi_cards = [
        ("WSTS 2026 全球市场", wsts.get("market_2026", "—"), f"同比 {wsts.get('growth_2026', '—')}", "accent"),
        ("WSTS 2027 预测", wsts.get("market_2027", "—"), "秋季预测继续上修", "accent"),
        ("2026 Memory", wsts.get("memory_size", "—"), f"同比 {wsts.get('memory_growth', '—')}", "up"),
        ("2026 Logic", wsts.get("logic_size", "—"), f"同比 {wsts.get('logic_growth', '—')}", "up"),
        ("半导体成分股均涨", _fmt_pct(avg_change), f"涨 {up_count} / 跌 {down_count} / 平 {flat_count}", _direction(avg_change)),
    ]
    kpi_html = "".join(
        f"<div class='kpi'><div class='kpi-label'>{_esc(label)}</div>"
        f"<div class='kpi-value {cls}'>{_esc(value)}</div>"
        f"<div class='kpi-note'>{_esc(note)}</div></div>"
        for label, value, note, cls in kpi_cards
    )

    index_rows = "".join(_quote_row(q) for q in indices + us_quotes)
    stock_rows = "".join(_stock_row(item, klines) for item in stock_items)

    if sector:
        provider = sector.get("provider") or "东方财富"
        sector_note = f"{provider}「{sector.get('name')}」：{_fmt_pct(_fnum(sector.get('change_pct')))}"
        if sector.get("note"):
            sector_note += "（东财接口不可用，已自动切换）"
    else:
        sector_note = "板块数据不可用，以下为腾讯行情半导体成分股合成视角"

    gainers = sorted(
        [item for item in stock_items if item.get("quote")],
        key=lambda item: _fnum((item.get("quote") or {}).get("change_pct")),
        reverse=True,
    )
    top_gainers = "、".join(
        f"{item['name']} {_fmt_pct(_fnum(item['quote'].get('change_pct')))}" for item in gainers[:3]
    ) or "—"
    top_losers = "、".join(
        f"{item['name']} {_fmt_pct(_fnum(item['quote'].get('change_pct')))}" for item in gainers[-3:][::-1]
    ) or "—"

    drm_update = trendforce.get("updates", {}).get("DRAM", "") if trendforce else ""
    nand_update = trendforce.get("updates", {}).get("NAND", "") if trendforce else ""

    failed_sources = payload.get("failed_sources") or []
    partial_notes = payload.get("partial_notes") or []
    failure_html = ""
    if failed_sources or partial_notes:
        items = "".join(f"<li>{_esc(item)}</li>" for item in failed_sources + partial_notes)
        failure_html = (
            "<div class='notice warn'><b>本次失败/降级的数据源</b>"
            f"<ul>{items}</ul></div>"
        )

    css = """
:root{
  --bg:#080e1a;--panel:#0f1a2d;--panel2:#12203a;--border:#1e3050;--text:#e8eef8;
  --muted:#8aa0c0;--accent:#4cc9f0;--up:#ff5a5f;--down:#26c281;--warn:#f5a623;
}
*{box-sizing:border-box}
body{margin:0;background:radial-gradient(1200px 600px at 10% -10%,#13294b 0%,transparent 60%),
radial-gradient(900px 500px at 110% 0%,#0d3b4a 0%,transparent 55%),var(--bg);
color:var(--text);font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
line-height:1.55;min-height:100vh}
a{color:inherit;text-decoration:none}
.wrap{max-width:1280px;margin:0 auto;padding:28px 22px 60px}
header.hero{display:flex;flex-wrap:wrap;gap:14px;align-items:flex-end;justify-content:space-between;margin-bottom:18px}
.brand{display:flex;align-items:center;gap:14px}
.logo{width:44px;height:44px;border-radius:12px;background:linear-gradient(135deg,#4cc9f0,#3a6ff7 60%,#7b2ff7);
display:flex;align-items:center;justify-content:center;font-weight:800;font-size:20px;color:#04101f;
box-shadow:0 8px 24px rgba(76,201,240,.28)}
h1{font-size:26px;margin:0;letter-spacing:.5px}
.sub{color:var(--muted);font-size:13px;margin-top:2px}
.stamp{font-size:12px;color:var(--muted);text-align:right}
.chips{display:flex;flex-wrap:wrap;gap:8px;margin:14px 0 22px}
.chip{font-size:12px;padding:5px 10px;border-radius:999px;border:1px solid var(--border);background:var(--panel);
color:var(--muted);display:inline-flex;gap:6px;align-items:center}
.chip b{font-weight:600}
.chip.ok b{color:var(--down)}
.chip.fail{border-color:#5a2a2a;background:#241317}
.chip.fail b{color:var(--up)}
.kpis{display:grid;grid-template-columns:repeat(5,1fr);gap:14px;margin-bottom:22px}
.kpi{background:linear-gradient(180deg,var(--panel2),var(--panel));border:1px solid var(--border);
border-radius:16px;padding:16px 18px;position:relative;overflow:hidden}
.kpi:after{content:"";position:absolute;inset:0 auto 0 0;width:3px;background:linear-gradient(180deg,#4cc9f0,#7b2ff7)}
.kpi-label{font-size:12px;color:var(--muted);letter-spacing:.4px}
.kpi-value{font-size:26px;font-weight:700;margin:6px 0 4px}
.kpi-note{font-size:12px;color:var(--muted)}
.kpi-value.accent{color:var(--accent)}.kpi-value.up{color:var(--up)}.kpi-value.down{color:var(--down)}
.grid-2{display:grid;grid-template-columns:1.35fr .65fr;gap:16px;margin-bottom:22px}
.card{background:linear-gradient(180deg,rgba(18,32,58,.9),rgba(15,26,45,.92));border:1px solid var(--border);
border-radius:16px;padding:18px 20px;margin-bottom:18px}
.card h2{font-size:15px;margin:0 0 12px;letter-spacing:.4px;display:flex;align-items:center;gap:8px}
.card h2:before{content:"";width:6px;height:6px;border-radius:50%;background:var(--accent);box-shadow:0 0 10px var(--accent)}
.narrative{color:#c8d6ea;font-size:13.5px}
.narrative b{color:#fff}
.notice{border-radius:12px;padding:12px 14px;font-size:13px;margin-bottom:18px;border:1px solid #5c4520;
background:#201a0e;color:#f0d49a}
.notice ul{margin:8px 0 0;padding-left:18px}
table.grid{width:100%;border-collapse:collapse;font-size:13px}
table.grid th{color:var(--muted);font-weight:500;text-align:left;padding:8px 10px;border-bottom:1px solid var(--border);font-size:12px}
table.grid td{padding:9px 10px;border-bottom:1px solid rgba(30,48,80,.55);vertical-align:middle}
table.grid tr:last-child td{border-bottom:none}
table.grid tbody tr:hover{background:rgba(76,201,240,.05)}
.num{text-align:right;font-variant-numeric:tabular-nums}
.mono{font-family:"SF Mono",ui-monospace,Menlo,Consolas,monospace;color:var(--muted);font-size:12px}
.name{font-weight:600}
.strong{font-weight:700}
.up{color:var(--up)}.down{color:var(--down)}.flat{color:var(--muted)}.muted{color:var(--muted)}
.tag{font-size:10.5px;color:var(--muted);border:1px solid var(--border);border-radius:6px;padding:1px 6px;margin-left:8px;font-weight:400}
.tag.predict{color:#f5a623;border-color:#5c4520;background:#201a0e}
.badge{font-size:11px;padding:2px 7px;border-radius:6px;background:#132b45;color:#9fd7ff;border:1px solid #21466b}
.spark{width:150px;height:38px;display:block}
.spark-cell{width:160px}
.tables-2{display:grid;grid-template-columns:1fr 1fr;gap:18px}
.subhead{font-size:12px;color:var(--muted);margin:2px 0 10px}
.heat{display:grid;gap:8px;margin-bottom:18px}
.heat-row{display:grid;grid-template-columns:88px 1fr 38px;align-items:center;gap:10px;font-size:12.5px}
.heat-label{color:#b9c8de}
.heat-track{height:8px;background:#0b1628;border-radius:99px;overflow:hidden;border:1px solid #16253d}
.heat-fill{display:block;height:100%;border-radius:99px;background:linear-gradient(90deg,#2b6cb0,#4cc9f0)}
.heat-value{text-align:right;color:var(--muted)}
.news{list-style:none;margin:0;padding:0;max-height:480px;overflow:auto}
.news-item{display:flex;gap:10px;padding:10px 4px;border-bottom:1px solid rgba(30,48,80,.5);font-size:13px;align-items:flex-start}
.news-item a{flex:1;color:#d7e3f5}
.news-item a:hover{color:var(--accent)}
.news-source{font-size:10.5px;padding:1px 7px;border-radius:5px;white-space:nowrap;margin-top:1px}
.news-source.sina{background:#2a1530;color:#e9a6ff;border:1px solid #4d2457}
.news-source.em{background:#102a3a;color:#70d7ff;border:1px solid #1d4a63}
.news-time{font-size:11px;color:var(--muted);white-space:nowrap;font-variant-numeric:tabular-nums}
.empty{color:var(--muted);font-size:13px;padding:14px 4px}
footer{margin-top:28px;color:#6f86a6;font-size:12px;border-top:1px solid var(--border);padding-top:16px}
@media(max-width:980px){.kpis{grid-template-columns:repeat(2,1fr)}.grid-2{grid-template-columns:1fr}
.tables-2{grid-template-columns:1fr}}
@media(max-width:560px){.kpis{grid-template-columns:1fr}.wrap{padding:20px 14px 40px}}
"""

    html_doc = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>半导体产业情报看板</title>
<style>{css}</style>
</head>
<body>
<div class="wrap">
  <header class="hero">
    <div class="brand">
      <div class="logo">S</div>
      <div>
        <h1>半导体产业情报看板</h1>
        <div class="sub">WSTS · TrendForce 现货 · 东财业绩预告 · 腾讯行情与 90 日 K 线 · 新浪/东财快讯</div>
      </div>
    </div>
    <div class="stamp">数据更新时间<br><b>{_esc(generated_at)}</b></div>
  </header>

  <div class="chips">{_status_chips(sources)}</div>

  <section class="kpis">{kpi_html}</section>

  {failure_html}

  <section class="grid-2">
    <div class="card">
      <h2>WSTS 最新展望</h2>
      <div class="narrative">{_esc(wsts.get('summary') or '暂无 WSTS 数据')}</div>
      <div class="subhead" style="margin-top:10px">来源：WSTS 官方新闻稿 · {_esc(wsts.get('title',''))}</div>
    </div>
    <div class="card">
      <h2>半导体板块与成分股</h2>
      <div class="subhead">{_esc(sector_note)}</div>
      <div class="narrative">
        <b>成分股平均涨跌：</b><span class="{_direction(avg_change)}">{_fmt_pct(avg_change)}</span><br>
        <b>上涨 / 下跌：</b>{up_count} / {down_count}<br>
        <b>领涨：</b>{_esc(top_gainers)}<br>
        <b>领跌：</b>{_esc(top_losers)}
      </div>
    </div>
  </section>

  <section class="card">
    <h2>指数与海外同业（腾讯行情）</h2>
    <table class="grid">
      <thead><tr><th>名称</th><th>代码</th><th class="num">现价</th><th class="num">涨跌幅</th><th class="num">换手率</th></tr></thead>
      <tbody>{index_rows or "<tr><td colspan='5' class='empty'>暂无行情数据</td></tr>"}</tbody>
    </table>
  </section>

  <section class="card">
    <h2>半导体观察池 · 行情与 90 日走势</h2>
    <table class="grid">
      <thead><tr><th>名称 / 环节</th><th>代码</th><th class="num">现价</th><th class="num">今日涨跌</th><th class="num">90日区间</th><th>走势</th></tr></thead>
      <tbody>{stock_rows or "<tr><td colspan='6' class='empty'>暂无行情数据</td></tr>"}</tbody>
    </table>
  </section>

  <section class="card">
    <h2>TrendForce 现货价格</h2>
    <div class="subhead">DRAM 更新：{_esc(drm_update or '—')}　|　NAND 更新：{_esc(nand_update or '—')}</div>
    <div class="tables-2">
      <div>
        <div class="subhead">DRAM Spot Price</div>
        {_spot_table(trendforce.get('items', []), 'DRAM')}
      </div>
      <div>
        <div class="subhead">NAND Flash Spot Price</div>
        {_spot_table(trendforce.get('items', []), 'NAND')}
      </div>
    </div>
  </section>

  <section class="card">
    <h2>东财业绩预告（预测值，非已披露财报）</h2>
    <table class="grid">
      <thead><tr><th>名称</th><th>代码</th><th>报告期</th><th>指标</th><th>类型</th><th class="num">同比变动</th></tr></thead>
      <tbody>{_forecast_rows(forecast_list)}</tbody>
    </table>
  </section>

  <section class="card">
    <h2>产业快讯热度</h2>
    <div class="heat">{''.join(_bar(label, count, max_heat) for label, count in heat) or '<div class="empty">暂无快讯</div>'}</div>
    <h2 style="margin-top:6px">最新快讯（新浪 / 东财）</h2>
    <ul class="news">{_news_rows(news)}</ul>
  </section>

  <footer>
    本看板由公开接口自动采集生成，仅用于产业研究与技术演示，不构成任何投资建议。行情与预测数据版权归原提供方所有。
    <br>WSTS 为官方统计/预测口径；TrendForce 为现货报价；业绩预告为东方财富“预测”口径，最终以公司公告为准。
  </footer>
</div>
</body>
</html>
"""

    os.makedirs(out_dir, exist_ok=True)
    index_path = os.path.join(out_dir, "index.html")
    with open(index_path, "w", encoding="utf-8") as handle:
        handle.write(html_doc)
    return index_path
