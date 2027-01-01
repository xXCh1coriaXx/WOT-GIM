"""
dml_upscaler.py - ONNX Runtime DirectML 4x upscaler for DX12 GPUs and CPUs.

Dynamic-shape FP32 ONNX models live in tools/onnx_models/<model>.onnx (see setup_models.py); FP32
stays within 1/255 of the CPU reference (FP16 was off by up to 3/255). Sessions persist per model
file and device; tiles are sized from adapter VRAM and halve on allocation failure. Needs the
onnxruntime-directml wheel (it replaces the plain onnxruntime wheel).

Safety for untested GPUs: each model is checked once per card + driver + runtime against the CPU
(verdict cached in directml_check.json); a device reset/removal turns DirectML off for the process;
slow batches shrink tiles to stay clear of the 2 s Windows GPU timeout (TDR).
"""

from __future__ import annotations

import importlib.util
import json
import os
import threading
from contextlib import contextmanager
import time
import traceback
from pathlib import Path
from typing import TYPE_CHECKING, Any

from unified.core.errors import ValidationError

if TYPE_CHECKING:
    import numpy as np
    from PIL import Image

_script_path = Path(__file__).resolve()
REPO_ROOT = str(
    _script_path.parents[2]
    if len(_script_path.parents) > 2 and (_script_path.parents[2] / "textures" / "scripts").exists()
    else _script_path.parents[1]
)
ONNX_MODELS_DIR = os.path.join(REPO_ROOT, "tools", "onnx_models")

HEAVY_PREFIXES = ("4x-Normal",)
MIN_MEMORY = 2**30
MIN_TILE = 128
# Whole-image passes above 1024^2 corrupt output on DirectML (likely >2 GiB intermediate tensors).
MAX_FULL_PIXELS = 1024 * 1024
TILE_PAD = 32
SCALE = 4
# Each DirectML session keeps its own VRAM pool; one per shipped model (AM, ANM, mask) fits 16 GB,
# more than that overcommitted VRAM and ran ~10x slower in testing. Two (colour, normals) peaked at 3.1 GiB on
# an 8 GB RTX 2070 with the game closed, one at 1.7 GiB. Of the stock tank textures outside the tracks folder,
# only one has the DXT5 colour format that can need the mask model.
MAX_SESSIONS = 3
# Self-test: a 128^2 synthetic tile must match the CPU within this (FP32 measured 1/255, FP16 3/255).
CHECK_SIZE = 128
CHECK_MAX_DIFF = 1
# Windows resets the GPU when one dispatch runs ~2 s. Tiles are picked so a batch is predicted under
# PREDICT_BUDGET_S (the 128^2 timing is noisy); a measured batch above BATCH_BUDGET_S halves the tile
# for the following textures.
PREDICT_BUDGET_S = 1.5
BATCH_BUDGET_S = 1.0
_DEVICE_LOST_TOKENS = ("887a0005", "887a0006", "887a0007", "887a0020", "device removed", "device hung")

_LOCK = threading.RLock()
_VERIFY_LOCK = threading.Lock()  # one self-test at a time; taken before _LOCK, never while holding a session
_SLOT_FREE = threading.Condition(_LOCK)  # notified when a session loses its last user
_GPU_LOCK = threading.Lock()  # one batch on the GPU at a time; texture workers interleave per batch
_SESSIONS: dict[tuple[str, int, int], Any] = {}
_USERS: dict[int, int] = {}  # id(session) -> textures using it now, also after it left _SESSIONS
_CPU_SESSIONS: dict[tuple, Any] = {}
_VERDICTS = {}
_WARM_SHAPES = set()
_TILE_CAP = {}
_DISABLED = ""  # set after a device reset: DirectML stays off for this process


def is_available() -> bool:
    """True when the DirectML execution provider is importable."""
    try:
        import onnxruntime as ort

        return "DmlExecutionProvider" in ort.get_available_providers()
    except Exception:
        return False


