"""Core engine for trove: environment detection, profiles and configuration."""

from __future__ import annotations

from trove.core.config import load_config, save_config
from trove.core.environment import detect_environment
from trove.core.profiles import Profile, recommend

__all__ = [
    "detect_environment",
    "recommend",
    "Profile",
    "load_config",
    "save_config",
]
