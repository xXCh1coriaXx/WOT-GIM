"""Amplify cannon muzzle blast / concussion waves on trees, bushes, and grass.

Replay-only copies of the game's shot and groundwave prefabs get stronger vegetation impulses and wider dust
rings, and three standalone flora-blast prefabs (small, medium, large) let the replay script push vegetation
away from shell explosions and dying tanks. The game resolves gun effects to the copies only while a replay plays.
"""

from __future__ import annotations

import glob
import json
import os
import uuid
import zipfile
from functools import lru_cache
from typing import Any, Dict, List, Optional, Tuple

PREFAB_ROOT = "content/EffectPrefabs/"
REPLAY_PREFAB_ROOT = PREFAB_ROOT + "wotgim_replay/"
CGF_ROOT = "content/CGFPrefabs/"
REPLAY_CGF_ROOT = CGF_ROOT + "wotgim_replay/"
GROUNDWAVE_FOLDER = CGF_ROOT + "Vehicle/gun_effects/groundwaves/"
FLORA_SOURCE = "content/EffectPrefabs/regular/shot/simple_shot.prefab"
# Caliber in mm that each standalone flora blast stands for. The replay script picks the size.
FLORA_SIZES: Dict[str, float] = {"small": 45.0, "medium": 105.0, "large": 170.0}
FLORA_LIFETIME = 4.0  # seconds before the blast removes itself
FLORA_NODES = ("Impulses_Vector_Field_Forward", "CPU_Force_Fields")
FLORA_TURNS = (0.0, 90.0, 180.0, 270.0)  # a muzzle pushes forward; a blast pushes every way
SHOT_PREFAB_TARGETS: Tuple[Tuple[str, str], ...] = (
    ("particles-part*.pkg", "content/EffectPrefabs/regular/shot/simple_shot.prefab"),
    ("particles-part*.pkg", "content/EffectPrefabs/simple_shot.prefab"),
    ("shared_content_sandbox-part*.pkg", "content/EffectPrefabs/dualgun/shot/simple_shot_dualgun.prefab"),
    ("shared_content_sandbox-part*.pkg", "content/EffectPrefabs/dualgun/shot/simple_multi_shot.prefab"),
    ("shared_content-part*.pkg", "content/EffectPrefabs/autocannon/shot/simple_shot_auto.prefab"),
    ("shared_content-part*.pkg", "content/EffectPrefabs/autocannon/shot/simple_shot_auto_lfr.prefab"),
    ("shared_content-part*.pkg", "content/EffectPrefabs/autocannon/shot/simple_shot_auto_start_continuous.prefab"),
    ("shared_content-part*.pkg", "content/EffectPrefabs/autocannon/shot/simple_shot_auto_stop_continuous.prefab"),
    ("shared_content-part*.pkg", "content/EffectPrefabs/autocannon/shot/simple_shot_auto_continuous.prefab"),
    ("particles-part*.pkg", "content/EffectPrefabs/groundwave.prefab"),
)

# A broad leading pulse with a shorter tail so vegetation can settle between shots.
NODE_SCALES: Dict[str, Dict[str, float]] = {
    "Impulses_Vector_Field_Forward": {
        "particleSize": 5.2,
        "emissionSize": 3.1,
        "lifeTime": 1.75,
        "emissionRate": 1.8,
        "_particle_startSpeed": 2.9,
    },
    "CPU_Force_Fields": {
        "particleSize": 5.0,
        "_particle_startSpeed": 3.0,
        "_particle_emissionRate": 1.65,
    },
    "Blast_Wave_Forward": {
        "particleSize": 1.6,
        "startSpeed": 1.7,
        "lifeTime": 1.3,
    },
}


# Dust rings of the groundwave prefabs: faster and denser rings, a little larger puffs.
GROUNDWAVE_SCALES: Dict[str, float] = {
    "_particle_startSpeed": 1.45,
    "_particle_emissionRate": 1.35,
    "particleSize": 1.2,
}


def replay_path(stock: str) -> str:
    """Where the replay copy of a stock prefab lives. Nothing is ever written on a stock path."""
    for root, replay in ((PREFAB_ROOT, REPLAY_PREFAB_ROOT), (CGF_ROOT, REPLAY_CGF_ROOT)):
        if stock.startswith(root):
            return replay + stock[len(root):]
    raise ValueError(f"Not a prefab path: {stock}")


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


def _is_groundwave(obj: Dict[str, Any]) -> bool:
    particle = obj.get("components", {}).get("BW::Particle")
    return isinstance(particle, dict) and "/groundwave" in str(particle.get("effect", "")).lower()


