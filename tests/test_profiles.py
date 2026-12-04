"""Profile recommendation must adapt to hardware, never be machine-specific."""

from __future__ import annotations

from trove.core.profiles import CPU_LOW, CPU_OK, GPU_6, GPU_12, MINIMAL, recommend


def test_no_ollama_is_minimal(make_report):
    assert recommend(make_report(ollama=False)) is MINIMAL


def test_low_ram_is_minimal(make_report):
    assert recommend(make_report(ram=6.0)) is MINIMAL


def test_cpu_16gb(make_report):
    assert recommend(make_report(ram=16.0, vram=0.0)) is CPU_OK


def test_cpu_10gb(make_report):
    assert recommend(make_report(ram=10.0)) is CPU_LOW


def test_gpu_6gb(make_report):
    assert recommend(make_report(ram=16.0, vram=6.0)) is GPU_6


def test_gpu_12gb(make_report):
    assert recommend(make_report(ram=32.0, vram=12.0)) is GPU_12


def test_apple_metal(make_report):
    report = make_report(ram=16.0, os_name="Darwin", apple=True)
    assert recommend(report).name == "apple-metal"


def test_always_returns_profile(make_report):
    # even weird hardware must yield a usable object, not an exception
    report = make_report(ram=0.0, ollama=True)
    assert recommend(report) is not None
