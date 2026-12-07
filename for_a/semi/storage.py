"""看板数据持久化：快照、K 线历史与快讯去重。"""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime
from typing import Any, Dict, List, Tuple

SCHEMA = """
CREATE TABLE IF NOT EXISTS snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    ok_sources TEXT NOT NULL,
    failed_sources TEXT NOT NULL,
    payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS quote_history (
    code TEXT NOT NULL,
    date TEXT NOT NULL,
    close REAL NOT NULL,
    volume REAL,
    PRIMARY KEY (code, date)
);
CREATE TABLE IF NOT EXISTS news_items (
    id TEXT PRIMARY KEY,
    source TEXT,
    title TEXT,
    url TEXT,
    published_at TEXT,
    first_seen TEXT
);
"""


def _ensure_parent(db_path: str) -> None:
    parent = os.path.dirname(os.path.abspath(db_path))
    if parent:
        os.makedirs(parent, exist_ok=True)


def save_snapshot(
    db_path: str,
    payload: Dict[str, Any],
    ok_sources: List[str],
    failed_sources: List[str],
) -> Dict[str, int]:
    """写入一次抓取快照，并更新 K 线历史与快讯去重表。"""
    _ensure_parent(db_path)
    created_at = payload.get("generated_at") or datetime.now().isoformat(timespec="seconds")
    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(SCHEMA)
        conn.execute(
            "INSERT INTO snapshots (created_at, ok_sources, failed_sources, payload) VALUES (?, ?, ?, ?)",
            (
                created_at,
                json.dumps(ok_sources, ensure_ascii=False),
                json.dumps(failed_sources, ensure_ascii=False),
                json.dumps(payload, ensure_ascii=False),
            ),
        )

        history_rows: List[Tuple[str, str, float, float]] = []
        for code, points in (payload.get("klines") or {}).items():
            for point in points:
                history_rows.append(
                    (
                        code,
                        str(point.get("date", "")),
                        float(point.get("close") or 0.0),
                        float(point.get("volume") or 0.0),
                    )
                )
        if history_rows:
            conn.executemany(
                "INSERT OR REPLACE INTO quote_history (code, date, close, volume) VALUES (?, ?, ?, ?)",
                history_rows,
            )

        news_rows: List[Tuple[str, str, str, str, str, str]] = []
        for item in payload.get("news") or []:
            news_rows.append(
                (
                    str(item.get("id", "")),
                    str(item.get("source", "")),
                    str(item.get("title", "")),
                    str(item.get("url", "")),
                    str(item.get("time", "")),
                    created_at,
                )
            )
        if news_rows:
            conn.executemany(
                "INSERT OR IGNORE INTO news_items (id, source, title, url, published_at, first_seen) VALUES (?, ?, ?, ?, ?, ?)",
                news_rows,
            )

        conn.commit()
        return {
            "quote_history": len(history_rows),
            "news_items": len(news_rows),
        }
    finally:
        conn.close()


def latest_snapshot_at(db_path: str) -> str:
    """返回上一次快照时间（无则空串），用于展示更新间隔。"""
    if not os.path.exists(db_path):
        return ""
    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(SCHEMA)
        row = conn.execute("SELECT created_at FROM snapshots ORDER BY id DESC LIMIT 1").fetchone()
        return row[0] if row else ""
    finally:
        conn.close()
