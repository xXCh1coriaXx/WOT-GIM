#!/usr/bin/env python
"""Read-only report of cache_upscaled/ PNGs that the current config.json would NOT read.

Ownership is decided conservatively: when a file cannot be proven stale it is classified live.
`--move-to DIR` relocates orphans (os.replace, relative paths preserved); nothing is ever deleted.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, Iterable, Optional, Set

sys.path.insert(0, str(Path(__file__).resolve().parent))

import build_mod as b  # noqa: E402
from wot_discovery import resolve_camo_specs, selected_camo_paths, upscale_scale  # noqa: E402

_TANK_RE = re.compile(r"^([0-9a-f]{16})_[0-9a-f]{20}_.+_\d+x\d+\.png$")
_MAP_RE = re.compile(r"^(.*)_[0-9a-f]{12}_.+_\d+x\d+\.png$")
_MODEL_TOKENS = ("lanczos", "realesrgan-x4plus", "realesr-animevideov3", "realesr-animevideov3-x2",
                 "4xLSDIRCompactC3", "fallback-anm")


def _map_stem_key(stem: str) -> str:
    stem = re.sub(r"_hd$", "", stem, flags=re.IGNORECASE)
    return re.sub(r"_(AM|NM|GMM|ANM)$", "", stem, flags=re.IGNORECASE).casefold()


def live_tank_keys(config: Dict[str, Any], game_dir: str, cache_dir: str, esr_path: str):
    """Returns (exact live file names, identity prefixes whose ownership is uncertain, warnings)."""
    names: Set[str] = set()
    uncertain: Set[str] = set()
    warnings = []
    models = {config.get("am_model") or "ultrasharp-4x", config.get("anm_model") or "4x-Normal-RG0-DXT5nm", *_MODEL_TOKENS}
    specs = b.resolve_active_tank_specs(config, game_dir)
    for key, spec in specs.items():
        nation, vehicle = spec["nation"], spec["vehicle_dir"]
        for item in spec["textures"]:
            rel, pkg, _vw, _vh, tw, th = item[:6]
            try:
                for model in sorted(models):
                    for legacy in (False, True):
                        path = b.tank_cache_path(game_dir, nation, vehicle, rel, pkg, model, tw, th, cache_dir,
                                                 esr_path=esr_path, legacy=legacy)
                        names.add(os.path.basename(path))
            except (OSError, ValueError, KeyError) as exc:
                prefix = f"vehicles/{nation}/{vehicle}/{rel}"
                for ext in ("_hd.dds", ".dds"):
                    uncertain.add(hashlib.sha256((prefix + ext).casefold().encode()).hexdigest()[:16])
                warnings.append(f"tank {key}/{rel}: {exc}")
    return names, uncertain, warnings


def live_camo_names(config: Dict[str, Any], game_dir: str):
    """Returns (live names, None) or (None, reason) when the client cannot resolve the selection."""
    if not config.get("include_camos", True):
        return set(), None
    try:
        specs = resolve_camo_specs(game_dir, selected_camo_paths(config), upscale_scale(config, "camo_scale", 4))
    except Exception as exc:  # unknown client/selection: stay conservative
        return None, f"{type(exc).__name__}: {exc}"
    models = {config.get("am_model") or "ultrasharp-4x", *_MODEL_TOKENS}
    names = set()
    for item in specs:
        size = f"{item.target_width}x{item.target_height}"
        names.add(f"{item.cache_key}_{size}.png")
        names.update(f"{item.cache_key}_{model}_{size}.png" for model in models)
    return names, None


def live_map_stems(config: Dict[str, Any]) -> Set[str]:
    return {_map_stem_key(Path(str(tex).replace("\\", "/")).stem)
            for entry in config.get("maps") or [] if isinstance(entry, dict)
            for tex in entry.get("textures") or []}


def _selected_attachment_ids(config: Dict[str, Any]) -> list[int]:
    raw = config.get("attachment_ids")
    return sorted({v for v in raw if type(v) is int and v > 0}) if isinstance(raw, list) else []


def _attachment_map_stems(config: Dict[str, Any], game_dir: str) -> tuple[Set[str], Optional[str]]:
    """Return (attachment texture stem keys, error/warning or None) for selected attachment_ids."""
    ids = _selected_attachment_ids(config)
    if not ids:
        return set(), None
    try:
        try:
            from unified.garage_sync.attachments import resolve_attachment_assets  # noqa: PLC0415
        except ImportError:
            try:
                from garage_sync.attachments import resolve_attachment_assets  # noqa: PLC0415
            except ImportError:
                repo_root = str(Path(__file__).resolve().parents[2])
                if repo_root not in sys.path:
                    sys.path.insert(0, repo_root)
                from unified.garage_sync.attachments import resolve_attachment_assets  # noqa: PLC0415
        resolved = resolve_attachment_assets(game_dir, ids)
        stems: Set[str] = set()
        unresolved = []
        for item_id in ids:
            item = resolved.get(item_id) if isinstance(resolved, dict) else None
            textures = (item or {}).get("textures") or ()
            if not textures or (item or {}).get("blocked_reason"):
                unresolved.append(f"{item_id}: {(item or {}).get('blocked_reason') or 'no textures'}")
                continue
            for tex in textures:
                entry = tex.get("entry")
                if entry:
                    stems.add(_map_stem_key(Path(str(entry).replace("\\", "/")).stem))
        if unresolved:
            return stems, "; ".join(unresolved)
        return stems, None
    except Exception as exc:
        return set(), f"{type(exc).__name__}: {exc}"


def classify(config: Dict[str, Any], cache_dir: str, esr_path: str = b.DEFAULT_REALESRGAN) -> Dict[str, Any]:
    game_dir = config.get("game_dir") or b.DEFAULT_GAME_DIR
    warnings = []
    tank_names, tank_uncertain, tank_warn = live_tank_keys(config, game_dir, cache_dir, esr_path)
    warnings.extend(tank_warn)
    camo_names, camo_error = live_camo_names(config, game_dir)
    if camo_error:
        warnings.append(f"camo selection unresolved, all non-tank root files kept live: {camo_error}")
    map_stems = live_map_stems(config)
    att_stems, att_error = _attachment_map_stems(config, game_dir)
    map_stems |= att_stems
    keep_all_maps_live = bool(att_error)
    if att_error:
        warnings.append(f"attachment selection unresolved, map cache files kept live: {att_error}")
    maps_dir = os.path.normcase(os.path.join(cache_dir, "maps"))

    files = []
    for root, _dirs, filenames in os.walk(cache_dir):
        for name in filenames:
            path = os.path.join(root, name)
            rel = os.path.relpath(path, cache_dir)
            in_maps = os.path.normcase(root) == maps_dir or os.path.normcase(root).startswith(maps_dir + os.sep)
            tank = _TANK_RE.match(name) if root == cache_dir else None
            if in_maps:
                category = "maps"
                match = _MAP_RE.match(name)
                if not name.lower().endswith(".png"):
                    live, reason = True, "not a cache png"
                elif keep_all_maps_live:
                    live, reason = True, "attachment selection unresolved"
                elif match is None:
                    live, reason = True, "unrecognised map name"
                elif _map_stem_key(match.group(1)) in map_stems:
                    live, reason = True, "stem selected in config maps or attachments"
                else:
                    live, reason = False, "texture not selected in any configured map"
            elif tank:
                category = "tank"
                if name in tank_names:
                    live, reason = True, "current tank key (new or legacy identity)"
                elif tank.group(1) in tank_uncertain:
                    live, reason = True, "tank texture could not be keyed"
                else:
                    live, reason = False, "no configured tank texture/model/source maps to this key"
            else:
                category = "camo/other"
                if not name.lower().endswith(".png"):
                    live, reason = True, "not a cache png"
                elif name.startswith(".texture-cache-"):
                    live, reason = False, "abandoned staging file"
                elif camo_names is None:
                    live, reason = True, "camo selection unresolved"
                elif name in camo_names:
                    live, reason = True, "current camo key"
                else:
                    live, reason = False, "no selected camo/tank maps to this name (old key format or deselected)"
            try:
                size = os.path.getsize(path)
            except OSError:
                size = 0
            files.append({"path": rel.replace("\\", "/"), "category": category, "live": live,
                          "reason": reason, "size": size})

    totals: Dict[str, Dict[str, int]] = defaultdict(lambda: {"live_files": 0, "live_bytes": 0,
                                                               "orphan_files": 0, "orphan_bytes": 0})
    for entry in files:
        t = totals[entry["category"]]
        key = "live" if entry["live"] else "orphan"
        t[f"{key}_files"] += 1
        t[f"{key}_bytes"] += entry["size"]
    return {"cache_dir": cache_dir, "totals": dict(totals), "warnings": warnings,
            "orphans": [f for f in files if not f["live"]]}


def move_orphans(report: Dict[str, Any], dest: str) -> int:
    cache_dir = os.path.abspath(report["cache_dir"])
    dest = os.path.abspath(dest)
    if os.path.normcase(dest) == os.path.normcase(cache_dir) or os.path.normcase(dest).startswith(os.path.normcase(cache_dir) + os.sep):
        raise ValueError("--move-to must be outside the cache directory")
    moved = 0
    for entry in report["orphans"]:
        src = os.path.join(cache_dir, *entry["path"].split("/"))
        target = os.path.join(dest, *entry["path"].split("/"))
        if not os.path.isfile(src):
            continue
        os.makedirs(os.path.dirname(target), exist_ok=True)
        os.replace(src, target)
        moved += 1
    return moved


def prune_unused_cache(
    config: Dict[str, Any],
    cache_dir: str,
    *,
    esr_path: str = b.DEFAULT_REALESRGAN,
) -> Dict[str, Any]:
    """Delete only provably orphaned cache files strictly inside cache_dir and prune empty subdirs."""
    report = classify(config, cache_dir, esr_path)
    real_cache = os.path.realpath(cache_dir)
    real_cache_norm = os.path.normcase(real_cache)
    removed_count = 0
    removed_bytes = 0
    errors = []

    for entry in report.get("orphans", []):
        if entry.get("live", True) is not False:
            continue
        target = os.path.join(cache_dir, *str(entry["path"]).split("/"))
        if os.path.islink(target):
            continue
        real_target = os.path.realpath(target)
        real_target_norm = os.path.normcase(real_target)
        if not real_target_norm.startswith(real_cache_norm + os.sep):
            errors.append(f"Refusing to delete outside cache_dir: {target}")
            continue
        if not os.path.isfile(real_target):
            continue
        try:
            size = os.path.getsize(real_target)
            os.unlink(real_target)
            removed_count += 1
            removed_bytes += size
        except OSError as exc:
            errors.append(f"Could not remove {target}: {exc}")

    if os.path.isdir(real_cache):
        for root, _dirs, _files in os.walk(real_cache, topdown=False, followlinks=False):
            real_root = os.path.realpath(root)
            real_root_norm = os.path.normcase(real_root)
            if real_root_norm == real_cache_norm or not real_root_norm.startswith(real_cache_norm + os.sep):
                continue
            if os.path.islink(root):
                continue
            try:
                if not os.listdir(real_root):
                    os.rmdir(real_root)
            except OSError:
                pass

    return {
        "removed_count": removed_count,
        "removed_bytes": removed_bytes,
        "errors": errors,
        "warnings": list(report.get("warnings", [])),
    }


def _gb(n: int) -> str:
    return f"{n / 1024 ** 3:.2f} GB"


def format_summary(report: Dict[str, Any]) -> str:
    lines = [f"Cache report for {report['cache_dir']}"]
    live = orphan = 0
    for category, t in sorted(report["totals"].items()):
        lines.append(f"  {category:11s} live {t['live_files']:5d} files {_gb(t['live_bytes']):>9s} | "
                     f"orphaned {t['orphan_files']:5d} files {_gb(t['orphan_bytes']):>9s}")
        live += t["live_bytes"]
        orphan += t["orphan_bytes"]
    lines.append(f"  total       live {_gb(live)} | orphaned {_gb(orphan)}")
    lines.extend(f"  warning: {w}" for w in report["warnings"])
    return "\n".join(lines)


def main(argv: Optional[Iterable[str]] = None) -> int:
    root = Path(__file__).resolve().parents[2]
    parser = argparse.ArgumentParser(description=__doc__)
    from app_paths import CONFIG_PATH  # noqa: PLC0415

    parser.add_argument("--config", default=CONFIG_PATH)
    parser.add_argument("--cache-dir", default=b.DEFAULT_CACHE_DIR)
    parser.add_argument("--esr-path", default=b.DEFAULT_REALESRGAN)
    parser.add_argument("--json", metavar="PATH", help="write the full report (incl. orphan list) as JSON")
    parser.add_argument("--move-to", metavar="DIR", help="move orphans here (preserving relative paths)")
    args = parser.parse_args(list(argv) if argv is not None else None)

    with open(args.config, "r", encoding="utf-8") as handle:
        config = json.load(handle)
    report = classify(config, os.path.abspath(args.cache_dir), args.esr_path)
    print(format_summary(report))
    if args.json:
        with open(args.json, "w", encoding="utf-8") as handle:
            json.dump(report, handle, indent=2)
    if args.move_to:
        print(f"Moved {move_orphans(report, args.move_to)} orphaned files to {args.move_to}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
