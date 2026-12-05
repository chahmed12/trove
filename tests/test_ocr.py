"""Tests for local OCR helpers (no real Tesseract required)."""

from __future__ import annotations

import sys
import types
from pathlib import Path

import pytest

from trove.core import ocr


def test_parse_languages_variants():
    assert ocr.parse_languages(None) == ["ara", "fra", "eng"]
    assert ocr.parse_languages("ara+fra, eng") == ["ara", "fra", "eng"]
    assert ocr.parse_languages("") == ["ara", "fra", "eng"]
    assert ocr.parse_languages(["fra", "ara"]) == ["fra", "ara"]


def test_resolve_languages_reports_missing_and_dedupes():
    chosen, missing = ocr.resolve_languages(["ara", "fra", "fra"], ["eng", "fra"])
    assert chosen == ["fra"]
    assert missing == ["ara"]


def test_available_languages_parses_list(monkeypatch):
    output = "List of available languages in C:\\x (2):\neng\nfra\n\n"

    assert ocr.available_languages(lambda cmd: output) == ["eng", "fra"]


def test_available_languages_handles_failure():
    def boom(cmd):
        raise ocr.OcrError("no tesseract")

    assert ocr.available_languages(boom) == []


def test_ocr_image_builds_command():
    calls: list[list[str]] = []

    def run(cmd):
        calls.append(list(cmd))
        return "  hello  \n"

    text = ocr.ocr_image("page.png", ["fra", "eng"], run)
    assert text == "hello"
    cmd = calls[0]
    assert cmd[:4] == ["tesseract", "page.png", "stdout", "-l"]
    assert cmd[4] == "fra+eng"
    assert "--psm" in cmd


def test_ocr_image_requires_language():
    with pytest.raises(ocr.OcrError):
        ocr.ocr_image("page.png", [])


def test_ocr_file_rejects_unsupported_format():
    result = ocr.ocr_file("notes.docx", ["eng"])
    assert not result.ok
    assert result.error == "format non supporte"


def test_ocr_file_reports_backend_error():
    def boom(cmd):
        raise ocr.OcrError("tesseract crashed")

    result = ocr.ocr_file("page.png", ["eng"], boom)
    assert not result.ok
    assert "crashed" in result.error


def test_collect_targets_recursive_and_filtered(tmp_path):
    (tmp_path / "a.png").write_bytes(b"x")
    (tmp_path / "notes.txt").write_text("x")
    sub = tmp_path / "sub"
    sub.mkdir()
    (sub / "b.jpg").write_bytes(b"x")
    (sub / "readme.md").write_text("x")

    recursive = ocr.collect_targets([tmp_path], recursive=True)
    assert [path.name for path in recursive] == ["a.png", "b.jpg"]

    shallow = ocr.collect_targets([tmp_path], recursive=False)
    assert [path.name for path in shallow] == ["a.png"]


def test_write_result_sidecar_and_overwrite(tmp_path):
    source = tmp_path / "a.png"
    source.write_bytes(b"x")
    result = ocr.OcrResult(path=str(source), ok=True, text="hello", pages=1, langs=["eng"])

    target, reason = ocr.write_result(result)
    assert target == tmp_path / "a.png.txt"
    assert target is not None and target.read_text(encoding="utf-8") == "hello\n"

    again, reason = ocr.write_result(result)
    assert again is None and reason == "existe deja"

    _, reason = ocr.write_result(result, overwrite=True)
    assert reason is None


def test_write_result_preserves_arabic_utf8(tmp_path):
    source = tmp_path / "a.png"
    source.write_bytes(b"x")
    result = ocr.OcrResult(path=str(source), ok=True, text="تقارير 2026", pages=1, langs=["ara"])
    target, reason = ocr.write_result(result)
    assert reason is None and target is not None
    assert target.read_text(encoding="utf-8") == "تقارير 2026\n"


def test_write_result_into_directory(tmp_path):
    source = tmp_path / "a.png"
    source.write_bytes(b"x")
    result = ocr.OcrResult(path=str(source), ok=True, text="hi", pages=1)
    target, _reason = ocr.write_result(result, out_dir=tmp_path / "out")
    assert target == tmp_path / "out" / "a.png.txt"
    assert target is not None and target.exists()


def test_write_result_skips_failed(monkeypatch, tmp_path):
    result = ocr.OcrResult(path=str(tmp_path / "a.png"), ok=False, error="boom")
    assert ocr.write_result(result) == (None, "aucun texte")


def test_ocr_pdf_renders_each_page(monkeypatch):
    class FakePixmap:
        def save(self, target):
            Path(target).write_bytes(b"png")

    class FakePage:
        def get_pixmap(self, dpi=200):
            return FakePixmap()

    class FakeDocument:
        def __iter__(self):
            return iter([FakePage(), FakePage()])

        def close(self):
            return None

    fake_fitz = types.SimpleNamespace(open=lambda path: FakeDocument())
    monkeypatch.setitem(sys.modules, "fitz", fake_fitz)

    calls: list[list[str]] = []

    def run(cmd):
        calls.append(list(cmd))
        return "page text"

    text, pages = ocr.ocr_pdf("doc.pdf", ["fra"], run)
    assert pages == 2
    assert text.count("page text") == 2
    assert "--- page 1 ---" in text and "--- page 2 ---" in text
    assert len(calls) == 2
    assert calls[0][1].endswith(".png")
