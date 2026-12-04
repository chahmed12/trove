"""Scanner inventory tests on a temporary tree."""

from __future__ import annotations

from trove.core.scanner import scan_roots


def _tree(tmp_path):
    (tmp_path / "a.txt").write_bytes(b"x" * 10)
    (tmp_path / "b").mkdir()
    (tmp_path / "b" / "c.mp4").write_bytes(b"x" * 100)
    (tmp_path / "__pycache__").mkdir()
    (tmp_path / "__pycache__" / "x.pyc").write_bytes(b"x" * 20)


def test_scan_prunes_and_records_special(tmp_path):
    _tree(tmp_path)
    result = scan_roots([tmp_path], big_threshold=50)
    assert result.total_files == 2
    assert result.by_category["video"].count == 1
    assert result.by_category["document"].count == 1
    assert [f.path for f in result.big_files] == [str(tmp_path / "b" / "c.mp4")]
    assert len(result.special_dirs) == 1
    assert result.special_dirs[0].name == "__pycache__"
    assert result.special_dirs[0].size == 20


def test_scan_no_prune_counts_everything(tmp_path):
    _tree(tmp_path)
    result = scan_roots([tmp_path], big_threshold=50, prune=False)
    assert result.total_files == 3
    assert result.special_dirs == []


def test_scan_extension_stats(tmp_path):
    _tree(tmp_path)
    result = scan_roots([tmp_path])
    assert ".mp4" in result.by_extension
    assert result.by_extension[".mp4"].count == 1


def test_scan_missing_root_counts_error(tmp_path):
    result = scan_roots([tmp_path / "nope"])
    assert result.errors >= 1
    assert result.total_files == 0


def test_to_dict_is_serialisable(tmp_path):
    import json

    _tree(tmp_path)
    result = scan_roots([tmp_path], big_threshold=50)
    data = json.loads(json.dumps(result.to_dict()))
    assert data["total_files"] == 2
    assert data["by_category"]["video"]["count"] == 1
