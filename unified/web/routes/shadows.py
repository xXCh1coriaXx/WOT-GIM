from unified.web.router import route
from typing import Any, List
from textures.scripts.wot_discovery import CONFIG_IO_LOCK, effective_camo_scale, resolve_camo_specs, selected_camo_paths
from unified.unified_core import ClientDeploymentTarget, clean_stale_version_packages, ensure_unified_config, mutation_lock, resolve_albedo_tank_specs, restore_stock, selected_attachment_ids, stale_version_packages
from unified.replay_lab import is_wot_running
from unified.web.desktop_shell import _runtime_paths, _wg
from unified.core.publish import deploy_subjob, plan_packages
from unified.web.shadows_api import _dispatch_apply_sync, _make_build_runtime, start_verify_job


@route("GET", "/api/maintenance/stale-versions")
def handle_api_maintenance_stale_versions(self, data):
    try:
        cfg = ensure_unified_config(self.config_file_path)
        self._send_json(200, {"groups": stale_version_packages(cfg["game_dir"], cfg)})
    except (OSError, ValueError) as err:
        self._send_json(500, {"error": f"Couldn't look for old packages: {err}"})
    return


@route("POST", "/api/maintenance/clean-stale-versions")
def post_api_maintenance_clean_stale_versions(self, data):
    if _wg("is_wot_running", is_wot_running)():
        self._send_json(409, {"error": "Close World of Tanks first, then try again."})
        return
    try:
        cfg = ensure_unified_config(self.config_file_path)
        paths = _runtime_paths(cfg)
        with mutation_lock(cfg["game_dir"], paths["out_dir"]):
            res = clean_stale_version_packages(cfg["game_dir"], cfg, dry_run=False)
        self._send_json(200, res)
    except RuntimeError as err:
        self._send_json(409, {"error": str(err)})
    except (OSError, ValueError) as err:
        self._send_json(400 if isinstance(err, ValueError) else 500, {"error": str(err)})
    return


@route("POST", "/api/actions/apply-core")
def post_api_actions_apply_core(self, data):
    try:
        status_code, body = _dispatch_apply_sync(
            self.config_file_path, self.job_manager, apply_native_raw=data.get("apply_native"),
        )
    except (OSError, ValueError, TypeError, KeyError) as err:
        self._send_json(400, {"error": str(err)})
        return
    self._send_json(status_code, body)
    return


