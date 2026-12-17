from unified.web.router import route
import os
from typing import Any, Dict
from textures.scripts import app_paths
from textures.scripts import cache_report
from textures.scripts import ov_upscaler
from textures.scripts import wot_locate
from textures.scripts.wot_discovery import CONFIG_IO_LOCK, normalize_paths, save_config
from textures.scripts.wot_common import tank_key_for
from unified.unified_core import ensure_unified_config, finalize_storage_migration_cleanup, migrate_storage_folders, mutation_lock
from unified.web.config_api import _config_revision, _load_canonical_config
from unified.web.desktop_shell import _runtime_paths, _wg

DEFAULT_CACHE_DIR = app_paths.CACHE_DIR
DEFAULT_OUT_DIR = app_paths.OUT_DIR


@route("GET", "/api/storage")
def handle_api_storage(self, data):
    try:
        cfg = ensure_unified_config(self.config_file_path)
        resolved = _runtime_paths(cfg)
        body = {
            "paths": resolved,
            "config_paths": normalize_paths(cfg.get("paths")),
            "defaults": {
                "out_dir": _wg("DEFAULT_OUT_DIR", DEFAULT_OUT_DIR),
                "cache_dir": _wg("DEFAULT_CACHE_DIR", DEFAULT_CACHE_DIR),
                "ov_cache_dir": app_paths.OV_CACHE_DIR,
            },
        }
        # Usage walks every folder and game detection walks drives: each only runs when asked for.
        if data.get("usage", ["1"])[0] != "0":
            scanned: Dict[str, Any] = {}
            usage = {}
            for key in ("cache_dir", "out_dir", "ov_cache_dir", "storage_root"):
                same = os.path.normcase(os.path.abspath(resolved[key] or ""))
                if same not in scanned:
                    scanned[same] = app_paths.dir_size_and_free(resolved[key])
                usage[key] = scanned[same]
            body["usage"] = usage
        if data.get("game_dirs", ["0"])[0] == "1":
            body["detected_game_dirs"] = wot_locate.find_game_dirs()
        self._send_json(200, body)
    except (OSError, ValueError) as err:
        self._send_json(500, {"error": f"Couldn't read the storage folders: {err}"})
    return


@route("GET", "/api/maintenance/unused-cache")
def handle_api_maintenance_unused_cache(self, data):
    try:
        cfg = ensure_unified_config(self.config_file_path)
        paths = _runtime_paths(cfg)
        report = cache_report.classify(cfg, paths["cache_dir"])
        totals = report.get("totals", {})
        self._send_json(200, {
            "cache_dir": paths["cache_dir"],
            "unused_count": sum(t.get("orphan_files", 0) for t in totals.values()),
            "unused_bytes": sum(t.get("orphan_bytes", 0) for t in totals.values()),
            "live_count": sum(t.get("live_files", 0) for t in totals.values()),
            "live_bytes": sum(t.get("live_bytes", 0) for t in totals.values()),
            "by_category": totals,
            "warnings": report.get("warnings", []),
        })
    except (OSError, ValueError) as err:
        self._send_json(500, {"error": f"Couldn't check the finished upscales: {err}"})
    return


@route("GET", "/api/storage/tanks")
def handle_api_storage_tanks(self, data):
    try:
        cfg = ensure_unified_config(self.config_file_path)
        paths = _runtime_paths(cfg)
        owned = cache_report.tank_cache_ownership(cfg, paths["cache_dir"])
        tanks = [
            {
                "key": key,
                "name": info["name"],
                "files": len(info["files"]),
                "bytes": sum(size for _name, size in info["files"]),
                "shared_files": info["shared_files"],
            }
            for key, info in owned["tanks"].items()
        ]
        self._send_json(200, {"cache_dir": paths["cache_dir"], "tanks": tanks, "warnings": owned["warnings"]})
    except (OSError, ValueError, KeyError) as err:
        self._send_json(500, {"error": f"Couldn't measure the tank upscales: {err}"})
    return


@route("POST", "/api/storage/tanks/clear")
def post_api_storage_tanks_clear(self, data):
    key = data.get("tank")
    if not isinstance(key, str) or not key:
        self._send_json(400, {"error": "tank is required"})
        return
    try:
        cfg = ensure_unified_config(self.config_file_path)
    except (OSError, ValueError) as err:
        self._send_json(400, {"error": str(err)})
        return
    if key not in {tank_key_for(t) for t in cfg.get("tanks", []) if isinstance(t, dict)}:
        self._send_json(400, {"error": f"Unknown tank: {key}"})
        return
    if self.job_manager.is_running():
        self._send_json(409, {"error": "Another job is already running"})
        return
    paths = _runtime_paths(cfg)
    try:
        with mutation_lock(cfg["game_dir"], paths["out_dir"]):
            res = cache_report.clear_tank_cache(cfg, paths["cache_dir"], key)
        self._send_json(200, {
            "ok": True,
            "tank": key,
            "deleted_files": res["deleted_files"],
            "deleted_bytes": res["deleted_bytes"],
            "errors": res["errors"],
        })
    except RuntimeError as err:
        self._send_json(409, {"error": str(err)})
    except (OSError, ValueError, KeyError) as err:
        self._send_json(500, {"error": str(err)})
    return


