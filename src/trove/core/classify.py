"""Classify a directory's files into human categories (type-based, no AI)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from trove.core.categories import category_for_suffix
from trove.core.scanner import PRUNE_DIRS


@dataclass
class Bucket:
    category: str
    count: int = 0
    size: int = 0
    samples: list[str] = field(default_factory=list)

    def add(self, path: Path, size: int, max_samples: int) -> None:
        self.count += 1
        self.size += size
        if len(self.samples) < max_samples:
            self.samples.append(path.name)


def classify_directory(root: str | Path, samples: int = 5, prune: bool = True) -> dict[str, Bucket]:
    buckets: dict[str, Bucket] = {}
    root_path = Path(root)

    for dirpath, dirnames, filenames in os.walk(root_path, topdown=True, followlinks=False):
        if prune:
            dirnames[:] = [d for d in dirnames if d not in PRUNE_DIRS]
        for name in filenames:
            full = Path(dirpath) / name
            try:
                size = full.stat().st_size
            except OSError:
                continue
            category = category_for_suffix(full.suffix)
            bucket = buckets.setdefault(category, Bucket(category))
            bucket.add(full, size, samples)

    return dict(sorted(buckets.items(), key=lambda kv: kv[1].size, reverse=True))
