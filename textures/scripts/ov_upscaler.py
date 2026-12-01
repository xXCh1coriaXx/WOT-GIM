#!/usr/bin/env python3
"""
ov_upscaler.py - OpenVINO NPU / Intel GPU tiled 4x image upscaler.

Supports static FP16 OpenVINO IR models in tools/openvino_models/ on:
  - "npu"     : Intel AI Boost NPU only
  - "gpu"     : Intel Arc / integrated GPU only
  - "gpu+npu" : Concurrent tile queue feeding both GPU and NPU workers
"""

from __future__ import annotations

import collections
import os
import threading
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional, Tuple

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
CPU_STRAGGLER_MIN_QUEUE = 4

_CORE: Any = None
_CORE_LOCK = threading.RLock()
_COMPILED_CACHE: Dict[Tuple[str, str, str], Any] = {}
_TILE_POOLS: Dict[Tuple[str, str, Tuple[str, ...]], "_ModelTilePool"] = {}

_COMBO_DEVICE_ORDER: Dict[str, Tuple[str, ...]] = {
    "gpu+npu": ("GPU", "NPU"),
    "npu+gpu": ("GPU", "NPU"),
    "gpu+npu+cpu": ("GPU", "NPU", "CPU"),
    "cpu+gpu+npu": ("GPU", "NPU", "CPU"),
    "gpu+cpu": ("GPU", "CPU"),
    "cpu+gpu": ("GPU", "CPU"),
    "npu+cpu": ("NPU", "CPU"),
    "cpu+npu": ("NPU", "CPU"),
}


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
    if mode == "cpu":
        return ["CPU"]
    if mode in _COMBO_DEVICE_ORDER:
        order = _COMBO_DEVICE_ORDER[mode]
        devs = [d for d in order if d in avail]
        if not devs:
            raise RuntimeError(f"None of {list(order)} available (available: {sorted(avail)})")
        return devs
    raise ValueError(
        f"Unsupported compute_mode: {compute_mode!r} "
        "(expected 'npu', 'gpu', 'gpu+npu', 'gpu+npu+cpu', 'gpu+cpu', 'npu+cpu', or 'cpu')"
    )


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


class _ImageJob:
    """Tracks a single image's tiled inference state inside a shared _ModelTilePool."""

    def __init__(
        self,
        model_name: str,
        models_dir: str,
        padded: np.ndarray,
        out_arr: np.ndarray,
        tile_size: int,
        pad: int,
        scale: int,
        remaining: int,
        cancel_event: Optional[threading.Event] = None,
    ) -> None:
        self.model_name = model_name
        self.models_dir = models_dir
        self.padded = padded
        self.out_arr = out_arr
        self.tile_size = tile_size
        self.pad = pad
        self.scale = scale
        self.remaining = remaining
        self.done_event = threading.Event()
        self.cancel_event = cancel_event
        self.cancelled = False
        self.error: Optional[BaseException] = None


def _run_tile(
    dev: str,
    infer_req: Any,
    job: _ImageJob,
    task: Tuple[int, int, int, int, int, int],
) -> None:
    y0, x0, valid_h, valid_w, py0, px0 = task
    tile_size = job.tile_size
    pad = job.pad
    scale = job.scale
    tile_hwc = job.padded[py0 : py0 + tile_size, px0 : px0 + tile_size, :]
    tile_nonflat = bool(float(np.max(np.ptp(tile_hwc, axis=(0, 1)))) > 1e-4)
    inp = np.ascontiguousarray(tile_hwc.transpose(2, 0, 1)[None, :, :, :], dtype=np.float32)
    res = infer_req.infer({0: inp})
    out_nchw = next(iter(res.values()))
    if not np.isfinite(out_nchw).all() or (tile_nonflat and float(np.max(np.ptp(out_nchw, axis=(2, 3)))) < 1e-4):
        if dev != "CPU":
            cpu_req = _get_compiled_model(job.model_name, "CPU", models_dir=job.models_dir).create_infer_request()
            out_nchw = next(iter(cpu_req.infer({0: inp}).values()))
        if not np.isfinite(out_nchw).all() or (tile_nonflat and float(np.max(np.ptp(out_nchw, axis=(2, 3)))) < 1e-4):
            raise RuntimeError(f"OpenVINO model {job.model_name} produced flat/non-finite output on {dev}")
    out_hwc = out_nchw[0].transpose(1, 2, 0)
    p_s = pad * scale
    crop = out_hwc[p_s : p_s + valid_h * scale, p_s : p_s + valid_w * scale, :]
    job.out_arr[y0 * scale : (y0 + valid_h) * scale, x0 * scale : (x0 + valid_w) * scale, :] = (
        np.clip(crop * 255.0 + 0.5, 0.0, 255.0).astype(np.uint8)
    )


