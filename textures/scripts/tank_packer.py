from __future__ import annotations

import os

import math
import json
import hashlib
import tempfile
import threading
import time
from collections import deque
from functools import lru_cache
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Collection, Dict, Optional, Tuple, Any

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
    _check_cancel,
    _emit_progress,
    DEFAULT_GAME_DIR,
    DEFAULT_OUT_DIR,
    DEFAULT_SRC_TEXTURES_DIR,
    DEFAULT_TEXCONV,
    DEFAULT_REALESRGAN,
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
from textures.scripts.upscale_runner import (
    ov_upscaler,
    _has_ai_model,
    _upscale_rgb,
)


@lru_cache(maxsize=2048)
def _tank_source_digest(pkg_path: str, stamp: tuple, member: str, crc: int, size: int):
    import zipfile
    with zipfile.ZipFile(pkg_path) as archive:
        return hashlib.sha256(archive.read(member)).hexdigest()


def _model_artifact_identity(models, esr_path: str = DEFAULT_REALESRGAN) -> str:
    """Fingerprint model availability and file metadata without reading model weights."""
    ncnn_dir = os.path.join(os.path.dirname(esr_path), "models") if esr_path else ""
    ov_dir = ov_upscaler.OV_MODELS_DIR if ov_upscaler is not None else ""
    records = []
    for model in sorted(set(models)):
        for backend, directory, extensions in (("ncnn", ncnn_dir, (".param", ".bin")),
                                               ("openvino", ov_dir, (".xml", ".bin"))):
            for ext in extensions:
                path = os.path.join(directory, model + ext) if directory else ""
                try:
                    stat = os.stat(path)
                    stamp = (stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
                except OSError:
                    stamp = None
                records.append((model, backend, ext, stamp))
    return hashlib.sha256(json.dumps(records, separators=(",", ":")).encode()).hexdigest()[:16]


def _legacy_tank_model_identity(model: str, esr_path: str = DEFAULT_REALESRGAN) -> str:
    """Pre-content-hash cache identity (stat of the model plus four unrelated models). Migration only."""
    if model == "lanczos":
        return "lanczos"
    dependencies = (model, "realesrgan-x4plus", "realesr-animevideov3", "realesr-animevideov3-x2", "4xLSDIRCompactC3")
    return f"{model}~{_model_artifact_identity(dependencies, esr_path)}"


@lru_cache(maxsize=256)
def _model_file_sha256(path: str, size: int, mtime_ns: int) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _tank_model_identity(model: str, esr_path: str = DEFAULT_REALESRGAN) -> str:
    """Identity of only the selected model, by content hash of whichever backend files exist."""
    if model == "lanczos":
        return "lanczos"
    ncnn_dir = os.path.join(os.path.dirname(esr_path), "models") if esr_path else ""
    ov_dir = ov_upscaler.OV_MODELS_DIR if ov_upscaler is not None else ""
    records = []
    for backend, directory, extensions in (("ncnn", ncnn_dir, (".param", ".bin")),
                                           ("openvino", ov_dir, (".xml", ".bin"))):
        for ext in extensions:
            if not directory:
                continue
            path = os.path.join(directory, model + ext)
            try:
                stat = os.stat(path)
                records.append((backend, ext, _model_file_sha256(path, stat.st_size, stat.st_mtime_ns)))
            except OSError:
                continue
    return f"{model}~{hashlib.sha256(json.dumps(records, separators=(',', ':')).encode()).hexdigest()[:16]}"


def tank_cache_path(game_dir: str, nation: str, vehicle_dir: str, rel_base_no_ext: str,
                    pkg_name: str, model: str, target_w: int, target_h: int,
                    cache_dir: str = DEFAULT_CACHE_DIR, *, esr_path: str = DEFAULT_REALESRGAN,
                    legacy: bool = False) -> str:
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
    model_id = (_legacy_tank_model_identity if legacy else _tank_model_identity)(model, esr_path)
    return os.path.join(cache_dir, f"{identity}_{digest[:20]}_{model_id}_{target_w}x{target_h}.png")


def migrate_legacy_tank_cache(path: str, *legacy_args, **legacy_kwargs) -> bool:
    """If `path` is missing but its legacy-keyed twin exists, rename it into place (no re-upscaling)."""
    if os.path.isfile(path):
        return True
    try:
        legacy_path = tank_cache_path(*legacy_args, **legacy_kwargs, legacy=True)
        if legacy_path == path or not os.path.isfile(legacy_path):
            return False
        os.replace(legacy_path, path)
    except OSError:
        return os.path.isfile(path)
    print(f"    [CACHE MIGRATE] {os.path.basename(legacy_path)} -> {os.path.basename(path)}")
    return True


def find_tank_cache_path(game_dir: str, nation: str, vehicle_dir: str, rel_base_no_ext: str,
                         pkg_name: str, model: str, target_w: int, target_h: int,
                         *, cached_names: Collection[str], cache_dir: str = DEFAULT_CACHE_DIR,
                         esr_path: str = DEFAULT_REALESRGAN) -> Optional[str]:
    prefix = f"vehicles/{nation}/{vehicle_dir}/{rel_base_no_ext}"
    suffixes = tuple(f"_{identity}_{target_w}x{target_h}.png"
                     for identity in {_tank_model_identity(model, esr_path), _legacy_tank_model_identity(model, esr_path)})
    identities = {hashlib.sha256((prefix + ext).casefold().encode("utf-8")).hexdigest()[:16]
                  for ext in ("_hd.dds", ".dds")}
    if not any(name[:16] in identities and name.endswith(suffixes) for name in cached_names):
        return None
    args = (game_dir, nation, vehicle_dir, rel_base_no_ext, pkg_name, model, target_w, target_h, cache_dir)
    for legacy in (False, True):
        path = tank_cache_path(*args, esr_path=esr_path, legacy=legacy)
        if os.path.isfile(path):
            return path
    return None


@lru_cache(maxsize=16)
def _tank_package_index(pkg_path: str, stamp: tuple) -> Dict[str, tuple[int, int]]:
    import zipfile
    with zipfile.ZipFile(pkg_path) as archive:
        return {info.filename: (info.CRC, info.file_size) for info in archive.infolist()}


def _package_index(pkg_path: str, st: os.stat_result) -> Dict[str, tuple[int, int]]:
    """{member: (CRC, size)}, cached by file identity; very recent writes are read fresh."""
    stamp = (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
    # Very recent writes can share Windows timestamp granularity; inspect them freshly.
    if time.time_ns() - st.st_mtime_ns < 2_000_000_000:
        return _tank_package_index.__wrapped__(pkg_path, stamp)
    return _tank_package_index(pkg_path, stamp)


def tank_recipe_digest(game_dir: str, spec: Dict[str, Any], am_model: str, anm_model: str,
                       src_textures_dir: Optional[str] = DEFAULT_SRC_TEXTURES_DIR, *,
                       esr_path: str = DEFAULT_REALESRGAN) -> str:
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
    models = (am_model, anm_model, DEFAULT_MASK_MODEL)
    payload = {"version": 7, "nation": nation, "vehicle": vehicle, "am": am_model,
               "anm": anm_model, "model_artifacts": [_tank_model_identity(m, esr_path) for m in models], "sources": sources}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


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
    pkg_zips: Dict[str, Any],
    texconv_path: str,
    esr_path: str,
    use_ai: bool,
    rebuild_cache: bool,
    work_dir: str,
    am_model: str = DEFAULT_AM_MODEL,
    anm_model: str = DEFAULT_ANM_MODEL,
    gpu_id: int = 0,
    src_textures_dir: Optional[str] = DEFAULT_SRC_TEXTURES_DIR,
    fourcc: str = "DXT5",
    e_cores_only: bool = True,
    use_npu: bool = True,
    compute_mode: str = "auto",
    cpu_workers: int = 0,
    work_tag: Optional[str] = None,
    pkg_lock: Optional[threading.Lock] = None,
    cancel_event: Optional[threading.Event] = None,
) -> Image.Image:
    """
    Retrieves or generates target RGBA image for texture.
    Checks qualified custom override and source-aware cache before upscaling vanilla textures.
    """
    import numpy as np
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

    requested_model = anm_model if tex_type == "ANM" else am_model
    has_ai = use_ai and _has_ai_model(esr_path, requested_model, use_npu=use_npu)
    model_token = requested_model if has_ai else "lanczos"
    cached_png = tank_cache_path(game_dir, nation, vehicle_dir, rel_base_no_ext, pkg_name,
                                 model_token, target_w, target_h, cache_dir, esr_path=esr_path)
    if not rebuild_cache and migrate_legacy_tank_cache(
            cached_png, game_dir, nation, vehicle_dir, rel_base_no_ext, pkg_name,
            model_token, target_w, target_h, cache_dir, esr_path=esr_path):
        try:
            with Image.open(cached_png) as f:
                f.load()
                loaded = f.convert("RGBA")
            print(f"    [CACHE HIT] Loaded {os.path.basename(cached_png)}")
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
    # 4. Upscaling (Fallback or AI)
    if not has_ai:
        print(f"    [LANCZOS] Upscaling {base_name} ({src_w}x{src_h} -> {target_w}x{target_h})...")
        out = _resize_rgba_unpremultiplied(src_im, (target_w, target_h))
        if tex_type == "ANM":
            out = _normalize_dxt5nm(out)
        _save_cache_png(out, cached_png)
        return out

    scale_factor = max(target_w // src_w, target_h // src_h)
    print(f"    [AI UPSCALE] {base_name} ({src_w}x{src_h} -> {target_w}x{target_h}, scale={scale_factor})...")

    if tex_type == "ANM":
        # Packed RG0 normal map: X in Alpha (R), Y in Green (G), Blue=0
        src_arr = np.asarray(src_im)
        packed_rgb = np.stack(
            [src_arr[:, :, 3], src_arr[:, :, 1], np.zeros(src_arr.shape[:2], dtype=np.uint8)],
            axis=2,
        )
        packed_im = Image.fromarray(packed_rgb, "RGB")
        selected_anm_model = anm_model
        s_arg = "4"

        try:
            up_rgb = _upscale_rgb(
                packed_im, esr_path, selected_anm_model, s_arg, 256, work_dir, f"{tag}_anm",
                gpu_id=gpu_id, e_cores_only=e_cores_only, use_npu=use_npu,
                compute_mode=compute_mode, cancel_event=cancel_event,
            )
        except RuntimeError as exc:
            if "flat degenerate output" not in str(exc) or gpu_id == -1:
                raise
            up_rgb = _upscale_rgb(
                packed_im, esr_path, selected_anm_model, s_arg, 256, work_dir, f"{tag}_anm_cpu",
                gpu_id=-1, e_cores_only=e_cores_only, use_npu=False,
                compute_mode="gpu", cancel_event=cancel_event,
            )

        up_arr = np.asarray(up_rgb)
        if np.any(packed_rgb != packed_rgb[0, 0]) and bool(np.all(up_arr == up_arr[0, 0])):
            raise RuntimeError(f"Refusing to cache flat degenerate ANM output for {base_name}")
        res_arr = np.zeros((up_arr.shape[0], up_arr.shape[1], 4), dtype=np.uint8)
        res_arr[:, :, 3] = up_arr[:, :, 0]  # X
        res_arr[:, :, 1] = up_arr[:, :, 1]  # Y
        res_arr[:, :, 2] = 0                # Blue = 0

        # Preserve or upscale Red channel (WoT alpha cutout / opacity mask)
        r_chan = src_arr[:, :, 0]
        if r_chan.min() == r_chan.max():
            res_arr[:, :, 0] = r_chan[0, 0]
        elif _has_ai_model(esr_path, DEFAULT_MASK_MODEL, use_npu=use_npu):
            up_r = _upscale_rgb(
                Image.fromarray(r_chan).convert("RGB"),
                esr_path,
                DEFAULT_MASK_MODEL,
                "4",
                256,
                work_dir,
                f"{tag}_r",
                gpu_id=gpu_id,
                e_cores_only=e_cores_only,
                use_npu=use_npu,
                compute_mode=compute_mode,
                cancel_event=cancel_event,
            )
            if up_r.size != (up_arr.shape[1], up_arr.shape[0]):
                up_r = up_r.resize((up_arr.shape[1], up_arr.shape[0]), Image.Resampling.LANCZOS)
            res_arr[:, :, 0] = np.asarray(up_r)[:, :, 0]
        else:
            up_r = Image.fromarray(r_chan).resize((up_arr.shape[1], up_arr.shape[0]), Image.Resampling.LANCZOS)
            res_arr[:, :, 0] = np.asarray(up_r)

        out = Image.fromarray(res_arr, "RGBA")
        if out.size != (target_w, target_h):
            out = _resize_rgba_unpremultiplied(out, (target_w, target_h))
        im = _normalize_dxt5nm(out)
    else:
        # AM Albedo / Metallicity
        out_rgb = _upscale_rgb(
            src_im.convert("RGB"),
            esr_path,
            am_model,
            "4",
            256,
            work_dir,
            f"{tag}_rgb",
            gpu_id=gpu_id,
            e_cores_only=e_cores_only,
            use_npu=use_npu,
            compute_mode=compute_mode,
            cancel_event=cancel_event,
        )

        # Preserve alpha channel if present (skip AI alpha pass for DXT1)
        src_alpha = np.asarray(src_im)[:, :, 3]
        if fourcc == "DXT5" and src_alpha.min() < 250 and _has_ai_model(esr_path, DEFAULT_MASK_MODEL, use_npu=use_npu):
            a_im = Image.fromarray(src_alpha).convert("RGB")
            up_a = _upscale_rgb(
                a_im,
                esr_path,
                DEFAULT_MASK_MODEL,
                "4",
                256,
                work_dir,
                f"{tag}_a",
                gpu_id=gpu_id,
                e_cores_only=e_cores_only,
                use_npu=use_npu,
                compute_mode=compute_mode,
                cancel_event=cancel_event,
            )
            if up_a.size != out_rgb.size:
                up_a = up_a.resize(out_rgb.size, Image.Resampling.LANCZOS)
            out_rgba = Image.merge("RGBA", (*out_rgb.split(), up_a.split()[0]))
        elif src_alpha.min() < 250:
            up_a = src_im.getchannel("A").resize(out_rgb.size, Image.Resampling.LANCZOS)
            out_rgba = Image.merge("RGBA", (*out_rgb.split(), up_a))
        else:
            out_rgba = out_rgb.convert("RGBA")

        if out_rgba.size != (target_w, target_h):
            out_rgba = _resize_rgba_unpremultiplied(out_rgba, (target_w, target_h))
        im = out_rgba

    _save_cache_png(im, cached_png)
    return im


def build_texture_wotmod(
    tank_key: str,
    game_dir: str = DEFAULT_GAME_DIR,
    out_dir: str = DEFAULT_OUT_DIR,
    cache_dir: str = DEFAULT_CACHE_DIR,
    texconv_path: str = DEFAULT_TEXCONV,
    esr_path: str = DEFAULT_REALESRGAN,
    use_ai: bool = True,
    mark_badges: bool = False,
    rebuild_cache: bool = False,
    am_model: str = DEFAULT_AM_MODEL,
    anm_model: str = DEFAULT_ANM_MODEL,
    gpu_id: int = 0,
    src_textures_dir: Optional[str] = DEFAULT_SRC_TEXTURES_DIR,
    tank_spec: Optional[Dict[str, Any]] = None,
    progress_cb: Optional[Callable[[Dict[str, Any]], None]] = None,
    cancel_event: Optional[threading.Event] = None,
    e_cores_only: bool = True,
    use_npu: bool = True,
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
        f"mark={mark_badges}, use_ai={use_ai}, am={am_model}, anm={anm_model}, "
        f"gpu={gpu_id}, workers={workers}, e_cores_only={e_cores_only}, compute={compute_mode})..."
    )
    os.makedirs(cache_dir, exist_ok=True)
    os.makedirs(out_dir, exist_ok=True)

    recipe_digest = tank_recipe_digest(game_dir, spec, am_model, anm_model, src_textures_dir, esr_path=esr_path)
    pkg_zips: Dict[str, zipfile.ZipFile] = {}
    pkg_lock = threading.Lock()
    progress_lock = threading.Lock()
    completed_count = 0

    def _process_one(idx: int, item: Tuple[Any, ...], work_dir: str) -> Tuple[int, str, bytes, str, bytes]:
        nonlocal completed_count
        _check_cancel(cancel_event)
        pin_current_thread_ecores(e_cores_only)
        rel_base_no_ext, pkg_name, vw, vh, target_w, target_h, fourcc, tex_type = item
        base_name = Path(rel_base_no_ext).name
        work_tag = f"{idx:03d}_{base_name}"
        print(f"  [{idx:02d}/{len(textures):02d}] Processing {rel_base_no_ext} ({target_w}x{target_h}, {fourcc})...")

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
            esr_path=esr_path,
            use_ai=use_ai,
            rebuild_cache=rebuild_cache,
            work_dir=work_dir,
            am_model=am_model,
            anm_model=anm_model,
            gpu_id=gpu_id,
            src_textures_dir=src_textures_dir,
            fourcc=fourcc,
            e_cores_only=e_cores_only,
            use_npu=use_npu,
            compute_mode=compute_mode,
            cpu_workers=cpu_workers,
            work_tag=work_tag,
            pkg_lock=pkg_lock,
            cancel_event=cancel_event,
        )

        _check_cancel(cancel_event)
        total_mips = int(math.log2(max(target_w, target_h))) + 1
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

        def _enc(image, mips, suffix):
            return _texconv_encode(image, fourcc, mips, texconv_path, work_dir, f"{work_tag}_{suffix}",
                                   e_cores_only=e_cores_only, uniform=tex_type == "ANM")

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
            sd_payload = b"".join(levels[1:]) + vanilla_sd[128:]
        elif added_sd is not None and tex_type == "ANM":
            # Each new SD level is resized and unit-clamped on its own, then encoded alone.
            levels = [_enc(im if i == 0 else _resize_dxt5nm(im, (max(1, target_w >> i), max(1, target_h >> i))),
                           "1", f"m{i}") for i in range(added_sd + 1)]
            mip0_payload = levels[0]
            sd_payload = b"".join(levels[1:]) + vanilla_sd[128:]
        elif added_sd is not None:
            full_payload = _texconv_encode(im, fourcc, "0", texconv_path, work_dir, work_tag,
                                           e_cores_only=e_cores_only, uniform=tex_type == "ANM")
            mip0_payload = full_payload[: mip_sizes[0]]
            new_end = mip_sizes[0] + sum(mip_sizes[1:1 + added_sd])
            sd_payload = full_payload[mip_sizes[0]:new_end] + vanilla_sd[128:]
        elif mark_badges and tex_type == "AM" and extra_mips > 0 and total_mips > extra_mips:
            badged_levels = [_enc(_level_image(i, True), "1", f"m{i}") for i in range(extra_mips)]
            tail = _enc(_level_image(extra_mips, False), "0", f"m{extra_mips}")
            mip0_payload = badged_levels[0]
            sd_payload = b"".join(badged_levels[1:]) + tail
        else:
            full_payload = _texconv_encode(im, fourcc, "0", texconv_path, work_dir, work_tag,
                                           e_cores_only=e_cores_only, uniform=tex_type == "ANM")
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
                    "message": f"{tank_key}: {base_name} ({target_w}x{target_h})",
                },
            )
        return idx, vfs_hd, hd_hdr + mip0_payload, vfs_sd, sd_hdr + sd_payload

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

    fd, staged = tempfile.mkstemp(prefix=".tank-", suffix=".wotmod.tmp", dir=out_dir)
    os.close(fd)
    try:
        with tempfile.TemporaryDirectory(dir=out_dir) as work_dir:
            sz = write_wotmod_stored(
                staged, ordered_entries(work_dir),
                meta={
                    "id": tank_meta_id(tank_key),
                    "version": "1.1.0",
                    "name": f"4K Textures - {vehicle_dir}",
                    "description": f"4K AI-upscaled HD/SD textures for {nation}/{vehicle_dir}.{' [MIP badges] ' + BADGE_RULES_TAG if mark_badges else ''} [recipe:{recipe_digest}]",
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
                    if (header["width"], header["height"], header["mips"], header["fourcc"]) != (*dims, levels, fourcc) or archive.getinfo(name).file_size != header["expected_size"]:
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
