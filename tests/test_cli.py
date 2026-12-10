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


def test_audit_records_archive_and_undo(tmp_path, isolated_config, isolated_data, capture_audit):
    source = tmp_path / "src" / "a.txt"
    source.parent.mkdir()
    source.write_bytes(b"x")
    dest = tmp_path / "vault"

    archived = runner.invoke(app, ["archive", str(source), "--dest", str(dest), "--apply", "--yes"])
    assert archived.exit_code == 0, archived.stdout
    assert capture_audit[-1]["action"] == "archive"
    assert "id" in json.loads(capture_audit[-1]["detail"])

    undone = runner.invoke(app, ["undo", "--apply", "--yes"])
    assert undone.exit_code == 0, undone.stdout
    assert capture_audit[-1]["action"] == "undo"
    assert source.exists()


def test_restore_by_explicit_id(tmp_path, isolated_config, isolated_data):
    source = tmp_path / "src" / "a.txt"
    source.parent.mkdir()
    source.write_bytes(b"payload")
    archived = runner.invoke(
        app,
        ["archive", str(source), "--dest", str(tmp_path / "vault"), "--apply", "--yes"],
    )
    assert archived.exit_code == 0, archived.stdout
    manifest_id = cli_commands.archive_mod.latest_manifest().id

    restored = runner.invoke(app, ["restore", manifest_id, "--apply", "--yes"])
    assert restored.exit_code == 0, restored.stdout
    assert source.read_bytes() == b"payload"


def test_undo_without_sessions_warns(isolated_config, isolated_data):
    result = runner.invoke(app, ["undo", "--apply", "--yes"])
    assert result.exit_code == 0
    assert "Rien a annuler" in result.stdout


def test_archive_apply_without_yes_aborts(tmp_path, isolated_config, isolated_data):
    source = tmp_path / "a.txt"
    source.write_bytes(b"x")
    result = runner.invoke(
        app,
        ["archive", str(source), "--dest", str(tmp_path / "vault"), "--apply"],
        input="n\n",
    )
    assert result.exit_code == 1
    assert "Annule." in result.stdout
    assert source.exists()


def test_restore_conflict_requires_overwrite(tmp_path, isolated_config, isolated_data):
    source = tmp_path / "src" / "a.txt"
    source.parent.mkdir()
    source.write_bytes(b"archived")
    archived = runner.invoke(
        app,
        ["archive", str(source), "--dest", str(tmp_path / "vault"), "--apply", "--yes"],
    )
    assert archived.exit_code == 0, archived.stdout
    source.write_bytes(b"current")

    result = runner.invoke(app, ["restore", "latest", "--apply", "--yes"])
    assert result.exit_code == 1
    assert "Restauration refusee" in result.stdout
    assert source.read_bytes() == b"current"


def test_dedupe_invalid_keep_exits(tmp_path, isolated_config):
    result = runner.invoke(app, ["dedupe", str(tmp_path), "--keep", "bogus"])
    assert result.exit_code == 1
    assert "Politique inconnue" in result.stdout


def test_dedupe_json_plan(tmp_path, isolated_config):
    _duplicates(tmp_path)
    out = tmp_path / "dedupe.json"
    result = runner.invoke(app, ["dedupe", str(tmp_path), "--json", str(out)])
    assert result.exit_code == 0, result.stdout
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["duplicate_files"] == 1
    assert len(payload["groups"]) == 1


def test_dedupe_no_duplicates(tmp_path, isolated_config):
    (tmp_path / "a.txt").write_bytes(b"one")
    (tmp_path / "b.txt").write_bytes(b"two")
    result = runner.invoke(app, ["dedupe", str(tmp_path)])
    assert result.exit_code == 0
    assert "Aucun doublon" in result.stdout


def test_ocr_overwrite_sidecar(tmp_path, monkeypatch):
    _patch_ocr(monkeypatch)
    image = _image(tmp_path)
    sidecar = image.with_name(image.name + ".txt")
    sidecar.write_text("old", encoding="utf-8")

    kept = runner.invoke(app, ["ocr", str(image), "--langs", "eng", "--write"])
    assert kept.exit_code == 0, kept.stdout
    assert sidecar.read_text(encoding="utf-8") == "old"

    replaced = runner.invoke(app, ["ocr", str(image), "--langs", "eng", "--write", "--overwrite"])
    assert replaced.exit_code == 0, replaced.stdout
    assert sidecar.read_text(encoding="utf-8") == "bonjour le monde\n"


