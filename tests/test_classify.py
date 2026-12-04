"""Classification tests."""

from __future__ import annotations

from trove.core.classify import classify_directory


def test_classify_buckets(tmp_path):
    (tmp_path / "a.pdf").write_bytes(b"x" * 5)
    (tmp_path / "b.jpg").write_bytes(b"x" * 7)
    (tmp_path / "c.unknownext").write_bytes(b"x" * 3)
    buckets = classify_directory(tmp_path, samples=5)
    assert buckets["pdf"].count == 1
    assert buckets["image"].count == 1
    assert buckets["other"].count == 1
    assert "a.pdf" in buckets["pdf"].samples


def test_classify_prunes_caches(tmp_path):
    (tmp_path / "__pycache__").mkdir()
    (tmp_path / "__pycache__" / "junk.pyc").write_bytes(b"x")
    (tmp_path / "real.py").write_bytes(b"print(1)")
    buckets = classify_directory(tmp_path)
    assert "other" not in buckets or buckets["other"].count == 0
    assert buckets["code"].count == 1
