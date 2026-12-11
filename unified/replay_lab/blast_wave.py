"""Amplify cannon muzzle blast / concussion waves on trees, bushes, and grass."""

from __future__ import annotations

import glob
import json
import os
import zipfile
from functools import lru_cache
from typing import Any, Dict, List, Optional, Tuple

from wot_common import TYPE_BOOL, TYPE_STRING, decode_packed_xml, encode_packed_xml

SHOT_PREFAB_TARGETS: Tuple[Tuple[str, str], ...] = (
    ("particles-part*.pkg", "content/EffectPrefabs/regular/shot/simple_shot.prefab"),
    ("shared_content_sandbox-part*.pkg", "content/EffectPrefabs/dualgun/shot/simple_multi_shot.prefab"),
    ("shared_content-part*.pkg", "content/EffectPrefabs/autocannon/shot/simple_shot_auto_lfr.prefab"),
    ("shared_content-part*.pkg", "content/EffectPrefabs/autocannon/shot/simple_shot_auto_start_continuous.prefab"),
    ("shared_content-part*.pkg", "content/EffectPrefabs/autocannon/shot/simple_shot_auto_stop_continuous.prefab"),
    ("shared_content-part*.pkg", "content/EffectPrefabs/autocannon/shot/simple_shot_auto_continuous.prefab"),
)

GPU_WIND_PKG = "misc.pkg"
GPU_WIND_MEMBER = "system/data/gpu_wind.xml"

# Multipliers prioritizing extended affected radius/distance on flora & particles
NODE_SCALES: Dict[str, Dict[str, float]] = {
    "Impulses_Vector_Field_Forward": {
        "particleSize": 2.3,
        "emissionSize": 1.8,
        "lifeTime": 1.45,
        "emissionRate": 1.6,
        "_particle_startSpeed": 1.4,
    },
    "CPU_Force_Fields": {
        "particleSize": 2.1,
        "_particle_startSpeed": 1.5,
        "_particle_emissionRate": 1.4,
    },
    "Blast_Wave_Forward": {
        "particleSize": 1.6,
        "startSpeed": 1.4,
        "lifeTime": 1.3,
    },
}


def _scale_expr(expr: Any, factor: float) -> Any:
    """Scale a BW::variables expression dict (scalar or ConstructVector2/3) by `factor`."""
    if not isinstance(expr, dict) or abs(factor - 1.0) < 1e-6:
        return expr
    ctype = expr.get("__ctype__", "")
    cval = expr.get("__cvalue__")
    if ctype in ("BW::variables::ConstructVector2Expression", "BW::variables::ConstructVector3Expression") and isinstance(cval, dict):
        scaled = dict(cval)
        for key in ("arg0/expression", "arg1/expression", "arg2/expression"):
            if key in scaled:
                scaled[key] = _scale_expr(scaled[key], factor)
        return {"__ctype__": ctype, "__cvalue__": scaled}
    if ctype == "BW::variables::ConstantFloatExpression" and isinstance(cval, dict) and "floatValue" in cval:
        return {
            "__ctype__": ctype,
            "__cvalue__": {**cval, "floatValue": round(float(cval["floatValue"]) * factor, 4)},
        }
    return {
        "__ctype__": "BW::variables::MultiplyExpression",
        "__cvalue__": {
            "arg0/expression": expr,
            "arg1/expression": {
                "__ctype__": "BW::variables::ConstantFloatExpression",
                "__cvalue__": {"floatValue": float(factor)},
            },
        },
    }


def _scale_vec2_or_num(val: Any, factor: float) -> Any:
    if isinstance(val, (int, float)):
        return round(float(val) * factor, 4)
    if isinstance(val, dict):
        out = dict(val)
        for axis in ("x", "y", "z"):
            if axis in out and isinstance(out[axis], (int, float)):
                out[axis] = round(float(out[axis]) * factor, 4)
        return out
    return val


def _amplify_node(obj: Dict[str, Any]) -> None:
    name = obj.get("name", "")
    scales = NODE_SCALES.get(name)
    if scales:
        comps = obj.get("components", {})
        calc_comp = comps.get("BW::EffectInitPropertyCalcComponent")
        if isinstance(calc_comp, dict):
            for calc in calc_comp.get("calcs", []):
                dest = calc.get("componentPropertyDest/propertyPath")
                if dest in scales and "componentPropertyCalcExpr/expression" in calc:
                    calc["componentPropertyCalcExpr/expression"] = _scale_expr(
                        calc["componentPropertyCalcExpr/expression"], scales[dest]
                    )
        part_comp = comps.get("BW::Particle")
        if isinstance(part_comp, dict):
            if "_particle_startSpeed" in scales and "startSpeed" in part_comp:
                part_comp["startSpeed"] = _scale_vec2_or_num(part_comp["startSpeed"], scales["_particle_startSpeed"])
            if "_particle_emissionRate" in scales and "emissionRate" in part_comp:
                part_comp["emissionRate"] = _scale_vec2_or_num(part_comp["emissionRate"], scales["_particle_emissionRate"])
    for child in obj.get("children", []):
        if isinstance(child, dict):
            _amplify_node(child)


