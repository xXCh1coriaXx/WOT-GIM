#!/usr/bin/env python
"""Read-only report of cache_upscaled/ PNGs that the current config.json would NOT read.

Ownership is decided conservatively: when a file cannot be proven stale it is classified live.
`--move-to DIR` preserves relative paths and stops on a destination collision.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
from collections import defaultdict
from pathlib import Path
from typing import Any, Iterable


from textures.scripts import build_mod as b  # noqa: E402
from textures.scripts.wot_discovery import resolve_camo_specs, selected_camo_paths, upscale_scale  # noqa: E402

_TANK_RE = re.compile(r"^([0-9a-f]{16})_[0-9a-f]{20}_.+_\d+x\d+\.png$")
_STEM_RE = re.compile(r"^(.*)_[0-9a-f]{12}_.+_\d+x\d+\.png$")
_MODEL_TOKENS = ("fast", "lanczos", "ultrasharp-4x", "realesrgan-x4plus", "realesr-animevideov3", "realesr-animevideov3-x2",
                 "4xLSDIRCompactC3", "fallback-anm")


def _stem_key(stem: str) -> str:
    stem = re.sub(r"_hd$", "", stem, flags=re.IGNORECASE)
    return re.sub(r"_(AM|NM|GMM|ANM)$", "", stem, flags=re.IGNORECASE).casefold()


def _tank_models(config: dict[str, Any]) -> set[str]:
    return {config.get("am_model") or b.DEFAULT_AM_MODEL, config.get("anm_model") or "4x-Normal-RG0-DXT5nm", *_MODEL_TOKENS}


def _legacy_keys(names):
    # Index once per report instead of scanning the directory for every model and texture.
    return {name.partition("~onnx-")[0] + "_" + name.rsplit("_", 1)[1]
            for name in names if "~onnx-" in name}


def _legacy_key(name):
    prefix, sep, tail = name.rpartition("~")
    if sep and "_" in tail and not tail.startswith("onnx-"):
        return prefix + "_" + tail.rsplit("_", 1)[1]
    return None


def _spec_cache_names(key: str, spec: dict[str, Any], models: set[str], game_dir: str, cache_dir: str):
    """Returns (exact cache file names, uncertain identity prefixes, warnings) for one tank spec."""
    names: set[str] = set()
    uncertain: set[str] = set()
    warnings = []
    nation, vehicle = spec["nation"], spec["vehicle_dir"]
    for item in spec["textures"]:
        rel, pkg, _vw, _vh, tw, th = item[:6]
        fourcc, tex_type = item[6:8] if len(item) >= 8 else ("", "")
        try:
            for model in sorted(models):
                path = b.tank_cache_path(game_dir, nation, vehicle, rel, pkg,
                                         b.tank_cache_model(model, tex_type, fourcc), tw, th, cache_dir)
                names.add(os.path.basename(path))

        except (OSError, ValueError, KeyError) as exc:
            prefix = f"vehicles/{nation}/{vehicle}/{rel}"
            for ext in ("_hd.dds", ".dds"):
                uncertain.add(hashlib.sha256((prefix + ext).casefold().encode()).hexdigest()[:16])
            warnings.append(f"tank {key}/{rel}: {exc}")
    return names, uncertain, warnings


def live_tank_keys(config: dict[str, Any], game_dir: str, cache_dir: str):
    """Returns (exact live file names, identity prefixes whose ownership is uncertain, warnings)."""
    names: set[str] = set()
    uncertain: set[str] = set()
    warnings = []
    models = _tank_models(config)
    specs = b.resolve_active_tank_specs(config, game_dir)
    for key, spec in specs.items():
        spec_names, spec_uncertain, spec_warnings = _spec_cache_names(key, spec, models, game_dir, cache_dir)
        names |= spec_names
        uncertain |= spec_uncertain
        warnings.extend(spec_warnings)
    return names, uncertain, warnings


def tank_cache_ownership(config: dict[str, Any], cache_dir: str) -> dict[str, Any]:
    """Attribute top-level tank cache PNGs to the configured tanks that own them.

    A file belongs to a tank only when its exact name is produced by that tank alone (same hashed
    identity as `live_tank_keys`). Names produced by several tanks are `shared`; names under an
    identity prefix whose ownership could not be computed are skipped and reported in warnings.
    Returns {"tanks": {key: {"name", "files": [(rel, size)], "shared_files"}}, "warnings": [...]}.
    """
    game_dir = config.get("game_dir") or b.DEFAULT_GAME_DIR
    models = _tank_models(config)
    specs = b.resolve_active_tank_specs(config, game_dir, include_disabled=True)
    warnings: list[str] = []
    names_by_tank: dict[str, set[str]] = {}
    uncertain: set[str] = set()
    for key, spec in specs.items():
        names, spec_uncertain, spec_warnings = _spec_cache_names(key, spec, models, game_dir, cache_dir)
        names_by_tank[key] = names
        uncertain |= spec_uncertain
        warnings.extend(spec_warnings)
    owners: dict[str, list[str]] = defaultdict(list)
    for key, names in names_by_tank.items():
        for name in names:
            owners[name].append(key)

    legacy_owners = defaultdict(list)
    for key, names in names_by_tank.items():
        for name in _legacy_keys(names):
            legacy_owners[name].append(key)

    tanks: dict[str, dict[str, Any]] = {
        key: {"name": spec.get("display_name") or key, "files": [], "shared_files": 0}
        for key, spec in specs.items()
    }
    skipped_uncertain = 0
    try:
        entries = list(os.scandir(cache_dir))
    except OSError:
        entries = []
    for entry in entries:
        match = _TANK_RE.match(entry.name)
        keys = owners.get(entry.name) or legacy_owners.get(_legacy_key(entry.name))
        if match is None or not keys:
            continue
        try:
            if entry.is_symlink() or not entry.is_file(follow_symlinks=False):
                continue
            size = entry.stat(follow_symlinks=False).st_size
        except OSError:
            continue
        if match.group(1) in uncertain:
            skipped_uncertain += 1
            continue
        if len(keys) == 1:
            tanks[keys[0]]["files"].append((entry.name, size))
        else:
            for key in keys:
                tanks[key]["shared_files"] += 1
    if skipped_uncertain:
        warnings.append(f"{skipped_uncertain} cache file(s) have uncertain ownership and were left out")
    return {"tanks": tanks, "warnings": warnings}


def clear_tank_cache(config: dict[str, Any], cache_dir: str, tank_key: str) -> dict[str, Any]:
    """Delete the cache PNGs owned exclusively by `tank_key`, strictly inside cache_dir.

    Raises KeyError for an unknown tank. Ownership is recomputed here, never taken from a listing.
    """
    ownership = tank_cache_ownership(config, cache_dir)
    if tank_key not in ownership["tanks"]:
        raise KeyError(tank_key)
    real_cache = os.path.normcase(os.path.realpath(cache_dir))
    deleted_files = deleted_bytes = 0
    errors: list[str] = []
    for name, _size in ownership["tanks"][tank_key]["files"]:
        target = os.path.join(cache_dir, name)
        if os.path.islink(target) or getattr(os.path, "isjunction", lambda _p: False)(target):
            continue
        real_target = os.path.normcase(os.path.realpath(target))
        if os.path.dirname(real_target) != real_cache:
            errors.append(f"Refusing to delete outside cache_dir: {target}")
            continue
        if not os.path.isfile(target):
            continue
        try:
            size = os.path.getsize(target)
            os.unlink(target)
        except OSError as exc:
            errors.append(f"Could not remove {target}: {exc}")
            continue
        deleted_files += 1
        deleted_bytes += size
    return {"deleted_files": deleted_files, "deleted_bytes": deleted_bytes, "errors": errors,
            "warnings": ownership["warnings"]}


def live_camo_names(config: dict[str, Any], game_dir: str):
    """Returns (live names, None) or (None, reason) when the client cannot resolve the selection."""
    if not config.get("include_camos", True):
        return set(), None
    try:
        specs = resolve_camo_specs(game_dir, selected_camo_paths(config), upscale_scale(config, "camo_scale", 4))
    except Exception as exc:  # unknown client/selection: stay conservative
        return None, f"{type(exc).__name__}: {exc}"
    models = {config.get("am_model") or b.DEFAULT_AM_MODEL, *_MODEL_TOKENS}
    hashed_models = set(models)
    for tt in ("CAMO_RGB", "CAMO_MASK"):
        for model in models:
            for mode in ("ai", "light", "fast"):
                hashed_models.add(b.camo_cache_model(tt, model, mode)[0])
    names = set()
    for item in specs:
        size = f"{item.target_width}x{item.target_height}"
        names.add(f"{item.cache_key}_{size}.png")
        names.update(f"{item.cache_key}_{model}_{size}.png" for model in hashed_models)
    return names, None


def _selected_attachment_ids(config: dict[str, Any]) -> list[int]:
    raw = config.get("attachment_ids")
    return sorted({v for v in raw if type(v) is int and v > 0}) if isinstance(raw, list) else []


def _attachment_stems(config: dict[str, Any], game_dir: str) -> tuple[set[str], str | None]:
    """Return (attachment texture stem keys, error/warning or None) for selected attachment_ids."""
    ids = _selected_attachment_ids(config)
    if not ids:
        return set(), None
    try:
        from unified.garage_sync.attachments import resolve_attachment_assets
        resolved = resolve_attachment_assets(game_dir, ids)
        stems: set[str] = set()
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
                    stems.add(_stem_key(Path(str(entry).replace("\\", "/")).stem))
        if unresolved:
            return stems, "; ".join(unresolved)
        return stems, None
    except Exception as exc:
        return set(), f"{type(exc).__name__}: {exc}"


def classify(config: dict[str, Any], cache_dir: str) -> dict[str, Any]:
    game_dir = config.get("game_dir") or b.DEFAULT_GAME_DIR
    warnings = []
    tank_names, tank_uncertain, tank_warn = live_tank_keys(config, game_dir, cache_dir)
    warnings.extend(tank_warn)
    camo_names, camo_error = live_camo_names(config, game_dir)
    legacy_tanks = _legacy_keys(tank_names)
    legacy_camos = _legacy_keys(camo_names or ())
    if camo_error:
        warnings.append(f"camo selection unresolved, all non-tank root files kept live: {camo_error}")
    att_stems, att_error = _attachment_stems(config, game_dir)
    if att_error:
        warnings.append(f"attachment selection unresolved, attachment cache files kept live: {att_error}")
    att_dir = os.path.normcase(os.path.join(cache_dir, "attachments"))

    files = []
    for root, _dirs, filenames in os.walk(cache_dir):
        for name in filenames:
            path = os.path.join(root, name)
            rel = os.path.relpath(path, cache_dir)
            in_root = os.path.normcase(root) == os.path.normcase(cache_dir)
            tank = _TANK_RE.match(name) if in_root else None
            if os.path.normcase(root) == att_dir:
                category = "attachments"
                match = _STEM_RE.match(name)
                if not name.lower().endswith(".png"):
                    live, reason = True, "not a cache png"
                elif att_error:
                    live, reason = True, "attachment selection unresolved"
                elif match is None:
                    live, reason = True, "unrecognised attachment name"
                elif _stem_key(match.group(1)) in att_stems:
                    live, reason = True, "stem selected in attachments"
                else:
                    live, reason = False, "texture not selected in any attachment"
            elif not in_root:
                category, live, reason = "other", True, "outside managed cache folders"
            elif tank:
                category = "tank"
                if name in tank_names or _legacy_key(name) in legacy_tanks:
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
                elif name in camo_names or _legacy_key(name) in legacy_camos:
                    live, reason = True, "current camo key"
                else:
                    live, reason = False, "no selected camo/tank maps to this name (old key format or deselected)"
            try:
                size = os.path.getsize(path)
            except OSError:
                size = 0
            files.append({"path": rel.replace("\\", "/"), "category": category, "live": live,
                          "reason": reason, "size": size})

    totals: dict[str, dict[str, int]] = defaultdict(lambda: {"live_files": 0, "live_bytes": 0,
                                                               "orphan_files": 0, "orphan_bytes": 0})
    for entry in files:
        t = totals[entry["category"]]
        key = "live" if entry["live"] else "orphan"
        t[f"{key}_files"] += 1
        t[f"{key}_bytes"] += entry["size"]
    return {"cache_dir": cache_dir, "totals": dict(totals), "warnings": warnings,
            "orphans": [f for f in files if not f["live"]]}


def move_orphans(report: dict[str, Any], dest: str) -> int:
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
        if os.name == "nt":
            os.rename(src, target)
        else:
            os.link(src, target)
            os.unlink(src)
        moved += 1
    return moved


def prune_unused_cache(
    config: dict[str, Any],
    cache_dir: str,
) -> dict[str, Any]:
    """Delete only provably orphaned cache files strictly inside cache_dir and prune empty subdirs."""
    report = classify(config, cache_dir)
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


def format_summary(report: dict[str, Any]) -> str:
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


def main(argv: Iterable[str] | None = None) -> int:
    Path(__file__).resolve().parents[2]
    parser = argparse.ArgumentParser(description=__doc__)
    from textures.scripts.app_paths import CONFIG_PATH  # noqa: PLC0415

    parser.add_argument("--config", default=CONFIG_PATH)
    parser.add_argument("--cache-dir", default=b.DEFAULT_CACHE_DIR)
    parser.add_argument("--json", metavar="PATH", help="write the full report (incl. orphan list) as JSON")
    parser.add_argument("--move-to", metavar="DIR", help="move orphans here (preserving relative paths)")
    args = parser.parse_args(list(argv) if argv is not None else None)

    with open(args.config, "r", encoding="utf-8") as handle:
        config = json.load(handle)
    report = classify(config, os.path.abspath(args.cache_dir))
    print(format_summary(report))
    if args.json:
        with open(args.json, "w", encoding="utf-8") as handle:
            json.dump(report, handle, indent=2)
    if args.move_to:
        print(f"Moved {move_orphans(report, args.move_to)} orphaned files to {args.move_to}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
