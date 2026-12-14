#!/usr/bin/env python3
"""
web_gui.py - Local web GUI server facade for WOT G.I.M.

Serves unified/gui_static/ and exposes REST + SSE endpoints on 127.0.0.1.
Implementation is modularized under unified/web/; this module re-exports
public and test-referenced symbols while keeping cold-import latency minimal.
"""

import argparse

# Public facade used by the desktop shell and automation.
__all__ = [
    "AutoShutdownMonitor",
    "CAMOS_WOTMOD",
    "ClientDeploymentTarget",
    "DEFAULT_CACHE_DIR",
    "DEFAULT_OUT_DIR",
    "DESKTOP_ACTIVATE_PATH",
    "DesktopWindowShell",
    "GUI_STATE_PATH",
    "JobManager",
    "STATIC_DIR",
    "_ASFW_ANY",
    "_BROTLI_MOD",
    "_LocalHTTPServer",
    "_SSELogStream",
    "_WindowPlacement",
    "_archive_dds_dims",
    "_browse_replay_file",
    "_built_texture_archive",
    "_cached_thumbnail_png",
    "_cached_vehicle_icon_png",
    "_classify_tank_texture",
    "_compress_bytes",
    "_config_revision",
    "_configured_tank",
    "_confirm_close_while_job_running",
    "_confirm_close_with_unsaved_edits",
    "_dispatch_apply_sync",
    "_encode_texture_png",
    "_etag_matches",
    "_get_cached_static_asset",
    "_inspect_native_shadow",
    "_is_normal_preview_entry",
    "_load_canonical_config",
    "_load_gui_state",
    "_local_file",
    "_make_build_runtime",
    "_merge_config_patch",
    "_negotiate_encoding",
    "_normalize_patch_cmp_value",
    "_patch_label",
    "_patch_values_equal",
    "_reconstruct_dxt5nm_preview",
    "_resolve_initial_dir",
    "_restores_to_maximized",
    "_run_tk_file_dialog",
    "_runtime_paths",
    "_spawn_replacement_gui",
    "_strict_equal",
    "_sync_wotmod",
    "_tank_dicts_equal",
    "_tk_browse_folder",
    "_update_gui_state",
    "_valid_ui_tab",
    "_validate_and_normalize_config",
    "_win_user32",
    "apply_native_profile",
    "build_camos_wotmod",
    "build_texture_wotmod",
    "build_unified_core_wotmod",
    "ctypes",
    "make_handler",
    "start_apply_sync_job",
    "start_verify_job",
    "subprocess",
]

import ctypes
import functools
import os
import subprocess
import sys
import threading


from textures.scripts.wot_common import CAMOS_WOTMOD  # noqa: E402
from textures.scripts.wot_discovery import DEFAULT_CONFIG_PATH  # noqa: E402
from textures.scripts.build_mod import (  # noqa: E402
    DEFAULT_CACHE_DIR,
    DEFAULT_OUT_DIR,
    _sync_wotmod,
    build_camos_wotmod,
    build_texture_wotmod,
)
from unified.unified_core import (  # noqa: E402
    ClientDeploymentTarget,
    apply_native_profile,
    build_unified_core_wotmod,
)
from unified.verify_unified import _inspect_native_shadow  # noqa: E402

