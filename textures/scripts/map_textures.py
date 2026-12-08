"""Production map texture upscaling, packaging, and validation for WOT G.I.M."""

import json
import os
import threading
import xml.etree.ElementTree as ET
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, nullcontext
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Optional
from zipfile import ZIP_STORED, BadZipFile, ZipFile

import numpy as np
from PIL import Image

import hw_compute
from build_mod import (
    DEFAULT_CACHE_DIR,
    DEFAULT_TEXCONV,
    DEFAULT_REALESRGAN,
    _normalize_dxt5nm,
    _upscale_rgb,
    _has_ai_model,
    BuildCancelled,
    _check_cancel,
    _extract_pkg_dds_as_rgba,
    _resize_rgba_unpremultiplied,
    _texconv_encode,
    stamp_mip_badges,
)
from wot_common import build_dds_header, calc_dxt_mip_size, parse_dds_header, write_wotmod_stored
from wot_discovery import (
    expand_map_atlas_selection,
    is_map_normal,
    map_albedo_blocker,
    map_asset_scale,
    map_scaled_dimensions,
    map_upscale_factor,
    scale_atlas_processed,
    scaled_dimensions,  # noqa: F401 - re-exported for unified_core/web_gui
    scan_map_albedo,
)

MODEL = "4x-PBRify_UpscalerSPANV4"
NORMAL_MODEL = "4x-Normal-RG0-DXT5nm"
DEFAULT_MAP_CACHE_DIR = os.path.join(DEFAULT_CACHE_DIR, "maps")
MAP_MANIFEST_PREFIX = "WOT G.I.M Map build\n"
_LEGACY_KARELIA_MANIFEST_PREFIX = "WOT G.I.M Karelia build\n"
# Bump when build/validation rules change so cached "verified" results are discarded.
# 2: MIP badges cover only the added levels.
# 3: .atlas_processed coordinate scaling + coupled atlas tiles + _BAM/_AM2/.srt discovery.
# 4: Non-square MIP badge labels show WxH (e.g. 4Kx2K MIP0).
MAP_RULES_VERSION = 4
_MANIFEST_PREFIXES = (MAP_MANIFEST_PREFIX, _LEGACY_KARELIA_MANIFEST_PREFIX)


def _resolve_map_model(model: str) -> str:
    return model if model and _has_ai_model(DEFAULT_REALESRGAN, model) else MODEL


_CACHE_LOCKS_GUARD = threading.Lock()
_CACHE_LOCKS: dict[str, threading.Lock] = {}


def _cache_lock_for(path: Optional[Path]):
    """Return a per-cache-file lock so concurrent map builds share one AI upscale."""
    if path is None:
        return nullcontext()
    key = os.path.normcase(os.path.abspath(str(path)))
    with _CACHE_LOCKS_GUARD:
        lock = _CACHE_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _CACHE_LOCKS[key] = lock
        return lock


def index_map_cache_files(cache_dir: Optional[str] = None) -> dict[str, list[str]]:
    """Index PNGs in DEFAULT_MAP_CACHE_DIR by lowercase filename stem prefix for fast lookup."""
    root = Path(DEFAULT_MAP_CACHE_DIR if cache_dir is None else cache_dir)
    if not root.is_dir():
        return {}
    by_suffix: dict[str, list[str]] = {}
    for item in root.iterdir():
        if item.is_file() and item.suffix.lower() == ".png":
            by_suffix.setdefault(item.name.lower(), []).append(item.name)
    return by_suffix


def find_map_cache_file(
    entry: str,
    width: int,
    height: int,
    scale: int,
    model: str = MODEL,
    *,
    atlases=None,
    cache_files: Optional[dict[str, list[str]]] = None,
    cache_dir: Optional[str] = None,
) -> Optional[str]:
    """Return a cached PNG filename in DEFAULT_MAP_CACHE_DIR matching entry, scale, and model, if present."""
    try:
        eff_scale = map_upscale_factor(entry, width, height, scale, atlases=atlases)
    except ValueError:
        return None
    normal = is_map_normal(entry)
    resolved_model = (_normal_map_model() if normal else _resolve_map_model(model)).lower()
    stem = Path(entry).stem.lower()
    files = index_map_cache_files(cache_dir) if cache_files is None else cache_files
    if not files:
        return None
    targets = [(width * eff_scale, height * eff_scale)]
    if not normal and eff_scale == 2 and max(width * 4, height * 4) <= 4096:
        targets.append((width * 4, height * 4))
    prefix = f"{stem}_"
    for tw, th in targets:
        suffix = f"_{resolved_model}_{tw}x{th}.png"
        for lower_name, names in files.items():
            if lower_name.startswith(prefix) and lower_name.endswith(suffix):
                mid = lower_name[len(prefix):-len(suffix)]
                if len(mid) == 12:
                    return names[0]
    return None


def checked_dds(data: bytes) -> dict:
    info = parse_dds_header(data)
    if info["fourcc"] not in {"DXT1", "DXT5"} or info["expected_size"] != len(data):
        raise ValueError(f"Unsupported or invalid DDS layout: {info}")
    return info


