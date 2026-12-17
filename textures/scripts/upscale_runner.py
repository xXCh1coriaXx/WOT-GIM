from __future__ import annotations

import os

import tempfile
import threading
from typing import TYPE_CHECKING, Optional

if TYPE_CHECKING:
    from PIL import Image

from textures.scripts.hw_compute import (
    run_subprocess_ecore,
)





from textures.scripts.dds_pipeline import (
    BuildCancelled,
    _check_cancel,
    DEFAULT_CACHE_DIR,
)


try:
    from textures.scripts import ov_upscaler
except ImportError:
    ov_upscaler = None

try:
    from textures.scripts import dml_upscaler
except ImportError:
    dml_upscaler = None

_NCNN_LOCK = threading.Lock()

def _has_realesrgan_model(esr_path: str, model_name: str) -> bool:
    """Returns True if the NCNN .bin (and .param) model files exist beside realesrgan-ncnn-vulkan.exe."""
    if not esr_path:
        return False
    models_dir = os.path.join(os.path.dirname(esr_path), "models")
    return (
        os.path.isfile(os.path.join(models_dir, f"{model_name}.bin"))
        and os.path.isfile(os.path.join(models_dir, f"{model_name}.param"))
    )


def _openvino_importable() -> bool:
    try:
        import openvino  # noqa: F401
        return True
    except Exception:
        return False


def _has_ai_model(esr_path: str, model_name: str, use_npu: bool = True) -> bool:
    """Returns True if model_name is available via DirectML, OpenVINO or NCNN."""
    if _has_realesrgan_model(esr_path, model_name):
        return True
    if dml_upscaler is not None and dml_upscaler.can_run(model_name):
        return True
    if ov_upscaler is not None:
        try:
            if ov_upscaler.has_openvino_model(model_name) and _openvino_importable():
                return True
        except Exception:
            pass
    return False


def _run_realesrgan_rgb(
    rgb_im: Image.Image,
    esr_path: str,
    model: str,
    scale: str,
    tile_size: int = 256,
    work_dir: Optional[str] = None,
    tag: str = "img",
    gpu_id: int = 0,
    e_cores_only: bool = True,
) -> Image.Image:
    """Runs realesrgan-ncnn-vulkan.exe on an RGB image with explicit GPU ID and tile-size fallback."""
    import numpy as np
    from PIL import Image

    owned_tmp: Optional[tempfile.TemporaryDirectory] = None
    if work_dir is None:
        os.makedirs(DEFAULT_CACHE_DIR, exist_ok=True)
        owned_tmp = tempfile.TemporaryDirectory(dir=DEFAULT_CACHE_DIR)
        actual_work_dir = owned_tmp.name
    else:
        actual_work_dir = work_dir

    rgb_only = rgb_im.convert("RGB")
    in_arr = np.asarray(rgb_only)
    in_is_nonflat = bool(np.any(in_arr != in_arr[0, 0]))
    in_png = os.path.join(actual_work_dir, f"{tag}_in.png")
    out_png = os.path.join(actual_work_dir, f"{tag}_out.png")
    rgb_only.save(in_png, format="PNG", compress_level=1)

    tile_candidates = [tile_size]
    for fallback_tile in (128, 64):
        if tile_size == 0 or (fallback_tile < tile_size and fallback_tile not in tile_candidates):
            tile_candidates.append(fallback_tile)

    def _run_once(t_sz: int) -> Image.Image:
        if os.path.isfile(out_png):
            try:
                os.remove(out_png)
            except OSError:
                pass
        cmd = [
            esr_path,
            "-i", in_png,
            "-o", out_png,
            "-n", model,
            "-s", str(scale),
            "-t", str(t_sz),
            "-g", str(gpu_id),
            "-j", "4:4:4",
            "-f", "png",
        ]
        res = run_subprocess_ecore(
            cmd,
            cwd=os.path.dirname(esr_path),
            e_cores_only=e_cores_only,
            text=True,
        )
        if res.returncode != 0 or not os.path.isfile(out_png):
            raise RuntimeError(
                f"Real-ESRGAN failed on {tag} (model={model}, tile={t_sz}, gpu={gpu_id}, exit {res.returncode}): "
                f"{res.stderr}\n{res.stdout}"
            )
        with Image.open(out_png) as f:
            out_im = f.convert("RGB")
        out_arr = np.asarray(out_im)
        if in_is_nonflat and bool(np.all(out_arr == out_arr[0, 0])):
            raise RuntimeError("Real-ESRGAN produced flat degenerate output (Intel Vulkan FP16 overflow)")
        return out_im

    last_err: Optional[RuntimeError] = None
    try:
        for idx, t_sz in enumerate(tile_candidates):
            try:
                return _run_once(t_sz)
            except RuntimeError as err:
                last_err = err
                if idx + 1 < len(tile_candidates):
                    print(f"      [WARN] Real-ESRGAN tile={t_sz} failed on {tag}; retrying with tile={tile_candidates[idx + 1]}...")
        assert last_err is not None
        raise last_err
    finally:
        for p in (in_png, out_png):
            if os.path.isfile(p):
                try:
                    os.remove(p)
                except OSError:
                    pass
        if owned_tmp is not None:
            owned_tmp.cleanup()