@route("POST", "/api/actions/build")
def post_api_actions_build(self, data):
    explicit_mark = data.get("mark")
    target = str(data.get("target", "all"))
    try:
        with CONFIG_IO_LOCK:
            cfg = ensure_unified_config(self.config_file_path)
            deployment = ClientDeploymentTarget.capture(cfg["game_dir"])
            camo_paths = selected_camo_paths(cfg)
            if target == "camos" and not camo_paths:
                self._send_json(400, {"error": "Select at least one camouflage texture first"})
                return
            should_build_camos = target == "camos" or (target == "all" and cfg.get("include_camos", True) and camo_paths)
            camo_specs = resolve_camo_specs(cfg["game_dir"], camo_paths, effective_camo_scale(cfg)) if should_build_camos else []

        ops = _make_build_runtime(cfg, deployment, self.job_manager, explicit_mark=explicit_mark)
        _balanced_cpu_workers = ops["balanced_cpu_workers"]
        _build_single_tank = ops["build_single_tank"]
        _build_core = ops["build_core"]
        _build_camos = ops["build_camos"]

        def _run(progress_cb, cancel_event):
            if target == "core":
                _build_core(progress_cb, cancel_event)
            elif target == "camos":
                _build_camos(progress_cb, cancel_event)
            elif target == "attachments":
                ops["build_attachments"](progress_cb, cancel_event)
            elif target == "replay_studio":
                ops["build_replay_studio"](progress_cb, cancel_event)
            elif target != "core":
                _build_single_tank(target, progress_cb, cancel_event)

        job_label = f"Build ({target})"
        job_target = None
        subjobs = None
        if target == "camos":
            job_label = "Camouflages"
            job_target = "camos"
        elif target == "core":
            job_label = "Graphics pack"
            job_target = "core"
        elif target == "attachments":
            job_label = "3D Attachments"
            job_target = "attachments"
        elif target == "replay_studio":
            job_label = "Camera Studio"
            job_target = "replay_studio"
        elif target == "all":
            active_tanks = resolve_albedo_tank_specs(cfg, cfg["game_dir"])
            balanced_workers = _balanced_cpu_workers(len(active_tanks) + (1 if camo_specs else 0))
            subjobs: List[Any] = [("Graphics pack", "core", _build_core)]
            for t_key, spec in active_tanks.items():
                t_label = spec.get("display_name") or t_key
                subjobs.append((
                    t_label,
                    t_key,
                    lambda pcb, ce, k=t_key, cw=balanced_workers: _build_single_tank(k, pcb, ce, cpu_workers=cw),
                ))
            if camo_specs:
                subjobs.append((
                    "Camouflages",
                    "camos",
                    lambda pcb, ce, cw=balanced_workers: _build_camos(pcb, ce, cpu_workers=cw),
                ))
            if selected_attachment_ids(cfg):
                subjobs.append(("3D Attachments", "attachments", ops["build_attachments"], {"exclusive": True}))
            if cfg.get("replay_cam_enabled", True):
                subjobs.append(("Camera Studio", "replay_studio", ops["build_replay_studio"], {"exclusive": True}))
        else:
            all_specs = resolve_albedo_tank_specs(cfg, cfg["game_dir"], include_disabled=True)
            if target in all_specs:
                job_label = all_specs[target].get("display_name") or target
            job_target = target

        paths = _runtime_paths(cfg)
        if subjobs is None:
            subjobs = [(job_label, job_target, _run)]
        if deployment.mods_dir:
            # Install only after every build succeeded, as one transaction.
            built = {item[1] for item in subjobs}
            specs = resolve_albedo_tank_specs(cfg, cfg["game_dir"], include_disabled=True)
            packages = plan_packages({
                "core_build": "core" in built, "tanks_build": sorted(k for k in built if k in specs),
                "camos_build": "camos" in built,
                "attachments_action": "build" if "attachments" in built else None,
                "replay_studio_action": "build" if "replay_studio" in built else None,
            }, paths["out_dir"], specs)
            subjobs.append(deploy_subjob(deployment, paths["out_dir"], packages, depends_on=sorted(built),
                                         force_refresh=target == "all"))
    except (OSError, ValueError, TypeError, KeyError) as err:
        self._send_json(400, {"error": str(err)})
        return

    if not self.job_manager.start(job_label, subjobs=subjobs, queueable=True,
                         lock_key=cfg["game_dir"], lock_out_dir=paths["out_dir"]):
        self._send_json(409, {"error": f"{job_label} is already queued or another task is running"})
        return
    self._send_json(202, {"ok": True, "started": f"build:{target}"})
    return


@route("POST", "/api/actions/verify")
def post_api_actions_verify(self, data):
    try:
        ok, msg = start_verify_job(self.config_file_path, self.job_manager)
    except (OSError, ValueError) as err:
        self._send_json(400, {"error": str(err)})
        return
    if not ok:
        self._send_json(409, {"error": msg})
        return
    self._send_json(202, {"ok": True, "started": "verify"})
    return


@route("POST", "/api/actions/stock")
def post_api_actions_stock(self, data):
    try:
        cfg = ensure_unified_config(self.config_file_path)
        paths = _runtime_paths(cfg)
        deployment = ClientDeploymentTarget.capture(cfg["game_dir"])
    except (OSError, ValueError) as err:
        self._send_json(400, {"error": str(err)})
        return

    def _run(_progress_cb, _cancel_event):
        deployment.require_current()
        result = restore_stock(deployment.game_dir, cfg, out_dir=paths["out_dir"])
        if isinstance(result, dict) and result.get("ok") is False:
            raise RuntimeError(result.get("detail") or result.get("message") or "; ".join(result.get("errors", [])) or "Restore failed")
        return result

    if not self.job_manager.start("Removing everything", _run, lock_key=cfg["game_dir"], lock_out_dir=paths["out_dir"]):
        self._send_json(409, {"error": "Another job is already running"})
        return
    self._send_json(202, {"ok": True, "started": "stock"})
    return


@route("POST", "/api/actions/cancel")
def post_api_actions_cancel(self, data):
    if self.job_manager.cancel():
        self._send_json(200, {"ok": True})
    else:
        self._send_json(409, {"error": "There is no active job to cancel"})
    return