def test_ocr_all_fail_exit_1(tmp_path, monkeypatch):
    mod = cli_commands.ocr_mod
    monkeypatch.setattr(mod, "available_languages", lambda: ["eng"])

    def fake_file(path, langs, run=None):
        return mod.OcrResult(path=str(path), ok=False, langs=list(langs), error="boom")

    monkeypatch.setattr(mod, "ocr_file", fake_file)
    monkeypatch.setattr(cli_commands.state, "record", lambda *a, **k: None)
    result = runner.invoke(app, ["ocr", str(_image(tmp_path)), "--langs", "eng"])
    assert result.exit_code == 1
    assert "boom" in result.stdout


def test_organize_interactive_skip(tmp_path, monkeypatch, isolated_config, isolated_data):
    _text_docs(tmp_path)
    _patch_embed(monkeypatch)
    result = runner.invoke(app, ["organize", str(tmp_path), "--apply"], input="s\n")
    assert result.exit_code == 0, result.stdout
    assert "Aucun fichier deplace" in result.stdout
    assert (tmp_path / "a.txt").exists()


def test_organize_interactive_rename(tmp_path, monkeypatch, isolated_config, isolated_data):
    _text_docs(tmp_path)
    _patch_embed(monkeypatch)
    result = runner.invoke(
        app, ["organize", str(tmp_path), "--apply"], input="r\nNouveau-Dossier\n"
    )
    assert result.exit_code == 0, result.stdout
    folder = tmp_path / "Nouveau-Dossier"
    assert (folder / "a.txt").exists()
    assert (folder / "b.txt").exists()
    assert (tmp_path / "c.txt").exists()


def test_organize_lexical_flag_skips_ollama(tmp_path, monkeypatch, isolated_config):
    _text_docs(tmp_path)
    monkeypatch.setattr(cli_commands.state, "record", lambda *a, **k: None)

    def boom(*args, **kwargs):
        raise AssertionError("ollama should not be called")

    monkeypatch.setattr(cli_commands.organize_mod, "ollama_embed", boom)
    out = tmp_path / "plan.json"
    result = runner.invoke(app, ["organize", str(tmp_path), "--lexical", "--json", str(out)])
    assert result.exit_code == 0, result.stdout
    assert "Mode : lexical" in result.stdout
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["mode"] == "lexical"


def test_archive_nothing_to_archive(tmp_path, isolated_config):
    result = runner.invoke(
        app, ["archive", str(tmp_path / "missing"), "--dest", str(tmp_path / "vault")]
    )
    assert result.exit_code == 1
    assert "Rien a archiver." in result.stdout


def test_setup_writes_and_refuses_overwrite(tmp_path, monkeypatch, isolated_config, make_report):
    report = make_report(ram=16.0)
    monkeypatch.setattr(cli_commands, "detect_environment", lambda: report)

    first = runner.invoke(app, ["setup"])
    assert first.exit_code == 0, first.stdout
    assert "Config ecrite" in first.stdout
    assert (tmp_path / "config.toml").exists()

    second = runner.invoke(app, ["setup"])
    assert second.exit_code == 0
    assert "Config deja presente" in second.stdout

    forced = runner.invoke(app, ["setup", "--force"])
    assert forced.exit_code == 0
    assert "Config ecrite" in forced.stdout


def test_history_renders_recorded_action(isolated_config, isolated_data):
    cli_commands.state.record("archive", "/x/a.txt", "archive", 12, "{}")
    result = runner.invoke(app, ["history"])
    assert result.exit_code == 0
    assert "archive" in result.stdout
    assert "/x/a.txt" in result.stdout


def _patch_revise(monkeypatch, payload=None):
    body = payload or json.dumps(
        {
            "cards": [{"question": "Qu'est-ce que la mitose ?", "answer": "Une division."}],
            "quiz": [
                {
                    "question": "Combien de phases ?",
                    "choices": ["2", "4", "8"],
                    "answer": 1,
                    "explanation": "Quatre phases.",
                }
            ],
        }
    )

    def fake_chat(messages, model, host, timeout):
        return body

    monkeypatch.setattr(cli_commands.revise_mod, "ollama_chat", fake_chat)


