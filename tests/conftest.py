"""Shared pytest fixtures."""

from __future__ import annotations

import pytest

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
