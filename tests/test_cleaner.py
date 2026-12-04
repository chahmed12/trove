"""Cleaner candidate detection and apply-with-fake-trash."""

from __future__ import annotations

from pathlib import Path

from trove.core import cleaner


def _tree(tmp_path):
    (tmp_path / "__pycache__").mkdir()
    (tmp_path / "__pycache__" / "x.pyc").write_bytes(b"x" * 4)
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "node_modules").mkdir()
    (proj / "node_modules" / "pkg.js").write_bytes(b"x" * 8)
    (proj / ".pytest_cache").mkdir()
    (proj / ".pytest_cache" / "s").write_bytes(b"x" * 2)


def test_find_default_categories(tmp_path):
    _tree(tmp_path)
    candidates = cleaner.find_candidates([tmp_path], ["pycache"])
    assert [c.category for c in candidates] == ["pycache"]


def test_find_with_node_modules(tmp_path):
    _tree(tmp_path)
    candidates = cleaner.find_candidates([tmp_path], ["pycache", "node_modules", "pytest_cache"])
    categories = {c.category for c in candidates}
    assert categories == {"pycache", "node_modules", "pytest_cache"}


def test_apply_uses_injected_trash(tmp_path):
    _tree(tmp_path)
    candidates = cleaner.find_candidates([tmp_path], ["pycache"])
    trashed: list[str] = []
    recorded: list[str] = []
    done, freed, failures = cleaner.apply(
        candidates,
        trash=lambda p: trashed.append(p),
        on_done=lambda c: recorded.append(c.path),
    )
    assert done == 1
    assert freed == 4
    assert not failures
    assert trashed == recorded


def test_apply_refuses_dangerous_path():
    home = cleaner.Candidate(path=str(Path.home()), category="pycache", size=1, files=0)
    done, freed, failures = cleaner.apply([home], trash=lambda p: None)
    assert done == 0
    assert freed == 0
    assert failures and "dangerous" in failures[0][1]
