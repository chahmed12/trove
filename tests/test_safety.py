"""Safety guards that gate destructive operations."""

from __future__ import annotations

from pathlib import Path

from trove.core import safety


def test_is_dangerous_home_and_anchor():
    assert safety.is_dangerous(Path.home())
    assert safety.is_dangerous(Path(Path.home().anchor))


def test_is_under_and_within_any(tmp_path):
    child = tmp_path / "sub" / "a.txt"
    child.parent.mkdir()
    child.write_text("x")

    assert safety.is_under(child, tmp_path)
    assert not safety.is_under(tmp_path, child)
    assert safety.within_any(child, [tmp_path / "other", tmp_path])
    assert not safety.within_any(child, [tmp_path / "other"])


def test_expand_roots_dedupes(tmp_path):
    roots = safety.expand_roots([str(tmp_path), str(tmp_path)])
    assert roots == [tmp_path]
