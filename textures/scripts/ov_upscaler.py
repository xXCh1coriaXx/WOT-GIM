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
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Deque, Dict, FrozenSet, List, Optional, Tuple

if TYPE_CHECKING:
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
EWMA_ALPHA = 0.3
EWMA_DEFAULT_ACCEL_S = 0.05
EWMA_DEFAULT_CPU_S = 0.40

_CORE: Any = None
_CORE_LOCK = threading.RLock()
_COMPILED_CACHE: Dict[Tuple[Any, ...], Any] = {}
_GLOBAL_SCHEDULER: Optional["_GlobalDeviceScheduler"] = None
_OV_CACHE_DIR_SET = False


def set_ov_cache_dir(path: str) -> str:
    """Update OV_CACHE_DIR and reset OpenVINO Core/compiled model cache if the path changed."""
    global OV_CACHE_DIR, _CORE, _OV_CACHE_DIR_SET
    if not path or not str(path).strip():
        return OV_CACHE_DIR
    normalized = os.path.abspath(os.path.expandvars(str(path).strip()))
    with _CORE_LOCK:
        _OV_CACHE_DIR_SET = True
        if os.path.normcase(normalized) != os.path.normcase(os.path.abspath(OV_CACHE_DIR)):
            OV_CACHE_DIR = normalized
            _CORE = None
            _COMPILED_CACHE.clear()
        return OV_CACHE_DIR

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


def _model_stamp(models_dir: str, model_name: str) -> tuple:
    stamps = []
    for suffix in (".xml", ".bin"):
        try:
            info = os.stat(os.path.join(models_dir, model_name + suffix))
            stamps.append((info.st_size, info.st_mtime_ns, info.st_ctime_ns))
        except OSError:
            stamps.append(None)
    return tuple(stamps)


def _get_compiled_model(model_name: str, device: str, models_dir: str = OV_MODELS_DIR) -> Any:
    key = (os.path.abspath(models_dir), model_name, device, _model_stamp(models_dir, model_name))
    with _CORE_LOCK:
        if key in _COMPILED_CACHE:
            return _COMPILED_CACHE[key]
    core = _get_core()
    xml_path = os.path.join(models_dir, f"{model_name}.xml")
    if not os.path.isfile(xml_path):
        raise FileNotFoundError(f"OpenVINO model not found: {xml_path}")
    is_gpu = device == "GPU" or device.startswith("GPU.")
    foreign_gpu = is_gpu and not _is_intel_gpu(core, device)
    # The GPU plugin's blob cache crashes the process on AMD OpenCL, so those compile fresh (0.6-6 s);
    # "" overrides the core-wide CACHE_DIR set in _get_core().
    config: Dict[str, Any] = {"CACHE_DIR": "" if foreign_gpu else OV_CACHE_DIR}
    if is_gpu or device == "NPU" or device.startswith("NPU."):
        config["PERFORMANCE_HINT"] = "LATENCY"
    if is_gpu and (model_name.startswith("4x-Normal") or foreign_gpu):
        # Non-Intel GPUs (AMD via OpenCL) are bit-exact only in f32; their f16 path is off by up to 13/255.
        config["INFERENCE_PRECISION_HINT"] = "f32"
    compiled = core.compile_model(xml_path, device, config)
    with _CORE_LOCK:
        for old_key in list(_COMPILED_CACHE):
            if old_key[:3] == key[:3] and old_key != key:
                del _COMPILED_CACHE[old_key]
        _COMPILED_CACHE[key] = compiled
    return compiled


# AMD GPUs (OpenCL) run every model bit-exact in f32 (verified on an RX 9070 XT); NVIDIA is untested.
_UNSUPPORTED_OV_GPU_TOKENS = ("10de", "nvidia", "geforce")


