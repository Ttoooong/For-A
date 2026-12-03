"""SQLite 持久化：告警去重、上次行情快照、已读公告。

去重是必需的：监控循环每 15 秒跑一次，没有去重就会把同一条异动重复推几十遍。
"""

from __future__ import annotations

import os
import sqlite3
import threading
from datetime import datetime, timedelta
from typing import Optional

from .models import Quote


class Storage:
    def __init__(self, path: str = "for_a.db") -> None:
        self.path = path
        if path != ":memory:":
            directory = os.path.dirname(os.path.abspath(path))
            if directory:
                os.makedirs(directory, exist_ok=True)
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        # 轮询线程与请求线程共用一个连接，写操作需要串行化
        self._lock = threading.Lock()
        self._init_schema()

    def _init_schema(self) -> None:
        self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS alerts (
                key        TEXT PRIMARY KEY,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS quotes (
                code       TEXT PRIMARY KEY,
                name       TEXT,
                price      REAL,
                volume     REAL,
                amount     REAL,
                change_pct REAL,
                quote_time TEXT,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS announcements (
                id          TEXT PRIMARY KEY,
                code        TEXT,
                title       TEXT,
                publish_time TEXT,
                created_at  TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS watchlist (
                code       TEXT PRIMARY KEY,
                name       TEXT,
                added_at   TEXT NOT NULL,
                sort_order INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS profiles (
                code        TEXT PRIMARY KEY,
                payload     TEXT NOT NULL,
                fetched_at  TEXT NOT NULL
            );
            """
        )
        self.conn.commit()

    # ---------- 告警去重 ----------

    def seen_alert(self, key: str) -> bool:
        row = self.conn.execute(
            "SELECT 1 FROM alerts WHERE key = ?", (key,)
        ).fetchone()
        return row is not None

    def mark_alert(self, key: str) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO alerts (key, created_at) VALUES (?, ?)",
            (key, datetime.now().isoformat(timespec="seconds")),
        )
        self.conn.commit()

    def prune_alerts(self, keep_days: int = 7) -> int:
        cutoff = (
            datetime.now() - timedelta(days=keep_days)
        ).isoformat(timespec="seconds")
        cursor = self.conn.execute("DELETE FROM alerts WHERE created_at < ?", (cutoff,))
        self.conn.commit()
        return cursor.rowcount

    # ---------- 行情快照 ----------

    def save_quote(self, quote: Quote) -> None:
        self.conn.execute(
            """
            INSERT OR REPLACE INTO quotes
                (code, name, price, volume, amount, change_pct, quote_time, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                quote.code,
                quote.name,
                quote.price,
                quote.volume,
                quote.amount,
                quote.change_pct,
                quote.quote_time.isoformat(timespec="seconds")
                if quote.quote_time
                else None,
                datetime.now().isoformat(timespec="seconds"),
            ),
        )
        self.conn.commit()

    def last_quote(self, code: str) -> Optional[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM quotes WHERE code = ?", (code,)
        ).fetchone()

    # ---------- 公告去重 ----------

    def seen_announcement(self, announcement_id: str) -> bool:
        row = self.conn.execute(
            "SELECT 1 FROM announcements WHERE id = ?", (announcement_id,)
        ).fetchone()
        return row is not None

    def mark_announcement(
        self, announcement_id: str, code: str, title: str, publish_time: str
    ) -> None:
        self.conn.execute(
            """
            INSERT OR REPLACE INTO announcements (id, code, title, publish_time, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                announcement_id,
                code,
                title,
                publish_time,
                datetime.now().isoformat(timespec="seconds"),
            ),
        )
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    # ---------- 自选股 ----------

    def watchlist(self) -> list:
        """按排序顺序返回自选股。"""
        return self.conn.execute(
            "SELECT * FROM watchlist ORDER BY sort_order, added_at"
        ).fetchall()

    def watchlist_codes(self) -> list:
        return [str(row["code"]) for row in self.watchlist()]

    def add_to_watchlist(self, code: str, name: str = "") -> bool:
        """加入自选。已存在则更新名称并返回 False。"""
        with self._lock:
            exists = self.conn.execute(
                "SELECT 1 FROM watchlist WHERE code = ?", (code,)
            ).fetchone()
            if exists:
                if name:
                    self.conn.execute(
                        "UPDATE watchlist SET name = ? WHERE code = ?", (name, code)
                    )
                    self.conn.commit()
                return False
            order = self.conn.execute(
                "SELECT COALESCE(MAX(sort_order), 0) + 1 FROM watchlist"
            ).fetchone()[0]
            self.conn.execute(
                "INSERT INTO watchlist (code, name, added_at, sort_order) "
                "VALUES (?, ?, ?, ?)",
                (code, name, datetime.now().isoformat(timespec="seconds"), order),
            )
            self.conn.commit()
            return True

    def remove_from_watchlist(self, code: str) -> bool:
        with self._lock:
            cursor = self.conn.execute(
                "DELETE FROM watchlist WHERE code = ?", (code,)
            )
            self.conn.commit()
            return cursor.rowcount > 0

    def in_watchlist(self, code: str) -> bool:
        with self._lock:
            row = self.conn.execute(
                "SELECT 1 FROM watchlist WHERE code = ?", (code,)
            ).fetchone()
            return row is not None

    # ---------- 基本面缓存 ----------

    def save_profile(self, code: str, payload: str) -> None:
        with self._lock:
            self.conn.execute(
                "INSERT OR REPLACE INTO profiles (code, payload, fetched_at) "
                "VALUES (?, ?, ?)",
                (code, payload, datetime.now().isoformat(timespec="seconds")),
            )
            self.conn.commit()

    def load_profile(
        self, code: str, max_age_seconds: float = 86400.0
    ) -> Optional[str]:
        """读取缓存的基本面 JSON。超过 ``max_age_seconds`` 视为过期返回 None。"""
        with self._lock:
            row = self.conn.execute(
                "SELECT payload, fetched_at FROM profiles WHERE code = ?", (code,)
            ).fetchone()
        if row is None:
            return None
        try:
            fetched_at = datetime.fromisoformat(str(row["fetched_at"]))
        except (TypeError, ValueError):
            return None
        if (datetime.now() - fetched_at).total_seconds() > max_age_seconds:
            return None
        return str(row["payload"])

    def __enter__(self) -> "Storage":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()