from unified.web.http_utils import (  # noqa: E402
    _BROTLI_MOD,
    _compress_bytes,
    _etag_matches,
    _get_cached_static_asset,
    _negotiate_encoding,
)
from unified.web.jobs import JobManager, _SSELogStream  # noqa: E402
from unified.web.config_api import (  # noqa: E402
    _config_revision,
    _load_canonical_config,
    _merge_config_patch,
    _normalize_patch_cmp_value,
    _patch_label,
    _patch_values_equal,
    _strict_equal,
    _tank_dicts_equal,
    _validate_and_normalize_config,
)
from unified.web.textures_api import (  # noqa: E402
    _archive_dds_dims,
    _built_texture_archive,
    _cached_thumbnail_png,
    _cached_vehicle_icon_png,
    _classify_tank_texture,
    _configured_tank,
    _encode_texture_png,
    _is_normal_preview_entry,
    _local_file,
    _reconstruct_dxt5nm_preview,
)
from unified.web.shadows_api import (  # noqa: E402
    _dispatch_apply_sync,
    _make_build_runtime,
    start_apply_sync_job,
    start_verify_job,
)
from unified.web.desktop_shell import (  # noqa: E402
    AutoShutdownMonitor,
    DESKTOP_ACTIVATE_PATH,
    DesktopWindowShell,
    GUI_STATE_PATH,
    RESTART_WAIT_ENV,
    STATIC_DIR,
    WorkspaceAlreadyOpen,
    _ASFW_ANY,
    _RESTART_WAIT_TIMEOUT_SEC,
    _LocalHTTPServer,
    _WindowPlacement,
    _activate_running_window,
    _attach_auto_shutdown,
    _browse_replay_file,
    _confirm_close_while_job_running,
    _confirm_close_with_unsaved_edits,
    _load_desktop_backend,
    _load_gui_state,
    _open_ui,
    _resolve_initial_dir,
    _restores_to_maximized,
    _run_desktop,
    _run_tk_file_dialog,
    _runtime_paths,
    _spawn_replacement_gui,
    _start_tray_job,
    _tk_browse_folder,
    _update_gui_state,
    _valid_ui_tab,
    _wait_for_process_exit,
    _win_user32,
    start_server,
)
from unified.web.handler import make_handler  # noqa: E402
from unified.web.hot_reload import reload_app  # noqa: E402
import unified.web.desktop_shell as _desktop_shell_mod  # noqa: E402

_desktop_shell_mod._FACADE_ENTRIES.append((globals(), dict(globals())))


