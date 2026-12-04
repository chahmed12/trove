"""Content hashing for byte-verified operations.

Uses BLAKE3 when the optional ``files`` extra is installed, otherwise falls back
to SHA-256 from the standard library so dedupe always works out of the box.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

CHUNK_SIZE = 1024 * 1024


def _make_hasher() -> Any:
    try:
        from blake3 import blake3
    except ImportError:  # pragma: no cover - depends on optional extra
        return hashlib.sha256()
    return blake3()


def algorithm() -> str:
    try:
        import blake3  # noqa: F401
    except ImportError:
        return "sha256"
    return "blake3"


def hash_file(path: str | Path) -> str:
    hasher = _make_hasher()
    with open(path, "rb") as handle:
        while chunk := handle.read(CHUNK_SIZE):
            hasher.update(chunk)
    return hasher.hexdigest()
