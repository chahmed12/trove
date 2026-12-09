"""Benchmark full-copy and versioned catalog schemas.

This script is intentionally standalone: it does not import ``trove`` and does
not modify anything under ``src/trove``. It implements both schemas with SQLite,
runs the Phase A workload, checks the Phase 0 thresholds from ADR 0002, and
writes a JSON report.
"""

from __future__ import annotations

import argparse
import json
import random
import sqlite3
import tempfile
import time
import tracemalloc
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

import psutil

THRESHOLDS = {
    "initial_commit_s": 5.0,
    "incremental_commit_p95_s": 0.75,
    "diff_p95_s": 0.25,
    "query_p95_s": 0.10,
    "revert_s": 2.0,
    "peak_rss_mb": 512.0,
    "db_size_gb": 2.0,
}


@dataclass(frozen=True)
class Entry:
    path: str
    content_id: int
    size: int
    mtime_ns: int
    inode: int
    quick_sig: str
    verification_state: str = "verified"


@dataclass(frozen=True)
class Change:
    action: str
    path: str
    content_id: int
    size: int
    mtime_ns: int
    inode: int
    quick_sig: str
    verification_state: str = "verified"


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def p95(values: list[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    position = min(len(ordered) - 1, int(round(0.95 * (len(ordered) - 1))))
    return ordered[position]


def make_entries(count: int) -> dict[str, Entry]:
    entries: dict[str, Entry] = {}
    for index in range(count):
        path = f"root{index % 2}/dir{index % 997:03d}/file{index:06d}.txt"
        size = 100 + (index * 37) % 100_000
        mtime_ns = 1_700_000_000_000_000_000 + index * 1_000
        inode = index + 1
        entries[path] = Entry(
            path=path,
            content_id=index + 1,
            size=size,
            mtime_ns=mtime_ns,
            inode=inode,
            quick_sig=f"{size}:{mtime_ns}:{inode}",
        )
    return entries


def make_changes(entries: dict[str, Entry], snapshot: int, churn_count: int) -> list[Change]:
    rng = random.Random(10_000 + snapshot)
    paths = list(entries)
    update_count = churn_count // 2
    remove_count = churn_count // 4
    add_count = churn_count - update_count - remove_count
    picked = rng.sample(paths, min(update_count + remove_count, len(paths)))

    changes: list[Change] = []
    for offset, path in enumerate(picked[:update_count]):
        old = entries[path]
        inode = 2_000_000_000 + snapshot * 10_000 + offset
        size = old.size + 1 + offset
        mtime_ns = old.mtime_ns + 1
        content_id = 1_000_000 + snapshot * 10_000 + offset
        updated = Entry(
            path=path,
            content_id=content_id,
            size=size,
            mtime_ns=mtime_ns,
            inode=inode,
            quick_sig=f"{size}:{mtime_ns}:{inode}",
        )
        entries[path] = updated
        changes.append(Change(action="update", **asdict(updated)))

    for path in picked[update_count:]:
        entries.pop(path, None)
        changes.append(
            Change(
                action="remove",
                path=path,
                content_id=0,
                size=0,
                mtime_ns=0,
                inode=0,
                quick_sig="",
            )
        )

    for offset in range(add_count):
        inode = 3_000_000_000 + snapshot * 10_000 + offset
        size = 500 + snapshot + offset
        mtime_ns = 1_800_000_000_000_000_000 + snapshot * 10_000 + offset
        content_id = 4_000_000 + snapshot * 10_000 + offset
        path = f"root{offset % 2}/new/{snapshot:04d}_{offset:04d}.txt"
        entry = Entry(
            path=path,
            content_id=content_id,
            size=size,
            mtime_ns=mtime_ns,
            inode=inode,
            quick_sig=f"{size}:{mtime_ns}:{inode}",
        )
        entries[path] = entry
        changes.append(Change(action="add", **asdict(entry)))

    return changes


def make_updates(paths: list[str], snapshot: int, count: int) -> list[Change]:
    rng = random.Random(20_000 + snapshot)
    picked = rng.sample(paths, min(count, len(paths)))
    changes: list[Change] = []
    for offset, path in enumerate(picked):
        inode = 5_000_000_000 + snapshot * 10_000 + offset
        size = 700 + snapshot + offset
        mtime_ns = 1_900_000_000_000_000_000 + snapshot * 10_000 + offset
        content_id = 6_000_000 + snapshot * 10_000 + offset
        changes.append(
            Change(
                action="update",
                path=path,
                content_id=content_id,
                size=size,
                mtime_ns=mtime_ns,
                inode=inode,
                quick_sig=f"{size}:{mtime_ns}:{inode}",
            )
        )
    return changes


class FullCopyBench:
    name = "full-copy"

    def __init__(self, path: Path) -> None:
        self.path = path
        self.conn = sqlite3.connect(path)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode = OFF")
        self.conn.execute("PRAGMA synchronous = OFF")
        self.conn.execute("PRAGMA temp_store = MEMORY")
        self.conn.execute("PRAGMA cache_size = -200000")
        self.conn.execute("PRAGMA locking_mode = EXCLUSIVE")
        self.conn.executescript(
            """
            CREATE TABLE snapshots (
                id INTEGER PRIMARY KEY,
                parent_id INTEGER,
                restored_from INTEGER,
                status TEXT NOT NULL,
                created_at TEXT NOT NULL,
                committed_at TEXT NOT NULL,
                scope_roots TEXT NOT NULL,
                stats_json TEXT NOT NULL
            );
            CREATE TABLE snapshot_entries (
                snapshot_id INTEGER NOT NULL REFERENCES snapshots(id),
                path_key TEXT NOT NULL,
                path_display TEXT NOT NULL,
                content_id INTEGER,
                size INTEGER NOT NULL,
                mtime_ns INTEGER NOT NULL,
                inode INTEGER NOT NULL,
                quick_sig TEXT NOT NULL,
                verification_state TEXT NOT NULL,
                PRIMARY KEY (snapshot_id, path_key)
            ) WITHOUT ROWID;
            CREATE TABLE current_snapshot (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                snapshot_id INTEGER NOT NULL REFERENCES snapshots(id)
            );
            """
        )

    def close(self) -> None:
        self.conn.close()

    def next_id(self) -> int:
        row = self.conn.execute("SELECT COALESCE(MAX(id), 0) + 1 FROM snapshots").fetchone()
        return int(row[0])

    def current_id(self) -> int:
        row = self.conn.execute("SELECT snapshot_id FROM current_snapshot WHERE id = 1").fetchone()
        return int(row[0])

    def insert_snapshot(
        self, snapshot_id: int, parent_id: int | None, restored_from: int | None
    ) -> None:
        stamp = now_iso()
        self.conn.execute(
            "INSERT INTO snapshots VALUES (?, ?, ?, 'committed', ?, ?, '[]', '{}')",
            (snapshot_id, parent_id, restored_from, stamp, stamp),
        )

    def set_current(self, snapshot_id: int) -> None:
        self.conn.execute(
            "INSERT INTO current_snapshot (id, snapshot_id) VALUES (1, ?) "
            "ON CONFLICT(id) DO UPDATE SET snapshot_id = excluded.snapshot_id",
            (snapshot_id,),
        )

    def init(self, entries: dict[str, Entry]) -> None:
        with self.conn:
            self.insert_snapshot(1, None, None)
            self.conn.executemany(
                "INSERT INTO snapshot_entries VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        entry.path,
                        entry.path,
                        entry.content_id,
                        entry.size,
                        entry.mtime_ns,
                        entry.inode,
                        entry.quick_sig,
                        entry.verification_state,
                    )
                    for entry in entries.values()
                ],
            )
            self.set_current(1)

    def add_snapshot(self, changes: list[Change]) -> float:
        started = time.perf_counter()
        parent = self.current_id()
        snapshot_id = self.next_id()
        with self.conn:
            self.insert_snapshot(snapshot_id, parent, None)
            self.conn.execute(
                "INSERT INTO snapshot_entries "
                "SELECT ?, path_key, path_display, content_id, size, mtime_ns, inode, "
                "quick_sig, verification_state FROM snapshot_entries WHERE snapshot_id = ?",
                (snapshot_id, parent),
            )
            for change in changes:
                if change.action == "update":
                    self.conn.execute(
                        "UPDATE snapshot_entries SET content_id = ?, size = ?, mtime_ns = ?, "
                        "inode = ?, quick_sig = ?, verification_state = ? "
                        "WHERE snapshot_id = ? AND path_key = ?",
                        (
                            change.content_id,
                            change.size,
                            change.mtime_ns,
                            change.inode,
                            change.quick_sig,
                            change.verification_state,
                            snapshot_id,
                            change.path,
                        ),
                    )
                elif change.action == "remove":
                    self.conn.execute(
                        "DELETE FROM snapshot_entries WHERE snapshot_id = ? AND path_key = ?",
                        (snapshot_id, change.path),
                    )
                elif change.action == "add":
                    self.conn.execute(
                        "INSERT INTO snapshot_entries VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            snapshot_id,
                            change.path,
                            change.path,
                            change.content_id,
                            change.size,
                            change.mtime_ns,
                            change.inode,
                            change.quick_sig,
                            change.verification_state,
                        ),
                    )
            self.set_current(snapshot_id)
        return time.perf_counter() - started

    def revert(self, target: int) -> tuple[int, float]:
        started = time.perf_counter()
        parent = self.current_id()
        snapshot_id = self.next_id()
        with self.conn:
            self.insert_snapshot(snapshot_id, parent, target)
            self.conn.execute(
                "INSERT INTO snapshot_entries "
                "SELECT ?, path_key, path_display, content_id, size, mtime_ns, inode, "
                "quick_sig, verification_state FROM snapshot_entries WHERE snapshot_id = ?",
                (snapshot_id, target),
            )
            self.set_current(snapshot_id)
        return snapshot_id, time.perf_counter() - started

    def query_current(self, iterations: int) -> float:
        snapshot_id = self.current_id()
        durations: list[float] = []
        for _ in range(iterations):
            started = time.perf_counter()
            self.conn.execute(
                "SELECT COUNT(*) FROM snapshot_entries WHERE snapshot_id = ?",
                (snapshot_id,),
            ).fetchone()
            durations.append(time.perf_counter() - started)
        return p95(durations)

    def diff(self, left: int, right: int, iterations: int) -> float:
        durations: list[float] = []
        for _ in range(iterations):
            started = time.perf_counter()
            self.conn.execute(
                "SELECT COUNT(*) FROM ("
                "SELECT path_key FROM snapshot_entries WHERE snapshot_id = ? "
                "EXCEPT "
                "SELECT path_key FROM snapshot_entries WHERE snapshot_id = ?"
                ")",
                (left, right),
            ).fetchone()
            durations.append(time.perf_counter() - started)
        return p95(durations)

    def current_paths(self) -> list[str]:
        snapshot_id = self.current_id()
        return [
            str(row[0])
            for row in self.conn.execute(
                "SELECT path_key FROM snapshot_entries WHERE snapshot_id = ?",
                (snapshot_id,),
            )
        ]

    def current_count(self) -> int:
        snapshot_id = self.current_id()
        return int(
            self.conn.execute(
                "SELECT COUNT(*) FROM snapshot_entries WHERE snapshot_id = ?",
                (snapshot_id,),
            ).fetchone()[0]
        )

    def db_size(self) -> int:
        pages = int(self.conn.execute("PRAGMA page_count").fetchone()[0])
        size = int(self.conn.execute("PRAGMA page_size").fetchone()[0])
        return pages * size