def require_runtime(model_name: str) -> None:
    """Fail with what to do when a build needs AI inference that is not installed, e.g. after a reinstall."""
    if importlib.util.find_spec("onnxruntime") is None or not has_onnx_model(model_name):
        raise ValidationError("The AI texture runtime or its models are not installed. "
                              "Press \"Install what's missing\", then Apply again.")


def best_adapter(gpu_id=None):
    from textures.scripts.hw_compute import list_gpu_adapters

    candidates = [a for a in list_gpu_adapters() if a.get("dx12", True)
                  and (gpu_id is None or a["index"] == gpu_id)
                  and max(a["vram_bytes"], a.get("shared_bytes", 0)) >= MIN_MEMORY]
    return max(candidates, key=lambda a: (not a.get("integrated", False), a["vram_bytes"]), default=None)


def configured_gpu_id(config) -> int:
    """Adapter index to build with. gpu_id 0 without gpu_pinned means automatic (old configs hold that default)."""
    gpu_id = int(config.get("gpu_id", 0))
    if gpu_id or config.get("gpu_pinned"):
        return gpu_id
    best = best_adapter()
    return best["index"] if best else 0


def model_path(model_name: str, models_dir: str = ONNX_MODELS_DIR) -> str:
    return os.path.join(models_dir, f"{model_name}.onnx")


def has_onnx_model(model_name: str, models_dir: str = ONNX_MODELS_DIR) -> bool:
    return os.path.isfile(model_path(model_name, models_dir))


def can_run(model_name: str) -> bool:
    """DirectML route is usable: provider, compatible GPU, ONNX model, not failed its check, no reset."""
    if _DISABLED or not has_onnx_model(model_name) or best_adapter() is None or not is_available():
        return False
    verdict = _cached_verdict(model_name, ONNX_MODELS_DIR)
    return verdict is None or bool(verdict.get("ok"))


def _verdict_key(model_name: str, models_dir: str, gpu_id=None) -> str:
    import onnxruntime as ort

    a = best_adapter(gpu_id) or {}
    st = os.stat(model_path(model_name, models_dir))
    return "|".join(str(v) for v in (a.get("name"), a.get("vendor_id"), a.get("driver"), ort.__version__,
                                     model_name, st.st_size, st.st_mtime_ns))


def _check_cache_path() -> Path:
    from textures.scripts.app_paths import DATA_ROOT

    return Path(DATA_ROOT) / "directml_check.json"


