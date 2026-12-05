"""Reversible archive: move files/dirs to a destination with a JSON manifest.

Every archive session keeps a manifest both in the user data dir and inside the
session folder. ``restore`` replays it in reverse; ``undo`` simply restores the
most recent session.
"""

from __future__ import annotations

import contextlib
import json
import secrets
import shutil
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from trove.core.config import data_dir
from trove.core.safety import is_dangerous, is_under
from trove.core.scanner import dir_size

ARCHIVE_SUBDIR = "trove-archive"
MANIFESTS_SUBDIR = "manifests"

MoveFn = Callable[[str, str], object]
TrashFn = Callable[[str], None]


def manifests_dir() -> Path:
    return Path(data_dir()) / MANIFESTS_SUBDIR


def session_dir(dest: str | Path, session_id: str) -> Path:
    return Path(dest) / ARCHIVE_SUBDIR / session_id


@dataclass
class ArchiveEntry:
    original: str
    archived: str
    size: int

    def to_dict(self) -> dict[str, object]:
        return {"original": self.original, "archived": self.archived, "size": self.size}

    @classmethod
    def from_dict(cls, data: dict) -> ArchiveEntry:
        return cls(
            original=str(data["original"]),
            archived=str(data["archived"]),
            size=int(data["size"]),
        )


@dataclass
class ArchiveManifest:
    id: str
    created: str
    dest: str
    entries: list[ArchiveEntry] = field(default_factory=list)

    def total_size(self) -> int:
        return sum(entry.size for entry in self.entries)

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "created": self.created,
            "dest": self.dest,
            "total_size": self.total_size(),
            "entries": [entry.to_dict() for entry in self.entries],
        }

    @classmethod
    def from_dict(cls, data: dict) -> ArchiveManifest:
        return cls(
            id=str(data["id"]),
            created=str(data["created"]),
            dest=str(data["dest"]),
            entries=[ArchiveEntry.from_dict(item) for item in data.get("entries", [])],
        )


def _new_id() -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    return f"{stamp}-{secrets.token_hex(3)}"


def new_session_id() -> str:
    """Return a fresh, sortable session identifier (archive or organize)."""
    return _new_id()


def _dump(manifest: ArchiveManifest) -> str:
    return json.dumps(manifest.to_dict(), indent=2, ensure_ascii=False)


def _write(path: Path, manifest: ArchiveManifest) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_dump(manifest), encoding="utf-8")


def save_manifest(manifest: ArchiveManifest) -> Path:
    target = manifests_dir() / f"{manifest.id}.json"
    _write(target, manifest)
    return target


def load_manifest(session_id: str) -> ArchiveManifest | None:
    target = manifests_dir() / f"{session_id}.json"
    if not target.exists():
        return None
    try:
        return ArchiveManifest.from_dict(json.loads(target.read_text(encoding="utf-8")))
    except (OSError, ValueError, KeyError):
        return None


def list_manifests() -> list[ArchiveManifest]:
    folder = manifests_dir()
    if not folder.exists():
        return []
    manifests: list[ArchiveManifest] = []
    for path in folder.glob("*.json"):
        try:
            manifests.append(
                ArchiveManifest.from_dict(json.loads(path.read_text(encoding="utf-8")))
            )
        except (OSError, ValueError, KeyError):
            continue
    manifests.sort(key=lambda manifest: manifest.created, reverse=True)
    return manifests


def latest_manifest() -> ArchiveManifest | None:
    manifests = list_manifests()
    return manifests[0] if manifests else None


def _path_size(path: Path) -> int:
    if path.is_file():
        try:
            return path.stat().st_size
        except OSError:
            return 0
    size, _files = dir_size(path)
    return size


def plan_sources(
    paths: Sequence[str | Path],
    dest: str | Path,
) -> tuple[list[tuple[Path, int]], list[tuple[str, str]]]:
    dest_path = Path(dest).expanduser()
    data_path = Path(data_dir())
    items: list[tuple[Path, int]] = []
    skipped: list[tuple[str, str]] = []
    seen: set[str] = set()

    for raw in paths:
        source = Path(raw).expanduser()
        if not source.exists():
            skipped.append((str(source), "introuvable"))
            continue
        try:
            key = str(source.resolve())
        except OSError:
            key = str(source)
        if key in seen:
            continue
        seen.add(key)
        if is_dangerous(source):
            skipped.append((str(source), "chemin dangereux"))
            continue
        if is_under(dest_path, source) or is_under(source, dest_path):
            skipped.append((str(source), "conflit avec la destination"))
            continue
        if is_under(source, data_path) or is_under(data_path, source):
            skipped.append((str(source), "donnees trove"))
            continue
        items.append((source, _path_size(source)))

    return items, skipped


def archive_items(
    items: Sequence[tuple[Path, int]],
    dest: str | Path,
    session_id: str | None = None,
    move: MoveFn = shutil.move,
) -> tuple[ArchiveManifest, list[tuple[str, str]]]:
    dest_path = Path(dest).expanduser().resolve()
    sid = session_id or _new_id()
    session = session_dir(dest_path, sid)
    session.mkdir(parents=True, exist_ok=True)

    entries: list[ArchiveEntry] = []
    failures: list[tuple[str, str]] = []
    for index, (source, size) in enumerate(items, start=1):
        target = session / f"{index:04d}_{source.name}"
        try:
            move(str(source), str(target))
        except OSError as exc:
            failures.append((str(source), str(exc)))
            continue
        entries.append(ArchiveEntry(original=str(source), archived=str(target), size=size))

    manifest = ArchiveManifest(
        id=sid,
        created=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        dest=str(dest_path),
        entries=entries,
    )
    if entries:
        save_manifest(manifest)
        _write(session / "manifest.json", manifest)
    else:
        with contextlib.suppress(OSError):
            session.rmdir()
    return manifest, failures


def _cleanup(manifest: ArchiveManifest) -> None:
    stored = manifests_dir() / f"{manifest.id}.json"
    if stored.exists():
        with contextlib.suppress(OSError):
            stored.unlink()
    session = session_dir(manifest.dest, manifest.id)
    copy = session / "manifest.json"
    if copy.exists():
        with contextlib.suppress(OSError):
            copy.unlink()
    with contextlib.suppress(OSError):
        session.rmdir()


def restore(
    manifest: ArchiveManifest,
    overwrite: bool = False,
    trash: TrashFn | None = None,
    move: MoveFn = shutil.move,
) -> tuple[int, list[tuple[str, str]]]:
    trash_fn = trash
    if trash_fn is None and overwrite:
        from send2trash import send2trash

        trash_fn = send2trash

    done = 0
    failures: list[tuple[str, str]] = []
    for entry in manifest.entries:
        source = Path(entry.archived)
        target = Path(entry.original)
        if not source.exists():
            if target.exists():
                continue  # already restored earlier
            failures.append((entry.original, "archive introuvable"))
            continue
        if target.exists():
            if not overwrite:
                failures.append((entry.original, "destination existe deja"))
                continue
            try:
                assert trash_fn is not None
                trash_fn(str(target))
            except Exception as exc:  # noqa: BLE001 - report per-item failure
                failures.append((entry.original, f"remplacement impossible: {exc}"))
                continue
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            move(str(source), str(target))
        except OSError as exc:
            failures.append((entry.original, str(exc)))
            continue
        done += 1

    if not failures:
        _cleanup(manifest)
    return done, failures