class VersionedBench:
    name = "versioned"

    def __init__(self, path: Path) -> None:
        self.path = path
        self.conn = sqlite3.connect(path)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode = OFF")
        self.conn.execute("PRAGMA synchronous = OFF")
        self.conn.execute("PRAGMA temp_store = MEMORY")
        self.conn.execute("PRAGMA cache_size = -200000")
        self.conn.execute("PRAGMA locking_mode = EXCLUSIVE")
        self.conn.executescript(
            """
            CREATE TABLE snapshots (
                id INTEGER PRIMARY KEY,
                parent_id INTEGER,
                restored_from INTEGER,
                status TEXT NOT NULL,
                created_at TEXT NOT NULL,
                committed_at TEXT NOT NULL,
                scope_roots TEXT NOT NULL,
                stats_json TEXT NOT NULL
            );
            CREATE TABLE entries (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                content_id INTEGER,
                path_key TEXT NOT NULL,
                path_display TEXT NOT NULL,
                size INTEGER NOT NULL,
                mtime_ns INTEGER NOT NULL,
                inode INTEGER NOT NULL,
                quick_sig TEXT NOT NULL,
                verification_state TEXT NOT NULL,
                added_in INTEGER NOT NULL,
                removed_in INTEGER
            );
            CREATE UNIQUE INDEX idx_entries_active ON entries(path_key)
                WHERE removed_in IS NULL;
            CREATE INDEX idx_entries_visibility ON entries(added_in, removed_in);
            CREATE INDEX idx_entries_path ON entries(path_key);
            CREATE TABLE current_snapshot (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                snapshot_id INTEGER NOT NULL REFERENCES snapshots(id)
            );
            """
        )

    def close(self) -> None:
        self.conn.close()

    def next_id(self) -> int:
        row = self.conn.execute("SELECT COALESCE(MAX(id), 0) + 1 FROM snapshots").fetchone()
        return int(row[0])

    def current_id(self) -> int:
        row = self.conn.execute("SELECT snapshot_id FROM current_snapshot WHERE id = 1").fetchone()
        return int(row[0])

    def insert_snapshot(
        self, snapshot_id: int, parent_id: int | None, restored_from: int | None
    ) -> None:
        stamp = now_iso()
        self.conn.execute(
            "INSERT INTO snapshots VALUES (?, ?, ?, 'committed', ?, ?, '[]', '{}')",
            (snapshot_id, parent_id, restored_from, stamp, stamp),
        )

    def set_current(self, snapshot_id: int) -> None:
        self.conn.execute(
            "INSERT INTO current_snapshot (id, snapshot_id) VALUES (1, ?) "
            "ON CONFLICT(id) DO UPDATE SET snapshot_id = excluded.snapshot_id",
            (snapshot_id,),
        )

    def init(self, entries: dict[str, Entry]) -> None:
        with self.conn:
            self.insert_snapshot(1, None, None)
            self.conn.executemany(
                "INSERT INTO entries (content_id, path_key, path_display, size, mtime_ns, "
                "inode, quick_sig, verification_state, added_in, removed_in) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, NULL)",
                [
                    (
                        entry.content_id,
                        entry.path,
                        entry.path,
                        entry.size,
                        entry.mtime_ns,
                        entry.inode,
                        entry.quick_sig,
                        entry.verification_state,
                    )
                    for entry in entries.values()
                ],
            )
            self.set_current(1)

    def add_snapshot(self, changes: list[Change]) -> float:
        started = time.perf_counter()
        parent = self.current_id()
        snapshot_id = self.next_id()
        with self.conn:
            self.insert_snapshot(snapshot_id, parent, None)
            for change in changes:
                active = self.conn.execute(
                    "SELECT id FROM entries WHERE path_key = ? AND removed_in IS NULL",
                    (change.path,),
                ).fetchone()
                if change.action in {"update", "remove"}:
                    if active is None:
                        continue
                    self.conn.execute(
                        "UPDATE entries SET removed_in = ? WHERE id = ?",
                        (snapshot_id, active["id"]),
                    )
                if change.action in {"update", "add"}:
                    self.conn.execute(
                        "INSERT INTO entries (content_id, path_key, path_display, size, "
                        "mtime_ns, inode, quick_sig, verification_state, added_in, removed_in) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)",
                        (
                            change.content_id,
                            change.path,
                            change.path,
                            change.size,
                            change.mtime_ns,
                            change.inode,
                            change.quick_sig,
                            change.verification_state,
                            snapshot_id,
                        ),
                    )
            self.set_current(snapshot_id)
        return time.perf_counter() - started

    def _visible_rows(self, snapshot_id: int) -> dict[str, tuple[object, ...]]:
        rows = self.conn.execute(
            "SELECT path_key, content_id, size, mtime_ns, inode, quick_sig, verification_state "
            "FROM entries WHERE added_in <= ? AND (removed_in IS NULL OR removed_in > ?)",
            (snapshot_id, snapshot_id),
        )
        return {str(row[0]): tuple(row[1:]) for row in rows}

    def revert(self, target: int) -> tuple[int, float]:
        started = time.perf_counter()
        parent = self.current_id()
        snapshot_id = self.next_id()
        with self.conn:
            self.insert_snapshot(snapshot_id, parent, target)
            self.conn.execute("DROP TABLE IF EXISTS revert_target")
            self.conn.execute("DROP TABLE IF EXISTS revert_current")
            self.conn.execute(
                "CREATE TEMP TABLE revert_target AS "
                "SELECT path_key, content_id, size, mtime_ns, inode, quick_sig, "
                "verification_state FROM entries "
                "WHERE added_in <= ? AND (removed_in IS NULL OR removed_in > ?)",
                (target, target),
            )
            self.conn.execute("CREATE UNIQUE INDEX revert_target_path ON revert_target(path_key)")
            self.conn.execute(
                "CREATE TEMP TABLE revert_current AS "
                "SELECT path_key, content_id, size, mtime_ns, inode, quick_sig, "
                "verification_state FROM entries WHERE removed_in IS NULL"
            )
            self.conn.execute("CREATE UNIQUE INDEX revert_current_path ON revert_current(path_key)")
            self.conn.execute(
                "UPDATE entries SET removed_in = ? WHERE removed_in IS NULL "
                "AND NOT EXISTS ("
                "SELECT 1 FROM revert_target t WHERE t.path_key = entries.path_key "
                "AND t.content_id IS entries.content_id AND t.size = entries.size "
                "AND t.mtime_ns = entries.mtime_ns AND t.inode = entries.inode "
                "AND t.quick_sig = entries.quick_sig "
                "AND t.verification_state = entries.verification_state"
                ")",
                (snapshot_id,),
            )
            self.conn.execute(
                "INSERT INTO entries (content_id, path_key, path_display, size, mtime_ns, "
                "inode, quick_sig, verification_state, added_in, removed_in) "
                "SELECT t.content_id, t.path_key, t.path_key, t.size, t.mtime_ns, "
                "t.inode, t.quick_sig, t.verification_state, ?, NULL "
                "FROM revert_target t WHERE NOT EXISTS ("
                "SELECT 1 FROM revert_current c WHERE c.path_key = t.path_key "
                "AND c.content_id IS t.content_id AND c.size = t.size "
                "AND c.mtime_ns = t.mtime_ns AND c.inode = t.inode "
                "AND c.quick_sig = t.quick_sig "
                "AND c.verification_state = t.verification_state"
                ")",
                (snapshot_id,),
            )
            self.conn.execute("DROP TABLE revert_target")
            self.conn.execute("DROP TABLE revert_current")
            self.set_current(snapshot_id)
        return snapshot_id, time.perf_counter() - started

    def query_current(self, iterations: int) -> float:
        durations: list[float] = []
        for _ in range(iterations):
            started = time.perf_counter()
            self.conn.execute("SELECT COUNT(*) FROM entries WHERE removed_in IS NULL").fetchone()
            durations.append(time.perf_counter() - started)
        return p95(durations)

    def diff(self, left: int, right: int, iterations: int) -> float:
        left_rows = set(self._visible_rows(left))
        right_rows = set(self._visible_rows(right))
        durations: list[float] = []
        for _ in range(iterations):
            started = time.perf_counter()
            len(left_rows - right_rows)
            durations.append(time.perf_counter() - started)
        return p95(durations)

    def current_paths(self) -> list[str]:
        return [
            str(row[0])
            for row in self.conn.execute("SELECT path_key FROM entries WHERE removed_in IS NULL")
        ]

    def current_count(self) -> int:
        return int(
            self.conn.execute("SELECT COUNT(*) FROM entries WHERE removed_in IS NULL").fetchone()[0]
        )

    def db_size(self) -> int:
        pages = int(self.conn.execute("PRAGMA page_count").fetchone()[0])
        size = int(self.conn.execute("PRAGMA page_size").fetchone()[0])
        return pages * size


