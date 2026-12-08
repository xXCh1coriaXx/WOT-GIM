#!/usr/bin/env python3
"""
web_gui.py - Local web GUI server for WOT G.I.M.

Serves unified/gui_static/ and exposes REST + SSE endpoints on 127.0.0.1.
"""

import argparse
import copy
import ctypes
import gzip
import hashlib
import http.client
import inspect
import secrets
import time
import functools
import io
import json
import msvcrt
import os
import queue
import subprocess
import sys
import threading
import tempfile
import webbrowser
import zipfile
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import parse_qs, urlparse

try:
    import brotli as _BROTLI_MOD  # type: ignore[import-not-found]
except ImportError:
    try:
        import brotlicffi as _BROTLI_MOD  # type: ignore[import-not-found]
    except ImportError:
        _BROTLI_MOD = None

import numpy as np
from PIL import Image

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
_TEXTURES_SCRIPTS = os.path.join(REPO_ROOT, "textures", "scripts")
_SHADOWS_DIR = os.path.join(REPO_ROOT, "shadows")
for _p in (_TEXTURES_SCRIPTS, _SHADOWS_DIR, os.path.dirname(os.path.abspath(__file__))):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import app_paths  # noqa: E402
import cache_report  # noqa: E402
import hw_compute  # noqa: E402
import map_textures  # noqa: E402
import ov_upscaler  # noqa: E402
import wot_locate  # noqa: E402

from wot_common import CAMOS_WOTMOD, camo_archive_paths, normalize_tank_wotmod, parse_dds_header  # noqa: E402
from wot_discovery import (  # noqa: E402
    CONFIG_IO_LOCK,
    DEFAULT_AM_MODEL,
    DEFAULT_ANM_MODEL,
    DEFAULT_CONFIG_PATH,
    DEFAULT_MASK_MODEL,
    CAMO_ENCODINGS,
    _mounted_hd_vehicle_pkgs,
    classify_map_texture,
    detect_client_paths,
    effective_camo_scale,
    effective_map_normal_scale,
    effective_map_scale,
    effective_tank_am_scale,
    effective_tank_anm_scale,
    eligible_map_textures,
    expand_map_atlas_selection,
    list_installed_models,
    is_camo_entry,
    is_excluded_map_vegetation,
    is_map_normal,
    load_config,
    map_albedo_blocker,
    map_asset_scale,
    normalize_defaults,
    normalize_paths,
    normalize_ui_prefs,
    rescan_client_catalogs,
    resolve_camo_specs,
    resolve_tank_textures,
    save_config,
    scan_vehicle_catalog,
    scan_camo_catalog,
    scan_client_maps,
    scan_map_albedo,
    selected_camo_paths,
    scaled_dimensions,
    map_scaled_dimensions,
    vehicle_icon,
)
from attachment_textures import ATTACHMENT_WOTMOD, build_attachment_wotmod  # noqa: E402
from build_mod import (  # noqa: E402
    BuildCancelled,
    DEFAULT_CACHE_DIR,
    DEFAULT_OUT_DIR,
    DEFAULT_REALESRGAN,
    _sync_wotmod,
    build_camos_wotmod,
    build_texture_wotmod,
    camo_cache_model,
    find_tank_cache_path,
)
from map_textures import (  # noqa: E402
    DEFAULT_MAP_CACHE_DIR,
    MODEL as DEFAULT_MAP_MODEL,
    build_map_selection,
    find_map_cache_file,
    index_map_cache_files,
    read_map_manifest,
)
from unified_core import (  # noqa: E402
    ClientDeploymentTarget,
    CORE_WOTMOD,
    DEFAULT_SHADOWS_CONFIG,
    _any_native_enabled,
    apply_native_profile,
    mutation_lock,
    _atomic_copy,
    build_unified_core_wotmod,
    clean_stale_version_packages,
    cleanup_sync_packages,
    clear_map_validation_cache,
    deploy_configured_maps,
    effective_compute_mode,
    ensure_unified_config,
    finalize_storage_migration_cleanup,
    find_map_config,
    get_configured_maps,
    install_map_package,
    map_package_status,
    migrate_storage_folders,
    normalize_shadows,
    plan_sync,
    remove_map_package,
    resolve_albedo_tank_specs,
    resolve_selected_attachment_textures,
    restore_stock,
    selected_attachment_ids,
    stale_version_packages,
    sync_attachment_package,
    serialize_maps_for_config,
)
from verify_unified import _inspect_native_shadow, get_unified_status, run_unified_verification  # noqa: E402
from garage_sync.attachments import clear_attachment_discovery_cache, resolve_attachment_assets  # noqa: E402
from garage_sync.reader import match_garage_snapshot  # noqa: E402

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "gui_static")
DESKTOP_ACTIVATE_PATH = "/api/desktop/activate"
# Set on the replacement process started by /api/restart: the PID it must outlive before binding.
RESTART_WAIT_ENV = "WOT_GIM_RESTART_WAIT_PID"
_RESTART_WAIT_TIMEOUT_SEC = 60.0
# Per-user GUI state that outlives the process: desktop window placement and the last open tab.
GUI_STATE_PATH = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "WOT-GIM", "gui_state.json")
_GUI_STATE_LOCK = threading.Lock()
_UI_TAB_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789-")


def _load_gui_state() -> Dict[str, Any]:
    try:
        with open(GUI_STATE_PATH, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _update_gui_state(**changes: Any) -> None:
    """Merge changes into the state file, written atomically. Failures are logged, never raised."""
    with _GUI_STATE_LOCK:
        data = _load_gui_state()
        data.update(changes)
        tmp = f"{GUI_STATE_PATH}.{os.getpid()}.tmp"
        try:
            os.makedirs(os.path.dirname(GUI_STATE_PATH), exist_ok=True)
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(data, fh, indent=2)
            os.replace(tmp, GUI_STATE_PATH)
        except OSError as err:
            print(f"[GUI] Could not save GUI state: {err}")
            try:
                os.remove(tmp)
            except OSError:
                pass


def _valid_ui_tab(tab: Any) -> bool:
    return isinstance(tab, str) and 0 < len(tab) <= 32 and set(tab) <= _UI_TAB_CHARS


def _spawn_replacement_gui() -> None:
    """Start a detached copy of this GUI with the same arguments; it waits for this process to exit."""
    env = dict(os.environ)
    env[RESTART_WAIT_ENV] = str(os.getpid())
    flags = 0
    if os.name == "nt":
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    subprocess.Popen(
        [sys.executable, os.path.abspath(__file__), *sys.argv[1:]],
        cwd=os.getcwd(),
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
        creationflags=flags,
    )


def _wait_for_process_exit(pid: int, timeout: float) -> bool:
    """Block until pid exits. True if it exited (or never existed), False on timeout."""
    if pid <= 0 or pid == os.getpid():
        return True
    if os.name == "nt":
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.OpenProcess.argtypes = (ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32)
        kernel32.WaitForSingleObject.argtypes = (ctypes.c_void_p, ctypes.c_uint32)
        kernel32.WaitForSingleObject.restype = ctypes.c_uint32
        kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)
        synchronize = 0x00100000
        handle = kernel32.OpenProcess(synchronize, False, pid)
        if not handle:
            return True  # Already gone (or not ours to wait on).
        try:
            return kernel32.WaitForSingleObject(handle, int(max(0.0, timeout) * 1000)) == 0
        finally:
            kernel32.CloseHandle(handle)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except OSError:
            return True
        time.sleep(0.1)
    return False


def _classify_tank_texture(rel_base: str) -> tuple[str, str, Optional[str]]:
    """Return (part_id, part_label, skin_name) for a tank texture rel_base."""
    parts = rel_base.replace("\\", "/").split("/")
    skin_name = parts[1] if len(parts) >= 3 and parts[0].lower() in ("_skin", "_skins") else None
    stem = parts[-1].lower()
    if "hull" in stem:
        return "hull", "Hull", skin_name
    if "turret" in stem:
        return "turret", "Turret", skin_name
    if "gun" in stem or "cannon" in stem:
        return "gun", "Gun", skin_name
    if "chassis" in stem or "track" in stem:
        return "chassis", "Chassis", skin_name
    return "other", "Other", skin_name


def _runtime_paths(cfg: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    default_ov = (
        app_paths.OV_CACHE_DIR
        if getattr(ov_upscaler, "_OV_CACHE_DIR_SET", False)
        else ov_upscaler.OV_CACHE_DIR
    )
    resolved = app_paths.resolve_storage_paths(
        cfg,
        default_out_dir=DEFAULT_OUT_DIR,
        default_cache_dir=DEFAULT_CACHE_DIR,
        default_ov_cache_dir=default_ov,
    )
    if os.path.normcase(os.path.abspath(resolved["cache_dir"])) == os.path.normcase(os.path.abspath(DEFAULT_CACHE_DIR)):
        resolved["map_cache_dir"] = DEFAULT_MAP_CACHE_DIR
    return resolved


def _tk_browse_folder(initial_dir: str = "", title: str = "Select Folder") -> str:
    try:
        import tkinter as tk  # noqa: PLC0415
        from tkinter import filedialog  # noqa: PLC0415
    except ImportError as err:
        raise RuntimeError("Folder picker is unavailable in this environment") from err
    root = tk.Tk()
    try:
        root.withdraw()
        root.attributes("-topmost", True)
        kwargs: Dict[str, Any] = {"title": title or "Select Folder"}
        expanded = os.path.expandvars(initial_dir.strip()) if isinstance(initial_dir, str) and initial_dir.strip() else ""
        if expanded and os.path.isdir(expanded):
            kwargs["initialdir"] = expanded
        selected = filedialog.askdirectory(**kwargs)
        return os.path.normpath(selected) if selected else ""
    finally:
        root.destroy()


def _map_archive(map_spec: Dict[str, Any], out_dir: str = DEFAULT_OUT_DIR) -> Path:
    return Path(out_dir) / map_spec["wotmod"]


def _map_built_entries(map_spec: Dict[str, Any], out_dir: str = DEFAULT_OUT_DIR) -> set[str]:
    try:
        return set(read_map_manifest(_map_archive(map_spec, out_dir))["sources"])
    except (OSError, ValueError, KeyError, zipfile.BadZipFile):
        return set()


def _archive_dds_dims(archive_path: Optional[Path]) -> Dict[str, tuple[int, int]]:
    """Return {member_name: (width, height)} for DDS entries inside a .wotmod archive."""
    dims: Dict[str, tuple[int, int]] = {}
    if not archive_path or not Path(archive_path).is_file():
        return dims
    try:
        with zipfile.ZipFile(archive_path, "r") as zf:
            for name in zf.namelist():
                if not name.lower().endswith(".dds"):
                    continue
                try:
                    with zf.open(name, "r") as fh:
                        hdr = parse_dds_header(fh.read(128))
                    dims[name] = (hdr["width"], hdr["height"])
                except (OSError, ValueError, KeyError):
                    continue
    except (OSError, zipfile.BadZipFile):
        pass
    return dims


def _map_package_summary(map_cfg: Dict[str, Any], status: Dict[str, Any]) -> Dict[str, Any]:
    return {
        **status,
        "key": map_cfg["key"],
        "map_id": map_cfg["map_id"],
        "name": map_cfg["name"],
        "wotmod": map_cfg["wotmod"],
        "selected_count": len(set(map_cfg.get("textures", []))),
        "scale": map_cfg.get("scale", 2),
        "normal_scale": map_cfg["normal_scale"],
        "enabled": bool(map_cfg.get("enabled", True)),
        "mark_badges": bool(map_cfg.get("mark_badges", False)),
    }


def _map_specs(game_dir: str, map_cfg: Dict[str, Any], paths: set[str], scale: int) -> List[Dict[str, Any]]:
    catalog = scan_map_albedo(game_dir, map_cfg["map_id"])
    expanded = expand_map_atlas_selection(catalog, paths, map_cfg["map_id"])
    results = []
    for entry in sorted(expanded):
        record = catalog.get(entry)
        if record is None:
            raise ValueError(f"{map_cfg['name']} texture unavailable for building: {entry}")
        blocker = map_albedo_blocker(record, map_cfg["map_id"])
        if blocker:
            raise ValueError(f"{entry}: {blocker}")
        map_scaled_dimensions(entry, record["width"], record["height"],
                              map_asset_scale(entry, scale, map_cfg["normal_scale"]), atlases=record.get("atlases"))
        results.append(record)
    return results

MIME_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".png": "image/png",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
}

_COMPRESSIBLE_MIME_TYPES = frozenset({
    "application/json",
    "text/html",
    "text/css",
    "application/javascript",
    "application/x-javascript",
    "text/javascript",
    "image/svg+xml",
})
_COMPRESS_MIN_BYTES = 1024
_STATIC_ASSET_CACHE_LOCK = threading.Lock()
_STATIC_ASSET_CACHE: OrderedDict[tuple[str, int, int, str], tuple[bytes, str]] = OrderedDict()
_STATIC_ASSET_CACHE_MAX = 64


def _negotiate_encoding(accept_encoding: str) -> str:
    """Select best supported Content-Encoding ('br', 'gzip', or '') honoring q-values."""
    if not accept_encoding:
        return ""
    weights: Dict[str, float] = {}
    for raw_item in accept_encoding.split(","):
        item = raw_item.strip()
        if not item:
            continue
        parts = [p.strip() for p in item.split(";")]
        name = parts[0].lower()
        q = 1.0
        for param in parts[1:]:
            if param.lower().startswith("q="):
                try:
                    q = float(param[2:].strip())
                except ValueError:
                    q = 0.0
        weights[name] = max(0.0, min(1.0, q))

    wildcard_q = weights.get("*", 0.0)
    br_q = weights.get("br", wildcard_q) if _BROTLI_MOD is not None else 0.0
    gzip_q = weights.get("gzip", wildcard_q)
    if br_q > 0.0 and br_q >= gzip_q:
        return "br"
    if gzip_q > 0.0:
        return "gzip"
    return ""


def _compress_bytes(data: bytes, encoding: str) -> bytes:
    if encoding == "br" and _BROTLI_MOD is not None:
        return _BROTLI_MOD.compress(data, quality=4)
    if encoding == "gzip":
        return gzip.compress(data, compresslevel=6)
    return data


def _get_cached_static_asset(full: Path, content_type: str, accept_encoding: str) -> tuple[bytes, str, Optional[str]]:
    st = full.stat()
    base_mime = content_type.split(";", 1)[0].strip().lower()
    enc = _negotiate_encoding(accept_encoding) if (base_mime in _COMPRESSIBLE_MIME_TYPES and st.st_size >= _COMPRESS_MIN_BYTES) else ""
    etag = f'W/"{st.st_size:x}-{st.st_mtime_ns:x}-{enc or "id"}"'
    key = (str(full), st.st_size, st.st_mtime_ns, enc)
    with _STATIC_ASSET_CACHE_LOCK:
        cached = _STATIC_ASSET_CACHE.get(key)
        if cached is not None:
            _STATIC_ASSET_CACHE.move_to_end(key)
            return cached[0], cached[1], (enc or None)
    raw = full.read_bytes()
    payload = _compress_bytes(raw, enc) if enc else raw
    with _STATIC_ASSET_CACHE_LOCK:
        _STATIC_ASSET_CACHE[key] = (payload, etag)
        _STATIC_ASSET_CACHE.move_to_end(key)
        while len(_STATIC_ASSET_CACHE) > _STATIC_ASSET_CACHE_MAX:
            _STATIC_ASSET_CACHE.popitem(last=False)
    return payload, etag, (enc or None)


class _SSELogStream:
    """Thread-safe stdout/stderr interceptor forwarding lines to SSE subscribers."""

    def __init__(self, emit_fn: Callable[[str, Dict[str, Any]], None], orig_stream: Any) -> None:
        self._emit = emit_fn
        self._orig = orig_stream
        self._buf = ""
        self._lock = threading.Lock()

    def write(self, data: str) -> int:
        if self._orig:
            try:
                self._orig.write(data)
            except Exception:
                pass
        lines: List[str] = []
        with self._lock:
            self._buf += data
            while "\n" in self._buf:
                line, self._buf = self._buf.split("\n", 1)
                stripped = line.rstrip("\r")
                if stripped:
                    lines.append(stripped)
        for stripped in lines:
            self._emit("log", {"line": stripped})
        return len(data)

    def flush(self) -> None:
        tail = ""
        with self._lock:
            if self._buf.strip():
                tail = self._buf.strip()
                self._buf = ""
        if tail:
            self._emit("log", {"line": tail})
        if self._orig:
            try:
                self._orig.flush()
            except Exception:
                pass