def _gpu_identity(core: Any, device: str) -> str:
    if core is None or not hasattr(core, "get_property"):
        return ""
    parts: List[str] = []
    for prop in ("DEVICE_ARCHITECTURE", "FULL_DEVICE_NAME"):
        try:
            parts.append(str(core.get_property(device, prop) or "").lower())
        except Exception:
            pass
    return " ".join(parts).strip()


def _is_intel_gpu(core: Any, device: str) -> bool:
    combined = _gpu_identity(core, device)
    return "intel" in combined or "0x8086" in combined


def _is_openvino_gpu_supported(core: Any, device: str) -> bool:
    """Returns False when an OpenVINO GPU device is an unsupported (NVIDIA) GPU; Intel and AMD are used."""
    if not (device == "GPU" or device.startswith("GPU.")):
        return True
    combined = _gpu_identity(core, device)
    if not combined or _is_intel_gpu(core, device):
        return True
    return not any(tok in combined for tok in _UNSUPPORTED_OV_GPU_TOKENS)


def _expand_device_token(token: str, avail: List[str], core: Any = None) -> List[str]:
    """Expands 'GPU' / 'NPU' / 'CPU' into concrete supported OpenVINO device names."""
    if token == "GPU":
        sub = [d for d in avail if d.startswith("GPU.") and _is_openvino_gpu_supported(core, d)]
        if sub:
            return sub
        return ["GPU"] if ("GPU" in avail and _is_openvino_gpu_supported(core, "GPU")) else []
    if token == "NPU":
        return [d for d in avail if d == "NPU" or d.startswith("NPU.")]
    if token == "CPU":
        return ["CPU"] if "CPU" in avail else []
    return []


def discover_accelerators(include_cpu: bool = False) -> List[str]:
    """Returns concrete OpenVINO accelerator devices (Intel/AMD GPU.*/GPU, NPU*), optionally with CPU."""
    core = _get_core()
    avail = list(core.available_devices)
    devs: List[str] = []
    for token in ("GPU", "NPU"):
        for d in _expand_device_token(token, avail, core):
            if d not in devs:
                devs.append(d)
    if include_cpu and "CPU" not in devs:
        devs.append("CPU")
    return devs


def has_hardware_accelerator() -> bool:
    """Returns True if at least one OpenVINO GPU or NPU accelerator is available."""
    try:
        return bool(discover_accelerators(include_cpu=False))
    except Exception:
        return False


def has_non_intel_openvino_gpu() -> bool:
    """Returns True when OpenVINO exposes a non-Intel GPU (e.g. AMD via OpenCL)."""
    try:
        core = _get_core()
        return any(d.startswith("GPU") and not _is_intel_gpu(core, d) for d in discover_accelerators(include_cpu=False))
    except Exception:
        return False


def has_openvino_npu() -> bool:
    """Returns True when an Intel NPU accelerator is available to OpenVINO."""
    try:
        return any(d == "NPU" or d.startswith("NPU.") for d in discover_accelerators(include_cpu=False))
    except Exception:
        return False


def _resolve_devices(compute_mode: str) -> List[str]:
    core = _get_core()
    avail = list(core.available_devices)
    mode = (compute_mode or "auto").strip().lower()
    if mode == "auto":
        return discover_accelerators(include_cpu=True)
    if mode == "auto-no-npu":
        devs = [d for d in discover_accelerators(include_cpu=True) if not d.startswith("NPU")]
        return devs or ["CPU"]
    if mode == "npu":
        devs = _expand_device_token("NPU", avail, core)
        if not devs:
            raise RuntimeError(f"NPU requested but not available (available: {sorted(avail)})")
        return devs
    if mode == "gpu":
        devs = _expand_device_token("GPU", avail, core)
        if not devs:
            raise RuntimeError(f"GPU requested but not available (available: {sorted(avail)})")
        return devs
    if mode == "cpu":
        return ["CPU"]
    if mode in _COMBO_DEVICE_ORDER:
        order = _COMBO_DEVICE_ORDER[mode]
        devs = []
        for token in order:
            for d in _expand_device_token(token, avail, core):
                if d not in devs:
                    devs.append(d)
        if not devs:
            raise RuntimeError(f"None of {list(order)} available (available: {sorted(avail)})")
        return devs
    raise ValueError(
        f"Unsupported compute_mode: {compute_mode!r} "
        "(expected 'auto', 'auto-no-npu', 'npu', 'gpu', 'gpu+npu', 'gpu+npu+cpu', 'gpu+cpu', 'npu+cpu', or 'cpu')"
    )