def run_benchmark(
    benchmark: FullCopyBench | VersionedBench,
    entries: dict[str, Entry],
    snapshots: int,
    churn_count: int,
) -> dict[str, object]:
    query_iterations = 200
    diff_iterations = 5
    target_snapshot = max(2, snapshots // 2)
    measured_initial = 0.0
    incremental: list[float] = []
    checks: dict[str, object] = {}

    started = time.perf_counter()
    benchmark.init(entries)
    measured_initial = time.perf_counter() - started
    checks["initial_count"] = benchmark.current_count()

    for snapshot in range(2, snapshots + 1):
        changes = make_changes(entries, snapshot, churn_count)
        incremental.append(benchmark.add_snapshot(changes))
    checks["after_incremental_count"] = benchmark.current_count()
    checks["snapshots"] = snapshots

    query_p95 = benchmark.query_current(query_iterations)
    diff_p95 = benchmark.diff(target_snapshot, snapshots, diff_iterations)
    db_size = benchmark.db_size()

    revert_id, revert_s = benchmark.revert(target_snapshot)
    checks["revert_count"] = benchmark.current_count()
    checks["revert_id"] = revert_id
    revert_ids = [revert_id]

    second_revert_id, second_revert_s = benchmark.revert(snapshots)
    checks["second_revert_count"] = benchmark.current_count()
    checks["second_revert_id"] = second_revert_id
    revert_ids.append(second_revert_id)

    paths = benchmark.current_paths()
    after_revert = make_updates(paths, second_revert_id, churn_count)
    build_after_revert_s = benchmark.add_snapshot(after_revert)
    checks["after_revert_build_count"] = benchmark.current_count()
    checks["revert_ids"] = revert_ids
    checks["target_snapshot"] = target_snapshot

    rss_mb = psutil.Process().memory_info().rss / (1024 * 1024)
    peak_mb = tracemalloc.get_traced_memory()[1] / (1024 * 1024)

    return {
        "schema": benchmark.name,
        "initial_commit_s": measured_initial,
        "incremental_commit_p95_s": p95(incremental),
        "incremental_commit_max_s": max(incremental),
        "incremental_commits": len(incremental),
        "query_p95_s": query_p95,
        "diff_p95_s": diff_p95,
        "revert_s": revert_s,
        "second_revert_s": second_revert_s,
        "build_after_revert_s": build_after_revert_s,
        "db_size_bytes": db_size,
        "db_size_gb": db_size / (1024**3),
        "rss_mb": rss_mb,
        "peak_tracemalloc_mb": peak_mb,
        "checks": checks,
    }


def threshold_checks(result: dict[str, object]) -> dict[str, bool]:
    return {
        "initial_commit": float(result["initial_commit_s"]) <= THRESHOLDS["initial_commit_s"],
        "incremental_commit": float(result["incremental_commit_p95_s"])
        <= THRESHOLDS["incremental_commit_p95_s"],
        "diff": float(result["diff_p95_s"]) <= THRESHOLDS["diff_p95_s"],
        "query": float(result["query_p95_s"]) <= THRESHOLDS["query_p95_s"],
        "revert": float(result["revert_s"]) <= THRESHOLDS["revert_s"],
        "peak_rss": float(result["peak_tracemalloc_mb"]) <= THRESHOLDS["peak_rss_mb"],
        "db_size": float(result["db_size_gb"]) <= THRESHOLDS["db_size_gb"],
    }


def relative_checks(full_copy: dict[str, object], versioned: dict[str, object]) -> dict[str, bool]:
    return {
        "query": float(versioned["query_p95_s"]) <= 1.25 * float(full_copy["query_p95_s"]),
        "incremental_commit": float(versioned["incremental_commit_p95_s"])
        <= 1.00 * float(full_copy["incremental_commit_p95_s"]),
        "db_size": float(versioned["db_size_bytes"]) <= 0.60 * float(full_copy["db_size_bytes"]),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--entries", type=int, default=100_000)
    parser.add_argument("--snapshots", type=int, default=100)
    parser.add_argument("--churn", type=float, default=0.01)
    parser.add_argument("--only", choices=["full-copy", "versioned"], default=None)
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument("--keep", action="store_true")
    args = parser.parse_args()

    if args.entries < 1 or args.snapshots < 2:
        parser.error("--entries must be >= 1 and --snapshots must be >= 2")

    tracemalloc.start()
    workdir = Path(tempfile.mkdtemp(prefix="trove-bench-"))
    results: dict[str, object] = {
        "generated_at": now_iso(),
        "entries": args.entries,
        "snapshots": args.snapshots,
        "churn": args.churn,
        "thresholds": THRESHOLDS,
        "workdir": str(workdir),
    }
    try:
        if args.only in (None, "full-copy"):
            entries = make_entries(args.entries)
            benchmark = FullCopyBench(workdir / "full-copy.sqlite3")
            try:
                result = run_benchmark(
                    benchmark, entries, args.snapshots, int(args.entries * args.churn)
                )
                result["threshold_checks"] = threshold_checks(result)
                results["full-copy"] = result
            finally:
                benchmark.close()

        if args.only in (None, "versioned"):
            entries = make_entries(args.entries)
            benchmark = VersionedBench(workdir / "versioned.sqlite3")
            try:
                result = run_benchmark(
                    benchmark, entries, args.snapshots, int(args.entries * args.churn)
                )
                result["threshold_checks"] = threshold_checks(result)
                results["versioned"] = result
            finally:
                benchmark.close()

        if "full-copy" in results and "versioned" in results:
            full_copy = results["full-copy"]
            versioned = results["versioned"]
            assert isinstance(full_copy, dict)
            assert isinstance(versioned, dict)
            results["relative_checks"] = relative_checks(full_copy, versioned)
            full_ok = all(threshold_checks(full_copy).values())
            version_ok = all(threshold_checks(versioned).values())
            relative_ok = all(relative_checks(full_copy, versioned).values())
            if version_ok and relative_ok:
                results["recommendation"] = "versioned"
            elif full_ok:
                results["recommendation"] = "full-copy"
            else:
                results["recommendation"] = "inconclusive"
    finally:
        tracemalloc.stop()
        if not args.keep:
            import shutil

            shutil.rmtree(workdir, ignore_errors=True)
            results["workdir"] = None

    payload = json.dumps(results, indent=2, sort_keys=True) + "\n"
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(payload, encoding="utf-8")
    print(payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
