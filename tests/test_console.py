"""UTF-8 stream hardening tests for the shared console module."""

from __future__ import annotations

import io
import sys

from trove.core.console import _prepare_utf8


def test_prepare_utf8_makes_cp1252_stream_safe(monkeypatch):
    raw = io.BytesIO()
    stream = io.TextIOWrapper(raw, encoding="cp1252", errors="strict")
    monkeypatch.setattr(sys, "stdout", stream)

    _prepare_utf8()

    stream.write("مرحبا")
    stream.flush()
    assert raw.getvalue()
    assert raw.getvalue().decode("utf-8") == "مرحبا"


def test_prepare_utf8_tolerates_stream_without_reconfigure(monkeypatch):
    class _Plain:
        def __init__(self) -> None:
            self.data: list[str] = []

        def write(self, text: str) -> int:
            self.data.append(text)
            return len(text)

    monkeypatch.setattr(sys, "stdout", _Plain())
    monkeypatch.setattr(sys, "stderr", _Plain())

    _prepare_utf8()
