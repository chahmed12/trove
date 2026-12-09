"""Tests for catalog snapshots, scoped scans, revert and content identity."""

from __future__ import annotations

import os

import pytest
from typer.testing import CliRunner

from trove.cli import app
from trove.core.catalog import Catalog, CatalogConflict

runner = CliRunner()


def _make_root(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    return root


def _catalog(tmp_path) -> Catalog:
    return Catalog(tmp_path / "catalog.sqlite3")


def test_build_creates_snapshot_and_entries(tmp_path):
    root = _make_root(tmp_path)
    (root / "a.txt").write_text("alpha", encoding="utf-8")
    (root / "b.txt").write_text("beta", encoding="utf-8")

    with _catalog(tmp_path) as catalog:
        stats = catalog.build_snapshot([root])
        assert stats.created
        assert stats.added == 2
        assert stats.snapshot_id == 1
        entries = catalog.current_entries()
        assert {entry.path for entry in entries} == {
            str((root / "a.txt").resolve()),
            str((root / "b.txt").resolve()),
        }
        snapshot = catalog.current_snapshot()
        assert snapshot is not None
        assert snapshot.status == "committed"
        assert snapshot.parent_id is None


def test_second_build_without_changes_is_noop(tmp_path):
    root = _make_root(tmp_path)
    (root / "a.txt").write_text("alpha", encoding="utf-8")
    with _catalog(tmp_path) as catalog:
        first = catalog.build_snapshot([root])
        second = catalog.build_snapshot([root])
        assert first.created
        assert not second.created
        assert second.snapshot_id == first.snapshot_id
        assert second.status == "unchanged"
        assert len(catalog.list_snapshots()) == 1


def test_update_add_and_remove(tmp_path):
    root = _make_root(tmp_path)
    (root / "a.txt").write_text("alpha", encoding="utf-8")
    (root / "b.txt").write_text("beta", encoding="utf-8")
    with _catalog(tmp_path) as catalog:
        catalog.build_snapshot([root])
        (root / "a.txt").write_text("alpha changed", encoding="utf-8")
        (root / "b.txt").unlink()
        (root / "c.txt").write_text("gamma", encoding="utf-8")
        stats = catalog.build_snapshot([root])
        assert stats.created
        assert stats.updated == 1
        assert stats.removed == 1
        assert stats.added == 1
        assert {entry.path for entry in catalog.current_entries()} == {
            str((root / "a.txt").resolve()),
            str((root / "c.txt").resolve()),
        }


def test_scoped_build_preserves_other_roots(tmp_path):
    root_a = tmp_path / "a"
    root_b = tmp_path / "b"
    root_a.mkdir()
    root_b.mkdir()
    (root_a / "one.txt").write_text("one", encoding="utf-8")
    (root_b / "two.txt").write_text("two", encoding="utf-8")

    with _catalog(tmp_path) as catalog:
        catalog.build_snapshot([root_a, root_b])
        (root_a / "one.txt").write_text("one changed", encoding="utf-8")
        stats = catalog.build_snapshot([root_a])
        assert stats.updated == 1
        assert stats.removed == 0
        paths = {entry.path for entry in catalog.current_entries()}
        assert str((root_a / "one.txt").resolve()) in paths
        assert str((root_b / "two.txt").resolve()) in paths


def test_missing_root_does_not_remove_entries(tmp_path):
    root = _make_root(tmp_path)
    (root / "a.txt").write_text("alpha", encoding="utf-8")
    with _catalog(tmp_path) as catalog:
        catalog.build_snapshot([root])
        root.rename(tmp_path / "gone")
        stats = catalog.build_snapshot([root])
        assert not stats.created
        assert stats.removed == 0
        assert len(catalog.current_entries()) == 1


def test_revert_creates_snapshot_and_never_touches_files(tmp_path):
    root = _make_root(tmp_path)
    source = root / "a.txt"
    source.write_text("alpha", encoding="utf-8")
    with _catalog(tmp_path) as catalog:
        catalog.build_snapshot([root])
        original = {entry.path: entry.to_dict() for entry in catalog.current_entries()}

        source.write_text("alpha changed", encoding="utf-8")
        (root / "b.txt").write_text("beta", encoding="utf-8")
        catalog.build_snapshot([root])
        stats = catalog.revert(1)

        assert stats.created
        assert stats.snapshot_id == 3
        assert stats.parent_id == 2
        assert stats.restored_from == 1
        restored = {entry.path: entry.to_dict() for entry in catalog.current_entries()}
        assert set(restored) == set(original)
        assert source.read_text(encoding="utf-8") == "alpha changed"
        assert (root / "b.txt").exists()
        snapshot = catalog.current_snapshot()
        assert snapshot is not None
        assert snapshot.restored_from == 1


def _view(entries):
    return {
        entry.path: (
            entry.content_id,
            entry.size,
            entry.mtime_ns,
            entry.inode,
            entry.quick_sig,
            entry.verification_state,
        )
        for entry in entries
    }


def test_revert_of_revert_restores_later_view(tmp_path):
    root = _make_root(tmp_path)
    (root / "a.txt").write_text("alpha", encoding="utf-8")
    with _catalog(tmp_path) as catalog:
        catalog.build_snapshot([root])
        (root / "a.txt").write_text("beta", encoding="utf-8")
        catalog.build_snapshot([root])
        second = _view(catalog.current_entries())

        catalog.revert(1)
        assert _view(catalog.current_entries()) != second
        catalog.revert(2)
        assert _view(catalog.current_entries()) == second
        assert catalog.current_snapshot().restored_from == 2


def test_stale_parent_cas_is_rejected(tmp_path):
    root = _make_root(tmp_path)
    (root / "a.txt").write_text("alpha", encoding="utf-8")
    with _catalog(tmp_path) as catalog:
        catalog.build_snapshot([root])
        (root / "a.txt").write_text("beta", encoding="utf-8")
        catalog.build_snapshot([root])
        with pytest.raises(CatalogConflict):
            catalog._commit(parent=1, scope_roots=[], to_close=[], to_insert=[], stats={})


def test_verify_detects_same_size_same_mtime_change(tmp_path):
    root = _make_root(tmp_path)
    source = root / "a.txt"
    source.write_bytes(b"aaaa")
    with _catalog(tmp_path) as catalog:
        catalog.build_snapshot([root])
        stat = source.stat()
        source.write_bytes(b"bbbb")
        os.utime(source, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        clean = catalog.build_snapshot([root])
        assert not clean.created
        verified = catalog.build_snapshot([root], verify=True)
        assert verified.created
        assert verified.updated == 1
        assert catalog.current_entries()[0].verification_state == "verified"


def test_hash_gives_identical_files_same_content_id(tmp_path):
    root = _make_root(tmp_path)
    (root / "a.txt").write_bytes(b"same")
    (root / "b.txt").write_bytes(b"same")
    with _catalog(tmp_path) as catalog:
        catalog.build_snapshot([root])
        before = catalog.current_entries()
        assert before[0].content_id != before[1].content_id
        stats = catalog.hash_entries([root])
        assert stats.created
        after = catalog.current_entries()
        assert after[0].content_id == after[1].content_id
        assert all(entry.verification_state == "verified" for entry in after)
        digest = catalog.content_hash(after[0].content_id)
        assert digest is not None


def test_current_content_refs_include_verified_hashes(tmp_path):
    root = _make_root(tmp_path)
    (root / "a.txt").write_bytes(b"same")
    (root / "b.txt").write_bytes(b"same")
    with _catalog(tmp_path) as catalog:
        catalog.build_snapshot([root])
        catalog.hash_entries([root])
        refs = catalog.current_content_refs([root])
        assert set(refs) == {
            str((root / "a.txt").resolve()),
            str((root / "b.txt").resolve()),
        }
        content_ids = {content_id for content_id, _digest in refs.values()}
        digests = {digest for _content_id, digest in refs.values()}
        assert len(content_ids) == 1
        assert len(digests) == 1
        assert None not in digests


def test_gc_removes_aborted_snapshots_and_unreferenced_contents(tmp_path):
    root = _make_root(tmp_path)
    (root / "a.txt").write_text("alpha", encoding="utf-8")
    with _catalog(tmp_path) as catalog:
        catalog.build_snapshot([root])
        with catalog.conn:
            catalog.conn.execute(
                "INSERT INTO snapshots "
                "(parent_id, status, created_at, scope_roots, stats_json) "
                "VALUES (NULL, 'aborted', '2026-01-01T00:00:00+00:00', '[]', '{}')"
            )
            catalog.conn.execute(
                "INSERT INTO contents "
                "(content_hash, algorithm, size, first_seen, last_seen) "
                "VALUES ('unused', 'sha256', 1, '2026-01-01T00:00:00+00:00', "
                "'2026-01-01T00:00:00+00:00')"
            )
        stats = catalog.gc()
        assert stats.aborted_snapshots == 1
        assert stats.unreferenced_contents == 1
        assert catalog.gc().to_dict() == {
            "aborted_snapshots": 0,
            "unreferenced_contents": 0,
        }
        assert catalog.current_snapshot() is not None
        assert catalog.current_entries()


def test_recent_entries_are_racily_clean(tmp_path):
    root = _make_root(tmp_path)
    source = root / "a.txt"
    source.write_text("alpha", encoding="utf-8")
    old = 1_600_000_000_000_000_000
    os.utime(source, ns=(old, old))
    with _catalog(tmp_path) as catalog:
        catalog.build_snapshot([root])
        entry = catalog.current_entries()[0]
        assert entry.verification_state == "metadata"

    fresh = root / "b.txt"
    fresh.write_text("beta", encoding="utf-8")
    with _catalog(tmp_path) as catalog:
        catalog.build_snapshot([root])
        states = {entry.path: entry.verification_state for entry in catalog.current_entries()}
        assert states[str(fresh.resolve())] == "unverified"


def test_diff_reports_added_removed_and_changed(tmp_path):
    root = _make_root(tmp_path)
    (root / "a.txt").write_text("alpha", encoding="utf-8")
    (root / "b.txt").write_text("beta", encoding="utf-8")
    with _catalog(tmp_path) as catalog:
        catalog.build_snapshot([root])
        (root / "a.txt").write_text("alpha changed", encoding="utf-8")
        (root / "b.txt").unlink()
        (root / "c.txt").write_text("gamma", encoding="utf-8")
        catalog.build_snapshot([root])
        diff = catalog.diff(1, 2)
        assert diff.added_count == 1
        assert diff.removed_count == 1
        assert diff.changed_count == 1
        assert diff.added[0].path.endswith("c.txt")
        assert diff.removed[0].path.endswith("b.txt")
        assert diff.changed[0].after.path.endswith("a.txt")
        payload = diff.to_dict()
        assert payload["added_count"] == 1


def test_cli_catalog_build_list_show_current_diff_hash_revert(tmp_path, isolated_data):
    root = _make_root(tmp_path)
    (root / "a.txt").write_text("alpha", encoding="utf-8")
    (root / "b.txt").write_text("beta", encoding="utf-8")

    built = runner.invoke(app, ["catalog", "build", str(root)])
    assert built.exit_code == 0, built.stdout
    assert "Snapshot 1" in built.stdout

    listed = runner.invoke(app, ["catalog", "list"])
    assert listed.exit_code == 0, listed.stdout
    assert "Snapshots" in listed.stdout

    shown = runner.invoke(app, ["catalog", "show", "1"])
    assert shown.exit_code == 0, shown.stdout
    assert "Snapshot 1" in shown.stdout

    current = runner.invoke(app, ["catalog", "current", "--limit", "1"])
    assert current.exit_code == 0, current.stdout
    assert "Entrees actives" in current.stdout

    (root / "a.txt").write_text("alpha changed", encoding="utf-8")
    second = runner.invoke(app, ["catalog", "build", str(root)])
    assert second.exit_code == 0, second.stdout

    diffed = runner.invoke(app, ["catalog", "diff", "1", "2"])
    assert diffed.exit_code == 0, diffed.stdout
    assert "modifie" in diffed.stdout

    hashed = runner.invoke(app, ["catalog", "hash", str(root)])
    assert hashed.exit_code == 0, hashed.stdout
    assert "verifies" in hashed.stdout

    garbage = runner.invoke(app, ["catalog", "gc"])
    assert garbage.exit_code == 0, garbage.stdout
    assert "GC catalogue" in garbage.stdout

    reverted = runner.invoke(app, ["catalog", "revert", "1"])
    assert reverted.exit_code == 0, reverted.stdout
    assert "Fichiers non modifies" in reverted.stdout


def test_cli_catalog_errors(tmp_path, isolated_data):
    missing = runner.invoke(app, ["catalog", "show", "999"])
    assert missing.exit_code == 1
    assert "introuvable" in missing.stdout

    bad_revert = runner.invoke(app, ["catalog", "revert", "999"])
    assert bad_revert.exit_code == 1
    assert "Revert impossible" in bad_revert.stdout

    bad_list = runner.invoke(app, ["catalog", "list", "--limit", "0"])
    assert bad_list.exit_code == 1
    assert "--limit" in bad_list.stdout