def _stock_mip_skip_bytes(width: int, height: int, fourcc: str, skip_count: int) -> int:
    return sum(
        calc_dxt_mip_size(max(1, width >> i), max(1, height >> i), fourcc)
        for i in range(max(0, skip_count))
    )


def upscaled_top(
    packages,
    package,
    entry,
    game_dir,
    work,
    tag,
    wrap,
    compute_mode="auto",
    scale=2,
    *,
    mark_badges=False,
    e_cores_only=True,
    model=MODEL,
    cache_dir=None,
    cancel_event: Optional[threading.Event] = None,
    max_total_mips: Optional[int] = None,
    pkg_lock: Optional[threading.Lock] = None,
    eff_scale_override: Optional[int] = None,
):
    _check_cancel(cancel_event)
    if pkg_lock is not None:
        with pkg_lock:
            source = packages[package].read(entry)
    else:
        source = packages[package].read(entry)
    info = checked_dds(source)
    eff_scale = eff_scale_override if eff_scale_override is not None else map_upscale_factor(entry, info["width"], info["height"], scale)
    size = (info["width"] * eff_scale, info["height"] * eff_scale)
    extra_mips = eff_scale.bit_length() - 1
    fourcc = info["fourcc"]
    resolved_model = _resolve_map_model(model)
    target = None
    rgba = None
    active_cache = DEFAULT_MAP_CACHE_DIR if cache_dir is None else cache_dir
    src_hash = sha256(source).hexdigest()[:12]
    stem = Path(entry).stem
    cache_path = Path(active_cache) / f"{stem}_{src_hash}_{resolved_model}_{size[0]}x{size[1]}.png" if active_cache else None
    with _cache_lock_for(cache_path):
        if cache_path is not None:
            candidates = [cache_path]
            if eff_scale == 2:
                w4, h4 = info["width"] * 4, info["height"] * 4
                if max(w4, h4) <= 4096:
                    candidates.append(Path(active_cache) / f"{stem}_{src_hash}_{resolved_model}_{w4}x{h4}.png")
            for cand in candidates:
                if not cand.is_file():
                    continue
                try:
                    with Image.open(cand) as cached_im:
                        rgb_cached = cached_im.convert("RGB")
                    target = rgb_cached if rgb_cached.size == size else rgb_cached.resize(size, Image.Resampling.LANCZOS)
                    print(f"[CACHE HIT] {cand.name}", flush=True)
                    break
                except Exception:
                    target = None
        if target is None:
            rgba = _extract_pkg_dds_as_rgba(
                packages, package, [entry], game_dir, DEFAULT_TEXCONV, work, tag,
                e_cores_only=e_cores_only, pkg_lock=pkg_lock,
            )
            try:
                rgb = _upscale_rgb(
                    rgba.convert("RGB"), DEFAULT_REALESRGAN, resolved_model,
                    compute_mode=compute_mode, wrap=wrap, e_cores_only=e_cores_only,
                    cancel_event=cancel_event,
                )
            except InterruptedError as exc:
                raise BuildCancelled(str(exc)) from exc
            target = rgb if rgb.size == size else rgb.resize(size, Image.Resampling.LANCZOS)
            if cache_path is not None:
                cache_path.parent.mkdir(parents=True, exist_ok=True)
                tmp_cache = cache_path.with_name(f"{cache_path.stem}.{threading.get_ident()}.tmp.png")
                target.save(tmp_cache, format="PNG", compress_level=1)
                os.replace(tmp_cache, cache_path)
    alpha = None
    if fourcc == "DXT5":
        if rgba is None:
            rgba = _extract_pkg_dds_as_rgba(
                packages, package, [entry], game_dir, DEFAULT_TEXCONV, work, tag,
                e_cores_only=e_cores_only, pkg_lock=pkg_lock,
            )
        alpha = rgba.getchannel("A").resize(size, Image.Resampling.LANCZOS)
        target.putalpha(alpha)
    if mark_badges:
        # Badge only the added higher-resolution levels; stock mips stay byte-identical, so
        # a visible badge means upscaled detail is loaded and no badge means vanilla resolution.
        encode_mips = extra_mips
        mips = [build_dds_header(*size, encode_mips, fourcc)]
        for level in range(encode_mips):
            dimensions = tuple(max(1, edge >> level) for edge in size)
            if target.mode == "RGBA":
                mip = _resize_rgba_unpremultiplied(target, dimensions)
                marked = stamp_mip_badges(mip, Path(entry).stem, level)
                marked.putalpha(mip.getchannel("A"))
            else:
                mip = target if target.size == dimensions else target.resize(dimensions, Image.Resampling.LANCZOS)
                marked = stamp_mip_badges(mip, Path(entry).stem, level)
            mips.append(_texconv_encode(
                marked, fourcc, "1", DEFAULT_TEXCONV, work, f"{tag}_mip{level}",
                wrap=wrap, e_cores_only=e_cores_only,
            ))
        encoded = b"".join(mips)
    else:
        encode_mips = extra_mips
        encoded = _texconv_encode(
            target, fourcc, str(extra_mips), DEFAULT_TEXCONV, work, tag,
            wrap=wrap, e_cores_only=e_cores_only, include_header=True,
        )
    result = checked_dds(encoded)
    expected = (*size, encode_mips, fourcc)
    if (result["width"], result["height"], result["mips"], result["fourcc"]) != expected:
        raise ValueError(f"Unexpected encoded top mip for {entry}: {result}")
    if alpha is not None:
        with Image.open(BytesIO(encoded)) as dds:
            actual_alpha = dds.convert("RGBA").getchannel("A")
            alpha_error = np.abs(np.asarray(actual_alpha, dtype=np.int16) - np.asarray(alpha, dtype=np.int16))
        if alpha_error.mean() > 8 or (alpha.getextrema() == (255, 255) and alpha_error.max() != 0):
            raise ValueError(f"Unexpected encoded alpha error for {entry}: MAE {alpha_error.mean():.2f}")
        print(f"{entry}: {info['width']}x{info['height']} -> {size[0]}x{size[1]} {fourcc}; "
              f"top alpha MAE {alpha_error.mean():.2f}", flush=True)
    else:
        print(f"{entry}: {info['width']}x{info['height']} -> {size[0]}x{size[1]} {fourcc}", flush=True)
    return source, info, encoded, result