def _run_realesrgan_rgb_tileable(
    rgb_im: Image.Image,
    esr_path: str,
    model: str,
    scale: str = "4",
    pad_px: int = 16,
    tile_size: int = 256,
    work_dir: Optional[str] = None,
    tag: str = "img",
    gpu_id: int = 0,
    e_cores_only: bool = True,
) -> Image.Image:
    """Wrap-pads an RGB tile texture before Real-ESRGAN upscaling and crops margins for seamless UV tiling."""
    import numpy as np
    from PIL import Image

    if pad_px <= 0:
        return _run_realesrgan_rgb(
            rgb_im, esr_path, model, scale, tile_size, work_dir, tag, gpu_id=gpu_id, e_cores_only=e_cores_only
        )
    arr = np.asarray(rgb_im.convert("RGB"))
    padded_arr = np.pad(arr, ((pad_px, pad_px), (pad_px, pad_px), (0, 0)), mode="wrap")
    padded_im = Image.fromarray(padded_arr, "RGB")
    up_padded = _run_realesrgan_rgb(
        padded_im, esr_path, model, scale, tile_size, work_dir, tag, gpu_id=gpu_id, e_cores_only=e_cores_only
    )
    crop_px = pad_px * int(scale)
    return up_padded.crop((crop_px, crop_px, up_padded.width - crop_px, up_padded.height - crop_px))


def _has_openvino_gpu() -> bool:
    """True when OpenVINO drives a GPU (Intel iGPU/Arc or AMD dGPU), so NCNN is not needed for it."""
    if ov_upscaler is None:
        return False
    try:
        return any(d.startswith("GPU") for d in ov_upscaler.discover_accelerators(include_cpu=False))
    except Exception:
        return False


def _has_non_intel_openvino_gpu() -> bool:
    """True when OpenVINO's GPU is non-Intel (e.g. AMD OpenCL where Vulkan NCNN FP16 is faster on heavy models)."""
    if ov_upscaler is None:
        return False
    try:
        return bool(ov_upscaler.has_non_intel_openvino_gpu())
    except Exception:
        return False


def _has_openvino_npu() -> bool:
    """True when OpenVINO exposes an Intel NPU device."""
    if ov_upscaler is None:
        return False
    try:
        return bool(ov_upscaler.has_openvino_npu())
    except Exception:
        return False


def effective_texture_compute_mode(compute_mode: str, use_npu: bool) -> str:
    mode = "+".join(part.strip().lower() for part in (compute_mode or "auto").split("+") if part.strip()) or "auto"
    if use_npu:
        return mode
    if mode == "auto":
        return "auto-no-npu"
    return "+".join(part for part in mode.split("+") if part != "npu") or "gpu"


def _should_use_dml(model: str, compute_mode: str, gpu_id: int) -> bool:
    """DirectML owns discrete-GPU inference whenever the GPU is allowed and the ONNX model exists."""
    if dml_upscaler is None or gpu_id < 0:
        return False
    mode = (compute_mode or "auto").strip().lower()
    if not (mode.startswith("auto") or "gpu" in mode.split("+")):
        return False
    try:
        return dml_upscaler.can_run(model)
    except Exception:
        return False