@route("POST", "/api/storage/migrate")
def post_api_storage_migrate(self, data):
    raw_paths = data.get("paths")
    if not isinstance(raw_paths, dict):
        self._send_json(400, {"error": "paths object is required"})
        return
    move_files = bool(data.get("move_files", True))
    try:
        with CONFIG_IO_LOCK:
            cfg = ensure_unified_config(self.config_file_path)
            old_paths = _runtime_paths(cfg)
            norm_paths = normalize_paths(raw_paths)
            new_cfg = {**cfg, "paths": norm_paths}
            new_paths = _runtime_paths(new_cfg)
        migrate_storage_folders(old_paths, new_paths, move_files=False)
    except (OSError, ValueError) as err:
        self._send_json(400, {"error": str(err)})
        return

    needs_physical_move = move_files and any(
        os.path.normcase(os.path.realpath(old_paths[k])) != os.path.normcase(os.path.realpath(new_paths[k]))
        and os.path.isdir(old_paths[k])
        for k in ("cache_dir", "out_dir", "ov_cache_dir")
    )

    extra_locks = (
        old_paths["cache_dir"], new_paths["cache_dir"],
        old_paths["ov_cache_dir"], new_paths["ov_cache_dir"],
    )

    def _same_storage_paths(left: Dict[str, Any], right: Dict[str, Any]) -> bool:
        return all(
            os.path.normcase(os.path.realpath(left[k])) == os.path.normcase(os.path.realpath(right[k]))
            for k in ("cache_dir", "out_dir", "ov_cache_dir")
        )

    if not needs_physical_move:
        if self.job_manager.is_running():
            self._send_json(409, {"error": "Another job is already running"})
            return
        try:
            with mutation_lock(old_paths["out_dir"], new_paths["out_dir"], *extra_locks), CONFIG_IO_LOCK:
                fresh_cfg = _load_canonical_config(self.config_file_path)
                locked_old = _runtime_paths(fresh_cfg)
                if not _same_storage_paths(locked_old, old_paths):
                    self._send_json(409, {"error": "Storage folders changed concurrently. Please try again."})
                    return
                fresh_cfg["paths"] = norm_paths
                save_config(fresh_cfg, self.config_file_path)
                saved = _load_canonical_config(self.config_file_path)
            ov_upscaler.set_ov_cache_dir(new_paths["ov_cache_dir"])
            self._send_json(200, {
                "ok": True,
                "moved": False,
                "paths": new_paths,
                "config": saved,
                "revision": _config_revision(saved),
            })
        except RuntimeError as err:
            self._send_json(409, {"error": str(err)})
        except OSError as err:
            self._send_json(500, {"error": str(err)})
        return

    def _run_migrate(progress_cb, cancel_event):
        with CONFIG_IO_LOCK:
            locked_cfg = ensure_unified_config(self.config_file_path)
            locked_old = _runtime_paths(locked_cfg)
        if not _same_storage_paths(locked_old, old_paths):
            raise RuntimeError("Storage folders changed before migration started. Please try again.")
        res = migrate_storage_folders(
            locked_old,
            new_paths,
            move_files=True,
            progress_cb=progress_cb,
            cancel_event=cancel_event,
        )
        with CONFIG_IO_LOCK:
            fresh_cfg = ensure_unified_config(self.config_file_path)
            fresh_cfg["paths"] = norm_paths
            save_config(fresh_cfg, self.config_file_path)
        cleanup_res = finalize_storage_migration_cleanup(res["copied_sources"])
        for junc in cleanup_res.get("skipped_junctions", []):
            print(f"[MIGRATE] Preserved symlink/junction folder: {junc}")
        for err_msg in cleanup_res.get("errors", []):
            print(f"[WARN] {err_msg}")
        ov_upscaler.set_ov_cache_dir(new_paths["ov_cache_dir"])
        return {**res, "cleanup": cleanup_res, "paths": new_paths}

    if not self.job_manager.start(
        "Moving your files",
        _run_migrate,
        target="storage:migrate",
        lock_key=old_paths["out_dir"],
        lock_out_dir=new_paths["out_dir"],
        extra_lock_dirs=extra_locks,
    ):
        self._send_json(409, {"error": "Another job is already running"})
        return
    self._send_json(202, {"ok": True, "started": "storage:migrate"})
    return


@route("POST", "/api/maintenance/prune-unused-cache")
def post_api_maintenance_prune_unused_cache(self, data):
    try:
        cfg = ensure_unified_config(self.config_file_path)
        paths = _runtime_paths(cfg)
        with mutation_lock(cfg["game_dir"], paths["out_dir"]):
            res = cache_report.prune_unused_cache(cfg, paths["cache_dir"])
        self._send_json(200, res)
    except RuntimeError as err:
        self._send_json(409, {"error": str(err)})
    except (OSError, ValueError) as err:
        self._send_json(400 if isinstance(err, ValueError) else 500, {"error": str(err)})
    return
