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
    fsr-replay      Launch an FSR 4.1.2 lab replay session

Stdout emits strict UTF-8 JSON-lines (`progress`, `log`, `result`, `error`); inner prints are
captured as `log` events. Send `{"cmd":"cancel"}\\n` on stdin or SIGINT to cancel.
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import signal
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from textures.scripts import app_paths, hw_compute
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
        self._buf = ""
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
        lines: List[str] = []
        with self._lock:
            self._buf += data
            while "\n" in self._buf:
                line, self._buf = self._buf.split("\n", 1)
                stripped = line.rstrip("\r")
                if stripped:
                    lines.append(stripped)
        for stripped in lines:
            self._emitter.emit("log", line=stripped, level=self._infer_level(stripped, self._default_level))
        return len(data)

    def flush(self) -> None:
        tail = ""
        with self._lock:
            if self._buf.strip():
                tail = self._buf.strip()
            self._buf = ""
        if tail:
            self._emitter.emit("log", line=tail, level=self._infer_level(tail, self._default_level))


def _make_progress_cb(
    emitter: _JsonLineEmitter,
    default_target: Optional[str],
    default_stage: str,
    job_id: Optional[int] = None,
) -> Callable[[Dict[str, Any]], None]:
    last_lock = threading.Lock()
    last_state: List[Any] = [None, 0.0]

    def _cb(ev: Dict[str, Any]) -> None:
        cur = int(ev.get("current", 0))
        tot = int(ev.get("total", 0))
        pct = int(round((cur / tot) * 100)) if tot > 0 else 0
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


def _install_cancellation(cancel_event: threading.Event) -> None:
    def _on_sig(_signum: int, _frame: Any) -> None:
        cancel_event.set()

    for sig_name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                signal.signal(sig, _on_sig)
            except (OSError, ValueError):
                pass

    stdin = sys.stdin
    if stdin is not None and not getattr(stdin, "isatty", lambda: True)():
        def _watch_stdin() -> None:
            try:
                for raw in stdin:
                    text = raw.strip()
                    if not text:
                        continue
                    if text.lower() == "cancel":
                        cancel_event.set()
                        return
                    try:
                        msg = json.loads(text)
                        if isinstance(msg, dict) and (msg.get("cmd") == "cancel" or msg.get("event") == "cancel"):
                            cancel_event.set()
                            return
                    except ValueError:
                        continue
            except OSError:
                pass

        threading.Thread(target=_watch_stdin, daemon=True).start()


def _runtime_paths(cfg: Optional[Dict[str, Any]]) -> Dict[str, Any]:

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
        mode = load_config(args.config).get("upscale_mode", "ai") if os.path.isfile(args.config) else "ai"
        data = hw_compute.detect_compute_devices(mode)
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