def _upscale_dxt5nm(src: Image.Image, size, model, work, tag, compute_mode, e_cores_only, cancel_event) -> Image.Image:
    """AI-upscale a WoT DXT5nm normal (X in alpha, Y in green, red mask) the way tank ANMs are."""
    arr = np.asarray(src.convert("RGBA"))
    packed = np.stack([arr[:, :, 3], arr[:, :, 1], np.zeros(arr.shape[:2], dtype=np.uint8)], axis=2)
    try:
        up = np.asarray(_upscale_rgb(
            Image.fromarray(packed, "RGB"), DEFAULT_REALESRGAN, model, "4", 256, work, tag,
            compute_mode=compute_mode, e_cores_only=e_cores_only, cancel_event=cancel_event,
        ).resize(size, Image.Resampling.LANCZOS))
    except InterruptedError as exc:
        raise BuildCancelled(str(exc)) from exc
    if np.any(packed != packed[0, 0]) and bool(np.all(up == up[0, 0])):
        raise RuntimeError("Refusing to use flat degenerate normal-map output")
    out = np.zeros((size[1], size[0], 4), dtype=np.uint8)
    out[:, :, 3], out[:, :, 1] = up[:, :, 0], up[:, :, 1]
    red = arr[:, :, 0]
    if red.min() == red.max():
        out[:, :, 0] = red[0, 0]
    else:
        out[:, :, 0] = np.asarray(Image.fromarray(red).resize(size, Image.Resampling.LANCZOS))
    return Image.fromarray(out, "RGBA")


def _normal_map_model() -> str:
    return NORMAL_MODEL if _has_ai_model(DEFAULT_REALESRGAN, NORMAL_MODEL) else "lanczos"


def upscaled_companion(
    packages,
    package,
    entry,
    kind,
    game_dir,
    work,
    tag,
    compute_mode="auto",
    scale=2,
    *,
    e_cores_only=True,
    cache_dir=None,
    cancel_event: Optional[threading.Event] = None,
    pkg_lock: Optional[threading.Lock] = None,
    eff_scale_override: Optional[int] = None,
):
    """Upscale a normal texture or decal companion (``nm`` DXT5nm normal or ``gmm`` data map); returns the new top mips.

    Normals use the tank ANM model when installed and Lanczos otherwise; GMM is always Lanczos
    because its channels are packed material data. Both encode with uniform block weighting.
    """
    _check_cancel(cancel_event)
    if pkg_lock is not None:
        with pkg_lock:
            source = packages[package].read(entry)
    else:
        source = packages[package].read(entry)
    info = checked_dds(source)
    eff_scale = eff_scale_override if eff_scale_override is not None else map_upscale_factor(
        entry, info["width"], info["height"], scale,
    )
    size = (info["width"] * eff_scale, info["height"] * eff_scale)
    extra_mips = eff_scale.bit_length() - 1
    model = _normal_map_model() if kind == "nm" else "lanczos"
    active_cache = DEFAULT_MAP_CACHE_DIR if cache_dir is None else cache_dir
    src_hash = sha256(source).hexdigest()[:12]
    stem = Path(entry).stem
    cache_path = Path(active_cache) / f"{stem}_{src_hash}_{model}_{size[0]}x{size[1]}.png" if active_cache else None
    target = None
    with _cache_lock_for(cache_path):
        if cache_path is not None:
            candidates = [cache_path]
            if eff_scale == 2:
                w4, h4 = info["width"] * 4, info["height"] * 4
                if max(w4, h4) <= 4096:
                    candidates.append(Path(active_cache) / f"{stem}_{src_hash}_{model}_{w4}x{h4}.png")
            for cand in candidates:
                if not cand.is_file():
                    continue
                try:
                    with Image.open(cand) as cached:
                        target = cached.convert("RGBA")
                    if target.size != size:
                        target = _resize_rgba_unpremultiplied(target, size)
                        if kind == "nm":
                            target = _normalize_dxt5nm(target)
                    print(f"[CACHE HIT] {cand.name}", flush=True)
                    break
                except Exception:
                    target = None
        if target is None:
            rgba = _extract_pkg_dds_as_rgba(
                packages, package, [entry], game_dir, DEFAULT_TEXCONV, work, tag,
                e_cores_only=e_cores_only, pkg_lock=pkg_lock,
            )
            if model == "lanczos":
                target = _resize_rgba_unpremultiplied(rgba, size)
            else:
                target = _upscale_dxt5nm(rgba, size, model, work, tag, compute_mode, e_cores_only, cancel_event)
            if kind == "nm":
                target = _normalize_dxt5nm(target)
            if cache_path is not None:
                cache_path.parent.mkdir(parents=True, exist_ok=True)
                tmp_cache = cache_path.with_name(f"{cache_path.stem}.{threading.get_ident()}.tmp.png")
                target.save(tmp_cache, format="PNG", compress_level=1)
                os.replace(tmp_cache, cache_path)
    fourcc = info["fourcc"]
    encoded = _texconv_encode(
        target, fourcc, str(extra_mips), DEFAULT_TEXCONV, work, tag,
        wrap=False, e_cores_only=e_cores_only, include_header=True, uniform=True,
    )
    result = checked_dds(encoded)
    if (result["width"], result["height"], result["mips"], result["fourcc"]) != (*size, extra_mips, fourcc):
        raise ValueError(f"Unexpected encoded top mip for {entry}: {result}")
    print(f"{entry}: {info['width']}x{info['height']} -> {size[0]}x{size[1]} {fourcc} ({model})", flush=True)
    return source, info, encoded, result