def _load_check_cache() -> dict[str, Any]:
    try:
        data = json.loads(_check_cache_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _cached_verdict(model_name: str, models_dir: str, gpu_id=None) -> dict[str, Any] | None:
    try:
        key = _verdict_key(model_name, models_dir, gpu_id)
    except Exception:
        return None
    with _LOCK:
        if key not in _VERDICTS:
            hit = _load_check_cache().get(key)
            if not isinstance(hit, dict):
                return None
            _VERDICTS[key] = hit
        return _VERDICTS[key]


def _check_input() -> "np.ndarray":
    import numpy as np

    n = CHECK_SIZE
    y, x = np.mgrid[0:n, 0:n]
    base = np.stack([x * 2, y * 2, (x + y) % 256], axis=2).astype(np.float64)
    noise = np.random.default_rng(1611).normal(0, 25, (n, n, 3))
    return np.clip(base + noise, 0, 255).astype(np.uint8)[None]


def verify(model_name: str, models_dir: str = ONNX_MODELS_DIR, gpu_id=None, cancel_event=None) -> dict[str, Any]:
    """Runs the model once on DirectML and on the CPU; {"ok", "max_diff", "ms"} is cached per card+driver."""
    import numpy as np

    hit = _cached_verdict(model_name, models_dir, gpu_id)
    if hit is not None:
        return hit
    # Not _LOCK: waiting for a session slot releases that one, and every waiting worker would run the check.
    with _VERIFY_LOCK:
        hit = _cached_verdict(model_name, models_dir, gpu_id)
        if hit is not None:
            return hit
        adapter = best_adapter(gpu_id)
        inp = _check_input()
        sess = _session(model_path(model_name, models_dir), int(adapter.get("index", 0)) if adapter else 0,
                        cancel_event)
        try:
            with _GPU_LOCK:
                sess.run(None, {"input": inp})  # first run compiles shaders
                ms = float("inf")
                for _ in range(3):  # best of 3: single runs varied 34-53 ms on the same card
                    t0 = time.perf_counter()
                    gpu = sess.run(None, {"input": inp})[0]
                    ms = min(ms, (time.perf_counter() - t0) * 1000)
        finally:
            with _LOCK:
                with _GPU_LOCK:
                    used, sess = id(sess), None
                _end_use(used)
        cpu = _cpu_session(model_name, models_dir).run(None, {"input": inp})[0]
        diff = int(np.abs(gpu.astype(np.int16) - cpu).max())
        verdict = {"ok": diff <= CHECK_MAX_DIFF, "max_diff": diff, "ms": round(ms, 3)}
        key = _verdict_key(model_name, models_dir, gpu_id)
        with _LOCK:
            _VERDICTS[key] = verdict
        cache = _load_check_cache()
        cache[key] = verdict
        try:
            path = _check_cache_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(cache, indent=1), encoding="utf-8")
            os.replace(tmp, path)
        except OSError:
            pass  # still cached for this process
        if not verdict["ok"]:
            print(f"      [WARN] DirectML on {adapter.get('name') if adapter else '?'} is {diff}/255 off the CPU "
                  f"for {model_name}; using CPU for it instead.")
        return verdict


def status(upscale_mode="ai", gpu_id=None) -> dict[str, Any]:
    """{"ready", "gpu", "reason"} for the Settings compute badges; ready = all shipped models run on DirectML."""
    from textures.scripts.setup_models import BLENDED_NORMAL_MODEL, SPAN_MODEL_NAME, SRVGG_MODEL_NAME

    adapter = best_adapter(gpu_id)
    gpu = adapter.get("name") if adapter else None
    models = (SPAN_MODEL_NAME,) if upscale_mode == "light" else (SPAN_MODEL_NAME, BLENDED_NORMAL_MODEL, SRVGG_MODEL_NAME)
    if upscale_mode == "fast":
        return {"ready": False, "gpu": gpu, "reason": "Fast mode does not need DirectML."}
    if _DISABLED:
        reason = "Restart the app to retry after a graphics card reset."
    elif adapter is None:
        reason = "Needs a graphics card with at least 1 GB of available graphics memory."
    elif not is_available():
        reason = "onnxruntime-directml is not installed (see requirements-directml.txt)."
    elif missing := [m for m in models if not has_onnx_model(m)]:
        reason = f"Missing ONNX models: {', '.join(missing)} (run setup_models)."
    elif failed := [m for m in models if not (_cached_verdict(m, ONNX_MODELS_DIR) or {"ok": True})["ok"]]:
        reason = f"Not exact on this card and driver ({', '.join(failed)}); CPU is used instead."
    else:
        reason = ""
    return {"ready": not reason, "gpu": gpu, "reason": reason}


def max_sessions(vram_bytes: int) -> int:
    """Sessions loaded at once: 3 on >=14 GiB, 2 on 8 GB cards and up (they report slightly under 8 GiB), else 1."""
    return MAX_SESSIONS if vram_bytes >= 14 * 2**30 else 2 if vram_bytes >= 7.5 * 2**30 else 1


def fit_tile(tile: int, batch: int, check_ms: float, pad: int = TILE_PAD) -> int:
    """Largest tile (halving down to MIN_TILE) whose batch is predicted under PREDICT_BUDGET_S.

    Time scales with padded pixels, from the self-test's 128^2 timing; 0 (whole image) counts as 1024.
    """
    t = tile or 1024
    while t > MIN_TILE and check_ms / 1000 * ((t + 2 * pad) / CHECK_SIZE) ** 2 * batch > PREDICT_BUDGET_S:
        t //= 2
    return tile if t == (tile or 1024) else t


