"""Startup banner for the trove CLI.

Shown only on a real terminal and only for a bare ``trove`` invocation, so it
never pollutes redirected output or scripts. Disable it with ``TROVE_NO_BANNER``
or ``trove --quiet``.
"""

from __future__ import annotations

import os

from rich.console import Console
from rich.text import Text

from trove.core.console import console as _default_console

LOGO = """\
████████╗██████╗  ██████╗ ██╗   ██╗███████╗
╚══██╔══╝██╔══██╗██╔═══██╗██║   ██║██╔════╝
   ██║   ██████╔╝██║   ██║██║   ██║█████╗
   ██║   ██╔══██╗██║   ██║╚██╗ ██╔╝██╔══╝
   ██║   ██║  ██║╚██████╔╝ ╚████╔╝ ███████╗
   ╚═╝   ╚═╝  ╚═╝ ╚═════╝   ╚═══╝  ╚══════╝"""

TAGLINE = "local file vault  ·  triage  ·  dedupe  ·  OCR ara/fra/eng  ·  local AI"

GOLD = (255, 214, 102)
EMBER = (255, 112, 67)


def _gradient(
    text: str,
    start: tuple[int, int, int] = GOLD,
    end: tuple[int, int, int] = EMBER,
) -> Text:
    lines = [line.rstrip() for line in text.splitlines()]
    width = max((len(line) for line in lines), default=1)
    out = Text()
    for line in lines:
        for index, char in enumerate(line):
            ratio = index / max(width - 1, 1)
            r, g, b = (round(s + (e - s) * ratio) for s, e in zip(start, end, strict=False))
            out.append(char, style=f"bold rgb({r},{g},{b})")
        out.append("\n")
    return out


def print_banner(version: str, console: Console | None = None) -> None:
    target = console or _default_console
    if not target.is_terminal or os.environ.get("TROVE_NO_BANNER"):
        return
    target.print()
    target.print(_gradient(LOGO))
    target.print(Text(f"  {TAGLINE}", style="dim"), highlight=False)
    target.print(
        Text(f"  v{version}  ·  nothing leaves your machine\n", style="dim"),
        highlight=False,
    )
