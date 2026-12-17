from __future__ import annotations

import os

import hashlib
import math
import json
import tempfile
import threading
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Dict, List, Optional, Tuple, Any

if TYPE_CHECKING:
    from PIL import Image

from textures.scripts.hw_compute import (
    pin_current_thread_ecores,
)
from textures.scripts.wot_common import (
    CAMOS_WOTMOD,
    CAMOS_META_ID,
    calc_dxt_mip_size,
    build_dds_header,
    parse_dds_header,
    write_wotmod_stored,
)
from textures.scripts.wot_discovery import (
    DEFAULT_AM_MODEL,
    DEFAULT_MASK_MODEL,
    CamoTexture,
    camo_source_signatures,
    resolve_camo_specs,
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
    stamp_camo_mip_badges,
    _resize_rgba_unpremultiplied,
    _extract_pkg_dds_as_rgba,
    _find_custom_override,
    _texconv_encode,
    _resolve_worker_count,
    replace_owned_package,
)
from textures.scripts.upscale_runner import (
    _has_ai_model,
    _upscale_rgb,
)
from textures.scripts.tank_packer import (
    _save_cache_png,
    _tank_model_identity,
)


def _camo_mask_model(esr_path: str, use_npu: bool) -> Optional[str]:
    if _has_ai_model(esr_path, DEFAULT_MASK_MODEL, use_npu=use_npu):
        return DEFAULT_MASK_MODEL
    return None


def camo_cache_model(tex_type: str, am_model: str, esr_path: str, use_npu: bool) -> Tuple[str, bool]:
    mask_model = _camo_mask_model(esr_path, use_npu)
    if tex_type == "CAMO_MASK":
        return (_tank_model_identity(mask_model, esr_path), True) if mask_model else ("lanczos", False)
    if _has_ai_model(esr_path, am_model, use_npu=use_npu):
        am_id = _tank_model_identity(am_model, esr_path)
        if mask_model:
            mask_id = _tank_model_identity(mask_model, esr_path)
            combined = hashlib.sha256(f"{am_id}|{mask_id}".encode("utf-8")).hexdigest()[:16]
            return f"{am_model}~{combined}", False
        return am_id, False
    return "lanczos", False

