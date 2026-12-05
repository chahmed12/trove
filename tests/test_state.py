"""Audit log tests (isolated SQLite file)."""

from __future__ import annotations

from trove.core import state


def test_record_and_recent(tmp_path):
    db = tmp_path / "audit.sqlite"
    state.record("trash", "/some/path", category="pycache", size=42, path_override=db)
    rows = state.recent(10, path_override=db)
    assert len(rows) == 1
    assert rows[0].action == "trash"
    assert rows[0].category == "pycache"
    assert rows[0].size == 42


def test_recent_empty(tmp_path):
    rows = state.recent(10, path_override=tmp_path / "empty.sqlite")
    assert rows == []


def test_recent_orders_and_limits(tmp_path):
    db = tmp_path / "audit.sqlite"
    for index in range(3):
        state.record("trash", f"/p/{index}", size=index, path_override=db)
    rows = state.recent(2, path_override=db)
    assert [row.path for row in rows] == ["/p/2", "/p/1"]
