"""SQLite persistence for watchlist and last scrape snapshots."""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any

from config import DATA_DB_PATH


def _connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    return conn


def init_db(db_path: Path | None = None) -> None:
    path = db_path or DATA_DB_PATH
    with _connect(path) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS watchlist (
                course_id TEXT PRIMARY KEY,
                label TEXT NOT NULL,
                created_at REAL NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS snapshots (
                course_id TEXT PRIMARY KEY,
                payload TEXT NOT NULL,
                updated_at REAL NOT NULL
            )
            """
        )
        conn.commit()


def add_watch(booking_id: str, label: str, db_path: Path | None = None) -> None:
    """booking_id is the recreation.utoronto.ca booking UUID (stored in column course_id)."""
    init_db(db_path)
    path = db_path or DATA_DB_PATH
    now = time.time()
    with _connect(path) as conn:
        conn.execute(
            """
            INSERT INTO watchlist (course_id, label, created_at)
            VALUES (?, ?, ?)
            ON CONFLICT(course_id) DO UPDATE SET label = excluded.label
            """,
            (booking_id.strip(), label.strip(), now),
        )
        conn.commit()


def clear_all(db_path: Path | None = None) -> int:
    init_db(db_path)
    path = db_path or DATA_DB_PATH
    if not path.is_file():
        return 0
    with _connect(path) as conn:
        cur = conn.execute("DELETE FROM watchlist")
        conn.execute("DELETE FROM snapshots")
        conn.commit()
        return cur.rowcount or 0


def list_watches(db_path: Path | None = None) -> list[dict[str, Any]]:
    path = db_path or DATA_DB_PATH
    if not path.is_file():
        return []
    init_db(db_path)
    with _connect(path) as conn:
        rows = conn.execute(
            "SELECT course_id, label, created_at FROM watchlist ORDER BY created_at"
        ).fetchall()
    return [dict(r) for r in rows]


def get_snapshot(booking_id: str, db_path: Path | None = None) -> list[dict[str, Any]] | None:
    path = db_path or DATA_DB_PATH
    if not path.is_file():
        return None
    with _connect(path) as conn:
        row = conn.execute(
            "SELECT payload FROM snapshots WHERE course_id = ?",
            (booking_id,),
        ).fetchone()
    if not row:
        return None
    data = json.loads(row["payload"])
    return data if isinstance(data, list) else None


def set_snapshot(
    booking_id: str, snapshot: list[dict[str, Any]], db_path: Path | None = None
) -> None:
    init_db(db_path)
    path = db_path or DATA_DB_PATH
    now = time.time()
    payload = json.dumps(snapshot, separators=(",", ":"), sort_keys=True)
    with _connect(path) as conn:
        conn.execute(
            """
            INSERT INTO snapshots (course_id, payload, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(course_id) DO UPDATE SET
                payload = excluded.payload,
                updated_at = excluded.updated_at
            """,
            (booking_id, payload, now),
        )
        conn.commit()