def _amplify_node(obj: Dict[str, Any]) -> None:
    name = obj.get("name", "")
    scales = NODE_SCALES.get(name) or (GROUNDWAVE_SCALES if _is_groundwave(obj) else None)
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


# --- standalone flora blasts -------------------------------------------------------------------------------

_COMPARE = {"<": lambda a, b: a < b, "<=": lambda a, b: a <= b}


def evaluate(expr: Any, variables: Dict[str, Any]) -> Any:
    """Value of a BW::variables expression, as the game computes it for these variables."""
    kind = expr["__ctype__"].rsplit("::", 1)[-1]
    value = expr.get("__cvalue__", {})
    args = [evaluate(value[f"arg{i}/expression"], variables) for i in range(3) if f"arg{i}/expression" in value]
    if kind == "ConstantFloatExpression":
        return float(value["floatValue"])
    if kind == "VariableExpression":
        return variables[value["variable/variableName"]]
    if kind == "EnumExpression":
        return (value["enumName"], value["enumValueName"])
    if kind in ("AddExpression", "SubtractExpression", "MultiplyExpression", "DivideExpression"):
        a, b = args
        return {"Add": a + b, "Subtract": a - b, "Multiply": a * b, "Divide": a / b}[kind[:-len("Expression")]]
    if kind == "EqualExpression":
        return args[0] == args[1]
    if kind == "GreaterExpression":
        return args[0] > args[1]
    if kind == "BetweenFloatsExpression":
        x = evaluate(value["arg/expression"], variables)
        return _COMPARE[value["lCheck"]](value["leftBound"], x) and _COMPARE[value["rCheck"]](x, value["rightBound"])
    if kind == "ChooseExpression":
        for choice in value["choices"]:
            if evaluate(choice["condition/expression"], variables):
                return evaluate(choice["result/expression"], variables)
        return 0.0
    if kind in ("ConstructVector2Expression", "ConstructVector3Expression"):
        return dict(zip("xyz", args))
    raise ValueError(f"Unknown prefab expression {kind}")


def _shot_variables(root: Dict[str, Any], caliber: float) -> Dict[str, Any]:
    """The variables a shot of this caliber gets: what the prefab derives from a 5 m gun at maximum quality."""
    variables: Dict[str, Any] = {"vehicle/gun/caliber": caliber, "vehicle/gun/gunLength": 5.0,
                                 "vehicle/gun/muzzleBrake": ("muzzleBrakeType", "none"),
                                 "system/particleQuality": ("particleQuality", "maximum")}
    for calc in root["components"]["BW::EffectInitContextCalcComponent"]["calcs"]:
        variables[calc["variableDest/variableName"]] = evaluate(calc["variableCalcExpr/expression"], variables)
    return variables


def _fixed_node(node: Dict[str, Any], variables: Dict[str, Any], turn: float, caliber: float) -> Dict[str, Any]:
    """A copy of a vector-field node with its calculated properties written in, turned about the vertical."""
    node = json.loads(json.dumps(node))
    components = node["components"]
    particle = components["BW::Particle"]
    scales = NODE_SCALES.get(node["name"], {})
    for calc in components.pop("BW::EffectInitPropertyCalcComponent", {}).get("calcs", []):
        dest = calc["componentPropertyDest/propertyPath"]
        result = evaluate(calc["componentPropertyCalcExpr/expression"], variables)
        factor = scales.get(dest, 1.0)
        particle[dest] = ({axis: round(v * factor, 4) for axis, v in result.items()} if isinstance(result, dict)
                          else round(result * factor, 4))
    for key in ("startSpeed", "emissionRate"):
        if "_particle_" + key in scales:
            particle[key] = _scale_vec2_or_num(particle[key], scales["_particle_" + key])
    for name in ("BW::EffectInitPreviewComponent", "BW::variables::VariableGetterComponent"):
        components.pop(name, None)  # nothing to read: there is no gun
    components["cgf::TransformComponent"] = {"rotation": {"x": 0, "y": turn, "z": 0}} if turn else {}
    node["name"] = f"{node['name']}_{int(turn)}"
    # Every node needs its own id: the game refuses (and crashes) on two children with the same one.
    node["uuid"] = str(uuid.uuid5(uuid.NAMESPACE_URL, f"wotgim/flora_blast/{int(caliber)}/{node['name']}"))
    return node


