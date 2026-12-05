"""Tests for byte-verified duplicate detection."""

from __future__ import annotations

import os

import pytest

from trove.core import dedupe


def _write(path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def test_find_duplicates_groups_identical_files(tmp_path):
    _write(tmp_path / "a.txt", b"same")
    _write(tmp_path / "sub" / "b.txt", b"same")
    _write(tmp_path / "c.txt", b"other")
    report = dedupe.find_duplicates([tmp_path])
    assert len(report.groups) == 1
    group = report.groups[0]
    assert len(group.files) == 2
    assert report.duplicate_files == 1
    assert report.wasted() == group.size


def test_same_size_but_different_content_is_not_duplicate(tmp_path):
    _write(tmp_path / "a.txt", b"aaaa")
    _write(tmp_path / "b.txt", b"bbbb")
    report = dedupe.find_duplicates([tmp_path])
    assert report.groups == []


def test_empty_files_excluded_by_default(tmp_path):
    _write(tmp_path / "a.txt", b"")
    _write(tmp_path / "b.txt", b"")
    assert dedupe.find_duplicates([tmp_path]).groups == []
    assert len(dedupe.find_duplicates([tmp_path], min_size=0).groups) == 1


def test_prune_skips_technical_dirs(tmp_path):
    _write(tmp_path / "__pycache__" / "x.pyc", b"cache")
    _write(tmp_path / "__pycache__" / "y.pyc", b"cache")
    assert dedupe.find_duplicates([tmp_path]).groups == []
    assert len(dedupe.find_duplicates([tmp_path], prune=False).groups) == 1


def test_hardlinks_are_not_reported(tmp_path):
    src = tmp_path / "a.txt"
    src.write_bytes(b"linked")
    link = tmp_path / "b.txt"
    try:
        os.link(src, link)
    except OSError:
        pytest.skip("hardlinks unsupported on this filesystem")
    assert dedupe.find_duplicates([tmp_path]).groups == []


def test_choose_keeper_policies(tmp_path):
    older = tmp_path / "old.txt"
    newer = tmp_path / "new-file.txt"
    older.write_bytes(b"data")
    newer.write_bytes(b"data")
    os.utime(older, (100, 100))
    os.utime(newer, (200, 200))

    group = dedupe.DuplicateGroup(size=4, digest="d", files=sorted([str(older), str(newer)]))
    assert dedupe.choose_keeper(group, "oldest") == str(older)
    assert dedupe.choose_keeper(group, "newest") == str(newer)
    assert dedupe.choose_keeper(group, "shortest") == str(older)
    assert dedupe.choose_keeper(group, "first") == min([str(older), str(newer)])


def test_build_candidates_excludes_keeper(tmp_path):
    keeper = tmp_path / "a.txt"
    copy = tmp_path / "b.txt"
    keeper.write_bytes(b"data")
    copy.write_bytes(b"data")
    os.utime(keeper, (100, 100))
    os.utime(copy, (200, 200))
    group = dedupe.DuplicateGroup(size=4, digest="deadbeef", files=sorted([str(keeper), str(copy)]))
    candidates = dedupe.build_candidates([group], keep="oldest")
    assert [candidate.path for candidate in candidates] == [str(copy)]
    assert candidates[0].category == "duplicate:deadbeef"


def test_missing_root_counts_error(tmp_path):
    report = dedupe.find_duplicates([tmp_path / "missing"])
    assert report.errors == 1
    assert report.groups == []


def test_symlinks_are_not_followed(tmp_path):
    target = tmp_path / "a.txt"
    target.write_bytes(b"same")
    link = tmp_path / "link.txt"
    try:
        link.symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unsupported on this filesystem")
    assert dedupe.find_duplicates([tmp_path]).groups == []


def test_report_to_dict(tmp_path):
    _write(tmp_path / "a.txt", b"same")
    _write(tmp_path / "b.txt", b"same")
    report = dedupe.find_duplicates([tmp_path])
    payload = report.to_dict()
    assert payload["duplicate_files"] == 1
    assert len(payload["groups"]) == 1