def test_revise_prints_markdown(tmp_path, monkeypatch, isolated_config):
    (tmp_path / "cours.txt").write_text("La mitose divise une cellule.", encoding="utf-8")
    _patch_revise(monkeypatch)
    monkeypatch.setattr(cli_commands, "load_config", lambda: isolated_config)
    monkeypatch.setattr(cli_commands.state, "record", lambda *a, **k: None)
    result = runner.invoke(
        app, ["revise", str(tmp_path), "--cards", "2", "--quiz", "1", "--model", "custom-chat"]
    )
    assert result.exit_code == 0, result.stdout
    assert "## Cartes" in result.stdout
    assert "Qu'est-ce que la mitose" in result.stdout
    assert "## Quiz" in result.stdout
    assert "custom-chat" in result.stdout


def test_revise_writes_markdown_and_json(tmp_path, monkeypatch, isolated_config, capture_audit):
    (tmp_path / "cours.txt").write_text("La mitose divise une cellule.", encoding="utf-8")
    _patch_revise(monkeypatch)
    out = tmp_path / "deck.md"
    js = tmp_path / "deck.json"
    result = runner.invoke(
        app,
        [
            "revise",
            str(tmp_path),
            "--out",
            str(out),
            "--json",
            str(js),
            "--cards",
            "1",
            "--quiz",
            "1",
        ],
    )
    assert result.exit_code == 0, result.stdout
    assert "## Cartes" in out.read_text(encoding="utf-8")
    payload = json.loads(js.read_text(encoding="utf-8"))
    assert payload["counts"] == {"cards": 1, "quiz": 1}
    assert payload["cards"][0]["source"].endswith("cours.txt")
    assert capture_audit[-1]["action"] == "revise"
    detail = json.loads(capture_audit[-1]["detail"])
    assert detail["cards"] == 1 and detail["quiz"] == 1


def test_revise_passes_language_and_quiz_options(tmp_path, monkeypatch, isolated_config):
    (tmp_path / "cours.txt").write_text("La mitose divise une cellule.", encoding="utf-8")
    seen: list[str] = []

    def fake_chat(messages, model, host, timeout):
        seen.append(messages[0]["content"] + "\n" + messages[1]["content"])
        return json.dumps({"cards": [{"question": "Q", "answer": "A"}]})

    monkeypatch.setattr(cli_commands.revise_mod, "ollama_chat", fake_chat)
    monkeypatch.setattr(cli_commands.state, "record", lambda *a, **k: None)
    result = runner.invoke(
        app, ["revise", str(tmp_path), "--lang", "ar", "--quiz", "1", "--cards", "3"]
    )
    assert result.exit_code == 0, result.stdout
    assert "Arabic" in seen[0]
    assert "multiple-choice" in seen[0]
    assert "exactly 3 flashcard" in seen[0]


def test_revise_no_documents(tmp_path, isolated_config):
    result = runner.invoke(app, ["revise", str(tmp_path)])
    assert result.exit_code == 1
    assert "Aucun document texte" in result.stdout


def test_revise_missing_path_warns(tmp_path, isolated_config):
    result = runner.invoke(app, ["revise", str(tmp_path / "absent")])
    assert result.exit_code == 1
    assert "Introuvable" in result.stdout


def test_revise_invalid_options(tmp_path, isolated_config):
    for args in (["--cards", "0"], ["--quiz", "99"], ["--lang", "xx"], ["--max-files", "0"]):
        result = runner.invoke(app, ["revise", str(tmp_path), *args])
        assert result.exit_code == 1, (args, result.stdout)


def test_revise_ollama_unavailable(tmp_path, monkeypatch, isolated_config):
    (tmp_path / "cours.txt").write_text("La mitose.", encoding="utf-8")

    def boom(messages, model, host, timeout):
        raise cli_commands.revise_mod.ChatUnavailable("down")

    monkeypatch.setattr(cli_commands.revise_mod, "ollama_chat", boom)
    result = runner.invoke(app, ["revise", str(tmp_path)])
    assert result.exit_code == 1
    assert "ollama serve" in result.stdout


