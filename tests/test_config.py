"""Configuration round-trip and hardware adaptation."""

from __future__ import annotations

import sys

import pytest

from trove.core.config import (
    config_from_hardware,
    default_config,
    dumps_config,
    load_config,
    save_config,
)


def test_roundtrip(tmp_path):
    path = tmp_path / "config.toml"
    data = default_config()
    data["ai"]["num_ctx"] = 4096
    data["ocr"]["langs"] = ["ara", "fra"]
    save_config(data, path)
    loaded = load_config(path)
    assert loaded["ai"]["num_ctx"] == 4096
    assert loaded["ocr"]["langs"] == ["ara", "fra"]
    assert loaded["general"]["archive_dest"] == "D:/Archive"


def test_dumps_is_valid_toml(tmp_path):
    if sys.version_info >= (3, 11):
        import tomllib
    else:  # pragma: no cover - Python 3.10 fallback
        import tomli as tomllib

    text = dumps_config(default_config())
    parsed = tomllib.loads(text)
    assert parsed["ai"]["embed_model"]
    assert parsed["hardware"]["profile"]


def test_config_from_hardware(make_report):
    from trove.core.profiles import CPU_OK

    report = make_report(ram=16.0)
    cfg = config_from_hardware(report, CPU_OK)
    assert cfg["hardware"]["profile"] == "cpu-ok"
    assert cfg["ai"]["chat_model"] == CPU_OK.chat_model
    assert cfg["hardware"]["ram_gb"] == 16.0


def test_missing_file_returns_defaults(tmp_path):
    missing = tmp_path / "nope.toml"
    cfg = load_config(missing)
    assert cfg["ai"]["enabled"] is True


def test_invalid_toml_raises(tmp_path):
    if sys.version_info >= (3, 11):
        import tomllib
    else:  # pragma: no cover - Python 3.10 fallback
        import tomli as tomllib

    path = tmp_path / "bad.toml"
    path.write_text("[ai\nenabled = true", encoding="utf-8")
    with pytest.raises(tomllib.TOMLDecodeError):
        load_config(path)


def test_partial_config_merges_defaults(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text("[ai]\nenabled = false\n", encoding="utf-8")
    cfg = load_config(path)
    assert cfg["ai"]["enabled"] is False
    assert cfg["ocr"]["langs"] == ["ara", "fra", "eng"]
    assert cfg["general"]["archive_dest"] == "D:/Archive"
