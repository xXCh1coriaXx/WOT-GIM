"""Headless JSON-lines worker CLI for WOT G.I.M heavy tasks and hardware probes.

Usage:
    python -m unified.worker [--config <path>] <subcommand> [options]

Subcommands:
    probe-compute   Probe graphics and CPU devices in a short-lived child process
    apply-core      Build and sync core/tanks/camos/attachments/replay_studio/native
    build           Build a specific target (all, core, camos, replay_studio, attachments, <tank_key>)
    verify          Run unified verification suite
    stock           Restore stock game files and remove WOT G.I.M packages
    setup-run       Execute one setup_assistant action (tools, directml, models, renderdoc)
    migrate         Migrate storage folders and update config.json

Stdout emits strict UTF-8 JSON-lines (`progress`, `log`, `result`, `error`); inner prints are
captured as `log` events. Send `{"cmd":"cancel"}\\n` on stdin or SIGINT to cancel.
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import signal
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

from textures.scripts import app_paths, hw_compute
from textures.scripts.dml_upscaler import configured_gpu_id
from textures.scripts.wot_discovery import DEFAULT_CONFIG_PATH, load_config
from unified.core.errors import GimError


class _JsonLineEmitter:
    """Thread-safe JSON-lines emitter writing exclusively to the original stdout."""

    def __init__(self, out_stream: Any) -> None:
        self._out = out_stream
        self._lock = threading.Lock()

    def emit(self, event: str, **payload: Any) -> None:
        record = {"v": 1, "event": event, **payload}
        line = json.dumps(record, ensure_ascii=False, default=str) + "\n"
        with self._lock:
            self._out.write(line)
            self._out.flush()


class _LogStream:
    """Line-buffered stream wrapper forwarding prints into JSON-lines `log` events."""

    def __init__(self, emitter: _JsonLineEmitter, default_level: str = "info") -> None:
        self._emitter = emitter
        self._default_level = default_level
        self._tails: dict[threading.Thread, str] = {}
        self._lock = threading.Lock()

    @staticmethod
    def _infer_level(line: str, default_level: str) -> str:
        upper = line.lstrip().upper()
        if upper.startswith(("[FAIL]", "[ERROR]")):
            return "err"
        if upper.startswith(("[WARN]", "[CANCEL")):
            return "warn"
        return default_level

    def write(self, data: str) -> int:
        if not data:
            return 0
        writer = threading.current_thread()
        with self._lock:
            lines = (self._tails.pop(writer, "") + data).split("\n")
            tail = lines.pop()
            if tail:
                self._tails[writer] = tail
        for line in lines:
            stripped = line.rstrip("\r")
            if stripped:
                self._emitter.emit("log", line=stripped, level=self._infer_level(stripped, self._default_level))
        return len(data)

    def flush(self) -> None:
        with self._lock:
            tails, self._tails = self._tails, {}
        for fragment in tails.values():
            tail = fragment.strip()
            if tail:
                self._emitter.emit("log", line=tail, level=self._infer_level(tail, self._default_level))


def _make_progress_cb(
    emitter: _JsonLineEmitter,
    default_target: str | None,
    default_stage: str,
    job_id: int | None = None,
) -> Callable[[dict[str, Any]], None]:
    last_lock = threading.Lock()
    last_state: list[Any] = [None, 0.0]

    def _cb(ev: dict[str, Any]) -> None:
        cur = int(ev.get("current", 0))
        tot = int(ev.get("total", 0))
        pct = int(round((cur / tot) * 100)) if tot > 0 else 0
        if "fraction" in ev:
            pct = int(round(min(1.0, max(0.0, float(ev["fraction"]))) * 100))
        msg = str(ev.get("message", default_stage))
        tank = ev.get("tank")
        tank_val = str(tank) if tank else None
        stage = str(ev.get("phase") or default_stage)
        target = ev.get("target") if "target" in ev else default_target
        sig = (target, pct, msg, stage, tank_val)
        now = time.monotonic()
        with last_lock:
            prev = last_state[0]
            tank_changed = prev is not None and prev[4] != tank_val
            if sig == prev or (cur < tot and now - last_state[1] < 0.05 and not tank_changed):
                return
            last_state[0] = sig
            last_state[1] = now
        emitter.emit(
            "progress",
            job_id=job_id,
            target=target,
            stage=stage,
            current=cur,
            total=tot,
            percent=pct,
            message=msg,
            tank=tank_val,
            **{k: ev[k] for k in ("texture_stage", "cache_hits", "elapsed_s", "eta_s") if k in ev},
        )

    return _cb


_STDIN_PAYLOAD_COMMANDS = frozenset({"inspector-action", "package-signatures", "engineering"})


def _install_cancellation(cancel_event: threading.Event, *, watch_stdin: bool = True) -> None:
    def _on_sig(_signum: int, _frame: Any) -> None:
        cancel_event.set()

    for sig_name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                signal.signal(sig, _on_sig)
            except (OSError, ValueError):
                pass

    if not watch_stdin:
        return

    stdin = sys.stdin
    if stdin is not None and not getattr(stdin, "isatty", lambda: True)():
        def _handle_line(raw: str) -> bool:
            text = raw.strip()
            if not text:
                return False
            if text.lower() == "cancel":
                cancel_event.set()
                return True
            try:
                msg = json.loads(text)
                if isinstance(msg, dict) and (msg.get("cmd") == "cancel" or msg.get("event") == "cancel"):
                    cancel_event.set()
                    return True
            except ValueError:
                pass
            return False

        def _watch_stdin() -> None:
            try:
                if os.name == "nt":
                    import ctypes
                    import ctypes.wintypes as wt
                    import msvcrt

                    fd = stdin.fileno()
                    handle = msvcrt.get_osfhandle(fd)
                    k32 = ctypes.windll.kernel32
                    k32.PeekNamedPipe.argtypes = [
                        wt.HANDLE, wt.LPVOID, wt.DWORD,
                        ctypes.POINTER(wt.DWORD), ctypes.POINTER(wt.DWORD), ctypes.POINTER(wt.DWORD),
                    ]
                    k32.PeekNamedPipe.restype = wt.BOOL
                    if k32.GetFileType(handle) == 3:  # FILE_TYPE_PIPE
                        avail = wt.DWORD()
                        buf = b""
                        while not cancel_event.is_set():
                            if not k32.PeekNamedPipe(handle, None, 0, None, ctypes.byref(avail), None):
                                break
                            if avail.value > 0:
                                chunk = os.read(fd, min(avail.value, 4096))
                                if not chunk:
                                    break
                                buf += chunk
                                while b"\n" in buf:
                                    line, buf = buf.split(b"\n", 1)
                                    if _handle_line(line.decode("utf-8", "replace")):
                                        return
                            else:
                                cancel_event.wait(0.05)
                        if buf and _handle_line(buf.decode("utf-8", "replace")):
                            return
                        return
                for raw in stdin:
                    if _handle_line(raw):
                        return
            except (OSError, ValueError):
                pass

        threading.Thread(target=_watch_stdin, daemon=True).start()


def _runtime_paths(cfg: dict[str, Any] | None) -> dict[str, Any]:

    default_cache = app_paths.CACHE_DIR
    resolved = app_paths.resolve_storage_paths(
        cfg,
        default_out_dir=app_paths.OUT_DIR,
        default_cache_dir=default_cache,
    )
    if os.path.normcase(os.path.abspath(resolved["cache_dir"])) == os.path.normcase(os.path.abspath(default_cache)):
        resolved["attachment_cache_dir"] = os.path.join(default_cache, "attachments")
    return resolved


def _run_probe_compute(args: argparse.Namespace, emitter: _JsonLineEmitter) -> int:
    if args.runtime_only:
        from unified.setup_assistant import directml_version

        data = {"installed": bool(directml_version())}
    else:
        cfg = load_config(args.config) if os.path.isfile(args.config) else {}
        data = hw_compute.detect_compute_devices(cfg.get("upscale_mode", "ai"), configured_gpu_id(cfg))
    emitter.emit("result", ok=True, message="ok", data=data)
    return 0


def _run_attachment_assets(args: argparse.Namespace, emitter: _JsonLineEmitter) -> int:
    """Attachment textures for the Rust host: it cannot follow prefab/visual references itself."""
    from unified.garage_sync.attachments import resolve_attachment_assets

    ids = [int(part) for part in str(args.ids).split(",") if part.strip().isdigit()]
    game_dir = load_config(args.config).get("game_dir") or ""
    keys = ("entry", "package", "width", "height", "format")
    data = {
        str(item_id): {"name": item["name"], "textures": [{k: tex.get(k) for k in keys} for tex in item["textures"]]}
        for item_id, item in resolve_attachment_assets(game_dir, ids).items()
    }
    emitter.emit("result", ok=True, message="ok", data=data)
    return 0


# The core build validates shaders on a Direct3D 11 WARP device; starting that while DirectML
# opens its GPU session (tanks, camouflages) can reset the graphics device, which stalled or
# crashed Apply (2026-12-17). The core takes seconds, so it runs alone and first.
_CORE_ALONE = {"exclusive": True}


def _max_parallel_subjobs(recommended_workers: int) -> int:
    """Cap concurrent tank/camo subjobs to 2 so GPU tails overlap without 3-way RAM/disk contention."""
    return min(2, max(1, int(recommended_workers) // 4))


def _error_code(err: BaseException) -> str:
    """The kind of failure, so the window can say what to do next."""
    if isinstance(err, GimError):
        return err.code
    if isinstance(err, OSError):
        return "io_error"
    if str(err).startswith("World of Tanks is running"):
        return "game_running"
    return "runtime_error"


def _failure_code(res: dict[str, Any]) -> str:
    codes = set(res["codes"])
    return codes.pop() if len(codes) == 1 else "runtime_error"


def _run_subjobs(
    subjobs: list[tuple],
    emitter: _JsonLineEmitter,
    cancel_event: threading.Event,
) -> dict[str, Any]:
    """Execute dependency-aware subjobs in parallel using a thread pool."""
    from textures.scripts.dds_pipeline import BuildCancelled

    recommended = hw_compute.detect_cpu_topology()["recommended_workers"]
    max_parallel = _max_parallel_subjobs(recommended)
    cond = threading.Condition()
    pending: list[dict[str, Any]] = []
    statuses: dict[str, str] = {}
    plan_jobs: list[dict[str, Any]] = []
    for idx, item in enumerate(subjobs, start=1):
        s_label, s_target, s_fn = item[:3]
        s_meta = dict(item[3]) if len(item) > 3 else {}
        pending.append({"id": idx, "label": s_label, "target": s_target, "fn": s_fn, "meta": s_meta})
        if s_target:
            statuses[s_target] = "queued"
        plan_jobs.append({
            "id": idx,
            "label": s_label,
            "target": s_target,
            "status": "queued",
            "percent": 0,
            "detail": "Queued",
            "tank": None,
        })
    if plan_jobs:
        emitter.emit("plan", jobs=plan_jobs)

    active_count = 0
    exclusive_running = False
    state: dict[str, Any] = {"data_cache_refreshed": False, "errors": [], "codes": [], "cancelled": False}

    def _execute(entry: dict[str, Any]) -> None:
        pcb = _make_progress_cb(emitter, entry["target"], entry["label"], job_id=entry["id"])
        emitter.emit("subjob", id=entry["id"], target=entry["target"], label=entry["label"], status="running", detail="Running...")
        try:
            emitter.emit("log", line=f"[JOB] Starting: {entry['label']}", level="info")
            res = entry["fn"](pcb, cancel_event)
        except BuildCancelled:
            with cond:
                if entry["target"]:
                    statuses[entry["target"]] = "cancelled"
                state["cancelled"] = True
            emitter.emit("subjob", id=entry["id"], target=entry["target"], label=entry["label"], status="cancelled", detail="Cancelled")
        except Exception as err:
            emitter.emit("log", line=f"[ERROR] {err}", level="err")
            with cond:
                if entry["target"]:
                    statuses[entry["target"]] = "error"
                state["errors"].append(str(err))
                state["codes"].append(_error_code(err))
            emitter.emit("subjob", id=entry["id"], target=entry["target"], label=entry["label"], status="error", detail=str(err))
        else:
            emitter.emit("subjob", id=entry["id"], target=entry["target"], label=entry["label"], status="done", percent=100, detail="Done")
            with cond:
                if entry["target"]:
                    statuses[entry["target"]] = "done"
                if isinstance(res, dict) and res.get("data_cache_refreshed") is True:
                    state["data_cache_refreshed"] = True

    fatal: list[BaseException] = []

    def _run_one(entry: dict[str, Any]) -> None:
        nonlocal active_count, exclusive_running
        try:
            _execute(entry)
        except BaseException as exc:
            with cond:
                fatal.append(exc)
                cancel_event.set()
        finally:
            with cond:
                active_count -= 1
                if entry["meta"].get("exclusive", False):
                    exclusive_running = False
                cond.notify_all()

    with ThreadPoolExecutor(max_workers=max_parallel) as pool:
        while True:
            to_launch: list[dict[str, Any]] = []
            with cond:
                if fatal:
                    raise fatal[0]
                if cancel_event.is_set():
                    pending.clear()
                before = len(pending)
                idx = 0
                while idx < len(pending):
                    cand = pending[idx]
                    deps = cand["meta"].get("depends_on", ())
                    if any(statuses.get(d) in ("error", "cancelled", "skipped") for d in deps):
                        pending.pop(idx)
                        if cand["target"]:
                            statuses[cand["target"]] = "skipped"
                        emitter.emit("subjob", id=cand["id"], target=cand["target"], label=cand["label"], status="skipped", detail="Skipped due to earlier failure")
                        continue
                    if any(statuses.get(d) != "done" for d in deps):
                        idx += 1
                        continue
                    if exclusive_running:
                        break
                    is_excl = bool(cand["meta"].get("exclusive", False))
                    if is_excl and active_count > 0:
                        break
                    if not is_excl and active_count >= max_parallel:
                        break
                    pending.pop(idx)
                    active_count += 1
                    if is_excl:
                        exclusive_running = True
                    to_launch.append(cand)
                    if is_excl:
                        break
                done = not to_launch and not pending and active_count == 0
                if not to_launch and not done:
                    if active_count == 0:
                        if len(pending) < before:
                            continue
                        raise ValueError(f"Unresolvable subjob dependencies: {[job['target'] for job in pending]}")
                    cond.wait(timeout=0.1)
                    continue
            for entry in to_launch:
                pool.submit(_run_one, entry)
            if done:
                break

    return state


def _build_runtime(cfg: dict[str, Any], deployment: Any, explicit_mark: Any = None) -> dict[str, Any]:
    from textures.scripts.attachment_textures import build_attachment_wotmod
    from textures.scripts.build_mod import build_camos_wotmod, build_texture_wotmod
    from textures.scripts.wot_discovery import (
        DEFAULT_AM_MODEL, DEFAULT_ANM_MODEL, effective_attachment_scale, effective_camo_scale, resolve_camo_specs,
        selected_camo_paths,
    )
    from unified.unified_core import (
        build_camera_studio_wotmod,
        build_unified_core_wotmod,
        effective_compute_mode,
        resolve_albedo_tank_specs,
        resolve_selected_attachment_textures,
        selected_attachment_ids,
    )

    recommended = hw_compute.detect_cpu_topology()["recommended_workers"]
    max_parallel = _max_parallel_subjobs(recommended)

    def _load_rt() -> dict[str, Any]:
        deployment.require_current()
        fresh = copy.deepcopy(cfg)
        cm = str(fresh.get("compute_mode", "auto"))
        upscale_mode = fresh.get("upscale_mode", "ai")
        return {
            "cfg": fresh,
            "paths": _runtime_paths(fresh),
            "game_dir": deployment.game_dir,
            "mods_dir": deployment.mods_dir,
            "am_model": fresh.get("am_model", DEFAULT_AM_MODEL),
            "anm_model": fresh.get("anm_model", DEFAULT_ANM_MODEL),
            "gpu_id": configured_gpu_id(fresh),
            "e_cores_only": bool(fresh.get("e_cores_only", True)),
            "upscale_mode": upscale_mode,
            "compute_mode": cm,
            "attachment_compute_mode": effective_compute_mode(cm),
            "tank_badge_map": {t.get("key"): bool(t.get("mark_badges", False)) for t in fresh.get("tanks", []) if t.get("key")},
            "camo_mark": bool(explicit_mark) if explicit_mark is not None else bool(fresh.get("camo_mark_badges", False)),
        }

    def _balanced_cpu(n: int) -> int:
        if n <= 1:
            return 0
        return max(2, recommended // min(max_parallel, n))

    def _build_tank(t_key: str, pcb: Any, ce: threading.Event, cpu_workers: int = 0) -> None:
        rt = _load_rt()
        paths = rt["paths"]
        all_specs = resolve_albedo_tank_specs(rt["cfg"], rt["game_dir"], include_disabled=True)
        if t_key not in all_specs:
            raise ValueError(f"Unknown build target: {t_key}")
        spec = all_specs[t_key]
        mark = bool(explicit_mark) if explicit_mark is not None else rt["tank_badge_map"].get(t_key, False)
        build_texture_wotmod(
            tank_key=t_key, game_dir=rt["game_dir"], out_dir=paths["out_dir"], cache_dir=paths["cache_dir"],
            mark_badges=mark, rebuild_cache=False, am_model=rt["am_model"], anm_model=rt["anm_model"],
            gpu_id=rt["gpu_id"], tank_spec=spec, progress_cb=pcb, cancel_event=ce, e_cores_only=rt["e_cores_only"],
            upscale_mode=rt["upscale_mode"], compute_mode=rt["compute_mode"], cpu_workers=cpu_workers,
        )

    def _build_core(pcb: Any, ce: threading.Event) -> None:
        rt = _load_rt()
        build_unified_core_wotmod(rt["game_dir"], rt["cfg"], out_dir=rt["paths"]["out_dir"], progress_cb=pcb, cancel_event=ce)

    def _build_camos(pcb: Any, ce: threading.Event, cpu_workers: int = 0) -> None:
        rt = _load_rt()
        paths = rt["paths"]
        camos = selected_camo_paths(rt["cfg"])
        specs = resolve_camo_specs(rt["game_dir"], camos, effective_camo_scale(rt["cfg"]))
        if not specs:
            raise ValueError("Select at least one camouflage texture first")
        build_camos_wotmod(
            game_dir=rt["game_dir"], out_dir=paths["out_dir"], cache_dir=paths["cache_dir"],
            rebuild_cache=False, am_model=rt["am_model"], gpu_id=rt["gpu_id"],
            progress_cb=pcb, cancel_event=ce, e_cores_only=rt["e_cores_only"], upscale_mode=rt["upscale_mode"],
            compute_mode=rt["compute_mode"], camo_specs=specs, mark_badges=rt["camo_mark"], cpu_workers=cpu_workers,
        )

    def _build_attachments(pcb: Any, ce: threading.Event) -> None:
        rt = _load_rt()
        paths = rt["paths"]
        ids = selected_attachment_ids(rt["cfg"])
        if not ids:
            raise ValueError("Select at least one 3D attachment first")
        assets = resolve_selected_attachment_textures(rt["game_dir"], rt["cfg"])
        if not assets:
            raise ValueError("The selected 3D attachments are already part of your tank packages")
        build_attachment_wotmod(
            rt["game_dir"], paths["out_dir"], assets, upscale_mode=rt["upscale_mode"], compute_mode=rt["attachment_compute_mode"],
            e_cores_only=rt["e_cores_only"], progress_cb=pcb, cancel_event=ce, cache_dir=paths["attachment_cache_dir"],
            gpu_id=rt["gpu_id"], scale=effective_attachment_scale(rt["cfg"]),
        )

    def _build_replay_studio(pcb: Any, ce: threading.Event) -> None:
        rt = _load_rt()
        paths = rt["paths"]
        build_camera_studio_wotmod(paths["out_dir"], progress_cb=pcb, cancel_event=ce, game_dir=rt["game_dir"])

    return {
        "load_rt": _load_rt,
        "balanced_cpu": _balanced_cpu,
        "build_tank": _build_tank,
        "build_core": _build_core,
        "build_camos": _build_camos,
        "build_attachments": _build_attachments,
        "build_replay_studio": _build_replay_studio,
    }


def _run_apply_core(args: argparse.Namespace, emitter: _JsonLineEmitter, cancel_event: threading.Event) -> int:
    from textures.scripts.wot_discovery import CONFIG_IO_LOCK
    from textures.scripts.wot_lock import remove_stale_build_temp_files
    from unified.unified_core import (
        ClientDeploymentTarget,
        _any_native_enabled,
        apply_native_profile,
        ensure_unified_config,
        mutation_lock,
        normalize_shadows,
        plan_sync,
        resolve_albedo_tank_specs,
    )
    from unified.verify_unified import _inspect_native_shadow
    from unified.core.publish import deploy_subjob, plan_packages

    with CONFIG_IO_LOCK:
        cfg = ensure_unified_config(args.config)
    paths = _runtime_paths(cfg)
    out_dir = paths["out_dir"]
    deployment = ClientDeploymentTarget.capture(cfg["game_dir"])
    shadows_cfg = normalize_shadows(cfg.get("shadows"))
    native_st = _inspect_native_shadow(cfg["game_dir"], shadows_cfg)
    plan = plan_sync(cfg["game_dir"], out_dir, cfg, native_status=native_st)
    if not plan["valid"]:
        emitter.emit("error", message=f"World of Tanks isn't in the game folder: {cfg['game_dir']}", code="validation_error", cancelled=False)
        return 1

    apply_native_raw = args.apply_native
    do_native = bool(plan["native_apply"]) and (apply_native_raw is None or bool(apply_native_raw))
    if apply_native_raw and (native_st.get("needs_apply") or _any_native_enabled(shadows_cfg)) and native_st.get("blocked_reason"):
        emitter.emit("error", message=native_st["blocked_reason"], code="validation_error", cancelled=False)
        return 1

    blocker_keys = ("camos_error", "attachments_error", "replay_studio_error")
    blocked = "\n".join([*(plan[k] for k in blocker_keys if plan.get(k)), *plan.get("package_errors", [])])
    if plan["total_actions"] == 0 and not do_native:
        if blocked:
            emitter.emit("error", message=blocked, code="validation_error", cancelled=False)
            return 1
        reason = plan.get("native_blocked_reason") if apply_native_raw is None else None
        msg = f"Packages are up to date. Native options skipped: {reason}" if reason else "Everything is already up to date"
        emitter.emit("result", ok=True, already_synced=True, message=msg)
        return 0

    ops = _build_runtime(cfg, deployment)
    all_specs = resolve_albedo_tank_specs(cfg, cfg["game_dir"])
    # Build everything into out_dir first; the game is touched only by the final deploy step.
    subjobs: list[tuple] = []
    if plan["core_build"]:
        subjobs.append(("Graphics pack", "core", ops["build_core"], _CORE_ALONE))
    balanced = ops["balanced_cpu"](len(plan["tanks_build"]) + (1 if plan["camos_build"] else 0))
    for t_key in plan["tanks_build"]:
        t_label = all_specs[t_key].get("display_name") or t_key
        subjobs.append((t_label, t_key, lambda pcb, ce, k=t_key, cw=balanced: ops["build_tank"](k, pcb, ce, cpu_workers=cw)))
    if plan["camos_build"]:
        subjobs.append(("Camouflages", "camos", lambda pcb, ce, cw=balanced: ops["build_camos"](pcb, ce, cpu_workers=cw)))
    if plan.get("attachments_action") == "build":
        subjobs.append(("3D Attachments", "attachments", ops["build_attachments"], {"exclusive": True}))
    if plan.get("replay_studio_action") == "build":
        subjobs.append(("Camera Studio", "replay_studio", ops["build_replay_studio"], {"exclusive": True}))

    def _native() -> list[str]:
        rt = ops["load_rt"]()
        return apply_native_profile(rt["game_dir"], rt["cfg"], rt["paths"]["out_dir"])

    subjobs.append(deploy_subjob(
        deployment, out_dir, plan_packages(plan, out_dir, all_specs), plan=plan,
        depends_on=[item[1] for item in subjobs], native=_native if do_native else None,
    ))
    if blocked:
        def _report_blocked(_pcb: Any, _ce: threading.Event) -> None:
            raise RuntimeError(blocked)

        subjobs.append(("Blocked changes", None, _report_blocked, {"exclusive": True}))

    with mutation_lock(cfg["game_dir"], out_dir, paths["cache_dir"], paths.get("attachment_cache_dir", "")):
        remove_stale_build_temp_files(out_dir)
        res = _run_subjobs(subjobs, emitter, cancel_event)

    if res["cancelled"] or cancel_event.is_set():
        emitter.emit("error", message="Build cancelled", code="cancelled", cancelled=True)
        return 2
    if res["errors"]:
        msg = res["errors"][0] if len(set(res["errors"])) == 1 else "Some steps failed. The log has the details."
        emitter.emit("error", message=msg, code=_failure_code(res), cancelled=False)
        return 1
    emitter.emit("result", ok=True, already_synced=False, message="Applying to the game completed",
                 data_cache_refreshed=res["data_cache_refreshed"])
    return 0


def _run_build(args: argparse.Namespace, emitter: _JsonLineEmitter, cancel_event: threading.Event) -> int:
    from textures.scripts.wot_discovery import CONFIG_IO_LOCK, effective_camo_scale, resolve_camo_specs, selected_camo_paths
    from textures.scripts.wot_lock import remove_stale_build_temp_files
    from unified.unified_core import (
        ClientDeploymentTarget,
        attachment_package_status,
        ensure_unified_config,
        mutation_lock,
        resolve_albedo_tank_specs,
    )
    from unified.core.publish import deploy_subjob, plan_packages

    target = str(args.target or "all")
    with CONFIG_IO_LOCK:
        cfg = app_paths.edition_config(ensure_unified_config(args.config))
        deployment = ClientDeploymentTarget.capture(cfg["game_dir"])
        camo_paths = selected_camo_paths(cfg)
        if target == "camos" and not camo_paths:
            emitter.emit("error", message="Select at least one camouflage texture first", code="validation_error", cancelled=False)
            return 1
        should_build_camos = target == "camos" or (target == "all" and cfg.get("include_camos", True) and camo_paths)
        camo_specs = resolve_camo_specs(cfg["game_dir"], camo_paths, effective_camo_scale(cfg)) if should_build_camos else []

    ops = _build_runtime(cfg, deployment, explicit_mark=args.mark)
    paths = _runtime_paths(cfg)
    out_dir = paths["out_dir"]

    if target == "all":
        active_tanks = resolve_albedo_tank_specs(cfg, cfg["game_dir"])
        balanced = ops["balanced_cpu"](len(active_tanks) + (1 if camo_specs else 0))
        subjobs: list[tuple] = [("Graphics pack", "core", ops["build_core"], _CORE_ALONE)]
        for t_key, spec in active_tanks.items():
            t_label = spec.get("display_name") or t_key
            subjobs.append((t_label, t_key, lambda pcb, ce, k=t_key, cw=balanced: ops["build_tank"](k, pcb, ce, cpu_workers=cw)))
        if camo_specs:
            subjobs.append(("Camouflages", "camos", lambda pcb, ce, cw=balanced: ops["build_camos"](pcb, ce, cpu_workers=cw)))
        attachments = attachment_package_status(cfg["game_dir"], out_dir, "", cfg)
        if attachments["error"] or attachments["built"] or attachments["action"] == "build":  # not when tank packages hold them all
            subjobs.append(("3D Attachments", "attachments", ops["build_attachments"], {"exclusive": True}))
        if cfg.get("replay_cam_enabled", True):
            subjobs.append(("Camera Studio", "replay_studio", ops["build_replay_studio"], {"exclusive": True}))
    elif target == "core":
        subjobs = [("Graphics pack", "core", ops["build_core"], _CORE_ALONE)]
    elif target == "camos":
        subjobs = [("Camouflages", "camos", ops["build_camos"])]
    elif target == "replay_studio":
        subjobs = [("Camera Studio", "replay_studio", ops["build_replay_studio"])]
    elif target == "attachments":
        subjobs = [("3D Attachments", "attachments", ops["build_attachments"])]
    else:
        subjobs = [(target, target, lambda pcb, ce: ops["build_tank"](target, pcb, ce))]
    if deployment.mods_dir:
        built = {item[1] for item in subjobs}
        specs = resolve_albedo_tank_specs(cfg, cfg["game_dir"], include_disabled=True)
        tank_keys = sorted(key for key in built if key in specs)  # an unknown target fails in its own build step
        packages = plan_packages({
            "core_build": "core" in built, "tanks_build": tank_keys, "camos_build": "camos" in built,
            "attachments_action": "build" if "attachments" in built else None,
            "replay_studio_action": "build" if "replay_studio" in built else None,
        }, out_dir, specs)
        subjobs.append(deploy_subjob(deployment, out_dir, packages, depends_on=sorted(built),
                                     force_refresh=(target == "all")))

    caches = () if target in ("core", "replay_studio") else (paths["cache_dir"], paths.get("attachment_cache_dir", ""))
    with mutation_lock(cfg["game_dir"], out_dir, *caches):
        remove_stale_build_temp_files(out_dir)
        res = _run_subjobs(subjobs, emitter, cancel_event)

    if res["cancelled"] or cancel_event.is_set():
        emitter.emit("error", message="Build cancelled", code="cancelled", cancelled=True)
        return 2
    if res["errors"]:
        msg = res["errors"][0] if len(set(res["errors"])) == 1 else "Some steps failed. The log has the details."
        emitter.emit("error", message=msg, code=_failure_code(res), cancelled=False)
        return 1
    emitter.emit("result", ok=True, target=target, message=f"Build ({target}) completed",
                 data_cache_refreshed=res["data_cache_refreshed"])
    return 0


def _run_verify(args: argparse.Namespace, emitter: _JsonLineEmitter) -> int:
    from unified.unified_core import ensure_unified_config
    from unified.verify_unified import run_unified_verification

    cfg = ensure_unified_config(args.config)
    paths = _runtime_paths(cfg)
    gdir = args.game_dir or cfg["game_dir"]
    pcb = _make_progress_cb(emitter, "verify", "verify")
    res = run_unified_verification(out_dir=paths["out_dir"], game_dir=gdir, config=cfg, progress_cb=pcb)
    ok = bool(res.get("ok", False))
    msg = "Installation check passed" if ok else "The installation check found problems"
    emitter.emit("result", ok=ok, message=msg, checks=res.get("checks", []))
    return 0


def _run_stock(args: argparse.Namespace, emitter: _JsonLineEmitter) -> int:
    from unified.unified_core import ClientDeploymentTarget, ensure_unified_config, mutation_lock, restore_stock

    cfg = ensure_unified_config(args.config)
    paths = _runtime_paths(cfg)
    deployment = ClientDeploymentTarget.capture(cfg["game_dir"])
    with mutation_lock(cfg["game_dir"], paths["out_dir"]):
        deployment.require_current()
        res = restore_stock(deployment.game_dir, cfg, out_dir=paths["out_dir"])
    if isinstance(res, dict) and res.get("ok") is False:
        detail = res.get("detail") or res.get("message") or "; ".join(res.get("errors", [])) or "Restore failed"
        emitter.emit("error", message=detail, code="runtime_error", cancelled=False)
        return 1
    left = len(res.get("notes", ()))
    message = "Removing everything completed" + (f". The log lists what was left in place ({left})" if left else "")
    emitter.emit("result", ok=True, message=message, data=res)
    return 0


def _run_setup(args: argparse.Namespace, emitter: _JsonLineEmitter, cancel_event: threading.Event) -> int:
    from unified import setup_assistant
    from unified.unified_core import ensure_unified_config

    cfg = ensure_unified_config(args.config)
    pcb = _make_progress_cb(emitter, f"setup:{args.action}", f"setup:{args.action}")
    res = setup_assistant.run_action(args.action, cfg, pcb, cancel_event)
    emitter.emit("result", ok=True, action=args.action, message=str(res.get("message") or "Done"), data=res)
    return 0


def _run_migrate(args: argparse.Namespace, emitter: _JsonLineEmitter, cancel_event: threading.Event) -> int:
    from textures.scripts.build_mod import BuildCancelled
    from textures.scripts.wot_discovery import CONFIG_IO_LOCK, normalize_paths, save_config
    from unified.unified_core import (
        ensure_unified_config,
        finalize_storage_migration_cleanup,
        migrate_storage_folders,
        mutation_lock,
    )

    raw_paths = json.loads(args.paths_json)
    if not isinstance(raw_paths, dict):
        raise ValueError("--paths-json must decode to a JSON object")
    with CONFIG_IO_LOCK:
        cfg = ensure_unified_config(args.config)
        old_paths = _runtime_paths(cfg)
        original_settings = normalize_paths(cfg.get("paths"))
        norm_paths = normalize_paths(raw_paths)
        new_paths = _runtime_paths({**cfg, "paths": norm_paths})

    migrate_storage_folders(old_paths, new_paths, move_files=False)
    needs_move = any(
        os.path.normcase(os.path.realpath(old_paths[k])) != os.path.normcase(os.path.realpath(new_paths[k]))
        and os.path.isdir(old_paths[k])
        for k in ("cache_dir", "out_dir")
    )
    pcb = _make_progress_cb(emitter, "storage:migrate", "migrate")

    def commit_paths() -> None:
        with CONFIG_IO_LOCK:
            fresh = ensure_unified_config(args.config)
            if cancel_event.is_set():
                raise BuildCancelled()
            if normalize_paths(fresh.get("paths")) != original_settings:
                raise RuntimeError("Storage settings changed during migration. Refresh settings and retry.")
            fresh["paths"] = norm_paths
            save_config(fresh, args.config)

    with mutation_lock(old_paths["out_dir"], new_paths["out_dir"], old_paths["cache_dir"], new_paths["cache_dir"]):
        if not needs_move:
            commit_paths()
            emitter.emit("result", ok=True, moved=False, paths=new_paths, message="Storage folders updated")
            return 0
        res = migrate_storage_folders(old_paths, new_paths, move_files=True, progress_cb=pcb, cancel_event=cancel_event)
        commit_paths()
        cleanup = finalize_storage_migration_cleanup(res["copied_sources"])
    emitter.emit("result", ok=True, moved=True, paths=new_paths, message="Storage folders moved",
                 data={**res, "cleanup": cleanup})
    return 0


def _run_cache_report(args: argparse.Namespace, emitter: _JsonLineEmitter) -> int:
    from textures.scripts import cache_report
    from unified.unified_core import ensure_unified_config

    cfg = ensure_unified_config(args.config)
    paths = _runtime_paths(cfg)
    report = cache_report.classify(cfg, paths["cache_dir"])
    totals = report.get("totals", {})
    body = {
        "cache_dir": paths["cache_dir"],
        "unused_count": sum(t.get("orphan_files", 0) for t in totals.values()),
        "unused_bytes": sum(t.get("orphan_bytes", 0) for t in totals.values()),
        "live_count": sum(t.get("live_files", 0) for t in totals.values()),
        "live_bytes": sum(t.get("live_bytes", 0) for t in totals.values()),
        "by_category": totals,
        "warnings": report.get("warnings", []),
    }
    emitter.emit("result", ok=True, message="ok", data=body)
    return 0


def _run_storage_tanks(args: argparse.Namespace, emitter: _JsonLineEmitter) -> int:
    from textures.scripts import cache_report
    from unified.unified_core import ensure_unified_config

    cfg = ensure_unified_config(args.config)
    paths = _runtime_paths(cfg)
    owned = cache_report.tank_cache_ownership(cfg, paths["cache_dir"])
    tanks = [
        {
            "key": k,
            "name": info["name"],
            "files": len(info["files"]),
            "bytes": sum(sz for _n, sz in info["files"]),
            "shared_files": info["shared_files"],
        }
        for k, info in owned["tanks"].items()
    ]
    emitter.emit("result", ok=True, message="ok", data={"cache_dir": paths["cache_dir"], "tanks": tanks, "warnings": owned["warnings"]})
    return 0


def _run_prune_cache(args: argparse.Namespace, emitter: _JsonLineEmitter) -> int:
    from textures.scripts import cache_report
    from unified.unified_core import ensure_unified_config, mutation_lock

    cfg = ensure_unified_config(args.config)
    paths = _runtime_paths(cfg)
    with mutation_lock(cfg["game_dir"], paths["out_dir"], paths["cache_dir"]):
        res = cache_report.prune_unused_cache(cfg, paths["cache_dir"])
    emitter.emit("result", ok=True, message="Unused cache pruned", data=res)
    return 0


def _run_clear_tank_cache(args: argparse.Namespace, emitter: _JsonLineEmitter) -> int:
    from textures.scripts import cache_report
    from textures.scripts.wot_common import tank_key_for
    from unified.core.errors import ValidationError
    from unified.unified_core import ensure_unified_config, mutation_lock

    cfg = ensure_unified_config(args.config)
    key = str(args.tank or "")
    if key not in {tank_key_for(t) for t in cfg.get("tanks", []) if isinstance(t, dict)}:
        raise ValidationError(f"Unknown tank: {key}")
    paths = _runtime_paths(cfg)
    with mutation_lock(cfg["game_dir"], paths["out_dir"], paths["cache_dir"]):
        res = cache_report.clear_tank_cache(cfg, paths["cache_dir"], key)
    body = {
        "ok": True,
        "tank": key,
        "deleted_files": res["deleted_files"],
        "deleted_bytes": res["deleted_bytes"],
        "errors": res["errors"],
    }
    emitter.emit("result", ok=True, message=f"Cleared cache for {key}", data=body)
    return 0


def _run_diagnostics_export(args: argparse.Namespace, emitter: _JsonLineEmitter) -> int:
    from unified.diagnostics import export_diagnostics

    body = export_diagnostics(args.config, args.last_job)
    emitter.emit("result", ok=True, message="Diagnostics exported", data=body)
    return 0


def _run_inspector_picture(args: argparse.Namespace, emitter: _JsonLineEmitter) -> int:
    import base64
    from unified.core.errors import NotFoundError
    from unified.core.migrations import load_and_migrate_config
    from unified.inspector.capture_api import picture

    cfg = load_and_migrate_config(args.config)
    try:
        raw = picture(cfg, args.name)
    except (OSError, ValueError) as err:
        raise NotFoundError(str(err)) from err
    emitter.emit("result", ok=True, message="ok", data={"png_b64": base64.b64encode(raw).decode("ascii")})
    return 0


def _run_inspector_action(args: argparse.Namespace, emitter: _JsonLineEmitter) -> int:
    from unified.core.migrations import load_and_migrate_config
    from unified.inspector.capture_api import capture_tools_for

    raw_in = sys.stdin.read() if sys.stdin is not None else "{}"
    payload = json.loads(raw_in or "{}")
    if not isinstance(payload, dict):
        raise ValueError("Expected JSON object on stdin")

    class _DummyServer:
        pass

    cfg = load_and_migrate_config(args.config)
    res = capture_tools_for(_DummyServer()).action(cfg, payload, config_path=args.config)
    emitter.emit("result", ok=True, message="ok", data=res)
    return 0


def _texture_matches(cfg: dict[str, Any], game_dir: str, out_dir: str) -> dict[str, Any]:
    """Whether each built texture package still matches the settings, by the same test Apply uses.

    A package that cannot be checked, or records no build settings, is left out, so the Rust status keeps
    its own answer for it."""
    import zipfile

    from textures.scripts.wot_common import CAMOS_WOTMOD
    from textures.scripts.wot_discovery import (
        camo_archive_matches, effective_camo_scale, resolve_camo_specs, selected_camo_paths,
    )
    from unified.core.planner import _cached_meta_xml, resolve_albedo_tank_specs, tank_archive_matches

    out: dict[str, Any] = {}
    try:
        specs = resolve_albedo_tank_specs(cfg, game_dir, include_disabled=True)
        badges = {t.get("key") or t.get("vehicle_dir", ""): bool(t.get("mark_badges")) for t in cfg.get("tanks", [])}
        tanks = {}
        for key, spec in specs.items():
            path = os.path.join(out_dir, spec["wotmod"])
            if os.path.isfile(path) and "[recipe:" in (_cached_meta_xml(path) or ""):
                tanks[key] = tank_archive_matches(path, spec, badges.get(key, False), game_dir, cfg)
        out["tanks"] = tanks
    except (OSError, KeyError, ValueError):
        pass
    camos = os.path.join(out_dir, CAMOS_WOTMOD)
    paths = selected_camo_paths(cfg)
    if paths and cfg.get("include_camos", True) and os.path.isfile(camos):
        try:
            camo_specs = resolve_camo_specs(game_dir, paths, effective_camo_scale(cfg))
            with zipfile.ZipFile(camos) as archive:
                recorded = "camos-source.json" in archive.namelist()
            if recorded:
                out["camos"] = camo_archive_matches(camos, camo_specs, cfg.get("upscale_mode", "ai"))
        except (OSError, KeyError, ValueError, zipfile.BadZipFile):
            pass
    return out


def _run_package_signatures(emitter: _JsonLineEmitter) -> int:
    """What the config on stdin would build (used by the Rust status): core and Camera Studio signatures, and,
    given "_out_dir", which built texture packages still match."""
    from unified.core.recipe import _core_config_signature
    from unified.replay_lab.package import camera_studio_signature

    cfg = json.loads(sys.stdin.read())
    game_dir = cfg.get("game_dir") or ""
    out_dir = cfg.pop("_out_dir", "")
    data = {"core": _core_config_signature(game_dir, cfg), "studio": camera_studio_signature(game_dir)}
    if out_dir:
        data.update(_texture_matches(cfg, game_dir, out_dir))
    emitter.emit("result", ok=True, message="ok", data=data)
    return 0


def _run_cache_check(args: argparse.Namespace, emitter: _JsonLineEmitter, cancel_event: threading.Event) -> int:
    from textures.scripts import cache_integrity
    from unified.unified_core import ensure_unified_config, mutation_lock

    cfg = ensure_unified_config(args.config)
    paths = _runtime_paths(cfg)
    dirs = [paths["cache_dir"], paths.get("attachment_cache_dir", "")]
    pcb = _make_progress_cb(emitter, "cache-check", "cache-check")
    # Hold the build lock: a running build's staging files must not count as leftovers.
    with mutation_lock(cfg.get("game_dir", ""), paths["out_dir"], *dirs):
        report = cache_integrity.scan(dirs, progress_cb=pcb, cancel_event=cancel_event)
        moved = (cache_integrity.quarantine(report, os.path.join(os.path.dirname(paths["cache_dir"]), "cache_quarantine"))
                 if args.quarantine else None)
    damaged = len(report["damaged"])
    if moved and (moved["moved"] or moved["removed_temps"]):
        msg = (f"Set aside {moved['moved']} damaged upscale(s) and removed {moved['removed_temps']} leftover file(s); "
               "the next Apply remakes them")
    elif damaged or report["temps"]:
        msg = f"{damaged} damaged upscale(s) and {len(report['temps'])} leftover file(s) found"
    else:
        msg = f"All {report['checked']} upscales are intact"
    emitter.emit("result", ok=not damaged or bool(moved), message=msg, data={**report, "quarantine": moved})
    return 0


def _run_delta_job(
    args: argparse.Namespace,
    emitter: _JsonLineEmitter,
    cancel_event: threading.Event,
    *,
    install: bool,
) -> int:
    """Build (and optionally install) ONLY the explicitly scoped delta tank(s) from the isolated config."""
    from textures.scripts.wot_common import tank_meta_id
    from textures.scripts.wot_discovery import CONFIG_IO_LOCK, detect_client_paths
    from textures.scripts.wot_lock import remove_stale_build_temp_files
    from unified.core.publish import Package, deploy_subjob, meta_owner
    from unified.unified_core import (
        ClientDeploymentTarget,
        ensure_unified_config,
        mutation_lock,
        resolve_albedo_tank_specs,
    )

    requested = [str(t).strip() for t in (args.tank or []) if str(t).strip()]
    if not requested:
        emitter.emit("error", message="No delta vehicles specified.", code="validation_error", cancelled=False)
        return 1

    with CONFIG_IO_LOCK:
        cfg = ensure_unified_config(args.config)
    paths = _runtime_paths(cfg)
    out_dir = paths["out_dir"]
    game_dir = cfg.get("game_dir") or ""
    client_info = detect_client_paths(game_dir)
    if not client_info.get("valid"):
        emitter.emit("error", message=f"World of Tanks isn't in the game folder: {game_dir}", code="client_invalid", cancelled=False)
        return 1

    if install:
        from shadows import profile_apply as spg

        try:
            spg.check_client(Path(game_dir))
        except (OSError, SyntaxError, ValueError):  # ET.ParseError is a SyntaxError
            emitter.emit(
                "error",
                message="Paused: game client version is not compatible with automatic installation.",
                code="client_incompatible",
                cancelled=False,
            )
            return 1
        spg.ensure_game_closed()

    deployment = ClientDeploymentTarget.capture(game_dir)
    all_specs = resolve_albedo_tank_specs(cfg, game_dir)
    delta_keys = [k for k in dict.fromkeys(requested) if k in all_specs]
    if not delta_keys:
        emitter.emit("error", message="Requested delta vehicle(s) are missing or disabled.", code="validation_error", cancelled=False)
        return 1

    ops = _build_runtime(cfg, deployment)
    balanced = ops["balanced_cpu"](len(delta_keys))
    subjobs: list[tuple] = []
    for t_key in delta_keys:
        t_label = all_specs[t_key].get("display_name") or t_key
        subjobs.append((t_label, t_key, lambda pcb, ce, k=t_key, cw=balanced: ops["build_tank"](k, pcb, ce, cpu_workers=cw)))

    if install:
        packages = [
            Package(
                all_specs[k]["wotmod"],
                os.path.join(out_dir, all_specs[k]["wotmod"]),
                meta_owner(tank_meta_id(k)),
            )
            for k in delta_keys
        ]
        subjobs.append(deploy_subjob(
            deployment,
            out_dir,
            packages,
            plan=None,
            depends_on=[item[1] for item in subjobs],
            native=None,
        ))

    with mutation_lock(game_dir, out_dir, paths["cache_dir"]):
        remove_stale_build_temp_files(out_dir)
        res = _run_subjobs(subjobs, emitter, cancel_event)

    if res["cancelled"] or cancel_event.is_set():
        emitter.emit("error", message="Background job cancelled", code="cancelled", cancelled=True)
        return 2
    if res["errors"]:
        msg = res["errors"][0] if len(res["errors"]) == 1 else "Some background steps failed. The log has the details."
        emitter.emit("error", message=msg, code=_failure_code(res), cancelled=False)
        return 1
    names = ", ".join(all_specs[k].get("display_name") or k for k in delta_keys)
    msg = f"Automatically installed {names}" if install else f"Prepared {names} in the background"
    emitter.emit(
        "result",
        ok=True,
        already_synced=False,
        installed=install,
        delta_tanks=delta_keys,
        message=msg,
        data_cache_refreshed=res["data_cache_refreshed"],
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m unified.worker", description="WOT G.I.M headless worker")
    parser.add_argument("--config", default=DEFAULT_CONFIG_PATH, help="Path to config.json")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("probe-compute", help="Probe CPU and graphics devices").add_argument("--runtime-only", action="store_true")

    p_att = sub.add_parser("attachment-assets", help="Resolve 3D attachment textures (JSON)")
    p_att.add_argument("--ids", required=True, help="Comma-separated attachment definition ids")

    p_apply = sub.add_parser("apply-core", help="Apply/sync packages and native options")
    p_apply.add_argument("--apply-native", dest="apply_native", action="store_true", default=None)
    p_apply.add_argument("--no-apply-native", dest="apply_native", action="store_false")

    p_build = sub.add_parser("build", help="Build a target")
    p_build.add_argument("--target", default="all")
    p_build.add_argument("--mark", dest="mark", action="store_true", default=None)
    p_build.add_argument("--no-mark", dest="mark", action="store_false")

    p_prep_d = sub.add_parser("prepare-delta", help="Build only scoped delta vehicle(s) without installing")
    p_prep_d.add_argument("--tank", action="append", required=True)

    p_app_d = sub.add_parser("apply-delta", help="Build and install only scoped delta vehicle(s)")
    p_app_d.add_argument("--tank", action="append", required=True)

    p_verify = sub.add_parser("verify", help="Verify installation")
    p_verify.add_argument("--game-dir", default=None)

    sub.add_parser("stock", help="Restore stock game files")

    p_cache = sub.add_parser("cache-check", help="Find damaged texture-cache files")
    p_cache.add_argument("--quarantine", action="store_true", help="Move damaged files aside and delete leftovers")

    p_setup = sub.add_parser("setup-run", help="Run a setup assistant action")
    p_setup.add_argument("--action", required=True, choices=("tools", "directml", "models", "renderdoc"))

    p_mig = sub.add_parser("migrate", help="Migrate storage folders")
    p_mig.add_argument("--paths-json", required=True)

    sub.add_parser("cache-report", help="Classify upscaled cache usage")
    sub.add_parser("storage-tanks", help="Inspect per-tank cache ownership")
    sub.add_parser("prune-cache", help="Prune unused upscaled cache files")

    p_clear_tank = sub.add_parser("clear-tank-cache", help="Clear upscaled cache for a tank")
    p_clear_tank.add_argument("--tank", required=True)

    report = sub.add_parser("diagnostics-export", help="Export sanitized diagnostics zip")
    report.add_argument("--last-job", choices=("unknown", "running", "cancelled", "succeeded", "failed"), default="unknown")

    p_insp_pic = sub.add_parser("inspector-picture", help="Extract .rdc capture thumbnail")
    p_insp_pic.add_argument("--name", required=True)

    sub.add_parser("inspector-action", help="Execute Frame Inspector action (JSON on stdin)")

    sub.add_parser("engineering", help="Request a configured local extension")
    sub.add_parser("package-signatures", help="Expected package signatures (config JSON on stdin)")
    return parser


def _engineering(request: dict) -> Any:
    # Only the launching environment may select trusted code. No path comes from HTTP.
    connector = Path(os.environ.get("WOT_GIM_ENGINEERING_CONNECTOR", ""))
    if connector.is_absolute() and connector.is_file():
        try:
            result = subprocess.run(
                [sys.executable, "-I", "-B", "-X", "utf8", str(connector)],
                input=json.dumps(request), encoding="utf-8", capture_output=True, timeout=15, check=True,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            reply = json.loads(result.stdout)
            if isinstance(reply, dict) and reply.get("authorized") is True and "data" in reply:
                return reply["data"]
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    raise ValueError("Engineering unavailable")


def main(argv: list[str] | None = None) -> int:
    orig_out = sys.stdout
    orig_err = sys.stderr
    emitter = _JsonLineEmitter(orig_out)
    out_log = _LogStream(emitter, "info")
    err_log = _LogStream(emitter, "err")
    cancel_event = threading.Event()

    try:
        parser = build_parser()
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 2

    _install_cancellation(cancel_event, watch_stdin=args.command not in _STDIN_PAYLOAD_COMMANDS)

    sys.stdout = out_log  # type: ignore[assignment]
    sys.stderr = err_log  # type: ignore[assignment]
    try:
        cmd = args.command
        if cmd in ("inspector-action", "inspector-picture", "engineering") or (
            cmd == "setup-run" and args.action == "renderdoc"
        ):
            if not app_paths.is_developer_mode(load_config(args.config)):
                raise ValueError("Developer mode is off")
        if cmd == "engineering":
            emitter.emit("result", ok=True, message="ok", data=_engineering(json.load(sys.stdin)))
            rc = 0
        elif cmd == "probe-compute":
            rc = _run_probe_compute(args, emitter)
        elif cmd == "attachment-assets":
            rc = _run_attachment_assets(args, emitter)
        elif cmd == "apply-core":
            rc = _run_apply_core(args, emitter, cancel_event)
        elif cmd == "build":
            rc = _run_build(args, emitter, cancel_event)
        elif cmd == "prepare-delta":
            rc = _run_delta_job(args, emitter, cancel_event, install=False)
        elif cmd == "apply-delta":
            rc = _run_delta_job(args, emitter, cancel_event, install=True)
        elif cmd == "verify":
            rc = _run_verify(args, emitter)
        elif cmd == "stock":
            rc = _run_stock(args, emitter)
        elif cmd == "cache-check":
            rc = _run_cache_check(args, emitter, cancel_event)
        elif cmd == "setup-run":
            rc = _run_setup(args, emitter, cancel_event)
        elif cmd == "migrate":
            rc = _run_migrate(args, emitter, cancel_event)
        elif cmd == "cache-report":
            rc = _run_cache_report(args, emitter)
        elif cmd == "storage-tanks":
            rc = _run_storage_tanks(args, emitter)
        elif cmd == "prune-cache":
            rc = _run_prune_cache(args, emitter)
        elif cmd == "clear-tank-cache":
            rc = _run_clear_tank_cache(args, emitter)
        elif cmd == "diagnostics-export":
            rc = _run_diagnostics_export(args, emitter)
        elif cmd == "inspector-picture":
            rc = _run_inspector_picture(args, emitter)
        elif cmd == "inspector-action":
            rc = _run_inspector_action(args, emitter)
        elif cmd == "package-signatures":
            rc = _run_package_signatures(emitter)
        else:
            emitter.emit("error", message=f"Unknown command: {cmd}", code="validation_error", cancelled=False)
            rc = 1
    except GimError as err:
        is_cancel = err.code == "cancelled" or cancel_event.is_set()
        emitter.emit(
            "error",
            message=err.message,
            code=err.code,
            cancelled=is_cancel,
            **({"details": err.details} if err.details else {}),
        )
        rc = 2 if is_cancel else 1
    except ValueError as err:
        emitter.emit("error", message=str(err), code="validation_error", cancelled=False)
        rc = 1
    except RuntimeError as err:
        msg = str(err)
        code = _error_code(err)
        if code == "runtime_error" and ("another" in msg.lower() or "running" in msg.lower()):
            code = "busy"
        emitter.emit("error", message=msg, code=code, cancelled=False)
        rc = 1
    except Exception as err:
        if cancel_event.is_set():
            emitter.emit("error", message=str(err) or "Cancelled", code="cancelled", cancelled=True)
            rc = 2
        else:
            emitter.emit("error", message=str(err) or type(err).__name__, code=_error_code(err), cancelled=False)
            rc = 1
    finally:
        out_log.flush()
        err_log.flush()
        sys.stdout = orig_out
        sys.stderr = orig_err
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
