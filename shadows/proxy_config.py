from __future__ import annotations

import codecs
import ctypes
import math
import re
from dataclasses import dataclass
from pathlib import Path

from shadows.build import write_atomic

DIST_PROXY_INI = Path(__file__).resolve().parent / "dist" / "proxy" / "eu_shadow_proxy.ini"
CPU_OPT_INI_KEYS = frozenset({
    "enabled", "loglevel", "recordframes", "profile", "spikethresholdms",
    "timerres05ms", "disableecoqos", "pinthreads", "tbboptimize", "tbbthreads",
    "customallocator", "pythongcopt", "pythonenteropt", "rendersyncopt",
    "uipaceopt", "uihiddenopt", "pipelinehashopt", "autoexitbattlesec",
    "markerhealthopt", "markeridleopt", "profilefromframe", "profilestartms", "profileeveryms",
    "processpriority", "threadpriority", "mmcss", "pinmainrender", "pintbbworkers", "tbbspin", "tbbworkerpriority",
})
RETIRED_INI_KEYS = frozenset({"volumetricgodrays", "asmstaticshadows", "upgradeasmdepth32", "pcoresonly",
                              "maxframelatency", "trace", "tracedraws", "tracecaptureps", "foliageocclusioncull",
                              "sceneryatlasscale", "ssrv2", "ssrv3"})

def _proxy_int(ini_path: Path, key: str, default: int) -> int:
    """The number the proxy itself gets: config.cpp makes the same Windows call. Not a number gives 0, -1 a huge one."""
    read = ctypes.windll.kernel32.GetPrivateProfileIntW
    read.restype = ctypes.c_uint32
    return read("ShadowProxy", key, default, str(ini_path.absolute()))


def _ini_text(ini_path: Path) -> str:
    """The INI's text in the encodings Windows reads. A UTF-8 mark is kept: it hides a section on the first line."""
    raw = ini_path.read_bytes()
    if raw.startswith(codecs.BOM_UTF16_LE):
        return raw.decode("utf-16", errors="replace")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("mbcs", errors="replace")


def _clamp_float(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, float(val)))

def _clamp_int(val: int, lo: int, hi: int) -> int:
    return max(lo, min(hi, int(val)))

@dataclass
class ProxySettings:
    enabled: bool = True
    binary_patch: bool = True
    atlas_scale: int = 3
    tree_atlas_scale: int = 1
    scenery_distance_detail: bool = False
    sniper_shadow_focus: bool = True
    own_tank_sss: bool = False
    track_mud: bool = False
    track_blur: bool = False
    track_blur_strength: int = 5
    fast_taa: bool = False
    taa_sharpness: int = 3
    spread_bone_uploads: bool = False
    ssr_v34: bool = False
    ssr_surfaces: bool = True
    ssr_water_rec: bool = True
    water_surface: bool = False
    water_wakes: bool = False
    upgrade_depth32: bool = True
    depth_bias_scale: float = -1.0
    slope_bias_scale: float = 0.20
    caster_bias_scale: float = 0.20
    caster_fixed_bias_cancel: float = 0.0001
    dynamic_shadow_distance: float = 600.0
    tree_shadow_distance: float = 12.0
    streaming_mode: str | None = None
    wrap_all_callers: bool = False
    log_level: int = 1
    use_wotmod: bool = True
    use_water_mod: bool = True
    use_visual_mod: bool = True
    universal_shadow_patch: bool = True
    extend_shadow_detail: bool = False
    universal_atlas: bool = False
    cpu_opt: bool = False
    pipeline_hash_opt: bool = False

