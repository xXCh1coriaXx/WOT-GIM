
import os
from unified.types import ShadowsConfig
from unified.types import Config
from typing import Any, Callable, Dict, Optional

from textures.scripts.wot_discovery import (
    DEFAULT_CONFIG_PATH,
    normalize_defaults,
)
from unified.core.migrations import load_and_migrate_config
from unified.core.schema import (
    DEFAULT_AM_MODEL as DEFAULT_AM_MODEL,
    DEFAULT_ANM_MODEL as DEFAULT_ANM_MODEL,
    DEFAULT_SHADOWS_CONFIG as DEFAULT_SHADOWS_CONFIG,
    NATIVE_FEATURE_KEYS as NATIVE_FEATURE_KEYS,
    SCENERY_SHADOW_MEMBERS as SCENERY_SHADOW_MEMBERS,
    SHADER_MEMBERS as SHADER_MEMBERS,
    repair_shadows,
)

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_SHADOWS_DIR = os.path.join(REPO_ROOT, "shadows")


def normalize_shadows(raw: Any) -> ShadowsConfig:
    """Return the known shadow settings merged over defaults; settings from removed features are dropped
    and values the app would not save are repaired."""
    shadows = dict(DEFAULT_SHADOWS_CONFIG)
    if isinstance(raw, dict):
        shadows.update(repair_shadows(raw))
        # Old proxy INIs implicitly enabled focus whenever the atlas was installed.
        if "sniper_shadow_focus" not in raw:
            shadows["sniper_shadow_focus"] = bool(shadows["universal_atlas"])
        # Older profiles used the dynamic shadow switch to control reflections.
        if "screen_space_reflections" not in raw:
            shadows["screen_space_reflections"] = shadows["dynamic_shadows"]
        # One reflections switch replaced two: either of the old ones keeps it on.
        if shadows["ssr_v2"]:
            shadows["screen_space_reflections"] = True
        # SSR v2.7 runs in the proxy, so it needs the atlas option; without it the switch means Extended SSR.
        shadows["ssr_v2"] = bool(shadows["screen_space_reflections"] and shadows["universal_atlas"])
        shadows["ssr_v3"] = bool(shadows.get("ssr_v3") and shadows["ssr_v2"])
        if raw.get("profile") == "stock":  # removed setting: it meant "no native features"
            shadows.update(dict.fromkeys(NATIVE_FEATURE_KEYS, False))
    return shadows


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


def _emit(progress_cb: Optional[Callable[[Dict[str, Any]], None]], phase: str, current: int, total: int, message: str) -> None:
    if progress_cb is not None:
        progress_cb({"phase": phase, "current": current, "total": total, "message": message})
