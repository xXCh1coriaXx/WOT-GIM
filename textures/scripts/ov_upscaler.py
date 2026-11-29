#!/usr/bin/env python3
"""
ov_upscaler.py - OpenVINO NPU / Intel GPU tiled 4x image upscaler.

Supports static FP16 OpenVINO IR models in tools/openvino_models/ on:
  - "npu"     : Intel AI Boost NPU only
  - "gpu"     : Intel Arc / integrated GPU only
  - "gpu+npu" : Concurrent tile queue feeding both GPU and NPU workers
"""

from __future__ import annotations

import os
import queue
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
from PIL import Image

_script_path = Path(__file__).resolve()
REPO_ROOT = str(
    _script_path.parents[2]
    if len(_script_path.parents) > 2
    and ((_script_path.parents[2] / "cache_upscaled").exists() or (_script_path.parents[2] / "textures" / "scripts").exists())
    else _script_path.parents[1]
)
OV_MODELS_DIR = os.path.join(REPO_ROOT, "tools", "openvino_models")
OV_CACHE_DIR = os.path.join(OV_MODELS_DIR, "cache")

_CORE: Any = None
_CORE_LOCK = threading.Lock()
_COMPILED_CACHE: Dict[Tuple[str, str, str], Any] = {}


def _get_core() -> Any:
    global _CORE
    with _CORE_LOCK:
        if _CORE is None:
            import openvino as ov

            os.makedirs(OV_CACHE_DIR, exist_ok=True)
            core = ov.Core()
            core.set_property({"CACHE_DIR": OV_CACHE_DIR})
            _CORE = core
        return _CORE


def list_openvino_models(models_dir: str = OV_MODELS_DIR) -> List[str]:
    """Lists sorted OpenVINO IR model basenames that have both .xml and .bin."""
    if not os.path.isdir(models_dir):
        return []
    found: List[str] = []
    for entry in os.listdir(models_dir):
        if not entry.endswith(".xml"):
            continue
        base = entry[:-4]
        if os.path.isfile(os.path.join(models_dir, base + ".bin")):
            found.append(base)
    return sorted(found)


def has_openvino_model(model_name: str, models_dir: str = OV_MODELS_DIR) -> bool:
    """Returns True if <model_name>.xml and <model_name>.bin exist in OV_MODELS_DIR."""
    return (
        os.path.isfile(os.path.join(models_dir, f"{model_name}.xml"))
        and os.path.isfile(os.path.join(models_dir, f"{model_name}.bin"))
    )


def _get_compiled_model(model_name: str, device: str, models_dir: str = OV_MODELS_DIR) -> Any:
    key = (os.path.abspath(models_dir), model_name, device)
    with _CORE_LOCK:
        if key in _COMPILED_CACHE:
            return _COMPILED_CACHE[key]
    core = _get_core()
    xml_path = os.path.join(models_dir, f"{model_name}.xml")
    if not os.path.isfile(xml_path):
        raise FileNotFoundError(f"OpenVINO model not found: {xml_path}")
    config: Dict[str, Any] = {"CACHE_DIR": OV_CACHE_DIR}
    if device in ("GPU", "NPU"):
        config["PERFORMANCE_HINT"] = "LATENCY"
    if device == "GPU" and model_name.startswith("4x-Normal"):
        config["INFERENCE_PRECISION_HINT"] = "f32"
    compiled = core.compile_model(xml_path, device, config)
    with _CORE_LOCK:
        _COMPILED_CACHE[key] = compiled
    return compiled


def _resolve_devices(compute_mode: str) -> List[str]:
    core = _get_core()
    avail = set(core.available_devices)
    mode = (compute_mode or "gpu+npu").strip().lower()
    if mode == "npu":
        if "NPU" not in avail:
            raise RuntimeError(f"NPU requested but not available (available: {sorted(avail)})")
        return ["NPU"]
    if mode == "gpu":
        if "GPU" not in avail:
            raise RuntimeError(f"GPU requested but not available (available: {sorted(avail)})")
        return ["GPU"]
    if mode in ("gpu+npu", "npu+gpu"):
        devs = [d for d in ("GPU", "NPU") if d in avail]
        if not devs:
            raise RuntimeError(f"Neither GPU nor NPU available (available: {sorted(avail)})")
        return devs
    if mode == "cpu":
        return ["CPU"]
    raise ValueError(f"Unsupported compute_mode: {compute_mode!r} (expected 'npu', 'gpu', 'gpu+npu', or 'cpu')")


def _pad_image_for_tiling(arr: np.ndarray, pad: int, wrap: bool) -> np.ndarray:
    """Pads HxWx3 float32 array by `pad` pixels on all sides using wrap or reflect mode."""
    if pad <= 0:
        return arr
    mode = "wrap" if wrap else "reflect"
    # numpy reflect requires pad < axis_size; fall back to edge if image is tiny
    h, w = arr.shape[:2]
    if mode == "reflect" and (pad >= h or pad >= w):
        mode = "edge"
    return np.pad(arr, ((pad, pad), (pad, pad), (0, 0)), mode=mode)


def _pin_ecores_if_available(e_cores_only: bool) -> None:
    if not e_cores_only:
        return
    try:
        import hw_compute  # type: ignore

        if hasattr(hw_compute, "pin_current_thread_ecores"):
            hw_compute.pin_current_thread_ecores(True)
    except Exception:
        pass


