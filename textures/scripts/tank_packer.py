from __future__ import annotations

import os

import math
import json
import hashlib
import shutil
import tempfile
import threading
import time
from collections import deque
from functools import lru_cache
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Collection, Any

if TYPE_CHECKING:
    from PIL import Image

from textures.scripts.hw_compute import (
    pin_current_thread_ecores,
)
from textures.scripts.wot_common import (
    TANK_SPECS,
    calc_dxt_mip_size,
    build_dds_header,
    parse_dds_header,
    write_wotmod_stored,
    normalize_tank_wotmod,
    tank_meta_id,
)
from textures.scripts.wot_discovery import (
    DEFAULT_AM_MODEL,
    DEFAULT_ANM_MODEL,
    DEFAULT_MASK_MODEL,
)





from textures.scripts.dds_pipeline import (
    dds_payload_offset,
    DX10_BC7_HEADER,
    _check_cancel,
    _emit_progress,
    DEFAULT_GAME_DIR,
    DEFAULT_OUT_DIR,
    DEFAULT_SRC_TEXTURES_DIR,
    DEFAULT_TEXCONV,
    DEFAULT_CACHE_DIR,
    BADGE_RULES_TAG,
    stamp_mip_badges,
    _normalize_dxt5nm,
    _resize_dxt5nm,
    _resize_rgba_unpremultiplied,
    _extract_pkg_dds_as_rgba,
    _find_custom_override,
    _texconv_encode,
    _resolve_worker_count,
    plan_vanilla_sd_reuse,
    _read_vanilla_sd,
    replace_owned_package,
)
from textures.scripts import dml_upscaler
from textures.scripts.wot_lock import BUILD_WORK_DIR_PREFIX
from textures.scripts.dml_upscaler import tile_progress
from textures.scripts.upscale_runner import _upscale_rgb


@lru_cache(maxsize=2048)
def _tank_source_digest(pkg_path: str, stamp: tuple, member: str, crc: int, size: int):
    import zipfile
    with zipfile.ZipFile(pkg_path) as archive:
        return hashlib.sha256(archive.read(member)).hexdigest()


@lru_cache(maxsize=256)
def _model_file_sha256(path: str, size: int, mtime_ns: int) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def texture_model(kind, upscale_mode, am_model=DEFAULT_AM_MODEL, anm_model=DEFAULT_ANM_MODEL):
    if kind in ("AM", "CAMO_RGB"):
        return "fast" if upscale_mode == "fast" else am_model
    if upscale_mode != "ai":
        return "lanczos"
    return anm_model if kind == "ANM" else DEFAULT_MASK_MODEL


def _tank_model_identity(model: str) -> str:
    if model in ("fast", "lanczos"):
        return model
    path = dml_upscaler.model_path(model)
    try:
        stat = os.stat(path)
        digest = _model_file_sha256(path, stat.st_size, stat.st_mtime_ns)[:16]
    except FileNotFoundError:
        digest = "missing"
    return f"{model}~onnx-{digest}"


def tank_cache_path(game_dir: str, nation: str, vehicle_dir: str, rel_base_no_ext: str,
                    pkg_name: str, model: str, target_w: int, target_h: int,
                    cache_dir: str = DEFAULT_CACHE_DIR) -> str:
    pkg_path = os.path.abspath(os.path.join(game_dir, "res", "packages", pkg_name))
    st = os.stat(pkg_path)
    names = (f"vehicles/{nation}/{vehicle_dir}/{rel_base_no_ext}_hd.dds",
             f"vehicles/{nation}/{vehicle_dir}/{rel_base_no_ext}.dds")
    index = _package_index(pkg_path, st)  # cached: callers ask ~16x per texture
    member = next((name for name in names if name in index), None)
    if member is None:
        raise FileNotFoundError(f"None of {names} found in {pkg_path}")
    crc, size = index[member]
    digest = _tank_source_digest(pkg_path, (st.st_size, st.st_mtime_ns, st.st_ctime_ns), member, crc, size)
    identity = hashlib.sha256(member.casefold().encode("utf-8")).hexdigest()[:16]
    model_id = _tank_model_identity(model)
    return os.path.join(cache_dir, f"{identity}_{digest[:20]}_{model_id}_{target_w}x{target_h}.png")