def test_revise_garbage_json_fails(tmp_path, monkeypatch, isolated_config):
    (tmp_path / "cours.txt").write_text("La mitose.", encoding="utf-8")
    _patch_revise(monkeypatch, payload="not json")
    result = runner.invoke(app, ["revise", str(tmp_path)])
    assert result.exit_code == 1
    assert "Aucun contenu exploitable" in result.stdout


def _index_vector(text):
    lowered = text.lower()
    if "mitose" in lowered:
        return [1.0, 0.0, 0.0]
    if "photosynthese" in lowered:
        return [0.0, 1.0, 0.0]
    return [0.0, 0.0, 1.0]


def _patch_index_embed(monkeypatch):
    def fake_embed(texts, model, host, timeout):
        return [_index_vector(text) for text in texts]

    monkeypatch.setattr(cli_commands.index_mod.organize, "ollama_embed", fake_embed)


def _patch_ask_chat(monkeypatch, answer="La mitose divise la cellule [1]."):
    monkeypatch.setattr(
        cli_commands.index_mod,
        "_chat_text",
        lambda messages, model, host, timeout: answer,
    )


def _write_index_docs(tmp_path):
    (tmp_path / "bio.txt").write_text("La mitose est une division cellulaire.", encoding="utf-8")
    (tmp_path / "plantes.txt").write_text(
        "La photosynthese convertit la lumiere.", encoding="utf-8"
    )


def test_index_builds_and_jsons(
    tmp_path, monkeypatch, isolated_config, isolated_data, capture_audit
):
    _write_index_docs(tmp_path)
    _patch_index_embed(monkeypatch)
    stats = tmp_path / "stats.json"
    result = runner.invoke(app, ["index", str(tmp_path), "--json", str(stats)])
    assert result.exit_code == 0, result.stdout
    assert "bloc(s) indexes" in result.stdout
    payload = json.loads(stats.read_text(encoding="utf-8"))
    assert payload["added"] == 2
    assert payload["chunks_total"] == 2
    assert payload["stages"]["catalog"] == "ok"
    assert payload["stages"]["lexical"] == "ok"
    assert capture_audit[-1]["action"] == "index"


def test_index_reuses_embeddings_after_rename(
    tmp_path, monkeypatch, isolated_config, isolated_data
):
    _write_index_docs(tmp_path)
    _patch_index_embed(monkeypatch)
    assert runner.invoke(app, ["index", str(tmp_path)]).exit_code == 0

    (tmp_path / "bio.txt").rename(tmp_path / "biologie.txt")
    result = runner.invoke(app, ["index", str(tmp_path)])
    assert result.exit_code == 0, result.stdout
    assert "1 reutilise(s)" in result.stdout
    assert "1 retire(s)" in result.stdout
    hits = cli_commands.index_mod.lexical_search("mitose")
    assert hits[0].path.endswith("biologie.txt")


def test_index_uses_config_roots(tmp_path, monkeypatch, isolated_config, isolated_data):
    _write_index_docs(tmp_path)
    isolated_config["general"]["roots"] = [str(tmp_path)]
    _patch_index_embed(monkeypatch)
    result = runner.invoke(app, ["index"])
    assert result.exit_code == 0, result.stdout
    assert "2 document(s)" in result.stdout


def test_index_no_documents(tmp_path, isolated_config, isolated_data):
    result = runner.invoke(app, ["index", str(tmp_path)])
    assert result.exit_code == 1
    assert "Aucun document texte" in result.stdout


def test_index_invalid_max_files(tmp_path, isolated_config, isolated_data):
    result = runner.invoke(app, ["index", str(tmp_path), "--max-files", "0"])
    assert result.exit_code == 1
    assert "max-files" in result.stdout


def test_index_invalid_cache_max_rows(tmp_path, isolated_config, isolated_data):
    result = runner.invoke(app, ["index", str(tmp_path), "--cache-max-rows", "-1"])
    assert result.exit_code == 1
    assert "cache-max-rows" in result.stdout