def _run_subjobs(
    subjobs: List[tuple],
    emitter: _JsonLineEmitter,
    cancel_event: threading.Event,
) -> Dict[str, Any]:
    """Execute dependency-aware subjobs in parallel using a thread pool."""
    from textures.scripts.dds_pipeline import BuildCancelled

    recommended = hw_compute.detect_cpu_topology()["recommended_workers"]
    max_parallel = min(3, max(1, recommended // 3))
    cond = threading.Condition()
    pending: List[Dict[str, Any]] = []
    statuses: Dict[str, str] = {}
    plan_jobs: List[Dict[str, Any]] = []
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
    state: Dict[str, Any] = {"data_cache_refreshed": False, "errors": [], "cancelled": False}

    def _run_one(entry: Dict[str, Any]) -> None:
        nonlocal active_count, exclusive_running
        pcb = _make_progress_cb(emitter, entry["target"], entry["label"], job_id=entry["id"])
        emitter.emit("subjob", id=entry["id"], target=entry["target"], label=entry["label"], status="running", detail="Running...")
        try:
            emitter.emit("log", line=f"[JOB] Starting: {entry['label']}", level="info")
            res = entry["fn"](pcb, cancel_event)
            with cond:
                if entry["target"]:
                    statuses[entry["target"]] = "done"
                if isinstance(res, dict) and res.get("data_cache_refreshed") is True:
                    state["data_cache_refreshed"] = True
            emitter.emit("subjob", id=entry["id"], target=entry["target"], label=entry["label"], status="done", percent=100, detail="Done")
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
            emitter.emit("subjob", id=entry["id"], target=entry["target"], label=entry["label"], status="error", detail=str(err))
        finally:
            with cond:
                active_count -= 1
                if entry["meta"].get("exclusive", False):
                    exclusive_running = False
                cond.notify_all()

    with ThreadPoolExecutor(max_workers=max_parallel) as pool:
        while True:
            to_launch: List[Dict[str, Any]] = []
            with cond:
                if cancel_event.is_set():
                    pending.clear()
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
                    cond.wait(timeout=0.1)
                    continue
            for entry in to_launch:
                pool.submit(_run_one, entry)
            if done:
                break

    return state


def _build_runtime(cfg: Dict[str, Any], deployment: Any, explicit_mark: Any = None) -> Dict[str, Any]:
    from textures.scripts.attachment_textures import build_attachment_wotmod
    from textures.scripts.build_mod import _sync_wotmod, build_camos_wotmod, build_texture_wotmod
    from textures.scripts.wot_common import CAMOS_META_ID, CAMOS_WOTMOD, CORE_META_ID, tank_meta_id
    from textures.scripts.wot_discovery import (
        DEFAULT_AM_MODEL, DEFAULT_ANM_MODEL, effective_attachment_scale, effective_camo_scale, resolve_camo_specs,
        selected_camo_paths,
    )
    from unified.unified_core import (
        CORE_WOTMOD,
        build_camera_studio_wotmod,
        build_unified_core_wotmod,
        effective_compute_mode,
        resolve_albedo_tank_specs,
        resolve_selected_attachment_textures,
        selected_attachment_ids,
        sync_attachment_package,
        sync_camera_studio_package,
    )

    recommended = hw_compute.detect_cpu_topology()["recommended_workers"]
    max_parallel = min(3, max(1, recommended // 3))

    def _load_rt() -> Dict[str, Any]:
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
            "gpu_id": int(fresh.get("gpu_id", 0)),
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
        t_out = build_texture_wotmod(
            tank_key=t_key, game_dir=rt["game_dir"], out_dir=paths["out_dir"], cache_dir=paths["cache_dir"],
            mark_badges=mark, rebuild_cache=False, am_model=rt["am_model"], anm_model=rt["anm_model"],
            gpu_id=rt["gpu_id"], tank_spec=spec, progress_cb=pcb, cancel_event=ce, e_cores_only=rt["e_cores_only"],
            upscale_mode=rt["upscale_mode"], compute_mode=rt["compute_mode"], cpu_workers=cpu_workers,
        )
        if rt["mods_dir"]:
            deployment.require_current(game_closed=True)
            _sync_wotmod(t_out, spec["wotmod"], paths["out_dir"], False, rt["mods_dir"],
                         cancel_event=ce, meta_id=tank_meta_id(t_key), prune_legacy=False)

    def _build_core(pcb: Any, ce: threading.Event) -> None:
        rt = _load_rt()
        paths = rt["paths"]
        if rt["mods_dir"]:
            deployment.remember_vehicle_data()
        res = build_unified_core_wotmod(rt["game_dir"], rt["cfg"], out_dir=paths["out_dir"], progress_cb=pcb, cancel_event=ce)
        if rt["mods_dir"]:
            deployment.require_current(game_closed=True)
            _sync_wotmod(res["path"], CORE_WOTMOD, paths["out_dir"], False, rt["mods_dir"],
                         cancel_event=ce, meta_id=CORE_META_ID, prune_legacy=False)

    def _build_camos(pcb: Any, ce: threading.Event, cpu_workers: int = 0) -> None:
        rt = _load_rt()
        paths = rt["paths"]
        camos = selected_camo_paths(rt["cfg"])
        specs = resolve_camo_specs(rt["game_dir"], camos, effective_camo_scale(rt["cfg"]))
        if not specs:
            raise ValueError("Select at least one camouflage texture first")
        c_out = build_camos_wotmod(
            game_dir=rt["game_dir"], out_dir=paths["out_dir"], cache_dir=paths["cache_dir"],
            rebuild_cache=False, am_model=rt["am_model"], gpu_id=rt["gpu_id"],
            progress_cb=pcb, cancel_event=ce, e_cores_only=rt["e_cores_only"], upscale_mode=rt["upscale_mode"],
            compute_mode=rt["compute_mode"], camo_specs=specs, mark_badges=rt["camo_mark"], cpu_workers=cpu_workers,
        )
        if rt["mods_dir"]:
            deployment.require_current(game_closed=True)
            _sync_wotmod(c_out, CAMOS_WOTMOD, paths["out_dir"], False, rt["mods_dir"],
                         cancel_event=ce, meta_id=CAMOS_META_ID, prune_legacy=False)

    def _build_attachments(pcb: Any, ce: threading.Event) -> None:
        rt = _load_rt()
        paths = rt["paths"]
        ids = selected_attachment_ids(rt["cfg"])
        if not ids:
            raise ValueError("Select at least one 3D attachment first")
        assets = resolve_selected_attachment_textures(rt["game_dir"], ids)
        output = build_attachment_wotmod(
            rt["game_dir"], paths["out_dir"], assets, upscale_mode=rt["upscale_mode"], compute_mode=rt["attachment_compute_mode"],
            e_cores_only=rt["e_cores_only"], progress_cb=pcb, cancel_event=ce, cache_dir=paths["attachment_cache_dir"],
            gpu_id=rt["gpu_id"], scale=effective_attachment_scale(rt["cfg"]),
        )
        deployment.require_current(game_closed=True)
        sync_attachment_package(output, deployment.mods_dir, ce)

    def _build_replay_studio(pcb: Any, ce: threading.Event) -> None:
        rt = _load_rt()
        paths = rt["paths"]
        res = build_camera_studio_wotmod(paths["out_dir"], progress_cb=pcb, cancel_event=ce, game_dir=rt["game_dir"])
        if deployment.mods_dir:
            deployment.require_current(game_closed=True)
            sync_camera_studio_package(res["path"], deployment.mods_dir, ce)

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
    from textures.scripts.build_mod import _sync_wotmod
    from textures.scripts.wot_common import CAMOS_META_ID, CAMOS_WOTMOD, CORE_META_ID, tank_meta_id
    from textures.scripts.wot_discovery import CONFIG_IO_LOCK
    from textures.scripts.wot_lock import remove_stale_build_temp_files
    from unified.unified_core import (
        ATTACHMENT_WOTMOD,
        CORE_WOTMOD,
        REPLAY_STUDIO_WOTMOD,
        ClientDeploymentTarget,
        _any_native_enabled,
        apply_native_profile,
        cleanup_sync_packages,
        ensure_unified_config,
        mutation_lock,
        normalize_shadows,
        plan_sync,
        resolve_albedo_tank_specs,
        sync_attachment_package,
        sync_camera_studio_package,
    )
    from unified.verify_unified import _inspect_native_shadow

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
    needs_cleanup = bool(
        plan["superseded_remove"] or plan["tanks_remove"] or plan["camos_remove"]
        or plan.get("attachments_action") == "remove" or plan.get("replay_studio_action") == "remove"
    )
    needs_refresh = bool(plan.get("data_cache_refresh") or plan["core_build"] or plan["core_sync"] or plan["superseded_remove"])

    def _refresh_data_cache(_pcb: Any, _ce: threading.Event) -> Dict[str, Any]:
        return {"data_cache_refreshed": deployment.refresh_vehicle_data()}

    def _publish_core(pcb: Any, ce: threading.Event) -> Optional[Dict[str, Any]]:
        if plan["core_build"]:
            ops["build_core"](pcb, ce)
        else:
            rt = ops["load_rt"]()
            rt_out = rt["paths"]["out_dir"]
            deployment.remember_vehicle_data()
            _sync_wotmod(os.path.join(rt_out, CORE_WOTMOD), CORE_WOTMOD, rt_out, False, rt["mods_dir"],
                         cancel_event=ce, meta_id=CORE_META_ID, prune_legacy=False)
        if not needs_cleanup:
            return _refresh_data_cache(pcb, ce)
        return None

    subjobs: List[tuple] = []
    if plan["core_build"] or plan["core_sync"]:
        subjobs.append(("Graphics pack" if plan["core_build"] else "Sync Graphics pack", "core", _publish_core))

    core_prereqs = ["core"] if subjobs else []
    if needs_cleanup:
        def _run_cleanup(pcb: Any, ce: threading.Event) -> Optional[Dict[str, Any]]:
            rt = ops["load_rt"]()
            deployment.require_current(game_closed=True)
            if needs_refresh and not (plan["core_build"] or plan["core_sync"]):
                deployment.remember_vehicle_data()
            cleanup_sync_packages(rt["mods_dir"], rt["paths"]["out_dir"], plan)
            return _refresh_data_cache(pcb, ce) if needs_refresh else None

        subjobs.append(("Cleanup", "cleanup", _run_cleanup, {"exclusive": True, "depends_on": core_prereqs}))
        if needs_refresh:
            core_prereqs = ["cleanup"]
    elif needs_refresh and not core_prereqs:
        def _run_refresh(pcb: Any, ce: threading.Event) -> Dict[str, Any]:
            deployment.remember_vehicle_data()
            return _refresh_data_cache(pcb, ce)

        subjobs.append(("Refresh vehicle data cache", "data_cache", _run_refresh, {"exclusive": True}))
        core_prereqs = ["data_cache"]

    if do_native:
        def _run_native(_pcb: Any, _ce: threading.Event) -> None:
            rt = ops["load_rt"]()
            deployment.require_current(game_closed=True)
            for line in apply_native_profile(rt["game_dir"], rt["cfg"], rt["paths"]["out_dir"]):
                print(f"[NATIVE] {line}")

        subjobs.append(("Graphics patch", "native", _run_native, {"exclusive": True, "depends_on": core_prereqs}))

    balanced = ops["balanced_cpu"](len(plan["tanks_build"]) + (1 if plan["camos_build"] else 0))
    all_specs = resolve_albedo_tank_specs(cfg, cfg["game_dir"])
    for t_key in plan["tanks_build"]:
        t_label = all_specs[t_key].get("display_name") or t_key
        subjobs.append((t_label, t_key, lambda pcb, ce, k=t_key, cw=balanced: ops["build_tank"](k, pcb, ce, cpu_workers=cw)))
    for t_key in plan["tanks_sync"]:
        spec = all_specs[t_key]
        t_label = f"Sync {spec.get('display_name') or t_key}"

        def _sync_tank(_pcb: Any, ce: threading.Event, name=spec["wotmod"], mid=tank_meta_id(t_key)) -> None:
            deployment.require_current(game_closed=True)
            _sync_wotmod(os.path.join(out_dir, name), name, out_dir, False, deployment.mods_dir,
                         cancel_event=ce, meta_id=mid, prune_legacy=False)

        subjobs.append((t_label, t_key, _sync_tank))

    if plan["camos_build"]:
        subjobs.append(("Camouflages", "camos", lambda pcb, ce, cw=balanced: ops["build_camos"](pcb, ce, cpu_workers=cw)))
    elif plan["camos_sync"]:
        def _sync_camos(_pcb: Any, ce: threading.Event) -> None:
            rt = ops["load_rt"]()
            rt_out = rt["paths"]["out_dir"]
            deployment.require_current(game_closed=True)
            _sync_wotmod(os.path.join(rt_out, CAMOS_WOTMOD), CAMOS_WOTMOD, rt_out, False, rt["mods_dir"],
                         cancel_event=ce, meta_id=CAMOS_META_ID, prune_legacy=False)

        subjobs.append(("Sync Camouflages", "camos", _sync_camos))

    if plan.get("attachments_action") == "build":
        subjobs.append(("3D Attachments", "attachments", ops["build_attachments"], {"exclusive": True}))
    elif plan.get("attachments_action") == "sync":
        subjobs.append(("Sync 3D Attachments", "attachments", lambda _pcb, ce: (
            deployment.require_current(game_closed=True),
            sync_attachment_package(Path(out_dir) / ATTACHMENT_WOTMOD, deployment.mods_dir, ce),
        )[-1]))

    if plan.get("replay_studio_action") == "build":
        subjobs.append(("Camera Studio", "replay_studio", ops["build_replay_studio"], {"exclusive": True}))
    elif plan.get("replay_studio_action") == "sync":
        subjobs.append(("Sync Camera Studio", "replay_studio", lambda _pcb, ce: (
            deployment.require_current(game_closed=True),
            sync_camera_studio_package(Path(out_dir) / REPLAY_STUDIO_WOTMOD, deployment.mods_dir, ce),
        )[-1]))

    if blocked:
        def _report_blocked(_pcb: Any, _ce: threading.Event) -> None:
            raise RuntimeError(blocked)

        subjobs.append(("Blocked changes", None, _report_blocked, {"exclusive": True}))

    with mutation_lock(cfg["game_dir"], out_dir):
        remove_stale_build_temp_files(out_dir)
        res = _run_subjobs(subjobs, emitter, cancel_event)

    if res["cancelled"] or cancel_event.is_set():
        emitter.emit("error", message="Build cancelled", code="cancelled", cancelled=True)
        return 2
    if res["errors"]:
        msg = res["errors"][0] if len(res["errors"]) == 1 else "Some steps failed. The log has the details."
        emitter.emit("error", message=msg, code="runtime_error", cancelled=False)
        return 1
    emitter.emit("result", ok=True, already_synced=False, message="Applying to the game completed",
                 data_cache_refreshed=res["data_cache_refreshed"])
    return 0


def _run_build(args: argparse.Namespace, emitter: _JsonLineEmitter, cancel_event: threading.Event) -> int:
    from textures.scripts.wot_discovery import CONFIG_IO_LOCK, effective_camo_scale, resolve_camo_specs, selected_camo_paths
    from textures.scripts.wot_lock import remove_stale_build_temp_files
    from unified.unified_core import (
        ClientDeploymentTarget,
        ensure_unified_config,
        mutation_lock,
        resolve_albedo_tank_specs,
        selected_attachment_ids,
    )

    target = str(args.target or "all")
    with CONFIG_IO_LOCK:
        cfg = ensure_unified_config(args.config)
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

    def _rebuild_core(pcb: Any, ce: threading.Event) -> Dict[str, Any]:
        ops["build_core"](pcb, ce)
        return {"data_cache_refreshed": deployment.refresh_vehicle_data(force=(target == "all"))}

    if target == "all":
        active_tanks = resolve_albedo_tank_specs(cfg, cfg["game_dir"])
        balanced = ops["balanced_cpu"](len(active_tanks) + (1 if camo_specs else 0))
        subjobs: List[tuple] = [("Graphics pack", "core", _rebuild_core)]
        for t_key, spec in active_tanks.items():
            t_label = spec.get("display_name") or t_key
            subjobs.append((t_label, t_key, lambda pcb, ce, k=t_key, cw=balanced: ops["build_tank"](k, pcb, ce, cpu_workers=cw)))
        if camo_specs:
            subjobs.append(("Camouflages", "camos", lambda pcb, ce, cw=balanced: ops["build_camos"](pcb, ce, cpu_workers=cw)))
        if selected_attachment_ids(cfg):
            subjobs.append(("3D Attachments", "attachments", ops["build_attachments"], {"exclusive": True}))
        if cfg.get("replay_cam_enabled", True):
            subjobs.append(("Camera Studio", "replay_studio", ops["build_replay_studio"], {"exclusive": True}))
    elif target == "core":
        subjobs = [("Graphics pack", "core", _rebuild_core)]
    elif target == "camos":
        subjobs = [("Camouflages", "camos", ops["build_camos"])]
    elif target == "replay_studio":
        subjobs = [("Camera Studio", "replay_studio", ops["build_replay_studio"])]
    elif target == "attachments":
        subjobs = [("3D Attachments", "attachments", ops["build_attachments"])]
    else:
        subjobs = [(target, target, lambda pcb, ce: ops["build_tank"](target, pcb, ce))]

    with mutation_lock(cfg["game_dir"], out_dir):
        remove_stale_build_temp_files(out_dir)
        res = _run_subjobs(subjobs, emitter, cancel_event)

    if res["cancelled"] or cancel_event.is_set():
        emitter.emit("error", message="Build cancelled", code="cancelled", cancelled=True)
        return 2
    if res["errors"]:
        msg = res["errors"][0] if len(res["errors"]) == 1 else "Some steps failed. The log has the details."
        emitter.emit("error", message=msg, code="runtime_error", cancelled=False)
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
    emitter.emit("result", ok=True, message="Removing everything completed", data=res)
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
    from textures.scripts.wot_discovery import CONFIG_IO_LOCK, normalize_paths, save_config
    from unified.unified_core import (
        ensure_unified_config,
        finalize_storage_migration_cleanup,
        migrate_storage_folders,
        mutation_lock,
    )

    if args.paths_json:
        raw_paths = json.loads(args.paths_json)
        if not isinstance(raw_paths, dict):
            raise ValueError("--paths-json must decode to a JSON object")
    else:
        raw_paths = {
            "storage_root": args.storage_root or "",
            "custom_folders": bool(args.custom_folders),
            "cache_dir": args.cache_dir or "",
            "out_dir": args.out_dir or "",
        }
    with CONFIG_IO_LOCK:
        cfg = ensure_unified_config(args.config)
        old_paths = _runtime_paths(cfg)
        norm_paths = normalize_paths(raw_paths)
        new_paths = _runtime_paths({**cfg, "paths": norm_paths})

    migrate_storage_folders(old_paths, new_paths, move_files=False)
    needs_move = bool(args.move_files) and any(
        os.path.normcase(os.path.realpath(old_paths[k])) != os.path.normcase(os.path.realpath(new_paths[k]))
        and os.path.isdir(old_paths[k])
        for k in ("cache_dir", "out_dir")
    )
    pcb = _make_progress_cb(emitter, "storage:migrate", "migrate")
    if not needs_move:
        with mutation_lock(old_paths["out_dir"], new_paths["out_dir"]), CONFIG_IO_LOCK:
            fresh = ensure_unified_config(args.config)
            fresh["paths"] = norm_paths
            save_config(fresh, args.config)
        emitter.emit("result", ok=True, moved=False, paths=new_paths, message="Storage folders updated")
        return 0

    with mutation_lock(old_paths["out_dir"], new_paths["out_dir"]):
        res = migrate_storage_folders(old_paths, new_paths, move_files=True, progress_cb=pcb, cancel_event=cancel_event)
        with CONFIG_IO_LOCK:
            fresh = ensure_unified_config(args.config)
            fresh["paths"] = norm_paths
            save_config(fresh, args.config)
        cleanup = finalize_storage_migration_cleanup(res["copied_sources"])
    emitter.emit("result", ok=True, moved=True, paths=new_paths, message="Storage folders moved",
                 data={**res, "cleanup": cleanup})
    return 0


def _run_fsr_replay(args: argparse.Namespace, emitter: _JsonLineEmitter) -> int:
    from unified.replay_lab.fsr_replay import CLIENT as FSR_CLIENT, check_replay, run as run_fsr, status as fsr_status
    from unified.unified_core import ensure_unified_config, mutation_lock
    from unified.inspector.capture_api import capture_folder

    cfg = ensure_unified_config(args.config)
    game_dir = cfg.get("game_dir", "")
    st = fsr_status(game_dir)
    if st["reason"]:
        raise ValueError(st["reason"])
    if args.capture and not st.get("capture"):
        raise ValueError(st.get("capture_reason") or "F10 frames aren't available in FSR replays.")
    meta = check_replay(args.replay_path)
    frames = str(capture_folder(cfg)) if args.capture else ""
    with mutation_lock(str(FSR_CLIENT), str(FSR_CLIENT)):
        res = run_fsr(game_dir, args.replay_path, args.mods, frames)
    emitter.emit("result", ok=True, message=f"FSR replay finished: {meta['filename']}", data=res)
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
    with mutation_lock(cfg["game_dir"], paths["out_dir"]):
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
    with mutation_lock(cfg["game_dir"], paths["out_dir"]):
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

    body = export_diagnostics(args.config)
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
    res = capture_tools_for(_DummyServer()).action(cfg, payload)
    emitter.emit("result", ok=True, message="ok", data=res)
    return 0


def _run_fsr_status(args: argparse.Namespace, emitter: _JsonLineEmitter) -> int:
    from unified.replay_lab import fsr_replay

    game_dir = args.game_dir or ""
    if not game_dir and os.path.isfile(args.config):
        game_dir = load_config(args.config).get("game_dir") or ""
    emitter.emit("result", ok=True, message="ok", data=fsr_replay.status(game_dir))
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

    p_verify = sub.add_parser("verify", help="Verify installation")
    p_verify.add_argument("--game-dir", default=None)

    sub.add_parser("stock", help="Restore stock game files")

    p_setup = sub.add_parser("setup-run", help="Run a setup assistant action")
    p_setup.add_argument("--action", required=True, choices=("tools", "directml", "models", "renderdoc"))

    p_mig = sub.add_parser("migrate", help="Migrate storage folders")
    p_mig.add_argument("--paths-json", default=None)
    p_mig.add_argument("--storage-root", default="")
    p_mig.add_argument("--cache-dir", default="")
    p_mig.add_argument("--out-dir", default="")
    p_mig.add_argument("--custom-folders", action="store_true")
    p_mig.add_argument("--move-files", dest="move_files", action="store_true", default=True)
    p_mig.add_argument("--no-move-files", dest="move_files", action="store_false")

    p_fsr = sub.add_parser("fsr-replay", help="Run an FSR 4.1.2 lab replay")
    p_fsr.add_argument("--replay-path", required=True)
    p_fsr.add_argument("--mods", dest="mods", action="store_true", default=True)
    p_fsr.add_argument("--no-mods", dest="mods", action="store_false")
    p_fsr.add_argument("--capture", dest="capture", action="store_true", default=False)
    p_fsr.add_argument("--no-capture", dest="capture", action="store_false")

    sub.add_parser("cache-report", help="Classify upscaled cache usage")
    sub.add_parser("storage-tanks", help="Inspect per-tank cache ownership")
    sub.add_parser("prune-cache", help="Prune unused upscaled cache files")

    p_clear_tank = sub.add_parser("clear-tank-cache", help="Clear upscaled cache for a tank")
    p_clear_tank.add_argument("--tank", required=True)

    sub.add_parser("diagnostics-export", help="Export sanitized diagnostics zip")

    p_insp_pic = sub.add_parser("inspector-picture", help="Extract .rdc capture thumbnail")
    p_insp_pic.add_argument("--name", required=True)

    sub.add_parser("inspector-action", help="Execute Frame Inspector action (JSON on stdin)")

    p_fsr_st = sub.add_parser("fsr-status", help="Inspect FSR 4.1 replay lab status")
    p_fsr_st.add_argument("--game-dir", default="")
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    orig_out = sys.stdout
    orig_err = sys.stderr
    emitter = _JsonLineEmitter(orig_out)
    out_log = _LogStream(emitter, "info")
    err_log = _LogStream(emitter, "err")
    cancel_event = threading.Event()
    _install_cancellation(cancel_event)

    try:
        parser = build_parser()
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 2

    sys.stdout = out_log  # type: ignore[assignment]
    sys.stderr = err_log  # type: ignore[assignment]
    try:
        cmd = args.command
        if cmd == "probe-compute":
            rc = _run_probe_compute(args, emitter)
        elif cmd == "attachment-assets":
            rc = _run_attachment_assets(args, emitter)
        elif cmd == "apply-core":
            rc = _run_apply_core(args, emitter, cancel_event)
        elif cmd == "build":
            rc = _run_build(args, emitter, cancel_event)
        elif cmd == "verify":
            rc = _run_verify(args, emitter)
        elif cmd == "stock":
            rc = _run_stock(args, emitter)
        elif cmd == "setup-run":
            rc = _run_setup(args, emitter, cancel_event)
        elif cmd == "migrate":
            rc = _run_migrate(args, emitter, cancel_event)
        elif cmd == "fsr-replay":
            rc = _run_fsr_replay(args, emitter)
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
        elif cmd == "fsr-status":
            rc = _run_fsr_status(args, emitter)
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
        code = "busy" if "another" in msg.lower() or "running" in msg.lower() else "runtime_error"
        emitter.emit("error", message=msg, code=code, cancelled=False)
        rc = 1
    except Exception as err:
        if cancel_event.is_set():
            emitter.emit("error", message=str(err) or "Cancelled", code="cancelled", cancelled=True)
            rc = 2
        else:
            emitter.emit("error", message=str(err) or type(err).__name__, code="runtime_error", cancelled=False)
            rc = 1
    finally:
        out_log.flush()
        err_log.flush()
        sys.stdout = orig_out
        sys.stderr = orig_err
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
