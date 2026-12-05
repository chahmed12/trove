"""Tests for reversible archiving and manifests."""

from __future__ import annotations

from pathlib import Path

import pytest

from trove.core import archive as archive_module


@pytest.fixture
def manifest_store(monkeypatch, tmp_path):
    data = tmp_path / "data"
    monkeypatch.setattr(archive_module, "data_dir", lambda: data)
    return data


def _file(path: Path, data: bytes = b"hello") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def test_plan_sources_skips_missing_and_conflicts(tmp_path):
    dest = tmp_path / "dest"
    inside = _file(dest / "inside.txt")
    source = dest / "src"
    _file(source / "a.txt")

    items, skipped = archive_module.plan_sources([tmp_path / "missing", inside, source], dest)
    reasons = {reason for _path, reason in skipped}
    assert "introuvable" in reasons
    assert "conflit avec la destination" in reasons
    assert items == []


def test_plan_sources_skips_dangerous(tmp_path):
    _file(tmp_path / "a.txt")
    items, skipped = archive_module.plan_sources([Path.home()], tmp_path / "dest")
    assert items == []
    assert any(reason == "chemin dangereux" for _path, reason in skipped)


def test_archive_and_restore_roundtrip(tmp_path, manifest_store):
    original = _file(tmp_path / "src" / "a.txt", b"payload")
    dest = tmp_path / "vault"

    items, skipped = archive_module.plan_sources([original], dest)
    assert not skipped and len(items) == 1

    manifest, failures = archive_module.archive_items(items, dest)
    assert not failures
    assert manifest.entries
    assert not original.exists()
    assert (manifest_store / "manifests" / f"{manifest.id}.json").exists()
    assert (archive_module.session_dir(dest, manifest.id) / "manifest.json").exists()

    loaded = archive_module.load_manifest(manifest.id)
    assert loaded is not None
    assert archive_module.latest_manifest().id == manifest.id
    assert [item.id for item in archive_module.list_manifests()] == [manifest.id]

    done, failures = archive_module.restore(loaded)
    assert done == 1 and not failures
    assert original.read_bytes() == b"payload"
    assert archive_module.load_manifest(manifest.id) is None
    assert archive_module.list_manifests() == []


def test_restore_twice_is_idempotent(tmp_path, manifest_store):
    original = _file(tmp_path / "src" / "a.txt", b"payload")
    dest = tmp_path / "vault"
    items, _ = archive_module.plan_sources([original], dest)
    manifest, _ = archive_module.archive_items(items, dest)

    done, failures = archive_module.restore(manifest)
    assert done == 1 and not failures

    done_again, failures_again = archive_module.restore(manifest)
    assert done_again == 0
    assert failures_again == []
    assert original.read_bytes() == b"payload"


def test_restore_conflict_without_overwrite(tmp_path, manifest_store):
    original = _file(tmp_path / "src" / "a.txt", b"old")
    dest = tmp_path / "vault"
    items, _ = archive_module.plan_sources([original], dest)
    manifest, _ = archive_module.archive_items(items, dest)
    original.write_bytes(b"new")

    done, failures = archive_module.restore(manifest)
    assert done == 0
    assert failures and failures[0][0] == str(original)
    assert original.read_bytes() == b"new"
    assert archive_module.load_manifest(manifest.id) is not None


def test_restore_overwrite_trashes_existing(tmp_path, manifest_store):
    original = _file(tmp_path / "src" / "a.txt", b"archived")
    dest = tmp_path / "vault"
    items, _ = archive_module.plan_sources([original], dest)
    manifest, _ = archive_module.archive_items(items, dest)
    original.write_bytes(b"current")

    trashed: list[str] = []
    done, failures = archive_module.restore(manifest, overwrite=True, trash=trashed.append)
    assert done == 1 and not failures
    assert trashed == [str(original)]
    assert original.read_bytes() == b"archived"


def test_plan_sources_skips_trove_data(tmp_path, manifest_store):
    blocked = _file(manifest_store / "nested" / "a.txt")
    items, skipped = archive_module.plan_sources([blocked], tmp_path / "vault")
    assert items == []
    assert any(reason == "donnees trove" for _path, reason in skipped)


def test_archive_roundtrip_preserves_arabic_name(tmp_path, manifest_store):
    original = _file(tmp_path / "src" / "تقارير-2026.txt", b"data")
    dest = tmp_path / "vault"
    items, _ = archive_module.plan_sources([original], dest)
    manifest, failures = archive_module.archive_items(items, dest)
    assert not failures

    done, restore_failures = archive_module.restore(manifest)
    assert done == 1 and not restore_failures
    assert original.read_bytes() == b"data"


def test_archive_move_failure_leaves_no_manifest(tmp_path, manifest_store):
    original = _file(tmp_path / "src" / "a.txt")
    dest = tmp_path / "vault"
    items, _ = archive_module.plan_sources([original], dest)

    def broken_move(source: str, target: str) -> None:
        raise OSError("disk full")

    manifest, failures = archive_module.archive_items(
        items, dest, session_id="fixed", move=broken_move
    )
    assert failures
    assert manifest.entries == []
    assert archive_module.load_manifest("fixed") is None
    assert not archive_module.session_dir(dest, "fixed").exists()
    assert original.exists()