def plan_tiling(model_name: str, width: int, height: int, vram_bytes: int) -> tuple[int, int]:
    """(tile_size, batch_size) for the adapter's VRAM; tile 0 = whole image in one pass."""
    heavy = model_name.startswith(HEAVY_PREFIXES)
    if heavy:
        # One RRDB dispatch must stay well under the 2 s Windows GPU timeout (TDR): a 1024 tile
        # took >2 s in FP32 on an RX 9070 XT and reset the device.
        return (512, 1) if vram_bytes >= 14 * 2**30 else (256, 1)
    if vram_bytes >= 14 * 2**30:
        return (0, 1) if width * height <= MAX_FULL_PIXELS else (1024, 2)
    if vram_bytes >= 7.5 * 2**30:  # 8 GB cards report slightly under 8 GiB
        return 512, 2
    return 256, 1


def _forget_shapes(session_id: int) -> None:
    _WARM_SHAPES.difference_update([shape for shape in _WARM_SHAPES if shape[0] == session_id])


def _evict(key: tuple) -> None:
    session_id = id(_SESSIONS.pop(key))
    if session_id not in _USERS:
        _forget_shapes(session_id)


def _end_use(session_id: int) -> None:
    """Ends one use from _session(). Drop your own reference first, under the same _LOCK (ids are reused)."""
    with _LOCK:
        if _USERS.get(session_id, 0) > 1:
            _USERS[session_id] -= 1
        else:
            _USERS.pop(session_id, None)
            if all(id(s) != session_id for s in _SESSIONS.values()):
                _forget_shapes(session_id)
            _SLOT_FREE.notify_all()


def _session(path: str, device_id: int, cancel_event: threading.Event | None = None) -> Any:
    """The model's session, in use until _end_use(id(session)).

    Waits while max_sessions() others are in use: evicting one that a texture still holds frees nothing, and
    the next copy loads on top (7 loads, 7.8 GiB and a device reset in one RTX 2070 build). Textures for a loaded
    model go first, which saves reloads; a build has a fixed number of workers, so the waiting one's turn comes.
    """
    import onnxruntime as ort

    stamp = os.stat(path).st_mtime_ns
    key = (os.path.abspath(path), device_id, stamp)
    limit = max_sessions((best_adapter(device_id) or {}).get("vram_bytes", 0))
    with _LOCK:
        while True:
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("Operation cancelled by user")
            if _DISABLED:
                raise RuntimeError(f"DirectML is off after a device reset: {_DISABLED}")
            sess = _SESSIONS.pop(key, None)
            if sess is not None:
                _SESSIONS[key] = sess  # most recently used last
                _USERS[id(sess)] = _USERS.get(id(sess), 0) + 1
                return sess
            with _GPU_LOCK:
                for old in [k for k in _SESSIONS if k[:2] == key[:2]]:
                    _evict(old)
                for old in [k for k, s in _SESSIONS.items() if id(s) not in _USERS]:
                    if len({*map(id, _SESSIONS.values()), *_USERS}) < limit:
                        break
                    _evict(old)
            if len({*map(id, _SESSIONS.values()), *_USERS}) < limit:
                break
            _SLOT_FREE.wait(0.5)  # wakes by itself to see a cancel
        with _GPU_LOCK:
            opts = ort.SessionOptions()
            opts.enable_mem_pattern = False  # required by the DirectML EP
            opts.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
            opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
            opts.log_severity_level = 3
            sess = ort.InferenceSession(path, opts, providers=[("DmlExecutionProvider", {"device_id": device_id})])
            if "DmlExecutionProvider" not in sess.get_providers():
                raise RuntimeError("DirectML provider unavailable")
            _forget_shapes(id(sess))  # ids are reused
            _SESSIONS[key] = sess
            _USERS[id(sess)] = 1
            return sess


