"""Category mapping tests."""

from __future__ import annotations

from trove.core.categories import category_for_path, category_for_suffix


def test_video_case_insensitive():
    assert category_for_suffix(".MP4") == "video"


def test_pdf_and_document():
    assert category_for_suffix(".pdf") == "pdf"
    assert category_for_suffix(".docx") == "document"


def test_data_and_code():
    assert category_for_suffix(".npy") == "data"
    assert category_for_suffix(".py") == "code"


def test_unknown_is_other():
    assert category_for_suffix(".weird") == "other"
    assert category_for_suffix("") == "other"


def test_category_for_path():
    assert category_for_path("/home/u/Report.PDF") == "pdf"
