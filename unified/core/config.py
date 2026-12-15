
import os
from unified.types import ShadowsConfig
from unified.types import Config
from typing import Any, Callable, Dict, Optional

from textures.scripts.wot_discovery import (
    DEFAULT_AM_MODEL,
    DEFAULT_ANM_MODEL,
    DEFAULT_CONFIG_PATH,
    load_config,
    normalize_defaults,
)




REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_SHADOWS_DIR = os.path.join(REPO_ROOT, "shadows")

DEFAULT_SHADOWS_CONFIG: Dict[str, Any] = {
    "dynamic_shadows": True,
    "soft_scenery_shadows": True,
    "screen_space_reflections": True,
    "water_effects": True,
    "terrain_visuals": True,
    "exe_shadow_patch": False,
    "extend_shadow_detail": False,
    "universal_atlas": False,
    "atlas_scale": 3,
    "sharp_scenery_shadows": False,
    "own_tank_sss": False,
    "particle_optimization": False,
    "cpu_opt": True,
    "diagnostic_logs": True,
}


SHADER_MEMBERS = {
    "dynamic_shadows": ("shaders/shadow/dynamic_shadows.10.dx11.fxo", "shaders/shadow/dynamic_shadows.11.dx11.fxo"),
    "screen_space_reflections": ("shaders/std_effects/ssr.10.dx11.fxo",),
    "particle_optimization": ("shaders/wg_particles/default_particles.10.dx11.fxo",
                              "shaders/gpu_particles/six_way_r.10.dx11.fxo"),
}
SCENERY_SHADOW_MEMBERS = ("shaders/shadow/asm.10.dx11.fxo", "shaders/shadow/asm.11.dx11.fxo")
NATIVE_FEATURE_KEYS = ("exe_shadow_patch", "extend_shadow_detail", "universal_atlas", "cpu_opt")


def normalize_shadows(raw: Any) -> ShadowsConfig:
    """Return the known shadow settings merged over defaults; settings from removed features are dropped."""
    shadows = dict(DEFAULT_SHADOWS_CONFIG)
    if isinstance(raw, dict):
        shadows.update((key, raw[key]) for key in DEFAULT_SHADOWS_CONFIG if key in raw)
        # Older profiles used the dynamic shadow switch to control reflections.
        if "screen_space_reflections" not in raw:
            shadows["screen_space_reflections"] = shadows["dynamic_shadows"]
        if raw.get("profile") == "stock":  # removed setting: it meant "no native features"
            shadows.update(dict.fromkeys(NATIVE_FEATURE_KEYS, False))
    return shadows


def effective_compute_mode(compute_mode: str, use_npu: bool) -> str:
    """Return effective compute mode string, defaulting to 'auto' and handling use_npu=False."""
    normalized = "+".join(part.strip().lower() for part in (compute_mode or "auto").split("+") if part.strip())
    if not normalized:
        normalized = "auto"
    if normalized == "auto":
        return "auto" if use_npu else "auto-no-npu"
    if use_npu:
        return normalized
    parts = [part for part in normalized.split("+") if part != "npu"]
    return "+".join(parts) if parts else "gpu"


def ensure_unified_config(config_path: str = DEFAULT_CONFIG_PATH) -> Config:
    """Load config.json and ensure defaults, locked AI models, and shadows exist."""
    cfg = load_config(config_path)
    cfg["defaults"] = normalize_defaults(cfg.get("defaults"))
    cfg["am_model"] = DEFAULT_AM_MODEL
    cfg["anm_model"] = DEFAULT_ANM_MODEL
    cfg["shadows"] = normalize_shadows(cfg.get("shadows"))
    return cfg


def _emit(progress_cb: Optional[Callable[[Dict[str, Any]], None]], phase: str, current: int, total: int, message: str) -> None:
    if progress_cb is not None:
        progress_cb({"phase": phase, "current": current, "total": total, "message": message})