def _map_metadata(
    map_spec: dict,
    scale: int,
    sources: dict,
    mark_badges: bool,
    atlases: Optional[dict] = None,
) -> bytes:
    root = ET.Element("root")
    ET.SubElement(root, "id").text = f"local.wotgim.map.{map_spec['key']}"
    ET.SubElement(root, "version").text = "1.0.0"
    ET.SubElement(root, "name").text = f"{map_spec['name']} Textures"
    ET.SubElement(root, "description").text = f"Upscaled {map_spec['name']} textures."
    manifest = {
        "version": 1,
        "map_id": map_spec["map_id"],
        "scale": scale,
        "sources": sources,
        "marked": mark_badges,
        "rules": MAP_RULES_VERSION,
    }
    if any(is_map_normal(entry) for entry in sources):
        manifest["normal_scale"] = map_spec.get("normal_scale", 2)
    if atlases:
        manifest["atlases"] = atlases
    payload = json.dumps(manifest, separators=(",", ":"))
    root.append(ET.Comment(MAP_MANIFEST_PREFIX + payload.replace("--", r"\u002d\u002d")))
    return ET.tostring(root, encoding="utf-8") + b"\n"


def _map_manifest(archive: ZipFile) -> dict:
    if archive.comment:
        raise ValueError("Map WOTMOD must have an empty ZIP comment")
    try:
        parser = ET.XMLParser(target=ET.TreeBuilder(insert_comments=True))
        root = ET.fromstring(archive.read("meta.xml"), parser=parser)
    except ET.ParseError as err:
        raise ValueError("Invalid map mod metadata") from err
    data = None
    for child in root:
        if child.tag is not ET.Comment:
            continue
        text = child.text or ""
        prefix = next((p for p in _MANIFEST_PREFIXES if text.startswith(p)), None)
        if prefix is not None:
            data = text.removeprefix(prefix)
            break
    if data is None:
        raise ValueError("Map build manifest is missing")
    manifest = json.loads(data)
    if (not isinstance(manifest, dict) or manifest.get("version") != 1
            or type(manifest.get("scale")) is not int or manifest["scale"] not in (2, 4)
            or type(manifest.get("normal_scale", 2)) is not int or manifest.get("normal_scale", 2) not in (2, 4)
            or not isinstance(manifest.get("sources"), dict) or not manifest["sources"]):
        raise ValueError("Invalid map build manifest")
    return manifest


def read_map_manifest(archive_path) -> dict:
    with ZipFile(archive_path) as archive:
        return _map_manifest(archive)


def _validate_map_dds(archive, entry, dimensions, mips, fourcc, stock_mips):
    data = archive.read(f"res/{entry}")
    info = checked_dds(data)
    if ((info["width"], info["height"], info["mips"], info["fourcc"]) != (*dimensions, mips, fourcc)
            or not data[128:].endswith(stock_mips)):
        raise ValueError(f"Invalid built texture or mip chain: {entry}")


