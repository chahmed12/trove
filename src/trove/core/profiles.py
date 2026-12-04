"""Hardware-aware model profiles.

No model is hard-coded to one machine: the profile is chosen from what the
detection layer reports, with a safe universal fallback that never crashes.
"""

from __future__ import annotations

from dataclasses import dataclass

from trove.core.environment import EnvironmentReport


@dataclass(frozen=True)
class Profile:
    name: str
    embed_model: str
    chat_model: str
    classify_model: str
    num_ctx: int
    notes: str
    ai_enabled: bool = True


MINIMAL = Profile(
    name="minimal",
    embed_model="",
    chat_model="",
    classify_model="",
    num_ctx=2048,
    notes="Ollama absent ou RAM < 8 Go : classement heuristique, IA (revise/ask) desactivee.",
    ai_enabled=False,
)

CPU_LOW = Profile(
    name="cpu-low",
    embed_model="qwen3-embedding:0.6b",
    chat_model="qwen3:4b",
    classify_model="qwen3:4b",
    num_ctx=4096,
    notes="CPU 8-12 Go : modeles legers, batch lent mais fonctionnel.",
)

CPU_OK = Profile(
    name="cpu-ok",
    embed_model="qwen3-embedding:0.6b",
    chat_model="qwen3:4b",
    classify_model="qwen3:4b",
    num_ctx=8192,
    notes="CPU >= 16 Go : bon compromis vitesse/qualite (qwen3:8b en option).",
)

GPU_6 = Profile(
    name="gpu-6gb",
    embed_model="qwen3-embedding:0.6b",
    chat_model="qwen3:8b",
    classify_model="qwen3:8b",
    num_ctx=8192,
    notes="GPU ~6 Go : rapide, bonne qualite multilingue.",
)

GPU_12 = Profile(
    name="gpu-12gb+",
    embed_model="qwen3-embedding:4b",
    chat_model="qwen3:14b",
    classify_model="qwen3:8b",
    num_ctx=16384,
    notes="GPU >= 12 Go : qualite maximale.",
)

APPLE = Profile(
    name="apple-metal",
    embed_model="qwen3-embedding:0.6b",
    chat_model="qwen3:8b",
    classify_model="qwen3:8b",
    num_ctx=8192,
    notes="Apple Silicon (Metal) : acceleration GPU integree.",
)

PROFILES: dict[str, Profile] = {p.name: p for p in (MINIMAL, CPU_LOW, CPU_OK, GPU_6, GPU_12, APPLE)}


def recommend(report: EnvironmentReport) -> Profile:
    """Pick a profile from detected hardware. Always returns something usable."""
    ollama = report.tool("ollama")
    has_ollama = bool(ollama and ollama.found)
    ram = report.memory.total_gb
    vram = report.max_vram_gb

    if not has_ollama or ram < 8:
        return MINIMAL

    if vram >= 12:
        return GPU_12
    if vram >= 6:
        return GPU_6

    is_apple = report.os_name == "Darwin" and any(g.vendor == "apple" for g in report.gpus)
    if is_apple and ram >= 16:
        return APPLE

    if ram >= 16:
        return CPU_OK
    return CPU_LOW


def pull_commands(profile: Profile) -> list[str]:
    """``ollama pull`` commands needed to realize a profile."""
    if not profile.ai_enabled:
        return []
    models = []
    for model in (profile.embed_model, profile.chat_model, profile.classify_model):
        if model and model not in models:
            models.append(model)
    return [f"ollama pull {model}" for model in models]