def upscale_rgb_openvino(
    rgb_im: Image.Image,
    model_name: str,
    compute_mode: str = "gpu+npu",
    tile_size: int = 256,
    pad: int = 16,
    wrap: bool = False,
    e_cores_only: bool = True,
    models_dir: str = OV_MODELS_DIR,
    cancel_event: Optional[threading.Event] = None,
) -> Image.Image:
    """Upscales an RGB PIL Image 4x using a static FP16 OpenVINO IR model.

    Uses reflection (or wrap when wrap=True) padding around each tile to eliminate
    tile boundary seams, and dispatches tiles across GPU and/or NPU worker threads.
    """
    if pad < 0 or pad * 2 >= tile_size:
        raise ValueError(f"Invalid pad={pad} for tile_size={tile_size}")

    devices = _resolve_devices(compute_mode)
    compiled_by_dev = [(dev, _get_compiled_model(model_name, dev, models_dir=models_dir)) for dev in devices]

    scale = 4
    rgb = rgb_im.convert("RGB")
    in_w, in_h = rgb.size
    arr = np.asarray(rgb, dtype=np.float32) * (1.0 / 255.0)

    step = tile_size - 2 * pad
    # Pad image on all sides by `pad`, plus extra right/bottom padding so every tile is exact tile_size x tile_size
    n_tiles_y = max(1, (in_h + step - 1) // step)
    n_tiles_x = max(1, (in_w + step - 1) // step)
    need_h = (n_tiles_y - 1) * step + tile_size
    need_w = (n_tiles_x - 1) * step + tile_size

    padded = _pad_image_for_tiling(arr, pad, wrap=wrap)
    extra_b = max(0, need_h - padded.shape[0])
    extra_r = max(0, need_w - padded.shape[1])
    if extra_b > 0 or extra_r > 0:
        pad_mode = "wrap" if wrap else "edge"
        padded = np.pad(padded, ((0, extra_b), (0, extra_r), (0, 0)), mode=pad_mode)

    # Build tile task list: (out_y0, out_x0, valid_h, valid_w, tile_y0, tile_x0)
    tasks: List[Tuple[int, int, int, int, int, int]] = []
    for ty in range(n_tiles_y):
        y0 = ty * step
        valid_h = min(step, in_h - y0)
        for tx in range(n_tiles_x):
            x0 = tx * step
            valid_w = min(step, in_w - x0)
            tasks.append((y0, x0, valid_h, valid_w, y0, x0))

    out_arr = np.empty((in_h * scale, in_w * scale, 3), dtype=np.uint8)
    errors: List[BaseException] = []

    def _run_tile(dev: str, infer_req: Any, task: Tuple[int, int, int, int, int, int]) -> None:
        y0, x0, valid_h, valid_w, py0, px0 = task
        tile_hwc = padded[py0 : py0 + tile_size, px0 : px0 + tile_size, :]
        tile_nonflat = bool(float(np.max(np.ptp(tile_hwc, axis=(0, 1)))) > 1e-4)
        inp = np.ascontiguousarray(tile_hwc.transpose(2, 0, 1)[None, :, :, :], dtype=np.float32)
        res = infer_req.infer({0: inp})
        out_nchw = next(iter(res.values()))
        if not np.isfinite(out_nchw).all() or (tile_nonflat and float(np.max(np.ptp(out_nchw, axis=(2, 3)))) < 1e-4):
            if dev != "CPU":
                cpu_req = _get_compiled_model(model_name, "CPU", models_dir=models_dir).create_infer_request()
                out_nchw = next(iter(cpu_req.infer({0: inp}).values()))
            if not np.isfinite(out_nchw).all() or (tile_nonflat and float(np.max(np.ptp(out_nchw, axis=(2, 3)))) < 1e-4):
                raise RuntimeError(f"OpenVINO model {model_name} produced flat/non-finite output on {dev}")
        out_hwc = out_nchw[0].transpose(1, 2, 0)
        p_s = pad * scale
        crop = out_hwc[p_s : p_s + valid_h * scale, p_s : p_s + valid_w * scale, :]
        out_arr[y0 * scale : (y0 + valid_h) * scale, x0 * scale : (x0 + valid_w) * scale, :] = (
            np.clip(crop * 255.0 + 0.5, 0.0, 255.0).astype(np.uint8)
        )

    if len(compiled_by_dev) == 1 or len(tasks) == 1:
        _pin_ecores_if_available(e_cores_only)
        dev0, comp0 = compiled_by_dev[0]
        req = comp0.create_infer_request()
        for task in tasks:
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("Operation cancelled by user")
            _run_tile(dev0, req, task)
    else:
        q: "queue.Queue[Optional[Tuple[int, int, int, int, int, int]]]" = queue.Queue()
        for t in tasks:
            q.put(t)
        for _ in compiled_by_dev:
            q.put(None)

        def _worker(dev: str, compiled: Any) -> None:
            _pin_ecores_if_available(e_cores_only)
            req = compiled.create_infer_request()
            while True:
                item = q.get()
                if item is None:
                    break
                if errors:
                    continue
                try:
                    if cancel_event is not None and cancel_event.is_set():
                        raise InterruptedError("Operation cancelled by user")
                    _run_tile(dev, req, item)
                except BaseException as exc:
                    errors.append(exc)

        threads = [
            threading.Thread(target=_worker, args=(dev, comp), daemon=True)
            for dev, comp in compiled_by_dev
        ]
        for th in threads:
            th.start()
        for th in threads:
            th.join()
        if errors:
            raise errors[0]

    return Image.fromarray(out_arr, mode="RGB")