def validate_map_build(game_dir, map_spec: dict, archive_path, *, verify_members=True):
    """Verify a map texture archive against the sources mounted by the current client."""
    map_id = map_spec["map_id"]
    map_name = map_spec["name"]
    try:
        with ZipFile(archive_path) as archive, ExitStack() as stack:
            manifest = _map_manifest(archive)
            if manifest.get("map_id") and manifest["map_id"] != map_id:
                raise ValueError(f"Archive targets {manifest['map_id']}, expected {map_id}")
            if manifest.get("marked") is True and manifest.get("rules", 1) != MAP_RULES_VERSION:
                # Badge layout changed (rules 2: only added levels are badged); unmarked builds are unaffected.
                raise ValueError("Built with older MIP badge rules; rebuild needed")
            scale = manifest["scale"]
            catalog = scan_map_albedo(game_dir, map_id)
            members = {"meta.xml"}
            packages = {}

            def read_source(record):
                package = record["package"]
                if package not in packages:
                    packages[package] = stack.enter_context(ZipFile(package))
                return packages[package].read(record["entry"])

            marked = manifest.get("marked") is True
            manifest_atlases = manifest.get("atlases") or {}
            catalog_atlases: dict[str, dict] = {}
            for rec in catalog.values():
                for atlas in rec.get("atlases") or ():
                    catalog_atlases.setdefault(atlas["entry"], atlas)
            problems = []
            for entry, saved in manifest["sources"].items():
                asset = catalog.get(entry)
                if asset is None:
                    problems.append(f"{entry}: missing from client")
                    continue
                blocker = map_albedo_blocker(asset, map_id)
                if blocker:
                    problems.append(f"{entry}: {blocker}")
                    continue

                high = read_source(asset)
                high_info = checked_dds(high)
                eff_scale = map_upscale_factor(
                    entry, high_info["width"], high_info["height"],
                    map_asset_scale(entry, scale, manifest.get("normal_scale", 2)), atlases=asset.get("atlases"),
                )
                for a in asset.get("atlases") or ():
                    saved_a = manifest_atlases.get(a["entry"])
                    if isinstance(saved_a, dict) and isinstance(saved_a.get("factor"), int):
                        eff_scale = min(eff_scale, saved_a["factor"])
                dimensions = (high_info["width"] * eff_scale, high_info["height"] * eff_scale)
                extra_mips = eff_scale.bit_length() - 1
                fourcc = high_info["fourcc"]
                current = {entry: sha256(high).hexdigest()}
                low = asset["low"]
                if low is not None:
                    low_entry = low["entry"]
                    low_data = read_source(low)
                    current[low_entry] = sha256(low_data).hexdigest()
                companion_data = []
                for companion in asset.get("companions") or ():
                    data = read_source(companion)
                    current[companion["entry"]] = sha256(data).hexdigest()
                    companion_data.append((companion["entry"], data))
                if current != saved:
                    problems.append(f"{entry}: source content or layout changed")
                    continue

                outputs = {f"res/{name}" for name in current}
                if members & outputs:
                    raise ValueError(f"Duplicate {map_name} output: {entry}")
                members.update(outputs)
                if not verify_members:
                    continue
                for companion_entry, data in companion_data:
                    comp_info = checked_dds(data)
                    _validate_map_dds(archive, companion_entry, dimensions, comp_info["mips"] + extra_mips,
                                      comp_info["fourcc"], data[128:])
                if low is None:
                    total_mips = high_info["mips"] + extra_mips
                    skip_stock = 0  # badges cover only added levels; stock tail is intact
                    expected_tail = high[128:][_stock_mip_skip_bytes(high_info["width"], high_info["height"], fourcc, skip_stock):]
                    _validate_map_dds(archive, entry, dimensions, total_mips, fourcc, expected_tail)
                else:
                    low_info = checked_dds(low_data)
                    total_mips = 1 + low_info["mips"] + extra_mips
                    skip_stock = 0  # badges cover only added levels; stock tail is intact
                    expected_tail = (high[128:] + low_data[128:])[_stock_mip_skip_bytes(high_info["width"], high_info["height"], fourcc, skip_stock):]
                    _validate_map_dds(archive, entry, dimensions, 1, fourcc, b"")
                    _validate_map_dds(
                        archive, low_entry, (dimensions[0] // 2, dimensions[1] // 2),
                        low_info["mips"] + extra_mips, fourcc, expected_tail,
                    )
            for atlas_entry, saved_atlas in manifest_atlases.items():
                atlas_rec = catalog_atlases.get(atlas_entry)
                if atlas_rec is None:
                    problems.append(f"{atlas_entry}: missing from client")
                    continue
                atlas_raw = read_source(atlas_rec)
                if not isinstance(saved_atlas, dict) or sha256(atlas_raw).hexdigest() != saved_atlas.get("sha256"):
                    problems.append(f"{atlas_entry}: source content or layout changed")
                    continue
                members.add(f"res/{atlas_entry}")
                if verify_members:
                    expected_atlas = scale_atlas_processed(atlas_raw, saved_atlas["factor"])
                    if archive.read(f"res/{atlas_entry}") != expected_atlas:
                        raise ValueError(f"Invalid built texture atlas: {atlas_entry}")
            if problems:
                return False, "; ".join(problems)
            files = archive.infolist()
            if (len(files) != len(members) or set(archive.namelist()) != members
                    or any(item.compress_type != ZIP_STORED for item in files)):
                raise ValueError(f"{map_name} archive members or compression do not match the build")
    except (OSError, ValueError, BadZipFile, KeyError, NotImplementedError) as err:
        return False, f"{map_name} build verification failed: {err}"
    return True, f"Verified {len(manifest['sources'])} {map_name} textures"


def build_map_selection(
    game_dir,
    map_spec: dict,
    assets,
    scale,
    progress_cb,
    cancel_event,
    *,
    output_path,
    mark_badges=False,
    compute_mode="auto",
    e_cores_only=True,
    model=MODEL,
    cpu_workers: int = 0,
):
    map_id = map_spec["map_id"]
    map_name = map_spec["name"]
    hw_compute.pin_current_thread_ecores(e_cores_only)
    normal_scale = map_spec.get("normal_scale", 2)
    if not assets or type(scale) is not int or scale not in (2, 4):
        raise ValueError(f"Select {map_name} textures and a scale of 2× or 4×")
    if type(normal_scale) is not int or normal_scale not in (2, 4):
        raise ValueError("Normal scale must be 2× or 4×")
    for asset in assets:
        blocker = map_albedo_blocker(asset, map_id)
        if blocker:
            raise ValueError(f"{asset['entry']}: {blocker}")
        map_scaled_dimensions(asset["entry"], asset["width"], asset["height"],
                              map_asset_scale(asset["entry"], scale, normal_scale), atlases=asset.get("atlases"))

    # Ensure any selected atlas tile brings all unblocked sibling tiles in its atlas(es).
    asset_map = {a["entry"]: a for a in assets}
    missing_siblings = any(
        sib not in asset_map
        for a in assets
        for atlas in (a.get("atlases") or ())
        for sib in (atlas.get("tiles") or ())
    )
    if missing_siblings:
        catalog = scan_map_albedo(game_dir, map_id)
        expanded = expand_map_atlas_selection(catalog, set(asset_map), map_id)
        assets = [catalog[e] for e in sorted(expanded) if e in catalog]
        asset_map = {a["entry"]: a for a in assets}

    active_atlases: dict[str, dict] = {}
    for a in assets:
        for atlas in a.get("atlases") or ():
            active_atlases.setdefault(atlas["entry"], atlas)
    atlas_factors: dict[str, int] = {}
    for atlas_entry, atlas in active_atlases.items():
        factors = []
        for tile_entry in atlas.get("tiles") or ():
            rec = asset_map.get(tile_entry)
            if rec is None:
                raise ValueError(f"Atlas {atlas_entry} is missing sibling tile {tile_entry}")
            factors.append(map_upscale_factor(tile_entry, rec["width"], rec["height"],
                                              map_asset_scale(tile_entry, scale, normal_scale), atlases=rec.get("atlases")))
        atlas_factors[atlas_entry] = min(factors) if factors else scale

    output = Path(output_path)
    output.parent.mkdir(parents=True, exist_ok=True)
    workers = cpu_workers if cpu_workers > 0 else hw_compute.detect_cpu_topology()["recommended_workers"]
    workers = max(1, min(workers, len(assets)))
    sources = {}
    atlases_manifest = {}

    def entries(work_dir):
        with ExitStack() as stack:
            archives: dict[str, ZipFile] = {}
            pkg_lock = threading.Lock()
            prev_lock = threading.Lock()
            progress_lock = threading.Lock()
            completed = 0

            prev_archive = None
            prev_sources: dict[str, dict] = {}
            if output.is_file():
                try:
                    cand_prev = stack.enter_context(ZipFile(output, "r"))
                    cand_manifest = _map_manifest(cand_prev)
                    if (cand_manifest.get("rules") == MAP_RULES_VERSION
                            and (cand_manifest.get("marked") is True) == bool(mark_badges)
                            and cand_manifest.get("map_id") in (None, map_id)):
                        prev_archive = cand_prev
                        prev_sources = cand_manifest["sources"]
                except (OSError, ValueError, KeyError, BadZipFile):
                    prev_archive = None
                    prev_sources = {}

            def get_archive(pkg_path: str) -> ZipFile:
                archive = archives.get(pkg_path)
                if archive is None:
                    archive = stack.enter_context(ZipFile(pkg_path))
                    archives[pkg_path] = archive
                return archive

            def _try_reuse_previous(asset: dict, eff_scale: int, extra_mips: int) -> Optional[tuple[dict, list]]:
                entry = asset["entry"]
                saved_hashes = prev_sources.get(entry)
                if prev_archive is None or not isinstance(saved_hashes, dict):
                    return None
                try:
                    with pkg_lock:
                        high_bytes = get_archive(asset["package"]).read(entry)
                        low_bytes = b""
                        if asset["split"]:
                            assert asset["low"] is not None
                            low_bytes = get_archive(asset["low"]["package"]).read(asset["low"]["entry"])
                        comp_pairs = [
                            (comp["entry"], get_archive(comp["package"]).read(comp["entry"]))
                            for comp in (asset.get("companions") or ())
                        ]
                except (OSError, KeyError, BadZipFile):
                    return None

                cur_hashes = {entry: sha256(high_bytes).hexdigest()}
                if asset["split"]:
                    cur_hashes[asset["low"]["entry"]] = sha256(low_bytes).hexdigest()
                for comp_entry, comp_bytes in comp_pairs:
                    cur_hashes[comp_entry] = sha256(comp_bytes).hexdigest()
                if cur_hashes != saved_hashes:
                    return None

                try:
                    high_info = checked_dds(high_bytes)
                    exp_w = high_info["width"] * eff_scale
                    exp_h = high_info["height"] * eff_scale
                    fmt = high_info["fourcc"]
                    reused: list[tuple[str, bytes]] = []
                    with prev_lock:
                        if asset["split"]:
                            low_info = checked_dds(low_bytes)
                            high_built = prev_archive.read(f"res/{entry}")
                            low_built = prev_archive.read(f"res/{asset['low']['entry']}")
                            hb_info = checked_dds(high_built)
                            lb_info = checked_dds(low_built)
                            exp_tail = high_bytes[128:] + low_bytes[128:]
                            if ((hb_info["width"], hb_info["height"], hb_info["mips"], hb_info["fourcc"]) != (exp_w, exp_h, 1, fmt)
                                    or (lb_info["width"], lb_info["height"], lb_info["mips"], lb_info["fourcc"]) != (exp_w // 2, exp_h // 2, low_info["mips"] + extra_mips, fmt)
                                    or not low_built[128:].endswith(exp_tail)):
                                return None
                            reused.append((f"res/{entry}", high_built))
                            reused.append((f"res/{asset['low']['entry']}", low_built))
                        else:
                            built = prev_archive.read(f"res/{entry}")
                            b_info = checked_dds(built)
                            if ((b_info["width"], b_info["height"], b_info["mips"], b_info["fourcc"]) != (exp_w, exp_h, high_info["mips"] + extra_mips, fmt)
                                    or not built[128:].endswith(high_bytes[128:])):
                                return None
                            reused.append((f"res/{entry}", built))
                        for comp_entry, comp_bytes in comp_pairs:
                            comp_info = checked_dds(comp_bytes)
                            c_built = prev_archive.read(f"res/{comp_entry}")
                            cb_info = checked_dds(c_built)
                            if ((cb_info["width"], cb_info["height"], cb_info["mips"], cb_info["fourcc"]) != (exp_w, exp_h, comp_info["mips"] + extra_mips, comp_info["fourcc"])
                                    or not c_built[128:].endswith(comp_bytes[128:])):
                                return None
                            reused.append((f"res/{comp_entry}", c_built))
                    return cur_hashes, reused
                except (OSError, ValueError, KeyError, BadZipFile):
                    return None

            def _process_asset(index: int, asset: dict):
                nonlocal completed
                hw_compute.pin_current_thread_ecores(e_cores_only)
                _check_cancel(cancel_event)
                package, entry = asset["package"], asset["entry"]
                eff_scale = map_upscale_factor(entry, asset["width"], asset["height"],
                                               map_asset_scale(entry, scale, normal_scale), atlases=asset.get("atlases"))
                for a in asset.get("atlases") or ():
                    eff_scale = min(eff_scale, atlas_factors[a["entry"]])
                extra_mips = eff_scale.bit_length() - 1
                reused = _try_reuse_previous(asset, eff_scale, extra_mips)
                if reused is not None:
                    source_hashes, output_items = reused
                    width, height = asset["width"] * eff_scale, asset["height"] * eff_scale
                    print(f"[REUSE] {entry}", flush=True)
                    if progress_cb:
                        with progress_lock:
                            completed += 1
                            progress_cb({"phase": map_spec["key"], "current": completed, "total": len(assets),
                                         "message": f"{Path(entry).stem} ({width}×{height})"})
                    return entry, source_hashes, output_items
                source_hashes = {}
                with pkg_lock:
                    get_archive(package)
                vanilla_low = b""
                low = asset["low"] if asset["split"] else None
                low_info = None
                max_total_mips = None
                if asset["split"]:
                    assert low is not None
                    with pkg_lock:
                        vanilla_low = get_archive(low["package"]).read(low["entry"])
                    source_hashes[low["entry"]] = sha256(vanilla_low).hexdigest()
                    low_info = checked_dds(vanilla_low)
                    max_total_mips = extra_mips + 1 + low_info["mips"]
                tag = f"{map_spec['key']}_{index}"
                if is_map_normal(entry):
                    original, info, upscaled, top = upscaled_companion(
                        archives, package, entry, "nm", game_dir, work_dir, tag, compute_mode, normal_scale,
                        e_cores_only=e_cores_only, cancel_event=cancel_event, pkg_lock=pkg_lock,
                        eff_scale_override=eff_scale,
                    )
                else:
                    original, info, upscaled, top = upscaled_top(
                        archives, package, entry, game_dir, work_dir, tag,
                        False, compute_mode, scale, mark_badges=mark_badges,
                        e_cores_only=e_cores_only, model=model, cancel_event=cancel_event,
                        max_total_mips=max_total_mips, pkg_lock=pkg_lock,
                        eff_scale_override=eff_scale,
                    )
                source_hashes[entry] = sha256(original).hexdigest()
                count = top["mips"]
                width, height, fmt = top["width"], top["height"], info["fourcc"]
                skip_stock = max(0, count - extra_mips)
                skip_bytes = _stock_mip_skip_bytes(info["width"], info["height"], fmt, skip_stock)
                output_items = []
                if asset["split"]:
                    assert low is not None and low_info is not None
                    if (info["mips"] != 1 or fmt != low_info["fourcc"]
                            or (info["width"], info["height"]) != (2 * low_info["width"], 2 * low_info["height"])):
                        raise ValueError(f"Source mip layout changed for {entry}")
                    all_payload = upscaled[128:] + (original[128:] + vanilla_low[128:])[skip_bytes:]
                    mip0_size = calc_dxt_mip_size(width, height, fmt)
                    high_data = build_dds_header(width, height, 1, fmt, is_hd=True) + all_payload[:mip0_size]
                    low_data = build_dds_header(width // 2, height // 2, low_info["mips"] + extra_mips, fmt) + all_payload[mip0_size:]
                    checked_dds(high_data)
                    checked_dds(low_data)
                    output_items.append((f"res/{entry}", high_data))
                    output_items.append((f"res/{low['entry']}", low_data))
                else:
                    data = (build_dds_header(width, height, info["mips"] + extra_mips, fmt)
                            + upscaled[128:] + original[128:][skip_bytes:])
                    checked_dds(data)
                    output_items.append((f"res/{entry}", data))
                for companion in asset.get("companions") or ():
                    comp_entry = companion["entry"]
                    with pkg_lock:
                        get_archive(companion["package"])
                    comp_source, comp_info, comp_top, comp_result = upscaled_companion(
                        archives, companion["package"], comp_entry, companion["kind"], game_dir, work_dir,
                        f"{map_spec['key']}_{index}_{companion['kind']}", compute_mode, scale,
                        e_cores_only=e_cores_only, cancel_event=cancel_event, pkg_lock=pkg_lock,
                    )
                    if (comp_info["width"], comp_info["height"], comp_info["mips"], comp_info["fourcc"]) != (
                            info["width"], info["height"], info["mips"], info["fourcc"]):
                        raise ValueError(f"Decal companion {comp_entry} no longer matches {entry}")
                    source_hashes[comp_entry] = sha256(comp_source).hexdigest()
                    comp_data = (build_dds_header(width, height, comp_info["mips"] + extra_mips, comp_info["fourcc"])
                                 + comp_top[128:] + comp_source[128:])
                    checked_dds(comp_data)
                    output_items.append((f"res/{comp_entry}", comp_data))
                if progress_cb:
                    with progress_lock:
                        completed += 1
                        progress_cb({"phase": map_spec["key"], "current": completed, "total": len(assets),
                                     "message": f"{Path(entry).stem} ({width}×{height})"})
                return entry, source_hashes, output_items

            asset_iter = enumerate(assets, 1)
            in_flight = deque()
            with ThreadPoolExecutor(max_workers=workers) as executor:
                try:
                    for _ in range(workers):
                        nxt = next(asset_iter, None)
                        if nxt is None:
                            break
                        idx, asset = nxt
                        in_flight.append((idx, asset, executor.submit(_process_asset, idx, asset)))

                    while in_flight:
                        _check_cancel(cancel_event)
                        _idx, _asset, future = in_flight.popleft()
                        entry_key, entry_hashes, output_items = future.result()
                        sources[entry_key] = entry_hashes
                        for item_pair in output_items:
                            yield item_pair
                        nxt = next(asset_iter, None)
                        if nxt is not None:
                            next_idx, next_asset = nxt
                            in_flight.append((next_idx, next_asset, executor.submit(_process_asset, next_idx, next_asset)))
                except BaseException:
                    for _, _, pending in in_flight:
                        pending.cancel()
                    raise
            for atlas_entry in sorted(active_atlases):
                atlas = active_atlases[atlas_entry]
                with pkg_lock:
                    atlas_raw = get_archive(atlas["package"]).read(atlas_entry)
                factor = atlas_factors[atlas_entry]
                atlases_manifest[atlas_entry] = {"sha256": sha256(atlas_raw).hexdigest(), "factor": factor}
                yield f"res/{atlas_entry}", scale_atlas_processed(atlas_raw, factor)
        yield "meta.xml", _map_metadata(map_spec, scale, sources, mark_badges, atlases=atlases_manifest)

    with TemporaryDirectory(dir=output.parent) as work:
        staged = Path(work) / map_spec["wotmod"]
        write_wotmod_stored(str(staged), entries(work))
        valid, detail = validate_map_build(game_dir, map_spec, staged)
        if not valid:
            raise ValueError(detail)
        _check_cancel(cancel_event)
        os.replace(staged, output)
    print(f"[OK] Wrote {output}", flush=True)