class JobManager:
    """Manages background jobs with dependency-aware concurrent execution and SSE events."""

    def __init__(self, max_parallel: Optional[int] = None) -> None:
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        if max_parallel is None:
            recommended = hw_compute.detect_cpu_topology()["recommended_workers"]
            max_parallel = min(3, max(1, recommended // 3))
        self.max_parallel = max(1, int(max_parallel))
        self._running = False
        self._batch_queueable = False
        self._cancel_event = threading.Event()
        self._subscribers: List[queue.Queue] = []
        self._sub_lock = threading.Lock()
        self._jobs: List[Dict[str, Any]] = []
        self._pending: List[Dict[str, Any]] = []
        self._active_count = 0
        self._exclusive_running = False
        self._next_id = 1
        self._closing = False
        self._on_activity_change: Optional[Callable[[], None]] = None
        self._last_outcome = None
        self._revision = 0
        self._lock_key = None

    @staticmethod
    def _public_job(job: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "id": job["id"],
            "label": job["label"],
            "target": job["target"],
            "status": job["status"],
            "percent": job["percent"],
            "detail": job["detail"],
        }

    @staticmethod
    def _normalize_subjob(item: Any) -> Dict[str, Any]:
        if len(item) == 4:
            s_label, s_target, s_fn, s_meta = item
        elif len(item) == 3:
            s_label, s_target, s_fn = item
            s_meta = {}
        else:
            raise ValueError(f"Invalid subjob tuple length: {len(item)}")
        return {"label": s_label, "target": s_target, "fn": s_fn, "meta": dict(s_meta or {})}

    def _can_run_locked(self, item: Dict[str, Any]) -> bool:
        if self._exclusive_running:
            return False
        meta = item["meta"]
        if meta.get("exclusive", False):
            if self._active_count > 0:
                return False
        elif self._active_count >= self.max_parallel:
            return False
        # An exclusive job is a barrier: later jobs cannot pass it.
        for earlier in self._pending:
            if earlier is item:
                break
            if earlier["meta"].get("exclusive"):
                return False
        statuses = {job["id"]: job["status"] for job in self._jobs}
        if any(statuses[dep] != "done" for dep in item["prerequisites"]):
            return False
        return True

    def is_running(self) -> bool:
        with self._lock:
            return self._running

    def snapshot(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [self._public_job(j) for j in self._jobs]

    def state(self) -> Dict[str, Any]:
        with self._lock:
            return {"jobs": [self._public_job(j) for j in self._jobs],
                    "running": self._running, "last_outcome": self._last_outcome,
                    "revision": self._revision}

    def _queue_payload_locked(self) -> Dict[str, Any]:
        self._revision += 1
        return {"jobs": [self._public_job(j) for j in self._jobs], "revision": self._revision}

    def close_admission(self) -> None:
        with self._cond:
            self._closing = True
        self.cancel()

    def shutdown(self) -> None:
        self.close_admission()
        with self._cond:
            while self._running:
                self._cond.wait()

    def subscriber_count(self) -> int:
        with self._sub_lock:
            return len(self._subscribers)

    def subscribe(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=256)
        with self._sub_lock:
            self._subscribers.append(q)
        if self._on_activity_change is not None:
            self._on_activity_change()
        return q

    def unsubscribe(self, q: queue.Queue) -> None:
        with self._sub_lock:
            if q in self._subscribers:
                self._subscribers.remove(q)
        if self._on_activity_change is not None:
            self._on_activity_change()

    def emit(self, event: str, payload: Dict[str, Any]) -> None:
        msg = f"event: {event}\ndata: {json.dumps(payload)}\n\n"
        with self._sub_lock:
            dead: List[queue.Queue] = []
            for q in self._subscribers:
                try:
                    q.put_nowait(msg)
                except queue.Full:
                    # Wake the stream and force a reconnect; dropped events cannot
                    # leave a subscriber looking live with stale state.
                    while True:
                        try:
                            q.get_nowait()
                        except queue.Empty:
                            break
                    q.put_nowait(None)
                    dead.append(q)
            for q in dead:
                self._subscribers.remove(q)

    def cancel(self) -> bool:
        with self._cond:
            if not self._running:
                return False
            self._cancel_event.set()
            for item in self._pending:
                item["job"]["status"] = "cancelled"
                item["job"]["detail"] = "Cancelled"
            self._pending.clear()
            snap = self._queue_payload_locked()
            self._cond.notify_all()
        self.emit("log", {"line": "[CANCEL] Cancellation requested...", "level": "warn"})
        self.emit("queue", snap)
        return True

    def _enqueue_locked(self, entries: List[Dict[str, Any]]) -> Dict[str, Any]:
        target_ids = {job["target"]: job["id"] for job in self._jobs if job["target"]}
        for entry in entries:
            job = {"id": self._next_id, "label": entry["label"], "target": entry["target"],
                   "status": "queued", "percent": 0, "detail": "Queued"}
            self._next_id += 1
            prerequisites = [target_ids[target] for target in entry["meta"].get("depends_on", ())]
            self._jobs.append(job)
            self._pending.append({"job": job, "fn": entry["fn"], "meta": entry["meta"],
                                  "prerequisites": prerequisites})
            if job["target"]:
                target_ids[job["target"]] = job["id"]
        return self._queue_payload_locked()

    def start(self, label: str, fn: Optional[Callable] = None, *, subjobs=None, queueable=False, target=None, lock_key=None, lock_out_dir=None) -> bool:
        if subjobs is None and fn is None:
            raise ValueError("A job function or explicit subjobs are required")
        entries = ([self._normalize_subjob(item) for item in subjobs]
                   if subjobs is not None else [{"label": label, "target": target, "fn": fn, "meta": {}}])
        if not entries:
            return False
        targets = [entry["target"] for entry in entries if entry["target"]]
        if len(targets) != len(set(targets)):
            return False
        earlier_targets = set()
        for entry in entries:
            if not earlier_targets.issuperset(entry["meta"].get("depends_on", ())):
                raise ValueError(f"Unknown prerequisite for {entry['label']}")
            if entry["target"]:
                earlier_targets.add(entry["target"])

        lock_out = DEFAULT_OUT_DIR if lock_out_dir is None else lock_out_dir
        effective_lock_key = (lock_key, lock_out) if lock_out_dir is not None else lock_key

        with self._cond:
            if self._closing or (self._running and self._cancel_event.is_set()):
                return False
            if self._running:
                if not queueable or not self._batch_queueable or effective_lock_key != self._lock_key:
                    return False
                active_targets = {
                    j["target"] for j in self._jobs
                    if j["target"] and j["status"] in ("running", "queued")
                }
                if any(e["target"] in active_targets for e in entries):
                    return False
                snap = self._enqueue_locked(entries)
                queued = True
                self._cond.notify_all()
            else:
                operation_lock = None
                if lock_key is not None:
                    operation_lock = mutation_lock(lock_key, lock_out)
                    try:
                        operation_lock.__enter__()
                    except RuntimeError:
                        return False
                self._lock_key = effective_lock_key
                self._running = True
                self._batch_queueable = queueable
                self._cancel_event.clear()
                self._jobs = []
                self._pending = []
                self._last_outcome = None
                self._active_count = 0
                self._exclusive_running = False
                snap = self._enqueue_locked(entries)
                queued = False

        self.emit("queue", snap)
        if queued:
            self.emit("log", {"line": f"[QUEUE] Queued: {label}"})
            return True

        def _coordinator_loop() -> None:
            orig_out, orig_err = sys.stdout, sys.stderr
            stream = _SSELogStream(self.emit, orig_out)
            sys.stdout = stream  # type: ignore[assignment]
            sys.stderr = stream  # type: ignore[assignment]
            state_lock = threading.Lock()
            state: Dict[str, Any] = {
                "last_result": None,
                "had_error": False,
                "cancelled": False,
                "completed": 0,
            }

            def _run_subjob(item: Dict[str, Any]) -> None:
                job = item["job"]
                job_fn = item["fn"]

                last_progress = [None, 0.0]

                def _progress_cb(ev: Dict[str, Any], active_job: Dict[str, Any] = job) -> None:
                    cur = int(ev.get("current", 0))
                    tot = int(ev.get("total", 0))
                    pct = int(round((cur / tot) * 100)) if tot > 0 else 0
                    msg = str(ev.get("message", active_job["label"]))
                    now = time.monotonic()
                    signature = (pct, msg, ev.get("phase"))
                    if signature == last_progress[0] or now - last_progress[1] < 0.1:
                        return
                    last_progress[:] = [signature, now]
                    with self._lock:
                        active_job["percent"] = pct
                        active_job["detail"] = msg
                        self._revision += 1
                        revision = self._revision
                    self.emit(
                        "progress",
                        {
                            "job_id": active_job["id"],
                            "revision": revision,
                            "target": active_job["target"],
                            "current": cur,
                            "total": tot,
                            "percent": pct,
                            "stage": ev.get("phase", active_job["label"]),
                            "label": msg,
                        },
                    )

                try:
                    self.emit("log", {"line": f"[JOB] Starting: {job['label']}"})
                    res = job_fn(_progress_cb, self._cancel_event)
                    stream.flush()
                    with self._lock:
                        job["status"] = "done"
                        job["percent"] = 100
                        job["detail"] = "Done"
                        snap_done = self._queue_payload_locked()
                    with state_lock:
                        state["last_result"] = res
                        state["completed"] += 1
                    self.emit("queue", snap_done)
                    self.emit("job_done", {"target": job["target"], "ok": True})
                except BuildCancelled:
                    stream.flush()
                    with state_lock:
                        state["cancelled"] = True
                    with self._cond:
                        job["status"] = "cancelled"
                        job["detail"] = "Cancelled"
                        for rem in self._pending:
                            rem["job"]["status"] = "cancelled"
                            rem["job"]["detail"] = "Cancelled"
                        self._pending.clear()
                        snap_cancel = self._queue_payload_locked()
                        self._cond.notify_all()
                    self.emit("log", {"line": f"[CANCELLED] {job['label']} was cancelled.", "level": "warn"})
                    self.emit("queue", snap_cancel)
                    self.emit("job_done", {"target": job["target"], "ok": False})
                except Exception as err:
                    stream.flush()
                    with state_lock:
                        state["had_error"] = True
                    with self._lock:
                        job["status"] = "error"
                        job["detail"] = str(err)
                        snap_err = self._queue_payload_locked()
                    self.emit("log", {"line": f"[ERROR] {err}", "level": "err"})
                    self.emit("queue", snap_err)
                    self.emit("job_done", {"target": job["target"], "ok": False})
                finally:
                    with self._cond:
                        self._active_count -= 1
                        if item["meta"].get("exclusive", False):
                            self._exclusive_running = False
                        self._cond.notify_all()

            outcome = {"ok": False, "message": "Job coordinator stopped unexpectedly"}
            try:
                while True:
                    to_launch: List[Dict[str, Any]] = []
                    snap_start: Optional[Dict[str, Any]] = None
                    with self._cond:
                        if self._cancel_event.is_set() and self._pending:
                            for rem in self._pending:
                                rem["job"]["status"] = "cancelled"
                                rem["job"]["detail"] = "Cancelled"
                            self._pending.clear()
                            snap_start = self._queue_payload_locked()
                        else:
                            idx = 0
                            while idx < len(self._pending):
                                candidate = self._pending[idx]
                                statuses = {j["id"]: j["status"] for j in self._jobs}
                                failed = [dep for dep in candidate["prerequisites"]
                                          if statuses[dep] in ("error", "cancelled", "skipped")]
                                if failed:
                                    self._pending.pop(idx)
                                    candidate["job"]["status"] = "skipped"
                                    candidate["job"]["detail"] = "Prerequisite failed or was cancelled"
                                    state["had_error"] = True
                                    snap_start = self._queue_payload_locked()
                                    continue
                                if self._can_run_locked(candidate):
                                    self._pending.pop(idx)
                                    candidate["job"]["status"] = "running"
                                    candidate["job"]["percent"] = 0
                                    candidate["job"]["detail"] = "Starting..."
                                    self._active_count += 1
                                    if candidate["meta"].get("exclusive", False):
                                        self._exclusive_running = True
                                    to_launch.append(candidate)
                                else:
                                    idx += 1
                            if to_launch:
                                snap_start = self._queue_payload_locked()

                        done_all = not to_launch and not self._pending and self._active_count == 0
                        if done_all:
                            self._batch_queueable = False
                        if not to_launch and not done_all and snap_start is None:
                            self._cond.wait()
                            continue

                    if snap_start is not None:
                        self.emit("queue", snap_start)
                    for item in to_launch:
                        threading.Thread(target=_run_subjob, args=(item,), daemon=True).start()
                    if done_all:
                        break

                last_result = state["last_result"]
                completed = state["completed"]
                if state["cancelled"] or self._cancel_event.is_set():
                    outcome = {"ok": False, "message": "Build cancelled"}
                elif isinstance(last_result, dict) and "checks" in last_result and completed == 1:
                    outcome = {"ok": bool(last_result.get("ok", False)),
                               "message": "Verification passed" if last_result.get("ok") else "Verification found issues",
                               "checks": last_result["checks"]}
                elif state["had_error"]:
                    failures = [job["detail"] for job in self._jobs if job["status"] == "error"]
                    outcome = {"ok": False, "message": failures[0] if len(failures) == 1 else "One or more tasks failed"}
                else:
                    msg = f"{completed} tasks completed" if completed > 1 else f"{label} completed"
                    outcome = {"ok": True, "message": msg}
            finally:
                try:
                    stream.flush()
                except Exception:
                    pass
                sys.stdout = orig_out
                sys.stderr = orig_err
                if operation_lock is not None:
                    operation_lock.__exit__(None, None, None)
                with self._cond:
                    self._running = False
                    self._revision += 1
                    outcome["revision"] = self._revision
                    self._last_outcome = outcome
                    self.emit("done", outcome)
                    self._cond.notify_all()
                if self._on_activity_change is not None:
                    self._on_activity_change()

        threading.Thread(target=_coordinator_loop, daemon=True).start()
        return True


def _configured_tank(config: Dict[str, Any], nation: str, vehicle_dir: str) -> Dict[str, Any]:
    return next((tank for tank in config.get("tanks", [])
                 if tank.get("nation") == nation and tank.get("vehicle_dir") == vehicle_dir), {})


def _local_file(directory: str, filename: str, suffix: str) -> Optional[Path]:
    if (not filename.lower().endswith(suffix) or ".." in filename
            or any(char in filename for char in ("/", "\\", ":", "\0"))):
        return None
    root = Path(directory).resolve()
    path = (root / filename).resolve()
    return path if path.parent == root else None


def _built_texture_archive(tank: Dict[str, Any], out_dir: str = DEFAULT_OUT_DIR) -> Optional[Path]:
    key = tank.get("key")
    if not key:
        return None
    return _local_file(out_dir, normalize_tank_wotmod(key, tank.get("wotmod")), ".wotmod")


_NORMAL_PREVIEW_SUFFIXES = (
    "_anm_hd.dds", "_anm.dds",
    "_nm_hd.dds", "_nm.dds",
    "_banm_hd.dds", "_banm.dds",
    "_bnm_hd.dds", "_bnm.dds",
)


def _is_normal_preview_entry(entry: str) -> bool:
    return entry.lower().endswith(_NORMAL_PREVIEW_SUFFIXES)


def _reconstruct_dxt5nm_preview(image: Image.Image) -> Image.Image:
    """Reconstruct a standard tangent-space RGB normal preview from WoT DXT5nm (X=Alpha, Y=Green)."""
    arr = np.asarray(image.convert("RGBA"), dtype=np.float32)
    nx = (arr[:, :, 3] / 255.0) * 2.0 - 1.0
    ny = (arr[:, :, 1] / 255.0) * 2.0 - 1.0
    nz = np.sqrt(np.clip(1.0 - nx * nx - ny * ny, 0.0, 1.0))
    rgb = np.stack(
        [
            np.clip((nx * 0.5 + 0.5) * 255.0 + 0.5, 0.0, 255.0),
            np.clip((ny * 0.5 + 0.5) * 255.0 + 0.5, 0.0, 255.0),
            np.clip((nz * 0.5 + 0.5) * 255.0 + 0.5, 0.0, 255.0),
        ],
        axis=2,
    ).astype(np.uint8)
    return Image.fromarray(rgb, mode="RGB")


def _encode_texture_png(image: Image.Image, thumbnail: bool = False, normal_map: bool = False) -> bytes:
    if image.width * image.height > 64 * 1024 * 1024:
        raise ValueError("Texture is too large to preview")
    buf = io.BytesIO()
    image.thumbnail((112, 112) if thumbnail else (2048, 2048), Image.Resampling.LANCZOS)
    if normal_map:
        preview = _reconstruct_dxt5nm_preview(image)
    else:
        preview = image if image.mode == "RGB" else image.convert("RGB")
    preview.save(buf, format="PNG", compress_level=1)
    return buf.getvalue()


@functools.lru_cache(maxsize=256)
def _cached_thumbnail_png(archive: str, entry: str, mtime_ns: int, normal_map: bool = False) -> bytes:
    del mtime_ns
    with zipfile.ZipFile(archive) as zf, zf.open(entry) as dds, Image.open(dds) as image:
        return _encode_texture_png(image, thumbnail=True, normal_map=normal_map)


@functools.lru_cache(maxsize=256)
def _cached_vehicle_icon_png(archive: str, entry: str, mtime_ns: int) -> bytes:
    del mtime_ns
    with zipfile.ZipFile(archive) as zf:
        return zf.read(entry)


def _config_revision(config: Dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(config, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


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
        use_npu = bool(fresh_cfg.get("use_npu", True))
        return {
            "cfg": fresh_cfg,
            "paths": _runtime_paths(fresh_cfg),
            "game_dir": gdir,
            "mods_dir": deployment.mods_dir,
            "am_model": fresh_cfg.get("am_model", DEFAULT_AM_MODEL),
            "anm_model": fresh_cfg.get("anm_model", DEFAULT_ANM_MODEL),
            "gpu_id": int(fresh_cfg.get("gpu_id", 0)),
            "e_cores_only": bool(fresh_cfg.get("e_cores_only", True)),
            "use_npu": use_npu,
            "compute_mode": compute_mode,
            "map_compute_mode": effective_compute_mode(compute_mode, use_npu),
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
        ov_upscaler.set_ov_cache_dir(paths["ov_cache_dir"])
        all_specs = resolve_albedo_tank_specs(rt["cfg"], rt["game_dir"], include_disabled=True)
        if t_key not in all_specs:
            raise ValueError(f"Unknown build target: {t_key}")
        spec = all_specs[t_key]
        tank_mark = bool(explicit_mark) if explicit_mark is not None else rt["tank_badge_map"].get(t_key, False)
        t_out = build_texture_wotmod(
            tank_key=t_key, game_dir=rt["game_dir"], out_dir=paths["out_dir"], cache_dir=paths["cache_dir"],
            use_ai=True, mark_badges=tank_mark, rebuild_cache=False,
            am_model=rt["am_model"], anm_model=rt["anm_model"], gpu_id=rt["gpu_id"],
            tank_spec=spec, progress_cb=progress_cb, cancel_event=cancel_event,
            e_cores_only=rt["e_cores_only"], use_npu=rt["use_npu"], compute_mode=rt["compute_mode"],
            cpu_workers=cpu_workers,
        )
        if rt["mods_dir"] and os.path.isdir(rt["mods_dir"]):
            deployment.require_current(game_closed=True)
            _sync_wotmod(t_out, spec["wotmod"], paths["out_dir"], False, rt["mods_dir"], cancel_event=cancel_event)

    def _build_core(progress_cb, cancel_event):
        rt = _load_runtime_cfg()
        paths = rt["paths"]
        res = build_unified_core_wotmod(rt["game_dir"], rt["cfg"], out_dir=paths["out_dir"],
                                        progress_cb=progress_cb, cancel_event=cancel_event)
        if rt["mods_dir"]:
            deployment.require_current(game_closed=True)
            os.makedirs(rt["mods_dir"], exist_ok=True)
            _sync_wotmod(res["path"], CORE_WOTMOD, paths["out_dir"], False, rt["mods_dir"], cancel_event=cancel_event)

    def _build_camos(progress_cb, cancel_event, cpu_workers: int = 0):
        rt = _load_runtime_cfg()
        paths = rt["paths"]
        ov_upscaler.set_ov_cache_dir(paths["ov_cache_dir"])
        fresh_camo_paths = selected_camo_paths(rt["cfg"])
        fresh_camo_specs = resolve_camo_specs(
            rt["game_dir"], fresh_camo_paths, effective_camo_scale(rt["cfg"])
        )
        if not fresh_camo_specs:
            raise ValueError("Select at least one camouflage texture first")
        c_out = build_camos_wotmod(
            game_dir=rt["game_dir"], out_dir=paths["out_dir"], cache_dir=paths["cache_dir"],
            use_ai=True, rebuild_cache=False, am_model=rt["am_model"], gpu_id=rt["gpu_id"],
            progress_cb=progress_cb, cancel_event=cancel_event,
            e_cores_only=rt["e_cores_only"], use_npu=rt["use_npu"], compute_mode=rt["compute_mode"],
            camo_specs=fresh_camo_specs, mark_badges=rt["camo_mark"],
            cpu_workers=cpu_workers,
        )
        if rt["mods_dir"] and os.path.isdir(rt["mods_dir"]):
            deployment.require_current(game_closed=True)
            _sync_wotmod(c_out, CAMOS_WOTMOD, paths["out_dir"], False, rt["mods_dir"], cancel_event=cancel_event)

    def _build_attachments(progress_cb, cancel_event):
        rt = _load_runtime_cfg()
        paths = rt["paths"]
        ov_upscaler.set_ov_cache_dir(paths["ov_cache_dir"])
        ids = selected_attachment_ids(rt["cfg"])
        if not ids:
            raise ValueError("Select at least one 3D attachment first")
        assets = resolve_selected_attachment_textures(rt["game_dir"], ids)
        output = build_attachment_wotmod(
            rt["game_dir"], paths["out_dir"], assets, compute_mode=rt["map_compute_mode"],
            e_cores_only=rt["e_cores_only"], progress_cb=progress_cb, cancel_event=cancel_event,
            cache_dir=paths["map_cache_dir"],
        )
        deployment.require_current(game_closed=True)
        sync_attachment_package(output, deployment.mods_dir, cancel_event)

    def _build_map_target(m_key: str, progress_cb, cancel_event, cpu_workers: int = 0):
        rt = _load_runtime_cfg()
        paths = rt["paths"]
        ov_upscaler.set_ov_cache_dir(paths["ov_cache_dir"])
        fresh_map_cfg = find_map_config(rt["cfg"], m_key)
        if fresh_map_cfg is None:
            raise ValueError(f"Unknown map: {m_key}")
        fresh_map_scale = fresh_map_cfg["scale"]
        fresh_map_specs = _map_specs(
            rt["game_dir"], fresh_map_cfg, set(fresh_map_cfg.get("textures", [])), fresh_map_scale
        )
        if not fresh_map_specs:
            raise ValueError(f"Select at least one {fresh_map_cfg['name']} texture first")
        fresh_map_mark = (
            bool(explicit_mark)
            if explicit_mark is not None
            else bool(fresh_map_cfg.get("mark_badges", False))
        )
        map_kwargs: Dict[str, Any] = {
            "output_path": _map_archive(fresh_map_cfg, paths["out_dir"]),
            "mark_badges": fresh_map_mark,
            "compute_mode": rt["map_compute_mode"],
            "e_cores_only": rt["e_cores_only"],
            "model": rt["am_model"],
            "cpu_workers": cpu_workers,
        }
        if "cache_dir" in inspect.signature(build_map_selection).parameters:
            map_kwargs["cache_dir"] = paths["map_cache_dir"]
            build_map_selection(
                rt["game_dir"], fresh_map_cfg, fresh_map_specs, fresh_map_scale, progress_cb, cancel_event,
                **map_kwargs,
            )
        else:
            prev_map_cache = map_textures.DEFAULT_MAP_CACHE_DIR
            if paths["cache_dir"] != DEFAULT_CACHE_DIR:
                map_textures.DEFAULT_MAP_CACHE_DIR = paths["map_cache_dir"]
            try:
                build_map_selection(
                    rt["game_dir"], fresh_map_cfg, fresh_map_specs, fresh_map_scale, progress_cb, cancel_event,
                    **map_kwargs,
                )
            finally:
                map_textures.DEFAULT_MAP_CACHE_DIR = prev_map_cache

    return {
        "load_runtime_cfg": _load_runtime_cfg,
        "balanced_cpu_workers": _balanced_cpu_workers,
        "build_single_tank": _build_single_tank,
        "build_core": _build_core,
        "build_camos": _build_camos,
        "build_attachments": _build_attachments,
        "build_map_target": _build_map_target,
    }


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
    native_st = _inspect_native_shadow(cfg["game_dir"], shadows_cfg)
    plan = plan_sync(cfg["game_dir"], out_dir, cfg, native_status=native_st)
    if not plan["valid"]:
        return 400, {"error": f"Invalid World of Tanks client directory: {cfg['game_dir']}"}

    if apply_native_raw is None:
        do_native = bool(plan["native_apply"])
    elif bool(apply_native_raw):
        do_native = bool(native_st.get("needs_apply"))
        if (do_native or _any_native_enabled(shadows_cfg)) and native_st.get("blocked_reason"):
            return 400, {"error": native_st["blocked_reason"]}
    else:
        do_native = False

    if plan["total_actions"] == 0 and not do_native:
        blocked = plan.get("camos_error") or plan.get("attachments_error")
        if blocked:
            return 400, {"error": blocked}
        return 200, {"ok": True, "already_synced": True, "message": "Everything is already up to date"}

    ops = _make_build_runtime(cfg, deployment, job_mgr)
    _load_runtime_cfg = ops["load_runtime_cfg"]
    _balanced_cpu_workers = ops["balanced_cpu_workers"]
    _build_single_tank = ops["build_single_tank"]
    _build_core = ops["build_core"]
    _build_camos = ops["build_camos"]
    _build_map_target = ops["build_map_target"]

    subjobs: List[Any] = []
    if plan["core_build"]:
        subjobs.append(("Unified Core", "core", _build_core))
    elif plan["core_sync"]:
        def _sync_core(_pcb, cancel_event):
            rt = _load_runtime_cfg()
            rt_out = rt["paths"]["out_dir"]
            deployment.require_current(game_closed=True)
            os.makedirs(rt["mods_dir"], exist_ok=True)
            _sync_wotmod(os.path.join(rt_out, CORE_WOTMOD), CORE_WOTMOD, rt_out,
                         False, rt["mods_dir"], cancel_event=cancel_event)
        subjobs.append(("Sync Unified Core", "core", _sync_core))

    # The current package must be published before removing a working predecessor.
    core_prerequisites = ["core"] if subjobs else []
    if plan["superseded_remove"] or plan["tanks_remove"] or plan["camos_remove"] or plan.get("attachments_action") == "remove":
        def _run_cleanup(_pcb, _ce, snap_plan=plan):
            rt = _load_runtime_cfg()
            deployment.require_current(game_closed=True)
            cleanup_sync_packages(rt["mods_dir"], rt["paths"]["out_dir"], snap_plan)
        subjobs.append(("Cleanup", "cleanup", _run_cleanup,
                        {"exclusive": True, "depends_on": core_prerequisites}))

    if do_native:
        def _run_native(_pcb, _ce):
            rt = _load_runtime_cfg()
            deployment.require_current(game_closed=True)
            for line in apply_native_profile(rt["game_dir"], rt["cfg"], rt["paths"]["out_dir"]):
                print(f"[NATIVE] {line}")
        subjobs.append(("Native EXE & Proxy", "native", _run_native,
                        {"exclusive": True, "depends_on": core_prerequisites}))

    parallel_targets = (
        len(plan["tanks_build"])
        + (1 if plan["camos_build"] else 0)
        + len(plan["maps_build"])
    )
    balanced_workers = _balanced_cpu_workers(parallel_targets)

    all_specs = resolve_albedo_tank_specs(cfg, cfg["game_dir"])
    for t_key in plan["tanks_build"]:
        t_label = all_specs[t_key].get("display_name") or t_key
        subjobs.append((t_label, t_key, lambda pcb, ce, k=t_key, cw=balanced_workers: _build_single_tank(k, pcb, ce, cpu_workers=cw)))
    for t_key in plan["tanks_sync"]:
        spec = all_specs[t_key]
        t_label = f"Sync {spec.get('display_name') or t_key}"

        def _sync_tank(_pcb, _ce, name=spec["wotmod"]):
            deployment.require_current(game_closed=True)
            _atomic_copy(os.path.join(out_dir, name), os.path.join(deployment.mods_dir, name))

        subjobs.append((t_label, t_key, _sync_tank))

    if plan["camos_build"]:
        subjobs.append(("Camouflages", "camos", lambda pcb, ce, cw=balanced_workers: _build_camos(pcb, ce, cpu_workers=cw)))
    elif plan["camos_sync"]:
        def _sync_camos(_pcb, _ce):
            rt = _load_runtime_cfg()
            if rt["mods_dir"] and os.path.isdir(rt["mods_dir"]):
                deployment.require_current(game_closed=True)
                _atomic_copy(os.path.join(rt["paths"]["out_dir"], CAMOS_WOTMOD), os.path.join(rt["mods_dir"], CAMOS_WOTMOD))
        subjobs.append(("Sync Camouflages", "camos", _sync_camos))

    if plan.get("attachments_action") == "build":
        subjobs.append(("3D Attachments", "attachments", ops["build_attachments"], {"exclusive": True}))
    elif plan.get("attachments_action") == "sync":
        def _sync_attachments(_pcb, cancel_event):
            deployment.require_current(game_closed=True)
            sync_attachment_package(Path(out_dir) / ATTACHMENT_WOTMOD, deployment.mods_dir, cancel_event)

        subjobs.append(("Sync 3D Attachments", "attachments", _sync_attachments))

    map_by_key = {m["key"]: m for m in get_configured_maps(cfg)}
    for m_key in plan["maps_build"]:
        m_name = map_by_key[m_key]["name"]
        subjobs.append((f"{m_name} Albedo", f"map:{m_key}", lambda pcb, ce, k=m_key, cw=balanced_workers: _build_map_target(k, pcb, ce, cpu_workers=cw)))

    if plan["maps_deploy"] or plan["maps_build"]:
        def _deploy_maps(_pcb, _ce):
            rt = _load_runtime_cfg()
            deployment.require_current(game_closed=True)
            deploy_configured_maps(rt["game_dir"], rt["paths"]["out_dir"], rt["cfg"])
        subjobs.append(("Install Maps", "maps_deploy", _deploy_maps,
                        {"depends_on": [f"map:{key}" for key in plan["maps_build"]]}))

    label = "Apply Core & Native" if apply_native_raw is True else "Apply & Sync"
    if not job_mgr.start(label, subjobs=subjobs, queueable=True, lock_key=cfg["game_dir"], lock_out_dir=out_dir):
        return 409, {"error": "Another job is already running"}
    return 202, {"ok": True, "started": "apply-core", "subjobs": len(subjobs)}


def start_apply_sync_job(config_path: str, job_mgr: JobManager) -> tuple[bool, str]:
    """In-process helper to trigger Apply & Sync (shared by HTTP API and tray menu)."""
    status, body = _dispatch_apply_sync(config_path, job_mgr, apply_native_raw=None)
    if status == 202:
        return True, f"Apply & Sync started ({body.get('subjobs', 0)} tasks)"
    if status == 200:
        return True, str(body.get("message", "Everything is already up to date"))
    return False, str(body.get("error", "Apply & Sync failed"))


def start_verify_job(config_path: str, job_mgr: JobManager) -> tuple[bool, str]:
    """In-process helper to trigger Unified Verification (shared by HTTP API and tray menu)."""
    cfg = ensure_unified_config(config_path)
    paths = _runtime_paths(cfg)

    def _run(progress_cb, _cancel_event):
        return run_unified_verification(
            repo_dir=paths["out_dir"], game_dir=cfg["game_dir"], config=cfg, progress_cb=progress_cb,
        )

    if not job_mgr.start("Verify Unified", _run):
        return False, "Another job is already running"
    return True, "Verification started"


def make_handler(config_path: str, job_mgr: JobManager):
    session_token = secrets.token_urlsafe(32)
    full_preview_slots = threading.BoundedSemaphore(2)
    class UnifiedWebGUIHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            pass

        def handle(self) -> None:
            try:
                super().handle()
            except ConnectionError:
                self.close_connection = True

        def end_headers(self) -> None:
            # Central choke point: every response (JSON, static, images, SSE, 304) is
            # protected against clickjacking from other origins.
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Content-Security-Policy", "frame-ancestors 'none'")
            super().end_headers()

        def _send_json(self, code: int, data: Any) -> None:
            body = json.dumps(data).encode("utf-8")
            self._send_bytes(code, "application/json; charset=utf-8", body)

        def _send_bytes(
            self,
            code: int,
            content_type: str,
            data: bytes,
            cache_control: Optional[str] = None,
            *,
            etag: Optional[str] = None,
            precompressed_encoding: Optional[str] = None,
        ) -> None:
            base_mime = content_type.split(";", 1)[0].strip().lower()
            is_compressible = base_mime in _COMPRESSIBLE_MIME_TYPES
            payload = data
            content_encoding: Optional[str] = precompressed_encoding
            if content_encoding is None and is_compressible and len(data) >= _COMPRESS_MIN_BYTES:
                enc = _negotiate_encoding(self.headers.get("Accept-Encoding", ""))
                if enc:
                    payload = _compress_bytes(data, enc)
                    content_encoding = enc
            try:
                self.send_response(code)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(payload)))
                if content_encoding:
                    self.send_header("Content-Encoding", content_encoding)
                if is_compressible or precompressed_encoding is not None:
                    self.send_header("Vary", "Accept-Encoding")
                if etag is not None:
                    self.send_header("ETag", etag)
                if self.close_connection:
                    self.send_header("Connection", "close")
                if cache_control is not None:
                    self.send_header("Cache-Control", cache_control)
                elif content_type in ("image/png", "application/json; charset=utf-8"):
                    self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(payload)
            except ConnectionError:
                self.close_connection = True

        def _read_json_body(self) -> Dict[str, Any]:
            try:
                if self.headers.get("Transfer-Encoding") is not None:
                    raise ValueError("Transfer-Encoding is not supported")
                length = int(self.headers.get("Content-Length", "0"))
                if length < 0:
                    raise ValueError("Invalid Content-Length")
                if length > 2 * 1024 * 1024:
                    raise ValueError("Request body too large")
                body = self.rfile.read(length)
                if len(body) != length:
                    raise ValueError("Incomplete request body")
            except (ValueError, OverflowError):
                self.close_connection = True
                raise
            payload = json.loads(body.decode("utf-8")) if body else {}
            if not isinstance(payload, dict):
                raise ValueError("Expected a JSON object")
            return payload

        def _send_texture_image(
            self,
            image: Image.Image,
            thumbnail: bool = False,
            cache_control: Optional[str] = None,
        ) -> None:
            self._send_bytes(200, "image/png", _encode_texture_png(image, thumbnail=thumbnail), cache_control=cache_control)

        def _serve_static(self, rel_path: str) -> None:
            clean = rel_path.lstrip("/")
            if clean.startswith("static/"):
                clean = clean[len("static/") :]
            if not clean:
                clean = "index.html"
            if ".." in clean or "\\" in clean:
                self._send_json(400, {"error": "Invalid static path"})
                return
            static_root = Path(STATIC_DIR).resolve()
            full = (static_root / clean).resolve()
            if not full.is_relative_to(static_root) or not full.is_file():
                self._send_json(404, {"error": "Not found"})
                return
            ext = full.suffix.lower()
            content_type = MIME_TYPES.get(ext, "application/octet-stream")
            payload, etag, enc = _get_cached_static_asset(
                full, content_type, self.headers.get("Accept-Encoding", ""),
            )
            inm = self.headers.get("If-None-Match", "")
            if inm:
                tokens = [t.strip() for t in inm.split(",") if t.strip()]
                if "*" in tokens or etag in tokens:
                    try:
                        self.send_response(304)
                        self.send_header("ETag", etag)
                        self.send_header("Cache-Control", "no-cache")
                        if content_type.split(";", 1)[0].strip().lower() in _COMPRESSIBLE_MIME_TYPES:
                            self.send_header("Vary", "Accept-Encoding")
                        if self.close_connection:
                            self.send_header("Connection", "close")
                        self.end_headers()
                    except ConnectionError:
                        self.close_connection = True
                    return
            self._send_bytes(
                200, content_type, payload,
                cache_control="no-cache", etag=etag, precompressed_encoding=enc,
            )

        def do_GET(self) -> None:
            host = self.headers.get("Host", "").lower()
            if host not in (f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"):
                self._send_json(403, {"error": "Invalid host"})
                return
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)

            if path == "/api/session":
                self._send_json(200, {"token": session_token})
                return

            if path == "/api/setup":
                import setup_assistant  # noqa: PLC0415

                try:
                    self._send_json(200, setup_assistant.assess(ensure_unified_config(config_path)))
                except (OSError, ValueError) as err:
                    self._send_json(500, {"error": f"Could not check this PC: {err}"})
                return

            if path == "/api/ui-state":
                tab = _load_gui_state().get("tab")
                self._send_json(200, {"tab": tab if _valid_ui_tab(tab) else None})
                return

            if path == "/api/status":
                try:
                    cfg = ensure_unified_config(config_path)
                    paths = _runtime_paths(cfg)
                    configured = get_configured_maps(cfg)
                    if qs.get("rescan") == ["1"]:
                        rescan_client_catalogs(cfg["game_dir"], [item["map_id"] for item in configured])
                        clear_map_validation_cache()
                        clear_attachment_discovery_cache()
                    status = get_unified_status(cfg["game_dir"], paths["out_dir"], cfg)
                    status["maps"] = [_map_package_summary(m_cfg, m_st) for m_cfg, m_st in zip(configured, status["maps"])]
                except (OSError, ValueError, TypeError, KeyError) as err:
                    self._send_json(400, {"error": f"Could not load client status: {err}"})
                    return
                job_state = job_mgr.state()
                status["job_running"] = job_state["running"]
                status["jobs"] = job_state["jobs"]
                status["job_revision"] = job_state["revision"]
                self._send_json(200, status)
                return

            if path == "/api/storage":
                try:
                    cfg = ensure_unified_config(config_path)
                    resolved = _runtime_paths(cfg)
                    self._send_json(200, {
                        "paths": resolved,
                        "config_paths": normalize_paths(cfg.get("paths")),
                        "defaults": {
                            "out_dir": DEFAULT_OUT_DIR,
                            "cache_dir": DEFAULT_CACHE_DIR,
                            "ov_cache_dir": app_paths.OV_CACHE_DIR,
                        },
                        "usage": {
                            "cache_dir": app_paths.dir_size_and_free(resolved["cache_dir"]),
                            "out_dir": app_paths.dir_size_and_free(resolved["out_dir"]),
                            "ov_cache_dir": app_paths.dir_size_and_free(resolved["ov_cache_dir"]),
                            "storage_root": app_paths.dir_size_and_free(resolved["storage_root"]),
                        },
                        "detected_game_dirs": wot_locate.find_game_dirs(),
                    })
                except (OSError, ValueError) as err:
                    self._send_json(500, {"error": f"Could not inspect storage: {err}"})
                return

            if path == "/api/maintenance/stale-versions":
                try:
                    cfg = ensure_unified_config(config_path)
                    self._send_json(200, {"groups": stale_version_packages(cfg["game_dir"], cfg)})
                except (OSError, ValueError) as err:
                    self._send_json(500, {"error": f"Could not inspect old version folders: {err}"})
                return

            if path == "/api/maintenance/unused-cache":
                try:
                    cfg = ensure_unified_config(config_path)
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
                    self._send_json(500, {"error": f"Could not inspect unused cache: {err}"})
                return

            if path == "/api/config":
                try:
                    cfg = ensure_unified_config(config_path)
                except (OSError, ValueError) as err:
                    self._send_json(400, {"error": f"Could not read configuration: {err}"})
                    return
                self._send_json(200, {
                    "config": cfg,
                    "revision": _config_revision(cfg),
                    "available_models": list_installed_models(DEFAULT_REALESRGAN),
                    "fixed_models": {"am": DEFAULT_AM_MODEL, "anm": DEFAULT_ANM_MODEL, "mask": DEFAULT_MASK_MODEL},
                })
                return

            if path == "/api/catalog":
                cfg = ensure_unified_config(config_path)
                q_str = (qs.get("q", [""])[0] or "").strip().lower()
                nation = (qs.get("nation", [""])[0] or "").strip().lower()
                tier_str = (qs.get("tier", [""])[0] or "").strip()
                rescan = (qs.get("rescan", ["0"])[0] or "0") == "1"
                vehicles = scan_vehicle_catalog(cfg["game_dir"], force=rescan)
                filtered = []
                for v in vehicles:
                    if nation and v.get("nation", "").lower() != nation:
                        continue
                    if tier_str:
                        try:
                            if int(v.get("tier", 0)) != int(tier_str):
                                continue
                        except ValueError:
                            pass
                    if q_str and q_str not in f"{v.get('display_name', '')} {v.get('vehicle_dir', '')}".lower():
                        continue
                    filtered.append(v)
                self._send_json(200, {"vehicles": filtered, "total": len(filtered)})
                return

            if path == "/api/tank-textures":
                cfg = ensure_unified_config(config_path)
                paths = _runtime_paths(cfg)
                nation = (qs.get("nation", [""])[0] or "").strip()
                vehicle_dir = (qs.get("vehicle_dir", [""])[0] or "").strip()
                include_chassis = (qs.get("include_chassis", ["0"])[0] or "0") in ("1", "true", "True")
                if not nation or not vehicle_dir:
                    self._send_json(400, {"error": "nation and vehicle_dir are required"})
                    return
                tank = _configured_tank(cfg, nation, vehicle_dir)
                am_override = tank.get("am_scale") if type(tank.get("am_scale")) is int and tank.get("am_scale") in (2, 4) else None
                anm_override = tank.get("anm_scale") if type(tank.get("anm_scale")) is int and tank.get("anm_scale") in (1, 2, 4) else None
                am_scale = effective_tank_am_scale(tank, cfg)
                anm_scale = effective_tank_anm_scale(tank, cfg)
                q_am = (qs.get("am_scale", [""])[0] or "").strip()
                q_anm = (qs.get("anm_scale", [""])[0] or "").strip()
                if q_am in ("2", "4"):
                    am_scale = int(q_am)
                if q_anm in ("1", "2", "4"):
                    anm_scale = int(q_anm)
                raw_tex = resolve_tank_textures(
                    cfg["game_dir"], nation, vehicle_dir,
                    include_chassis=include_chassis, include_skins_chassis=tank.get("include_skins_chassis", []),
                    am_scale=am_scale, anm_scale=anm_scale, include_skipped=True,
                )
                archive = _built_texture_archive(tank, paths["out_dir"])
                built_dims = _archive_dds_dims(archive)
                items = []
                am_model = cfg.get("am_model", DEFAULT_AM_MODEL)
                anm_model = cfg.get("anm_model", DEFAULT_ANM_MODEL)
                cache_path_obj = Path(paths["cache_dir"])
                cached_names = {item.name for item in cache_path_obj.glob("*.png")} if cache_path_obj.is_dir() else set()
                for rel_base, pkg_name, vw, vh, tw, th, fourcc, tex_type in raw_tex:
                    if tex_type not in ("AM", "ANM"):
                        continue
                    skipped = (tex_type == "ANM" and anm_scale == 1)
                    base_name = Path(rel_base).name
                    model = anm_model if tex_type == "ANM" else am_model
                    if skipped:
                        cached_file = None
                    else:
                        try:
                            cached_path = find_tank_cache_path(cfg["game_dir"], nation, vehicle_dir, rel_base,
                                                              pkg_name, model, tw, th, cached_names=cached_names,
                                                              cache_dir=paths["cache_dir"])
                            cached_file = os.path.basename(cached_path) if cached_path else None
                        except (OSError, KeyError, zipfile.BadZipFile):
                            # The built archive and vanilla entry are still useful without this cache.
                            cached_file = None
                    entry = f"vehicles/{nation}/{vehicle_dir}/{rel_base}_hd.dds"
                    part_id, part_label, skin_name = _classify_tank_texture(rel_base)
                    items.append({
                        "rel_base": rel_base,
                        "name": base_name,
                        "pkg": pkg_name,
                        "entry": entry,
                        "vw": vw, "vh": vh, "tw": tw, "th": th,
                        "fourcc": fourcc,
                        "tex_type": tex_type,
                        "skipped": skipped,
                        "part": part_id,
                        "part_label": part_label,
                        "skin": skin_name,
                        "cache_file": cached_file,
                        "built": (not skipped) and built_dims.get(f"res/{entry}") == (tw, th),
                    })
                skin_dirs: set[str] = {str(s) for s in (tank.get("include_skins_chassis") or []) if s}
                for it in items:
                    if it.get("skin"):
                        skin_dirs.add(it["skin"])
                try:
                    for v in scan_vehicle_catalog(cfg["game_dir"]):
                        if v.get("nation") == nation and v.get("vehicle_dir") == vehicle_dir:
                            skin_dirs.update(v.get("skin_dirs") or ())
                            break
                except Exception:
                    pass
                self._send_json(200, {
                    "textures": items,
                    "skin_dirs": sorted(skin_dirs),
                    "include_skins_chassis": list(tank.get("include_skins_chassis") or []),
                    "am_scale": am_scale,
                    "anm_scale": anm_scale,
                    "am_scale_override": am_override,
                    "anm_scale_override": anm_override,
                })
                return

            if path == "/api/camo-textures":
                cfg = ensure_unified_config(config_path)
                paths = _runtime_paths(cfg)
                selected = selected_camo_paths(cfg)
                scale = effective_camo_scale(cfg)
                scale_override = cfg.get("camo_scale") if type(cfg.get("camo_scale")) is int and cfg.get("camo_scale") in (2, 4) else None
                camos_path = Path(paths["out_dir"]) / CAMOS_WOTMOD
                built = camo_archive_paths(str(camos_path)) or set()
                built_dims = _archive_dds_dims(camos_path)
                am_model = cfg.get("am_model", DEFAULT_AM_MODEL)
                use_npu = bool(cfg.get("use_npu", True))
                catalog = scan_camo_catalog(cfg["game_dir"], force=qs.get("rescan") == ["1"])
                items = []
                models = {kind: camo_cache_model(kind, am_model, DEFAULT_REALESRGAN, use_npu)
                          for kind in ("CAMO_MASK", "CAMO_RGB")}
                cache_path_obj = Path(paths["cache_dir"])
                cached_names = {item.name for item in cache_path_obj.glob("*.png")} if cache_path_obj.is_dir() else set()
                for item in sorted(catalog.values(), key=lambda camo: (camo.name.casefold(), camo.entry)):
                    model, _ = models[item.texture_type]
                    tw, th = item.width * scale, item.height * scale
                    cache_name = f"{item.cache_key}_{model}_{tw}x{th}.png"
                    items.append({
                        "entry": item.entry, "name": item.name, "pkg": os.path.basename(item.package),
                        "aliases": item.aliases, "nation": item.nation,
                        "vw": item.width, "vh": item.height, "tw": tw, "th": th,
                        "fourcc": item.encoding, "tex_type": item.texture_type, "supported": item.encoding in CAMO_ENCODINGS,
                        "built": (
                            all(entry in built for entry in item.output_entries)
                            and built_dims.get(f"res/{item.source}") == (tw, th)
                        ),
                        "cache_file": cache_name if cache_name in cached_names else None,
                        "selected": item.entry in selected,
                    })
                self._send_json(200, {"textures": items, "missing": sorted(selected - catalog.keys()), "scale": scale, "scale_override": scale_override})
                return

            if path == "/api/garage":
                cfg = ensure_unified_config(config_path)
                self._send_json(200, match_garage_snapshot(cfg["game_dir"]))
                return

            if path == "/api/maps/catalog":
                cfg = ensure_unified_config(config_path)
                configured_ids = {m["map_id"] for m in get_configured_maps(cfg)}
                maps = [{**m, "configured": m["map_id"] in configured_ids} for m in scan_client_maps(cfg["game_dir"])]
                self._send_json(200, {"maps": maps})
                return

            if path == "/api/map-albedo":
                cfg = ensure_unified_config(config_path)
                paths = _runtime_paths(cfg)
                map_key = (qs.get("map", ["karelia"])[0] or "karelia").strip()
                map_cfg = find_map_config(cfg, map_key)
                if map_cfg is None:
                    self._send_json(404, {"error": f"Unknown map: {map_key}"})
                    return
                rescan = qs.get("rescan") == ["1"]
                textures = scan_map_albedo(cfg["game_dir"], map_cfg["map_id"], force=rescan)
                selected = set(map_cfg.get("textures", []))
                built_entries = _map_built_entries(map_cfg, paths["out_dir"])
                built_dims = _archive_dds_dims(_map_archive(map_cfg, paths["out_dir"]))
                scale = map_cfg["scale"]
                normal_scale = map_cfg["normal_scale"]
                am_model = cfg.get("am_model") or DEFAULT_MAP_MODEL
                cache_files = index_map_cache_files(paths["map_cache_dir"])
                other_usage: Dict[str, List[str]] = {}
                for other_map in get_configured_maps(cfg):
                    if other_map["key"] == map_cfg["key"]:
                        continue
                    for tex_entry in other_map.get("textures", []):
                        other_usage.setdefault(tex_entry, []).append(other_map["name"])
                cat_stats: Dict[str, Dict[str, Any]] = {}
                eligible_count = 0
                unselected_eligible_count = 0
                items = []
                for entry, record in sorted(textures.items(), key=lambda pair: Path(pair[0]).name.lower()):
                    if is_excluded_map_vegetation(entry):
                        continue
                    blocker = map_albedo_blocker(record, map_cfg["map_id"])
                    atlases = record.get("atlases") or ()
                    cat_id = record.get("category")
                    cat_label = record.get("category_label")
                    if not cat_id or not cat_label:
                        cat_id, cat_label = classify_map_texture(entry, record)
                    is_selected = entry in selected
                    is_eligible = not blocker
                    if is_eligible:
                        eligible_count += 1
                        if not is_selected:
                            unselected_eligible_count += 1
                    st = cat_stats.setdefault(cat_id, {
                        "id": cat_id, "label": cat_label, "total": 0, "eligible": 0, "selected": 0, "blocked": 0,
                    })
                    st["total"] += 1
                    if is_eligible:
                        st["eligible"] += 1
                    else:
                        st["blocked"] += 1
                    if is_selected:
                        st["selected"] += 1
                    atlas_tiles = sorted({t for a in atlases for t in (a.get("tiles") or ())})
                    normal = is_map_normal(entry)
                    coupled_scales = any(is_map_normal(tile) != normal for tile in atlas_tiles)
                    asset_scale = min(scale, normal_scale) if coupled_scales else map_asset_scale(entry, scale, normal_scale)
                    atlas_max_dim = max((max(a["width"], a["height"]) for a in atlases), default=0)
                    primary_atlas = Path(atlases[0]["entry"]).stem if atlases else None
                    cache_file = (
                        find_map_cache_file(
                            entry, record["width"], record["height"], asset_scale, am_model,
                            atlases=atlases, cache_files=cache_files,
                        )
                        if is_eligible and cache_files
                        else None
                    )
                    expected_dims = None
                    if is_eligible:
                        try:
                            expected_dims = map_scaled_dimensions(
                                entry, record["width"], record["height"], asset_scale, atlases=atlases
                            )
                        except ValueError:
                            expected_dims = None
                    is_built = (
                        entry in built_entries
                        and expected_dims is not None
                        and built_dims.get(f"res/{entry}") == expected_dims
                    )
                    items.append({
                        "entry": entry, "name": Path(entry).stem.removesuffix("_hd"),
                        "pkg": Path(record["package"]).name, "map": map_cfg["key"], "local": record["local"],
                        "vw": record["width"], "vh": record["height"], "fourcc": record["format"],
                        "built": is_built,
                        "cache_file": cache_file,
                        "normal": normal,
                        "coupled_scales": coupled_scales,
                        "blocker": blocker, "supported": not blocker, "selected": is_selected,
                        "category": cat_id, "category_label": cat_label,
                        "source_kind": record.get("source_kind", "direct"),
                        "shared_maps": other_usage.get(entry, []),
                        "atlas": primary_atlas,
                        "atlas_tiles": atlas_tiles,
                        "atlas_max_dim": atlas_max_dim,
                    })
                pkg_status = map_package_status(cfg["game_dir"], paths["out_dir"], map_cfg)
                cat_order = ("rocks_cliffs", "buildings", "vegetation", "environment", "decals", "other")
                categories = [cat_stats[c] for c in cat_order if c in cat_stats]
                self._send_json(200, {
                    "map": map_cfg["key"],
                    "map_id": map_cfg["map_id"],
                    "name": map_cfg["name"],
                    "textures": items,
                    "categories": categories,
                    "eligible_count": eligible_count,
                    "unselected_eligible_count": unselected_eligible_count,
                    "scale": scale,
                    "scale_override": map_cfg.get("scale_override"),
                    "normal_scale": normal_scale,
                    "normal_scale_override": map_cfg.get("normal_scale_override"),
                    "enabled": bool(map_cfg.get("enabled", True)),
                    "mark_badges": bool(map_cfg.get("mark_badges", False)),
                    "missing": sorted(selected - textures.keys()),
                    "package": _map_package_summary(map_cfg, pkg_status),
                })
                return

            if path == "/api/texture-image":
                cfg = ensure_unified_config(config_path)
                paths = _runtime_paths(cfg)
                entry = qs.get("entry", [""])[0]
                variant = qs.get("variant", [""])[0]
                parts = entry.split("/")
                map_key = (qs.get("map", [""])[0] or "").strip()
                map_cfg = find_map_config(cfg, map_key) if map_key else None
                attachment_id = (qs.get("attachment", [""])[0] or "").strip()
                is_camo = is_camo_entry(entry)
                is_tank = (len(parts) >= 4 and parts[0] == "vehicles"
                           and not any(part in ("", ".", "..") for part in parts)
                           and "\\" not in entry and "\0" not in entry
                           and (entry.endswith("_AM_hd.dds") or entry.endswith("_ANM_hd.dds")))
                if variant not in ("vanilla", "built") or not (map_cfg or is_camo or is_tank or attachment_id.isdecimal()):
                    self._send_json(400, {"error": "Invalid texture selection"})
                    return

                if attachment_id:
                    if not attachment_id.isascii() or not attachment_id.isdecimal() or len(attachment_id) > 10:
                        self._send_json(400, {"error": "Invalid 3D attachment ID"})
                        return
                    key = int(attachment_id)
                    item = resolve_attachment_assets(cfg["game_dir"], [key]).get(key, {})
                    record = next((texture for texture in item.get("textures", ()) if texture["entry"] == entry), None)
                    if record is None:
                        self._send_json(404, {"error": "Attachment texture not found"})
                        return
                    if variant == "vanilla":
                        archive = record["package"]
                    else:
                        archive = Path(paths["out_dir"]) / ATTACHMENT_WOTMOD
                        entry = f"res/{entry}"
                elif map_cfg:
                    records = scan_map_albedo(cfg["game_dir"], map_cfg["map_id"])
                    record = records.get(entry)
                    if record is None:
                        self._send_json(404, {"error": f"{map_cfg['name']} texture not found"})
                        return
                    if variant == "vanilla":
                        archive = record["package"]
                    else:
                        archive = _map_archive(map_cfg, paths["out_dir"]) if entry in _map_built_entries(map_cfg, paths["out_dir"]) else None
                        entry = f"res/{entry}"
                elif is_camo:
                    camo = scan_camo_catalog(cfg["game_dir"]).get(entry)
                    if camo is None:
                        self._send_json(404, {"error": "Camouflage texture is absent from the client"})
                        return
                    if variant == "vanilla":
                        archive, entry = camo.package, camo.source
                    else:
                        archive = Path(paths["out_dir"]) / CAMOS_WOTMOD
                        entry = f"res/{camo.source}"
                elif variant == "vanilla":
                    pkg_name = qs.get("pkg", [""])[0]
                    packages = _mounted_hd_vehicle_pkgs(cfg["game_dir"])
                    archive = next((p for p in sorted(packages)
                                    if os.path.basename(p) == pkg_name), None)
                else:
                    archive = _built_texture_archive(_configured_tank(cfg, parts[1], parts[2]), paths["out_dir"])
                    entry = f"res/{entry}"
                if not archive:
                    self._send_json(404, {"error": "Texture archive not found"})
                    return

                try:
                    thumb = qs.get("thumb") == ["1"]
                    is_normal = _is_normal_preview_entry(entry)
                    if thumb:
                        mtime_ns = os.stat(archive).st_mtime_ns
                        data = _cached_thumbnail_png(str(archive), entry, mtime_ns, normal_map=is_normal)
                        self._send_bytes(200, "image/png", data, cache_control="private, max-age=300")
                    else:
                        if not full_preview_slots.acquire(timeout=2):
                            self._send_json(503, {"error": "Texture preview is busy. Try again."})
                            return
                        try:
                            with zipfile.ZipFile(archive) as zf, zf.open(entry) as dds, Image.open(dds) as image:
                                data = _encode_texture_png(image, normal_map=is_normal)
                        finally:
                            full_preview_slots.release()
                        self._send_bytes(200, "image/png", data, cache_control="private, max-age=300")
                except (FileNotFoundError, KeyError):
                    self._send_json(404, {"error": "Texture not found in archive"})
                except (OSError, ValueError, NotImplementedError, zipfile.BadZipFile) as err:
                    self._send_json(500, {"error": f"Failed to render texture: {err}"})
                return

            if path == "/api/vehicle-icon":
                vehicle = qs.get("vehicle", [""])[0]
                cfg = ensure_unified_config(config_path)
                icon = vehicle_icon(cfg["game_dir"], vehicle)
                if icon is not None:
                    archive, entry = icon
                    try:
                        mtime_ns = os.stat(archive).st_mtime_ns
                        data = _cached_vehicle_icon_png(str(archive), entry, mtime_ns)
                        self._send_bytes(200, "image/png", data, cache_control="private, max-age=300")
                        return
                    except (OSError, zipfile.BadZipFile, KeyError):
                        pass
                self._send_json(404, {"error": "Vehicle preview unavailable"})
                return

            if path == "/api/preview":
                cfg = ensure_unified_config(config_path) if config_path and os.path.isfile(config_path) else {}
                paths = _runtime_paths(cfg)
                fname = (qs.get("file", [""])[0] or "").strip()
                scope = (qs.get("scope", [""])[0] or "").strip().lower()
                preview_root = paths["map_cache_dir"] if scope == "maps" else paths["cache_dir"]
                full = _local_file(preview_root, fname, ".png")
                if full is None:
                    self._send_json(400, {"error": "Invalid preview filename"})
                    return
                try:
                    if qs.get("full") == ["1"] and full.suffix.lower() == ".png":
                        self._send_bytes(200, "image/png", full.read_bytes(), cache_control="private, max-age=300")
                    else:
                        with Image.open(full) as im:
                            self._send_texture_image(
                                im,
                                thumbnail=qs.get("full") != ["1"],
                                cache_control="private, max-age=300",
                            )
                except FileNotFoundError:
                    self._send_json(404, {"error": "Preview file not found"})
                except Exception as err:
                    self._send_json(500, {"error": f"Failed to render preview: {err}"})
                return

            if path == "/api/events":
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "keep-alive")
                self.end_headers()
                q = job_mgr.subscribe()
                try:
                    self.wfile.write(("event: state\ndata: " + json.dumps(job_mgr.state()) + "\n\n").encode("utf-8"))
                    self.wfile.flush()
                    monitor = getattr(self.server, "auto_shutdown_monitor", None)
                    ping_interval = min(3.0, max(0.25, monitor._grace_sec)) if monitor is not None else 15.0
                    while True:
                        try:
                            msg = q.get(timeout=ping_interval)
                            if msg is None:
                                self.close_connection = True
                                break
                            self.wfile.write(msg.encode("utf-8"))
                            self.wfile.flush()
                        except queue.Empty:
                            self.wfile.write(b": ping\n\n")
                            self.wfile.flush()
                except OSError:
                    self.close_connection = True
                finally:
                    job_mgr.unsubscribe(q)
                return

            if path == "/" or path in ("/index.html", "/styles.css", "/app.js", "/favicon.ico") or path.startswith("/static/"):
                self._serve_static(path)
                return

            self._send_json(404, {"error": "Not found"})

        def _handle_desktop_activate(self, host: str) -> None:
            # A second launcher cannot know this process's session token, so this one
            # action skips it. It only focuses the existing window. Browsers always
            # send Origin on POST, so any page (cross-site or not) is rejected, and
            # the Host check blocks DNS rebinding.
            self.close_connection = True
            self._drain_small_body()
            port = self.server.server_port
            if host not in (f"127.0.0.1:{port}", f"localhost:{port}") or self.headers.get("Origin") is not None:
                self._send_json(403, {"error": "Activation is only accepted from a local launcher"})
                return
            activate = getattr(self.server, "desktop_activate", None)
            if activate is None:
                self._send_json(404, {"error": "No desktop window"})
                return
            if not activate():
                self._send_json(409, {"error": "The desktop window is closing"})
                return
            self._send_json(200, {"ok": True})

        def _drain_small_body(self) -> None:
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if 0 < length <= 65536:
                    self.rfile.read(length)
            except (ValueError, OSError):
                pass

        def do_POST(self) -> None:
            host = self.headers.get("Host", "").lower()
            if urlparse(self.path).path == DESKTOP_ACTIVATE_PATH:
                self._handle_desktop_activate(host)
                return
            token = self.headers.get("X-Session-Token", "")
            if (host not in (f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}")
                    or not token.isascii() or not secrets.compare_digest(token, session_token)):
                self.close_connection = True
                self._drain_small_body()
                self._send_json(403, {"error": "Invalid local session"})
                return
            origin = self.headers.get("Origin")
            if origin is not None:
                port = self.server.server_port
                if origin not in (f"http://127.0.0.1:{port}", f"http://localhost:{port}"):
                    self.close_connection = True
                    self._drain_small_body()
                    self._send_json(403, {"error": "Cross-origin request rejected"})
                    return
            content_type = self.headers.get("Content-Type")
            if content_type is not None:
                media_type = content_type.split(";", 1)[0].strip().lower()
                if media_type in ("text/plain", "application/x-www-form-urlencoded", "multipart/form-data"):
                    self.close_connection = True
                    self._drain_small_body()
                    self._send_json(415, {"error": "Unsupported Content-Type"})
                    return
            # Consume the body even when the action has no arguments.
            try:
                payload = self._read_json_body()
            except (ValueError, OverflowError) as err:
                self._send_json(400, {"error": str(err)})
                return
            path = urlparse(self.path).path

            if path == "/api/camo-selection":
                try:
                    paths = payload.get("camo_textures")
                    if not isinstance(paths, list) or not all(isinstance(entry, str) for entry in paths):
                        raise ValueError("A list of texture paths is required")
                    with CONFIG_IO_LOCK:
                        cfg = ensure_unified_config(config_path)
                        raw_scale = payload.get("scale", cfg.get("camo_scale"))
                        if raw_scale in (None, "", "default"):
                            scale_override = None
                            scale = effective_camo_scale({"defaults": cfg.get("defaults")})
                        elif type(raw_scale) is int and raw_scale in (2, 4):
                            scale_override = raw_scale
                            scale = raw_scale
                        else:
                            raise ValueError("Upscale factor must be Default, 2×, or 4×")
                        catalog = scan_camo_catalog(cfg["game_dir"])
                        selectable = {entry for entry, camo in catalog.items() if camo.encoding in CAMO_ENCODINGS}
                        if set(paths) - (selectable | selected_camo_paths(cfg)):
                            raise ValueError("The selection contains unavailable or unsupported camouflage textures")
                        for entry in set(paths) & selectable:
                            camo = catalog[entry]
                            scaled_dimensions(camo.width, camo.height, scale)
                        cfg["camo_textures"] = sorted(set(paths))
                        if scale_override is None:
                            cfg.pop("camo_scale", None)
                        else:
                            cfg["camo_scale"] = scale_override
                        save_config(cfg, config_path)
                    self._send_json(200, {
                        "camo_textures": cfg["camo_textures"],
                        "scale": scale,
                        "scale_override": scale_override,
                        "config": cfg,
                        "revision": _config_revision(cfg),
                    })
                except (ValueError, OSError, AttributeError) as err:
                    self._send_json(400, {"error": str(err)})
                return

            if path == "/api/maps/add":
                try:
                    map_id = str(payload.get("map_id", "")).strip()
                    raw_scale = payload.get("scale")
                    if raw_scale not in (None, "", "default") and (type(raw_scale) is not int or raw_scale not in (2, 4)):
                        raise ValueError("Upscale factor must be 2× or 4×")
                    auto_select = bool(payload.get("auto_select", True))
                    with CONFIG_IO_LOCK:
                        cfg = ensure_unified_config(config_path)
                        scale_override = raw_scale if type(raw_scale) is int and raw_scale in (2, 4) else None
                        eff_scale = scale_override if scale_override is not None else effective_map_scale({}, cfg)
                        normal_scale = effective_map_normal_scale({}, cfg)
                        available = {m["map_id"]: m for m in scan_client_maps(cfg["game_dir"])}
                        if map_id not in available:
                            raise ValueError(f"Map package not found in client: {map_id}")
                        maps_list = get_configured_maps(cfg)
                        existing = next((m for m in maps_list if m["map_id"] == map_id), None)
                        if existing is None:
                            spec = available[map_id]
                            initial_textures: List[str] = []
                            if auto_select:
                                catalog = scan_map_albedo(cfg["game_dir"], map_id)
                                initial_textures = eligible_map_textures(catalog, map_id, eff_scale, normal_scale)
                            existing = {
                                "key": spec["key"],
                                "map_id": spec["map_id"],
                                "name": spec["name"],
                                "wotmod": spec["wotmod"],
                                "enabled": True,
                                "scale": eff_scale,
                                "normal_scale": normal_scale,
                                "normal_scale_override": None,
                                "scale_override": scale_override,
                                "mark_badges": False,
                                "textures": initial_textures,
                            }
                            maps_list.append(existing)
                            cfg["maps"] = serialize_maps_for_config(maps_list)
                            cfg.pop("karelia_textures", None)
                            cfg.pop("karelia_scale", None)
                            save_config(cfg, config_path)
                    self._send_json(200, {"map": existing, "maps": maps_list, "config": cfg, "revision": _config_revision(cfg)})
                except (ValueError, OSError) as err:
                    self._send_json(400, {"error": str(err)})
                return

            if path == "/api/maps/options":
                try:
                    map_key = str(payload.get("map", "")).strip()
                    with CONFIG_IO_LOCK:
                        cfg = ensure_unified_config(config_path)
                        maps_list = get_configured_maps(cfg)
                        map_cfg = next((m for m in maps_list if m["key"] == map_key), None)
                        if map_cfg is None:
                            raise ValueError(f"Unknown map: {map_key}")
                        if "mark_badges" in payload:
                            map_cfg["mark_badges"] = bool(payload["mark_badges"])
                        if "enabled" in payload:
                            map_cfg["enabled"] = bool(payload["enabled"])
                        cfg["maps"] = serialize_maps_for_config(maps_list)
                        cfg.pop("karelia_textures", None)
                        cfg.pop("karelia_scale", None)
                        save_config(cfg, config_path)
                    self._send_json(200, {
                        "map": map_key,
                        "mark_badges": map_cfg["mark_badges"],
                        "enabled": map_cfg["enabled"],
                        "config": cfg, "revision": _config_revision(cfg),
                    })
                except (ValueError, OSError) as err:
                    self._send_json(400, {"error": str(err)})
                return

            if path == "/api/maps/remove":
                try:
                    map_key = str(payload.get("map", "")).strip()
                    with CONFIG_IO_LOCK:
                        cfg = ensure_unified_config(config_path)
                        paths = _runtime_paths(cfg)
                        map_cfg = find_map_config(cfg, map_key)
                        if map_cfg is None:
                            raise ValueError(f"Unknown map: {map_key}")
                        pkg_status = map_package_status(cfg["game_dir"], paths["out_dir"], map_cfg)
                        if pkg_status.get("installed"):
                            raise ValueError(f"Remove the installed {map_cfg['name']} package from the client first")
                        maps_list = [m for m in get_configured_maps(cfg) if m["key"] != map_key]
                        cfg["maps"] = serialize_maps_for_config(maps_list)
                        cfg.pop("karelia_textures", None)
                        cfg.pop("karelia_scale", None)
                        save_config(cfg, config_path)
                    self._send_json(200, {"maps": maps_list, "config": cfg, "revision": _config_revision(cfg)})
                except (ValueError, OSError) as err:
                    self._send_json(400, {"error": str(err)})
                return

            if path == "/api/map-selection":
                try:
                    map_key = str(payload.get("map", "")).strip()
                    paths = payload.get("textures")
                    if not isinstance(paths, list) or not all(isinstance(entry, str) for entry in paths):
                        raise ValueError("A list of texture paths is required")
                    with CONFIG_IO_LOCK:
                        cfg = ensure_unified_config(config_path)
                        maps_list = get_configured_maps(cfg)
                        map_cfg = next((m for m in maps_list if m["key"] == map_key), None)
                        if map_cfg is None:
                            raise ValueError(f"Unknown map: {map_key}")
                        if "scale" in payload:
                            raw_scale = payload.get("scale")
                            if raw_scale in (None, "", "default"):
                                scale_override = None
                                scale = effective_map_scale({}, cfg)
                            elif type(raw_scale) is int and raw_scale in (2, 4):
                                scale_override = raw_scale
                                scale = raw_scale
                            else:
                                raise ValueError("Upscale factor must be Default, 2×, or 4×")
                        else:
                            scale_override = map_cfg.get("scale_override")
                            scale = map_cfg.get("scale", effective_map_scale({}, cfg))
                        if "normal_scale" in payload:
                            raw_normal = payload["normal_scale"]
                            if raw_normal in (None, "", "default"):
                                map_cfg["normal_scale_override"] = None
                                map_cfg["normal_scale"] = effective_map_normal_scale({}, cfg)
                            elif type(raw_normal) is int and raw_normal in (2, 4):
                                map_cfg["normal_scale_override"] = raw_normal
                                map_cfg["normal_scale"] = raw_normal
                            else:
                                raise ValueError("Normal scale must be Default, 2×, or 4×")
                        specs = _map_specs(cfg["game_dir"], map_cfg, set(paths), scale)
                        map_cfg["textures"] = sorted({rec["entry"] for rec in specs})
                        map_cfg["scale"] = scale
                        map_cfg["scale_override"] = scale_override
                        cfg["maps"] = serialize_maps_for_config(maps_list)
                        cfg.pop("karelia_textures", None)
                        cfg.pop("karelia_scale", None)
                        save_config(cfg, config_path)
                    self._send_json(200, {
                        "map": map_key,
                        "textures": map_cfg["textures"],
                        "scale": scale,
                        "scale_override": scale_override,
                        "normal_scale": map_cfg["normal_scale"],
                        "normal_scale_override": map_cfg.get("normal_scale_override"),
                        "config": cfg,
                        "revision": _config_revision(cfg),
                    })
                except (ValueError, OSError, AttributeError) as err:
                    self._send_json(400, {"error": str(err)})
                return

            if path == "/api/config":
                try:
                    with CONFIG_IO_LOCK:
                        current = ensure_unified_config(config_path)
                        if payload.get("revision") != _config_revision(current):
                            self._send_json(409, {"error": "Configuration changed; reload settings and try again"})
                            return
                        cfg_data = payload.get("config")
                        if not isinstance(cfg_data, dict):
                            raise ValueError("Expected a config object")
                        tanks = cfg_data.get("tanks")
                        if not isinstance(tanks, list) or not all(isinstance(entry, dict) for entry in tanks):
                            raise ValueError("Tanks must be a list of objects")
                        if not isinstance(cfg_data.get("game_dir"), str):
                            raise ValueError("Game directory must be a string")
                        for key in ("e_cores_only", "use_npu", "include_camos", "camo_mark_badges"):
                            if key in cfg_data and type(cfg_data[key]) is not bool:
                                raise ValueError(f"Invalid configuration setting: {key}")
                        if not isinstance(cfg_data.get("shadows", {}), dict):
                            raise ValueError("Shadows must be an object")
                        if isinstance(tanks, list):
                            seen_keys: set[str] = set()
                            for entry in tanks:
                                if isinstance(entry, dict) and entry.get("key") is not None:
                                    k = str(entry["key"])
                                    if k in seen_keys:
                                        raise ValueError(f"Duplicate tank key: {k}")
                                    seen_keys.add(k)
                                if isinstance(entry, dict):
                                    am_s = entry.get("am_scale")
                                    if am_s is None:
                                        entry.pop("am_scale", None)
                                    elif type(am_s) is not int or am_s not in (2, 4):
                                        raise ValueError("Tank AM scale must be Default, 2×, or 4×")
                                    anm_s = entry.get("anm_scale")
                                    if anm_s is None:
                                        entry.pop("anm_scale", None)
                                    elif type(anm_s) is not int or anm_s not in (1, 2, 4):
                                        raise ValueError("Tank ANM scale must be Default, 1×, 2×, or 4×")
                        if "defaults" in cfg_data:
                            raw_defs = cfg_data.get("defaults")
                            if not isinstance(raw_defs, dict):
                                raise ValueError("Defaults must be an object")
                            for d_key, allowed in (
                                ("tank_am_scale", (2, 4)),
                                ("tank_anm_scale", (1, 2, 4)),
                                ("camo_scale", (2, 4)),
                                ("map_scale", (2, 4)),
                                ("map_normal_scale", (2, 4)),
                            ):
                                if d_key in raw_defs:
                                    d_val = raw_defs.get(d_key)
                                    if type(d_val) is not int or d_val not in allowed:
                                        raise ValueError(f"Invalid default scale for {d_key}")
                            cfg_data["defaults"] = normalize_defaults(raw_defs)
                        else:
                            cfg_data["defaults"] = normalize_defaults(current.get("defaults"))
                        if "attachment_ids" in cfg_data:
                            ids = cfg_data["attachment_ids"]
                            if not isinstance(ids, list) or any(type(value) is not int or not 0 < value <= 2147483647 for value in ids):
                                raise ValueError("Attachment IDs must be positive integers")
                            cfg_data["attachment_ids"] = sorted(set(ids))
                        if "camo_scale" in cfg_data:
                            c_s = cfg_data.get("camo_scale")
                            if c_s is None:
                                cfg_data.pop("camo_scale", None)
                            elif type(c_s) is not int or c_s not in (2, 4):
                                raise ValueError("Camo scale must be Default, 2×, or 4×")
                        cfg_data["am_model"] = DEFAULT_AM_MODEL
                        cfg_data["anm_model"] = DEFAULT_ANM_MODEL
                        shadows = normalize_shadows(cfg_data.get("shadows"))
                        if shadows.get("profile") not in ("universal", "stock"):
                            raise ValueError("Invalid shadow profile")
                        if type(shadows.get("atlas_scale")) is not int or shadows["atlas_scale"] not in (2, 3, 4):
                            raise ValueError("Atlas scale must be 2, 3, or 4")
                        if type(shadows.get("max_frame_latency")) is not int or not 0 <= shadows["max_frame_latency"] <= 16:
                            raise ValueError("Invalid maximum frame latency")
                        for key, default in DEFAULT_SHADOWS_CONFIG.items():
                            if isinstance(default, bool) and type(shadows.get(key)) is not bool:
                                raise ValueError(f"Invalid shadow setting: {key}")
                        cfg_data["shadows"] = shadows
                        if "paths" in cfg_data:
                            if not isinstance(cfg_data["paths"], dict):
                                raise ValueError("Paths must be an object")
                            cfg_data["paths"] = normalize_paths(cfg_data["paths"])
                        elif "paths" in current:
                            cfg_data["paths"] = normalize_paths(current["paths"])
                        if "ui" in cfg_data:
                            if not isinstance(cfg_data["ui"], dict):
                                raise ValueError("UI preferences must be an object")
                            cfg_data["ui"] = normalize_ui_prefs(cfg_data["ui"])
                        elif "ui" in current:
                            cfg_data["ui"] = normalize_ui_prefs(current["ui"])
                        cfg_data.pop("mark_badges", None)
                        saved = save_config(cfg_data, config_path)
                    self._send_json(200, {
                        "config": saved,
                        "revision": _config_revision(saved),
                        "available_models": list_installed_models(DEFAULT_REALESRGAN),
                        "fixed_models": {"am": DEFAULT_AM_MODEL, "anm": DEFAULT_ANM_MODEL, "mask": DEFAULT_MASK_MODEL},
                    })
                except Exception as err:
                    self._send_json(400, {"error": str(err)})
                return

            if path == "/api/actions/cancel":
                if job_mgr.cancel():
                    self._send_json(200, {"ok": True})
                else:
                    self._send_json(409, {"error": "There is no active job to cancel"})
                return

            if path == "/api/setup/run":
                import setup_assistant  # noqa: PLC0415

                action = payload.get("action") if isinstance(payload, dict) else None
                if action not in setup_assistant.ACTIONS:
                    self._send_json(400, {"error": "Unknown setup step"})
                    return
                cfg = ensure_unified_config(config_path)
                labels = {"tools": "Download upscaler tools", "openvino": "Install OpenVINO",
                          "models": "Download upscale models"}

                def _run(progress_cb, cancel_event):
                    return setup_assistant.run_action(action, cfg, progress_cb, cancel_event)

                if not job_mgr.start(labels[action], _run, target=f"setup:{action}"):
                    self._send_json(409, {"error": "Another job is already running"})
                    return
                self._send_json(202, {"ok": True})
                return

            if path == "/api/ui-state":
                tab = payload.get("tab") if isinstance(payload, dict) else None
                if not _valid_ui_tab(tab):
                    self._send_json(400, {"error": "Invalid tab"})
                    return
                _update_gui_state(tab=tab)
                self._send_json(200, {"ok": True})
                return

            if path in ("/api/shutdown", "/api/restart"):
                if path == "/api/restart":
                    if job_mgr.is_running():
                        self._send_json(409, {"error": "Wait for the running job to finish (or cancel it) before restarting"})
                        return
                    try:
                        _spawn_replacement_gui()
                    except OSError as err:
                        self._send_json(500, {"error": f"Could not start a new GUI process: {err}"})
                        return
                desktop_quit = getattr(self.server, "desktop_quit", None)
                if desktop_quit is not None:
                    # Close the window instead; its closing handler confirms a running job.
                    self._send_json(200, {"ok": True})
                    threading.Thread(target=desktop_quit, daemon=True).start()
                    return
                job_mgr.close_admission()
                self._send_json(200, {"ok": True})
                def _shutdown():
                    job_mgr.shutdown()
                    self.server.shutdown()
                threading.Thread(target=_shutdown, daemon=True).start()
                return

            if path == "/api/browse-folder":
                try:
                    initial_dir = str(payload.get("initial_dir") or "").strip()
                    title = str(payload.get("title") or "Select Folder").strip() or "Select Folder"
                    browse_fn = getattr(self.server, "desktop_browse_folder", None) or _tk_browse_folder
                    selected = browse_fn(initial_dir, title) or ""
                    self._send_json(200, {"ok": True, "path": selected, "cancelled": not bool(selected)})
                except (RuntimeError, OSError) as err:
                    self._send_json(500, {"error": str(err)})
                return

            if path == "/api/open-folder":
                raw_folder = payload.get("path")
                if not isinstance(raw_folder, str) or not raw_folder.strip():
                    self._send_json(400, {"error": "Folder path is required"})
                    return
                target = os.path.abspath(os.path.expandvars(raw_folder.strip()))
                if not os.path.isdir(target):
                    self._send_json(400, {"error": f"Folder does not exist: {target}"})
                    return
                try:
                    if hasattr(os, "startfile"):
                        os.startfile(os.path.realpath(target))
                    self._send_json(200, {"ok": True})
                except OSError as err:
                    self._send_json(500, {"error": f"Could not open folder: {err}"})
                return

            if path == "/api/storage/migrate":
                raw_paths = payload.get("paths")
                if not isinstance(raw_paths, dict):
                    self._send_json(400, {"error": "paths object is required"})
                    return
                move_files = bool(payload.get("move_files", True))
                with CONFIG_IO_LOCK:
                    cfg = ensure_unified_config(config_path)
                    old_paths = _runtime_paths(cfg)
                    norm_paths = normalize_paths(raw_paths)
                    new_cfg = {**cfg, "paths": norm_paths}
                    new_paths = _runtime_paths(new_cfg)
                try:
                    migrate_storage_folders(old_paths, new_paths, move_files=False)
                except ValueError as err:
                    self._send_json(400, {"error": str(err)})
                    return

                needs_physical_move = move_files and any(
                    os.path.normcase(os.path.realpath(old_paths[k])) != os.path.normcase(os.path.realpath(new_paths[k]))
                    and os.path.isdir(old_paths[k])
                    for k in ("cache_dir", "out_dir", "ov_cache_dir")
                )

                if not needs_physical_move:
                    if job_mgr.is_running():
                        self._send_json(409, {"error": "Another job is already running"})
                        return
                    try:
                        with mutation_lock(old_paths["out_dir"], new_paths["out_dir"]), CONFIG_IO_LOCK:
                            fresh_cfg = ensure_unified_config(config_path)
                            fresh_cfg["paths"] = norm_paths
                            saved = save_config(fresh_cfg, config_path)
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
                    res = migrate_storage_folders(
                        old_paths,
                        new_paths,
                        move_files=True,
                        progress_cb=progress_cb,
                        cancel_event=cancel_event,
                    )
                    with CONFIG_IO_LOCK:
                        fresh_cfg = ensure_unified_config(config_path)
                        fresh_cfg["paths"] = norm_paths
                        save_config(fresh_cfg, config_path)
                    cleanup_res = finalize_storage_migration_cleanup(res["copied_sources"])
                    for junc in cleanup_res.get("skipped_junctions", []):
                        print(f"[MIGRATE] Preserved symlink/junction folder: {junc}")
                    for err_msg in cleanup_res.get("errors", []):
                        print(f"[WARN] {err_msg}")
                    ov_upscaler.set_ov_cache_dir(new_paths["ov_cache_dir"])
                    return {**res, "cleanup": cleanup_res, "paths": new_paths}

                if not job_mgr.start(
                    "Move Storage Folders",
                    _run_migrate,
                    target="storage:migrate",
                    lock_key=old_paths["out_dir"],
                    lock_out_dir=new_paths["out_dir"],
                ):
                    self._send_json(409, {"error": "Another job is already running"})
                    return
                self._send_json(202, {"ok": True, "started": "storage:migrate"})
                return

            if path == "/api/maintenance/clean-stale-versions":
                cfg = ensure_unified_config(config_path)
                paths = _runtime_paths(cfg)
                try:
                    with mutation_lock(cfg["game_dir"], paths["out_dir"]):
                        res = clean_stale_version_packages(cfg["game_dir"], cfg, dry_run=False)
                    self._send_json(200, res)
                except RuntimeError as err:
                    self._send_json(409, {"error": str(err)})
                except OSError as err:
                    self._send_json(500, {"error": str(err)})
                return

            if path == "/api/maintenance/prune-unused-cache":
                cfg = ensure_unified_config(config_path)
                paths = _runtime_paths(cfg)
                try:
                    with mutation_lock(cfg["game_dir"], paths["out_dir"]):
                        res = cache_report.prune_unused_cache(cfg, paths["cache_dir"])
                    self._send_json(200, res)
                except RuntimeError as err:
                    self._send_json(409, {"error": str(err)})
                except OSError as err:
                    self._send_json(500, {"error": str(err)})
                return

            if path in ("/api/actions/map-install", "/api/actions/map-remove"):
                cfg = ensure_unified_config(config_path)
                paths = _runtime_paths(cfg)
                deployment = ClientDeploymentTarget.capture(cfg["game_dir"])
                map_key = str(payload.get("map", "")).strip()
                map_cfg = find_map_config(cfg, map_key)
                if map_cfg is None:
                    self._send_json(404, {"error": f"Unknown map: {map_key}"})
                    return
                install = path == "/api/actions/map-install"
                action_word = "Install" if install else "Remove"
                label = f"{action_word} {map_cfg['name']}"
                if install:
                    package = _map_package_summary(map_cfg, map_package_status(cfg["game_dir"], paths["out_dir"], map_cfg))
                    if not package["built"] or package["rebuild"]:
                        self._send_json(400, {"error": f"Build the current {map_cfg['name']} selection before installing"})
                        return

                def _run(_progress_cb, _cancel_event):
                    action = install_map_package if install else remove_map_package
                    deployment.require_current(game_closed=True)
                    result = action(deployment.game_dir, paths["out_dir"], map_cfg)
                    if not result.get("ok", False):
                        raise RuntimeError(result.get("detail") or f"{label} failed")
                    with CONFIG_IO_LOCK:
                        fresh_cfg = ensure_unified_config(config_path)
                        maps_list = get_configured_maps(fresh_cfg)
                        for item in maps_list:
                            if item["key"] == map_key:
                                item["enabled"] = install
                        fresh_cfg["maps"] = serialize_maps_for_config(maps_list)
                        fresh_cfg.pop("karelia_textures", None)
                        fresh_cfg.pop("karelia_scale", None)
                        save_config(fresh_cfg, config_path)

                if not job_mgr.start(label, _run, lock_key=cfg["game_dir"], lock_out_dir=paths["out_dir"]):
                    self._send_json(409, {"error": "Another job is already running"})
                    return
                self._send_json(202, {"ok": True, "started": label})
                return

            if path == "/api/actions/apply-core":
                status_code, body = _dispatch_apply_sync(
                    config_path, job_mgr, apply_native_raw=payload.get("apply_native"),
                )
                self._send_json(status_code, body)
                return

            if path == "/api/actions/build":
                explicit_mark = payload.get("mark")
                install_after = bool(payload.get("install", False))
                target = str(payload.get("target", "all"))
                with CONFIG_IO_LOCK:
                    cfg = ensure_unified_config(config_path)
                    deployment = ClientDeploymentTarget.capture(cfg["game_dir"])
                    camo_paths = selected_camo_paths(cfg)
                    if target == "camos" and not camo_paths:
                        self._send_json(400, {"error": "Select at least one camouflage texture first"})
                        return
                    try:
                        should_build_camos = target == "camos" or (target == "all" and cfg.get("include_camos", True) and camo_paths)
                        camo_specs = resolve_camo_specs(cfg["game_dir"], camo_paths, effective_camo_scale(cfg)) if should_build_camos else []
                        map_cfg = find_map_config(cfg, target.removeprefix("map:")) if target.startswith("map:") else None
                        if target.startswith("map:") and map_cfg is None:
                            raise ValueError(f"Unknown map: {target.removeprefix('map:')}")
                        map_scale = map_cfg["scale"] if map_cfg else 2
                        map_specs = _map_specs(cfg["game_dir"], map_cfg, set(map_cfg.get("textures", [])), map_scale) if map_cfg else []
                        if map_cfg and not map_specs:
                            raise ValueError(f"Select at least one {map_cfg['name']} texture first")
                    except ValueError as err:
                        self._send_json(400, {"error": str(err)})
                        return

                    if map_cfg and explicit_mark is not None and bool(map_cfg.get("mark_badges", False)) != bool(explicit_mark):
                        maps_list = get_configured_maps(cfg)
                        for item in maps_list:
                            if item["key"] == map_cfg["key"]:
                                item["mark_badges"] = bool(explicit_mark)
                        cfg["maps"] = serialize_maps_for_config(maps_list)
                        cfg.pop("karelia_textures", None)
                        cfg.pop("karelia_scale", None)
                        save_config(cfg, config_path)

                ops = _make_build_runtime(cfg, deployment, job_mgr, explicit_mark=explicit_mark)
                _load_runtime_cfg = ops["load_runtime_cfg"]
                _balanced_cpu_workers = ops["balanced_cpu_workers"]
                _build_single_tank = ops["build_single_tank"]
                _build_core = ops["build_core"]
                _build_camos = ops["build_camos"]
                _build_map_target = ops["build_map_target"]

                def _wanted_maps(config: Dict[str, Any]) -> List[Dict[str, Any]]:
                    return [m for m in get_configured_maps(config) if m.get("enabled", True) and m.get("textures")]

                def _install_maps(_pcb, _ce):
                    rt = _load_runtime_cfg()
                    deployment.require_current(game_closed=True)
                    deploy_configured_maps(rt["game_dir"], rt["paths"]["out_dir"], rt["cfg"])

                def _install_single_map(m_key: str, _pcb, _ce):
                    rt = _load_runtime_cfg()
                    fresh_map_cfg = find_map_config(rt["cfg"], m_key)
                    if fresh_map_cfg is None:
                        raise ValueError(f"Unknown map: {m_key}")
                    deployment.require_current(game_closed=True)
                    result = install_map_package(deployment.game_dir, rt["paths"]["out_dir"], fresh_map_cfg)
                    if not result.get("ok", False):
                        raise RuntimeError(result.get("detail") or f"Install {fresh_map_cfg['name']} failed")
                    with CONFIG_IO_LOCK:
                        fresh_cfg = ensure_unified_config(config_path)
                        maps_list = get_configured_maps(fresh_cfg)
                        for item in maps_list:
                            if item["key"] == m_key:
                                item["enabled"] = True
                        fresh_cfg["maps"] = serialize_maps_for_config(maps_list)
                        fresh_cfg.pop("karelia_textures", None)
                        fresh_cfg.pop("karelia_scale", None)
                        save_config(fresh_cfg, config_path)

                def _run(progress_cb, cancel_event):
                    if target.startswith("map:"):
                        m_key = target.removeprefix("map:")
                        _build_map_target(m_key, progress_cb, cancel_event)
                        if install_after:
                            _install_single_map(m_key, progress_cb, cancel_event)
                        return
                    if target in ("all", "core"):
                        _build_core(progress_cb, cancel_event)
                    if target == "all":
                        rt = _load_runtime_cfg()
                        for t_key in resolve_albedo_tank_specs(rt["cfg"], rt["game_dir"]):
                            _build_single_tank(t_key, progress_cb, cancel_event)
                        if rt["cfg"].get("include_camos", True) and selected_camo_paths(rt["cfg"]):
                            _build_camos(progress_cb, cancel_event)
                        wanted = _wanted_maps(rt["cfg"])
                        for m in wanted:
                            _build_map_target(m["key"], progress_cb, cancel_event)
                        if wanted:
                            _install_maps(progress_cb, cancel_event)
                    elif target == "camos":
                        _build_camos(progress_cb, cancel_event)
                    elif target != "core":
                        _build_single_tank(target, progress_cb, cancel_event)

                job_label = f"Build ({target})"
                job_target = None
                subjobs = None
                if map_cfg and map_specs:
                    job_label = f"{map_cfg['name']} Albedo"
                    job_target = target
                    if install_after:
                        subjobs = [
                            (f"{map_cfg['name']} Albedo", target,
                             lambda pcb, ce, k=map_cfg["key"]: _build_map_target(k, pcb, ce)),
                            (f"Install {map_cfg['name']}", "maps_deploy",
                             lambda pcb, ce, k=map_cfg["key"]: _install_single_map(k, pcb, ce),
                             {"depends_on": [target]}),
                        ]
                        job_target = None
                elif target == "camos":
                    job_label = "Camouflages"
                    job_target = "camos"
                elif target == "core":
                    job_label = "Unified Core"
                    job_target = "core"
                elif target == "all":
                    active_tanks = resolve_albedo_tank_specs(cfg, cfg["game_dir"])
                    wanted_maps = _wanted_maps(cfg)
                    balanced_workers = _balanced_cpu_workers(len(active_tanks) + (1 if camo_specs else 0) + len(wanted_maps))
                    subjobs: List[Any] = [("Unified Core", "core", _build_core)]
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
                    for m in wanted_maps:
                        subjobs.append((
                            f"{m['name']} Albedo",
                            f"map:{m['key']}",
                            lambda pcb, ce, k=m["key"], cw=balanced_workers: _build_map_target(k, pcb, ce, cpu_workers=cw),
                        ))
                    if wanted_maps:
                        subjobs.append(("Install Maps", "maps_deploy", _install_maps,
                                        {"depends_on": [f"map:{m['key']}" for m in wanted_maps]}))
                else:
                    all_specs = resolve_albedo_tank_specs(cfg, cfg["game_dir"], include_disabled=True)
                    if target in all_specs:
                        job_label = all_specs[target].get("display_name") or target
                    job_target = target

                paths = _runtime_paths(cfg)
                if not job_mgr.start(job_label, _run, subjobs=subjobs, queueable=True, target=job_target,
                                     lock_key=cfg["game_dir"], lock_out_dir=paths["out_dir"]):
                    self._send_json(409, {"error": f"{job_label} is already queued or another task is running"})
                    return
                self._send_json(202, {"ok": True, "started": f"build:{target}"})
                return

            if path == "/api/actions/verify":
                ok, msg = start_verify_job(config_path, job_mgr)
                if not ok:
                    self._send_json(409, {"error": msg})
                    return
                self._send_json(202, {"ok": True, "started": "verify"})
                return

            if path == "/api/actions/stock":
                cfg = ensure_unified_config(config_path)
                paths = _runtime_paths(cfg)
                deployment = ClientDeploymentTarget.capture(cfg["game_dir"])

                def _run(_progress_cb, _cancel_event):
                    deployment.require_current()
                    result = restore_stock(deployment.game_dir, cfg, out_dir=paths["out_dir"])
                    if isinstance(result, dict) and result.get("ok") is False:
                        raise RuntimeError(result.get("detail") or result.get("message") or "; ".join(result.get("errors", [])) or "Restore failed")
                    return result

                if not job_mgr.start("Restore Stock", _run, lock_key=cfg["game_dir"], lock_out_dir=paths["out_dir"]):
                    self._send_json(409, {"error": "Another job is already running"})
                    return
                self._send_json(202, {"ok": True, "started": "stock"})
                return

            self._send_json(404, {"error": "Not found"})

    UnifiedWebGUIHandler.job_manager = job_mgr
    return UnifiedWebGUIHandler


class AutoShutdownMonitor:
    """Shuts down the local server when no browser tab or active job remains."""

    def __init__(
        self,
        server: ThreadingHTTPServer,
        job_mgr: JobManager,
        *,
        grace_sec: float = 5.0,
        initial_timeout_sec: float = 60.0,
    ) -> None:
        self._server = server
        self._job_mgr = job_mgr
        self._grace_sec = max(0.05, float(grace_sec))
        self._initial_timeout_sec = max(0.05, float(initial_timeout_sec))
        self._lock = threading.Lock()
        self._timer: Optional[threading.Timer] = None
        self._had_client = False
        self._stopped = False
        self._job_mgr._on_activity_change = self.refresh
        self.refresh()

    def refresh(self) -> None:
        with self._lock:
            if self._stopped:
                return
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            if self._job_mgr.subscriber_count() > 0:
                self._had_client = True
                return
            if self._job_mgr.is_running():
                return
            delay = self._grace_sec if self._had_client else self._initial_timeout_sec
            timer = threading.Timer(delay, self._trigger_shutdown)
            timer.daemon = True
            self._timer = timer
            timer.start()

    def _trigger_shutdown(self) -> None:
        with self._lock:
            if self._stopped:
                return
            if self._job_mgr.subscriber_count() > 0 or self._job_mgr.is_running():
                return
            self._stopped = True
            self._timer = None
        self._server.shutdown()

    def stop(self) -> None:
        with self._lock:
            self._stopped = True
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None


class _LocalHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = os.name != "nt"
    # Set by desktop mode to the window's focus callback; served at DESKTOP_ACTIVATE_PATH.
    desktop_activate: Optional[Callable[[], bool]] = None
    # Set by desktop mode so /api/shutdown closes the window instead of leaving it on a dead server.
    desktop_quit: Optional[Callable[[], None]] = None
    # Set by desktop mode so /api/browse-folder uses pywebview's folder dialog.
    desktop_browse_folder: Optional[Callable[[str, str], str]] = None

    def server_close(self) -> None:
        monitor = getattr(self, "auto_shutdown_monitor", None)
        if monitor is not None:
            monitor.stop()
            self.auto_shutdown_monitor = None
        super().server_close()
        guard = getattr(self, "workspace_guard", None)
        if guard is not None:
            self.workspace_guard = None
            guard.seek(0)
            msvcrt.locking(guard.fileno(), msvcrt.LK_UNLCK, 1)
            guard.close()


class WorkspaceAlreadyOpen(RuntimeError):
    def __init__(self, port: Optional[int]) -> None:
        self.port = port
        address = f" at http://127.0.0.1:{port}/" if port is not None else ""
        super().__init__(f"WOT G.I.M is already using this configuration{address}")


def start_server(
    port: int = 8742,
    config_path: str = DEFAULT_CONFIG_PATH,
    *,
    auto_shutdown_grace: Optional[float] = None,
    initial_timeout_sec: float = 60.0,
) -> tuple[ThreadingHTTPServer, int]:
    """Bind ThreadingHTTPServer strictly to 127.0.0.1, auto-incrementing up to +20 if busy."""
    workspace = os.path.normcase(os.path.realpath(os.path.abspath(config_path)))
    digest = hashlib.sha256(workspace.encode("utf-8")).hexdigest()
    lock_path = os.path.join(tempfile.gettempdir(), f"wot-gim-gui-{digest}.lock")
    guard = os.fdopen(os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_BINARY), "r+b")
    guard.seek(0)
    try:
        msvcrt.locking(guard.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError as err:
        with guard:
            guard.seek(1)
            try:
                existing_port = int(guard.read(5))
            except (OSError, ValueError):
                existing_port = 0
        raise WorkspaceAlreadyOpen(existing_port if 0 < existing_port <= 65535 else None) from err
    try:
        guard.seek(1)
        guard.truncate()
        job_mgr = JobManager()
        handler_cls = make_handler(config_path, job_mgr)
        last_err: Optional[OSError] = None
        for candidate in range(port, min(port + 21, 65536)):
            try:
                server = _LocalHTTPServer(("127.0.0.1", candidate), handler_cls)
            except OSError as err:
                last_err = err
                continue
            try:
                guard.seek(1)
                guard.write(str(server.server_port).encode("ascii"))
                guard.flush()
            except OSError:
                server.server_close()
                raise
            server.workspace_guard = guard
            if auto_shutdown_grace is not None:
                server.auto_shutdown_monitor = AutoShutdownMonitor(
                    server,
                    job_mgr,
                    grace_sec=auto_shutdown_grace,
                    initial_timeout_sec=initial_timeout_sec,
                )
            return server, server.server_port
        raise RuntimeError(f"Could not bind to a loopback port starting at {port}: {last_err}")
    except BaseException:
        guard.close()
        raise


def _open_ui(url: str, app_window: bool) -> None:
    if app_window:
        try:
            import tray_gui  # noqa: PLC0415

            tray_gui.open_app_window(url)
            return
        except Exception:
            pass
    webbrowser.open(url)


def _attach_auto_shutdown(server: ThreadingHTTPServer, grace_sec: float) -> None:
    server.auto_shutdown_monitor = AutoShutdownMonitor(
        server, server.RequestHandlerClass.job_manager, grace_sec=grace_sec
    )


# --- Desktop mode (pywebview + Microsoft Edge WebView2) -----------------------

_DESKTOP_TITLE = "WOT G.I.M"
_DESKTOP_APP_ID = "WOT.GIM.Desktop"
_DESKTOP_ICON = os.path.join(STATIC_DIR, "favicon.ico")
_CLOSE_WHILE_JOB_PROMPT = (
    "A build or deploy is still running.\n\n"
    "Cancel it and close WOT G.I.M? The current step finishes writing before the app exits."
)
_SW_SHOW = 5
_SW_RESTORE = 9
_MB_YESNO = 0x04
_MB_ICONWARNING = 0x30
_MB_DEFBUTTON2 = 0x100
_IDYES = 6
_ASFW_ANY = 0xFFFFFFFF


@functools.lru_cache(maxsize=None)
class _WindowPlacement(ctypes.Structure):
    _fields_ = [("length", ctypes.c_uint), ("flags", ctypes.c_uint), ("showCmd", ctypes.c_uint),
                ("ptMinPosition", ctypes.c_long * 2), ("ptMaxPosition", ctypes.c_long * 2),
                ("rcNormalPosition", ctypes.c_long * 4)]


def _restores_to_maximized(hwnd: Optional[int]) -> bool:
    """For a minimized window: True if restoring it would maximize it (WPF_RESTORETOMAXIMIZED)."""
    if not hwnd:
        return False
    placement = _WindowPlacement()
    placement.length = ctypes.sizeof(_WindowPlacement)
    try:
        if not _win_user32().GetWindowPlacement(ctypes.c_void_p(hwnd), ctypes.byref(placement)):
            return False
    except Exception:
        return False
    return bool(placement.flags & 0x2)


def _win_user32() -> Any:
    from ctypes import wintypes  # noqa: PLC0415

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.IsIconic.argtypes = [ctypes.c_void_p]
    user32.IsIconic.restype = wintypes.BOOL
    user32.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
    user32.ShowWindow.restype = wintypes.BOOL
    user32.SetForegroundWindow.argtypes = [ctypes.c_void_p]
    user32.SetForegroundWindow.restype = wintypes.BOOL
    user32.AllowSetForegroundWindow.argtypes = [wintypes.DWORD]
    user32.AllowSetForegroundWindow.restype = wintypes.BOOL
    user32.MessageBoxW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.UINT]
    user32.MessageBoxW.restype = ctypes.c_int
    return user32


def _load_desktop_backend() -> Optional[Any]:
    """Return the pywebview module if a WebView2 desktop window can run, else None."""
    try:
        import webview  # noqa: PLC0415
        from webview.platforms import winforms  # noqa: PLC0415
    except Exception as err:  # ImportError, or pythonnet/.NET failing to load
        print(f"[GUI] Desktop window unavailable ({type(err).__name__}: {err}); using a browser window instead")
        return None
    # Without WebView2, pywebview silently falls back to MSHTML (IE), which cannot run the UI.
    if getattr(winforms, "renderer", None) != "edgechromium":
        print("[GUI] Desktop window unavailable (Microsoft Edge WebView2 runtime not found); using a browser window instead")
        return None
    return webview


def _confirm_close_while_job_running(hwnd: Optional[int]) -> bool:
    flags = _MB_YESNO | _MB_ICONWARNING | _MB_DEFBUTTON2
    return _win_user32().MessageBoxW(hwnd, _CLOSE_WHILE_JOB_PROMPT, _DESKTOP_TITLE, flags) == _IDYES


class DesktopWindowShell:
    """Owns the pywebview window: focus requests, close confirmation and tray actions.

    In desktop mode the process lives until this window closes, which replaces
    AutoShutdownMonitor, so an SSE reconnect (e.g. a page reload) cannot stop the server.
    """

    def __init__(
        self,
        job_mgr: JobManager,
        *,
        fallback_open: Callable[[], None],
        fallback_quit: Callable[[], None],
        confirm: Callable[[Optional[int]], bool] = _confirm_close_while_job_running,
        config_path: str = DEFAULT_CONFIG_PATH,
        tray_enabled: bool = False,
    ) -> None:
        self._job_mgr = job_mgr
        self._fallback_open = fallback_open
        self._fallback_quit = fallback_quit
        self._confirm = confirm
        self._config_path = config_path
        self._tray_enabled = bool(tray_enabled)
        self._force_quit = False
        self._lock = threading.Lock()
        self._window: Any = None
        self._hwnd: Optional[int] = None
        self._closing = False

    def _read_ui_prefs(self) -> Dict[str, Any]:
        if not self._config_path or not os.path.isfile(self._config_path):
            return normalize_ui_prefs(None)
        try:
            return normalize_ui_prefs(load_config(self._config_path).get("ui"))
        except Exception:
            return normalize_ui_prefs(None)

    def attach(self, window: Any) -> None:
        with self._lock:
            self._window = window
        window.events.before_show += self._capture_hwnd
        window.events.before_show += self._maybe_restore_placement
        window.events.closing += self.on_closing

    def detach(self) -> None:
        with self._lock:
            self._window = None
            self._hwnd = None

    def _capture_hwnd(self, window: Any) -> None:
        # before_show runs on the GUI thread, where WinForms allows reading Handle.
        try:
            hwnd = int(window.native.Handle.ToInt64())
        except Exception:
            return
        with self._lock:
            self._hwnd = hwnd

    def _maybe_restore_placement(self, window: Any) -> None:
        if not self._read_ui_prefs().get("remember_window", True):
            return
        self._restore_placement(window)

    @staticmethod
    def _restore_placement(window: Any) -> None:
        """before_show handler (GUI thread): reopen where the window was last closed.

        WinForms bounds are physical pixels, so they round-trip exactly. A rectangle that no
        longer overlaps a connected screen enough to grab the title bar is ignored.
        """
        saved = _load_gui_state().get("window")
        if not isinstance(saved, dict):
            return
        try:
            x, y, width, height = (int(saved[key]) for key in ("x", "y", "width", "height"))
        except (KeyError, TypeError, ValueError):
            return
        if width < 200 or height < 150:
            return
        try:
            from System.Drawing import Rectangle  # noqa: PLC0415 - loaded by pywebview's WinForms backend
            from System.Windows.Forms import FormStartPosition, FormWindowState, Screen  # noqa: PLC0415

            form = window.native
            rect = Rectangle(x, y, width, height)
            title_bar = Rectangle(x, y, width, 40)
            visible = (Rectangle.Intersect(screen.WorkingArea, title_bar) for screen in Screen.AllScreens)
            if not any(part.Width >= 120 and part.Height >= 20 for part in visible):
                return
            form.StartPosition = FormStartPosition.Manual
            form.Bounds = rect
            if saved.get("maximized") is True:
                form.WindowState = FormWindowState.Maximized
        except Exception as err:
            print(f"[GUI] Could not restore the window position: {err}")

    def _save_placement(self, window: Any) -> None:
        """Record the restored (un-maximized) bounds and whether the window was maximized."""
        if not self._read_ui_prefs().get("remember_window", True):
            return
        try:
            from System.Windows.Forms import FormWindowState  # noqa: PLC0415

            form = window.native
            state = form.WindowState
            bounds = form.Bounds if state == FormWindowState.Normal else form.RestoreBounds
            maximized = state == FormWindowState.Maximized
            if state == FormWindowState.Minimized:
                maximized = _restores_to_maximized(self._hwnd)
            placement = {"x": int(bounds.X), "y": int(bounds.Y), "width": int(bounds.Width),
                         "height": int(bounds.Height), "maximized": bool(maximized)}
        except Exception as err:
            print(f"[GUI] Could not read the window position: {err}")
            return
        if placement["width"] > 0 and placement["height"] > 0:
            _update_gui_state(window=placement)

    def on_closing(self, window: Any = None) -> bool:
        """pywebview closing handler, run on the GUI thread. False keeps the window open."""
        ui = self._read_ui_prefs()
        if not self._force_quit and self._tray_enabled and ui.get("minimize_to_tray"):
            with self._lock:
                current = window if window is not None else self._window
            if current is not None:
                if ui.get("remember_window", True):
                    self._save_placement(current)
                try:
                    current.hide()
                except Exception as err:
                    print(f"[GUI] Could not hide the desktop window: {err}")
            return False
        if self._job_mgr.is_running():
            with self._lock:
                hwnd = self._hwnd
            if not self._confirm(hwnd):
                with self._lock:
                    self._force_quit = False
                return False
        with self._lock:
            self._closing = True
            current = window if window is not None else self._window
        if current is not None and ui.get("remember_window", True):
            self._save_placement(current)
        # Refuse new jobs and cancel a running one. The caller of webview.start()
        # then waits in JobManager.shutdown() until the job stops at a safe point.
        self._job_mgr.close_admission()
        return True

    def browse_folder(self, initial_dir: str = "", title: str = "Select Folder") -> str:
        """Open pywebview folder picker dialog on the attached window."""
        del title
        with self._lock:
            window = self._window
        if window is None:
            return _tk_browse_folder(initial_dir)
        import webview  # noqa: PLC0415

        dialog_type = getattr(webview, "FOLDER_DIALOG", None)
        if dialog_type is None and hasattr(webview, "FileDialog"):
            dialog_type = webview.FileDialog.FOLDER
        expanded = os.path.expandvars(initial_dir.strip()) if isinstance(initial_dir, str) and initial_dir.strip() else ""
        directory = expanded if (expanded and os.path.isdir(expanded)) else ""
        result = window.create_file_dialog(dialog_type, directory=directory)
        if isinstance(result, (list, tuple)) and result:
            return str(result[0])
        if isinstance(result, str):
            return result
        return ""

    def activate(self) -> bool:
        """Bring the window to the front from any thread. False once closing has begun.

        Before the window exists there is nothing to focus: the new window takes focus itself.
        """
        with self._lock:
            if self._closing:
                return False
            if self._window is None:
                return True
        threading.Thread(target=self._bring_to_front, name="gui-activate", daemon=True).start()
        return True

    def _bring_to_front(self) -> None:
        with self._lock:
            window, hwnd = self._window, self._hwnd
        if window is None:
            return
        try:
            if hwnd:
                user32 = _win_user32()
                user32.ShowWindow(hwnd, _SW_RESTORE if user32.IsIconic(hwnd) else _SW_SHOW)
                user32.SetForegroundWindow(hwnd)
            else:
                window.restore()
                window.show()
        except Exception as err:
            print(f"[GUI] Could not focus the desktop window: {err}")

    def open_ui(self) -> None:
        """Tray "Open": focus the window, or open a browser window after a fallback."""
        with self._lock:
            has_window = self._window is not None
        if has_window:
            self.activate()
        else:
            self._fallback_open()

    def quit(self) -> None:
        """Tray "Quit": close the window through on_closing, so a running job still asks first."""
        with self._lock:
            self._force_quit = True
            window = self._window
        if window is None:
            self._fallback_quit()
        else:
            window.destroy()


def _activate_running_window(port: int, timeout: float = 3.0) -> Optional[int]:
    """Ask the instance on port to focus its desktop window. Returns the HTTP status or None."""
    if os.name == "nt":
        try:
            # This launcher holds the user's foreground right; hand it to the running instance.
            _win_user32().AllowSetForegroundWindow(_ASFW_ANY)
        except Exception:
            pass
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        conn.request("POST", DESKTOP_ACTIVATE_PATH, body=b"{}", headers={"Content-Type": "application/json"})
        return conn.getresponse().status
    except (OSError, http.client.HTTPException):
        return None
    finally:
        conn.close()


def _run_desktop(
    webview: Any,
    server: ThreadingHTTPServer,
    url: str,
    *,
    config_path: str,
    tray_enabled: bool,
    debug: bool,
    idle_grace: Optional[float],
) -> None:
    """Serve on a background thread and run the WebView2 window on the main thread.

    pywebview must own the main thread. The tray keeps its own Win32 message loop on
    a separate thread: TrayController.run() creates its hidden window on the calling
    thread, and Win32 message queues are per-thread, so the two loops never compete.
    If the window cannot start, the browser fallback (with AutoShutdownMonitor when
    idle_grace is set) takes over.
    """
    job_mgr = server.RequestHandlerClass.job_manager
    shell = DesktopWindowShell(
        job_mgr,
        fallback_open=lambda: _open_ui(url, True),
        fallback_quit=server.shutdown,
        config_path=config_path,
        tray_enabled=tray_enabled,
    )
    # Hooks go in before serving, so a second launch never sees a desktop instance as a browser one.
    server.desktop_activate = shell.activate
    server.desktop_quit = shell.quit
    server.desktop_browse_folder = shell.browse_folder
    server_thread = threading.Thread(target=server.serve_forever, name="gui-http", daemon=True)
    server_thread.start()
    tray = tray_thread = None
    if tray_enabled:
        import tray_gui  # noqa: PLC0415

        tray = tray_gui.TrayController(
            on_open=shell.open_ui,
            on_apply_sync=lambda: start_apply_sync_job(config_path, job_mgr),
            on_verify=lambda: start_verify_job(config_path, job_mgr),
            on_quit=shell.quit,
        )
        tray_thread = threading.Thread(target=tray.run, name="gui-tray", daemon=True)
        tray_thread.start()
    try:
        try:
            try:
                # Own taskbar identity, so the button shows our icon instead of pythonw's.
                ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(_DESKTOP_APP_ID)
            except Exception:
                pass
            window = webview.create_window(
                _DESKTOP_TITLE,
                url,
                width=1360,
                height=860,
                min_size=(1024, 640),
                text_select=True,
                background_color="#100f0d",
            )
            shell.attach(window)
            webview.start(
                gui="edgechromium",
                debug=debug,
                icon=_DESKTOP_ICON if os.path.isfile(_DESKTOP_ICON) else None,
            )
        except Exception as err:
            server.desktop_activate = server.desktop_quit = server.desktop_browse_folder = None
            shell.detach()
            print(f"[GUI] Desktop window failed to start ({type(err).__name__}: {err}); using a browser window instead")
            if idle_grace is not None:
                _attach_auto_shutdown(server, idle_grace)
            _open_ui(url, True)
            while server_thread.is_alive():
                server_thread.join(0.5)
    except KeyboardInterrupt:
        print("\n[GUI] Shutting down...")
    finally:
        server.desktop_activate = server.desktop_quit = server.desktop_browse_folder = None
        # Keep the tray icon while a cancelled job reaches a safe stopping point.
        job_mgr.shutdown()
        if tray is not None:
            tray.stop()
        server.shutdown()
        server.server_close()
        if tray_thread is not None:
            tray_thread.join(2.0)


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
        import tray_gui  # noqa: PLC0415

        job_mgr = server.RequestHandlerClass.job_manager
        tray = tray_gui.TrayController(
            on_open=lambda: _open_ui(url, app_window),
            on_apply_sync=lambda: start_apply_sync_job(args.config, job_mgr),
            on_verify=lambda: start_verify_job(args.config, job_mgr),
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
            job_mgr.shutdown()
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
