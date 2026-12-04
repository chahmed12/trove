"""Detection helpers, with hardware probes mocked for portability."""

from __future__ import annotations

from trove.core import environment


def test_gpu_nvidia_parse(monkeypatch):
    monkeypatch.setattr(
        environment,
        "_run",
        lambda *a, **k: "Tesla T4, 15360\nGeForce RTX 3060, 12288",
    )
    gpus = environment._gpu_nvidia()
    assert gpus[0].name == "Tesla T4"
    assert gpus[0].vram_gb == 15.0
    assert gpus[1].vendor == "nvidia"


def test_detect_gpus_fallback_unknown(monkeypatch):
    monkeypatch.setattr(environment, "_gpu_nvidia", lambda: [])
    monkeypatch.setattr(environment, "_gpu_amd", lambda: [])
    monkeypatch.setattr(environment, "_gpu_apple", lambda: [])
    gpus = environment.detect_gpus()
    assert len(gpus) == 1
    assert gpus[0].vendor == "unknown"


def test_tool_found(monkeypatch):
    monkeypatch.setattr(environment.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(environment, "_run", lambda *a, **k: "v1.2.3\nmore")
    status = environment._tool("ollama")
    assert status.found is True
    assert status.version == "v1.2.3"


def test_tool_absent(monkeypatch):
    monkeypatch.setattr(environment.shutil, "which", lambda name: None)
    status = environment._tool("ollama")
    assert status.found is False
    assert status.version is None


def test_tesseract_langs(monkeypatch):
    monkeypatch.setattr(
        environment,
        "_run",
        lambda *a, **k: "List of available languages (3):\neng\nosd\nfra",
    )
    langs = environment.detect_tesseract_langs()
    assert langs == ["eng", "osd", "fra"]


def test_detect_environment_smoke(monkeypatch):
    monkeypatch.setattr(environment, "detect_cpu", lambda: environment.CPUInfo("c", 2, 4))
    monkeypatch.setattr(environment, "detect_memory", lambda: environment.MemoryInfo(16.0, 8.0))
    monkeypatch.setattr(environment, "detect_gpus", lambda: [])
    monkeypatch.setattr(environment, "detect_disks", lambda: [])
    monkeypatch.setattr(environment, "detect_tools", lambda: [])
    report = environment.detect_environment()
    assert report.memory.total_gb == 16.0
    assert report.tool("ollama") is None