class _ModelTilePool:
    """Thread-safe shared tile queue with 1 persistent worker per device."""

    def __init__(
        self,
        model_name: str,
        devices: List[str],
        models_dir: str,
        e_cores_only: bool = True,
        compiled_by_dev: Optional[List[Tuple[str, Any]]] = None,
    ) -> None:
        self.model_name = model_name
        self.devices = list(devices)
        self.models_dir = models_dir
        self._cond = threading.Condition()
        self._pending: Deque[Tuple[_ImageJob, Tuple[int, int, int, int, int, int]]] = collections.deque()
        self._stopped = False
        self._threads: List[threading.Thread] = []

        if compiled_by_dev is None:
            compiled_by_dev = [(dev, _get_compiled_model(model_name, dev, models_dir=models_dir)) for dev in self.devices]
        multi_dev = len(self.devices) > 1
        for dev, compiled in compiled_by_dev:
            th = threading.Thread(
                target=self._worker_loop,
                args=(dev, compiled, multi_dev and dev == "CPU", e_cores_only),
                daemon=True,
            )
            th.start()
            self._threads.append(th)

    def _worker_loop(
        self,
        dev: str,
        compiled: Any,
        is_cpu_straggler: bool,
        e_cores_only: bool,
    ) -> None:
        _pin_ecores_if_available(e_cores_only)
        infer_req = compiled.create_infer_request()
        while True:
            with self._cond:
                while not self._stopped:
                    if not self._pending:
                        self._cond.wait(timeout=0.05)
                        continue
                    if is_cpu_straggler and len(self._pending) < CPU_STRAGGLER_MIN_QUEUE:
                        self._cond.wait(timeout=0.05)
                        continue
                    job, task = self._pending.popleft()
                    break
                else:
                    return

                if job.cancelled or job.error is not None or (job.cancel_event is not None and job.cancel_event.is_set()):
                    if job.cancel_event is not None and job.cancel_event.is_set():
                        job.cancelled = True
                    job.remaining -= 1
                    if job.remaining == 0:
                        job.done_event.set()
                    continue

            try:
                _run_tile(dev, infer_req, job, task)
            except BaseException as exc:
                with self._cond:
                    if job.error is None:
                        job.error = exc
                    job.remaining -= 1
                    job.done_event.set()
                    self._cond.notify_all()
            else:
                with self._cond:
                    job.remaining -= 1
                    if job.remaining == 0:
                        job.done_event.set()
                    self._cond.notify_all()

    def submit(
        self,
        job: _ImageJob,
        tasks: List[Tuple[int, int, int, int, int, int]],
    ) -> None:
        """Enqueues all tiles for an _ImageJob and wakes pool workers."""
        with self._cond:
            for task in tasks:
                self._pending.append((job, task))
            self._cond.notify_all()

    def cancel_job(self, job: _ImageJob) -> None:
        """Marks job cancelled and purges any unstarted tiles for it."""
        with self._cond:
            job.cancelled = True
            self._pending = collections.deque(item for item in self._pending if item[0] is not job)
            self._cond.notify_all()

    def shutdown(self) -> None:
        """Stops all worker threads and clears pending items."""
        with self._cond:
            self._stopped = True
            self._pending.clear()
            self._cond.notify_all()
        for th in self._threads:
            th.join(timeout=2.0)


def _get_tile_pool(
    model_name: str,
    devices: List[str],
    models_dir: str,
    e_cores_only: bool = True,
) -> _ModelTilePool:
    key = (os.path.abspath(models_dir), model_name, tuple(devices))
    with _CORE_LOCK:
        pool = _TILE_POOLS.get(key)
        if pool is not None:
            return pool
    compiled_by_dev = [(dev, _get_compiled_model(model_name, dev, models_dir=models_dir)) for dev in devices]
    with _CORE_LOCK:
        pool = _TILE_POOLS.get(key)
        if pool is None:
            pool = _ModelTilePool(
                model_name,
                devices,
                models_dir,
                e_cores_only=e_cores_only,
                compiled_by_dev=compiled_by_dev,
            )
            _TILE_POOLS[key] = pool
        return pool


def reset_tile_pools() -> None:
    """Shuts down and clears all cached _ModelTilePool instances (for test isolation)."""
    with _CORE_LOCK:
        pools = list(_TILE_POOLS.values())
        _TILE_POOLS.clear()
    for pool in pools:
        pool.shutdown()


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
    tile boundary seams, and dispatches tiles through a shared per-model/device pool.
    """
    if pad < 0 or pad * 2 >= tile_size:
        raise ValueError(f"Invalid pad={pad} for tile_size={tile_size}")
    if cancel_event is not None and cancel_event.is_set():
        raise InterruptedError("Operation cancelled by user")

    devices = _resolve_devices(compute_mode)
    pool = _get_tile_pool(model_name, devices, models_dir=models_dir, e_cores_only=e_cores_only)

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
    job = _ImageJob(
        model_name=model_name,
        models_dir=models_dir,
        padded=padded,
        out_arr=out_arr,
        tile_size=tile_size,
        pad=pad,
        scale=scale,
        remaining=len(tasks),
        cancel_event=cancel_event,
    )
    pool.submit(job, tasks)

    while not job.done_event.wait(timeout=0.05):
        if cancel_event is not None and cancel_event.is_set():
            pool.cancel_job(job)
            raise InterruptedError("Operation cancelled by user")

    if cancel_event is not None and cancel_event.is_set():
        raise InterruptedError("Operation cancelled by user")
    if job.error is not None:
        raise job.error

    return Image.fromarray(out_arr, mode="RGB")