def _cpu_session(model_name, models_dir, e_cores_only=True):
    import onnxruntime as ort
    from textures.scripts.hw_compute import detect_cpu_topology

    path = model_path(model_name, models_dir)
    with _LOCK:
        key = (path, e_cores_only, os.stat(path).st_mtime_ns)
        if key not in _CPU_SESSIONS:
            for old in list(_CPU_SESSIONS):
                if old[0] == path and old[2] != key[2]:
                    del _CPU_SESSIONS[old]
            opts = ort.SessionOptions()
            cores = detect_cpu_topology()["e_cores"] if e_cores_only else []
            opts.intra_op_num_threads = min(8, len(cores) or os.cpu_count() or 1)
            if cores and opts.intra_op_num_threads > 1:
                affinity = ";".join(str(c + 1) for c in cores[1:opts.intra_op_num_threads])
                opts.add_session_config_entry("session.intra_op_thread_affinities", affinity)
            _CPU_SESSIONS[key] = ort.InferenceSession(path, opts, providers=["CPUExecutionProvider"])
        return _CPU_SESSIONS[key]


def release_sessions() -> None:
    """Drops every cached session so DirectML frees its VRAM."""
    with _LOCK:
        with _GPU_LOCK:
            _SESSIONS.clear()
            _CPU_SESSIONS.clear()
            _WARM_SHAPES.clear()


def _is_device_lost(exc: BaseException) -> bool:
    """Reset/hung/removed device; a removal caused by running out of VRAM counts as an allocation failure."""
    text = str(exc).lower()
    return any(tok in text for tok in _DEVICE_LOST_TOKENS) and not _is_alloc_failure(exc)


def _disable(exc: BaseException) -> None:
    global _DISABLED
    with _LOCK:
        if not _DISABLED:
            _DISABLED = str(exc).splitlines()[0][:200] or type(exc).__name__
            print(f"      [WARN] The graphics card was reset during DirectML upscaling; "
                  f"using CPU until the app restarts. ({_DISABLED})")


def _is_alloc_failure(exc: BaseException) -> bool:
    text = str(exc).lower()
    return any(tok in text for tok in ("8007000e", "out of memory", "outofmemory", "failed to allocate", "e_outofmemory"))


def _is_flat_output(out: "np.ndarray", inp: "np.ndarray") -> bool:
    """Non-flat uint8 NHWC input that came back as a single colour (driver/precision fault)."""
    import numpy as np

    first = out.reshape(-1, 3)[0]
    if np.any(out[::61, ::67] != first):  # cheap exact early-out for the normal case
        return False
    return bool(np.any(inp != inp.reshape(-1, 3)[0])) and bool(np.all(out == first))


def _infer(sess: Any, inp: "np.ndarray", cpu_fallback: Any) -> tuple["np.ndarray", float | None]:
    """(output, seconds); seconds is None on the first run of a shape, which includes shader compilation."""
    shape = (id(sess), inp.shape)
    with _GPU_LOCK:
        t0 = time.perf_counter()
        res = sess.run(None, {"input": inp})[0]
        elapsed = time.perf_counter() - t0
    with _LOCK:
        warm = shape in _WARM_SHAPES
        _WARM_SHAPES.add(shape)
    for i in range(res.shape[0]):
        if _is_flat_output(res[i], inp[i]):
            res[i] = cpu_fallback().run(None, {"input": inp[i : i + 1]})[0][0]
            if _is_flat_output(res[i], inp[i]):
                raise RuntimeError("DirectML produced flat degenerate output")
    return res, (elapsed if warm else None)


_PROGRESS = threading.local()


@contextmanager
def tile_progress(callback):
    """Report this thread's upscales as callback(fraction of tiles done)."""
    previous = getattr(_PROGRESS, "callback", None)
    _PROGRESS.callback = callback
    try:
        yield
    finally:
        _PROGRESS.callback = previous


