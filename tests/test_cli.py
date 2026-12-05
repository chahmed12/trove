"""CLI smoke tests using the click/typer test runner."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from typer.testing import CliRunner

from trove.cli import app
from trove.cli import commands as cli_commands

runner = CliRunner()


def test_version():
    result = runner.invoke(app, ["--version"])
    assert result.exit_code == 0
    assert "trove" in result.stdout.lower()


def test_bare_invocation_shows_help_without_banner():
    result = runner.invoke(app, [])
    assert result.exit_code == 0
    assert "Usage" in result.stdout
    assert "local file vault" not in result.stdout


def test_quiet_flag_is_accepted():
    result = runner.invoke(app, ["--quiet"])
    assert result.exit_code == 0


def test_doctor(monkeypatch, make_report):
    report = make_report(ram=16.0, ollama=True)
    monkeypatch.setattr(cli_commands, "detect_environment", lambda: report)
    result = runner.invoke(app, ["doctor"])
    assert result.exit_code == 0
    assert "Profil recommande" in result.stdout


def test_setup_no_write(monkeypatch, make_report, tmp_path):
    report = make_report(ram=16.0)
    monkeypatch.setattr(cli_commands, "detect_environment", lambda: report)
    monkeypatch.setattr(cli_commands, "config_path", lambda: tmp_path / "config.toml")
    result = runner.invoke(app, ["setup", "--no-write"])
    assert result.exit_code == 0
    assert "Profil" in result.stdout


def test_models(monkeypatch, make_report, tmp_path):
    report = make_report(ram=16.0)
    monkeypatch.setattr(cli_commands, "detect_environment", lambda: report)
    monkeypatch.setattr(cli_commands, "detect_tesseract_langs", lambda: ["eng", "fra"])
    monkeypatch.setattr(cli_commands, "_ollama_models", lambda: ["qwen3:4b"])
    monkeypatch.setattr(cli_commands, "config_path", lambda: tmp_path / "config.toml")
    result = runner.invoke(app, ["models"])
    assert result.exit_code == 0
    assert "qwen3:4b" in result.stdout


def _tree(tmp_path):
    (tmp_path / "a.txt").write_bytes(b"x" * 10)
    (tmp_path / "__pycache__").mkdir()
    (tmp_path / "__pycache__" / "x.pyc").write_bytes(b"x" * 4)


def test_scan(tmp_path):
    _tree(tmp_path)
    result = runner.invoke(app, ["scan", str(tmp_path), "--big-mb", "0"])
    assert result.exit_code == 0
    assert "Scan" in result.stdout


def test_classify(tmp_path):
    _tree(tmp_path)
    result = runner.invoke(app, ["classify", str(tmp_path)])
    assert result.exit_code == 0
    assert "Classification" in result.stdout


def test_clean_dry_run_does_not_touch(tmp_path):
    _tree(tmp_path)
    result = runner.invoke(app, ["clean", str(tmp_path)])
    assert result.exit_code == 0
    assert "Dry-run" in result.stdout
    assert (tmp_path / "__pycache__").exists()


def test_clean_apply_yes(tmp_path, monkeypatch):
    _tree(tmp_path)
    monkeypatch.setattr(
        cli_commands.cleaner,
        "apply",
        lambda cands, **k: (len(cands), sum(c.size for c in cands), []),
    )
    result = runner.invoke(app, ["clean", str(tmp_path), "--apply", "--yes"])
    assert result.exit_code == 0
    assert "corbeille" in result.stdout


def test_history_empty(monkeypatch):
    monkeypatch.setattr(cli_commands.state, "recent", lambda *a, **k: [])
    result = runner.invoke(app, ["history"])
    assert result.exit_code == 0
    assert "Aucune action" in result.stdout


def _duplicates(tmp_path):
    (tmp_path / "a.txt").write_bytes(b"same")
    (tmp_path / "b.txt").write_bytes(b"same")


def test_dedupe_dry_run(tmp_path):
    _duplicates(tmp_path)
    result = runner.invoke(app, ["dedupe", str(tmp_path)])
    assert result.exit_code == 0
    assert "Dry-run" in result.stdout
    assert (tmp_path / "a.txt").exists()
    assert (tmp_path / "b.txt").exists()


def test_dedupe_apply_yes(tmp_path, monkeypatch):
    _duplicates(tmp_path)
    captured: dict[str, int] = {}

    def fake_apply(candidates, trash=None, on_done=None):
        captured["count"] = len(candidates)
        if on_done is not None:
            for candidate in candidates:
                on_done(candidate)
        return len(candidates), sum(c.size for c in candidates), []

    monkeypatch.setattr(cli_commands.state, "record", lambda *a, **k: None)
    monkeypatch.setattr(cli_commands.cleaner, "apply", fake_apply)
    result = runner.invoke(app, ["dedupe", str(tmp_path), "--apply", "--yes"])
    assert result.exit_code == 0
    assert "corbeille" in result.stdout
    assert captured["count"] == 1


def test_archive_dry_run(tmp_path, monkeypatch):
    monkeypatch.setattr(cli_commands.archive_mod, "data_dir", lambda: tmp_path / "data")
    source = tmp_path / "src" / "a.txt"
    source.parent.mkdir()
    source.write_bytes(b"x")
    result = runner.invoke(app, ["archive", str(source), "--dest", str(tmp_path / "vault")])
    assert result.exit_code == 0
    assert "Dry-run" in result.stdout
    assert source.exists()


def test_archive_apply_then_undo(tmp_path, monkeypatch):
    monkeypatch.setattr(cli_commands.archive_mod, "data_dir", lambda: tmp_path / "data")
    monkeypatch.setattr(cli_commands.state, "record", lambda *a, **k: None)
    source = tmp_path / "src" / "a.txt"
    source.parent.mkdir()
    source.write_bytes(b"payload")
    dest = tmp_path / "vault"

    result = runner.invoke(app, ["archive", str(source), "--dest", str(dest), "--apply", "--yes"])
    assert result.exit_code == 0, result.stdout
    assert not source.exists()

    listing = runner.invoke(app, ["archives"])
    assert listing.exit_code == 0
    assert "Sessions d'archive" in listing.stdout

    undo = runner.invoke(app, ["undo", "--apply", "--yes"])
    assert undo.exit_code == 0, undo.stdout
    assert source.read_bytes() == b"payload"


def test_archives_empty(tmp_path, monkeypatch):
    monkeypatch.setattr(cli_commands.archive_mod, "data_dir", lambda: tmp_path / "data")
    result = runner.invoke(app, ["archives"])
    assert result.exit_code == 0
    assert "Aucune session d'archive." in result.stdout


def test_restore_dry_run_ignores_already_restored(tmp_path, monkeypatch):
    monkeypatch.setattr(cli_commands.archive_mod, "data_dir", lambda: tmp_path / "data")
    monkeypatch.setattr(cli_commands.state, "record", lambda *a, **k: None)
    first = tmp_path / "src" / "a.txt"
    second = tmp_path / "src" / "b.txt"
    first.parent.mkdir()
    first.write_bytes(b"a")
    second.write_bytes(b"b")
    dest = tmp_path / "vault"
    result = runner.invoke(
        app, ["archive", str(first), str(second), "--dest", str(dest), "--apply", "--yes"]
    )
    assert result.exit_code == 0, result.stdout

    manifest = cli_commands.archive_mod.latest_manifest()
    entry_a = next(entry for entry in manifest.entries if entry.original.endswith("a.txt"))
    shutil.move(entry_a.archived, entry_a.original)
    entry_b = next(entry for entry in manifest.entries if entry.original.endswith("b.txt"))
    Path(entry_b.original).write_bytes(b"new")

    dry = runner.invoke(app, ["restore", manifest.id])
    assert dry.exit_code == 0, dry.stdout
    assert "1 destination(s) existent" in dry.stdout


def test_restore_unknown_session(tmp_path, monkeypatch):
    monkeypatch.setattr(cli_commands.archive_mod, "data_dir", lambda: tmp_path / "data")
    result = runner.invoke(app, ["restore", "nope"])
    assert result.exit_code == 1
    assert "introuvable" in result.stdout


def _image(tmp_path):
    path = tmp_path / "page.png"
    path.write_bytes(b"fakepng")
    return path


def _patch_ocr(monkeypatch, text="bonjour le monde"):
    mod = cli_commands.ocr_mod
    monkeypatch.setattr(mod, "available_languages", lambda: ["eng"])

    def fake_file(path, langs, run=None):
        return mod.OcrResult(path=str(path), ok=True, text=text, pages=1, langs=list(langs))

    monkeypatch.setattr(mod, "ocr_file", fake_file)
    monkeypatch.setattr(cli_commands.state, "record", lambda *a, **k: None)


def test_ocr_prints_text(tmp_path, monkeypatch):
    _patch_ocr(monkeypatch)
    image = _image(tmp_path)
    result = runner.invoke(app, ["ocr", str(image), "--langs", "eng"])
    assert result.exit_code == 0, result.stdout
    assert "bonjour le monde" in result.stdout


def test_ocr_json(tmp_path, monkeypatch):
    _patch_ocr(monkeypatch)
    image = _image(tmp_path)
    out = tmp_path / "ocr.json"
    result = runner.invoke(app, ["ocr", str(image), "--langs", "eng", "--json", str(out)])
    assert result.exit_code == 0, result.stdout
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["langs"] == ["eng"]
    assert payload["results"][0]["text"] == "bonjour le monde"


def test_ocr_write_sidecar(tmp_path, monkeypatch):
    _patch_ocr(monkeypatch)
    image = _image(tmp_path)
    result = runner.invoke(app, ["ocr", str(image), "--langs", "eng", "--write"])
    assert result.exit_code == 0, result.stdout
    sidecar = image.with_name(image.name + ".txt")
    assert sidecar.read_text(encoding="utf-8") == "bonjour le monde\n"


def test_ocr_out_dir(tmp_path, monkeypatch):
    _patch_ocr(monkeypatch)
    image = _image(tmp_path)
    out = tmp_path / "out"
    result = runner.invoke(app, ["ocr", str(image), "--langs", "eng", "--out", str(out)])
    assert result.exit_code == 0, result.stdout
    assert (out / "page.png.txt").exists()


def test_ocr_without_tesseract(tmp_path, monkeypatch):
    monkeypatch.setattr(cli_commands.ocr_mod, "available_languages", lambda: [])
    result = runner.invoke(app, ["ocr", str(_image(tmp_path)), "--langs", "eng"])
    assert result.exit_code == 1
    assert "Tesseract introuvable" in result.stdout


def test_ocr_missing_language(tmp_path, monkeypatch):
    _patch_ocr(monkeypatch)
    result = runner.invoke(app, ["ocr", str(_image(tmp_path)), "--langs", "fra"])
    assert result.exit_code == 1
    assert "Aucune langue demandee" in result.stdout


def test_ocr_no_targets(tmp_path, monkeypatch):
    _patch_ocr(monkeypatch)
    result = runner.invoke(app, ["ocr", str(tmp_path), "--langs", "eng"])
    assert result.exit_code == 1
    assert "Aucune image" in result.stdout


def _text_docs(tmp_path):
    (tmp_path / "a.txt").write_text("biologie cellule")
    (tmp_path / "b.txt").write_text("biologie cellule")
    (tmp_path / "c.txt").write_text("histoire geographie")


def _patch_embed(monkeypatch, vectors=None):
    payload = vectors or [[1.0, 0.0], [0.99, 0.05], [0.0, 1.0]]

    def fake_embed(docs, **kwargs):
        return list(payload), "lexical", None

    monkeypatch.setattr(cli_commands.state, "record", lambda *a, **k: None)
    monkeypatch.setattr(cli_commands.organize_mod, "embed_documents", fake_embed)


def test_organize_dry_run(tmp_path, monkeypatch):
    _text_docs(tmp_path)
    _patch_embed(monkeypatch)
    result = runner.invoke(app, ["organize", str(tmp_path)])
    assert result.exit_code == 0, result.stdout
    assert "Groupes proposes" in result.stdout
    assert "Dry-run" in result.stdout
    assert (tmp_path / "a.txt").exists()


def test_organize_json(tmp_path, monkeypatch):
    _text_docs(tmp_path)
    _patch_embed(monkeypatch)
    out = tmp_path / "plan.json"
    result = runner.invoke(app, ["organize", str(tmp_path), "--json", str(out)])
    assert result.exit_code == 0, result.stdout
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["mode"] == "lexical"
    assert len(payload["clusters"]) == 1
    assert any(path.endswith("a.txt") for path in payload["clusters"][0]["files"])


def test_organize_apply_then_restore(tmp_path, monkeypatch):
    _text_docs(tmp_path)
    _patch_embed(monkeypatch)
    monkeypatch.setattr(cli_commands.archive_mod, "data_dir", lambda: tmp_path / "data")

    result = runner.invoke(app, ["organize", str(tmp_path), "--apply", "--yes"])
    assert result.exit_code == 0, result.stdout
    folders = [path for path in tmp_path.iterdir() if path.is_dir() and path.name != "data"]
    assert len(folders) == 1
    assert (folders[0] / "a.txt").exists()
    assert (tmp_path / "c.txt").exists()

    restore = runner.invoke(app, ["restore", "latest", "--apply", "--yes"])
    assert restore.exit_code == 0, restore.stdout
    assert (tmp_path / "a.txt").exists()
    assert (tmp_path / "b.txt").exists()


def test_organize_no_clusters(tmp_path, monkeypatch):
    _text_docs(tmp_path)
    _patch_embed(monkeypatch, vectors=[[1.0, 0.0], [0.0, 1.0], [-1.0, 0.0]])
    result = runner.invoke(app, ["organize", str(tmp_path)])
    assert result.exit_code == 0, result.stdout
    assert "Aucun groupe pertinent" in result.stdout


def test_organize_too_few_documents(tmp_path, monkeypatch):
    (tmp_path / "only.txt").write_text("seul")
    _patch_embed(monkeypatch)
    result = runner.invoke(app, ["organize", str(tmp_path)])
    assert result.exit_code == 0
    assert "Pas assez" in result.stdout


def test_organize_missing_path(tmp_path):
    result = runner.invoke(app, ["organize", str(tmp_path / "nope")])
    assert result.exit_code == 1
    assert "Introuvable" in result.stdout
