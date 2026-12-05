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


def test_gpu_amd_parse(monkeypatch):
    monkeypatch.setattr(
        environment,
        "_run",
        lambda *a, **k: '{"card0": {"Card series": "Radeon RX 6800"}}',
    )
    gpus = environment._gpu_amd()
    assert gpus[0].name == "Radeon RX 6800"
    assert gpus[0].vendor == "amd"


def test_gpu_amd_ignores_bad_json(monkeypatch):
    monkeypatch.setattr(environment, "_run", lambda *a, **k: "not json")
    assert environment._gpu_amd() == []


def test_gpu_apple_parse(monkeypatch):
    monkeypatch.setattr(environment.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(
        environment,
        "_run",
        lambda *a, **k: '{"SPDisplaysDataType": [{"sppci_model": "Apple M2 Pro"}]}',
    )
    gpus = environment._gpu_apple()
    assert gpus[0].name == "Apple M2 Pro"
    assert gpus[0].vendor == "apple"


def test_detect_disks_skips_unreadable(monkeypatch):
    import types

    partitions = [
        types.SimpleNamespace(mountpoint="/ok"),
        types.SimpleNamespace(mountpoint="/bad"),
    ]

    def fake_partitions(**kwargs):
        return partitions

    def fake_usage(mount):
        if mount == "/bad":
            raise OSError("drive gone")
        return types.SimpleNamespace(total=10 * 1024**3, free=2.5 * 1024**3)

    monkeypatch.setattr(environment.psutil, "disk_partitions", fake_partitions)
    monkeypatch.setattr(environment.psutil, "disk_usage", fake_usage)
    disks = environment.detect_disks()
    assert [(disk.mount, disk.total_gb, disk.free_gb) for disk in disks] == [("/ok", 10.0, 2.5)]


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
