from unified.web.router import route
from pathlib import Path
from textures.scripts.wot_discovery import detect_client_paths
from unified.replay_lab import camera_studio_package_status, enrich_client_replays, is_wot_running, launch_replay, parse_wotreplay_metadata
from unified.replay_lab.store import list_client_replays_page
from unified.replay_lab.fsr_replay import CLIENT as FSR_CLIENT, check_replay as check_fsr_replay, run as run_fsr_replay, status as fsr_replay_status
from unified.web.config_api import _load_canonical_config
from unified.web.desktop_shell import _browse_replay_file, _runtime_paths, _wg
from unified.web.capture_api import capture_folder


@route("GET", "/api/replay-lab")
def handle_api_replay_lab(self, data):
    try:
        cfg = _load_canonical_config(self.config_file_path)
        paths = _runtime_paths(cfg)
        client_info = detect_client_paths(cfg.get("game_dir", ""))
        mods_dir = client_info.get("mods_dir", "") if client_info.get("valid") else ""
        studio = camera_studio_package_status(paths["out_dir"], mods_dir, cfg, game_dir=cfg.get("game_dir", ""))
        replays_dir = str(Path(cfg["game_dir"]) / "replays") if cfg.get("game_dir") else ""
        limit = int(data.get("limit", ["0"])[0])
        offset = int(data.get("offset", ["0"])[0])
        if limit < 0 or offset < 0:
            raise ValueError("limit and offset must be 0 or more")
        raw_replays, total = list_client_replays_page(cfg["game_dir"], limit=limit, offset=offset)
        replays = enrich_client_replays(raw_replays, cfg["game_dir"])
        self._send_json(200, {
            "enabled": studio["enabled"],
            "studio": studio,
            "replays_dir": replays_dir,
            "client_replays": replays,
            "total": total,
            "client_version": client_info.get("version", "") if client_info.get("valid") else "",
            "wot_running": _wg("is_wot_running", is_wot_running)(lightweight=True),
            "fsr_replay": _wg("fsr_replay_status", fsr_replay_status)(cfg.get("game_dir", "")),
        })
    except (OSError, ValueError) as err:
        self._send_json(400, {"error": f"Could not load Replay Lab state: {err}"})
    return


@route("POST", "/api/replay-lab/browse-replay")
def post_api_replay_lab_browse_replay(self, data):
    try:
        initial_dir = str(data.get("initial_dir") or "").strip()
        browse_fn = getattr(self.server, "desktop_browse_file", None) or _wg("_browse_replay_file", _browse_replay_file)
        chosen = browse_fn(initial_dir) or ""
        if not chosen:
            self._send_json(200, {"cancelled": True, "path": ""})
        else:
            self._send_json(200, {
                "cancelled": False,
                "path": chosen,
                "metadata": parse_wotreplay_metadata(chosen),
            })
    except (RuntimeError, OSError) as err:
        self._send_json(500, {"error": str(err)})
    return


@route("POST", "/api/replay-lab/fsr")
def post_api_replay_lab_fsr(self, data):
    # Separate from normal replays: the lab's own copy of the game plays a copy of the chosen replay.
    replay_path = str(data.get("replay_path") or "").strip()
    mods = data.get("mods", True)
    capture = data.get("capture", False)
    try:
        cfg = _load_canonical_config(self.config_file_path)
        game_dir = cfg.get("game_dir", "")
        if not isinstance(mods, bool) or not isinstance(capture, bool):
            raise ValueError("mods and capture must be true or false")
        fsr = _wg("fsr_replay_status", fsr_replay_status)(game_dir)
        if fsr["reason"]:
            raise ValueError(fsr["reason"])
        if capture and not fsr.get("capture"):
            raise ValueError(fsr.get("capture_reason") or "F10 frames aren't available in FSR replays.")
        metadata = check_fsr_replay(replay_path)
    except (OSError, ValueError) as err:
        self._send_json(400, {"error": str(err)})
        return
    runner = _wg("run_fsr_replay", run_fsr_replay)
    # The frames folder comes from the app's own settings, never from the browser.
    frames = str(capture_folder(cfg)) if capture else ""
    label = (f"FSR 4.1 replay{' with F10' if capture else ''}: "
             f"{metadata['map_display_name'] or metadata['filename']}")
    # The game can't be stopped from here: the lab puts its proxy back once the game exits.
    if not self.job_manager.start(label, lambda _progress, _cancel: runner(game_dir, replay_path, mods, frames),
                         lock_key=str(FSR_CLIENT), lock_out_dir=str(FSR_CLIENT)):
        self._send_json(409, {"error": "Another job is already running"})
        return
    self._send_json(202, {"ok": True, "started": "fsr_replay"})
    return


@route("POST", "/api/replay-lab/launch")
def post_api_replay_lab_launch(self, data):
    try:
        cfg = _load_canonical_config(self.config_file_path)
        if _wg("is_wot_running", is_wot_running)():
            self._send_json(409, {"error": "Close World of Tanks before launching a replay"})
            return
        replay_path = str(data.get("replay_path") or "").strip()
        if not replay_path:
            raise ValueError("replay_path is required")
        launch_res = _wg("launch_replay", launch_replay)(cfg["game_dir"], replay_path)
    except RuntimeError as err:
        self._send_json(409, {"error": str(err)})
        return
    except (FileNotFoundError, ValueError) as err:
        self._send_json(400, {"error": str(err)})
        return
    except OSError as err:
        self._send_json(500, {"error": str(err)})
        return
    self._send_json(200, {
        "ok": True,
        "pid": launch_res.get("pid"),
        "replay_path": launch_res.get("replay_path"),
    })
    return
