"""Tests for the standalone HTML report and the status dashboard."""

from __future__ import annotations

from typer.testing import CliRunner

from trove import __version__
from trove.cli import app
from trove.cli import commands as cli_commands
from trove.core.index import IndexInfo
from trove.core.report import human_size, render_html
from trove.core.scanner import FileEntry, ScanResult, SpecialDir, Stat
from trove.core.state import Action

runner = CliRunner()


def _scan() -> ScanResult:
    return ScanResult(
        roots=["C:/Users/<admin>/Documents"],
        total_files=3,
        total_dirs=2,
        total_size=4096,
        errors=1,
        by_category={"Images": Stat(2, 3072), "Textes": Stat(1, 1024)},
        by_extension={".png": Stat(2, 3072), ".txt": Stat(1, 1024)},
        big_files=[FileEntry("C:/<script>alert(1)</script>.bin", 2048)],
        special_dirs=[SpecialDir("C:/tmp/__pycache__", "__pycache__", 512, 4)],
    )


def test_human_size():
    assert human_size(512) == "512 B"
    assert human_size(1024) == "1.0 Ko"
    assert human_size(3 * 1024 * 1024) == "3.0 Mo"


def test_report_escapes_content_and_includes_sections(make_report):
    history = [
        Action(1, "2026-01-01T00:00:00+00:00", "archive", "archive", "/tmp/<b>x</b>", 10, None)
    ]
    page = render_html(
        _scan(),
        version="1.0.0",
        environment=make_report(),
        index=IndexInfo(
            path="/data/index.sqlite3",
            exists=True,
            documents=2,
            chunks=5,
            model="embed",
            built_at="2026-01-01T00:00:00+00:00",
        ),
        history=history,
        profile="cpu-ok",
        generated="2026-01-01T00:00:00+00:00",
    )
    assert page.startswith("<!doctype html>")
    assert "trove v1.0.0" in page
    assert "<script>alert(1)</script>" not in page
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page
    assert "&lt;b&gt;x&lt;/b&gt;" in page
    assert "Images" in page
    assert "Dossiers techniques" in page
    assert "Assistant local (RAG)" in page
    assert "cpu-ok" in page
    assert "archive" in page


def test_report_without_optional_sections():
    page = render_html(ScanResult(roots=[]), version="1.0.0", generated="now")
    assert "<h2>Par categorie</h2>" not in page
    assert "<h2>Gros fichiers</h2>" not in page
    assert "Assistant local (RAG)" not in page
    assert "Machine et outils" not in page
    assert "Activite recente" not in page


def test_report_index_absent_and_profile_only(make_report):
    page = render_html(
        _scan(),
        version="1.0.0",
        index=IndexInfo(path="/data/index.sqlite3", exists=False),
        profile="cpu-ok",
    )
    assert "Aucun index local" in page
    assert "cpu-ok" in page
    assert "Machine et outils" in page


def test_report_cli(monkeypatch, make_report, isolated_config, isolated_data, tmp_path):
    monkeypatch.setattr(cli_commands, "scan_roots", lambda *a, **k: _scan())
    monkeypatch.setattr(cli_commands, "detect_environment", lambda: make_report())
    monkeypatch.setattr(
        cli_commands.index_mod,
        "index_info",
        lambda: IndexInfo(path="/data/index.sqlite3", exists=True, documents=1, chunks=1),
    )
    out = tmp_path / "out" / "report.html"
    result = runner.invoke(app, ["report", str(tmp_path), "--out", str(out)])
    assert result.exit_code == 0, result.stdout
    assert out.exists()
    page = out.read_text(encoding="utf-8")
    assert "trove" in page
    assert "Rapport HTML" in result.stdout

    opened: list[str] = []
    monkeypatch.setattr(cli_commands.webbrowser, "open", lambda uri: opened.append(uri) or True)
    again = runner.invoke(app, ["report", str(tmp_path), "--out", str(out), "--open"])
    assert again.exit_code == 0, again.stdout
    assert opened


def test_report_cli_open_failure(
    monkeypatch, make_report, isolated_config, isolated_data, tmp_path
):
    monkeypatch.setattr(cli_commands, "scan_roots", lambda *a, **k: _scan())
    monkeypatch.setattr(cli_commands, "detect_environment", lambda: make_report())
    monkeypatch.setattr(
        cli_commands, "webbrowser", type("W", (), {"open": staticmethod(lambda uri: False)})
    )
    result = runner.invoke(
        app, ["report", str(tmp_path), "--out", str(tmp_path / "r.html"), "--open"]
    )
    assert result.exit_code == 0, result.stdout
    assert "Navigateur indisponible" in result.stdout


def test_report_cli_write_error(monkeypatch, make_report, isolated_config, isolated_data, tmp_path):
    monkeypatch.setattr(cli_commands, "scan_roots", lambda *a, **k: _scan())
    monkeypatch.setattr(cli_commands, "detect_environment", lambda: make_report())
    target = tmp_path / "blocked"
    target.mkdir()
    result = runner.invoke(app, ["report", str(tmp_path), "--out", str(target)])
    assert result.exit_code == 1
    assert "Ecriture impossible" in result.stdout


def test_status_with_index_and_history(monkeypatch, make_report, isolated_config, isolated_data):
    monkeypatch.setattr(cli_commands, "detect_environment", lambda: make_report())
    monkeypatch.setattr(
        cli_commands.index_mod,
        "index_info",
        lambda: IndexInfo(
            path="/data/index.sqlite3",
            exists=True,
            documents=2,
            chunks=7,
            model="embed",
            built_at="2026-01-01",
            cache_rows=3,
            db_size=2048,
            journal_mode="wal",
            optimized_at="2026-01-02",
        ),
    )
    cli_commands.state.record("archive", "/x/a.txt", "archive", 12)
    result = runner.invoke(app, ["status"])
    assert result.exit_code == 0, result.stdout
    assert f"v{__version__}" in result.stdout
    assert "test-embed" in result.stdout
    assert "Documents" in result.stdout
    assert "embed" in result.stdout
    assert "Journal SQLite" in result.stdout
    assert "wal" in result.stdout
    assert "2.0 Ko" in result.stdout
    assert "Optimise" in result.stdout
    assert "installe" in result.stdout
    assert "archive" in result.stdout


def test_status_without_index_or_history(monkeypatch, make_report, isolated_config, isolated_data):
    monkeypatch.setattr(cli_commands, "detect_environment", lambda: make_report())
    monkeypatch.setattr(
        cli_commands.index_mod,
        "index_info",
        lambda: IndexInfo(path="/data/index.sqlite3", exists=False),
    )
    monkeypatch.setattr(cli_commands.state, "recent", lambda *a, **k: [])
    result = runner.invoke(app, ["status"])
    assert result.exit_code == 0, result.stdout
    assert "aucun index" in result.stdout
    assert "Aucune action" in result.stdout
