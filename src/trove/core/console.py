"""Shared Rich console instances on a UTF-8 safe output path.

Windows consoles often default to a legacy code page (cp1252/cp437) that cannot
encode Arabic or other non-Latin filenames. We switch the standard streams and
the console code page to UTF-8 so ``trove`` never crashes on such names.
"""

from __future__ import annotations

import contextlib
import ctypes
import sys

from rich.console import Console


def _prepare_utf8() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        with contextlib.suppress(ValueError, OSError):
            reconfigure(encoding="utf-8", errors="replace")

    if sys.platform == "win32":
        windll = getattr(ctypes, "windll", None)
        if windll is None:
            return
        with contextlib.suppress(AttributeError, OSError):
            windll.kernel32.SetConsoleOutputCP(65001)
            windll.kernel32.SetConsoleCP(65001)


_prepare_utf8()

console = Console()
err_console = Console(stderr=True)