def legacy_cache_paths(path):
    """Match only the same source, model and size. Never adopt another ONNX revision."""
    target = Path(path)
    prefix, sep, tail = target.name.rpartition("~onnx-")
    if sep and "_" in tail and target.parent.is_dir():
        suffix = "_" + tail.split("_", 1)[1]
        from glob import escape

        for candidate in sorted(target.parent.glob(escape(prefix) + "~*" + suffix)):
            token = candidate.name[len(prefix) + 1:-len(suffix)]
            if token and not token.startswith("onnx-") and "_" not in token and candidate.is_file():
                yield candidate


def migrate_legacy_tank_cache(path: str) -> bool:
    if os.path.isfile(path):
        return True
    for old in legacy_cache_paths(path):
        try:
            os.link(old, path)
        except OSError:
            if not os.path.isfile(path):
                try:
                    with tempfile.TemporaryDirectory(dir=old.parent) as stage:
                        copied = Path(stage) / "legacy.png"
                        shutil.copyfile(old, copied)
                        # Windows rename fails if a concurrent build already published the PNG.
                        os.rename(copied, path)
                except OSError:
                    return os.path.isfile(path)
        return True
    return False


def tank_cache_model(model: str, tex_type: str, fourcc: str) -> str:
    """BC7 normal maps keep their blue channel, so they need their own cache entry."""
    return f"{model}+bc7" if fourcc == "DX10" and tex_type == "ANM" else model


def find_tank_cache_path(game_dir: str, nation: str, vehicle_dir: str, rel_base_no_ext: str,
                         pkg_name: str, model: str, target_w: int, target_h: int,
                         *, cached_names: Collection[str], cache_dir: str = DEFAULT_CACHE_DIR) -> str | None:
    prefix = f"vehicles/{nation}/{vehicle_dir}/{rel_base_no_ext}"
    identities = {hashlib.sha256((prefix + ext).casefold().encode("utf-8")).hexdigest()[:16]
                  for ext in ("_hd.dds", ".dds")}
    if not any(name[:16] in identities and name.endswith(f"_{target_w}x{target_h}.png") for name in cached_names):
        return None
    path = tank_cache_path(game_dir, nation, vehicle_dir, rel_base_no_ext, pkg_name, model, target_w, target_h, cache_dir)
    if os.path.isfile(path):
        return path
    old = next(legacy_cache_paths(path), None)
    return str(old) if old else None


@lru_cache(maxsize=16)
def _tank_package_index(pkg_path: str, stamp: tuple) -> dict[str, tuple[int, int]]:
    import zipfile
    with zipfile.ZipFile(pkg_path) as archive:
        return {info.filename: (info.CRC, info.file_size) for info in archive.infolist()}


