"""Banner rendering and guard-rail tests."""

from __future__ import annotations

import io

from rich.console import Console

from trove.core.banner import print_banner


def _tty_console() -> Console:
    return Console(file=io.StringIO(), force_terminal=True, width=120, color_system="truecolor")


def test_banner_prints_on_terminal(monkeypatch):
    monkeypatch.delenv("TROVE_NO_BANNER", raising=False)
    console = _tty_console()
    print_banner("9.9.9", console)
    output = console.file.getvalue()
    assert "local file vault" in output
    assert "v9.9.9" in output


def test_banner_silent_when_redirected():
    stream = io.StringIO()
    console = Console(file=stream, force_terminal=False)
    print_banner("1.0.0", console)
    assert stream.getvalue() == ""


def test_banner_silent_with_env(monkeypatch):
    monkeypatch.setenv("TROVE_NO_BANNER", "1")
    console = _tty_console()
    print_banner("1.0.0", console)
    assert console.file.getvalue() == ""