def load_ini(ini_path: Path) -> ProxySettings:
    s = ProxySettings()
    if not ini_path.is_file():
        return s
    kv: dict[str, str] = {}
    in_section = False
    for raw_line in _ini_text(ini_path).splitlines():
        line = raw_line.strip()
        if not line or line.startswith((";", "#")):
            continue
        if line.startswith("[") and line.endswith("]"):
            in_section = line[1:-1].strip().lower() == "shadowproxy"
            continue
        if in_section and "=" in line:
            k, v = line.split("=", 1)
            kv[k.strip().lower()] = v.strip()

    def _bool(key: str, default: bool) -> bool:
        return _proxy_int(ini_path, key, default) != 0

    def _int(key: str, default: int, lo: int, hi: int) -> int:
        return _clamp_int(_proxy_int(ini_path, key, default), lo, hi)

    def _float(key: str, default: float, lo: float, hi: float) -> float:
        val = kv.get(key.lower())
        if val is None:
            return default
        try:
            parsed = float(val)
        except ValueError:
            return default
        return _clamp_float(parsed, lo, hi) if math.isfinite(parsed) else default

    s.enabled = _bool("Enabled", s.enabled)
    s.binary_patch = _bool("BinaryPatch", s.binary_patch)
    s.atlas_scale = _int("AtlasScale", s.atlas_scale, 1, 4)
    s.tree_atlas_scale = _int("TreeAtlasScale", s.tree_atlas_scale, 1, 4)
    s.scenery_distance_detail = _bool("SceneryDistanceDetail", s.scenery_distance_detail)
    s.sniper_shadow_focus = _bool("SniperShadowFocus", s.sniper_shadow_focus)
    s.own_tank_sss = _bool("OwnTankSSS", s.own_tank_sss)
    s.track_mud = _bool("TrackMud", s.track_mud)
    s.track_blur = _bool("TrackBlur", s.track_blur)
    s.track_blur_strength = _int("TrackBlurStrength", s.track_blur_strength, 1, 10)
    s.fast_taa = _bool("FastTAA", s.fast_taa)
    s.taa_sharpness = _int("TAASharpness", 0, 0, 10)  # 0 is the DLL fallback
    s.spread_bone_uploads = _bool("SpreadBoneUploads", s.spread_bone_uploads)
    s.ssr_v34 = _bool("SSRv34", s.ssr_v34)
    s.ssr_surfaces = _bool("SSRSurfaces", s.ssr_surfaces)
    s.ssr_water_rec = _bool("SSRWaterRec", s.ssr_water_rec)
    s.water_surface = _bool("WaterSurfaceShader", s.water_surface)
    s.water_wakes = _bool("WaterWakes", s.water_wakes)
    s.upgrade_depth32 = _bool("UpgradeDepth32", s.upgrade_depth32)
    s.depth_bias_scale = _float("DepthBiasScale", s.depth_bias_scale, -1.0, 10.0)
    s.slope_bias_scale = _float("SlopeBiasScale", s.slope_bias_scale, -1.0, 10.0)
    s.caster_bias_scale = _float("CasterBiasScale", s.caster_bias_scale, 0.0, 2.0)
    s.caster_fixed_bias_cancel = _float("CasterFixedBiasCancel", s.caster_fixed_bias_cancel, 0.0, 0.01)
    s.dynamic_shadow_distance = _float("DynamicShadowDistance", s.dynamic_shadow_distance, 70.0, 600.0)
    s.tree_shadow_distance = _float("TreeShadowDistance", s.tree_shadow_distance, 12.0, 150.0)
    s.wrap_all_callers = _bool("WrapAllCallers", s.wrap_all_callers)
    s.log_level = _clamp_int(ctypes.c_int32(_proxy_int(ini_path, "LogLevel", s.log_level)).value, 0, 2)
    s.universal_atlas = kv.get("profile", "").casefold() == "universal"
    return s

