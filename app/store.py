"""SQLite persistence for review jobs (stdlib only; a new connection per call keeps it thread-safe)."""
from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import closing
from datetime import datetime, timezone
from typing import Any, Optional

from app.github.url import InvalidPRUrl, parse_pr_url
from app.tools.history import open_findings, reported_in

SCHEMA = """CREATE TABLE IF NOT EXISTS reviews (
    id TEXT PRIMARY KEY, pr_url TEXT NOT NULL, status TEXT NOT NULL,
    report_json TEXT, error TEXT, published_url TEXT,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"""
# Added after the first release; existing databases get them through ALTER TABLE.
ADDED_COLUMNS = ("pr_key", "head_sha", "base_ref", "fingerprint", "llm_provider", "llm_model")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _pr_key(pr_url: str) -> Optional[str]:
    try:
        return parse_pr_url(pr_url).key
    except InvalidPRUrl:
        return None


def _summary(row: sqlite3.Row) -> dict[str, Any]:
    """The fields of a completed review that the history lists show."""
    report = json.loads(row["report_json"] or "{}")
    return {"title": (report.get("pr") or {}).get("title"), "verdict": report.get("verdict"),
            "finding_count": len(report.get("findings") or []) + len(report.get("still_open") or []),
            "llm_provider": row["llm_provider"], "llm_model": row["llm_model"]}


class ReviewStore:
    def __init__(self, path: str) -> None:
        self._path = path
        with closing(self._conn()) as conn, conn:
            conn.execute(SCHEMA)
            self._migrate(conn)

    @staticmethod
    def _migrate(conn: sqlite3.Connection) -> None:
        """Add missing columns, then fill what old rows can tell us. They get no fingerprint
        (the settings used were never recorded), so they are listed but never reused."""
        existing = {row["name"] for row in conn.execute("PRAGMA table_info(reviews)")}
        for column in ADDED_COLUMNS:
            if column not in existing:
                conn.execute(f"ALTER TABLE reviews ADD COLUMN {column} TEXT")
        old = conn.execute("SELECT id, pr_url, report_json FROM reviews WHERE pr_key IS NULL").fetchall()
        for row in old:
            pr = json.loads(row["report_json"] or "{}").get("pr") or {}
            conn.execute("UPDATE reviews SET pr_key=?, head_sha=? WHERE id=?",
                         (_pr_key(row["pr_url"]), pr.get("head_sha"), row["id"]))

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._path, timeout=10)
        conn.row_factory = sqlite3.Row
        return conn

    def _write(self, sql: str, params: tuple) -> None:
        with closing(self._conn()) as conn, conn:
            conn.execute(sql, params)

    def create(self, pr_url: str, *, head_sha: Optional[str] = None, base_ref: Optional[str] = None,
               fingerprint: Optional[str] = None, llm_provider: Optional[str] = None,
               llm_model: Optional[str] = None) -> str:
        review_id = uuid.uuid4().hex
        now = _now()
        self._write(
            "INSERT INTO reviews (id, pr_url, status, created_at, updated_at, pr_key, head_sha, base_ref, "
            "fingerprint, llm_provider, llm_model) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (review_id, pr_url, "running", now, now, _pr_key(pr_url), head_sha, base_ref, fingerprint,
             llm_provider, llm_model))
        return review_id

    def complete(self, review_id: str, report: dict[str, Any]) -> None:
        # The report says which commit was really reviewed (a push can land after submit).
        pr = report.get("pr") or {}
        self._write(
            "UPDATE reviews SET status=?, report_json=?, error=?, updated_at=?, "
            "head_sha=COALESCE(?, head_sha), base_ref=COALESCE(?, base_ref) WHERE id=?",
            (report["completion_status"], json.dumps(report, default=str), report.get("error"), _now(),
             pr.get("head_sha"), pr.get("base_ref"), review_id))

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

    def find_reusable(self, pr_key: str, head_sha: str, base_ref: Optional[str], fingerprint: str,
                      *, include_completed: bool = True) -> Optional[dict[str, Any]]:
        """Newest review of the same code with the same settings that is finished or still running."""
        with closing(self._conn()) as conn:
            row = conn.execute(
                "SELECT id, status FROM reviews WHERE pr_key=? AND head_sha=? AND base_ref IS ? "
                "AND fingerprint=? AND status IN ('running', ?) ORDER BY created_at DESC, rowid DESC LIMIT 1",
                (pr_key, head_sha, base_ref, fingerprint,
                 "completed" if include_completed else "running")).fetchone()
        return dict(row) if row else None

    def list_reviewed_prs(self) -> list[dict[str, Any]]:
        """One entry per PR with at least one completed review, most recently reviewed first."""
        with closing(self._conn()) as conn:
            rows = conn.execute(
                "SELECT * FROM reviews WHERE status='completed' AND pr_key IS NOT NULL "
                "ORDER BY created_at DESC, rowid DESC").fetchall()
        prs: dict[str, dict[str, Any]] = {}
        for row in rows:
            entry = prs.get(row["pr_key"])
            if entry is None:  # first seen = latest review
                ref = parse_pr_url(row["pr_url"])
                prs[row["pr_key"]] = {
                    "owner": ref.owner, "repo": ref.repo, "number": ref.number, "review_count": 1,
                    "latest_review_id": row["id"], "last_reviewed_at": row["created_at"], **_summary(row)}
            else:
                entry["review_count"] += 1
        return list(prs.values())

    def list_reviews(self, pr_key: str) -> list[dict[str, Any]]:
        """Every completed review of one PR, newest first; `run` counts from 1 = oldest."""
        with closing(self._conn()) as conn:
            rows = conn.execute(
                "SELECT * FROM reviews WHERE status='completed' AND pr_key=? ORDER BY created_at, rowid",
                (pr_key,)).fetchall()
        runs = [{"id": row["id"], "run": n, "created_at": row["created_at"],
                 "head_sha": (row["head_sha"] or "")[:7], **_summary(row)}
                for n, row in enumerate(rows, start=1)]
        return runs[::-1]

    def baseline(self, pr_key: str) -> Optional[dict[str, Any]]:
        """What a follow-up review builds on: the last completed review of the PR and every
        finding still open across its history. None if the PR has no completed review."""
        with closing(self._conn()) as conn:
            rows = conn.execute(
                "SELECT * FROM reviews WHERE status='completed' AND pr_key=? ORDER BY created_at, rowid",
                (pr_key,)).fetchall()
        if not rows:
            return None
        history = [(row["id"], json.loads(row["report_json"] or "{}"), bool(row["published_url"]))
                   for row in rows]
        return {"review_id": rows[-1]["id"], "head_sha": rows[-1]["head_sha"], "base_ref": rows[-1]["base_ref"],
                "reviewed_file": history[-1][1].get("reviewed_file"), "findings": open_findings(history)}

    def published_finding_ids(self, pr_key: str) -> set[str]:
        """Ids of every finding already posted to the PR by any review."""
        with closing(self._conn()) as conn:
            rows = conn.execute(
                "SELECT id, report_json FROM reviews WHERE pr_key=? AND published_url IS NOT NULL",
                (pr_key,)).fetchall()
        return {f["id"] for row in rows
                for f in reported_in(row["id"], json.loads(row["report_json"] or "{}"))}

    def get(self, review_id: str) -> Optional[dict[str, Any]]:
        with closing(self._conn()) as conn:
            row = conn.execute("SELECT * FROM reviews WHERE id=?", (review_id,)).fetchone()
        if row is None:
            return None
        data = dict(row)
        raw = data.pop("report_json")
        data["report"] = json.loads(raw) if raw else None
        return data
