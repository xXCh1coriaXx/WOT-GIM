import os
from unified.web.router import route
from textures.scripts import app_paths
from textures.scripts.wot_discovery import CONFIG_IO_LOCK, DEFAULT_AM_MODEL, DEFAULT_ANM_MODEL, DEFAULT_MASK_MODEL, list_installed_models, save_config
from unified.web.config_api import _config_revision, _load_canonical_config, _merge_config_patch, _validate_and_normalize_config
from unified.web.desktop_shell import _runtime_paths
from unified.web.shadows_api import _plan_apply_sync

DEFAULT_REALESRGAN = os.path.join(app_paths.APP_ROOT, "tools", "realesrgan", "realesrgan-ncnn-vulkan.exe")


@route("GET", "/api/config")
def handle_api_config(self, data):
    try:
        cfg = _load_canonical_config(self.config_file_path)
    except (OSError, ValueError) as err:
        self._send_json(400, {"error": f"Couldn't read your settings: {err}"})
        return
    self._send_json(200, {
        "config": cfg,
        "revision": _config_revision(cfg),
        "available_models": list_installed_models(DEFAULT_REALESRGAN),
        "fixed_models": {"am": DEFAULT_AM_MODEL, "anm": DEFAULT_ANM_MODEL, "mask": DEFAULT_MASK_MODEL},
    })
    return


@route("POST", "/api/sync-plan")
def post_api_sync_plan(self, data):
    try:
        with CONFIG_IO_LOCK:
            disk = _load_canonical_config(self.config_file_path)
        candidate, conflicts, camos_touched, _ = _merge_config_patch(disk, data)
        if conflicts:
            self._send_json(409, {"error": "Settings changed on disk. Save your changes again to resolve the conflict."})
            return
        _validate_and_normalize_config(candidate, disk, self.config_file_path, validate_camos=camos_touched)
        plan, _ = _plan_apply_sync(candidate, _runtime_paths(candidate)["out_dir"])
    except (OSError, ValueError, TypeError, KeyError) as err:
        self._send_json(400, {"error": str(err)})
        return
    self._send_json(200, {"plan": plan})
    return


@route("POST", "/api/config")
def post_api_config(self, data):
    try:
        with CONFIG_IO_LOCK:
            current = _load_canonical_config(self.config_file_path)
            if data.get("revision") != _config_revision(current):
                self._send_json(409, {"error": "Your settings changed somewhere else. Reload them and try again."})
                return
            cfg_data = data.get("config")
            _validate_and_normalize_config(cfg_data, current, self.config_file_path, validate_camos=False)
            save_config(cfg_data, self.config_file_path)
            saved = _load_canonical_config(self.config_file_path)
        self._send_json(200, {
            "config": saved,
            "revision": _config_revision(saved),
            "available_models": list_installed_models(DEFAULT_REALESRGAN),
            "fixed_models": {"am": DEFAULT_AM_MODEL, "anm": DEFAULT_ANM_MODEL, "mask": DEFAULT_MASK_MODEL},
        })
    except Exception as err:
        self._send_json(400, {"error": str(err)})
    return


@route("PATCH", "/api/config")
def patch_config(self, payload):
    try:
        with CONFIG_IO_LOCK:
            disk = _load_canonical_config(self.config_file_path)
            disk_rev = _config_revision(disk)
            candidate, conflicts, camos_touched, merged = _merge_config_patch(disk, payload)
            if conflicts:
                self._send_json(409, {
                    "error": "Some settings were changed outside WOT G.I.M",
                    "code": "config_conflict",
                    "conflicts": conflicts,
                    "server_config": disk,
                    "server_revision": disk_rev,
                })
                return
            _validate_and_normalize_config(candidate, disk, self.config_file_path, validate_camos=camos_touched)
            save_config(candidate, self.config_file_path)
            saved = _load_canonical_config(self.config_file_path)
        self._send_json(200, {
            "config": saved,
            "revision": _config_revision(saved),
            "merged": merged,
            "available_models": list_installed_models(DEFAULT_REALESRGAN),
            "fixed_models": {"am": DEFAULT_AM_MODEL, "anm": DEFAULT_ANM_MODEL, "mask": DEFAULT_MASK_MODEL},
        })
    except Exception as err:
        self._send_json(400, {"error": str(err)})
