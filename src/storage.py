"""Crypto Opportunity Alert - Async SQLite storage."""

import aiosqlite
import json
from datetime import datetime, timezone, timedelta
from typing import Any
from pathlib import Path


SCHEMA = """
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY,
    msg_id INTEGER NOT NULL,
    source TEXT NOT NULL,
    text TEXT NOT NULL,
    sender_id INTEGER,
    date TIMESTAMP NOT NULL,
    created_at TIMESTAMP DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    UNIQUE(msg_id, source)
);

CREATE TABLE IF NOT EXISTS analysis_results (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    msg_id INTEGER NOT NULL,
    source TEXT NOT NULL,
    decision TEXT NOT NULL,
    confidence REAL,
    event_type TEXT,
    asset TEXT,
    summary TEXT,
    reason TEXT,
    dedup_action TEXT,
    latency_ms REAL,
    created_at TIMESTAMP DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE TABLE IF NOT EXISTS alerts_sent (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    dedup_key TEXT NOT NULL,
    asset TEXT,
    event_type TEXT,
    summary TEXT,
    pushover_response TEXT,
    created_at TIMESTAMP DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
);

CREATE INDEX IF NOT EXISTS idx_messages_date ON messages(date);
CREATE INDEX IF NOT EXISTS idx_messages_source ON messages(source, msg_id);
CREATE INDEX IF NOT EXISTS idx_analysis_created ON analysis_results(created_at);
CREATE INDEX IF NOT EXISTS idx_alerts_dedup ON alerts_sent(dedup_key);
"""


class Storage:
    """Async SQLite storage — fire-and-forget friendly."""

    def __init__(self, db_path: str = "alerts.db"):
        self._db_path = db_path
        self._conn: aiosqlite.Connection | None = None

    async def init(self):
        self._conn = await aiosqlite.connect(self._db_path)
        self._conn.row_factory = aiosqlite.Row
        # WAL mode for concurrent reads during writes
        await self._conn.execute("PRAGMA journal_mode=WAL")
        await self._conn.execute("PRAGMA synchronous=NORMAL")
        await self._conn.executescript(SCHEMA)
        await self._conn.commit()

    async def close(self):
        if self._conn:
            await self._conn.close()

    async def save_message(self, msg_id: int, source: str, text: str,
                           sender_id: int | None = None, date: datetime | None = None) -> bool:
        """Save a Telegram message. Returns True if inserted (new), False if duplicate."""
        if date is None:
            date = datetime.now(timezone.utc)
        try:
            await self._conn.execute(
                "INSERT OR IGNORE INTO messages (msg_id, source, text, sender_id, date) VALUES (?, ?, ?, ?, ?)",
                (msg_id, source, text, sender_id, date.isoformat()),
            )
            await self._conn.commit()
            return True  # new
        except Exception:
            return False

    async def save_analysis(self, msg_id: int, source: str, decision: str,
                            confidence: float | None, event_type: str | None,
                            asset: str | None, summary: str | None, reason: str | None,
                            dedup_action: str, latency_ms: float) -> None:
        """Save AI analysis result — never blocks main flow."""
        try:
            await self._conn.execute(
                """INSERT INTO analysis_results
                   (msg_id, source, decision, confidence, event_type, asset, summary, reason, dedup_action, latency_ms)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (msg_id, source, decision, confidence, event_type, asset,
                 summary, reason, dedup_action, latency_ms),
            )
            await self._conn.commit()
        except Exception as e:
            # Best-effort: don't crash on DB write failure
            import logging
            logging.getLogger("crypto_alert").warning(f"Failed to save analysis: {e}")

    async def save_alert(self, dedup_key: str, asset: str | None,
                         event_type: str | None, summary: str | None,
                         pushover_response: str | None) -> None:
        """Record that an alert was sent."""
        try:
            await self._conn.execute(
                "INSERT INTO alerts_sent (dedup_key, asset, event_type, summary, pushover_response) VALUES (?, ?, ?, ?, ?)",
                (dedup_key, asset, event_type, summary, pushover_response),
            )
            await self._conn.commit()
        except Exception:
            pass

    async def get_recent_messages(self, limit: int = 20, window_minutes: int = 30) -> list[dict[str, Any]]:
        """Get recent messages for AI context."""
        cutoff = (datetime.now(timezone.utc) - timedelta(minutes=window_minutes)).isoformat()
        async with self._conn.execute(
            "SELECT msg_id, source, text, date FROM messages WHERE date > ? ORDER BY date DESC LIMIT ?",
            (cutoff, limit),
        ) as cursor:
            rows = await cursor.fetchall()
            return [dict(r) for r in rows]

    async def get_recent_alerts(self, limit: int = 20, window_minutes: int = 60) -> list[dict[str, Any]]:
        """Get recent alerts for dedup context."""
        cutoff = (datetime.now(timezone.utc) - timedelta(minutes=window_minutes)).isoformat()
        async with self._conn.execute(
            "SELECT dedup_key, asset, event_type, summary, created_at FROM alerts_sent WHERE created_at > ? ORDER BY created_at DESC LIMIT ?",
            (cutoff, limit),
        ) as cursor:
            rows = await cursor.fetchall()
            return [dict(r) for r in rows]

    async def get_last_msg_id(self, source: str) -> int | None:
        """Get last processed message ID for a source."""
        async with self._conn.execute(
            "SELECT MAX(msg_id) FROM messages WHERE source = ?", (source,)
        ) as cursor:
            row = await cursor.fetchone()
            return row[0] if row and row[0] else None

    async def get_stats(self, hours: int = 24) -> dict[str, Any]:
        """Get stats for testing/debugging."""
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat()
        async with self._conn.execute(
            "SELECT decision, COUNT(*) as cnt FROM analysis_results WHERE created_at > ? GROUP BY decision",
            (cutoff,),
        ) as cursor:
            rows = await cursor.fetchall()
            decisions = {r[0]: r[1] for r in rows}
        async with self._conn.execute(
            "SELECT COUNT(*) FROM alerts_sent WHERE created_at > ?", (cutoff,)
        ) as cursor:
            row = await cursor.fetchone()
            alerts = row[0] if row else 0
        return {"decisions": decisions, "alerts_sent": alerts}