def amplify_shot_prefab(raw_bytes: bytes) -> bytes:
    """Return modified prefab JSON bytes with amplified concussion & wind vector fields."""
    data = json.loads(raw_bytes.decode("utf-8"))
    root_obj = data.get("objects")
    if isinstance(root_obj, dict):
        _amplify_node(root_obj)
    return json.dumps(data, ensure_ascii=False, indent="\t").encode("utf-8")


def amplify_gpu_wind(raw_bytes: bytes) -> bytes:
    """Return packed XML for system/data/gpu_wind.xml with grassInfluence boosted to 1.0."""
    node = decode_packed_xml(raw_bytes)
    node.set_value("enabled", True, TYPE_BOOL)
    node.set_value("grassInfluence", "1.0", TYPE_STRING)
    return encode_packed_xml(node)


@lru_cache(maxsize=64)
def _pkg_has_member(norm_pkg: str, size: int, mtime_ns: int, member: str) -> bool:
    try:
        with zipfile.ZipFile(norm_pkg, "r") as zf:
            try:
                zf.getinfo(member)
                return True
            except KeyError:
                return False
    except (OSError, zipfile.BadZipFile):
        return False


@lru_cache(maxsize=8)
def _locate_sources_cached(norm_pkgs_dir: str, _mtime_ns: int) -> Tuple[Tuple[str, str, int, int, str], ...]:
    found: List[Tuple[str, str, int, int, str]] = []

    wind_pkg = os.path.join(norm_pkgs_dir, GPU_WIND_PKG)
    if os.path.isfile(wind_pkg):
        try:
            st = os.stat(wind_pkg)
            norm = os.path.normcase(os.path.abspath(wind_pkg))
            if _pkg_has_member(norm, st.st_size, st.st_mtime_ns, GPU_WIND_MEMBER):
                found.append(("wind", wind_pkg, st.st_size, st.st_mtime_ns, GPU_WIND_MEMBER))
        except OSError:
            pass

    for pkg_pattern, member in SHOT_PREFAB_TARGETS:
        for pkg_path in sorted(glob.glob(os.path.join(norm_pkgs_dir, pkg_pattern))):
            try:
                st = os.stat(pkg_path)
                norm = os.path.normcase(os.path.abspath(pkg_path))
                if _pkg_has_member(norm, st.st_size, st.st_mtime_ns, member):
                    found.append(("prefab", pkg_path, st.st_size, st.st_mtime_ns, member))
                    break
            except OSError:
                continue
    return tuple(found)


def _locate_sources(game_dir: Optional[str]) -> List[Tuple[str, str, int, int, str]]:
    """Return sorted list of (kind, pkg_path, size, mtime_ns, member) found in <game_dir>/res/packages."""
    if not game_dir:
        return []
    pkgs_dir = os.path.join(game_dir, "res", "packages")
    try:
        st = os.stat(pkgs_dir)
    except OSError:
        return []
    norm_pkgs_dir = os.path.normcase(os.path.abspath(pkgs_dir))
    return list(_locate_sources_cached(norm_pkgs_dir, st.st_mtime_ns))


def source_fingerprint(game_dir: Optional[str]) -> List[Tuple[str, int, int]]:
    """Fast stat-cached fingerprint of blast-wave source packages for signature checks."""
    return [(member, size, mtime_ns) for _, _, size, mtime_ns, member in _locate_sources(game_dir)]


def entries(game_dir: Optional[str]) -> Dict[str, bytes]:
    """Build res/* entries for amplified shot prefabs and gpu_wind.xml from <game_dir>."""
    out: Dict[str, bytes] = {}
    for kind, pkg_path, _, _, member in _locate_sources(game_dir):
        try:
            with zipfile.ZipFile(pkg_path, "r") as zf:
                raw = zf.read(member)
            out[f"res/{member}"] = amplify_gpu_wind(raw) if kind == "wind" else amplify_shot_prefab(raw)
        except Exception:
            continue
    return out