def test_index_reports_cache_evictions(tmp_path, monkeypatch, isolated_config, isolated_data):
    _write_index_docs(tmp_path)
    _patch_index_embed(monkeypatch)
    stats = tmp_path / "stats.json"
    result = runner.invoke(
        app,
        ["index", str(tmp_path), "--cache-max-rows", "1", "--json", str(stats)],
    )
    assert result.exit_code == 0, result.stdout
    assert "1 cache(s) evince(s)" in result.stdout
    payload = json.loads(stats.read_text(encoding="utf-8"))
    assert payload["cache_evicted"] == 1


def test_index_invalid_cache_max_age_days(tmp_path, isolated_config, isolated_data):
    result = runner.invoke(app, ["index", str(tmp_path), "--cache-max-age-days", "-1"])
    assert result.exit_code == 1
    assert "cache-max-age-days" in result.stdout


def test_index_optimize_reports_maintenance(tmp_path, monkeypatch, isolated_config, isolated_data):
    _write_index_docs(tmp_path)
    _patch_index_embed(monkeypatch)
    stats = tmp_path / "stats.json"
    result = runner.invoke(app, ["index", str(tmp_path), "--optimize", "--json", str(stats)])
    assert result.exit_code == 0, result.stdout
    assert "Maintenance SQLite" in result.stdout
    payload = json.loads(stats.read_text(encoding="utf-8"))
    assert payload["optimized"] is True


def test_index_resumes_missing_embeddings(tmp_path, monkeypatch, isolated_config, isolated_data):
    _write_index_docs(tmp_path)
    first = runner.invoke(app, ["index", str(tmp_path), "--no-semantic"])
    assert first.exit_code == 0, first.stdout

    _patch_index_embed(monkeypatch)
    stats = tmp_path / "stats.json"
    second = runner.invoke(app, ["index", str(tmp_path), "--json", str(stats)])
    assert second.exit_code == 0, second.stdout
    assert "Reprise : 2 document(s), 2 bloc(s)" in second.stdout
    payload = json.loads(stats.read_text(encoding="utf-8"))
    assert payload["resumed_documents"] == 2
    assert payload["resumed_chunks"] == 2
    assert payload["coverage"] == 1.0


def test_index_embedding_unavailable_keeps_lexical_index(
    tmp_path, monkeypatch, isolated_config, isolated_data
):
    _write_index_docs(tmp_path)

    def boom(texts, model, host, timeout):
        raise cli_commands.organize_mod.EmbeddingError("down")

    monkeypatch.setattr(cli_commands.index_mod.organize, "ollama_embed", boom)
    result = runner.invoke(app, ["index", str(tmp_path)])
    assert result.exit_code == 0, result.stdout
    assert "Etape semantique incomplete" in result.stdout
    assert "couverture 0%" in result.stdout
    hits = cli_commands.index_mod.lexical_search("mitose")
    assert hits[0].path.endswith("bio.txt")


def test_ask_answers_with_sources(tmp_path, monkeypatch, isolated_config, isolated_data):
    _write_index_docs(tmp_path)
    _patch_index_embed(monkeypatch)
    built = runner.invoke(app, ["index", str(tmp_path)])
    assert built.exit_code == 0, built.stdout

    _patch_ask_chat(monkeypatch)
    result = runner.invoke(app, ["ask", "Parle-moi de la mitose."])
    assert result.exit_code == 0, result.stdout
    assert "Reponse" in result.stdout
    assert "La mitose divise la cellule" in result.stdout
    assert "Sources" in result.stdout
    assert "bio.txt" in result.stdout


def test_ask_falls_back_to_lexical_index(tmp_path, monkeypatch, isolated_config, isolated_data):
    _write_index_docs(tmp_path)

    def boom(texts, model, host, timeout):
        raise cli_commands.organize_mod.EmbeddingError("down")

    monkeypatch.setattr(cli_commands.index_mod.organize, "ollama_embed", boom)
    assert runner.invoke(app, ["index", str(tmp_path)]).exit_code == 0
    _patch_ask_chat(monkeypatch)
    result = runner.invoke(app, ["ask", "mitose"])
    assert result.exit_code == 0, result.stdout
    assert "Recherche lexicale" in result.stdout
    assert "bio.txt" in result.stdout


