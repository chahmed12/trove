"""Audit log backed by SQLite. Every mutating action is recorded for undo/history."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from trove.core.config import data_dir

SCHEMA = """
CREATE TABLE IF NOT EXISTS actions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    action TEXT NOT NULL,
    category TEXT,
    path TEXT NOT NULL,
    size INTEGER NOT NULL DEFAULT 0,
    detail TEXT
);
"""


@dataclass
class Action:
    id: int
    ts: str
    action: str
    category: str | None
    path: str
    size: int
    detail: str | None


def db_path() -> Path:
    return Path(data_dir()) / "audit.sqlite"


def _connect(path: Path | None = None) -> sqlite3.Connection:
    target = path or db_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(target)
    conn.executescript(SCHEMA)
    return conn


def record(
    action: str,
    path: str,
    category: str | None = None,
    size: int = 0,
    detail: str | None = None,
    path_override: Path | None = None,
) -> None:
    ts = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with _connect(path_override) as conn:
        conn.execute(
            "INSERT INTO actions (ts, action, category, path, size, detail) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (ts, action, category, str(path), int(size), detail),
        )


def recent(limit: int = 20, path_override: Path | None = None) -> list[Action]:
    with _connect(path_override) as conn:
        rows = conn.execute(
            "SELECT id, ts, action, category, path, size, detail "
            "FROM actions ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [Action(*row) for row in rows]
