"""CLI smoke tests using the click/typer test runner."""

from __future__ import annotations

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