def _pad_image_for_tiling(arr: np.ndarray, pad: int, wrap: bool) -> np.ndarray:
    """Pads HxWx3 float32 array by `pad` pixels on all sides using wrap or reflect mode."""
    import numpy as np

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
        from textures.scripts import hw_compute  # type: ignore

        if hasattr(hw_compute, "pin_current_thread_ecores"):
            hw_compute.pin_current_thread_ecores(True)
    except Exception:
        pass


def _set_worker_affinity(e_cores_only: bool) -> None:
    if e_cores_only:
        _pin_ecores_if_available(True)
        return
    if os.name != "nt":
        return
    try:
        import ctypes
        from textures.scripts.hw_compute import get_kernel32

        kernel = get_kernel32()
        process_mask, system_mask = ctypes.c_size_t(), ctypes.c_size_t()
        if kernel.GetProcessAffinityMask(kernel.GetCurrentProcess(), ctypes.byref(process_mask), ctypes.byref(system_mask)):
            kernel.SetThreadAffinityMask(kernel.GetCurrentThread(), process_mask.value)
            kernel.SetThreadPriority(kernel.GetCurrentThread(), 0)
    except (OSError, AttributeError):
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
        e_cores_only: bool = True,
    ) -> None:
        self.e_cores_only = e_cores_only
        self.model_name = model_name
        self.models_dir = models_dir
        self.model_stamp = _model_stamp(models_dir, model_name)
        self.padded = padded
        self.out_arr = out_arr
        self.tile_size = tile_size
        self.pad = pad
        self.scale = scale
        self.remaining = remaining
        self.done_event = threading.Event()
        self.cancel_event = cancel_event
        self.cancelled = False
        self.aborted = False
        self.error: Optional[BaseException] = None


def _run_tile(
    dev: str,
    infer_req: Any,
    job: _ImageJob,
    task: Tuple[int, int, int, int, int, int],
    *,
    cpu_fallback_req: Optional[Callable[[], Any]] = None,
) -> None:
    import numpy as np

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
            cpu_req = (
                cpu_fallback_req()
                if cpu_fallback_req is not None
                else _get_compiled_model(job.model_name, "CPU", models_dir=job.models_dir).create_infer_request()
            )
            out_nchw = next(iter(cpu_req.infer({0: inp}).values()))
        if not np.isfinite(out_nchw).all() or (tile_nonflat and float(np.max(np.ptp(out_nchw, axis=(2, 3)))) < 1e-4):
            raise RuntimeError(f"OpenVINO model {job.model_name} produced flat/non-finite output on {dev}")
    out_hwc = out_nchw[0].transpose(1, 2, 0)
    p_s = pad * scale
    crop = out_hwc[p_s : p_s + valid_h * scale, p_s : p_s + valid_w * scale, :]
    job.out_arr[y0 * scale : (y0 + valid_h) * scale, x0 * scale : (x0 + valid_w) * scale, :] = (
        np.clip(crop * 255.0 + 0.5, 0.0, 255.0).astype(np.uint8)
    )


