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