def save_ini(ini_path: Path, s: ProxySettings) -> None:
    updates = {
        "Profile": "Universal" if s.universal_atlas else "Replay",
        "Enabled": "1" if s.enabled else "0",
        "BinaryPatch": "1" if s.binary_patch else "0",
        "AtlasScale": str(_clamp_int(s.atlas_scale, 1, 4)),
        "TreeAtlasScale": str(_clamp_int(s.tree_atlas_scale, 1, 4)),
        "SceneryDistanceDetail": "1" if s.scenery_distance_detail else "0",
        "SniperShadowFocus": "1" if s.sniper_shadow_focus else "0",
        "OwnTankSSS": "1" if s.own_tank_sss else "0",
        "TrackMud": "1" if s.track_mud else "0",
        "TrackBlur": "1" if s.track_blur else "0",
        "TrackBlurStrength": str(_clamp_int(s.track_blur_strength, 1, 10)),
        "FastTAA": "1" if s.fast_taa else "0",
        "TAASharpness": str(_clamp_int(s.taa_sharpness, 0, 10)),
        "SpreadBoneUploads": "1" if s.spread_bone_uploads else "0",
        "SSRv34": "1" if s.ssr_v34 else "0",
        "SSRSurfaces": "1" if s.ssr_surfaces else "0",
        "SSRWaterRec": "1" if s.ssr_water_rec else "0",
        "WaterSurfaceShader": "1" if s.water_surface else "0",
        "WaterWakes": "1" if s.water_wakes else "0",
        "UpgradeDepth32": "1" if s.upgrade_depth32 else "0",
        "DepthBiasScale": f"{_clamp_float(s.depth_bias_scale, -1.0, 10.0):.2f}",
        "SlopeBiasScale": f"{_clamp_float(s.slope_bias_scale, -1.0, 10.0):.2f}",
        "CasterBiasScale": f"{_clamp_float(s.caster_bias_scale, 0.0, 2.0):.2f}",
        "CasterFixedBiasCancel": f"{_clamp_float(s.caster_fixed_bias_cancel, 0.0, 0.01):.4f}",
        "DynamicShadowDistance": f"{_clamp_float(s.dynamic_shadow_distance, 70.0, 600.0):.1f}",
        "TreeShadowDistance": f"{_clamp_float(s.tree_shadow_distance, 12.0, 150.0):.1f}",
        "WrapAllCallers": "1" if s.wrap_all_callers else "0",
        "LogLevel": str(_clamp_int(s.log_level, 0, 2)),
    }

    source = ini_path if ini_path.is_file() else DIST_PROXY_INI
    lines = _ini_text(source).removeprefix("\ufeff").splitlines() if source.is_file() else []
    if any("\0" in line for line in lines):
        raise ValueError(f"{source.name} is saved in an encoding that cannot be updated. Save it as UTF-8 and try again.")
    if not any(line.strip().casefold() == "[shadowproxy]" for line in lines):
        lines.extend(("", "[ShadowProxy]"))

    seen: set[str] = set()
    out_lines: list[str] = []
    in_section = False
    section_end_idx = None
    kv_re = re.compile(r"^([A-Za-z0-9_]+)\s*=")

    for line in lines:
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            if in_section and section_end_idx is None:
                section_end_idx = len(out_lines)
            in_section = stripped[1:-1].strip().lower() == "shadowproxy"
            out_lines.append(line)
            continue
        if in_section:
            m = kv_re.match(stripped)
            if m:
                raw_key = m.group(1)
                if raw_key.lower() == "shaderdir":
                    continue  # Local shader experiments never survive Apply.
                if raw_key.lower() in RETIRED_INI_KEYS:
                    while out_lines and out_lines[-1].lstrip().startswith((";", "#")):
                        out_lines.pop()
                    continue
                match_key = next((k for k in updates if k.lower() == raw_key.lower()), None)
                if match_key is not None:
                    out_lines.append(f"{match_key}={updates[match_key]}")
                    seen.add(match_key)
                    continue
        out_lines.append(line)

    if in_section or section_end_idx is None:
        section_end_idx = len(out_lines)

    missing = [f"{k}={v}" for k, v in updates.items() if k not in seen]
    if missing:
        out_lines[section_end_idx:section_end_idx] = missing

    write_atomic(ini_path, ("\n".join(out_lines) + "\n").encode("utf-8"))

