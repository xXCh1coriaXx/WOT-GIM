
import os
from unified.types import Config
from typing import Any, Callable

from textures.scripts.wot_discovery import (
    DEFAULT_CONFIG_PATH,
    normalize_defaults,
)
from unified.core.migrations import load_and_migrate_config, normalize_shadows as normalize_shadows
from unified.core.schema import (
    DEFAULT_AM_MODEL as DEFAULT_AM_MODEL,
    DEFAULT_ANM_MODEL as DEFAULT_ANM_MODEL,
    DEFAULT_SHADOWS_CONFIG as DEFAULT_SHADOWS_CONFIG,
    NATIVE_FEATURE_KEYS as NATIVE_FEATURE_KEYS,
    SCENERY_SHADOW_MEMBERS as SCENERY_SHADOW_MEMBERS,
    SHADER_MEMBERS as SHADER_MEMBERS,
)

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_SHADOWS_DIR = os.path.join(REPO_ROOT, "shadows")


def effective_compute_mode(compute_mode: str) -> str:
    from textures.scripts.upscale_runner import effective_texture_compute_mode

    return effective_texture_compute_mode(compute_mode)


def ensure_unified_config(config_path: str = DEFAULT_CONFIG_PATH) -> Config:
    """Load and migrate config.json, ensuring defaults, locked AI models, and shadows exist."""
    cfg = load_and_migrate_config(config_path)
    cfg["defaults"] = normalize_defaults(cfg.get("defaults"), cfg.get("upscale_mode", "ai"))
    cfg["am_model"] = DEFAULT_AM_MODEL
    cfg["anm_model"] = DEFAULT_ANM_MODEL
    cfg["shadows"] = normalize_shadows(cfg.get("shadows"))
    return cfg


def _emit(progress_cb: Callable[[dict[str, Any]], None] | None, phase: str, current: int, total: int, message: str) -> None:
    if progress_cb is not None:
        progress_cb({"phase": phase, "current": current, "total": total, "message": message})
