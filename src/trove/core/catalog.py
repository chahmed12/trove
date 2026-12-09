"""Versioned catalog with linear snapshots and safe revert semantics."""

from __future__ import annotations

import json
import os
import sqlite3
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from trove.core import hashing
from trove.core.config import data_dir
from trove.core.scanner import PRUNE_DIRS

SCHEMA_VERSION = "1"
RACY_WINDOW_NS = 2_000_000_000
DEFAULT_LIMIT = 50

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    parent_id INTEGER REFERENCES snapshots(id),
    restored_from INTEGER REFERENCES snapshots(id),
    status TEXT NOT NULL CHECK (status IN ('building', 'committed', 'aborted')),
    created_at TEXT NOT NULL,
    committed_at TEXT,
    scope_roots TEXT NOT NULL DEFAULT '[]',
    stats_json TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS contents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    content_hash TEXT UNIQUE,
    algorithm TEXT,
    size INTEGER NOT NULL DEFAULT 0,
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS entries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    content_id INTEGER REFERENCES contents(id) ON DELETE SET NULL,
    path_key TEXT NOT NULL,
    path_display TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'file',
    size INTEGER NOT NULL,
    mtime_ns INTEGER NOT NULL,
    inode INTEGER NOT NULL,
    quick_sig TEXT NOT NULL,
    verification_state TEXT NOT NULL,
    added_in INTEGER NOT NULL REFERENCES snapshots(id),
    removed_in INTEGER REFERENCES snapshots(id)
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_entries_active
    ON entries(path_key) WHERE removed_in IS NULL;
CREATE INDEX IF NOT EXISTS idx_entries_visibility
    ON entries(added_in, removed_in);
CREATE INDEX IF NOT EXISTS idx_entries_content
    ON entries(content_id);