def __getattr__(name: str):
    """Lazily resolve heavy optional symbols (replay_lab, garage_sync) on first attribute access."""
    if name in (
        "camera_studio_package_status",
        "is_wot_running",
        "launch_replay",
        "list_client_replays",
        "parse_wotreplay_metadata",
        "replay_lab_dir",
    ):
        from unified import replay_lab
        val = getattr(replay_lab, name)
        globals()[name] = val
        return val
    if name in ("fsr_replay_status", "run_fsr_replay"):
        from unified.replay_lab import fsr_replay
        val = fsr_replay.status if name == "fsr_replay_status" else fsr_replay.run
        globals()[name] = val
        return val
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def main() -> None:
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")
    parser = argparse.ArgumentParser(description="WOT G.I.M Web GUI")
    parser.add_argument("--port", type=int, default=8742, help="Port on 127.0.0.1 (default: 8742)")
    parser.add_argument("--open", dest="open_browser", action="store_true", help="Open browser automatically")
    parser.add_argument("--no-open", dest="open_browser", action="store_false", help="Do not open browser automatically")
    parser.set_defaults(open_browser=False)
    parser.add_argument("--tray", dest="tray", action="store_true", help="Show system tray icon while running")
    parser.add_argument("--no-tray", dest="tray", action="store_false", help="Do not show system tray icon")
    parser.set_defaults(tray=False)
    parser.add_argument("--app-window", dest="app_window", action="store_true", help="Open UI in chromeless desktop app window")
    parser.add_argument("--no-app-window", dest="app_window", action="store_false", help="Open UI in standard browser tab")
    parser.set_defaults(app_window=None)
    parser.add_argument("--auto-shutdown", dest="auto_shutdown", action="store_true", help="Exit when all browser tabs close")
    parser.add_argument("--no-auto-shutdown", dest="auto_shutdown", action="store_false", help="Keep server running after tabs close")
    parser.set_defaults(auto_shutdown=None)
    parser.add_argument("--idle-grace", type=float, default=None, help="Seconds to wait after last tab closes")
    parser.add_argument("--desktop", dest="desktop", action="store_true",
                        help="Open the UI in a native desktop window (pywebview + WebView2); "
                             "falls back to --app-window if unavailable")
    parser.add_argument("--no-desktop", dest="desktop", action="store_false", help="Use a browser window or tab")
    parser.set_defaults(desktop=False)
    parser.add_argument("--debug", action="store_true", help="Enable developer tools in the desktop window")
    parser.add_argument("--config", default=DEFAULT_CONFIG_PATH, help="Path to config.json")
    args = parser.parse_args()

    # A restart: the old instance still holds the workspace lock until it exits.
    restart_pid = os.environ.pop(RESTART_WAIT_ENV, "")
    restarted = restart_pid.isdigit()
    if restarted and not _wait_for_process_exit(int(restart_pid), _RESTART_WAIT_TIMEOUT_SEC):
        print(f"[GUI] Previous instance (PID {restart_pid}) is still running")

    wants_ui = args.open_browser or args.tray or args.desktop
    open_ui = args.open_browser or args.desktop
    app_window = wants_ui if args.app_window is None else args.app_window
    auto_shutdown = wants_ui if args.auto_shutdown is None else args.auto_shutdown
    idle_grace = (3.0 if args.tray else 5.0) if args.idle_grace is None else args.idle_grace
    try:
        # Desktop mode closes with its window; the tab monitor is attached only on fallback.
        server, bound_port = start_server(
            port=args.port,
            config_path=args.config,
            auto_shutdown_grace=(idle_grace if auto_shutdown and not args.desktop else None),
        )
    except WorkspaceAlreadyOpen as err:
        print(f"[GUI] {err}")
        if wants_ui and err.port is not None:
            if args.desktop:
                status = _activate_running_window(err.port)
                if status == 200:
                    print("[GUI] Focused the running desktop window")
                    return
                if status == 409:
                    print("[GUI] The running window is closing; launch again once it has exited")
                    return
            _open_ui(f"http://127.0.0.1:{err.port}/", app_window)
        return

    server.reload_app = functools.partial(reload_app, server, args.config)
    url = f"http://127.0.0.1:{bound_port}/"
    print(f"[GUI] WOT G.I.M Web GUI running at {url}")

    if args.desktop:
        webview = _load_desktop_backend()
        if webview is not None:
            _run_desktop(
                webview,
                server,
                url,
                config_path=args.config,
                tray_enabled=args.tray,
                debug=args.debug,
                idle_grace=(idle_grace if auto_shutdown else None),
            )
            return
        if auto_shutdown:
            _attach_auto_shutdown(server, idle_grace)

    if args.tray:
        from unified import tray_gui  # noqa: PLC0415

        tray = tray_gui.TrayController(
            on_open=lambda: _open_ui(url, app_window),
            on_apply_sync=lambda: _start_tray_job(server, "start_apply_sync_job", args.config),
            on_verify=lambda: _start_tray_job(server, "start_verify_job", args.config),
            on_quit=server.shutdown,
        )

        def _serve_and_stop_tray() -> None:
            try:
                server.serve_forever()
            finally:
                tray.stop()

        threading.Thread(target=_serve_and_stop_tray, daemon=True).start()
        if open_ui and not restarted:
            threading.Timer(0.4, lambda: _open_ui(url, app_window)).start()
        try:
            tray.run()
        except KeyboardInterrupt:
            print("\n[GUI] Shutting down...")
            server.shutdown()
        finally:
            tray.stop()
            server.RequestHandlerClass.job_manager.shutdown()
            server.server_close()
        return

    if open_ui and not restarted:
        threading.Timer(0.4, lambda: _open_ui(url, app_window)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[GUI] Shutting down...")
    finally:
        server.RequestHandlerClass.job_manager.shutdown()
        server.server_close()


if __name__ == "__main__":
    main()