class _GlobalDeviceScheduler:
    """Global per-physical-device scheduler with adaptive EWMA straggler avoidance."""

    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._pending: Deque[
            Tuple[str, str, FrozenSet[str], _ImageJob, Tuple[int, int, int, int, int, int]]
        ] = collections.deque()
        self._stopped = False
        self._workers: Dict[str, threading.Thread] = {}
        self._ewma: Dict[Tuple[str, str], float] = {}

    @staticmethod
    def _default_ewma(dev: str) -> float:
        return EWMA_DEFAULT_CPU_S if dev == "CPU" else EWMA_DEFAULT_ACCEL_S

    def _ewma_locked(self, model_name: str, dev: str) -> float:
        return self._ewma.get((model_name, dev), self._default_ewma(dev))

    def ensure_workers(self, devices: List[str]) -> None:
        with self._cond:
            for dev in devices:
                if dev not in self._workers:
                    th = threading.Thread(target=self._worker_loop, args=(dev,), daemon=True)
                    self._workers[dev] = th
                    th.start()

    def _should_yield_to_faster_locked(
        self,
        dev: str,
        model_name: str,
        allowed_devs: FrozenSet[str],
    ) -> bool:
        my_ewma = self._ewma_locked(model_name, dev)
        faster = [
            d for d in allowed_devs
            if d != dev and self._ewma_locked(model_name, d) < my_ewma * 0.7
        ]
        if not faster:
            return False
        faster_set = set(faster)
        faster_rate = sum(1.0 / max(1e-4, self._ewma_locked(model_name, d)) for d in faster)
        matching_pending = sum(
            1
            for (_, pm, pa, pj, _) in self._pending
            if pm == model_name and not pj.cancelled and not pj.aborted and pj.error is None and (pa & faster_set)
        )
        return (matching_pending / faster_rate) < my_ewma * 0.85

    def _pop_next_locked(
        self,
        dev: str,
    ) -> Optional[Tuple[str, str, FrozenSet[str], _ImageJob, Tuple[int, int, int, int, int, int]]]:
        for idx, item in enumerate(self._pending):
            m_dir, m_name, allowed_devs, job, _task = item
            if dev not in allowed_devs:
                continue
            if job.cancelled or job.aborted or job.error is not None or (job.cancel_event is not None and job.cancel_event.is_set()):
                del self._pending[idx]
                return item
            if self._should_yield_to_faster_locked(dev, m_name, allowed_devs):
                continue
            del self._pending[idx]
            return item
        return None

    def _worker_loop(self, dev: str) -> None:
        affinity = None
        infer_requests: Dict[Tuple[Any, ...], Any] = {}

        def _get_infer_request(target_dev: str, model_dir: str, model_name: str, stamp: Any) -> Any:
            req_key = (model_dir, model_name, stamp, target_dev)
            req = infer_requests.get(req_key)
            if req is None:
                compiled = _get_compiled_model(model_name, target_dev, models_dir=model_dir)
                req = compiled.create_infer_request()
                for old_key in list(infer_requests):
                    if old_key[:2] == req_key[:2] and old_key[3] == target_dev and old_key != req_key:
                        del infer_requests[old_key]
                infer_requests[req_key] = req
            return req

        while True:
            with self._cond:
                while not self._stopped:
                    popped = self._pop_next_locked(dev)
                    if popped is not None:
                        break
                    self._cond.wait(timeout=0.05)
                else:
                    return

                m_dir, m_name, _allowed_devs, job, task = popped
                if job.cancelled or job.aborted or job.error is not None or (job.cancel_event is not None and job.cancel_event.is_set()):
                    if job.cancel_event is not None and job.cancel_event.is_set():
                        job.cancelled = True
                    job.remaining -= 1
                    if job.remaining == 0:
                        job.done_event.set()
                        self._cond.notify_all()
                    continue

            try:
                if affinity != job.e_cores_only:
                    _set_worker_affinity(job.e_cores_only)
                    affinity = job.e_cores_only
                infer_req = _get_infer_request(dev, m_dir, m_name, job.model_stamp)
                t0 = time.perf_counter()
                _run_tile(
                    dev,
                    infer_req,
                    job,
                    task,
                    cpu_fallback_req=lambda d=m_dir, n=m_name, s=job.model_stamp: _get_infer_request("CPU", d, n, s),
                )
                dt = time.perf_counter() - t0
            except BaseException as exc:
                with self._cond:
                    if job.error is None:
                        job.error = exc
                    job.aborted = True
                    job.remaining -= 1
                    if job.remaining == 0:
                        job.done_event.set()
                    self._cond.notify_all()
            else:
                with self._cond:
                    prev = self._ewma_locked(m_name, dev)
                    self._ewma[(m_name, dev)] = EWMA_ALPHA * dt + (1.0 - EWMA_ALPHA) * prev
                    job.remaining -= 1
                    if job.remaining == 0:
                        job.done_event.set()
                    self._cond.notify_all()

    def submit(
        self,
        models_dir: str,
        model_name: str,
        allowed_devices: List[str],
        job: _ImageJob,
        tasks: List[Tuple[int, int, int, int, int, int]],
    ) -> None:
        """Enqueues all tiles for an _ImageJob and ensures device workers are running."""
        abs_dir = os.path.abspath(models_dir)
        allowed_set = frozenset(allowed_devices)
        self.ensure_workers(allowed_devices)
        with self._cond:
            for task in tasks:
                self._pending.append((abs_dir, model_name, allowed_set, job, task))
            self._cond.notify_all()

    def cancel_job(self, job: _ImageJob) -> None:
        """Marks job cancelled and purges any unstarted tiles for it."""
        with self._cond:
            job.cancelled = True
            self._pending = collections.deque(item for item in self._pending if item[3] is not job)
            self._cond.notify_all()

    def shutdown(self) -> None:
        """Stops all worker threads and clears pending items and EWMA stats."""
        with self._cond:
            self._stopped = True
            self._pending.clear()
            self._ewma.clear()
            self._cond.notify_all()
            threads = list(self._workers.values())
            self._workers.clear()
        for th in threads:
            th.join(timeout=2.0)