CREATE TABLE IF NOT EXISTS current_snapshot (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    snapshot_id INTEGER REFERENCES snapshots(id)
);
"""


class CatalogError(RuntimeError):
    """Raised when the catalog cannot be read or written."""


class CatalogConflict(CatalogError):
    """Raised when the current-snapshot compare-and-swap fails."""


@dataclass
class Snapshot:
    id: int
    parent_id: int | None
    restored_from: int | None
    status: str
    created_at: str
    committed_at: str | None
    scope_roots: list[str]
    stats: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "parent_id": self.parent_id,
            "restored_from": self.restored_from,
            "status": self.status,
            "created_at": self.created_at,
            "committed_at": self.committed_at,
            "scope_roots": list(self.scope_roots),
            "stats": dict(self.stats),
        }


@dataclass
class CatalogStats:
    snapshot_id: int | None
    parent_id: int | None
    status: str
    restored_from: int | None = None
    created: bool = False
    scanned: int = 0
    added: int = 0
    updated: int = 0
    removed: int = 0
    unchanged: int = 0
    verified: int = 0
    scope_roots: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, object]:
        return {
            "snapshot_id": self.snapshot_id,
            "parent_id": self.parent_id,
            "restored_from": self.restored_from,
            "status": self.status,
            "created": self.created,
            "scanned": self.scanned,
            "added": self.added,
            "updated": self.updated,
            "removed": self.removed,
            "unchanged": self.unchanged,
            "verified": self.verified,
            "scope_roots": list(self.scope_roots),
            "warnings": list(self.warnings),
        }


@dataclass
class CatalogGC:
    aborted_snapshots: int = 0
    unreferenced_contents: int = 0

    def to_dict(self) -> dict[str, int]:
        return {
            "aborted_snapshots": self.aborted_snapshots,
            "unreferenced_contents": self.unreferenced_contents,
        }


@dataclass
class CatalogEntry:
    id: int
    content_id: int | None
    path: str
    size: int
    mtime_ns: int
    inode: int
    quick_sig: str
    verification_state: str
    added_in: int
    removed_in: int | None

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "content_id": self.content_id,
            "path": self.path,
            "size": self.size,
            "mtime_ns": self.mtime_ns,
            "inode": self.inode,
            "quick_sig": self.quick_sig,
            "verification_state": self.verification_state,
            "added_in": self.added_in,
            "removed_in": self.removed_in,
        }


@dataclass(frozen=True)
class EntryView:
    path: str
    content_id: int | None
    size: int
    mtime_ns: int
    inode: int
    quick_sig: str
    verification_state: str


@dataclass
class ChangedEntry:
    before: EntryView
    after: EntryView

    def to_dict(self) -> dict[str, object]:
        return {"before": self.before.__dict__, "after": self.after.__dict__}


@dataclass
class CatalogDiff:
    left: int
    right: int
    added: list[EntryView] = field(default_factory=list)
    removed: list[EntryView] = field(default_factory=list)
    changed: list[ChangedEntry] = field(default_factory=list)
    added_count: int = 0
    removed_count: int = 0
    changed_count: int = 0

    def to_dict(self) -> dict[str, object]:
        return {
            "left": self.left,
            "right": self.right,
            "added_count": self.added_count,
            "removed_count": self.removed_count,
            "changed_count": self.changed_count,
            "added": [entry.__dict__ for entry in self.added],
            "removed": [entry.__dict__ for entry in self.removed],
            "changed": [entry.to_dict() for entry in self.changed],
        }


@dataclass(frozen=True)
class _FileMeta:
    path_key: str
    path_display: str
    size: int
    mtime_ns: int
    inode: int
    quick_sig: str
    verification_state: str


@dataclass(frozen=True)
class _ChangeRow:
    content_id: int | None
    path_key: str
    path_display: str
    size: int
    mtime_ns: int
    inode: int
    quick_sig: str
    verification_state: str


def catalog_path() -> Path:
    return Path(data_dir()) / "catalog.sqlite3"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _normalize_path(path: str | Path) -> str:
    try:
        return str(Path(path).expanduser().resolve())
    except OSError:
        return str(Path(path).expanduser())


def _norm_key(path: str | Path) -> str:
    return os.path.normcase(_normalize_path(path))


def _is_under_key(path_key: str, root_key: str) -> bool:
    candidate = os.path.normcase(path_key)
    root = os.path.normcase(root_key)
    try:
        return os.path.commonpath([candidate, root]) == root
    except ValueError:
        return False


def _under_any(path_key: str, root_keys: Sequence[str]) -> bool:
    return any(_is_under_key(path_key, root_key) for root_key in root_keys)


def _quick_sig(size: int, mtime_ns: int, inode: int) -> str:
    return f"{size}:{mtime_ns}:{inode}"


def _verification_state(mtime_ns: int, scan_started_ns: int) -> str:
    if mtime_ns >= scan_started_ns - RACY_WINDOW_NS:
        return "unverified"
    return "metadata"


def _connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = NORMAL")
    conn.executescript(SCHEMA)
    conn.execute(
        "INSERT INTO meta (key, value) VALUES ('schema_version', ?) ON CONFLICT(key) DO NOTHING",
        (SCHEMA_VERSION,),
    )
    conn.commit()
    return conn


class Catalog:
    def __init__(self, path: Path | None = None) -> None:
        self.path = Path(path) if path is not None else catalog_path()
        self.conn = _connect(self.path)

    def __enter__(self) -> Catalog:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def close(self) -> None:
        self.conn.close()

    def current_snapshot_id(self) -> int | None:
        row = self.conn.execute("SELECT snapshot_id FROM current_snapshot WHERE id = 1").fetchone()
        if row is None or row["snapshot_id"] is None:
            return None
        return int(row["snapshot_id"])

    def _set_current(self, snapshot_id: int, parent: int | None) -> None:
        if parent is None:
            try:
                self.conn.execute(
                    "INSERT INTO current_snapshot (id, snapshot_id) VALUES (1, ?)",
                    (snapshot_id,),
                )
            except sqlite3.IntegrityError as exc:
                raise CatalogConflict("Le pointeur courant a change.") from exc
            return
        cursor = self.conn.execute(
            "UPDATE current_snapshot SET snapshot_id = ? WHERE id = 1 AND snapshot_id = ?",
            (snapshot_id, parent),
        )
        if cursor.rowcount != 1:
            raise CatalogConflict("Le pointeur courant a change pendant le commit.")

    def _scan(
        self,
        roots: Sequence[str | Path],
        recursive: bool,
        prune: bool,
    ) -> tuple[list[_FileMeta], list[str], list[str]]:
        scan_started_ns = time.time_ns()
        files: list[_FileMeta] = []
        scope_roots: list[str] = []
        warnings: list[str] = []
        seen: set[str] = set()

        def add(path: Path) -> None:
            key = _normalize_path(path)
            if key in seen:
                return
            try:
                stat = path.stat()
            except OSError as exc:
                warnings.append(f"Stat impossible : {path} ({exc})")
                return
            seen.add(key)
            inode = int(getattr(stat, "st_ino", 0))
            mtime_ns = int(stat.st_mtime_ns)
            files.append(
                _FileMeta(
                    path_key=key,
                    path_display=key,
                    size=int(stat.st_size),
                    mtime_ns=mtime_ns,
                    inode=inode,
                    quick_sig=_quick_sig(int(stat.st_size), mtime_ns, inode),
                    verification_state=_verification_state(mtime_ns, scan_started_ns),
                )
            )

        for raw in roots:
            root = Path(raw).expanduser()
            if not root.exists():
                warnings.append(f"Introuvable : {root}")
                continue
            root_key = _normalize_path(root)
            if root_key not in scope_roots:
                scope_roots.append(root_key)
            if root.is_file():
                add(root)
                continue
            if not root.is_dir():
                warnings.append(f"Chemin ignore : {root}")
                continue

            def on_error(_exc: OSError) -> None:
                warnings.append(f"Lecture impossible : {_exc.filename}")

            for dirpath, dirnames, filenames in os.walk(
                root, topdown=True, followlinks=False, onerror=on_error
            ):
                if prune:
                    dirnames[:] = [name for name in dirnames if name not in PRUNE_DIRS]
                for name in filenames:
                    add(Path(dirpath) / name)
                if not recursive:
                    dirnames[:] = []

        files.sort(key=lambda item: item.path_key)
        return files, scope_roots, warnings

    def _active_in_scope(self, scope_roots: Sequence[str]) -> dict[str, sqlite3.Row]:
        keys = [_norm_key(root) for root in scope_roots]
        rows = self.conn.execute("SELECT * FROM entries WHERE removed_in IS NULL").fetchall()
        return {str(row["path_key"]): row for row in rows if _under_any(row["path_key"], keys)}

    def _content_hash(self, content_id: int | None) -> str | None:
        if content_id is None:
            return None
        row = self.conn.execute(
            "SELECT content_hash FROM contents WHERE id = ?", (content_id,)
        ).fetchone()
        return None if row is None else row["content_hash"]

    def _ensure_content(self, size: int, digest: str | None) -> int:
        stamp = _now()
        if digest is not None:
            row = self.conn.execute(
                "SELECT id FROM contents WHERE content_hash = ?", (digest,)
            ).fetchone()
            if row is not None:
                self.conn.execute(
                    "UPDATE contents SET last_seen = ? WHERE id = ?", (stamp, row["id"])
                )
                return int(row["id"])
            cursor = self.conn.execute(
                "INSERT INTO contents (content_hash, algorithm, size, first_seen, last_seen) "
                "VALUES (?, ?, ?, ?, ?)",
                (digest, hashing.algorithm(), size, stamp, stamp),
            )
            return int(cursor.lastrowid or 0)

        cursor = self.conn.execute(
            "INSERT INTO contents (content_hash, algorithm, size, first_seen, last_seen) "
            "VALUES (NULL, NULL, ?, ?, ?)",
            (size, stamp, stamp),
        )
        return int(cursor.lastrowid or 0)

    def _hash_meta(
        self, meta: _FileMeta, verify: bool, warnings: list[str]
    ) -> tuple[int | None, str]:
        if not verify:
            return self._ensure_content(meta.size, None), meta.verification_state
        try:
            digest = hashing.hash_file(meta.path_display)
        except OSError as exc:
            warnings.append(f"Hash impossible : {meta.path_display} ({exc})")
            return self._ensure_content(meta.size, None), "unverified"
        return self._ensure_content(meta.size, digest), "verified"

    def build_snapshot(
        self,
        roots: Sequence[str | Path],
        recursive: bool = True,
        verify: bool = False,
        prune: bool = True,
    ) -> CatalogStats:
        files, scope_roots, warnings = self._scan(roots, recursive=recursive, prune=prune)
        parent = self.current_snapshot_id()
        if not scope_roots:
            return CatalogStats(
                snapshot_id=parent,
                parent_id=parent,
                status="unchanged",
                scope_roots=[],
                warnings=warnings,
            )

        existing = self._active_in_scope(scope_roots)
        scanned = {meta.path_key: meta for meta in files}
        to_close: list[int] = []
        to_insert: list[_ChangeRow] = []
        added = updated = removed = unchanged = verified = 0

        for path, meta in scanned.items():
            old = existing.get(path)
            if old is None:
                content_id, state = self._hash_meta(meta, verify, warnings)
                if state == "verified":
                    verified += 1
                to_insert.append(
                    _ChangeRow(
                        content_id=content_id,
                        path_key=meta.path_key,
                        path_display=meta.path_display,
                        size=meta.size,
                        mtime_ns=meta.mtime_ns,
                        inode=meta.inode,
                        quick_sig=meta.quick_sig,
                        verification_state=state,
                    )
                )
                added += 1
                continue

            same_metadata = (
                int(old["size"]) == meta.size
                and int(old["mtime_ns"]) == meta.mtime_ns
                and int(old["inode"]) == meta.inode
            )
            content_id = int(old["content_id"]) if old["content_id"] is not None else None
            state = str(old["verification_state"])
            changed = not same_metadata

            if same_metadata and verify:
                try:
                    digest = hashing.hash_file(meta.path_display)
                except OSError as exc:
                    warnings.append(f"Hash impossible : {meta.path_display} ({exc})")
                    digest = None
                if digest is not None:
                    if self._content_hash(content_id) != digest:
                        content_id = self._ensure_content(meta.size, digest)
                        changed = True
                    if state != "verified":
                        state = "verified"
                        changed = True
                    if not changed:
                        verified += 1

            if not changed:
                unchanged += 1
                continue

            to_close.append(int(old["id"]))
            if content_id is None:
                content_id = self._ensure_content(meta.size, None)
            to_insert.append(
                _ChangeRow(
                    content_id=content_id,
                    path_key=meta.path_key,
                    path_display=meta.path_display,
                    size=meta.size,
                    mtime_ns=meta.mtime_ns,
                    inode=meta.inode,
                    quick_sig=meta.quick_sig,
                    verification_state=state,
                )
            )
            updated += 1

        for path, old in existing.items():
            if path not in scanned:
                to_close.append(int(old["id"]))
                removed += 1

        if not to_close and not to_insert:
            return CatalogStats(
                snapshot_id=parent,
                parent_id=parent,
                status="unchanged",
                scanned=len(files),
                unchanged=unchanged,
                verified=verified,
                scope_roots=scope_roots,
                warnings=warnings,
            )

        snapshot_id = self._commit(
            parent=parent,
            scope_roots=scope_roots,
            to_close=to_close,
            to_insert=to_insert,
            stats={
                "added": added,
                "updated": updated,
                "removed": removed,
                "unchanged": unchanged,
                "scanned": len(files),
            },
        )
        return CatalogStats(
            snapshot_id=snapshot_id,
            parent_id=parent,
            status="committed",
            created=True,
            scanned=len(files),
            added=added,
            updated=updated,
            removed=removed,
            unchanged=unchanged,
            verified=verified,
            scope_roots=scope_roots,
            warnings=warnings,
        )

    def _commit(
        self,
        parent: int | None,
        scope_roots: Sequence[str],
        to_close: Sequence[int],
        to_insert: Sequence[_ChangeRow],
        stats: dict[str, object],
        restored_from: int | None = None,
    ) -> int:
        stamp = _now()
        with self.conn:
            cursor = self.conn.execute(
                "INSERT INTO snapshots "
                "(parent_id, restored_from, status, created_at, committed_at, scope_roots, "
                "stats_json) VALUES (?, ?, 'building', ?, NULL, ?, '{}')",
                (parent, restored_from, stamp, json.dumps(list(scope_roots))),
            )
            snapshot_id = int(cursor.lastrowid or 0)
            if to_close:
                self.conn.executemany(
                    "UPDATE entries SET removed_in = ? WHERE id = ? AND removed_in IS NULL",
                    [(snapshot_id, entry_id) for entry_id in to_close],
                )
            if to_insert:
                self.conn.executemany(
                    "INSERT INTO entries (content_id, path_key, path_display, kind, size, "
                    "mtime_ns, inode, quick_sig, verification_state, added_in, removed_in) "
                    "VALUES (?, ?, ?, 'file', ?, ?, ?, ?, ?, ?, NULL)",
                    [
                        (
                            row.content_id,
                            row.path_key,
                            row.path_display,
                            row.size,
                            row.mtime_ns,
                            row.inode,
                            row.quick_sig,
                            row.verification_state,
                            snapshot_id,
                        )
                        for row in to_insert
                    ],
                )
            self.conn.execute(
                "UPDATE snapshots SET status = 'committed', committed_at = ?, stats_json = ? "
                "WHERE id = ?",
                (stamp, json.dumps(stats, ensure_ascii=False, sort_keys=True), snapshot_id),
            )
            self._set_current(snapshot_id, parent)
        return snapshot_id

    def hash_entries(
        self,
        roots: Sequence[str | Path] | None = None,
        verify: bool = True,
    ) -> CatalogStats:
        scope_roots = [_normalize_path(root) for root in roots] if roots else []
        keys = [_norm_key(root) for root in scope_roots]
        rows = self.conn.execute("SELECT * FROM entries WHERE removed_in IS NULL").fetchall()
        selected = [row for row in rows if not keys or _under_any(str(row["path_key"]), keys)]
        parent = self.current_snapshot_id()
        to_close: list[int] = []
        to_insert: list[_ChangeRow] = []
        updated = verified = 0
        warnings: list[str] = []

        for row in selected:
            path = str(row["path_display"])
            try:
                digest = hashing.hash_file(path)
            except OSError as exc:
                warnings.append(f"Hash impossible : {path} ({exc})")
                continue
            content_id = self._ensure_content(int(row["size"]), digest)
            changed = (
                row["content_id"] is None
                or int(row["content_id"]) != content_id
                or row["verification_state"] != "verified"
            )
            verified += 1
            if not changed:
                continue
            to_close.append(int(row["id"]))
            to_insert.append(
                _ChangeRow(
                    content_id=content_id,
                    path_key=str(row["path_key"]),
                    path_display=path,
                    size=int(row["size"]),
                    mtime_ns=int(row["mtime_ns"]),
                    inode=int(row["inode"]),
                    quick_sig=str(row["quick_sig"]),
                    verification_state="verified",
                )
            )
            updated += 1

        if not to_close:
            return CatalogStats(
                snapshot_id=parent,
                parent_id=parent,
                status="unchanged",
                scanned=len(selected),
                unchanged=len(selected) - updated,
                verified=verified,
                scope_roots=scope_roots,
                warnings=warnings,
            )

        snapshot_id = self._commit(
            parent=parent,
            scope_roots=scope_roots,
            to_close=to_close,
            to_insert=to_insert,
            stats={"updated": updated, "verified": verified, "scanned": len(selected)},
        )
        return CatalogStats(
            snapshot_id=snapshot_id,
            parent_id=parent,
            status="committed",
            created=True,
            scanned=len(selected),
            updated=updated,
            unchanged=len(selected) - updated,
            verified=verified,
            scope_roots=scope_roots,
            warnings=warnings,
        )

    def revert(self, target: int) -> CatalogStats:
        target_row = self.conn.execute("SELECT * FROM snapshots WHERE id = ?", (target,)).fetchone()
        if target_row is None:
            raise CatalogError(f"Snapshot introuvable : {target}")
        if target_row["status"] != "committed":
            raise CatalogError(f"Snapshot non commite : {target}")
        parent = self.current_snapshot_id()
        if parent is None:
            raise CatalogError("Aucun snapshot courant a restaurer.")
        stamp = _now()
        with self.conn:
            cursor = self.conn.execute(
                "INSERT INTO snapshots "
                "(parent_id, restored_from, status, created_at, committed_at, scope_roots, "
                "stats_json) VALUES (?, ?, 'building', ?, NULL, '[]', '{}')",
                (parent, target, stamp),
            )
            snapshot_id = int(cursor.lastrowid or 0)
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
            removed = int(
                self.conn.execute(
                    "SELECT COUNT(*) FROM revert_current c WHERE NOT EXISTS ("
                    "SELECT 1 FROM revert_target t WHERE t.path_key = c.path_key "
                    "AND t.content_id IS c.content_id AND t.size = c.size "
                    "AND t.mtime_ns = c.mtime_ns AND t.inode = c.inode "
                    "AND t.quick_sig = c.quick_sig "
                    "AND t.verification_state = c.verification_state)"
                ).fetchone()[0]
            )
            added = int(
                self.conn.execute(
                    "SELECT COUNT(*) FROM revert_target t WHERE NOT EXISTS ("
                    "SELECT 1 FROM revert_current c WHERE c.path_key = t.path_key "
                    "AND c.content_id IS t.content_id AND c.size = t.size "
                    "AND c.mtime_ns = t.mtime_ns AND c.inode = t.inode "
                    "AND c.quick_sig = t.quick_sig "
                    "AND c.verification_state = t.verification_state)"
                ).fetchone()[0]
            )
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
            self.conn.execute(
                "UPDATE snapshots SET status = 'committed', committed_at = ?, stats_json = ? "
                "WHERE id = ?",
                (
                    stamp,
                    json.dumps(
                        {"added": added, "removed": removed, "restored_from": target},
                        sort_keys=True,
                    ),
                    snapshot_id,
                ),
            )
            self._set_current(snapshot_id, parent)
        return CatalogStats(
            snapshot_id=snapshot_id,
            parent_id=parent,
            restored_from=target,
            status="committed",
            created=True,
            added=added,
            removed=removed,
        )

    def _visible(self, snapshot_id: int) -> dict[str, EntryView]:
        rows = self.conn.execute(
            "SELECT path_key, content_id, size, mtime_ns, inode, quick_sig, "
            "verification_state FROM entries "
            "WHERE added_in <= ? AND (removed_in IS NULL OR removed_in > ?)",
            (snapshot_id, snapshot_id),
        )
        return {
            str(row["path_key"]): EntryView(
                path=str(row["path_key"]),
                content_id=int(row["content_id"]) if row["content_id"] is not None else None,
                size=int(row["size"]),
                mtime_ns=int(row["mtime_ns"]),
                inode=int(row["inode"]),
                quick_sig=str(row["quick_sig"]),
                verification_state=str(row["verification_state"]),
            )
            for row in rows
        }

    def diff(
        self,
        left: int,
        right: int | None = None,
        limit: int = DEFAULT_LIMIT,
    ) -> CatalogDiff:
        if right is None:
            current = self.current_snapshot_id()
            if current is None:
                raise CatalogError("Aucun snapshot courant.")
            right = current
        left_rows = self._visible(left)
        right_rows = self._visible(right)
        added_paths = sorted(set(right_rows) - set(left_rows))
        removed_paths = sorted(set(left_rows) - set(right_rows))
        changed_paths = sorted(
            path for path in set(left_rows) & set(right_rows) if left_rows[path] != right_rows[path]
        )
        return CatalogDiff(
            left=left,
            right=right,
            added=[right_rows[path] for path in added_paths[:limit]],
            removed=[left_rows[path] for path in removed_paths[:limit]],
            changed=[
                ChangedEntry(before=left_rows[path], after=right_rows[path])
                for path in changed_paths[:limit]
            ],
            added_count=len(added_paths),
            removed_count=len(removed_paths),
            changed_count=len(changed_paths),
        )

    def get_snapshot(self, snapshot_id: int) -> Snapshot | None:
        row = self.conn.execute("SELECT * FROM snapshots WHERE id = ?", (snapshot_id,)).fetchone()
        return None if row is None else self._snapshot_from_row(row)

    def current_snapshot(self) -> Snapshot | None:
        current = self.current_snapshot_id()
        return None if current is None else self.get_snapshot(current)

    def _snapshot_from_row(self, row: sqlite3.Row) -> Snapshot:
        try:
            scope_roots = json.loads(row["scope_roots"])
        except (TypeError, ValueError):
            scope_roots = []
        try:
            stats = json.loads(row["stats_json"])
        except (TypeError, ValueError):
            stats = {}
        return Snapshot(
            id=int(row["id"]),
            parent_id=int(row["parent_id"]) if row["parent_id"] is not None else None,
            restored_from=(int(row["restored_from"]) if row["restored_from"] is not None else None),
            status=str(row["status"]),
            created_at=str(row["created_at"]),
            committed_at=str(row["committed_at"]) if row["committed_at"] is not None else None,
            scope_roots=list(scope_roots),
            stats=dict(stats),
        )

    def list_snapshots(self, limit: int = DEFAULT_LIMIT) -> list[Snapshot]:
        rows = self.conn.execute(
            "SELECT * FROM snapshots ORDER BY id DESC LIMIT ?", (max(1, limit),)
        ).fetchall()
        return [self._snapshot_from_row(row) for row in rows]

    def current_entries(
        self,
        limit: int | None = None,
        roots: Sequence[str | Path] | None = None,
    ) -> list[CatalogEntry]:
        rows = self.conn.execute(
            "SELECT * FROM entries WHERE removed_in IS NULL ORDER BY path_key"
        ).fetchall()
        keys = [_norm_key(root) for root in roots] if roots else []
        selected = [row for row in rows if not keys or _under_any(str(row["path_key"]), keys)]
        if limit is not None:
            selected = selected[: max(0, limit)]
        return [
            CatalogEntry(
                id=int(row["id"]),
                content_id=int(row["content_id"]) if row["content_id"] is not None else None,
                path=str(row["path_display"]),
                size=int(row["size"]),
                mtime_ns=int(row["mtime_ns"]),
                inode=int(row["inode"]),
                quick_sig=str(row["quick_sig"]),
                verification_state=str(row["verification_state"]),
                added_in=int(row["added_in"]),
                removed_in=int(row["removed_in"]) if row["removed_in"] is not None else None,
            )
            for row in selected
        ]

    def current_content_refs(
        self,
        roots: Sequence[str | Path] | None = None,
    ) -> dict[str, tuple[int | None, str | None]]:
        rows = self.conn.execute(
            "SELECT e.path_display, e.content_id, c.content_hash "
            "FROM entries e LEFT JOIN contents c ON c.id = e.content_id "
            "WHERE e.removed_in IS NULL ORDER BY e.path_key"
        ).fetchall()
        keys = [_norm_key(root) for root in roots] if roots else []
        selected = [row for row in rows if not keys or _under_any(str(row["path_display"]), keys)]
        return {
            str(row["path_display"]): (
                int(row["content_id"]) if row["content_id"] is not None else None,
                str(row["content_hash"]) if row["content_hash"] is not None else None,
            )
            for row in selected
        }

    def gc(self) -> CatalogGC:
        with self.conn:
            aborted = self.conn.execute(
                "DELETE FROM snapshots WHERE status = 'aborted' "
                "AND id != COALESCE((SELECT snapshot_id FROM current_snapshot WHERE id = 1), -1) "
                "AND NOT EXISTS (SELECT 1 FROM snapshots child "
                "WHERE child.parent_id = snapshots.id "
                "OR child.restored_from = snapshots.id) "
                "AND NOT EXISTS (SELECT 1 FROM entries "
                "WHERE added_in = snapshots.id OR removed_in = snapshots.id)"
            ).rowcount
            contents = self.conn.execute(
                "DELETE FROM contents WHERE id NOT IN "
                "(SELECT content_id FROM entries WHERE content_id IS NOT NULL)"
            ).rowcount
        return CatalogGC(
            aborted_snapshots=max(0, aborted),
            unreferenced_contents=max(0, contents),
        )

    def content_hash(self, content_id: int | None) -> str | None:
        return self._content_hash(content_id)