def flora_blast_prefab(shot_raw: bytes, caliber: float) -> bytes:
    """A prefab that only pushes vegetation, as the amplified shot of `caliber` mm does, but in every direction.

    It needs no gun to read from, and removes itself after FLORA_LIFETIME seconds."""
    data = json.loads(shot_raw.decode("utf-8"))
    root = data["objects"]
    variables = _shot_variables(root, caliber)
    sources = {child["name"]: child for group in root.get("children", []) for child in group.get("children", [])
               if child.get("name") in FLORA_NODES}
    if set(sources) != set(FLORA_NODES):
        raise ValueError("The shot prefab has no vegetation impulses")
    children = [_fixed_node(sources[name], variables, turn, caliber) for turn in FLORA_TURNS for name in FLORA_NODES]
    blast = {
        "__type__": data["__type__"],
        "objects": {
            "name": f"wotgim_flora_blast_{int(caliber)}",
            "uuid": root.get("uuid", "00000000-0000-0000-0000-000000000000"),
            "components": {
                "BW::RemoveGoDelayedComponent": {"delay": FLORA_LIFETIME, "disabledDomains": ["Server", "Editor"]},
                "cgf::TransformComponent": {},
            },
            "children": children,
        },
        "version": data.get("version"),
        "versionModules": data.get("versionModules", {}),
    }
    return json.dumps(blast, ensure_ascii=False, indent="\t").encode("utf-8")


def amplify_shot_prefab(raw_bytes: bytes) -> bytes:
    """Return modified prefab JSON bytes with amplified concussion & wind vector fields."""
    data = json.loads(raw_bytes.decode("utf-8"))
    root_obj = data.get("objects")
    if isinstance(root_obj, dict):
        _amplify_node(root_obj)
    return json.dumps(data, ensure_ascii=False, indent="\t").encode("utf-8")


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
def _locate_sources_cached(norm_pkgs_dir: str, _mtime_ns: int) -> Tuple[Tuple[str, int, int, str], ...]:
    found: List[Tuple[str, int, int, str]] = []
    for pkg_pattern, member in SHOT_PREFAB_TARGETS:
        for pkg_path in sorted(glob.glob(os.path.join(norm_pkgs_dir, pkg_pattern))):
            try:
                st = os.stat(pkg_path)
                norm = os.path.normcase(os.path.abspath(pkg_path))
                if _pkg_has_member(norm, st.st_size, st.st_mtime_ns, member):
                    found.append((pkg_path, st.st_size, st.st_mtime_ns, member))
                    break
            except OSError:
                continue
    # Tanks with their own groundwave prefab keep it in their own package.
    have = {member for *_, member in found}
    for pkg_path in sorted(glob.glob(os.path.join(norm_pkgs_dir, "*.pkg"))):
        try:
            st = os.stat(pkg_path)
            with zipfile.ZipFile(pkg_path, "r") as zf:
                members = [name for name in zf.namelist()
                           if name.startswith(GROUNDWAVE_FOLDER) and name.endswith(".prefab") and name not in have]
        except (OSError, zipfile.BadZipFile):
            continue
        for member in members:
            have.add(member)
            found.append((pkg_path, st.st_size, st.st_mtime_ns, member))
    return tuple(found)


def _locate_sources(game_dir: Optional[str]) -> List[Tuple[str, int, int, str]]:
    """Return (pkg_path, size, mtime_ns, member) for the available stock prefabs."""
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
    return [(member, size, mtime_ns) for _, size, mtime_ns, member in _locate_sources(game_dir)]


def entries(game_dir: Optional[str]) -> Dict[str, bytes]:
    """Build independent replay prefabs with no files on the stock resource paths."""
    variants = {}
    for pkg_path, _, _, member in _locate_sources(game_dir):
        try:
            with zipfile.ZipFile(pkg_path, "r") as zf:
                variants[member] = amplify_shot_prefab(zf.read(member)).decode("utf-8")
        except (OSError, KeyError, ValueError, zipfile.BadZipFile):
            continue
    paths = {stock: replay_path(stock) for stock in variants}
    out = {}
    for member, serialized in variants.items():
        for stock, replay in paths.items():
            serialized = serialized.replace(json.dumps(stock), json.dumps(replay))
        out[f"res/{paths[member]}"] = serialized.encode("utf-8")
    source = next((pkg for pkg, _, _, member in _locate_sources(game_dir) if member == FLORA_SOURCE), None)
    if source is not None:
        try:
            with zipfile.ZipFile(source, "r") as zf:
                shot = zf.read(FLORA_SOURCE)
            for size, caliber in FLORA_SIZES.items():
                out[f"res/{flora_path(size)}"] = flora_blast_prefab(shot, caliber)
        except (OSError, KeyError, ValueError, zipfile.BadZipFile):
            pass
    return out


def flora_path(size: str) -> str:
    return f"{REPLAY_PREFAB_ROOT}explosion_flora_blast_{size}.prefab"
