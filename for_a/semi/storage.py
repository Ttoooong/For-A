"""半导体产业数据的 SQLite 持久化。

与 ``for_a.storage`` 并列而非混在一起：行情/公告的表是「一天能刷几百次」的高频快照，
产业观测值是「一天一条、按期唯一」的低频时序，写入语义完全不同。

三条硬规则：
* 观测值与现货价按 (指标, 期间) / (条目, 报价时间) 幂等写入，重跑不会产生重复行；
* 每条观测都带完整溯源（来源、层级、原始文本、抓取时间），没有溯源的观测不允许入库；
* 源健康状态独立成表，一个数据源失败只影响它自己那一行。
"""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from .models import (
    Company,
    CompanyIndicatorLink,
    Indicator,
    News,
    Observation,
    Price,
    Report,
    Segment,
    SourceStatus,
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS semi_segments (
    code        TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    level       INTEGER NOT NULL DEFAULT(1),
    parent_code TEXT,
    sort_order  INTEGER NOT NULL DEFAULT(0),
    description TEXT NOT NULL DEFAULT('')
);

CREATE TABLE IF NOT EXISTS semi_indicators (
    code        TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    segment_code TEXT NOT NULL,
    product     TEXT NOT NULL DEFAULT(''),
    unit        TEXT NOT NULL DEFAULT(''),
    value_type  TEXT NOT NULL DEFAULT('level'),
    tier        TEXT NOT NULL DEFAULT('proxy'),
    source_name TEXT NOT NULL DEFAULT(''),
    source_url  TEXT NOT NULL DEFAULT(''),
    freq        TEXT NOT NULL DEFAULT(''),
    enabled     INTEGER NOT NULL DEFAULT(1),
    notes       TEXT NOT NULL DEFAULT('')
);

CREATE TABLE IF NOT EXISTS semi_observations (
    indicator_code TEXT NOT NULL,
    period         TEXT NOT NULL,
    period_type    TEXT NOT NULL,
    value_num      REAL,
    value_text     TEXT NOT NULL DEFAULT(''),
    unit           TEXT NOT NULL DEFAULT(''),
    raw_text       TEXT NOT NULL DEFAULT(''),
    source_name    TEXT NOT NULL DEFAULT(''),
    source_url     TEXT NOT NULL DEFAULT(''),
    tier           TEXT NOT NULL DEFAULT('proxy'),
    confidence     REAL NOT NULL DEFAULT(1.0),
    flags          TEXT NOT NULL DEFAULT(''),
    retrieved_at   TEXT NOT NULL,
    PRIMARY KEY (indicator_code, period, period_type)
);
CREATE INDEX IF NOT EXISTS idx_semi_obs_period ON semi_observations(period);
CREATE INDEX IF NOT EXISTS idx_semi_obs_tier   ON semi_observations(tier);
CREATE INDEX IF NOT EXISTS idx_semi_obs_ind    ON semi_observations(indicator_code, period);

CREATE TABLE IF NOT EXISTS semi_prices (
    item        TEXT NOT NULL,
    category    TEXT NOT NULL,
    high        REAL,
    low         REAL,
    avg         REAL,
    change_pct  REAL,
    currency    TEXT NOT NULL DEFAULT('USD'),
    quote_time  TEXT NOT NULL,
    source_url  TEXT NOT NULL DEFAULT(''),
    retrieved_at TEXT NOT NULL,
    PRIMARY KEY (item, quote_time)
);
CREATE INDEX IF NOT EXISTS idx_semi_price_cat ON semi_prices(category, quote_time);

CREATE TABLE IF NOT EXISTS semi_companies (
    code        TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    market      TEXT NOT NULL DEFAULT('A'),
    segment_code TEXT NOT NULL DEFAULT(''),
    chain_role  TEXT NOT NULL DEFAULT(''),
    products    TEXT NOT NULL DEFAULT(''),
    competitors TEXT NOT NULL DEFAULT(''),
    board_codes TEXT NOT NULL DEFAULT(''),
    notes       TEXT NOT NULL DEFAULT('')
);

CREATE TABLE IF NOT EXISTS semi_company_indicators (
    company_code   TEXT NOT NULL,
    indicator_code TEXT NOT NULL,
    linkage        TEXT NOT NULL,
    sensitivity    REAL NOT NULL DEFAULT(0.5),
    rationale      TEXT NOT NULL DEFAULT(''),
    PRIMARY KEY (company_code, indicator_code)
);

CREATE TABLE IF NOT EXISTS semi_news (
    id           TEXT PRIMARY KEY,
    title        TEXT NOT NULL,
    body         TEXT NOT NULL DEFAULT(''),
    url          TEXT NOT NULL DEFAULT(''),
    published_at TEXT NOT NULL,
    source_name  TEXT NOT NULL DEFAULT(''),
    tier         TEXT NOT NULL DEFAULT('industry_press'),
    tags         TEXT NOT NULL DEFAULT(''),
    entities     TEXT NOT NULL DEFAULT(''),
    relevance    REAL NOT NULL DEFAULT(0.0)
);
CREATE INDEX IF NOT EXISTS idx_semi_news_pub ON semi_news(published_at);

CREATE TABLE IF NOT EXISTS semi_source_status (
    source_name          TEXT PRIMARY KEY,
    last_ok_at           TEXT,
    last_error           TEXT NOT NULL DEFAULT(''),
    consecutive_failures INTEGER NOT NULL DEFAULT(0),
    last_duration_ms     INTEGER NOT NULL DEFAULT(0),
    obs_count            INTEGER NOT NULL DEFAULT(0)
);

CREATE TABLE IF NOT EXISTS semi_reports (
    report_date  TEXT PRIMARY KEY,
    markdown     TEXT NOT NULL DEFAULT(''),
    sections_json TEXT NOT NULL DEFAULT('[]'),
    generated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS semi_collection_runs (
    run_id      TEXT PRIMARY KEY,
    started_at  TEXT NOT NULL,
    finished_at TEXT,
    status      TEXT NOT NULL DEFAULT('running'),
    summary_json TEXT NOT NULL DEFAULT('{}')
);
"""


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


class SemiStorage:
    """半导体产业数据的持久化层。"""

    def __init__(self, path: str = "for_a.db", check_same_thread: bool = True) -> None:
        self.path = path
        if path != ":memory:":
            directory = os.path.dirname(os.path.abspath(path))
            if directory:
                os.makedirs(directory, exist_ok=True)
        self.conn = sqlite3.connect(path, check_same_thread=check_same_thread)
        self.conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    # ---------- 产业链环节 ----------

    def save_segments(self, segments: Iterable[Segment]) -> None:
        self.conn.executemany(
            """
            INSERT OR REPLACE INTO semi_segments
                (code, name, level, parent_code, sort_order, description)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            [
                (s.code, s.name, s.level, s.parent_code, s.sort_order, s.description)
                for s in segments
            ],
        )
        self.conn.commit()

    def segments(self) -> List[sqlite3.Row]:
        return list(
            self.conn.execute(
                "SELECT * FROM semi_segments ORDER BY level, sort_order, code"
            )
        )

    def segment_tree(self) -> List[dict]:
        """返回嵌套的环节树。"""
        rows = self.segments()
        nodes: Dict[str, dict] = {}
        for row in rows:
            nodes[row["code"]] = {
                "code": row["code"],
                "name": row["name"],
                "level": row["level"],
                "parent_code": row["parent_code"],
                "description": row["description"],
                "children": [],
            }
        roots: List[dict] = []
        for row in rows:
            node = nodes[row["code"]]
            parent = nodes.get(row["parent_code"] or "")
            if parent is None:
                roots.append(node)
            else:
                parent["children"].append(node)
        return roots

    # ---------- 指标定义 ----------

    def save_indicators(self, indicators: Iterable[Indicator]) -> None:
        self.conn.executemany(
            """
            INSERT OR REPLACE INTO semi_indicators
                (code, name, segment_code, product, unit, value_type, tier,
                 source_name, source_url, freq, enabled, notes)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    i.code, i.name, i.segment_code, i.product, i.unit,
                    i.value_type, i.tier, i.source_name, i.source_url,
                    i.freq, int(i.enabled), i.notes,
                )
                for i in indicators
            ],
        )
        self.conn.commit()

    def indicators(self, enabled_only: bool = False) -> List[sqlite3.Row]:
        sql = "SELECT * FROM semi_indicators"
        if enabled_only:
            sql += " WHERE enabled = 1"
        sql += " ORDER BY segment_code, code"
        return list(self.conn.execute(sql))

    def indicator(self, code: str) -> Optional[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM semi_indicators WHERE code = ?", (code,)
        ).fetchone()

    # ---------- 观测值 ----------

    def save_observations(self, observations: Iterable[Observation]) -> int:
        rows = [
            (
                o.indicator_code, o.period, o.period_type, o.value_num,
                o.value_text, o.unit, o.raw_text, o.source_name, o.source_url,
                o.tier, o.confidence, o.flags,
                o.retrieved_at.isoformat(timespec="seconds") if o.retrieved_at else _now(),
            )
            for o in observations
        ]
        if not rows:
            return 0
        self.conn.executemany(
            """
            INSERT OR REPLACE INTO semi_observations
                (indicator_code, period, period_type, value_num, value_text,
                 unit, raw_text, source_name, source_url, tier, confidence,
                 flags, retrieved_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )
        self.conn.commit()
        return len(rows)

    def observations(
        self, indicator_code: str, period_type: Optional[str] = None
    ) -> List[sqlite3.Row]:
        sql = "SELECT * FROM semi_observations WHERE indicator_code = ?"
        params: List[object] = [indicator_code]
        if period_type:
            sql += " AND period_type = ?"
            params.append(period_type)
        sql += " ORDER BY period"
        return list(self.conn.execute(sql, params))

    def latest_observations(self) -> List[sqlite3.Row]:
        """每个指标的最新一条实际值。"""
        return list(
            self.conn.execute(
                """
                SELECT o.* FROM semi_observations o
                JOIN (
                    SELECT indicator_code, MAX(period) AS period
                    FROM semi_observations WHERE period_type = 'actual'
                    GROUP BY indicator_code
                ) m ON m.indicator_code = o.indicator_code
                   AND m.period = o.period
                WHERE o.period_type = 'actual'
                """
            )
        )

    def observation_coverage(self) -> Dict[str, dict]:
        """每个实际值指标的序列长度与覆盖区间，用于界面显示「有多少历史」。"""
        rows = self.conn.execute(
            """
            SELECT indicator_code, COUNT(*) AS n, MIN(period) AS first, MAX(period) AS last
            FROM semi_observations WHERE period_type = 'actual'
            GROUP BY indicator_code
            """
        )
        return {
            row["indicator_code"]: {
                "count": row["n"],
                "first": row["first"],
                "last": row["last"],
            }
            for row in rows
        }

    # ---------- 现货价 ----------

    def save_prices(self, prices: Iterable[Price]) -> int:
        rows = [
            (
                p.item, p.category, p.high, p.low, p.avg, p.change_pct,
                p.currency, p.quote_time, p.source_url,
                p.retrieved_at.isoformat(timespec="seconds") if p.retrieved_at else _now(),
            )
            for p in prices
        ]
        if not rows:
            return 0
        self.conn.executemany(
            """
            INSERT OR REPLACE INTO semi_prices
                (item, category, high, low, avg, change_pct, currency,
                 quote_time, source_url, retrieved_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )
        self.conn.commit()
        return len(rows)

    def prices(self, category: Optional[str] = None) -> List[sqlite3.Row]:
        sql = "SELECT * FROM semi_prices"
        params: List[object] = []
        if category:
            sql += " WHERE category = ?"
            params.append(category)
        sql += " ORDER BY category, item, quote_time"
        return list(self.conn.execute(sql, params))

    def price_series(self, item: str) -> List[sqlite3.Row]:
        return list(
            self.conn.execute(
                "SELECT * FROM semi_prices WHERE item = ? ORDER BY quote_time", (item,)
            )
        )

    # ---------- 公司 ----------

    def save_companies(self, companies: Iterable[Company]) -> None:
        self.conn.executemany(
            """
            INSERT OR REPLACE INTO semi_companies
                (code, name, market, segment_code, chain_role, products,
                 competitors, board_codes, notes)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    c.code, c.name, c.market, c.segment_code, c.chain_role,
                    c.products, c.competitors, c.board_codes, c.notes,
                )
                for c in companies
            ],
        )
        self.conn.commit()

    def save_company_links(self, links: Iterable[CompanyIndicatorLink]) -> None:
        self.conn.executemany(
            """
            INSERT OR REPLACE INTO semi_company_indicators
                (company_code, indicator_code, linkage, sensitivity, rationale)
            VALUES (?, ?, ?, ?, ?)
            """,
            [
                (l.company_code, l.indicator_code, l.linkage, l.sensitivity, l.rationale)
                for l in links
            ],
        )
        self.conn.commit()

    def companies(self, segment_code: Optional[str] = None) -> List[sqlite3.Row]:
        sql = "SELECT * FROM semi_companies"
        params: List[object] = []
        if segment_code:
            sql += " WHERE segment_code = ?"
            params.append(segment_code)
        sql += " ORDER BY segment_code, code"
        return list(self.conn.execute(sql, params))

    def company(self, code: str) -> Optional[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM semi_companies WHERE code = ?", (code,)
        ).fetchone()

    def company_links(self, company_code: str) -> List[sqlite3.Row]:
        return list(
            self.conn.execute(
                """
                SELECT ci.*, i.name AS indicator_name, i.unit, i.tier,
                       i.source_url, i.source_name
                FROM semi_company_indicators ci
                JOIN semi_indicators i ON i.code = ci.indicator_code
                WHERE ci.company_code = ?
                ORDER BY ci.linkage, ci.sensitivity DESC
                """,
                (company_code,),
            )
        )

    def linkage_for_indicator(self, indicator_code: str) -> List[sqlite3.Row]:
        """某指标变动时，受益/受损/敞口的公司清单。"""
        return list(
            self.conn.execute(
                """
                SELECT ci.company_code, ci.indicator_code, ci.linkage,
                       ci.sensitivity, ci.rationale,
                       c.name, c.market, c.segment_code, c.chain_role
                FROM semi_company_indicators ci
                JOIN semi_companies c ON c.code = ci.company_code
                WHERE ci.indicator_code = ?
                ORDER BY ci.linkage, ci.sensitivity DESC
                """,
                (indicator_code,),
            )
        )

    def indicators_for_segment(self, segment_code: str) -> List[sqlite3.Row]:
        return list(
            self.conn.execute(
                """
                SELECT * FROM semi_indicators WHERE segment_code = ?
                ORDER BY tier, code
                """,
                (segment_code,),
            )
        )

    # ---------- 新闻 ----------

    def save_news(self, news: Iterable[News]) -> int:
        rows = [
            (
                n.id, n.title, n.body, n.url,
                n.published_at.isoformat(timespec="seconds") if n.published_at else _now(),
                n.source_name, n.tier, n.tags, n.entities, n.relevance,
            )
            for n in news
        ]
        if not rows:
            return 0
        self.conn.executemany(
            """
            INSERT OR REPLACE INTO semi_news
                (id, title, body, url, published_at, source_name, tier,
                 tags, entities, relevance)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )
        self.conn.commit()
        return len(rows)

    def news(
        self, limit: int = 50, tag: Optional[str] = None, since: Optional[str] = None
    ) -> List[sqlite3.Row]:
        sql = "SELECT * FROM semi_news WHERE 1 = 1"
        params: List[object] = []
        if tag:
            sql += " AND (tags LIKE ? OR entities LIKE ?)"
            params.extend([f"%{tag}%", f"%{tag}%"])
        if since:
            sql += " AND published_at >= ?"
            params.append(since)
        sql += " ORDER BY published_at DESC LIMIT ?"
        params.append(limit)
        return list(self.conn.execute(sql, params))

    # ---------- 源健康 ----------

    def save_source_status(self, status: SourceStatus) -> None:
        self.conn.execute(
            """
            INSERT OR REPLACE INTO semi_source_status
                (source_name, last_ok_at, last_error, consecutive_failures,
                 last_duration_ms, obs_count)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                status.source_name, status.last_ok_at, status.last_error,
                status.consecutive_failures, status.last_duration_ms,
                status.obs_count,
            ),
        )
        self.conn.commit()

    def source_status(self) -> List[sqlite3.Row]:
        return list(self.conn.execute("SELECT * FROM semi_source_status ORDER BY source_name"))

    def source_status_row(self, source_name: str) -> Optional[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM semi_source_status WHERE source_name = ?", (source_name,)
        ).fetchone()

    # ---------- 日报 ----------

    def save_report(self, report: Report) -> None:
        self.conn.execute(
            """
            INSERT OR REPLACE INTO semi_reports
                (report_date, markdown, sections_json, generated_at)
            VALUES (?, ?, ?, ?)
            """,
            (
                report.report_date,
                report.markdown,
                json.dumps(report.sections, ensure_ascii=False),
                report.generated_at.isoformat(timespec="seconds")
                if report.generated_at
                else _now(),
            ),
        )
        self.conn.commit()

    def reports(self, limit: int = 30) -> List[sqlite3.Row]:
        return list(
            self.conn.execute(
                "SELECT * FROM semi_reports ORDER BY report_date DESC LIMIT ?", (limit,)
            )
        )

    def report(self, report_date: str) -> Optional[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM semi_reports WHERE report_date = ?", (report_date,)
        ).fetchone()

    # ---------- 采集批次 ----------

    def start_run(self, run_id: str) -> None:
        self.conn.execute(
            """
            INSERT OR REPLACE INTO semi_collection_runs
                (run_id, started_at, status, summary_json)
            VALUES (?, ?, 'running', '{}')
            """,
            (run_id, _now()),
        )
        self.conn.commit()

    def finish_run(self, run_id: str, status: str, summary: dict) -> None:
        self.conn.execute(
            """
            UPDATE semi_collection_runs
            SET finished_at = ?, status = ?, summary_json = ?
            WHERE run_id = ?
            """,
            (run_now := _now(), status, json.dumps(summary, ensure_ascii=False), run_id),
        )
        self.conn.commit()

    def runs(self, limit: int = 20) -> List[sqlite3.Row]:
        return list(
            self.conn.execute(
                "SELECT * FROM semi_collection_runs ORDER BY started_at DESC LIMIT ?",
                (limit,),
            )
        )

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> "SemiStorage":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()


def latest_by_indicator(
    rows: Sequence[sqlite3.Row], key: str = "indicator_code"
) -> Dict[str, sqlite3.Row]:
    """从按指标分组的多行观测里挑出每组 period 最大的那条。"""
    best: Dict[str, sqlite3.Row] = {}
    for row in rows:
        code = row[key]
        current = best.get(code)
        if current is None or str(row["period"]) > str(current["period"]):
            best[code] = row
    return best
