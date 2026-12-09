"""Shared pytest fixtures."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from trove.cli import commands as cli_commands
from trove.core import archive as archive_module
from trove.core import catalog as catalog_module
from trove.core import config as config_module
from trove.core import index as index_module
from trove.core import state as state_module
from trove.core.environment import (
    CPUInfo,
    EnvironmentReport,
    GPUInfo,
    MemoryInfo,
    ToolStatus,
)


@pytest.fixture
def make_report():
    def _make(
        ram: float = 16.0,
        vram: float = 0.0,
        ollama: bool = True,
        os_name: str = "Linux",
        apple: bool = False,
    ) -> EnvironmentReport:
        if apple:
            gpus = [GPUInfo("Apple M2", None, "apple")]
        elif vram:
            gpus = [GPUInfo("Fake GPU", vram, "nvidia")]
        else:
            gpus = [GPUInfo("(non detecte)", None, "unknown")]
        tools = [ToolStatus("ollama", ollama)]
        return EnvironmentReport(
            os_name=os_name,
            os_version="1.0",
            arch="x86_64",
            python="3.11.0",
            cpu=CPUInfo("Fake CPU", 4, 8),
            memory=MemoryInfo(ram, ram / 2),
            gpus=gpus,
            disks=[],
            tools=tools,
        )

    return _make


@pytest.fixture
def isolated_config(tmp_path, monkeypatch):
    path = tmp_path / "config.toml"
    config: dict[str, Any] = {
        "general": {"roots": [], "archive_dest": str(tmp_path / "vault")},
        "hardware": {"profile": "cpu-ok", "ram_gb": 16.0, "gpu": "unknown"},
        "ai": {
            "host": "http://127.0.0.1:11434",
            "embed_model": "test-embed",
            "chat_model": "test-chat",
            "classify_model": "test-chat",
            "num_ctx": 2048,
            "enabled": False,
        },
        "ocr": {"langs": ["eng"]},
    }
    monkeypatch.setattr(cli_commands, "config_path", lambda: path)
    monkeypatch.setattr(config_module, "config_path", lambda: path)
    monkeypatch.setattr(cli_commands, "load_config", lambda: config)
    return config


@pytest.fixture
def isolated_data(tmp_path, monkeypatch):
    data = tmp_path / "data"
    for module in (cli_commands, archive_module, catalog_module, index_module, state_module):
        monkeypatch.setattr(module, "data_dir", lambda: data)
    return data


@pytest.fixture
def capture_audit(monkeypatch):
    calls: list[dict[str, Any]] = []

    def record(action, path, category=None, size=0, detail=None, **kwargs):
        calls.append(
            {
                "action": action,
                "path": path,
                "category": category,
                "size": size,
                "detail": detail,
                **kwargs,
            }
        )

    monkeypatch.setattr(state_module, "record", record)
    return calls


@pytest.fixture
def make_tree(tmp_path):
    def _make(files: dict[str, bytes | str]) -> Path:
        for name, content in files.items():
            target = tmp_path / name
            target.parent.mkdir(parents=True, exist_ok=True)
            if isinstance(content, bytes):
                target.write_bytes(content)
            else:
                target.write_text(content, encoding="utf-8")
        return tmp_path

    return _make