def _should_use_openvino(model: str, esr_path: str, use_npu: bool, compute_mode: str) -> bool:
    """Decides whether to route AI upscaling to OpenVINO vs Vulkan NCNN."""
    if ov_upscaler is None or not ov_upscaler.has_openvino_model(model):
        return False
    mode = (compute_mode or "auto").strip().lower()
    if not use_npu and mode == "npu":
        return False
    if mode in ("cpu", "npu", "npu+cpu", "cpu+npu"):
        return True
    if mode in ("gpu", "auto-no-npu") and not _has_openvino_gpu():
        if esr_path and os.path.isfile(esr_path) and _has_realesrgan_model(esr_path, model):
            return False
    if ov_upscaler.has_hardware_accelerator():
        return True
    if esr_path and os.path.isfile(esr_path) and _has_realesrgan_model(esr_path, model):
        return False
    return True


def _run_ncnn_locked(
    rgb_im: Image.Image,
    esr_path: str,
    model: str,
    *,
    scale: str,
    pad_px: int,
    tile_size: int,
    work_dir: Optional[str],
    tag: str,
    gpu_id: int,
    e_cores_only: bool,
) -> Image.Image:
    if pad_px > 0:
        return _run_realesrgan_rgb_tileable(
            rgb_im,
            esr_path,
            model,
            scale=scale,
            pad_px=pad_px,
            tile_size=tile_size,
            work_dir=work_dir,
            tag=tag,
            gpu_id=gpu_id,
            e_cores_only=e_cores_only,
        )
    return _run_realesrgan_rgb(
        rgb_im,
        esr_path,
        model,
        scale=scale,
        tile_size=tile_size,
        work_dir=work_dir,
        tag=tag,
        gpu_id=gpu_id,
        e_cores_only=e_cores_only,
    )


# Per-tile context for OpenVINO tiles. 16 px is below the receptive field of SPAN/Compact
# models and can leave faint grid seams every tile step; 24 px costs ~16% more tiles.
OV_TILE_PAD = 24

_OV_INFLIGHT_LOCK = threading.Lock()
_OV_INFLIGHT = 0