def _run_tiles(
    sess: Any,
    padded: "np.ndarray",
    out_arr: "np.ndarray",
    tasks: list[tuple[int, int, int, int]],
    tile_hw: tuple[int, int],
    pad: int,
    batch: int,
    cpu_fallback: Any,
    cancel_event: threading.Event | None,
) -> float:
    """Fills out_arr; returns the slowest warm batch in seconds (0 when every shape was new)."""
    import numpy as np

    th, tw = tile_hw
    p = pad * SCALE
    slowest = 0.0
    for start in range(0, len(tasks), batch):
        if cancel_event is not None and cancel_event.is_set():
            raise InterruptedError("Operation cancelled by user")
        chunk = tasks[start : start + batch]
        inp = np.stack([padded[y : y + th + 2 * pad, x : x + tw + 2 * pad] for y, x, _, _ in chunk])
        if cpu_fallback is None:
            res, secs = sess.run(None, {"input": inp})[0], None
        else:
            res, secs = _infer(sess, inp, cpu_fallback)
        slowest = max(slowest, secs or 0.0)
        for i, (y, x, vh, vw) in enumerate(chunk):
            out_arr[y * SCALE : (y + vh) * SCALE, x * SCALE : (x + vw) * SCALE] = res[i, p : p + vh * SCALE, p : p + vw * SCALE]
        # Release this batch before allocating the next input and 4x output.
        del res, inp
        callback = getattr(_PROGRESS, "callback", None)
        if callback is not None:
            callback((start + len(chunk)) / len(tasks))
    return slowest


