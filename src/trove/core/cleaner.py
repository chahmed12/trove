"""Find and trash regenerable cache/build directories (dry-run friendly)."""

from __future__ import annotations

import os
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from trove.core.safety import is_dangerous
from trove.core.scanner import dir_size

NAME_CATEGORIES: dict[str, set[str]] = {
    "pycache": {"__pycache__"},
    "pytest_cache": {".pytest_cache"},
    "mypy_cache": {".mypy_cache"},
    "ruff_cache": {".ruff_cache"},
    "node_modules": {"node_modules"},
    "build": {"build"},
    "dist": {"dist"},
}

DEFAULT_CATEGORIES = ["pycache", "pytest_cache", "mypy_cache", "ruff_cache", "egg_info"]
ALL_CATEGORIES = [*NAME_CATEGORIES, "egg_info"]


@dataclass
class Candidate:
    path: str
    category: str
    size: int
    files: int


def find_candidates(roots: Sequence[str | Path], categories: list[str]) -> list[Candidate]:
    selected_names: set[str] = set()
    for wanted in categories:
        selected_names |= NAME_CATEGORIES.get(wanted, set())
    want_egg = "egg_info" in categories

    results: list[Candidate] = []
    for root in roots:
        root_path = Path(root)
        if not root_path.exists():
            continue
        for dirpath, dirnames, _filenames in os.walk(root_path, topdown=True, followlinks=False):
            keep: list[str] = []
            for name in dirnames:
                full = Path(dirpath) / name
                matched: str | None = None
                if name in selected_names:
                    matched = next(
                        (c for c in categories if name in NAME_CATEGORIES.get(c, set())),
                        None,
                    )
                elif want_egg and name.endswith(".egg-info"):
                    matched = "egg_info"
                if matched:
                    size, files = dir_size(full)
                    results.append(Candidate(str(full), matched, size, files))
                else:
                    keep.append(name)
            dirnames[:] = keep

    results.sort(key=lambda c: c.size, reverse=True)
    return results


def apply(
    candidates: list[Candidate],
    trash: Callable[[str], None] | None = None,
    on_done: Callable[[Candidate], None] | None = None,
) -> tuple[int, int, list[tuple[str, str]]]:
    """Move candidates to the OS trash. Returns (done, freed_bytes, failures)."""
    if trash is None:
        from send2trash import send2trash

        trash_fn: Callable[[str], None] = send2trash
    else:
        trash_fn = trash

    freed = 0
    done = 0
    failures: list[tuple[str, str]] = []
    for candidate in candidates:
        if is_dangerous(candidate.path):
            failures.append((candidate.path, "refused: dangerous path"))
            continue
        try:
            trash_fn(candidate.path)
        except Exception as exc:  # noqa: BLE001 - report any trash failure per item
            failures.append((candidate.path, str(exc)))
            continue
        done += 1
        freed += candidate.size
        if on_done is not None:
            on_done(candidate)
    return done, freed, failures
