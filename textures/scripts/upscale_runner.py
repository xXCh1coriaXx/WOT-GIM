"""Route fixed texture models to the selected inference provider or local filter."""
from textures.scripts import dml_upscaler
from textures.scripts.dds_pipeline import BuildCancelled, _check_cancel


def effective_texture_compute_mode(compute_mode):
    if compute_mode in ("cpu", "npu", "npu+cpu"):
        return "cpu"
    return "gpu" if compute_mode == "gpu" else "auto"


def _upscale_rgb(rgb_im, model, *, scale=2, gpu_id=0, wrap=False, e_cores_only=True,
                 compute_mode="auto", cancel_event=None):
    _check_cancel(cancel_event)
    if model in ("fast", "lanczos"):
        from textures.scripts.fast_upscaler import upscale_rgb_fast

        return upscale_rgb_fast(rgb_im, scale, wrap=wrap, sharpen=model == "fast")
    mode = effective_texture_compute_mode(compute_mode)
    try:
        if mode != "cpu":
            try:
                return dml_upscaler.upscale_rgb_dml(
                    rgb_im, model, gpu_id=gpu_id if mode == "gpu" else None,
                    wrap=wrap, cancel_event=cancel_event)
            except InterruptedError:
                raise
            except Exception as exc:
                if mode == "gpu":
                    raise
                print(f"      [WARN] Graphics card unavailable, using CPU ({exc})")
        return dml_upscaler.upscale_rgb_cpu(
            rgb_im, model, wrap=wrap, e_cores_only=e_cores_only, cancel_event=cancel_event)
    except InterruptedError as exc:
        raise BuildCancelled(str(exc)) from exc
    except (ImportError, FileNotFoundError):
        dml_upscaler.require_runtime(model)  # says what to do when that is why
        raise