def _tiles(arr, tile, pad, wrap):
    import numpy as np

    h, w = arr.shape[:2]
    mode = "wrap" if wrap else "reflect"
    t = tile if tile and tile < max(h, w) else 0
    if not t and h * w > MAX_FULL_PIXELS:
        t = max(MIN_TILE, int(MAX_FULL_PIXELS**0.5))
    th, tw = (min(t, h), min(t, w)) if t else (h, w)
    pad_eff = pad if (t or wrap) else 0
    if mode == "reflect" and pad_eff >= min(h, w):
        mode = "edge"
    ny, nx = -(-h // th), -(-w // tw)
    padded = arr
    if pad_eff or ny * th != h or nx * tw != w:
        padded = np.pad(arr, ((pad_eff, pad_eff + ny * th - h), (pad_eff, pad_eff + nx * tw - w), (0, 0)), mode=mode)
    tasks = [(y, x, min(th, h - y), min(tw, w - x)) for y in range(0, h, th) for x in range(0, w, tw)]
    return padded, tasks, th, tw, pad_eff


def upscale_rgb_cpu(rgb_im, model_name, *, tile_size=256, pad=TILE_PAD, wrap=False,
                    e_cores_only=True, models_dir=ONNX_MODELS_DIR, cancel_event=None):
    import numpy as np
    from PIL import Image
    from textures.scripts.hw_compute import pin_current_thread_ecores

    if cancel_event is not None and cancel_event.is_set():
        raise InterruptedError("Operation cancelled by user")
    pin_current_thread_ecores(e_cores_only)
    sess = _cpu_session(model_name, models_dir, e_cores_only)
    arr = np.asarray(rgb_im.convert("RGB"))
    h, w = arr.shape[:2]
    out = np.empty((h * SCALE, w * SCALE, 3), dtype=np.uint8)
    padded, tasks, th, tw, pad = _tiles(arr, tile_size, pad, wrap)
    _run_tiles(sess, padded, out, tasks, (th, tw), pad, 1, None, cancel_event)
    return Image.fromarray(out)


def upscale_rgb_dml(
    rgb_im: Image.Image,
    model_name: str,
    *,
    gpu_id=None,
    tile_size: int | None = None,
    batch_size: int | None = None,
    pad: int = TILE_PAD,
    wrap: bool = False,
    models_dir: str = ONNX_MODELS_DIR,
    cancel_event: threading.Event | None = None,
) -> Image.Image:
    """Upscales an RGB image 4x on DirectML. tile_size/batch_size None (or 0 batch) = VRAM plan.

    Raises RuntimeError when this card fails its self-test or the device is lost (callers fall back).
    """
    import numpy as np
    from PIL import Image

    if cancel_event is not None and cancel_event.is_set():
        raise InterruptedError("Operation cancelled by user")
    adapter = best_adapter(gpu_id)
    if adapter is None:
        raise RuntimeError("No compatible graphics adapter")
    device_id = adapter["index"]
    path = model_path(model_name, models_dir)
    if not os.path.isfile(path):
        raise FileNotFoundError(f"ONNX model not found: {path}")
    if _DISABLED:
        raise RuntimeError(f"DirectML is off after a device reset: {_DISABLED}")
    try:
        verdict = verify(model_name, models_dir, gpu_id, cancel_event)
    except Exception as exc:
        if _is_device_lost(exc):
            release_sessions()
            _disable(exc)
        raise
    if not verdict["ok"]:
        raise RuntimeError(f"DirectML failed its accuracy check for {model_name} ({verdict['max_diff']}/255)")
    sess = None
    try:
        arr = np.asarray(rgb_im.convert("RGB"), dtype=np.uint8)
        h, w = arr.shape[:2]
        plan_tile, plan_batch = plan_tiling(model_name, w, h, adapter["vram_bytes"] if adapter else 0)
        batch = max(1, plan_batch if not batch_size else batch_size)
        if tile_size is None:
            tile = fit_tile(plan_tile, batch, float(verdict.get("ms") or 0))
            cap = _TILE_CAP.get(model_name)
            if cap and (not tile or tile > cap):
                tile = cap
        else:
            tile = tile_size
        out_arr = np.empty((h * SCALE, w * SCALE, 3), dtype=np.uint8)
        cpu_fallback = lambda: _cpu_session(model_name, models_dir)  # noqa: E731

        while True:
            padded, tasks, th, tw, pad_eff = _tiles(arr, tile, pad, wrap)
            if sess is None:
                sess = _session(path, device_id, cancel_event)
            try:
                slowest = _run_tiles(sess, padded, out_arr, tasks, (th, tw), pad_eff, batch, cpu_fallback, cancel_event)
                if slowest > BATCH_BUDGET_S and max(th, tw) > MIN_TILE and tile_size is None:
                    with _LOCK:
                        _TILE_CAP[model_name] = max(MIN_TILE, max(th, tw) // 2)
                    print(f"      [WARN] DirectML batch took {slowest:.2f} s; {model_name} uses "
                          f"{_TILE_CAP[model_name]} px tiles from now on")
                return Image.fromarray(out_arr, "RGB")
            except InterruptedError:
                raise
            except Exception as exc:
                release_sessions()  # a removed/reset device leaves every cached session unusable
                if _is_device_lost(exc):
                    _disable(exc)
                    raise
                if not _is_alloc_failure(exc):
                    raise
                if batch > 1:
                    batch = 1
                elif max(th, tw) > MIN_TILE:
                    tile = max(MIN_TILE, max(th, tw) // 2)
                else:
                    raise
                print(f"      [WARN] DirectML allocation failed; retrying with tile={tile} batch={batch}")
            # Outside the except block: the exception's traceback also holds the session.
            with _LOCK:
                with _GPU_LOCK:
                    used, sess = id(sess), None
                _end_use(used)
    except BaseException as exc:
        # The caller may do the whole CPU upscale while it handles this; the traceback must not keep the session.
        traceback.clear_frames(exc.__traceback__)
        raise
    finally:
        if sess is not None:
            with _LOCK:
                with _GPU_LOCK:
                    used, sess = id(sess), None
                _end_use(used)