def get_camo_rgba(
    vfs_rel_dds: str,
    pkg_name: str,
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
    gpu_id: int = 0,
    src_textures_dir: Optional[str] = DEFAULT_SRC_TEXTURES_DIR,
    e_cores_only: bool = True,
    use_npu: bool = True,
    compute_mode: str = "auto",
    cpu_workers: int = 0,
    work_tag: Optional[str] = None,
    pkg_lock: Optional[threading.Lock] = None,
    source_entry: Optional[str] = None,
    cache_key: Optional[str] = None,
    cancel_event: Optional[threading.Event] = None,
) -> Image.Image:
    """Retrieves custom override, cached 4K/2K PNG, or extracts and seamlessly wrap-upscales a vanilla camouflage DDS."""
    import numpy as np
    from PIL import Image, UnidentifiedImageError

    base_name = Path(vfs_rel_dds).stem
    tag = work_tag or base_name
    override = _find_custom_override(src_textures_dir, base_name, texconv_path, work_dir, e_cores_only=e_cores_only)
    if override is not None:
        override_path, im = override
        if im.size != (target_w, target_h):
            im = _resize_rgba_unpremultiplied(im, (target_w, target_h))
        print(f"    [CUSTOM OVERRIDE] Using {os.path.basename(override_path)} ({target_w}x{target_h})")
        return im

    model_token, allow_legacy_fallback = (
        camo_cache_model(tex_type, am_model, esr_path, use_npu) if use_ai else ("lanczos", False)
    )

    cache_key = cache_key or base_name
    cached_png = os.path.join(cache_dir, f"{cache_key}_{model_token}_{target_w}x{target_h}.png")
    legacy_cached_png = os.path.join(cache_dir, f"{cache_key}_{target_w}x{target_h}.png")

    if not rebuild_cache and os.path.isfile(cached_png):
        try:
            with Image.open(cached_png) as f:
                f.load()
                loaded = f.convert("RGBA")
            print(f"    [CACHE HIT] Loaded {os.path.basename(cached_png)}")
            return loaded
        except (OSError, UnidentifiedImageError) as exc:
            print(f"    [WARN] Corrupt cached PNG {os.path.basename(cached_png)} ({exc}); rebuilding...")

    if not rebuild_cache and allow_legacy_fallback and os.path.isfile(legacy_cached_png):
        try:
            with Image.open(legacy_cached_png) as f:
                f.load()
                loaded = f.convert("RGBA")
            print(f"    [CACHE HIT LEGACY] Loaded {os.path.basename(legacy_cached_png)}")
            return loaded
        except (OSError, UnidentifiedImageError) as exc:
            print(f"    [WARN] Corrupt cached PNG {os.path.basename(legacy_cached_png)} ({exc}); rebuilding...")

    src_im = _extract_pkg_dds_as_rgba(
        pkg_zips=pkg_zips,
        pkg_name=pkg_name,
        entry_candidates=[source_entry or vfs_rel_dds],
        game_dir=game_dir,
        texconv_path=texconv_path,
        work_dir=work_dir,
        base_name=tag,
        pkg_lock=pkg_lock,
        e_cores_only=e_cores_only,
    )
    src_w, src_h = src_im.size
    ai_available = use_ai and model_token != "lanczos" and _has_ai_model(esr_path, model_token, use_npu=use_npu)

    if not ai_available:
        print(f"    [LANCZOS] Upscaling camo {base_name} ({src_w}x{src_h} -> {target_w}x{target_h})...")
        im = _resize_rgba_unpremultiplied(src_im, (target_w, target_h))
        _save_cache_png(im, os.path.join(cache_dir, f"{cache_key}_lanczos_{target_w}x{target_h}.png"))
        return im

    print(f"    [AI UPSCALE CAMO] {base_name} ({src_w}x{src_h} -> {target_w}x{target_h}, type={tex_type})...")

    if tex_type == "CAMO_MASK":
        src_arr = np.asarray(src_im)
        res_arr = np.zeros((target_h, target_w, 4), dtype=np.uint8)
        for ch_idx in range(4):
            ch = src_arr[:, :, ch_idx]
            if ch.min() == ch.max():
                res_arr[:, :, ch_idx] = ch[0, 0]
            else:
                up_ch = _upscale_rgb(
                    Image.fromarray(ch).convert("RGB"),
                    esr_path,
                    model_token,
                    "4",
                    tile_size=256,
                    work_dir=work_dir,
                    tag=f"{tag}_c{ch_idx}",
                    gpu_id=gpu_id,
                    wrap=True,
                    pad_px=16,
                    e_cores_only=e_cores_only,
                    use_npu=use_npu,
                    compute_mode=compute_mode,
                    cancel_event=cancel_event,
                )
                if up_ch.size != (target_w, target_h):
                    up_ch = up_ch.resize((target_w, target_h), Image.Resampling.LANCZOS)
                res_arr[:, :, ch_idx] = np.asarray(up_ch)[:, :, 0]
        im = Image.fromarray(res_arr, "RGBA")
    else:
        out_rgb = _upscale_rgb(
            src_im.convert("RGB"),
            esr_path,
            am_model,
            "4",
            tile_size=256,
            work_dir=work_dir,
            tag=f"{tag}_rgb",
            gpu_id=gpu_id,
            wrap=True,
            pad_px=16,
            e_cores_only=e_cores_only,
            use_npu=use_npu,
            compute_mode=compute_mode,
            cancel_event=cancel_event,
        )
        src_alpha = np.asarray(src_im)[:, :, 3]
        mask_model = _camo_mask_model(esr_path, use_npu)
        if src_alpha.min() == src_alpha.max():
            alpha_im = Image.new("L", out_rgb.size, int(src_alpha[0, 0]))
            out_rgba = Image.merge("RGBA", (*out_rgb.split(), alpha_im))
        elif src_alpha.min() < 250 and mask_model:
            up_a = _upscale_rgb(
                Image.fromarray(src_alpha).convert("RGB"),
                esr_path,
                mask_model,
                "4",
                tile_size=256,
                work_dir=work_dir,
                tag=f"{tag}_a",
                gpu_id=gpu_id,
                wrap=True,
                pad_px=16,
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

# ==============================================================================
# Texture WOTMOD Builder
# ==============================================================================

def build_camos_wotmod(
    game_dir: str = DEFAULT_GAME_DIR,
    out_dir: str = DEFAULT_OUT_DIR,
    cache_dir: str = DEFAULT_CACHE_DIR,
    texconv_path: str = DEFAULT_TEXCONV,
    esr_path: str = DEFAULT_REALESRGAN,
    use_ai: bool = True,
    rebuild_cache: bool = False,
    am_model: str = DEFAULT_AM_MODEL,
    gpu_id: int = 0,
    src_textures_dir: Optional[str] = DEFAULT_SRC_TEXTURES_DIR,
    camo_specs: Optional[List[CamoTexture]] = None,
    progress_cb: Optional[Callable[[Dict[str, Any]], None]] = None,
    cancel_event: Optional[threading.Event] = None,
    e_cores_only: bool = True,
    use_npu: bool = True,
    compute_mode: str = "auto",
    cpu_workers: int = 0,
    mark_badges: bool = False,
) -> str:
    """Builds wotgim_camos.wotmod containing seamless, unsplit, full-mip camouflage DDS textures."""
    import zipfile

    camos = camo_specs if camo_specs is not None else resolve_camo_specs(game_dir)
    if not camos:
        raise ValueError("Select at least one available camouflage texture")
    entries = [entry.casefold() for item in camos for entry in item.output_entries]
    if len(set(entries)) != len(entries):
        raise ValueError("Duplicate camouflage texture output")
    out_path = os.path.join(out_dir, CAMOS_WOTMOD)
    workers = _resolve_worker_count(cpu_workers, e_cores_only, len(camos))
    print(
        f"\n[BUILD] Generating {out_path} ({len(camos)} camos, "
        f"mark={mark_badges}, use_ai={use_ai}, am={am_model}, gpu={gpu_id}, workers={workers}, "
        f"e_cores_only={e_cores_only}, compute={compute_mode})..."
    )
    os.makedirs(cache_dir, exist_ok=True)
    os.makedirs(out_dir, exist_ok=True)

    pkg_zips: Dict[str, zipfile.ZipFile] = {}
    pkg_lock = threading.Lock()
    progress_lock = threading.Lock()
    completed_count = 0

    def _process_camo(idx: int, item: CamoTexture, work_dir: str) -> list[tuple[str, bytes]]:
        nonlocal completed_count
        _check_cancel(cancel_event)
        pin_current_thread_ecores(e_cores_only)
        vfs_rel_dds, pkg_name = item.entry, item.package
        target_w, target_h, encoding, tex_type = item.target_width, item.target_height, item.encoding, item.texture_type
        base_name = Path(vfs_rel_dds).stem
        work_tag = f"{idx:03d}_{base_name}"
        print(f"  [{idx:02d}/{len(camos):02d}] Processing {vfs_rel_dds} ({target_w}x{target_h}, {encoding}, {tex_type})...")

        im = get_camo_rgba(
            vfs_rel_dds=vfs_rel_dds,
            pkg_name=pkg_name,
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
            gpu_id=gpu_id,
            src_textures_dir=src_textures_dir,
            e_cores_only=e_cores_only,
            use_npu=use_npu,
            compute_mode=compute_mode,
            cpu_workers=cpu_workers,
            work_tag=work_tag,
            pkg_lock=pkg_lock,
            source_entry=item.source,
            cache_key=item.cache_key,
            cancel_event=cancel_event,
        )

        _check_cancel(cancel_event)
        total_mips = int(math.log2(max(target_w, target_h))) + 1
        dx10 = encoding.startswith("BC7_")
        fourcc = "DX10" if dx10 else encoding
        hdr_len = 148 if dx10 else 128

        def encode(image: Image.Image, levels: int, tag: str) -> bytes:
            data = _texconv_encode(image, encoding, str(levels), texconv_path, work_dir, tag,
                                   wrap=True, e_cores_only=e_cores_only, include_header=True,
                                   gpu_id=gpu_id, uniform=tex_type == "CAMO_MASK")
            header = parse_dds_header(data[:128])
            expected_mips = levels or max(image.size).bit_length()
            if ((header["width"], header["height"], header["mips"], header["fourcc"])
                    != (*image.size, expected_mips, fourcc)
                    or len(data) != header["expected_size"] + hdr_len - 128):
                raise ValueError(f"Invalid encoded camouflage texture: {vfs_rel_dds}")
            if dx10 and int.from_bytes(data[128:132], "little") != (99 if encoding.endswith("_SRGB") else 98):
                raise ValueError(f"Unexpected DXGI format for camouflage texture: {vfs_rel_dds}")
            return data

        extra_mips = max(
            max(1, target_w // max(1, item.width)),
            max(1, target_h // max(1, item.height)),
        ).bit_length() - 1
        if mark_badges and extra_mips > 0 and total_mips > extra_mips:
            ext = b""
            badged_payloads: List[bytes] = []
            for level in range(extra_mips):
                lw, lh = max(1, target_w >> level), max(1, target_h >> level)
                lvl_im = im if level == 0 else _resize_rgba_unpremultiplied(im, (lw, lh))
                stamped = stamp_camo_mip_badges(lvl_im, tex_type, level)
                enc = encode(stamped, 1, f"{work_tag}_m{level}")
                if level == 0:
                    ext = enc[128:hdr_len]
                badged_payloads.append(enc[hdr_len:])
            tail_w, tail_h = max(1, target_w >> extra_mips), max(1, target_h >> extra_mips)
            tail_im = _resize_rgba_unpremultiplied(im, (tail_w, tail_h))
            tail_payload = encode(tail_im, 0, f"{work_tag}_m{extra_mips}")[hdr_len:]
            payload = b"".join(badged_payloads) + tail_payload
        else:
            encoded = encode(im, 0, work_tag)
            ext = encoded[128:hdr_len]
            payload = encoded[hdr_len:]
        mip0_size = calc_dxt_mip_size(target_w, target_h, fourcc)
        if item.split:
            hd = build_dds_header(target_w, target_h, 1, fourcc, is_hd=True) + ext + payload[:mip0_size]
            sd = build_dds_header(max(1, target_w // 2), max(1, target_h // 2), total_mips - 1, fourcc)
            outputs = [(f"res/{item.entry}", sd + ext + payload[mip0_size:]), (f"res/{item.source}", hd)]
        else:
            header = build_dds_header(target_w, target_h, total_mips, fourcc)
            outputs = [(f"res/{item.entry}", header + ext + payload)]

        with progress_lock:
            completed_count += 1
            _emit_progress(
                progress_cb,
                {
                    "phase": "camos",
                    "current": completed_count,
                    "total": len(camos),
                    "message": f"camo: {base_name} ({target_w}x{target_h})",
                },
            )
        return outputs

    def camo_entries(work_dir: str):
        camo_iter = enumerate(camos, start=1)
        in_flight = deque()
        with ThreadPoolExecutor(max_workers=workers) as executor:
            try:
                for _ in range(workers):
                    nxt = next(camo_iter, None)
                    if nxt is None:
                        break
                    idx, item = nxt
                    in_flight.append(executor.submit(_process_camo, idx, item, work_dir))

                while in_flight:
                    _check_cancel(cancel_event)
                    future = in_flight.popleft()
                    yield from future.result()
                    nxt = next(camo_iter, None)
                    if nxt is not None:
                        idx, item = nxt
                        in_flight.append(executor.submit(_process_camo, idx, item, work_dir))
            except BaseException:
                for pending in in_flight:
                    pending.cancel()
                raise
        yield "camos-source.json", json.dumps(camo_source_signatures(camos), sort_keys=True).encode("utf-8")

    try:
        with tempfile.TemporaryDirectory(dir=out_dir) as work_dir:
            temp_archive = os.path.join(work_dir, CAMOS_WOTMOD)
            sz = write_wotmod_stored(temp_archive, camo_entries(work_dir), meta={
                "id": CAMOS_META_ID,
                "version": "1.1.0",
                "name": "4K Camouflages",
                "description": f"Seamless AI-upscaled camouflage textures.{' [MIP badges] ' + BADGE_RULES_TAG if mark_badges else ''}",
            })
            _check_cancel(cancel_event)
            replace_owned_package(temp_archive, out_path, CAMOS_META_ID)
    finally:
        for zf in pkg_zips.values():
            zf.close()
    count = sum(len(item.output_entries) for item in camos)
    print(f"[OK] Wrote {out_path} ({sz} bytes, {count} DDS files, ZIP_STORED)")
    return out_path

# ==============================================================================
# CLI Entrypoint & Cleanup
# ==============================================================================
