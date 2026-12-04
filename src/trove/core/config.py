"""Configuration loading/saving (TOML), portable across platforms."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

from platformdirs import user_config_dir, user_data_dir

if sys.version_info >= (3, 11):  # pragma: no cover - version gate
    import tomllib
else:  # pragma: no cover - Python 3.10 fallback
    import tomli as tomllib

from trove.core.environment import EnvironmentReport
from trove.core.profiles import Profile

APP_NAME = "trove"


def config_dir() -> Path:
    return Path(user_config_dir(APP_NAME, APP_NAME))


def data_dir() -> Path:
    return Path(user_data_dir(APP_NAME, APP_NAME))


def config_path() -> Path:
    return config_dir() / "config.toml"


def default_config() -> dict[str, Any]:
    return {
        "general": {
            "roots": ["~/Downloads", "~/Documents", "~/Desktop"],
            "archive_dest": "D:/Archive",
        },
        "hardware": {
            "profile": "cpu-ok",
            "ram_gb": 0.0,
            "gpu": "unknown",
        },
        "ai": {
            "host": "http://127.0.0.1:11434",
            "embed_model": "qwen3-embedding:0.6b",
            "chat_model": "qwen3:4b",
            "classify_model": "qwen3:4b",
            "num_ctx": 8192,
            "enabled": True,
        },
        "ocr": {
            "langs": ["ara", "fra", "eng"],
        },
    }


def _merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def load_config(path: Path | None = None) -> dict[str, Any]:
    target = path or config_path()
    if not target.exists():
        return default_config()
    with target.open("rb") as handle:
        data = tomllib.load(handle)
    return _merge(default_config(), data)


def _format_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, list):
        return "[" + ", ".join(_format_value(item) for item in value) + "]"
    escaped = str(value).replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def dumps_config(data: dict[str, Any]) -> str:
    """Serialise a two-level nested dict to TOML (enough for trove's config)."""
    lines: list[str] = []
    scalars = {k: v for k, v in data.items() if not isinstance(v, dict)}
    for key, value in scalars.items():
        lines.append(f"{key} = {_format_value(value)}")
    if scalars:
        lines.append("")
    for table, values in data.items():
        if not isinstance(values, dict):
            continue
        lines.append(f"[{table}]")
        for key, value in values.items():
            lines.append(f"{key} = {_format_value(value)}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def save_config(data: dict[str, Any], path: Path | None = None) -> Path:
    target = path or config_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(dumps_config(data), encoding="utf-8")
    return target


def config_from_hardware(report: EnvironmentReport, profile: Profile) -> dict[str, Any]:
    cfg = default_config()
    cfg["hardware"]["profile"] = profile.name
    cfg["hardware"]["ram_gb"] = report.memory.total_gb
    gpu = report.gpus[0].name if report.gpus else "unknown"
    cfg["hardware"]["gpu"] = gpu
    cfg["ai"]["embed_model"] = profile.embed_model
    cfg["ai"]["chat_model"] = profile.chat_model
    cfg["ai"]["classify_model"] = profile.classify_model
    cfg["ai"]["num_ctx"] = profile.num_ctx
    cfg["ai"]["enabled"] = profile.ai_enabled
    return cfg
