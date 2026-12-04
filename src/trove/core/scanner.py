"""Read-only inventory of directories: sizes, categories, big files, caches."""

from __future__ import annotations

import os
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from trove.core.categories import category_for_suffix

# Directories we never descend into during a normal scan (recorded, then pruned).
PRUNE_DIRS = {
    "node_modules",
    ".git",
    ".venv",
    "venv",
    "__pycache__",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".cache",
}

BIG_FILE_BYTES = 100 * 1024 * 1024


def dir_size(path: str | Path) -> tuple[int, int]:
    """Return (total_bytes, file_count) for a directory, best-effort."""
    total = 0
    files = 0
    for dirpath, _dirnames, filenames in os.walk(path, followlinks=False):
        for name in filenames:
            try:
                total += os.path.getsize(os.path.join(dirpath, name))
                files += 1
            except OSError:
                continue
    return total, files


@dataclass
class Stat:
    count: int = 0
    size: int = 0

    def add(self, size: int) -> None:
        self.count += 1
        self.size += size

    def to_dict(self) -> dict[str, int]:
        return {"count": self.count, "size": self.size}


@dataclass
class FileEntry:
    path: str
    size: int


@dataclass
class SpecialDir:
    path: str
    name: str
    size: int
    files: int


@dataclass
class ScanResult:
    roots: list[str]
    total_files: int = 0
    total_dirs: int = 0
    total_size: int = 0
    errors: int = 0
    by_category: dict[str, Stat] = field(default_factory=dict)
    by_extension: dict[str, Stat] = field(default_factory=dict)
    big_files: list[FileEntry] = field(default_factory=list)
    special_dirs: list[SpecialDir] = field(default_factory=list)

    def to_dict(self) -> dict[str, object]:
        return {
            "roots": self.roots,
            "total_files": self.total_files,
            "total_dirs": self.total_dirs,
            "total_size": self.total_size,
            "errors": self.errors,
            "by_category": {k: v.to_dict() for k, v in self.by_category.items()},
            "by_extension": {
                k: v.to_dict()
                for k, v in sorted(
                    self.by_extension.items(), key=lambda kv: kv[1].size, reverse=True
                )
            },
            "big_files": [{"path": f.path, "size": f.size} for f in self.big_files],
            "special_dirs": [
                {"path": d.path, "name": d.name, "size": d.size, "files": d.files}
                for d in self.special_dirs
            ],
        }


def scan_roots(
    roots: Sequence[str | Path],
    big_threshold: int = BIG_FILE_BYTES,
    prune: bool = True,
) -> ScanResult:
    result = ScanResult(roots=[str(r) for r in roots])
    cats: dict[str, Stat] = {}
    exts: dict[str, Stat] = {}

    def on_error(_exc: OSError) -> None:
        result.errors += 1

    for root in roots:
        root_path = Path(root)
        if not root_path.exists():
            result.errors += 1
            continue
        for dirpath, dirnames, filenames in os.walk(
            root_path, topdown=True, followlinks=False, onerror=on_error
        ):
            if prune:
                keep: list[str] = []
                for name in dirnames:
                    if name in PRUNE_DIRS:
                        full = Path(dirpath) / name
                        size, files = dir_size(full)
                        result.special_dirs.append(SpecialDir(str(full), name, size, files))
                    else:
                        keep.append(name)
                dirnames[:] = keep

            result.total_dirs += len(dirnames)
            for name in filenames:
                full = Path(dirpath) / name
                try:
                    size = full.stat().st_size
                except OSError:
                    result.errors += 1
                    continue
                result.total_files += 1
                result.total_size += size
                ext = full.suffix.lower() or "(none)"
                exts.setdefault(ext, Stat()).add(size)
                category = category_for_suffix(ext)
                cats.setdefault(category, Stat()).add(size)
                if size >= big_threshold:
                    result.big_files.append(FileEntry(str(full), size))

    result.by_category = dict(sorted(cats.items(), key=lambda kv: kv[1].size, reverse=True))
    result.by_extension = dict(sorted(exts.items(), key=lambda kv: kv[1].size, reverse=True))
    result.big_files.sort(key=lambda f: f.size, reverse=True)
    result.special_dirs.sort(key=lambda d: d.size, reverse=True)
    return result
