"""SQLite persistence for review jobs (stdlib only; a new connection per call keeps it thread-safe)."""
from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import closing
from datetime import datetime, timezone
from typing import Any, Optional

SCHEMA = """CREATE TABLE IF NOT EXISTS reviews (
    id TEXT PRIMARY KEY, pr_url TEXT NOT NULL, status TEXT NOT NULL,
    report_json TEXT, error TEXT, published_url TEXT,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class ReviewStore:
    def __init__(self, path: str) -> None:
        self._path = path
        with self._conn() as conn:
            conn.execute(SCHEMA)

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._path, timeout=10)
        conn.row_factory = sqlite3.Row
        return conn

    def _write(self, sql: str, params: tuple) -> None:
        with closing(self._conn()) as conn, conn:
            conn.execute(sql, params)

    def create(self, pr_url: str) -> str:
        review_id = uuid.uuid4().hex
        now = _now()
        self._write("INSERT INTO reviews (id, pr_url, status, created_at, updated_at) VALUES (?,?,?,?,?)",
                    (review_id, pr_url, "running", now, now))
        return review_id

    def complete(self, review_id: str, report: dict[str, Any]) -> None:
        self._write("UPDATE reviews SET status=?, report_json=?, error=?, updated_at=? WHERE id=?",
                    (report["completion_status"], json.dumps(report, default=str), report.get("error"),
                     _now(), review_id))

    def fail(self, review_id: str, error: str) -> None:
        self._write("UPDATE reviews SET status='error', error=?, updated_at=? WHERE id=?",
                    (error, _now(), review_id))

    def set_published(self, review_id: str, url: Optional[str]) -> None:
        self._write("UPDATE reviews SET published_url=?, updated_at=? WHERE id=?",
                    (url or "published", _now(), review_id))

    def mark_interrupted(self) -> int:
        with closing(self._conn()) as conn, conn:
            cur = conn.execute(
                "UPDATE reviews SET status='error', error='interrupted by server restart', updated_at=? "
                "WHERE status='running'", (_now(),))
            return cur.rowcount

    def get(self, review_id: str) -> Optional[dict[str, Any]]:
        with closing(self._conn()) as conn:
            row = conn.execute("SELECT * FROM reviews WHERE id=?", (review_id,)).fetchone()
        if row is None:
            return None
        data = dict(row)
        raw = data.pop("report_json")
        data["report"] = json.loads(raw) if raw else None
        return data
