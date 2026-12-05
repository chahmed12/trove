"""Cross-platform hardware and tool detection.

Nothing here is tied to a single machine: every probe is best-effort and falls
back to an explicit "unknown" instead of raising. This is what lets ``trove``
auto-tune to a laptop without a GPU, an Apple Silicon mac or a GPU workstation.
"""

from __future__ import annotations

import json
import platform
import shutil
import subprocess
import sys
from dataclasses import dataclass, field

import psutil


def _run(cmd: list[str], timeout: float = 5.0) -> str | None:
    """Run a command and return combined output, or ``None`` on any failure."""
    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            encoding="utf-8",
            errors="replace",
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    out = (result.stdout or "").strip()
    if not out:
        out = (result.stderr or "").strip()
    return out or None


@dataclass
class CPUInfo:
    model: str
    cores: int | None
    threads: int | None


@dataclass
class MemoryInfo:
    total_gb: float
    available_gb: float


@dataclass
class GPUInfo:
    name: str
    vram_gb: float | None
    vendor: str  # nvidia | amd | apple | intel | unknown


@dataclass
class DiskInfo:
    mount: str
    total_gb: float
    free_gb: float


@dataclass
class ToolStatus:
    name: str
    found: bool
    version: str | None = None
    path: str | None = None
    required: bool = False
    note: str | None = None


@dataclass
class EnvironmentReport:
    os_name: str
    os_version: str
    arch: str
    python: str
    cpu: CPUInfo
    memory: MemoryInfo
    gpus: list[GPUInfo] = field(default_factory=list)
    disks: list[DiskInfo] = field(default_factory=list)
    tools: list[ToolStatus] = field(default_factory=list)

    @property
    def max_vram_gb(self) -> float:
        values = [g.vram_gb for g in self.gpus if g.vram_gb]
        return max(values) if values else 0.0

    @property
    def has_discrete_gpu(self) -> bool:
        return any(
            g.vendor in {"nvidia", "amd", "apple"} and (g.vram_gb or 0) >= 2 for g in self.gpus
        )

    def tool(self, name: str) -> ToolStatus | None:
        for item in self.tools:
            if item.name == name:
                return item
        return None


def detect_cpu() -> CPUInfo:
    model = platform.processor() or platform.machine() or "unknown"
    try:
        cores = psutil.cpu_count(logical=False)
    except Exception:  # pragma: no cover - psutil edge cases
        cores = None
    try:
        threads = psutil.cpu_count(logical=True)
    except Exception:  # pragma: no cover
        threads = None
    return CPUInfo(model=model, cores=cores, threads=threads)


def detect_memory() -> MemoryInfo:
    try:
        vm = psutil.virtual_memory()
        total = round(vm.total / (1024**3), 1)
        available = round(vm.available / (1024**3), 1)
    except Exception:  # pragma: no cover
        total = available = 0.0
    return MemoryInfo(total_gb=total, available_gb=available)


def _gpu_nvidia() -> list[GPUInfo]:
    out = _run(
        [
            "nvidia-smi",
            "--query-gpu=name,memory.total",
            "--format=csv,noheader,nounits",
        ]
    )
    if not out:
        return []
    gpus: list[GPUInfo] = []
    for line in out.splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) >= 2 and parts[0]:
            try:
                vram = round(float(parts[1]) / 1024, 1)
            except ValueError:
                vram = None
            gpus.append(GPUInfo(parts[0], vram, "nvidia"))
    return gpus


def _gpu_amd() -> list[GPUInfo]:
    out = _run(["rocm-smi", "--showproductname", "--json"])
    if not out:
        return []
    try:
        data = json.loads(out)
    except json.JSONDecodeError:
        return []
    gpus: list[GPUInfo] = []
    for key, value in data.items():
        if not isinstance(value, dict):
            continue
        name = value.get("Card series") or value.get("Card SKU") or key
        gpus.append(GPUInfo(str(name), None, "amd"))
    return gpus


def _gpu_apple() -> list[GPUInfo]:
    if platform.system() != "Darwin":
        return []
    out = _run(["system_profiler", "SPDisplaysDataType", "-json"])
    if not out:
        return []
    try:
        data = json.loads(out)
    except json.JSONDecodeError:
        return []
    gpus: list[GPUInfo] = []
    for item in data.get("SPDisplaysDataType", []):
        name = item.get("sppci_model") or item.get("_name") or "Apple GPU"
        gpus.append(GPUInfo(str(name), None, "apple"))
    return gpus


def detect_gpus() -> list[GPUInfo]:
    """Best-effort GPU detection across vendors and platforms."""
    gpus = _gpu_nvidia()
    if not gpus:
        gpus = _gpu_amd()
    if not gpus:
        gpus = _gpu_apple()
    if not gpus:
        gpus = [GPUInfo("(non detecte)", None, "unknown")]
    return gpus


def detect_disks() -> list[DiskInfo]:
    disks: list[DiskInfo] = []
    seen: set[str] = set()
    try:
        partitions = psutil.disk_partitions(all=False)
    except Exception:  # pragma: no cover
        partitions = []
    for part in partitions:
        mount = part.mountpoint
        if mount in seen:
            continue
        try:
            usage = psutil.disk_usage(mount)
        except Exception:  # pragma: no cover - unreadable / disconnected drive
            continue
        seen.add(mount)
        disks.append(
            DiskInfo(
                mount=mount,
                total_gb=round(usage.total / (1024**3), 1),
                free_gb=round(usage.free / (1024**3), 1),
            )
        )
    return disks


def detect_tesseract_langs() -> list[str]:
    out = _run(["tesseract", "--list-langs"])
    if not out:
        return []
    langs = []
    for line in out.splitlines():
        line = line.strip()
        if not line or line.lower().startswith("list of available"):
            continue
        langs.append(line)
    return langs


def _tool(
    name: str,
    version_args: list[str] | None = None,
    required: bool = False,
    note: str | None = None,
) -> ToolStatus:
    path = shutil.which(name)
    version = None
    if path:
        raw = _run(version_args or [name, "--version"])
        if raw:
            version = raw.splitlines()[0][:80]
    return ToolStatus(
        name=name,
        found=bool(path),
        version=version,
        path=path,
        required=required,
        note=note,
    )


def detect_tools() -> list[ToolStatus]:
    tools = [
        _tool("ollama", note="IA locale (organize/index/revise/ask)"),
        _tool("tesseract", ["tesseract", "--version"], note="OCR des PDF scannes"),
        _tool("git", note="optionnel"),
        _tool("ffmpeg", ["ffmpeg", "-version"], note="optionnel (media)"),
        _tool("pandoc", note="optionnel (conversions)"),
    ]
    tesseract = next((t for t in tools if t.name == "tesseract" and t.found), None)
    if tesseract is not None:
        langs = detect_tesseract_langs()
        missing = [lang for lang in ("ara", "fra") if langs and lang not in langs]
        if langs:
            tesseract.note = "langues: " + ", ".join(langs)
            if missing:
                tesseract.note += " | manquantes: " + ", ".join(missing)
    return tools


def detect_environment() -> EnvironmentReport:
    return EnvironmentReport(
        os_name=platform.system(),
        os_version=platform.release(),
        arch=platform.machine(),
        python=sys.version.split()[0],
        cpu=detect_cpu(),
        memory=detect_memory(),
        gpus=detect_gpus(),
        disks=detect_disks(),
        tools=detect_tools(),
    )
