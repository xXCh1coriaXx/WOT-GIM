"""Single source of truth schema loader for graphics settings, config, and texture rules."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, Tuple

_SCHEMA_DIR = Path(__file__).resolve().parents[2] / "schema"


@lru_cache(maxsize=4)
def _load_schema(filename: str) -> Dict[str, Any]:
    path = _SCHEMA_DIR / filename
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


GRAPHICS_SCHEMA: Dict[str, Any] = _load_schema("graphics_settings.json")
CONFIG_TEXTURE_SCHEMA: Dict[str, Any] = _load_schema("config_and_textures.json")

CURRENT_SCHEMA_VERSION: int = int(CONFIG_TEXTURE_SCHEMA["schema_version"])

# Graphics settings exports
_OPTIONS = GRAPHICS_SCHEMA["options"]
DEFAULT_SHADOWS_CONFIG: Dict[str, Any] = {opt["key"]: opt["default"] for opt in _OPTIONS}
SHADER_MEMBERS: Dict[str, Tuple[str, ...]] = {
    opt["key"]: tuple(opt["shader_members"])
    for opt in _OPTIONS
    if opt.get("shader_members")
}
SCENERY_SHADOW_MEMBERS: Tuple[str, ...] = tuple(GRAPHICS_SCHEMA["scenery_shadow_members"])
NATIVE_FEATURE_KEYS: Tuple[str, ...] = tuple(
    opt["key"] for opt in _OPTIONS if opt["tier"] == "program" and opt["type"] == "bool"
)
VFS_FEATURE_KEYS: Tuple[str, ...] = tuple(
    opt["key"] for opt in _OPTIONS if opt["group"] == "vfs"
)
CLIENT_SPECIFIC_KEYS: Tuple[str, ...] = tuple(
    opt["key"] for opt in _OPTIONS if opt["group"] == "vfs" and opt.get("client_specific")
)
SHADOW_DEPENDENCIES: Dict[str, Tuple[str, ...]] = {
    opt["key"]: tuple(opt.get("requires", ()))
    for opt in _OPTIONS
    if opt.get("requires")
}
CORE_SIG_SHADOW_KEYS: Tuple[str, ...] = tuple(
    opt["key"] for opt in _OPTIONS if opt.get("affects_core_sig")
)

_INT_OPTIONS = {opt["key"]: opt for opt in _OPTIONS if opt["type"] == "int"}


def shadow_int(shadows: Dict[str, Any], key: str) -> int:
    """The whole number a saved value stands for: held to the setting's limits, the default for anything else.

    Same rule as shadow_int in wotgim-core/src/schema.rs and shadowInt in graphics_schema.js.
    """
    opt, value = _INT_OPTIONS[key], shadows.get(key)
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if type(value) is not int:
        return int(opt["default"])
    return max(opt["allowed_values"][0], min(opt["allowed_values"][-1], value))


def repair_shadows(raw: Dict[str, Any]) -> Dict[str, Any]:
    """The known settings of a saved profile, each with a value the app could have saved: see shadow_int. An
    on/off setting is on only when it is true, so a repair never turns anything on."""
    return {
        opt["key"]: shadow_int(raw, opt["key"]) if opt["type"] == "int"
        else raw[opt["key"]] is True
        for opt in _OPTIONS if opt["key"] in raw
    }


def normalize_reflections(raw: Dict[str, Any], shadows: Dict[str, Any]) -> None:
    """Better reflections needs the shadow proxy, and its parts need Better reflections. Profiles from before the
    parts existed (and from SSR v2.7 / v3.1) had both kinds of reflections and the game's water surface."""
    legacy = raw.get("ssr_v2") is True or raw.get("ssr_v3") is True
    on = bool((shadows["screen_space_reflections"] or legacy) and shadows["universal_atlas"])
    shadows["screen_space_reflections"] = on
    for part in ("ssr_surface_reflections", "ssr_water_reflections"):
        shadows[part] = on and (shadows[part] or part not in raw)
    shadows["ssr_water_shader"] = on and shadows["ssr_water_shader"]


# Config & texture exports
_MODELS = CONFIG_TEXTURE_SCHEMA["fixed_models"]
DEFAULT_AM_MODEL: str = str(_MODELS["am"])
DEFAULT_ANM_MODEL: str = str(_MODELS["anm"])
DEFAULT_MASK_MODEL: str = str(_MODELS["mask"])

DEFAULT_SCALES: Dict[str, int] = {
    k: int(v) for k, v in CONFIG_TEXTURE_SCHEMA["defaults"].items()
}
SCALE_CHOICES: Dict[str, Tuple[int, ...]] = {
    k: tuple(int(x) for x in v)
    for k, v in CONFIG_TEXTURE_SCHEMA["scale_choices"].items()
}
FAST_MODE_DEFAULTS: Dict[str, int] = {
    k: int(v) for k, v in CONFIG_TEXTURE_SCHEMA["fast_mode_defaults"].items()
}
UPSCALE_MODES: Tuple[str, ...] = tuple(CONFIG_TEXTURE_SCHEMA["upscale_modes"])
COMPUTE_MODES: Tuple[str, ...] = tuple(CONFIG_TEXTURE_SCHEMA["compute_modes"])
LEGACY_CPU_COMPUTE_MODES: Tuple[str, ...] = tuple(CONFIG_TEXTURE_SCHEMA["legacy_cpu_compute_modes"])

_TEX = CONFIG_TEXTURE_SCHEMA["texture_rules"]
TANK_MAX_EDGE: int = int(_TEX["tank_max_edge"])
CAMO_MAX_EDGE: int = int(_TEX["camo_max_edge"])
CAMO_ENCODINGS: frozenset[str] = frozenset(_TEX["camo_encodings"])
EXCLUDED_TANK_TOKENS: Tuple[str, ...] = tuple(_TEX["excluded_tank_tokens"])
HD_VEHICLE_PKG_PREFIX: str = str(_TEX["hd_vehicle_pkg_prefix"])
HD_VEHICLE_PKG_MARKER: str = str(_TEX["hd_vehicle_pkg_marker"])
HD_VEHICLE_EXTRA_PKGS: frozenset[str] = frozenset(_TEX["hd_vehicle_extra_pkgs"])
SKIN_DIRS: Tuple[str, ...] = tuple(_TEX["skin_dirs"])
PART_RULES: Tuple[Tuple[str, str, Tuple[str, ...]], ...] = tuple(
    (str(r["id"]), str(r["label"]), tuple(r["keywords"])) for r in _TEX["part_rules"]
)

_PKGS = CONFIG_TEXTURE_SCHEMA["packages"]
CORE_WOTMOD: str = str(_PKGS["core"])
STREAMING_WOTMOD: str = str(_PKGS["streaming"])
CAMOS_WOTMOD: str = str(_PKGS["camos"])
ATTACHMENT_WOTMOD: str = str(_PKGS["attachments"])
REPLAY_STUDIO_WOTMOD: str = str(_PKGS["replay_studio"])
LEGACY_WOTMODS: Tuple[str, ...] = tuple(_PKGS["legacy"])
SUPERSEDED_WOTMODS: Tuple[str, ...] = tuple(_PKGS["superseded"])
RESERVED_WOTMODS: frozenset[str] = frozenset(
    name.casefold()
    for name in (
        CORE_WOTMOD,
        STREAMING_WOTMOD,
        CAMOS_WOTMOD,
        ATTACHMENT_WOTMOD,
        REPLAY_STUDIO_WOTMOD,
        *LEGACY_WOTMODS,
        *SUPERSEDED_WOTMODS,
    )
)