def _get_scheduler() -> _GlobalDeviceScheduler:
    global _GLOBAL_SCHEDULER
    with _CORE_LOCK:
        if _GLOBAL_SCHEDULER is None:
            _GLOBAL_SCHEDULER = _GlobalDeviceScheduler()
        return _GLOBAL_SCHEDULER


def reset_tile_pools() -> None:
    """Shuts down and clears the global device scheduler and EWMA stats (for test isolation)."""
    global _GLOBAL_SCHEDULER
    with _CORE_LOCK:
        sched = _GLOBAL_SCHEDULER
        _GLOBAL_SCHEDULER = None
    if sched is not None:
        sched.shutdown()


def upscale_rgb_openvino(
    rgb_im: Image.Image,
    model_name: str,
    compute_mode: str = "auto",
    tile_size: int = 256,
    pad: int = 16,
    wrap: bool = False,
    e_cores_only: bool = True,
    models_dir: str = OV_MODELS_DIR,
    cancel_event: Optional[threading.Event] = None,
) -> Image.Image:
    """Upscales an RGB PIL Image 4x using a static FP16 OpenVINO IR model.

    Uses reflection (or wrap when wrap=True) padding around each tile to eliminate
    tile boundary seams, and dispatches tiles through the global per-device scheduler.
    """
    import numpy as np
    from PIL import Image

    if pad < 0 or pad * 2 >= tile_size:
        raise ValueError(f"Invalid pad={pad} for tile_size={tile_size}")
    if cancel_event is not None and cancel_event.is_set():
        raise InterruptedError("Operation cancelled by user")

    devices = _resolve_devices(compute_mode)
    scheduler = _get_scheduler()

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
        e_cores_only=e_cores_only,
    )
    scheduler.submit(models_dir, model_name, devices, job, tasks)

    while not job.done_event.wait(timeout=0.05):
        if cancel_event is not None and cancel_event.is_set():
            scheduler.cancel_job(job)
            raise InterruptedError("Operation cancelled by user")

    if cancel_event is not None and cancel_event.is_set():
        raise InterruptedError("Operation cancelled by user")
    if job.error is not None:
        raise job.error

    return Image.fromarray(out_arr, mode="RGB")
