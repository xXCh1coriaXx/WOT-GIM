"""Build and validate the shared attachment texture WOTMOD."""

from __future__ import annotations

import json
import os
import threading
import xml.etree.ElementTree as ET
from collections import OrderedDict
from contextlib import ExitStack
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING
from zipfile import BadZipFile, ZIP_STORED, ZipFile

if TYPE_CHECKING:
    from PIL import Image

from textures.scripts.build_mod import (
    DEFAULT_CACHE_DIR, DEFAULT_TEXCONV, BuildCancelled, _check_cancel,
    _decode_dds_as_rgba, _normalize_dxt5nm,
    _texconv_encode, _upscale_rgb,
)
from textures.scripts.dds_pipeline import check_package_size, _resize_dxt5nm, TextureProgress
from textures.scripts.tank_packer import _load_cache_png, _save_cache_png, _tank_model_identity
from textures.scripts.wot_common import ATTACHMENT_WOTMOD, build_dds_header, calc_dxt_mip_size, parse_dds_header, write_wotmod_stored
from textures.scripts.wot_lock import BUILD_WORK_DIR_PREFIX
from textures.scripts.wot_discovery import DEFAULT_AM_MODEL as MODEL, DEFAULT_ANM_MODEL as NORMAL_MODEL, effective_upscale_factor

DEFAULT_ATTACHMENT_CACHE_DIR = os.path.join(DEFAULT_CACHE_DIR, "attachments")

_PREFIX = "WOT G.I.M attachment build\n"


def _is_normal(entry: str) -> bool:
    stem = entry.casefold().removesuffix(".dds").removesuffix("_hd")
    return stem.endswith(("_nm", "_anm"))


_CACHE_LOCKS_GUARD = threading.Lock()
_CACHE_LOCKS_MAX = 256
_CACHE_LOCKS: "OrderedDict[str, threading.Lock]" = OrderedDict()


def _cache_lock_for(path: Path) -> threading.Lock:
    """Per-cache-file lock so concurrent builds share one AI upscale."""
    key = os.path.normcase(os.path.abspath(str(path)))
    with _CACHE_LOCKS_GUARD:
        lock = _CACHE_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _CACHE_LOCKS[key] = lock
        _CACHE_LOCKS.move_to_end(key)
        if len(_CACHE_LOCKS) > _CACHE_LOCKS_MAX:
            for old_key in list(_CACHE_LOCKS):
                if old_key != key and not _CACHE_LOCKS[old_key].locked():
                    del _CACHE_LOCKS[old_key]
                    if len(_CACHE_LOCKS) <= _CACHE_LOCKS_MAX:
                        break
        return lock


def checked_dds(data: bytes) -> dict:
    info = parse_dds_header(data)
    if info["fourcc"] not in {"DXT1", "DXT5"} or info["expected_size"] != len(data):
        raise ValueError(f"Unsupported or invalid DDS layout: {info}")
    return info


def _cached_png(cache_dir, stem, src_hash, model, info, scale):
    """Return (exact cache path, existing candidates); a 4x PNG also serves a 2x target."""
    size = (info["width"] * scale, info["height"] * scale)
    model = _tank_model_identity(model)
    path = Path(cache_dir) / f"{stem}_{src_hash}_{model}_{size[0]}x{size[1]}.png"
    candidates = [path]
    w4, h4 = info["width"] * 4, info["height"] * 4
    if scale == 2 and max(w4, h4) <= 4096:
        candidates.append(Path(cache_dir) / f"{stem}_{src_hash}_{model}_{w4}x{h4}.png")
    return path, [c for c in candidates if c.is_file()]


