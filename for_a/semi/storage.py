"""半导体模块 SQLite 持久化。

10 张表：产业链环节、指标、公司、公司-指标映射、观测值、现货价格、
产业新闻、源健康状态、日报、采集批次。
"""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime
from typing import Any, Dict, List, Optional

from .models import News, Observation, Price, Report, SourceStatus


class SemiStorage:
    """半导体模块存储层。"""

    def __init__(self, path: str = "for_a.db", check_same_thread: bool = True) -> None:
        self.path = path
        if path != ":memory:":
            directory = os.path.dirname(os.path.abspath(path))
            if directory:
                os.makedirs(directory, exist_ok=True)
        self.conn = sqlite3.connect(path, check_same_thread=check_same_thread)
        self.conn.row_factory = sqlite3.Row
        # 允许采集线程与 Web 读线程并发：WAL + 忙等待，避免 database is locked
        if path != ":memory:":
            self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA busy_timeout=5000")
        self._init_schema()

    def _init_schema(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS semi_segments (
                code        TEXT PRIMARY KEY,
                name        TEXT NOT NULL,
                category    TEXT NOT NULL,
                parent      TEXT,
                description TEXT
            );
            CREATE TABLE IF NOT EXISTS semi_indicators (
                code         TEXT PRIMARY KEY,
                name         TEXT NOT NULL,
                unit         TEXT,
                tier         TEXT NOT NULL,
                segment_code TEXT,
                source       TEXT,
                description  TEXT,
                period_type  TEXT
            );
            CREATE TABLE IF NOT EXISTS semi_companies (
                code          TEXT PRIMARY KEY,
                name           TEXT NOT NULL,
                market         TEXT,
                segment_codes  TEXT
            );
            CREATE TABLE IF NOT EXISTS semi_company_indicators (
                company_code   TEXT NOT NULL,
                indicator_code TEXT NOT NULL,
                linkage        TEXT NOT NULL,
                sensitivity    REAL,
                rationale      TEXT,
                PRIMARY KEY (company_code, indicator_code)
            );
            CREATE TABLE IF NOT EXISTS semi_observations (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                indicator_code  TEXT NOT NULL,
                period          TEXT NOT NULL,
                period_type     TEXT NOT NULL,
                value           REAL,
                unit            TEXT,
                source          TEXT,
                source_url      TEXT,
                tier            TEXT,
                collected_at    TEXT,
                note            TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_obs_indicator
                ON semi_observations (indicator_code, period DESC);
            CREATE TABLE IF NOT EXISTS semi_prices (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                variety     TEXT NOT NULL,
                price       REAL,
                unit        TEXT,
                change_pct  REAL,
                source      TEXT,
                quoted_at   TEXT,
                note        TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_prices_variety
                ON semi_prices (variety, quoted_at DESC);
            CREATE TABLE IF NOT EXISTS semi_news (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                title         TEXT NOT NULL,
                url           TEXT,
                source        TEXT,
                published_at  TEXT,
                tags          TEXT,
                segment_codes TEXT,
                summary       TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_news_published
                ON semi_news (published_at DESC);
            CREATE TABLE IF NOT EXISTS semi_source_status (
                source     TEXT PRIMARY KEY,
                ok         INTEGER NOT NULL,
                detail     TEXT,
                checked_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS semi_reports (
                date        TEXT PRIMARY KEY,
                title       TEXT NOT NULL,
                markdown    TEXT NOT NULL,
                created_at  TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS semi_runs (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                source     TEXT NOT NULL,
                started_at TEXT NOT NULL,
                ended_at   TEXT,
                ok         INTEGER,
                detail     TEXT
            );
            """
        )
        self.conn.commit()

    # ---- 产业链环节 ----

    def segments(self) -> List[Dict[str, Any]]:
        rows = self.conn.execute("SELECT * FROM semi_segments ORDER BY category, code").fetchall()
        return [dict(r) for r in rows]

    def segment_tree(self) -> List[Dict[str, Any]]:
        """返回按 category 分组的嵌套树。"""
        rows = self.conn.execute(
            "SELECT * FROM semi_segments ORDER BY category, code"
        ).fetchall()
        tree: Dict[str, Dict[str, Any]] = {}
        for row in rows:
            cat = row["category"]
            if cat not in tree:
                tree[cat] = {"code": cat.lower(), "name": cat, "children": []}
            tree[cat]["children"].append(dict(row))
        return list(tree.values())

    # ---- 指标 ----

    def indicators(self) -> List[Dict[str, Any]]:
        rows = self.conn.execute("SELECT * FROM semi_indicators ORDER BY tier, code").fetchall()
        return [dict(r) for r in rows]

    def indicator(self, code: str) -> Optional[Dict[str, Any]]:
        row = self.conn.execute(
            "SELECT * FROM semi_indicators WHERE code = ?", (code,)
        ).fetchone()
        return dict(row) if row else None

    # ---- 观测值 ----

    def observations(self, indicator_code: str, limit: int = 50) -> List[Dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM semi_observations WHERE indicator_code = ? "
            "ORDER BY period DESC LIMIT ?",
            (indicator_code, limit),
        ).fetchall()
        return [dict(r) for r in rows]

    def latest_observations(self) -> List[Dict[str, Any]]:
        """每个指标最新一条观测值。"""
        rows = self.conn.execute(
            "SELECT o.* FROM semi_observations o "
            "INNER JOIN (SELECT indicator_code, MAX(period) AS max_period "
            "  FROM semi_observations GROUP BY indicator_code) m "
            "ON o.indicator_code = m.indicator_code AND o.period = m.max_period "
            "ORDER BY o.tier, o.indicator_code"
        ).fetchall()
        return [dict(r) for r in rows]

    def observation_coverage(self) -> List[Dict[str, Any]]:
        """每个指标的覆盖情况（最新周期、观测条数、tier）。"""
        rows = self.conn.execute(
            "SELECT i.code, i.name, i.tier, i.unit, i.segment_code, "
            "  COUNT(o.id) AS count, MAX(o.period) AS latest_period "
            "FROM semi_indicators i "
            "LEFT JOIN semi_observations o ON o.indicator_code = i.code "
            "GROUP BY i.code ORDER BY i.tier, i.code"
        ).fetchall()
        return [dict(r) for r in rows]

    def save_observations(self, observations: List[Observation]) -> int:
        count = 0
        for obs in observations:
            # 同一 (指标, 周期, 实际/预测) 只保留最新一次采集，避免重复刷新产生重复点
            self.conn.execute(
                "DELETE FROM semi_observations "
                "WHERE indicator_code = ? AND period = ? AND period_type = ?",
                (obs.indicator_code, obs.period, obs.period_type),
            )
            self.conn.execute(
                "INSERT INTO semi_observations "
                "(indicator_code, period, period_type, value, unit, source, "
                " source_url, tier, collected_at, note) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    obs.indicator_code, obs.period, obs.period_type,
                    obs.value, obs.unit, obs.source, obs.source_url,
                    obs.tier, obs.collected_at or datetime.now().isoformat(timespec="seconds"),
                    obs.note,
                ),
            )
            count += 1
        self.conn.commit()
        return count

    # ---- 现货价格 ----

    def prices(self, variety: Optional[str] = None, limit: int = 100) -> List[Dict[str, Any]]:
        if variety:
            rows = self.conn.execute(
                "SELECT * FROM semi_prices WHERE variety = ? ORDER BY quoted_at DESC LIMIT ?",
                (variety, limit),
            ).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT * FROM semi_prices ORDER BY quoted_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(r) for r in rows]

    def price_series(self, variety: str, limit: int = 50) -> List[Dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM semi_prices WHERE variety = ? ORDER BY quoted_at DESC LIMIT ?",
            (variety, limit),
        ).fetchall()
        return list(reversed([dict(r) for r in rows]))

    def save_prices(self, prices: List[Price]) -> int:
        count = 0
        for p in prices:
            self.conn.execute(
                "INSERT INTO semi_prices (variety, price, unit, change_pct, source, quoted_at, note) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    p.variety, p.price, p.unit, p.change_pct,
                    p.source, p.quoted_at or datetime.now().isoformat(timespec="seconds"),
                    p.note,
                ),
            )
            count += 1
        self.conn.commit()
        return count

    # ---- 公司 ----

    def companies(self) -> List[Dict[str, Any]]:
        rows = self.conn.execute("SELECT * FROM semi_companies ORDER BY market, code").fetchall()
        return [dict(r) for r in rows]

    def company(self, code: str) -> Optional[Dict[str, Any]]:
        row = self.conn.execute(
            "SELECT * FROM semi_companies WHERE code = ?", (code,)
        ).fetchone()
        if not row:
            return None
        d = dict(row)
        d["segment_codes"] = json.loads(d["segment_codes"]) if d["segment_codes"] else []
        return d

    def company_links(self, company_code: str) -> List[Dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT ci.*, ind.name AS indicator_name, ind.unit, ind.tier, ind.segment_code "
            "FROM semi_company_indicators ci "
            "LEFT JOIN semi_indicators ind ON ind.code = ci.indicator_code "
            "WHERE ci.company_code = ? ORDER BY ci.linkage, ci.indicator_code",
            (company_code,),
        ).fetchall()
        return [dict(r) for r in rows]

    def linkage_for_indicator(self, indicator_code: str) -> List[Dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT ci.*, comp.name AS company_name, comp.market "
            "FROM semi_company_indicators ci "
            "LEFT JOIN semi_companies comp ON comp.code = ci.company_code "
            "WHERE ci.indicator_code = ? ORDER BY ci.linkage, ci.sensitivity DESC",
            (indicator_code,),
        ).fetchall()
        return [dict(r) for r in rows]

    # ---- 产业新闻 ----

    def news(self, limit: int = 50, segment_code: Optional[str] = None) -> List[Dict[str, Any]]:
        if segment_code:
            rows = self.conn.execute(
                "SELECT * FROM semi_news WHERE segment_codes LIKE ? "
                "ORDER BY published_at DESC LIMIT ?",
                (f"%{segment_code}%", limit),
            ).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT * FROM semi_news ORDER BY published_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(r) for r in rows]

    def save_news(self, news: List[News]) -> int:
        count = 0
        for n in news:
            self.conn.execute(
                "INSERT INTO semi_news (title, url, source, published_at, tags, segment_codes, summary) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    n.title, n.url, n.source, n.published_at,
                    json.dumps(n.tags, ensure_ascii=False) if n.tags else "",
                    json.dumps(n.segment_codes, ensure_ascii=False) if n.segment_codes else "",
                    n.summary,
                ),
            )
            count += 1
        self.conn.commit()
        return count

    # ---- 源健康状态 ----

    def source_status(self) -> List[Dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM semi_source_status ORDER BY checked_at DESC"
        ).fetchall()
        return [dict(r) for r in rows]

    def save_source_status(self, status: SourceStatus) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO semi_source_status (source, ok, detail, checked_at) "
            "VALUES (?, ?, ?, ?)",
            (
                status.source, 1 if status.ok else 0, status.detail,
                status.checked_at or datetime.now().isoformat(timespec="seconds"),
            ),
        )
        self.conn.commit()

    # ---- 日报 ----

    def reports(self, limit: int = 10) -> List[Dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM semi_reports ORDER BY date DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(r) for r in rows]

    def report(self, date: str) -> Optional[Dict[str, Any]]:
        row = self.conn.execute(
            "SELECT * FROM semi_reports WHERE date = ?", (date,)
        ).fetchone()
        return dict(row) if row else None

    def save_report(self, report: Report) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO semi_reports (date, title, markdown, created_at) "
            "VALUES (?, ?, ?, ?)",
            (
                report.date, report.title, report.markdown,
                report.created_at or datetime.now().isoformat(timespec="seconds"),
            ),
        )
        self.conn.commit()

    # ---- 采集批次 ----

    def runs(self, limit: int = 10) -> List[Dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM semi_runs ORDER BY started_at DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(r) for r in rows]

    def start_run(self, source: str) -> int:
        cursor = self.conn.execute(
            "INSERT INTO semi_runs (source, started_at) VALUES (?, ?)",
            (source, datetime.now().isoformat(timespec="seconds")),
        )
        self.conn.commit()
        return cursor.lastrowid or 0

    def finish_run(self, run_id: int, ok: bool, detail: str = "") -> None:
        self.conn.execute(
            "UPDATE semi_runs SET ended_at = ?, ok = ?, detail = ? WHERE id = ?",
            (datetime.now().isoformat(timespec="seconds"), 1 if ok else 0, detail, run_id),
        )
        self.conn.commit()

    # ---- 生命周期 ----

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> "SemiStorage":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()
