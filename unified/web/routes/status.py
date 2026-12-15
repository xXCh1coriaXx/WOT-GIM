from unified.web.desktop_shell import _load_gui_state, _runtime_paths, _update_gui_state, _valid_ui_tab
from unified import running_instances
from unified.web.router import route
from textures.scripts import app_paths, hw_compute
from textures.scripts.wot_discovery import (
    DEFAULT_AM_MODEL,
    DEFAULT_ANM_MODEL,
    DEFAULT_MASK_MODEL,
    list_installed_models,
    rescan_client_catalogs,
)
from unified.unified_core import ensure_unified_config
from unified.garage_sync.attachments import clear_attachment_discovery_cache
from unified.verify_unified import get_git_info, get_unified_status
from unified.web.config_api import _config_revision, _load_canonical_config
from unified.garage_sync.reader import load_garage_snapshot
import os

_DEFAULT_REALESRGAN = os.path.join(app_paths.APP_ROOT, "tools", "realesrgan", "realesrgan-ncnn-vulkan.exe")


def _garage_summary():
    snapshot = load_garage_snapshot()
    vehicles = {str(v.get("vehicle_dir") or "").strip() for v in (snapshot["vehicles"] if snapshot else ()) if isinstance(v, dict)}
    vehicles.discard("")
    return {"available": snapshot is not None, "vehicle_count": len(vehicles), "captured_at": snapshot.get("updated_at") if snapshot else None}


def _ui_state_payload() -> dict:
    state = _load_gui_state()
    tab, section = state.get("tab"), state.get("settings_section")
    reply = {"tab": tab if _valid_ui_tab(tab) else None}
    if _valid_ui_tab(section):
        reply["settings_section"] = section
    return reply


@route("GET", "/api/setup")
def handle_api_setup(self, data):
    from unified import setup_assistant  # noqa: PLC0415

    try:
        self._send_json(200, setup_assistant.assess(ensure_unified_config(self.config_file_path)))
    except (OSError, ValueError) as err:
        self._send_json(500, {"error": f"Could not check this PC: {err}"})
    return


@route("GET", "/api/bootstrap")
def handle_api_bootstrap(self, data):
    try:
        cfg = _load_canonical_config(self.config_file_path)
        paths = _runtime_paths(cfg)
        if data.get("rescan") == ["1"]:
            rescan_client_catalogs(cfg["game_dir"])
            clear_attachment_discovery_cache()
        status = get_unified_status(cfg["game_dir"], paths["out_dir"], cfg, include_diagnostics=False)
        revision = _config_revision(cfg)
        job_state = self.job_manager.state()
        status["job_running"] = job_state["running"]
        status["jobs"] = job_state["jobs"]
        status["job_revision"] = job_state["revision"]
        status["config_revision"] = revision
        try:
            game_running = running_instances.is_process_running("WorldOfTanks.exe")
        except OSError:
            game_running = False
    except (OSError, ValueError, TypeError, KeyError) as err:
        self._send_json(400, {"error": f"Could not load bootstrap state: {err}"})
        return
    self._send_json(200, {
        "config": cfg,
        "revision": revision,
        "status": status,
        "ui_state": _ui_state_payload(),
        "garage_summary": _garage_summary(),
        "game_running": game_running,
        "available_models": list_installed_models(_DEFAULT_REALESRGAN),
        "fixed_models": {"am": DEFAULT_AM_MODEL, "anm": DEFAULT_ANM_MODEL, "mask": DEFAULT_MASK_MODEL},
    })
    return


@route("GET", "/api/status")
def handle_api_status(self, data):
    try:
        cfg = _load_canonical_config(self.config_file_path)
        paths = _runtime_paths(cfg)
        if data.get("rescan") == ["1"]:
            rescan_client_catalogs(cfg["game_dir"])
            clear_attachment_discovery_cache()
        status = get_unified_status(
            cfg["game_dir"], paths["out_dir"], cfg,
            include_diagnostics=data.get("diagnostics") != ["0"],
        )
    except (OSError, ValueError, TypeError, KeyError) as err:
        self._send_json(400, {"error": f"Couldn't read the game's status: {err}"})
        return
    job_state = self.job_manager.state()
    status["job_running"] = job_state["running"]
    status["jobs"] = job_state["jobs"]
    status["job_revision"] = job_state["revision"]
    status["config_revision"] = _config_revision(cfg)
    self._send_json(200, status)
    return


@route("GET", "/api/diagnostics")
def handle_api_diagnostics(self, data):
    self._send_json(200, {
        "compute": hw_compute.detect_compute_devices(),
        "git": get_git_info(),
    })
    return


@route("GET", "/api/ui-state")
def handle_api_ui_state(self, data):
    self._send_json(200, _ui_state_payload())
    return


@route("GET", "/api/game-running")
def handle_api_game_running(self, data):
    # The page asks often: a process snapshot costs nothing, unlike starting tasklist.
    try:
        running = running_instances.is_process_running("WorldOfTanks.exe")
    except OSError:
        running = False
    self._send_json(200, {"running": running})
    return


@route("POST", "/api/setup/run")
def post_api_setup_run(self, data):
    from unified import setup_assistant  # noqa: PLC0415

    action = data.get("action") if isinstance(data, dict) else None
    if action not in setup_assistant.ACTIONS:
        self._send_json(400, {"error": "Unknown setup step"})
        return
    try:
        cfg = ensure_unified_config(self.config_file_path)
    except (OSError, ValueError) as err:
        self._send_json(400, {"error": f"Couldn't read your settings: {err}"})
        return
    labels = {"tools": "Download upscaler tools", "openvino": "Install OpenVINO",
              "models": "Download AI models", "renderdoc": "Download RenderDoc"}

    def _run(progress_cb, cancel_event):
        return setup_assistant.run_action(action, cfg, progress_cb, cancel_event)

    if not self.job_manager.start(labels[action], _run, target=f"setup:{action}"):
        self._send_json(409, {"error": "Another job is already running"})
        return
    self._send_json(202, {"ok": True})
    return


@route("POST", "/api/ui-state")
def post_api_ui_state(self, data):
    if not isinstance(data, dict) or not {"tab", "dirty", "settings_section"} & set(data):
        self._send_json(400, {"error": "Invalid ui-state data"})
        return
    if "tab" in data and not _valid_ui_tab(data["tab"]):
        self._send_json(400, {"error": "Invalid tab"})
        return
    if "settings_section" in data and not _valid_ui_tab(data["settings_section"]):
        self._send_json(400, {"error": "Invalid settings section"})
        return
    if "dirty" in data and type(data["dirty"]) is not bool:
        self._send_json(400, {"error": "Invalid dirty flag"})
        return
    if "tab" in data:
        _update_gui_state(tab=data["tab"])
    if "settings_section" in data:
        _update_gui_state(settings_section=data["settings_section"])
    if "dirty" in data:
        self.server.has_unsaved_edits = data["dirty"]
    self._send_json(200, {"ok": True})
    return