def test_ask_writes_json(tmp_path, monkeypatch, isolated_config, isolated_data):
    _write_index_docs(tmp_path)
    _patch_index_embed(monkeypatch)
    assert runner.invoke(app, ["index", str(tmp_path)]).exit_code == 0

    _patch_ask_chat(monkeypatch)
    out = tmp_path / "answer.json"
    result = runner.invoke(
        app,
        ["ask", "mitose", "--top", "1", "--embed-model", "test-embed", "--json", str(out)],
    )
    assert result.exit_code == 0, result.stdout
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["answer"].startswith("La mitose")
    assert payload["top"] == 1
    assert payload["lang"] == "auto"
    assert payload["sources"][0]["path"].endswith("bio.txt")


def test_search_writes_json(tmp_path, monkeypatch, isolated_config, isolated_data):
    _write_index_docs(tmp_path)
    _patch_index_embed(monkeypatch)
    assert runner.invoke(app, ["index", str(tmp_path)]).exit_code == 0

    out = tmp_path / "search.json"
    result = runner.invoke(
        app, ["search", "mitose", "--mode", "lexical", "--top", "1", "--json", str(out)]
    )
    assert result.exit_code == 0, result.stdout
    assert "Resultats (lexical)" in result.stdout
    assert "mitose" in result.stdout.lower()
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["mode"] == "lexical"
    assert payload["count"] == 1
    assert payload["results"][0]["path"].endswith("bio.txt")
    assert payload["index"]["exists"] is True


def test_search_falls_back_and_validates_options(
    tmp_path, monkeypatch, isolated_config, isolated_data
):
    _write_index_docs(tmp_path)
    _patch_index_embed(monkeypatch)
    assert runner.invoke(app, ["index", str(tmp_path)]).exit_code == 0

    def boom(texts, model, host, timeout):
        raise cli_commands.organize_mod.EmbeddingError("down")

    monkeypatch.setattr(cli_commands.index_mod.organize, "ollama_embed", boom)
    out = tmp_path / "fallback.json"
    fallback = runner.invoke(app, ["search", "mitose", "--json", str(out)])
    assert fallback.exit_code == 0, fallback.stdout
    assert "Recherche lexicale" in fallback.stdout
    assert "mitose" in fallback.stdout.lower()
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["mode"] == "lexical"
    assert "Semantique indisponible" in payload["warning"]

    semantic = runner.invoke(app, ["search", "mitose", "--mode", "semantic"])
    assert semantic.exit_code == 1
    assert "Recherche impossible" in semantic.stdout

    for args in (["--mode", "bogus"], ["--top", "0"]):
        result = runner.invoke(app, ["search", "mitose", *args])
        assert result.exit_code == 1, (args, result.stdout)

    assert runner.invoke(app, ["search", "  "]).exit_code == 1


def test_search_without_index(tmp_path, isolated_config, isolated_data):
    result = runner.invoke(app, ["search", "mitose"])
    assert result.exit_code == 1
    assert "Index introuvable" in result.stdout


def test_ask_without_index(tmp_path, isolated_config, isolated_data):
    result = runner.invoke(app, ["ask", "mitose"])
    assert result.exit_code == 1
    assert "Index introuvable" in result.stdout
    assert "trove index" in result.stdout


def test_ask_chat_unavailable(tmp_path, monkeypatch, isolated_config, isolated_data):
    _write_index_docs(tmp_path)
    _patch_index_embed(monkeypatch)
    assert runner.invoke(app, ["index", str(tmp_path)]).exit_code == 0

    def boom(messages, model, host, timeout):
        raise cli_commands.revise_mod.ChatUnavailable("down")

    monkeypatch.setattr(cli_commands.index_mod, "_chat_text", boom)
    result = runner.invoke(app, ["ask", "mitose"])
    assert result.exit_code == 1
    assert "ollama serve" in result.stdout


def test_ask_invalid_options(tmp_path, isolated_config, isolated_data):
    empty = runner.invoke(app, ["ask", "   "])
    assert empty.exit_code == 1
    assert "Question vide" in empty.stdout

    for args in (["--top", "0"], ["--top", "99"], ["--lang", "xx"]):
        result = runner.invoke(app, ["ask", "mitose", *args])
        assert result.exit_code == 1, (args, result.stdout)
