"""SQLite 持久化：告警去重、上次行情快照、已读公告。

去重是必需的：监控循环每 15 秒跑一次，没有去重就会把同一条异动重复推几十遍。
"""

from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timedelta
from typing import List, Optional

from .models import Quote
from .trading.models import Bar, DailyEquity, Position, Trade


class Storage:
    def __init__(self, path: str = "for_a.db") -> None:
        self.path = path
        if path != ":memory:":
            directory = os.path.dirname(os.path.abspath(path))
            if directory:
                os.makedirs(directory, exist_ok=True)
        self.conn = sqlite3.connect(path)
        self.conn.row_factory = sqlite3.Row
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
            CREATE TABLE IF NOT EXISTS bars (
                code    TEXT NOT NULL,
                date    TEXT NOT NULL,
                open    REAL,
                high    REAL,
                low     REAL,
                close   REAL,
                volume  REAL,
                amount  REAL,
                adjust  TEXT,
                PRIMARY KEY (code, date)
            );
            CREATE TABLE IF NOT EXISTS paper_account (
                id              INTEGER PRIMARY KEY CHECK (id = 1),
                initial_capital REAL NOT NULL,
                cash            REAL NOT NULL,
                strategy        TEXT,
                created_at      TEXT NOT NULL,
                updated_at      TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS paper_positions (
                code     TEXT PRIMARY KEY,
                name     TEXT,
                shares   INTEGER NOT NULL,
                avg_cost REAL
            );
            CREATE TABLE IF NOT EXISTS paper_trades (
                id      INTEGER PRIMARY KEY AUTOINCREMENT,
                date    TEXT NOT NULL,
                code    TEXT NOT NULL,
                name    TEXT,
                side    TEXT NOT NULL,
                price   REAL,
                shares  INTEGER,
                amount  REAL,
                fee     REAL,
                pnl     REAL,
                reason  TEXT
            );
            CREATE TABLE IF NOT EXISTS paper_equity (
                date         TEXT PRIMARY KEY,
                equity       REAL,
                cash         REAL,
                market_value REAL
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

    # ---------- 日线 ----------

    def save_bars(self, bars: List[Bar]) -> None:
        """批量写入日线（同一批内按 (code, date) 覆盖）。"""
        self.conn.executemany(
            """
            INSERT OR REPLACE INTO bars
                (code, date, open, high, low, close, volume, amount, adjust)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    b.code,
                    b.date,
                    b.open,
                    b.high,
                    b.low,
                    b.close,
                    b.volume,
                    b.amount,
                    b.adjust,
                )
                for b in bars
            ],
        )
        self.conn.commit()

    def load_bars(self, code: str, limit: int = 120) -> List[Bar]:
        """按日期升序读取某只股票的日线。"""
        rows = self.conn.execute(
            """
            SELECT * FROM (
                SELECT * FROM bars WHERE code = ?
                ORDER BY date DESC LIMIT ?
            ) ORDER BY date ASC
            """,
            (code, limit),
        ).fetchall()
        return [
            Bar(
                code=row["code"],
                date=row["date"],
                open=row["open"] or 0.0,
                high=row["high"] or 0.0,
                low=row["low"] or 0.0,
                close=row["close"] or 0.0,
                volume=row["volume"] or 0.0,
                amount=row["amount"] or 0.0,
                adjust=row["adjust"] or "qfq",
            )
            for row in rows
        ]

    def latest_bar_date(self) -> Optional[str]:
        """库里最新的日线日期。"""
        row = self.conn.execute("SELECT MAX(date) AS d FROM bars").fetchone()
        return row["d"] if row and row["d"] else None

    # ---------- 模拟账户 ----------

    def save_paper_account(
        self,
        initial_capital: float,
        cash: float,
        strategy: str = "",
    ) -> None:
        now = datetime.now().isoformat(timespec="seconds")
        self.conn.execute(
            """
            INSERT OR REPLACE INTO paper_account
                (id, initial_capital, cash, strategy, created_at, updated_at)
            VALUES (1, ?, ?, ?, COALESCE(
                (SELECT created_at FROM paper_account WHERE id = 1), ?), ?)
            """,
            (initial_capital, cash, strategy, now, now),
        )
        self.conn.commit()

    def load_paper_account(self) -> Optional[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM paper_account WHERE id = 1"
        ).fetchone()

    def save_paper_positions(self, positions: List[Position]) -> None:
        self.conn.execute("DELETE FROM paper_positions")
        self.conn.executemany(
            """
            INSERT INTO paper_positions (code, name, shares, avg_cost)
            VALUES (?, ?, ?, ?)
            """,
            [(p.code, p.name, p.shares, p.avg_cost) for p in positions],
        )
        self.conn.commit()

    def load_paper_positions(self) -> List[Position]:
        rows = self.conn.execute(
            "SELECT * FROM paper_positions ORDER BY code"
        ).fetchall()
        return [
            Position(
                code=row["code"],
                name=row["name"] or "",
                shares=int(row["shares"]),
                avg_cost=row["avg_cost"] or 0.0,
            )
            for row in rows
        ]

    def save_paper_trades(self, trades: List[Trade]) -> None:
        self.conn.executemany(
            """
            INSERT INTO paper_trades
                (date, code, name, side, price, shares, amount, fee, pnl, reason)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    t.date,
                    t.code,
                    t.name,
                    t.side,
                    t.price,
                    t.shares,
                    t.amount,
                    t.fee,
                    t.pnl,
                    t.reason,
                )
                for t in trades
            ],
        )
        self.conn.commit()

    def save_paper_equity(self, days: List[DailyEquity]) -> None:
        self.conn.executemany(
            """
            INSERT OR REPLACE INTO paper_equity (date, equity, cash, market_value)
            VALUES (?, ?, ?, ?)
            """,
            [(d.date, d.equity, d.cash, d.market_value) for d in days],
        )
        self.conn.commit()

    def load_paper_equity(self, limit: int = 30) -> List[DailyEquity]:
        rows = self.conn.execute(
            """
            SELECT * FROM (
                SELECT * FROM paper_equity ORDER BY date DESC LIMIT ?
            ) ORDER BY date ASC
            """,
            (limit,),
        ).fetchall()
        return [
            DailyEquity(
                date=row["date"],
                equity=row["equity"] or 0.0,
                cash=row["cash"] or 0.0,
                market_value=row["market_value"] or 0.0,
            )
            for row in rows
        ]

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> "Storage":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()