def _save_png(image: Image.Image, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    _save_cache_png(image, str(path))


def _read_candidate(candidate, exact, size, mode):
    expected = size if candidate == exact else tuple(dim * 2 for dim in size)
    return _load_cache_png(candidate, expected, mode)


def upscaled_top(packages, package, entry, work, tag, wrap, compute_mode="auto", scale=2, *, upscale_mode="ai",
                 e_cores_only=True, model=MODEL, cache_dir=None, cancel_event: threading.Event | None = None,
                 eff_scale_override: int | None = None, gpu_id: int = 0):
    """Upscale an albedo texture; returns (source, info, encoded top mips, encoded info)."""
    from PIL import Image

    _check_cancel(cancel_event)
    source = packages[package].read(entry)
    info = checked_dds(source)
    eff_scale = eff_scale_override or effective_upscale_factor(info["width"], info["height"], scale)
    size = (info["width"] * eff_scale, info["height"] * eff_scale)
    extra_mips = eff_scale.bit_length() - 1
    fourcc = info["fourcc"]
    resolved_model = "fast" if upscale_mode == "fast" else model
    digest = sha256(source).hexdigest()[:12]
    cdir = cache_dir or DEFAULT_ATTACHMENT_CACHE_DIR
    stem = Path(entry).stem
    cache_path, _ = _cached_png(cdir, stem, digest, resolved_model, info, eff_scale)
    target = rgba = None
    cache_hit = False
    with _cache_lock_for(cache_path):
        _, candidates = _cached_png(cdir, stem, digest, resolved_model, info, eff_scale)
        for cand in candidates:
            try:
                rgb = _read_candidate(cand, cache_path, size, "RGB")
                target = rgb if rgb.size == size else rgb.resize(size, Image.Resampling.LANCZOS)
                cache_hit = True
                print(f"[CACHE HIT] {cand.name}", flush=True)
                break
            except OSError:
                target = None
        if target is None:
            rgba = _decode_dds_as_rgba(source, DEFAULT_TEXCONV, work, tag, e_cores_only=e_cores_only)
            try:
                rgb = _upscale_rgb(rgba.convert("RGB"), resolved_model, compute_mode=compute_mode,
                                   scale=eff_scale, gpu_id=gpu_id, wrap=wrap, e_cores_only=e_cores_only,
                                   cancel_event=cancel_event)
            except InterruptedError as exc:
                raise BuildCancelled(str(exc)) from exc
            target = rgb if rgb.size == size else rgb.resize(size, Image.Resampling.LANCZOS)
            _save_png(target, cache_path)
    if fourcc == "DXT5":
        if rgba is None:
            rgba = _decode_dds_as_rgba(source, DEFAULT_TEXCONV, work, tag, e_cores_only=e_cores_only)
        target.putalpha(rgba.getchannel("A").resize(size, Image.Resampling.LANCZOS))
    encoded = _texconv_encode(target, fourcc, str(extra_mips), DEFAULT_TEXCONV, work, tag,
                              wrap=wrap, e_cores_only=e_cores_only, include_header=True, gpu_id=gpu_id)
    result = checked_dds(encoded)
    result["cache_hit"] = cache_hit
    if (result["width"], result["height"], result["mips"], result["fourcc"]) != (*size, extra_mips, fourcc):
        raise ValueError(f"Unexpected encoded top mip for {entry}: {result}")
    print(f"{entry}: {info['width']}x{info['height']} -> {size[0]}x{size[1]} {fourcc}", flush=True)
    return source, info, encoded, result


def _upscale_dxt5nm(src: Image.Image, size, model, compute_mode, e_cores_only, cancel_event,
                    gpu_id: int = 0) -> Image.Image:
    """AI-upscale a WoT DXT5nm normal (X in alpha, Y in green, red mask) the way tank ANMs are."""
    from textures.scripts.dds_pipeline import _ai_normal

    try:
        return _ai_normal(src, size, lambda image: _upscale_rgb(
            image, model, gpu_id=gpu_id, compute_mode=compute_mode,
            e_cores_only=e_cores_only, cancel_event=cancel_event))
    except InterruptedError as exc:
        raise BuildCancelled(str(exc)) from exc


def _with_source_blue(target: Image.Image, source: Image.Image) -> Image.Image:
    """Put the source's blue channel back into an upscaled DXT5nm normal (the AI pass zeroes it)."""
    from PIL import Image

    blue = source.convert("RGBA").getchannel("B")
    lo, hi = blue.getextrema()
    blue = Image.new("L", target.size, lo) if lo == hi else blue.resize(target.size, Image.Resampling.LANCZOS)
    r, g, _b, a = target.convert("RGBA").split()
    return Image.merge("RGBA", (r, g, blue, a))


def upscaled_companion(packages, package, entry, work, tag, compute_mode="auto", scale=2, *, upscale_mode="ai",
                       e_cores_only=True, cache_dir=None, cancel_event: threading.Event | None = None,
                       eff_scale_override: int | None = None, gpu_id: int = 0):
    """Upscale a DXT5nm normal with the tank ANM model (Lanczos when it is not installed)."""
    _check_cancel(cancel_event)
    source = packages[package].read(entry)
    info = checked_dds(source)
    eff_scale = eff_scale_override or effective_upscale_factor(info["width"], info["height"], scale)
    size = (info["width"] * eff_scale, info["height"] * eff_scale)
    extra_mips = eff_scale.bit_length() - 1
    model = NORMAL_MODEL if upscale_mode == "ai" else "lanczos"
    digest = sha256(source).hexdigest()[:12]
    cdir = cache_dir or DEFAULT_ATTACHMENT_CACHE_DIR
    stem = Path(entry).stem
    cache_path, _ = _cached_png(cdir, stem, digest, model, info, eff_scale)
    target = None
    rgba = None
    cache_hit = False
    with _cache_lock_for(cache_path):
        _, candidates = _cached_png(cdir, stem, digest, model, info, eff_scale)
        for cand in candidates:
            try:
                target = _read_candidate(cand, cache_path, size, "RGBA")
                if target.size != size:
                    target = _resize_dxt5nm(target, size)
                cache_hit = True
                print(f"[CACHE HIT] {cand.name}", flush=True)
                break
            except OSError:
                target = None
        if target is None:
            rgba = _decode_dds_as_rgba(source, DEFAULT_TEXCONV, work, tag, e_cores_only=e_cores_only)
            if model == "lanczos":
                from textures.scripts.fast_upscaler import upscale_dxt5nm_fast

                target = upscale_dxt5nm_fast(rgba, size)
            else:
                target = _upscale_dxt5nm(rgba, size, model, compute_mode, e_cores_only, cancel_event,
                                         gpu_id=gpu_id)
            target = _normalize_dxt5nm(target)
            _save_png(target, cache_path)
    keep_blue = Path(entry).stem.lower().removesuffix("_hd").endswith("_nm")
    if keep_blue and rgba is None:
        rgba = _decode_dds_as_rgba(source, DEFAULT_TEXCONV, work, tag, e_cores_only=e_cores_only)
    fourcc = info["fourcc"]
    parts = [build_dds_header(*size, extra_mips, fourcc)]
    for level in range(extra_mips):
        _check_cancel(cancel_event)
        dims = tuple(max(1, dim >> level) for dim in size)
        image = _resize_dxt5nm(target, dims) if level else target
        if keep_blue:
            image = _with_source_blue(image, rgba)
        parts.append(_texconv_encode(image, fourcc, "1", DEFAULT_TEXCONV, work, f"{tag}_m{level}",
                                     wrap=False, e_cores_only=e_cores_only, gpu_id=gpu_id, uniform=True))
    encoded = b"".join(parts)
    result = checked_dds(encoded)
    result["cache_hit"] = cache_hit
    if (result["width"], result["height"], result["mips"], result["fourcc"]) != (*size, extra_mips, fourcc):
        raise ValueError(f"Unexpected encoded top mip for {entry}: {result}")
    print(f"{entry}: {info['width']}x{info['height']} -> {size[0]}x{size[1]} {fourcc} ({model})", flush=True)
    return source, info, encoded, result


def _dds_header(archive, member):
    info = archive.getinfo(member)
    with archive.open(info) as source:
        dds = parse_dds_header(source.read(128))
    if dds["fourcc"] not in {"DXT1", "DXT5"} or dds["expected_size"] != info.file_size:
        raise ValueError(f"Unsupported or invalid DDS layout: {member}")
    return info, dds


_PKG_DDS_LOCK = threading.Lock()
_PKG_DDS_HEADER_CACHE_MAX = 512
_PKG_DDS_HEADER_CACHE: "OrderedDict[tuple[str, int, int, str], tuple[int, int, dict]]" = OrderedDict()


def _cached_dds_header(package: str, member: str, archive_map: dict, stack: ExitStack):
    st = os.stat(package)
    key = (package, st.st_mtime_ns, st.st_size, member)
    with _PKG_DDS_LOCK:
        cached = _PKG_DDS_HEADER_CACHE.get(key)
        if cached is not None:
            _PKG_DDS_HEADER_CACHE.move_to_end(key)
            return cached
    archive = archive_map.get(package)
    if archive is None:
        archive = stack.enter_context(ZipFile(package))
        archive_map[package] = archive
    info, dds = _dds_header(archive, member)
    val = (info.CRC, info.file_size, dds)
    with _PKG_DDS_LOCK:
        _PKG_DDS_HEADER_CACHE[key] = val
        _PKG_DDS_HEADER_CACHE.move_to_end(key)
        while len(_PKG_DDS_HEADER_CACHE) > _PKG_DDS_HEADER_CACHE_MAX:
            _PKG_DDS_HEADER_CACHE.popitem(last=False)
    return val


def _assets_and_recipe(assets, scale, model, *, upscale_mode="ai", verify_members=True):
    if type(scale) is not int or scale not in (2, 4):
        raise ValueError("Attachment scale must be 2× or 4×")
    records = {}
    for asset in assets:
        entry = asset["entry"]
        if (not entry or entry.startswith("/") or "\\" in entry
                or any(part in ("", ".", "..") for part in entry.split("/"))):
            raise ValueError(f"Invalid attachment texture entry: {entry}")
        if asset.get("companions") or asset.get("atlases"):
            raise ValueError(f"Unsupported attachment companions or atlas: {entry}")
        old = records.get(entry)
        if old is not None and old != asset:
            raise ValueError(f"Conflicting attachment sources: {entry}")
        records[entry] = asset
    if not records:
        raise ValueError("Select attachment textures to build")
    recipe = {"version": 2, "scale": scale, "upscale_mode": upscale_mode, "model": _tank_model_identity("fast" if upscale_mode == "fast" else model),
              "normal_model": _tank_model_identity(NORMAL_MODEL if upscale_mode == "ai" else "lanczos"), "sources": {}}
    members = set()
    with ExitStack() as stack:
        packages = {}
        def source(record):
            package = os.path.normcase(os.path.abspath(os.fspath(record["package"])))
            member = record["entry"]
            if not verify_members:
                crc, file_size, dds = _cached_dds_header(package, member, packages, stack)
            else:
                archive = packages.get(package)
                if archive is None:
                    archive = stack.enter_context(ZipFile(package))
                    packages[package] = archive
                info, dds = _dds_header(archive, member)
                checked_dds(archive.read(info))
                crc, file_size = info.CRC, info.file_size
            if member in members:
                raise ValueError(f"Duplicate attachment output: {member}")
            members.add(member)
            return {"package": package, "entry": member, "crc": crc,
                    "size": file_size, "width": dds["width"], "height": dds["height"],
                    "mips": dds["mips"], "fourcc": dds["fourcc"]}
        for entry, asset in sorted(records.items()):
            high = source(asset)
            if _is_normal(entry) and high["fourcc"] != "DXT5":
                raise ValueError(f"Normal texture requires DXT5: {entry}")
            if (high["width"], high["height"]) != (asset["width"], asset["height"]):
                raise ValueError(f"Source dimensions changed: {entry}")
            factor = effective_upscale_factor(high["width"], high["height"], scale)
            low = asset.get("low")
            if bool(asset.get("split")) != bool(low):
                raise ValueError(f"Invalid split source: {entry}")
            low_info = source(low) if low else None
            if low_info and (high["mips"] != 1 or high["fourcc"] != low_info["fourcc"] or
                    (high["width"], high["height"]) != (2 * low_info["width"], 2 * low_info["height"])):
                raise ValueError(f"Invalid split mip chain: {entry}")
            recipe["sources"][entry] = {"high": high, "low": low_info, "factor": factor}
    return records, recipe


def _metadata(recipe):
    root = ET.Element("root")
    for key, value in (("id", "wotgim_attachments"), ("version", "1.1.0"),
                       ("name", "WOT G.I.M attachment textures"),
                       ("description", f"Upscaled attachment textures [upscale:{recipe['upscale_mode']}]")):
        ET.SubElement(root, key).text = value
    root.append(ET.Comment(_PREFIX + json.dumps(recipe, sort_keys=True, separators=(",", ":")).replace("--", r"\u002d\u002d")))
    return ET.tostring(root, encoding="utf-8") + b"\n"


def is_attachment_archive(path):
    """Recognize our archive even when its source recipe is no longer current."""
    try:
        with ZipFile(path) as archive:
            parser = ET.XMLParser(target=ET.TreeBuilder(insert_comments=True))
            root = ET.fromstring(archive.read("meta.xml"), parser=parser)
            return (root.findtext("id") == "wotgim_attachments" and
                    any(child.tag is ET.Comment and (child.text or "").startswith(_PREFIX)
                        for child in root))
    except Exception:  # Any mod can be here: passwords, damaged data and odd XML encodings all raise differently.
        return False


def attachment_archive_matches(path, assets, *, scale=2, model=MODEL, upscale_mode="ai", verify_members=True):
    """Check recipe and headers; deep validation also checks full preserved mip tails."""
    try:
        _, recipe = _assets_and_recipe(assets, scale, model, upscale_mode=upscale_mode, verify_members=verify_members)
        with ZipFile(path) as archive, ExitStack() as stack:
            if archive.comment:
                raise ValueError("Unexpected ZIP comment")
            parser = ET.XMLParser(target=ET.TreeBuilder(insert_comments=True))
            root = ET.fromstring(archive.read("meta.xml"), parser=parser)
            comments = [child.text[len(_PREFIX):] for child in root
                        if child.tag is ET.Comment and (child.text or "").startswith(_PREFIX)]
            if root.findtext("id") != "wotgim_attachments" or len(comments) != 1 or json.loads(comments[0]) != recipe:
                raise ValueError("Attachment source recipe changed")
            expected = {"meta.xml"}
            packages = {}
            def read_source(info):
                package = info["package"]
                if package not in packages:
                    packages[package] = stack.enter_context(ZipFile(package))
                return packages[package].read(info["entry"])
            def validate(entry, dimensions, mips, fourcc, tail):
                name = "res/" + entry
                _, dds = _dds_header(archive, name)
                data = archive.read(name) if verify_members else None
                if ((dds["width"], dds["height"], dds["mips"], dds["fourcc"]) != (*dimensions, mips, fourcc)
                        or (verify_members and not data[128:].endswith(tail))):
                    raise ValueError(f"Invalid attachment texture: {entry}")
                expected.add("res/" + entry)
            for entry, item in recipe["sources"].items():
                high, low, factor = item["high"], item["low"], item["factor"]
                dims = (high["width"] * factor, high["height"] * factor)
                extra = factor.bit_length() - 1
                vanilla = read_source(high)[128:] if verify_members else b""
                if low:
                    if verify_members:
                        vanilla += read_source(low)[128:]
                    validate(entry, dims, 1, high["fourcc"], b"")
                    validate(low["entry"], (dims[0] // 2, dims[1] // 2), low["mips"] + extra,
                             high["fourcc"], vanilla)
                else:
                    validate(entry, dims, high["mips"] + extra, high["fourcc"], vanilla)
            infos = archive.infolist()
            if (len(infos) != len(expected) or set(archive.namelist()) != expected
                    or any(info.compress_type != ZIP_STORED for info in infos)):
                raise ValueError("Unexpected attachment archive members or compression")
    except (OSError, ValueError, KeyError, TypeError, ET.ParseError, BadZipFile, NotImplementedError) as err:
        return False, f"Attachment verification failed: {err}"
    return True, f"Verified {len(recipe['sources'])} attachment textures"


def build_attachment_wotmod(game_dir, out_dir, assets, *, upscale_mode="ai", compute_mode="auto", e_cores_only=True,
                            progress_cb=None, cancel_event=None, scale=2, model=MODEL, cache_dir=None, gpu_id: int = 0):
    """Build one shared archive and atomically replace it only after validation."""
    records, recipe = _assets_and_recipe(assets, scale, model, upscale_mode=upscale_mode)
    output = Path(out_dir) / ATTACHMENT_WOTMOD
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists() and not is_attachment_archive(output):
        raise ValueError(f"Refusing to overwrite an unrecognized archive: {output}")
    def entries(work):
        stats = TextureProgress(len(records))
        with ExitStack() as stack:
            packages = {}
            def package(path):
                if path not in packages:
                    packages[path] = stack.enter_context(ZipFile(path))
                return packages[path]
            for index, (entry, asset) in enumerate(sorted(records.items()), 1):
                _check_cancel(cancel_event)
                package(asset["package"])
                item = recipe["sources"][entry]
                factor = item["factor"]
                low = asset.get("low")
                low_data = package(low["package"]).read(low["entry"]) if low else b""
                tag = f"attachment_{index}"
                if _is_normal(entry):
                    original, info, top_data, top = upscaled_companion(
                        packages, asset["package"], entry, work, tag, compute_mode, scale,
                        e_cores_only=e_cores_only, cancel_event=cancel_event, eff_scale_override=factor,
                        cache_dir=cache_dir, gpu_id=gpu_id, upscale_mode=upscale_mode)
                else:
                    original, info, top_data, top = upscaled_top(
                        packages, asset["package"], entry, work, tag, False, compute_mode, scale,
                        e_cores_only=e_cores_only, cancel_event=cancel_event, model=model, eff_scale_override=factor,
                        cache_dir=cache_dir, gpu_id=gpu_id, upscale_mode=upscale_mode)
                extra = factor.bit_length() - 1
                width, height, fourcc = top["width"], top["height"], info["fourcc"]
                payload = top_data[128:] + original[128:] + low_data[128:]
                if low:
                    size = calc_dxt_mip_size(width, height, fourcc)
                    high_data = build_dds_header(width, height, 1, fourcc, is_hd=True) + payload[:size]
                    lower_data = build_dds_header(width // 2, height // 2, item["low"]["mips"] + extra, fourcc) + payload[size:]
                    checked_dds(high_data)
                    checked_dds(lower_data)
                    yield "res/" + entry, high_data
                    yield "res/" + low["entry"], lower_data
                else:
                    data = build_dds_header(width, height, info["mips"] + extra, fourcc) + payload
                    checked_dds(data)
                    yield "res/" + entry, data
                if progress_cb:
                    progress_cb({"phase": "attachments", "current": index, "total": len(records), **stats.completed(index, Path(entry).stem, top.get("cache_hit", False))})
            yield "meta.xml", _metadata(recipe)
    with TemporaryDirectory(prefix=BUILD_WORK_DIR_PREFIX, dir=output.parent) as work:
        staged = Path(work) / ATTACHMENT_WOTMOD
        write_wotmod_stored(str(staged), entries(work))
        check_package_size(staged)
        valid, detail = attachment_archive_matches(staged, records.values(), scale=scale, model=model, upscale_mode=upscale_mode)
        if not valid:
            raise ValueError(detail)
        _check_cancel(cancel_event)
        if output.exists() and not is_attachment_archive(output):
            raise ValueError(f"Refusing to overwrite an unrecognized archive: {output}")
        os.replace(staged, output)
    return output
