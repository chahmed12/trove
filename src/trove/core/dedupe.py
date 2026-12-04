"""Byte-verified duplicate detection (size prefilter, then full content hash).

Duplicates are only ever *proposed*: the CLI shows each group, picks a keeper,
and moves the other copies to the OS trash only on explicit confirmation.
"""

from __future__ import annotations

import os
import stat
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from trove.core import cleaner
from trove.core.hashing import hash_file
from trove.core.scanner import PRUNE_DIRS

KEEP_POLICIES = ("oldest", "newest", "shortest", "first")


@dataclass
class DuplicateGroup:
    size: int
    digest: str
    files: list[str]

    @property
    def wasted(self) -> int:
        return self.size * (len(self.files) - 1)

    def to_dict(self) -> dict[str, object]:
        return {"size": self.size, "digest": self.digest, "files": self.files}


@dataclass
class DedupeReport:
    scanned: int = 0
    hashed: int = 0
    errors: int = 0
    groups: list[DuplicateGroup] = field(default_factory=list)

    def wasted(self) -> int:
        return sum(group.wasted for group in self.groups)

    @property
    def duplicate_files(self) -> int:
        return sum(len(group.files) - 1 for group in self.groups)

    def to_dict(self) -> dict[str, object]:
        return {
            "scanned": self.scanned,
            "hashed": self.hashed,
            "errors": self.errors,
            "wasted": self.wasted(),
            "duplicate_files": self.duplicate_files,
            "groups": [group.to_dict() for group in self.groups],
        }


def find_duplicates(
    roots: Sequence[str | Path],
    min_size: int = 1,
    prune: bool = True,
) -> DedupeReport:
    report = DedupeReport()
    by_size: dict[int, list[Path]] = {}
    seen_paths: set[str] = set()

    for root in roots:
        root_path = Path(root)
        if not root_path.exists():
            report.errors += 1
            continue
        for dirpath, dirnames, filenames in os.walk(root_path, topdown=True, followlinks=False):
            if prune:
                dirnames[:] = [name for name in dirnames if name not in PRUNE_DIRS]
            for name in filenames:
                full = Path(dirpath) / name
                try:
                    info = full.lstat()
                except OSError:
                    report.errors += 1
                    continue
                if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
                    continue
                if info.st_size < min_size:
                    continue
                try:
                    key = str(full.resolve())
                except OSError:
                    key = str(full)
                if key in seen_paths:
                    continue
                seen_paths.add(key)
                report.scanned += 1
                by_size.setdefault(info.st_size, []).append(full)

    for size, files in by_size.items():
        if len(files) < 2:
            continue
        seen_inodes: set[tuple[int, int]] = set()
        by_digest: dict[str, list[str]] = {}
        for path in files:
            try:
                info = path.stat()
            except OSError:
                report.errors += 1
                continue
            inode = (info.st_dev, info.st_ino)
            if inode in seen_inodes:
                continue
            seen_inodes.add(inode)
            try:
                digest = hash_file(path)
            except OSError:
                report.errors += 1
                continue
            report.hashed += 1
            by_digest.setdefault(digest, []).append(str(path))
        for digest, paths in by_digest.items():
            if len(paths) > 1:
                report.groups.append(DuplicateGroup(size=size, digest=digest, files=sorted(paths)))

    report.groups.sort(key=lambda group: group.wasted, reverse=True)
    return report


def _mtime(path: str) -> float | None:
    try:
        return Path(path).stat().st_mtime
    except OSError:
        return None


def choose_keeper(group: DuplicateGroup, policy: str = "oldest") -> str:
    files = group.files
    if policy == "shortest":
        return min(files, key=lambda path: (len(path), path))
    if policy in {"oldest", "newest"}:
        timestamped = [(stamp, path) for path in files if (stamp := _mtime(path)) is not None]
        if timestamped:
            return (min if policy == "oldest" else max)(timestamped)[1]
    return min(files)


def build_candidates(
    groups: Sequence[DuplicateGroup],
    keep: str = "oldest",
) -> list[cleaner.Candidate]:
    candidates: list[cleaner.Candidate] = []
    for group in groups:
        keeper = choose_keeper(group, keep)
        category = f"duplicate:{group.digest[:8]}"
        for path in group.files:
            if path == keeper:
                continue
            candidates.append(
                cleaner.Candidate(path=path, category=category, size=group.size, files=1)
            )
    return candidates