def _upscale_rgb(
    rgb_im: Image.Image,
    esr_path: str,
    model: str,
    scale: str = "4",
    tile_size: int = 256,
    work_dir: Optional[str] = None,
    tag: str = "img",
    gpu_id: int = 0,
    wrap: bool = False,
    pad_px: int = 16,
    e_cores_only: bool = True,
    use_npu: bool = True,
    compute_mode: str = "auto",
    cancel_event: Optional[threading.Event] = None,
) -> Image.Image:
    """Routes RGB AI upscaling: DirectML on a discrete GPU, else OpenVINO (NPU/iGPU/CPU) and Vulkan NCNN."""
    global _OV_INFLIGHT
    _check_cancel(cancel_event)
    compute_mode = effective_texture_compute_mode(compute_mode, use_npu)
    mode = compute_mode
    if _should_use_dml(model, mode, gpu_id):
        try:
            return dml_upscaler.upscale_rgb_dml(
                rgb_im, model, wrap=wrap, pad=max(pad_px, dml_upscaler.TILE_PAD), cancel_event=cancel_event
            )
        except InterruptedError as exc:
            raise BuildCancelled(str(exc)) from exc
        except Exception as exc:
            print(f"      [WARN] DirectML failed on {tag} ({exc}); falling back to OpenVINO/NCNN.")
    use_ov = _should_use_openvino(model, esr_path, use_npu, compute_mode)
    has_ncnn = bool(esr_path and os.path.isfile(esr_path) and _has_realesrgan_model(esr_path, model))
    if not use_ov and mode in ("cpu", "npu", "npu+cpu", "cpu+npu"):
        raise RuntimeError(f"Model {model} is unavailable for compute mode {mode}")

    # Heavy normal-map RRDB models run ~2x faster on AMD dGPU via Vulkan NCNN FP16 than AMD OpenCL FP32;
    # when NPU is also active, overflow concurrent textures onto NPU/CPU while Vulkan owns the dGPU.
    if model.startswith("4x-Normal") and has_ncnn and _has_non_intel_openvino_gpu():
        has_npu = _has_openvino_npu()
        multi_modes = ("auto", "gpu+npu", "npu+gpu", "gpu+npu+cpu", "cpu+gpu+npu")
        if mode in ("gpu", "auto-no-npu") or (mode in multi_modes and not has_npu):
            with _NCNN_LOCK:
                return _run_ncnn_locked(
                    rgb_im,
                    esr_path,
                    model,
                    scale=scale,
                    pad_px=(pad_px if wrap else 0),
                    tile_size=tile_size,
                    work_dir=work_dir,
                    tag=tag,
                    gpu_id=gpu_id,
                    e_cores_only=e_cores_only,
                )
        if mode in multi_modes and has_npu:
            if _NCNN_LOCK.acquire(blocking=False):
                try:
                    return _run_ncnn_locked(
                        rgb_im,
                        esr_path,
                        model,
                        scale=scale,
                        pad_px=(pad_px if wrap else 0),
                        tile_size=tile_size,
                        work_dir=work_dir,
                        tag=tag,
                        gpu_id=gpu_id,
                        e_cores_only=e_cores_only,
                    )
                finally:
                    _NCNN_LOCK.release()
            ov_mode = "npu+cpu" if "cpu" in mode else "npu"
            with _OV_INFLIGHT_LOCK:
                _OV_INFLIGHT += 1
            try:
                return ov_upscaler.upscale_rgb_openvino(
                    rgb_im,
                    model_name=model,
                    compute_mode=ov_mode,
                    tile_size=tile_size,
                    pad=max(pad_px, OV_TILE_PAD),
                    wrap=wrap,
                    e_cores_only=e_cores_only,
                    cancel_event=cancel_event,
                )
            except InterruptedError as exc:
                raise BuildCancelled(str(exc)) from exc
            finally:
                with _OV_INFLIGHT_LOCK:
                    _OV_INFLIGHT -= 1

    # Dual-accelerator fan-out: when OpenVINO NPU is already busy with another texture and has no GPU
    # of its own, opportunistically offload a concurrent texture to the dGPU via Vulkan NCNN.
    with _OV_INFLIGHT_LOCK:
        ov_busy = _OV_INFLIGHT > 0
    if (
        use_ov
        and ov_busy
        and has_ncnn
        and mode in ("auto", "gpu+npu", "npu+gpu", "gpu+npu+cpu", "cpu+gpu+npu")
        and not _has_openvino_gpu()
        and _NCNN_LOCK.acquire(blocking=False)
    ):
        try:
            return _run_ncnn_locked(
                rgb_im,
                esr_path,
                model,
                scale=scale,
                pad_px=(pad_px if wrap else 0),
                tile_size=tile_size,
                work_dir=work_dir,
                tag=tag,
                gpu_id=gpu_id,
                e_cores_only=e_cores_only,
            )
        finally:
            _NCNN_LOCK.release()

    if use_ov:
        with _OV_INFLIGHT_LOCK:
            _OV_INFLIGHT += 1
        try:
            return ov_upscaler.upscale_rgb_openvino(
                rgb_im,
                model_name=model,
                compute_mode=compute_mode,
                tile_size=tile_size,
                pad=max(pad_px, OV_TILE_PAD),
                wrap=wrap,
                e_cores_only=e_cores_only,
                cancel_event=cancel_event,
            )
        except InterruptedError as exc:
            raise BuildCancelled(str(exc)) from exc
        finally:
            with _OV_INFLIGHT_LOCK:
                _OV_INFLIGHT -= 1
    with _NCNN_LOCK:
        return _run_ncnn_locked(
            rgb_im,
            esr_path,
            model,
            scale=scale,
            pad_px=(pad_px if wrap else 0),
            tile_size=tile_size,
            work_dir=work_dir,
            tag=tag,
            gpu_id=gpu_id,
            e_cores_only=e_cores_only,
        )