def _package_index(pkg_path: str, st: os.stat_result) -> dict[str, tuple[int, int]]:
    """{member: (CRC, size)}, cached by file identity; very recent writes are read fresh."""
    stamp = (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
    # Very recent writes can share Windows timestamp granularity; inspect them freshly.
    if time.time_ns() - st.st_mtime_ns < 2_000_000_000:
        return _tank_package_index.__wrapped__(pkg_path, stamp)
    return _tank_package_index(pkg_path, stamp)


def tank_recipe_digest(game_dir: str, spec: dict[str, Any], am_model: str, anm_model: str,
                       src_textures_dir: str | None = DEFAULT_SRC_TEXTURES_DIR, *,
                       upscale_mode: str = "ai") -> str:
    nation, vehicle = spec["nation"], spec["vehicle_dir"]
    sources = []
    archives = {}
    override_root = Path(src_textures_dir) if src_textures_dir and Path(src_textures_dir).is_dir() else None
    override_dirs = {}
    for item in spec["textures"]:
        rel, package = item[:2]
        names = [f"vehicles/{nation}/{vehicle}/{rel}_hd.dds", f"vehicles/{nation}/{vehicle}/{rel}.dds"]
        if package not in archives:
            pkg_path = os.path.abspath(os.path.join(game_dir, "res", "packages", package))
            archives[package] = _package_index(pkg_path, os.stat(pkg_path))
        index = archives[package]
        name = next((name for name in names if name in index), None)
        if name is None:
            raise FileNotFoundError(f"No source member for {rel} in {package}")
        source = (name.casefold(), *index[name])
        base = Path(rel).name
        identity = "/".join((nation, vehicle, *rel.replace("\\", "/").split("/")[:-1]))
        override = None
        if override_root is not None:
            directory = override_root.joinpath(*identity.split("/"))
            if directory not in override_dirs:
                override_dirs[directory] = directory.is_dir()
            if override_dirs[directory]:
                for ext in (".png", ".tga", ".dds", "_hd.png", "_hd.tga", "_hd.dds"):
                    path = directory / (base + ext)
                    if path.is_file():
                        override = (ext, hashlib.sha256(path.read_bytes()).hexdigest())
                        break
        sources.append((list(item), source, override))
    models = [texture_model(k, upscale_mode, am_model, anm_model) for k in ("AM", "ANM", "GMM")]
    payload = {"version": 7, "nation": nation, "vehicle": vehicle, "am": am_model,
               "anm": anm_model, "model_artifacts": [_tank_model_identity(m) for m in models], "sources": sources}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _load_cache_png(path, size, mode="RGBA"):
    from PIL import Image

    with Image.open(path, formats=("PNG",)) as image:
        if image.size != size or image.mode != mode:
            raise OSError(f"Expected {size} {mode}, got {image.size} {image.mode}")
        image.load()
        return image


def _save_cache_png(image: Image.Image, path: str) -> None:
    fd, staged = tempfile.mkstemp(prefix=".texture-cache-", suffix=".png", dir=os.path.dirname(path))
    os.close(fd)
    try:
        image.save(staged, format="PNG", compress_level=1)
        os.replace(staged, path)
    finally:
        if os.path.exists(staged):
            os.unlink(staged)


def get_source_rgba(
    rel_base_no_ext: str,
    pkg_name: str,
    nation: str,
    vehicle_dir: str,
    target_w: int,
    target_h: int,
    tex_type: str,
    cache_dir: str,
    game_dir: str,
    pkg_zips: dict[str, Any],
    texconv_path: str,
    rebuild_cache: bool,
    work_dir: str,
    am_model: str = DEFAULT_AM_MODEL,
    anm_model: str = DEFAULT_ANM_MODEL,
    gpu_id: int = 0,
    src_textures_dir: str | None = DEFAULT_SRC_TEXTURES_DIR,
    fourcc: str = "DXT5",
    e_cores_only: bool = True,
    upscale_mode: str = "ai",
    compute_mode: str = "auto",
    work_tag: str | None = None,
    pkg_lock: threading.Lock | None = None,
    cancel_event: threading.Event | None = None,
) -> Image.Image:
    """
    Retrieves or generates target RGBA image for texture.
    Checks qualified custom override and source-aware cache before upscaling vanilla textures.
    """
    from PIL import Image, UnidentifiedImageError

    base_name = Path(rel_base_no_ext).name
    tag = work_tag or base_name
    override_dir = "/".join((nation, vehicle_dir, *rel_base_no_ext.replace("\\", "/").split("/")[:-1]))
    override = _find_custom_override(src_textures_dir, base_name, texconv_path, work_dir, e_cores_only=e_cores_only, identity=override_dir)
    if override is not None:
        override_path, im = override
        if im.size != (target_w, target_h):
            im = _resize_rgba_unpremultiplied(im, (target_w, target_h))
        if tex_type == "ANM":
            im = _normalize_dxt5nm(im)
        print(f"    [CUSTOM OVERRIDE] Using {os.path.basename(override_path)} ({target_w}x{target_h})")
        return im

    model_token = texture_model(tex_type, upscale_mode, am_model, anm_model)
    cached_png = tank_cache_path(game_dir, nation, vehicle_dir, rel_base_no_ext, pkg_name,
                                 tank_cache_model(model_token, tex_type, fourcc), target_w, target_h, cache_dir)
    if not rebuild_cache and migrate_legacy_tank_cache(cached_png):
        try:
            loaded = _load_cache_png(cached_png, (target_w, target_h))
            print(f"    [CACHE HIT] Loaded {os.path.basename(cached_png)}")
            loaded.info["gim_cache_hit"] = True
            loaded.info["gim_cache_path"] = cached_png
            return loaded
        except (OSError, UnidentifiedImageError) as exc:
            print(f"    [WARN] Corrupt cached PNG {os.path.basename(cached_png)} ({exc}); rebuilding...")

    # 3. Extract vanilla source from .pkg
    src_im = _extract_pkg_dds_as_rgba(
        pkg_zips=pkg_zips,
        pkg_name=pkg_name,
        entry_candidates=[
            f"vehicles/{nation}/{vehicle_dir}/{rel_base_no_ext}_hd.dds",
            f"vehicles/{nation}/{vehicle_dir}/{rel_base_no_ext}.dds",
        ],
        game_dir=game_dir,
        texconv_path=texconv_path,
        work_dir=work_dir,
        base_name=tag,
        pkg_lock=pkg_lock,
        e_cores_only=e_cores_only,
    )

    src_w, src_h = src_im.size
    size = (target_w, target_h)
    scale = max(1, target_w // src_w, target_h // src_h)

    def upscale(image, model):
        result = _upscale_rgb(image, model, scale=scale, gpu_id=gpu_id, e_cores_only=e_cores_only,
                            compute_mode=compute_mode, cancel_event=cancel_event)
        return result if result.size == size else result.resize(size, Image.Resampling.LANCZOS)

    if tex_type == "ANM" and model_token == "lanczos":
        from textures.scripts.fast_upscaler import upscale_dxt5nm_fast

        im = upscale_dxt5nm_fast(src_im, size)
    elif tex_type == "ANM":
        from textures.scripts.dds_pipeline import _ai_normal
        im = _normalize_dxt5nm(_ai_normal(src_im, size, lambda image: upscale(image, model_token)))
    else:
        rgb = upscale(src_im.convert("RGB"), model_token)
        alpha = src_im.getchannel("A")
        if tex_type == "AM" and fourcc == "DXT5" and alpha.getextrema()[0] < 250 and upscale_mode == "ai":
            alpha = upscale(alpha.convert("RGB"), DEFAULT_MASK_MODEL).getchannel("R")
        else:
            alpha = alpha.resize(size, Image.Resampling.LANCZOS)
        im = Image.merge("RGBA", (*rgb.split(), alpha))

    if fourcc == "DX10" and tex_type == "ANM":
        r, g, _b, a = im.split()
        im = Image.merge("RGBA", (r, g, src_im.getchannel("B").resize(size, Image.Resampling.BILINEAR), a))

    _save_cache_png(im, cached_png)
    im.info["gim_cache_path"] = cached_png
    return im


def build_texture_wotmod(
    tank_key: str,
    game_dir: str = DEFAULT_GAME_DIR,
    out_dir: str = DEFAULT_OUT_DIR,
    cache_dir: str = DEFAULT_CACHE_DIR,
    texconv_path: str = DEFAULT_TEXCONV,
    mark_badges: bool = False,
    rebuild_cache: bool = False,
    am_model: str = DEFAULT_AM_MODEL,
    anm_model: str = DEFAULT_ANM_MODEL,
    gpu_id: int = 0,
    src_textures_dir: str | None = DEFAULT_SRC_TEXTURES_DIR,
    tank_spec: dict[str, Any] | None = None,
    progress_cb: Callable[[dict[str, Any]], None] | None = None,
    cancel_event: threading.Event | None = None,
    e_cores_only: bool = True,
    upscale_mode: str = "ai",
    compute_mode: str = "auto",
    cpu_workers: int = 0,
) -> str:
    """Builds the 4K texture .wotmod for a tank key or dynamic tank_spec."""
    import zipfile

    if tank_spec is not None:
        spec = tank_spec
    elif tank_key in TANK_SPECS:
        spec = TANK_SPECS[tank_key]
    else:
        raise ValueError(f"Unknown tank_key: {tank_key}")

    out_path = os.path.join(out_dir, normalize_tank_wotmod(tank_key, spec["wotmod"]))
    nation = spec["nation"]
    vehicle_dir = spec["vehicle_dir"]
    textures = spec["textures"]
    workers = _resolve_worker_count(cpu_workers, e_cores_only, len(textures))

    print(
        f"\n[BUILD] Generating {out_path} ({tank_key}, {len(textures)} pairs, "
        f"mark={mark_badges}, mode={upscale_mode}, am={am_model}, anm={anm_model}, "
        f"gpu={gpu_id}, workers={workers}, e_cores_only={e_cores_only}, compute={compute_mode})..."
    )
    os.makedirs(cache_dir, exist_ok=True)
    os.makedirs(out_dir, exist_ok=True)

    recipe_digest = tank_recipe_digest(game_dir, spec, am_model, anm_model, src_textures_dir, upscale_mode=upscale_mode)
    pkg_zips: dict[str, zipfile.ZipFile] = {}
    pkg_lock = threading.Lock()
    progress_lock = threading.Lock()
    from textures.scripts.dds_pipeline import TextureProgress
    stats = TextureProgress(len(textures))
    completed_count = 0
    # Large textures take most of the time, so the bar weighs each one by its pixels.
    weights = {i: item[4] * item[5] for i, item in enumerate(textures, start=1)}
    done_share: dict[int, float] = {}

    def _advance(idx: int, share: float) -> float:
        """Overall 0..1 fraction; call under progress_lock. A retried upscale never moves it back."""
        done_share[idx] = max(share, done_share.get(idx, 0.0))
        return sum(weights[i] * part for i, part in done_share.items()) / max(1, sum(weights.values()))

    def _process_one(idx: int, item: tuple[Any, ...], work_dir: str) -> tuple[int, str, bytes, str, bytes]:
        nonlocal completed_count
        _check_cancel(cancel_event)
        pin_current_thread_ecores(e_cores_only)
        rel_base_no_ext, pkg_name, vw, vh, target_w, target_h, fourcc, tex_type = item
        base_name = Path(rel_base_no_ext).name
        work_tag = f"{idx:03d}_{base_name}"
        print(f"  [{idx:02d}/{len(textures):02d}] Processing {rel_base_no_ext} ({target_w}x{target_h}, {fourcc})...")

        def _report(share: float) -> None:
            with progress_lock:
                _emit_progress(progress_cb, {
                    "phase": "upscale", "tank": tank_key, "current": completed_count, "total": len(textures),
                    "fraction": _advance(idx, share), "message": f"{tank_key}: {base_name} ({target_w}x{target_h})",
                })

        _report(0.0)
        with tile_progress(lambda part: _report(0.7 * part)):
            im = get_source_rgba(
                rel_base_no_ext=rel_base_no_ext,
                pkg_name=pkg_name,
                nation=nation,
                vehicle_dir=vehicle_dir,
                target_w=target_w,
                target_h=target_h,
                tex_type=tex_type,
                cache_dir=cache_dir,
                game_dir=game_dir,
                pkg_zips=pkg_zips,
                texconv_path=texconv_path,
                rebuild_cache=rebuild_cache,
                work_dir=work_dir,
                am_model=am_model,
                anm_model=anm_model,
                gpu_id=gpu_id,
                src_textures_dir=src_textures_dir,
                fourcc=fourcc,
                e_cores_only=e_cores_only,
                upscale_mode=upscale_mode,
                compute_mode=compute_mode,
                work_tag=work_tag,
                pkg_lock=pkg_lock,
                cancel_event=cancel_event,
            )

        _check_cancel(cancel_event)
        _report(0.7)
        total_mips = int(math.log2(max(target_w, target_h))) + 1
        bc7 = fourcc == "DX10"
        offset = dds_payload_offset(fourcc)
        dx10_header = DX10_BC7_HEADER if bc7 else b""
        mip_sizes = [calc_dxt_mip_size(max(1, target_w >> i), max(1, target_h >> i), fourcc) for i in range(total_mips)]

        # Reuse stock SD mips (byte for byte) for every level at or below vanilla SD size.
        sd_w = max(1, target_w // 2)
        sd_h = max(1, target_h // 2)
        vanilla_sd = _read_vanilla_sd(pkg_zips, pkg_lock, game_dir, pkg_name, nation, vehicle_dir, rel_base_no_ext)
        added_sd, why = (None, "no vanilla SD found") if vanilla_sd is None else plan_vanilla_sd_reuse(
            vanilla_sd, sd_w, sd_h, total_mips - 1, fourcc)
        if added_sd is None:
            print(f"    [SD REGEN] {base_name}: {why}; regenerating all SD mips")
        else:
            print(f"    [SD VANILLA] {base_name}: reusing {total_mips - 1 - added_sd} stock SD mips, encoding {added_sd} new")

        def _encode(image, mips, tag):
            if not bc7:
                return _texconv_encode(image, fourcc, mips, texconv_path, work_dir, tag,
                                       e_cores_only=e_cores_only, uniform=tex_type == "ANM")
            data = _texconv_encode(image, "BC7_UNORM", mips, texconv_path, work_dir, tag,
                                   e_cores_only=e_cores_only, include_header=True, gpu_id=gpu_id)
            if data[84:88] != b"DX10" or data[128:132] != DX10_BC7_HEADER[:4]:
                raise ValueError(f"texconv did not write BC7_UNORM for {base_name}")
            return data[offset:]

        def _enc(image, mips, suffix):
            return _encode(image, mips, f"{work_tag}_{suffix}")

        def _level_image(level, badged: bool):
            lw, lh = max(1, target_w >> level), max(1, target_h >> level)
            base = im if level == 0 else _resize_rgba_unpremultiplied(im, (lw, lh))
            return stamp_mip_badges(base, base_name, level) if badged else base

        scale_x = max(1, target_w // max(1, vw))
        scale_y = max(1, target_h // max(1, vh))
        extra_mips = max(scale_x, scale_y).bit_length() - 1

        if added_sd is not None and mark_badges and tex_type == "AM":
            # Badges mark ONLY strictly upscaled levels above vanilla HD (0 <= i < extra_mips).
            # Levels at or below vanilla HD resolution stay unbadged.
            levels = [_enc(_level_image(i, i < extra_mips), "1", f"m{i}") for i in range(added_sd + 1)]
            mip0_payload = levels[0]
            sd_payload = b"".join(levels[1:]) + vanilla_sd[offset:]
        elif added_sd is not None and tex_type == "ANM":
            # Each new SD level is resized and unit-clamped on its own, then encoded alone.
            levels = [_enc(im if i == 0 else _resize_dxt5nm(im, (max(1, target_w >> i), max(1, target_h >> i)), keep_blue=bc7),
                           "1", f"m{i}") for i in range(added_sd + 1)]
            mip0_payload = levels[0]
            sd_payload = b"".join(levels[1:]) + vanilla_sd[offset:]
        elif added_sd is not None:
            full_payload = _encode(im, str(1 + added_sd), work_tag)
            mip0_payload = full_payload[: mip_sizes[0]]
            new_end = mip_sizes[0] + sum(mip_sizes[1:1 + added_sd])
            sd_payload = full_payload[mip_sizes[0]:new_end] + vanilla_sd[offset:]
        elif mark_badges and tex_type == "AM" and extra_mips > 0 and total_mips > extra_mips:
            badged_levels = [_enc(_level_image(i, True), "1", f"m{i}") for i in range(extra_mips)]
            tail = _enc(_level_image(extra_mips, False), "0", f"m{extra_mips}")
            mip0_payload = badged_levels[0]
            sd_payload = b"".join(badged_levels[1:]) + tail
        else:
            full_payload = _encode(im, "0", work_tag)
            mip0_payload = full_payload[: mip_sizes[0]]
            sd_payload = full_payload[mip_sizes[0] :]

        hd_hdr = build_dds_header(target_w, target_h, 1, fourcc, pitch_or_linear=mip_sizes[0], is_hd=True)
        vfs_hd = f"res/vehicles/{nation}/{vehicle_dir}/{rel_base_no_ext}_hd.dds"

        sd_hdr = build_dds_header(sd_w, sd_h, total_mips - 1, fourcc, pitch_or_linear=mip_sizes[1], is_hd=False)
        vfs_sd = f"res/vehicles/{nation}/{vehicle_dir}/{rel_base_no_ext}.dds"

        with progress_lock:
            completed_count += 1
            _emit_progress(
                progress_cb,
                {
                    "phase": "texture",
                    "tank": tank_key,
                    "current": completed_count,
                    "total": len(textures),
                    "fraction": _advance(idx, 1.0),
                    **stats.completed(completed_count, f"{tank_key}: {base_name} ({target_w}x{target_h})", im.info.get("gim_cache_hit") is True),
                },
            )
        return idx, vfs_hd, hd_hdr + dx10_header + mip0_payload, vfs_sd, sd_hdr + dx10_header + sd_payload

    def ordered_entries(work_dir):
        with ThreadPoolExecutor(max_workers=workers) as executor:
            items = iter(enumerate(textures, start=1))
            pending = deque()
            for _ in range(workers):
                item = next(items, None)
                if item is not None:
                    pending.append(executor.submit(_process_one, *item, work_dir))
            while pending:
                _check_cancel(cancel_event)
                _idx, hd_name, hd, sd_name, sd = pending.popleft().result()
                _check_cancel(cancel_event)
                yield hd_name, hd
                yield sd_name, sd
                item = next(items, None)
                if item is not None:
                    pending.append(executor.submit(_process_one, *item, work_dir))

    # A style may only reuse stock textures. Record the snapshot selection so
    # the native status check needn't scan HD archives to infer it from DDS files.
    styles = spec.get("equipped_styles") or []
    style_tag = ""
    if styles:
        digest = hashlib.sha256("\n".join(styles).encode()).hexdigest()
        style_tag = f" [styles:{digest}]"
    fd, staged = tempfile.mkstemp(prefix=".tank-", suffix=".wotmod.tmp", dir=out_dir)
    os.close(fd)
    try:
        with tempfile.TemporaryDirectory(prefix=BUILD_WORK_DIR_PREFIX, dir=out_dir) as work_dir:
            sz = write_wotmod_stored(
                staged, ordered_entries(work_dir),
                meta={
                    "id": tank_meta_id(tank_key),
                    "version": "1.1.0",
                    "name": f"4K Textures - {vehicle_dir}",
                    "description": f"Upscaled HD/SD textures for {nation}/{vehicle_dir}.{' [MIP badges] ' + BADGE_RULES_TAG if mark_badges else ''} [upscale:{upscale_mode}] [recipe:{recipe_digest}]{style_tag}",
                },
            )
        _check_cancel(cancel_event)
        with zipfile.ZipFile(staged) as archive:
            expected = {f"res/vehicles/{nation}/{vehicle_dir}/{item[0]}{suffix}.dds"
                        for item in textures for suffix in ("", "_hd")}
            if len(archive.infolist()) != len(expected) + 1 or set(archive.namelist()) != expected | {"meta.xml"} or any(
                info.compress_type != zipfile.ZIP_STORED for info in archive.infolist()
            ) or archive.testzip() is not None:
                raise ValueError("Staged tank archive failed validation")
            for item in textures:
                rel, _package, _vw, _vh, width, height, fourcc, _kind = item
                mips = int(math.log2(max(width, height))) + 1
                for suffix, dims, levels in (("_hd", (width, height), 1),
                                              ("", (max(1, width // 2), max(1, height // 2)), mips - 1)):
                    name = f"res/vehicles/{nation}/{vehicle_dir}/{rel}{suffix}.dds"
                    with archive.open(name) as stream:
                        header = parse_dds_header(stream.read(128))
                    expected = header["expected_size"] + dds_payload_offset(fourcc) - 128
                    if (header["width"], header["height"], header["mips"], header["fourcc"]) != (*dims, levels, fourcc) or archive.getinfo(name).file_size != expected:
                        raise ValueError(f"Invalid staged tank texture: {name}")
        _check_cancel(cancel_event)
        replace_owned_package(staged, out_path, tank_meta_id(tank_key))
    finally:
        for zf in pkg_zips.values():
            zf.close()
        if os.path.exists(staged):
            os.unlink(staged)
    print(f"[OK] Wrote {out_path} ({sz} bytes, {len(textures) * 2} DDS files, ZIP_STORED)")
    return out_path
