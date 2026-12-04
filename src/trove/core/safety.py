"""Safety helpers: path expansion, containment checks and danger guards.

Nothing destructive may run without passing these guards, and the CLI defaults
to a dry-run proposal that the user must explicitly apply.
"""

from __future__ import annotations

import os
from pathlib import Path

HOME = Path.home()


def expand_roots(paths: list[str] | None) -> list[Path]:
    """Expand ``~`` / env vars, de-duplicate and keep existing directories."""
    if not paths:
        return []
    seen: set[str] = set()
    roots: list[Path] = []
    for raw in paths:
        expanded = os.path.expandvars(os.path.expanduser(str(raw)))
        path = Path(expanded)
        key = str(path.resolve()) if path.exists() else str(path)
        if key in seen:
            continue
        seen.add(key)
        roots.append(path)
    return roots


def is_under(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except (ValueError, OSError):
        return False


def is_dangerous(path: str | Path) -> bool:
    """Refuse to act on anchors that could wipe a whole drive or profile."""
    try:
        resolved = Path(path).resolve()
    except OSError:
        return True
    if resolved == HOME:
        return True
    if resolved.parent == resolved:  # filesystem root
        return True
    # bare Windows drive like C:\
    return bool(resolved.drive and resolved == Path(resolved.drive + os.sep))


def within_any(path: Path, roots: list[Path]) -> bool:
    return any(is_under(path, root) for root in roots)
