"""Build runtime, apply/sync dispatch, and verification job helpers."""

import copy
from textures.scripts import hw_compute
from typing import Any, Dict, List

from textures.scripts.wot_discovery import (
    CONFIG_IO_LOCK,
    DEFAULT_AM_MODEL,
    DEFAULT_ANM_MODEL,
    effective_attachment_scale,
    effective_camo_scale,
    resolve_camo_specs,
    selected_camo_paths,
)
from textures.scripts.attachment_textures import build_attachment_wotmod
from textures.scripts.build_mod import (
    build_camos_wotmod,
    build_texture_wotmod,
)
from unified.unified_core import (
    ClientDeploymentTarget,
    _any_native_enabled,
    apply_native_profile,
    build_camera_studio_wotmod,
    build_unified_core_wotmod,
    effective_compute_mode,
    ensure_unified_config,
    normalize_shadows,
    plan_sync,
    resolve_albedo_tank_specs,
    resolve_selected_attachment_textures,
    selected_attachment_ids,
)
from unified.core.publish import deploy_subjob, plan_packages
from unified.verify_unified import _inspect_native_shadow, run_unified_verification
from unified.web.desktop_shell import _runtime_paths, _wg
from unified.web.jobs import JobManager


def _make_build_runtime(
    cfg: Dict[str, Any],
    deployment: ClientDeploymentTarget,
    job_mgr: JobManager,
    explicit_mark: Any = None,
) -> Dict[str, Any]:
    """Create shared runtime/build callables for /api/actions/apply-core, /build, and tray actions."""
    def _load_runtime_cfg() -> Dict[str, Any]:
        deployment.require_current()
        fresh_cfg = copy.deepcopy(cfg)
        gdir = deployment.game_dir
        compute_mode = str(fresh_cfg.get("compute_mode", "auto"))
        upscale_mode = fresh_cfg.get("upscale_mode", "ai")
        return {
            "cfg": fresh_cfg,
            "paths": _runtime_paths(fresh_cfg),
            "game_dir": gdir,
            "mods_dir": deployment.mods_dir,
            "am_model": fresh_cfg.get("am_model", DEFAULT_AM_MODEL),
            "anm_model": fresh_cfg.get("anm_model", DEFAULT_ANM_MODEL),
            "gpu_id": int(fresh_cfg.get("gpu_id", 0)),
            "e_cores_only": bool(fresh_cfg.get("e_cores_only", True)),
            "upscale_mode": upscale_mode,
            "compute_mode": compute_mode,
            "attachment_compute_mode": effective_compute_mode(compute_mode),
            "tank_badge_map": {
                t.get("key"): bool(t.get("mark_badges", False))
                for t in fresh_cfg.get("tanks", [])
                if t.get("key")
            },
            "camo_mark": bool(explicit_mark) if explicit_mark is not None else bool(fresh_cfg.get("camo_mark_badges", False)),
        }

    def _balanced_cpu_workers(parallel_targets: int) -> int:
        if parallel_targets <= 1:
            return 0
        recommended = hw_compute.detect_cpu_topology()["recommended_workers"]
        return max(2, recommended // min(job_mgr.max_parallel, parallel_targets))

    def _build_single_tank(t_key: str, progress_cb, cancel_event, cpu_workers: int = 0):
        rt = _load_runtime_cfg()
        paths = rt["paths"]
        all_specs = resolve_albedo_tank_specs(rt["cfg"], rt["game_dir"], include_disabled=True)
        if t_key not in all_specs:
            raise ValueError(f"Unknown build target: {t_key}")
        spec = all_specs[t_key]
        tank_mark = bool(explicit_mark) if explicit_mark is not None else rt["tank_badge_map"].get(t_key, False)
        _wg("build_texture_wotmod", build_texture_wotmod)(
            tank_key=t_key, game_dir=rt["game_dir"], out_dir=paths["out_dir"], cache_dir=paths["cache_dir"],
            mark_badges=tank_mark, rebuild_cache=False,
            am_model=rt["am_model"], anm_model=rt["anm_model"], gpu_id=rt["gpu_id"],
            tank_spec=spec, progress_cb=progress_cb, cancel_event=cancel_event,
            e_cores_only=rt["e_cores_only"], upscale_mode=rt["upscale_mode"], compute_mode=rt["compute_mode"],
            cpu_workers=cpu_workers,
        )

    def _build_core(progress_cb, cancel_event):
        rt = _load_runtime_cfg()
        paths = rt["paths"]
        _wg("build_unified_core_wotmod", build_unified_core_wotmod)(rt["game_dir"], rt["cfg"], out_dir=paths["out_dir"],
                                        progress_cb=progress_cb, cancel_event=cancel_event)

    def _build_camos(progress_cb, cancel_event, cpu_workers: int = 0):
        rt = _load_runtime_cfg()
        paths = rt["paths"]
        fresh_camo_paths = selected_camo_paths(rt["cfg"])
        fresh_camo_specs = resolve_camo_specs(
            rt["game_dir"], fresh_camo_paths, effective_camo_scale(rt["cfg"])
        )
        if not fresh_camo_specs:
            raise ValueError("Select at least one camouflage texture first")
        _wg("build_camos_wotmod", build_camos_wotmod)(
            game_dir=rt["game_dir"], out_dir=paths["out_dir"], cache_dir=paths["cache_dir"],
            rebuild_cache=False, am_model=rt["am_model"], gpu_id=rt["gpu_id"],
            progress_cb=progress_cb, cancel_event=cancel_event,
            e_cores_only=rt["e_cores_only"], upscale_mode=rt["upscale_mode"], compute_mode=rt["compute_mode"],
            camo_specs=fresh_camo_specs, mark_badges=rt["camo_mark"],
            cpu_workers=cpu_workers,
        )

    def _build_attachments(progress_cb, cancel_event):
        rt = _load_runtime_cfg()
        paths = rt["paths"]
        ids = selected_attachment_ids(rt["cfg"])
        if not ids:
            raise ValueError("Select at least one 3D attachment first")
        assets = resolve_selected_attachment_textures(rt["game_dir"], ids)
        build_attachment_wotmod(
            rt["game_dir"], paths["out_dir"], assets, upscale_mode=rt["upscale_mode"], compute_mode=rt["attachment_compute_mode"],
            e_cores_only=rt["e_cores_only"], progress_cb=progress_cb, cancel_event=cancel_event,
            cache_dir=paths["attachment_cache_dir"], gpu_id=rt["gpu_id"], scale=effective_attachment_scale(rt["cfg"]),
        )

    def _build_replay_studio(progress_cb, cancel_event):
        rt = _load_runtime_cfg()
        paths = rt["paths"]
        build_camera_studio_wotmod(paths["out_dir"], progress_cb=progress_cb, cancel_event=cancel_event, game_dir=rt["game_dir"])

    return {
        "load_runtime_cfg": _load_runtime_cfg,
        "balanced_cpu_workers": _balanced_cpu_workers,
        "build_single_tank": _build_single_tank,
        "build_core": _build_core,
        "build_camos": _build_camos,
        "build_attachments": _build_attachments,
        "build_replay_studio": _build_replay_studio,
    }


def _plan_apply_sync(cfg: Dict[str, Any], out_dir: str) -> tuple[Dict[str, Any], Dict[str, Any]]:
    native = _wg("_inspect_native_shadow", _inspect_native_shadow)(cfg["game_dir"], normalize_shadows(cfg.get("shadows")))
    return plan_sync(cfg["game_dir"], out_dir, cfg, native_status=native), native


def _dispatch_apply_sync(
    config_path: str,
    job_mgr: JobManager,
    *,
    apply_native_raw: Any = None,
) -> tuple[int, Dict[str, Any]]:
    with CONFIG_IO_LOCK:
        cfg = ensure_unified_config(config_path)
    paths = _runtime_paths(cfg)
    out_dir = paths["out_dir"]
    deployment = ClientDeploymentTarget.capture(cfg["game_dir"])
    shadows_cfg = normalize_shadows(cfg.get("shadows"))
    plan, native_st = _plan_apply_sync(cfg, out_dir)
    if not plan["valid"]:
        return 400, {"error": f"World of Tanks isn't in the game folder: {cfg['game_dir']}"}

    do_native = bool(plan["native_apply"]) and (apply_native_raw is None or bool(apply_native_raw))
    if apply_native_raw:
        if (native_st.get("needs_apply") or _any_native_enabled(shadows_cfg)) and native_st.get("blocked_reason"):
            return 400, {"error": native_st["blocked_reason"]}

    blocker_keys = ("camos_error", "attachments_error", "replay_studio_error")
    blocked = "\n".join([*(plan[key] for key in blocker_keys if plan.get(key)), *plan.get("package_errors", [])])
    if plan["total_actions"] == 0 and not do_native:
        if blocked:
            return 400, {"error": blocked}
        reason = plan.get("native_blocked_reason") if apply_native_raw is None else None
        message = f"Packages are up to date. Native options skipped: {reason}" if reason else "Everything is already up to date"
        return 200, {"ok": True, "already_synced": True, "message": message}

    ops = _make_build_runtime(cfg, deployment, job_mgr)
    all_specs = resolve_albedo_tank_specs(cfg, cfg["game_dir"])
    # Build everything into out_dir first; the game is touched only by the final deploy step.
    subjobs: List[Any] = []
    if plan["core_build"]:
        subjobs.append(("Graphics pack", "core", ops["build_core"]))
    balanced_workers = ops["balanced_cpu_workers"](len(plan["tanks_build"]) + (1 if plan["camos_build"] else 0))
    for t_key in plan["tanks_build"]:
        t_label = all_specs[t_key].get("display_name") or t_key
        subjobs.append((t_label, t_key, lambda pcb, ce, k=t_key, cw=balanced_workers: ops["build_single_tank"](k, pcb, ce, cpu_workers=cw)))
    if plan["camos_build"]:
        subjobs.append(("Camouflages", "camos", lambda pcb, ce, cw=balanced_workers: ops["build_camos"](pcb, ce, cpu_workers=cw)))
    if plan.get("attachments_action") == "build":
        subjobs.append(("3D Attachments", "attachments", ops["build_attachments"], {"exclusive": True}))
    if plan.get("replay_studio_action") == "build":
        subjobs.append(("Camera Studio", "replay_studio", ops["build_replay_studio"], {"exclusive": True}))

    def _native() -> List[str]:
        rt = ops["load_runtime_cfg"]()
        return _wg("apply_native_profile", apply_native_profile)(rt["game_dir"], rt["cfg"], rt["paths"]["out_dir"])

    subjobs.append(deploy_subjob(
        deployment, out_dir, plan_packages(plan, out_dir, all_specs), plan=plan,
        depends_on=[item[1] for item in subjobs], native=_native if do_native else None,
    ))
    if blocked:
        def _report_blocked_changes(_pcb, _ce):
            raise RuntimeError(blocked)

        subjobs.append(("Blocked changes", None, _report_blocked_changes, {"exclusive": True}))

    label = "Apply Core & Native" if apply_native_raw is True else "Applying to the game"
    if not job_mgr.start(label, subjobs=subjobs, queueable=True, lock_key=cfg["game_dir"], lock_out_dir=out_dir):
        return 409, {"error": "Another job is already running"}
    return 202, {"ok": True, "started": "apply-core", "subjobs": len(subjobs)}


def start_apply_sync_job(config_path: str, job_mgr: JobManager) -> tuple[bool, str]:
    """In-process helper to trigger Apply & Sync (shared by HTTP API and tray menu)."""
    status, body = _dispatch_apply_sync(config_path, job_mgr, apply_native_raw=None)
    if status == 202:
        return True, f"Applying to the game ({body.get('subjobs', 0)} tasks)"
    if status == 200:
        return True, str(body.get("message", "Everything is already up to date"))
    return False, str(body.get("error", "Couldn't apply to the game"))


def start_verify_job(config_path: str, job_mgr: JobManager) -> tuple[bool, str]:
    """In-process helper to trigger Unified Verification (shared by HTTP API and tray menu)."""
    cfg = ensure_unified_config(config_path)
    paths = _runtime_paths(cfg)

    def _run(progress_cb, _cancel_event):
        return run_unified_verification(
            out_dir=paths["out_dir"], game_dir=cfg["game_dir"], config=cfg, progress_cb=progress_cb,
        )

    if not job_mgr.start("Checking the installation", _run):
        return False, "Another job is already running"
    return True, "Verification started"
