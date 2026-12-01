#!/usr/bin/env python3
"""
web_gui.py - Local web GUI server for WOT G.I.M.

Serves unified/gui_static/ and exposes REST + SSE endpoints on 127.0.0.1.
"""

import argparse
import functools
import io
import json
import os
import queue
import sys
import threading
import webbrowser
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import parse_qs, urlparse

from PIL import Image

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
_TEXTURES_SCRIPTS = os.path.join(REPO_ROOT, "textures", "scripts")
_SHADOWS_DIR = os.path.join(REPO_ROOT, "shadows")
for _p in (_TEXTURES_SCRIPTS, _SHADOWS_DIR, os.path.dirname(os.path.abspath(__file__))):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import hw_compute  # noqa: E402

from wot_common import CAMOS_WOTMOD, camo_archive_paths  # noqa: E402
from wot_discovery import (  # noqa: E402
    CONFIG_IO_LOCK,
    DEFAULT_CONFIG_PATH,
    CAMO_ENCODINGS,
    _mounted_hd_vehicle_pkgs,
    detect_client_paths,
    list_installed_models,
    is_camo_entry,
    map_albedo_blocker,
    resolve_camo_specs,
    resolve_tank_textures,
    save_config,
    scan_vehicle_catalog,
    scan_camo_catalog,
    scan_client_maps,
    scan_map_albedo,
    selected_camo_paths,
    scaled_dimensions,
    upscale_scale,
    vehicle_icon,
)
from build_mod import (  # noqa: E402
    BuildCancelled,
    DEFAULT_CACHE_DIR,
    DEFAULT_OUT_DIR,
    DEFAULT_REALESRGAN,
    _sync_wotmod,
    build_camos_wotmod,
    build_texture_wotmod,
    camo_cache_model,
)
from map_textures import (  # noqa: E402
    build_map_selection,
    read_map_manifest,
)
from unified_core import (  # noqa: E402
    CORE_WOTMOD,
    DEFAULT_SHADOWS_CONFIG,
    _any_native_enabled,
    _atomic_copy,
    _remove_files,
    build_unified_core_wotmod,
    deploy_configured_maps,
    effective_compute_mode,
    ensure_unified_config,
    find_map_config,
    get_configured_maps,
    install_map_package,
    map_package_status,
    plan_sync,
    remove_map_package,
    resolve_albedo_tank_specs,
    restore_stock,
)
from verify_unified import _inspect_native_shadow, get_unified_status, run_unified_verification  # noqa: E402

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "gui_static")


def _map_archive(map_spec: Dict[str, Any]) -> Path:
    return Path(DEFAULT_OUT_DIR) / map_spec["wotmod"]


def _map_built_entries(map_spec: Dict[str, Any]) -> set[str]:
    try:
        return set(read_map_manifest(_map_archive(map_spec))["sources"])
    except (OSError, ValueError, KeyError, zipfile.BadZipFile):
        return set()


def _map_package_summary(map_cfg: Dict[str, Any], status: Dict[str, Any]) -> Dict[str, Any]:
    selection = set(map_cfg.get("textures", []))
    scale = map_cfg.get("scale", 2)
    archive = _map_archive(map_cfg)
    result = {
        **status,
        "key": map_cfg["key"],
        "map_id": map_cfg["map_id"],
        "name": map_cfg["name"],
        "wotmod": map_cfg["wotmod"],
        "selected_count": len(selection),
        "scale": scale,
        "enabled": bool(map_cfg.get("enabled", True)),
        "mark_badges": bool(map_cfg.get("mark_badges", False)),
        "size": None,
    }
    try:
        manifest = read_map_manifest(archive)
        result["marked"] = manifest.get("marked") is True
        result["size"] = archive.stat().st_size
        result["built"] = True
        result["rebuild"] = (
            result.get("local_ok") is False
            or set(manifest["sources"]) != selection
            or manifest["scale"] != scale
            or result["marked"] != bool(map_cfg.get("mark_badges", False))
        )
    except (OSError, ValueError, KeyError, zipfile.BadZipFile):
        result["built"] = False
        result["rebuild"] = bool(selection)
    return result


def _map_specs(game_dir: str, map_cfg: Dict[str, Any], paths: set[str], scale: int) -> List[Dict[str, Any]]:
    catalog = scan_map_albedo(game_dir, map_cfg["map_id"])
    results = []
    for entry in sorted(paths):
        record = catalog.get(entry)
        if record is None:
            raise ValueError(f"{map_cfg['name']} texture unavailable for building: {entry}")
        blocker = map_albedo_blocker(record, map_cfg["map_id"])
        if blocker:
            raise ValueError(f"{entry}: {blocker}")
        scaled_dimensions(record["width"], record["height"], scale)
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

    @staticmethod
    def _matches_dep(target: Optional[str], pattern: str) -> bool:
        if not target:
            return False
        if pattern.endswith("*"):
            return target.startswith(pattern[:-1])
        return target == pattern

    def _can_run_locked(self, item: Dict[str, Any]) -> bool:
        if self._exclusive_running:
            return False
        meta = item["meta"]
        if meta.get("exclusive", False):
            if self._active_count > 0:
                return False
        elif self._active_count >= self.max_parallel:
            return False
        deps = meta.get("depends_on") or []
        if deps:
            my_id = item["job"]["id"]
            for prev in self._jobs:
                if prev["id"] < my_id and prev["status"] in ("queued", "running"):
                    if any(self._matches_dep(prev["target"], pat) for pat in deps):
                        return False
        return True

    def is_running(self) -> bool:
        with self._lock:
            return self._running

    def snapshot(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [self._public_job(j) for j in self._jobs]

    def subscribe(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=256)
        with self._sub_lock:
            self._subscribers.append(q)
        return q

    def unsubscribe(self, q: queue.Queue) -> None:
        with self._sub_lock:
            if q in self._subscribers:
                self._subscribers.remove(q)

    def emit(self, event: str, payload: Dict[str, Any]) -> None:
        msg = f"event: {event}\ndata: {json.dumps(payload)}\n\n"
        with self._sub_lock:
            dead: List[queue.Queue] = []
            for q in self._subscribers:
                try:
                    q.put_nowait(msg)
                except queue.Full:
                    dead.append(q)
            for q in dead:
                self._subscribers.remove(q)

    def cancel(self) -> bool:
        self._cancel_event.set()
        with self._cond:
            for item in self._pending:
                item["job"]["status"] = "cancelled"
                item["job"]["detail"] = "Cancelled"
            self._pending.clear()
            snap = [self._public_job(j) for j in self._jobs]
            self._cond.notify_all()
        self.emit("log", {"line": "[CANCEL] Cancellation requested...", "level": "warn"})
        self.emit("queue", {"jobs": snap})
        return True

    def start(self, label: str, fn: Callable[[Callable[[Dict[str, Any]], None], threading.Event], Any]) -> bool:
        subjobs = getattr(fn, "_subjobs", None)
        queueable = bool(getattr(fn, "_queueable", False))
        job_target = getattr(fn, "_job_target", None)
        entries = (
            [self._normalize_subjob(item) for item in subjobs]
            if subjobs else [{"label": label, "target": job_target, "fn": fn, "meta": {}}]
        )

        with self._cond:
            if self._running:
                if not queueable or not self._batch_queueable:
                    return False
                active_targets = {
                    j["target"] for j in self._jobs
                    if j["target"] and j["status"] in ("running", "queued")
                }
                if any(e["target"] in active_targets for e in entries):
                    return False
                for e in entries:
                    job = {
                        "id": self._next_id,
                        "label": e["label"],
                        "target": e["target"],
                        "status": "queued",
                        "percent": 0,
                        "detail": "Queued",
                    }
                    self._next_id += 1
                    self._jobs.append(job)
                    self._pending.append({"job": job, "fn": e["fn"], "meta": e["meta"]})
                snap = [self._public_job(j) for j in self._jobs]
                queued = True
                self._cond.notify_all()
            else:
                self._running = True
                self._batch_queueable = queueable
                self._cancel_event.clear()
                self._jobs = []
                self._pending = []
                self._active_count = 0
                self._exclusive_running = False
                for e in entries:
                    job = {
                        "id": self._next_id,
                        "label": e["label"],
                        "target": e["target"],
                        "status": "queued",
                        "percent": 0,
                        "detail": "Queued",
                    }
                    self._next_id += 1
                    self._jobs.append(job)
                    self._pending.append({"job": job, "fn": e["fn"], "meta": e["meta"]})
                snap = [self._public_job(j) for j in self._jobs]
                queued = False

        self.emit("queue", {"jobs": snap})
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

                def _progress_cb(ev: Dict[str, Any], active_job: Dict[str, Any] = job) -> None:
                    cur = int(ev.get("current", 0))
                    tot = int(ev.get("total", 0))
                    pct = int(round((cur / tot) * 100)) if tot > 0 else 0
                    msg = str(ev.get("message", active_job["label"]))
                    with self._lock:
                        active_job["percent"] = pct
                        active_job["detail"] = msg
                        snap_prog = [self._public_job(j) for j in self._jobs]
                    self.emit(
                        "progress",
                        {
                            "job_id": active_job["id"],
                            "target": active_job["target"],
                            "current": cur,
                            "total": tot,
                            "percent": pct,
                            "stage": ev.get("phase", active_job["label"]),
                            "label": msg,
                        },
                    )
                    self.emit("queue", {"jobs": snap_prog})

                try:
                    self.emit("log", {"line": f"[JOB] Starting: {job['label']}"})
                    res = job_fn(_progress_cb, self._cancel_event)
                    stream.flush()
                    with self._lock:
                        job["status"] = "done"
                        job["percent"] = 100
                        job["detail"] = "Done"
                        snap_done = [self._public_job(j) for j in self._jobs]
                    with state_lock:
                        state["last_result"] = res
                        state["completed"] += 1
                    self.emit("queue", {"jobs": snap_done})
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
                        snap_cancel = [self._public_job(j) for j in self._jobs]
                        self._cond.notify_all()
                    self.emit("log", {"line": f"[CANCELLED] {job['label']} was cancelled.", "level": "warn"})
                    self.emit("queue", {"jobs": snap_cancel})
                    self.emit("job_done", {"target": job["target"], "ok": False})
                except Exception as err:
                    stream.flush()
                    with state_lock:
                        state["had_error"] = True
                    with self._lock:
                        job["status"] = "error"
                        job["detail"] = str(err)
                        snap_err = [self._public_job(j) for j in self._jobs]
                    self.emit("log", {"line": f"[ERROR] {err}", "level": "err"})
                    self.emit("queue", {"jobs": snap_err})
                    self.emit("job_done", {"target": job["target"], "ok": False})
                finally:
                    with self._cond:
                        self._active_count -= 1
                        if item["meta"].get("exclusive", False):
                            self._exclusive_running = False
                        self._cond.notify_all()

            try:
                while True:
                    to_launch: List[Dict[str, Any]] = []
                    snap_start: Optional[List[Dict[str, Any]]] = None
                    with self._cond:
                        if self._cancel_event.is_set() and self._pending:
                            for rem in self._pending:
                                rem["job"]["status"] = "cancelled"
                                rem["job"]["detail"] = "Cancelled"
                            self._pending.clear()
                            snap_start = [self._public_job(j) for j in self._jobs]
                        else:
                            idx = 0
                            while idx < len(self._pending):
                                candidate = self._pending[idx]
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
                                snap_start = [self._public_job(j) for j in self._jobs]

                        if snap_start is not None:
                            # Emit outside lock below
                            pass

                        done_all = not to_launch and not self._pending and self._active_count == 0
                        if not to_launch and not done_all:
                            self._cond.wait()
                            continue

                    if snap_start is not None:
                        self.emit("queue", {"jobs": snap_start})
                    for item in to_launch:
                        threading.Thread(target=_run_subjob, args=(item,), daemon=True).start()
                    if done_all:
                        break

                last_result = state["last_result"]
                completed = state["completed"]
                if state["cancelled"] or self._cancel_event.is_set():
                    self.emit("done", {"ok": False, "message": "Build cancelled"})
                elif isinstance(last_result, dict) and "checks" in last_result and completed == 1:
                    self.emit("verify_result", last_result)
                    self.emit(
                        "done",
                        {
                            "ok": bool(last_result.get("ok", False)),
                            "message": "Verification passed" if last_result.get("ok") else "Verification found issues",
                            "checks": last_result["checks"],
                        },
                    )
                elif state["had_error"]:
                    self.emit("done", {"ok": False, "message": "One or more tasks failed"})
                else:
                    msg = f"{completed} tasks completed" if completed > 1 else f"{label} completed"
                    self.emit("done", {"ok": True, "message": msg})
            finally:
                try:
                    stream.flush()
                except Exception:
                    pass
                sys.stdout = orig_out
                sys.stderr = orig_err
                with self._cond:
                    self._running = False
                    self._cond.notify_all()

        threading.Thread(target=_coordinator_loop, daemon=True).start()
        return True


def _find_cached_png(base_name: str, tw: int, th: int, model_token: str, allow_legacy: bool) -> Optional[str]:
    model_file = f"{base_name}_{model_token}_{tw}x{th}.png"
    if os.path.isfile(os.path.join(DEFAULT_CACHE_DIR, model_file)):
        return model_file
    if allow_legacy:
        legacy_file = f"{base_name}_{tw}x{th}.png"
        if os.path.isfile(os.path.join(DEFAULT_CACHE_DIR, legacy_file)):
            return legacy_file
    return None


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


def _built_texture_archive(tank: Dict[str, Any]) -> Optional[Path]:
    key = tank.get("key")
    if not key:
        return None
    return _local_file(DEFAULT_OUT_DIR, tank.get("wotmod") or f"{key}_4k.wotmod", ".wotmod")


def _encode_texture_png(image: Image.Image, thumbnail: bool = False) -> bytes:
    buf = io.BytesIO()
    if thumbnail:
        image.thumbnail((112, 112), Image.Resampling.LANCZOS)
    preview = image if image.mode == "RGB" else image.convert("RGB")
    preview.save(buf, format="PNG", compress_level=1)
    return buf.getvalue()


@functools.lru_cache(maxsize=256)
def _cached_thumbnail_png(archive: str, entry: str, mtime_ns: int) -> bytes:
    del mtime_ns
    with zipfile.ZipFile(archive) as zf, zf.open(entry) as dds, Image.open(dds) as image:
        return _encode_texture_png(image, thumbnail=True)


@functools.lru_cache(maxsize=256)
def _cached_vehicle_icon_png(archive: str, entry: str, mtime_ns: int) -> bytes:
    del mtime_ns
    with zipfile.ZipFile(archive) as zf:
        return zf.read(entry)


def make_handler(config_path: str, job_mgr: JobManager):
    class UnifiedWebGUIHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            pass

        def handle(self) -> None:
            try:
                super().handle()
            except ConnectionError:
                self.close_connection = True

        def _send_json(self, code: int, data: Any) -> None:
            body = json.dumps(data).encode("utf-8")
            self._send_bytes(code, "application/json; charset=utf-8", body)

        def _send_bytes(
            self,
            code: int,
            content_type: str,
            data: bytes,
            cache_control: Optional[str] = None,
        ) -> None:
            try:
                self.send_response(code)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(data)))
                if self.close_connection:
                    self.send_header("Connection", "close")
                if cache_control is not None:
                    self.send_header("Cache-Control", cache_control)
                elif content_type in ("image/png", "application/json; charset=utf-8"):
                    self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(data)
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
            self._send_bytes(200, MIME_TYPES.get(ext, "application/octet-stream"), full.read_bytes())

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)

            if path == "/api/status":
                cfg = ensure_unified_config(config_path)
                status = get_unified_status(cfg["game_dir"], DEFAULT_OUT_DIR, cfg)
                configured = get_configured_maps(cfg)
                status["maps"] = [_map_package_summary(m_cfg, m_st) for m_cfg, m_st in zip(configured, status["maps"])]
                status["job_running"] = job_mgr.is_running()
                status["jobs"] = job_mgr.snapshot()
                self._send_json(200, status)
                return

            if path == "/api/config":
                cfg = ensure_unified_config(config_path)
                self._send_json(200, {"config": cfg, "available_models": list_installed_models(DEFAULT_REALESRGAN)})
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
                nation = (qs.get("nation", [""])[0] or "").strip()
                vehicle_dir = (qs.get("vehicle_dir", [""])[0] or "").strip()
                include_chassis = (qs.get("include_chassis", ["0"])[0] or "0") in ("1", "true", "True")
                if not nation or not vehicle_dir:
                    self._send_json(400, {"error": "nation and vehicle_dir are required"})
                    return
                tank = _configured_tank(cfg, nation, vehicle_dir)
                raw_tex = resolve_tank_textures(
                    cfg["game_dir"], nation, vehicle_dir,
                    include_chassis=include_chassis, include_skins_chassis=tank.get("include_skins_chassis", []),
                )
                archive = _built_texture_archive(tank)
                built_entries = set()
                if archive:
                    try:
                        with zipfile.ZipFile(archive) as zf:
                            built_entries = set(zf.namelist())
                    except (OSError, zipfile.BadZipFile):
                        pass
                items = []
                model = cfg.get("am_model", "ultrasharp-4x")
                for rel_base, pkg_name, vw, vh, tw, th, fourcc, tex_type in raw_tex:
                    if tex_type != "AM":
                        continue
                    base_name = Path(rel_base).name
                    cached_file = _find_cached_png(base_name, tw, th, model, model == "ultrasharp-4x")
                    entry = f"vehicles/{nation}/{vehicle_dir}/{rel_base}_hd.dds"
                    items.append({
                        "rel_base": rel_base,
                        "name": base_name,
                        "pkg": pkg_name,
                        "entry": entry,
                        "vw": vw, "vh": vh, "tw": tw, "th": th,
                        "fourcc": fourcc,
                        "tex_type": tex_type,
                        "cache_file": cached_file,
                        "built": f"res/{entry}" in built_entries,
                    })
                self._send_json(200, {"textures": items})
                return

            if path == "/api/camo-textures":
                cfg = ensure_unified_config(config_path)
                selected = selected_camo_paths(cfg)
                scale = upscale_scale(cfg, "camo_scale", 4)
                built = camo_archive_paths(os.path.join(DEFAULT_OUT_DIR, CAMOS_WOTMOD)) or set()
                am_model = cfg.get("am_model", "ultrasharp-4x")
                use_npu = bool(cfg.get("use_npu", True))
                catalog = scan_camo_catalog(cfg["game_dir"], force=qs.get("rescan") == ["1"])
                items = []
                models = {kind: camo_cache_model(kind, am_model, DEFAULT_REALESRGAN, use_npu)
                          for kind in ("CAMO_MASK", "CAMO_RGB")}
                cached_names = {item.name for item in Path(DEFAULT_CACHE_DIR).glob("*.png")}
                for item in sorted(catalog.values(), key=lambda camo: (camo.name.casefold(), camo.entry)):
                    model, _ = models[item.texture_type]
                    tw, th = item.width * scale, item.height * scale
                    cache_name = f"{item.cache_key}_{model}_{tw}x{th}.png"
                    items.append({
                        "entry": item.entry, "name": item.name, "pkg": os.path.basename(item.package),
                        "aliases": item.aliases, "nation": item.nation,
                        "vw": item.width, "vh": item.height, "tw": tw, "th": th,
                        "fourcc": item.encoding, "supported": item.encoding in CAMO_ENCODINGS,
                        "built": all(entry in built for entry in item.output_entries),
                        "cache_file": cache_name if cache_name in cached_names else None,
                        "selected": item.entry in selected,
                    })
                self._send_json(200, {"textures": items, "missing": sorted(selected - catalog.keys()), "scale": scale})
                return

            if path == "/api/maps/catalog":
                cfg = ensure_unified_config(config_path)
                configured_ids = {m["map_id"] for m in get_configured_maps(cfg)}
                maps = [{**m, "configured": m["map_id"] in configured_ids} for m in scan_client_maps(cfg["game_dir"])]
                self._send_json(200, {"maps": maps})
                return

            if path == "/api/map-albedo":
                cfg = ensure_unified_config(config_path)
                map_key = (qs.get("map", ["karelia"])[0] or "karelia").strip()
                map_cfg = find_map_config(cfg, map_key)
                if map_cfg is None:
                    self._send_json(404, {"error": f"Unknown map: {map_key}"})
                    return
                textures = scan_map_albedo(cfg["game_dir"], map_cfg["map_id"])
                selected = set(map_cfg.get("textures", []))
                built_entries = _map_built_entries(map_cfg)
                items = []
                for entry, record in sorted(textures.items(), key=lambda pair: Path(pair[0]).name.lower()):
                    blocker = map_albedo_blocker(record, map_cfg["map_id"])
                    items.append({
                        "entry": entry, "name": Path(entry).stem.removesuffix("_hd"),
                        "pkg": Path(record["package"]).name, "map": map_cfg["key"], "local": record["local"],
                        "vw": record["width"], "vh": record["height"], "fourcc": record["format"],
                        "built": entry in built_entries,
                        "blocker": blocker, "supported": not blocker, "selected": entry in selected,
                    })
                pkg_status = map_package_status(cfg["game_dir"], DEFAULT_OUT_DIR, map_cfg)
                self._send_json(200, {
                    "map": map_cfg["key"],
                    "map_id": map_cfg["map_id"],
                    "name": map_cfg["name"],
                    "textures": items,
                    "scale": map_cfg["scale"],
                    "missing": sorted(selected - textures.keys()),
                    "package": _map_package_summary(map_cfg, pkg_status),
                })
                return

            if path == "/api/texture-image":
                cfg = ensure_unified_config(config_path)
                entry = qs.get("entry", [""])[0]
                variant = qs.get("variant", [""])[0]
                parts = entry.split("/")
                map_key = (qs.get("map", [""])[0] or "").strip()
                map_cfg = find_map_config(cfg, map_key) if map_key else None
                is_camo = is_camo_entry(entry)
                is_tank = (len(parts) >= 4 and parts[0] == "vehicles"
                           and not any(part in ("", ".", "..") for part in parts)
                           and "\\" not in entry and "\0" not in entry
                           and entry.endswith("_AM_hd.dds"))
                if variant not in ("vanilla", "built") or not (map_cfg or is_camo or is_tank):
                    self._send_json(400, {"error": "Invalid texture selection"})
                    return

                if map_cfg:
                    records = scan_map_albedo(cfg["game_dir"], map_cfg["map_id"])
                    record = records.get(entry)
                    if record is None:
                        self._send_json(404, {"error": f"{map_cfg['name']} albedo texture not found"})
                        return
                    if variant == "vanilla":
                        archive = record["package"]
                    else:
                        archive = _map_archive(map_cfg) if entry in _map_built_entries(map_cfg) else None
                        entry = f"res/{entry}"
                elif is_camo:
                    camo = scan_camo_catalog(cfg["game_dir"]).get(entry)
                    if camo is None:
                        self._send_json(404, {"error": "Camouflage texture is absent from the client"})
                        return
                    if variant == "vanilla":
                        archive, entry = camo.package, camo.source
                    else:
                        archive = Path(DEFAULT_OUT_DIR) / CAMOS_WOTMOD
                        entry = f"res/{camo.source}"
                elif variant == "vanilla":
                    pkg_name = qs.get("pkg", [""])[0]
                    packages = _mounted_hd_vehicle_pkgs(cfg["game_dir"])
                    archive = next((p for p in sorted(packages)
                                    if os.path.basename(p) == pkg_name), None)
                else:
                    archive = _built_texture_archive(_configured_tank(cfg, parts[1], parts[2]))
                    entry = f"res/{entry}"
                if not archive:
                    self._send_json(404, {"error": "Texture archive not found"})
                    return

                try:
                    thumb = qs.get("thumb") == ["1"]
                    if thumb:
                        mtime_ns = os.stat(archive).st_mtime_ns
                        data = _cached_thumbnail_png(str(archive), entry, mtime_ns)
                        self._send_bytes(200, "image/png", data, cache_control="private, max-age=300")
                    else:
                        with zipfile.ZipFile(archive) as zf, zf.open(entry) as dds, Image.open(dds) as image:
                            self._send_texture_image(image, thumbnail=False, cache_control="private, max-age=300")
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
                fname = (qs.get("file", [""])[0] or "").strip()
                full = _local_file(DEFAULT_CACHE_DIR, fname, ".png")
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
                    self.wfile.write(b": connected\n\n")
                    self.wfile.flush()
                    while True:
                        try:
                            msg = q.get(timeout=15.0)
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

            if path == "/" or path in ("/index.html", "/styles.css", "/app.js") or path.startswith("/static/"):
                self._serve_static(path)
                return

            self._send_json(404, {"error": "Not found"})

        def _drain_small_body(self) -> None:
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if 0 < length <= 65536:
                    self.rfile.read(length)
            except (ValueError, OSError):
                pass

        def do_POST(self) -> None:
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
                        scale = payload.get("scale", upscale_scale(cfg, "camo_scale", 4))
                        if type(scale) is not int or scale not in (2, 4):
                            raise ValueError("Upscale factor must be 2× or 4×")
                        catalog = scan_camo_catalog(cfg["game_dir"])
                        selectable = {entry for entry, camo in catalog.items() if camo.encoding in CAMO_ENCODINGS}
                        if set(paths) - (selectable | selected_camo_paths(cfg)):
                            raise ValueError("The selection contains unavailable or unsupported camouflage textures")
                        for entry in set(paths) & selectable:
                            camo = catalog[entry]
                            scaled_dimensions(camo.width, camo.height, scale)
                        cfg["camo_textures"] = sorted(set(paths))
                        cfg["camo_scale"] = scale
                        save_config(cfg, config_path)
                    self._send_json(200, {"camo_textures": cfg["camo_textures"], "scale": scale})
                except (ValueError, OSError, AttributeError) as err:
                    self._send_json(400, {"error": str(err)})
                return

            if path == "/api/maps/add":
                try:
                    map_id = str(payload.get("map_id", "")).strip()
                    with CONFIG_IO_LOCK:
                        cfg = ensure_unified_config(config_path)
                        available = {m["map_id"]: m for m in scan_client_maps(cfg["game_dir"])}
                        if map_id not in available:
                            raise ValueError(f"Map package not found in client: {map_id}")
                        maps_list = get_configured_maps(cfg)
                        existing = next((m for m in maps_list if m["map_id"] == map_id), None)
                        if existing is None:
                            spec = available[map_id]
                            existing = {
                                "key": spec["key"],
                                "map_id": spec["map_id"],
                                "name": spec["name"],
                                "wotmod": spec["wotmod"],
                                "enabled": True,
                                "scale": 2,
                                "mark_badges": False,
                                "textures": [],
                            }
                            maps_list.append(existing)
                            cfg["maps"] = maps_list
                            cfg.pop("karelia_textures", None)
                            cfg.pop("karelia_scale", None)
                            save_config(cfg, config_path)
                    self._send_json(200, {"map": existing, "maps": maps_list})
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
                        cfg["maps"] = maps_list
                        cfg.pop("karelia_textures", None)
                        cfg.pop("karelia_scale", None)
                        save_config(cfg, config_path)
                    self._send_json(200, {
                        "map": map_key,
                        "mark_badges": map_cfg["mark_badges"],
                        "enabled": map_cfg["enabled"],
                    })
                except (ValueError, OSError) as err:
                    self._send_json(400, {"error": str(err)})
                return

            if path == "/api/maps/remove":
                try:
                    map_key = str(payload.get("map", "")).strip()
                    with CONFIG_IO_LOCK:
                        cfg = ensure_unified_config(config_path)
                        map_cfg = find_map_config(cfg, map_key)
                        if map_cfg is None:
                            raise ValueError(f"Unknown map: {map_key}")
                        pkg_status = map_package_status(cfg["game_dir"], DEFAULT_OUT_DIR, map_cfg)
                        if pkg_status.get("installed"):
                            raise ValueError(f"Remove the installed {map_cfg['name']} package from the client first")
                        maps_list = [m for m in get_configured_maps(cfg) if m["key"] != map_key]
                        cfg["maps"] = maps_list
                        cfg.pop("karelia_textures", None)
                        cfg.pop("karelia_scale", None)
                        save_config(cfg, config_path)
                    self._send_json(200, {"maps": maps_list})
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
                        scale = payload.get("scale", map_cfg.get("scale", 2))
                        if type(scale) is not int or scale not in (2, 4):
                            raise ValueError("Upscale factor must be 2× or 4×")
                        _map_specs(cfg["game_dir"], map_cfg, set(paths), scale)
                        map_cfg["textures"] = sorted(set(paths))
                        map_cfg["scale"] = scale
                        cfg["maps"] = maps_list
                        cfg.pop("karelia_textures", None)
                        cfg.pop("karelia_scale", None)
                        save_config(cfg, config_path)
                    self._send_json(200, {"map": map_key, "textures": map_cfg["textures"], "scale": scale})
                except (ValueError, OSError, AttributeError) as err:
                    self._send_json(400, {"error": str(err)})
                return

            if path == "/api/config":
                try:
                    with CONFIG_IO_LOCK:
                        cfg_data = payload.get("config", payload)
                        if not isinstance(cfg_data, dict):
                            raise ValueError("Expected a config object")
                        tanks = cfg_data.get("tanks")
                        if isinstance(tanks, list):
                            seen_keys: set[str] = set()
                            for entry in tanks:
                                if isinstance(entry, dict) and entry.get("key") is not None:
                                    k = str(entry["key"])
                                    if k in seen_keys:
                                        raise ValueError(f"Duplicate tank key: {k}")
                                    seen_keys.add(k)
                        shadows = dict(DEFAULT_SHADOWS_CONFIG)
                        if isinstance(cfg_data.get("shadows"), dict):
                            shadows.update(cfg_data["shadows"])
                        cfg_data["shadows"] = shadows
                        cfg_data.pop("mark_badges", None)
                        saved = save_config(cfg_data, config_path)
                    self._send_json(200, {"config": saved, "available_models": list_installed_models(DEFAULT_REALESRGAN)})
                except Exception as err:
                    self._send_json(400, {"error": str(err)})
                return

            if path == "/api/actions/cancel":
                job_mgr.cancel()
                self._send_json(200, {"ok": True})
                return

            if path == "/api/shutdown":
                self._send_json(200, {"ok": True})
                threading.Thread(target=self.server.shutdown, daemon=True).start()
                return

            if path in ("/api/actions/map-install", "/api/actions/map-remove"):
                cfg = ensure_unified_config(config_path)
                map_key = str(payload.get("map", "")).strip()
                map_cfg = find_map_config(cfg, map_key)
                if map_cfg is None:
                    self._send_json(404, {"error": f"Unknown map: {map_key}"})
                    return
                install = path == "/api/actions/map-install"
                action_word = "Install" if install else "Remove"
                label = f"{action_word} {map_cfg['name']}"
                if install:
                    package = _map_package_summary(map_cfg, map_package_status(cfg["game_dir"], DEFAULT_OUT_DIR, map_cfg))
                    if not package["built"] or package["rebuild"]:
                        self._send_json(400, {"error": f"Build the current {map_cfg['name']} selection before installing"})
                        return

                def _run(_progress_cb, _cancel_event):
                    action = install_map_package if install else remove_map_package
                    result = action(cfg["game_dir"], DEFAULT_OUT_DIR, map_cfg)
                    if not result.get("ok", False):
                        raise RuntimeError(result.get("detail") or f"{label} failed")
                    with CONFIG_IO_LOCK:
                        fresh_cfg = ensure_unified_config(config_path)
                        maps_list = get_configured_maps(fresh_cfg)
                        for item in maps_list:
                            if item["key"] == map_key:
                                item["enabled"] = install
                        fresh_cfg["maps"] = maps_list
                        fresh_cfg.pop("karelia_textures", None)
                        fresh_cfg.pop("karelia_scale", None)
                        save_config(fresh_cfg, config_path)

                if not job_mgr.start(label, _run):
                    self._send_json(409, {"error": "Another job is already running"})
                    return
                self._send_json(202, {"ok": True, "started": label})
                return

            if path in ("/api/actions/apply-core", "/api/actions/build"):
                explicit_mark = payload.get("mark") if path == "/api/actions/build" else None

                def _load_runtime_cfg() -> Dict[str, Any]:
                    with CONFIG_IO_LOCK:
                        fresh_cfg = ensure_unified_config(config_path)
                    gdir = fresh_cfg["game_dir"]
                    compute_mode = str(fresh_cfg.get("compute_mode", "auto"))
                    use_npu = bool(fresh_cfg.get("use_npu", True))
                    return {
                        "cfg": fresh_cfg,
                        "game_dir": gdir,
                        "mods_dir": detect_client_paths(gdir).get("mods_dir", ""),
                        "am_model": fresh_cfg.get("am_model", "ultrasharp-4x"),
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
                    all_specs = resolve_albedo_tank_specs(rt["cfg"], rt["game_dir"], include_disabled=True)
                    if t_key not in all_specs:
                        raise ValueError(f"Unknown build target: {t_key}")
                    spec = all_specs[t_key]
                    tank_mark = bool(explicit_mark) if explicit_mark is not None else rt["tank_badge_map"].get(t_key, False)
                    t_out = build_texture_wotmod(
                        tank_key=t_key, game_dir=rt["game_dir"], out_dir=DEFAULT_OUT_DIR,
                        use_ai=True, mark_badges=tank_mark, rebuild_cache=False,
                        am_model=rt["am_model"], gpu_id=rt["gpu_id"],
                        tank_spec=spec, progress_cb=progress_cb, cancel_event=cancel_event,
                        e_cores_only=rt["e_cores_only"], use_npu=rt["use_npu"], compute_mode=rt["compute_mode"],
                        cpu_workers=cpu_workers,
                    )
                    if rt["mods_dir"] and os.path.isdir(rt["mods_dir"]):
                        _sync_wotmod(t_out, spec["wotmod"], DEFAULT_OUT_DIR, False, rt["mods_dir"])

                def _build_core(progress_cb, _cancel_event):
                    rt = _load_runtime_cfg()
                    res = build_unified_core_wotmod(rt["game_dir"], rt["cfg"], out_dir=DEFAULT_OUT_DIR, progress_cb=progress_cb)
                    if rt["mods_dir"] and os.path.isdir(rt["mods_dir"]):
                        _sync_wotmod(res["path"], CORE_WOTMOD, DEFAULT_OUT_DIR, False, rt["mods_dir"])

                def _build_camos(progress_cb, cancel_event, cpu_workers: int = 0):
                    rt = _load_runtime_cfg()
                    fresh_camo_paths = selected_camo_paths(rt["cfg"])
                    fresh_camo_specs = resolve_camo_specs(
                        rt["game_dir"], fresh_camo_paths, upscale_scale(rt["cfg"], "camo_scale", 4)
                    )
                    if not fresh_camo_specs:
                        raise ValueError("Select at least one camouflage texture first")
                    c_out = build_camos_wotmod(
                        game_dir=rt["game_dir"], out_dir=DEFAULT_OUT_DIR,
                        use_ai=True, rebuild_cache=False, am_model=rt["am_model"], gpu_id=rt["gpu_id"],
                        progress_cb=progress_cb, cancel_event=cancel_event,
                        e_cores_only=rt["e_cores_only"], use_npu=rt["use_npu"], compute_mode=rt["compute_mode"],
                        camo_specs=fresh_camo_specs, mark_badges=rt["camo_mark"],
                        cpu_workers=cpu_workers,
                    )
                    if rt["mods_dir"] and os.path.isdir(rt["mods_dir"]):
                        _sync_wotmod(c_out, CAMOS_WOTMOD, DEFAULT_OUT_DIR, False, rt["mods_dir"])

                def _build_map_target(m_key: str, progress_cb, cancel_event, cpu_workers: int = 0):
                    rt = _load_runtime_cfg()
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
                    build_map_selection(
                        rt["game_dir"], fresh_map_cfg, fresh_map_specs, fresh_map_scale, progress_cb, cancel_event,
                        output_path=_map_archive(fresh_map_cfg), mark_badges=fresh_map_mark,
                        compute_mode=rt["map_compute_mode"], e_cores_only=rt["e_cores_only"], model=rt["am_model"],
                        cpu_workers=cpu_workers,
                    )

            if path == "/api/actions/apply-core":
                apply_native_raw = payload.get("apply_native")
                with CONFIG_IO_LOCK:
                    cfg = ensure_unified_config(config_path)
                shadows_cfg = {**DEFAULT_SHADOWS_CONFIG, **(cfg.get("shadows") or {})}
                native_st = _inspect_native_shadow(cfg["game_dir"], shadows_cfg)
                plan = plan_sync(cfg["game_dir"], DEFAULT_OUT_DIR, cfg, native_status=native_st)
                if not plan["valid"]:
                    self._send_json(400, {"error": f"Invalid World of Tanks client directory: {cfg['game_dir']}"})
                    return

                if apply_native_raw is None:
                    do_native = bool(plan["native_apply"])
                elif bool(apply_native_raw):
                    if _any_native_enabled(shadows_cfg) and native_st.get("blocked_reason"):
                        self._send_json(400, {"error": native_st["blocked_reason"]})
                        return
                    do_native = bool(_any_native_enabled(shadows_cfg) and native_st.get("needs_apply", True))
                else:
                    do_native = False

                if plan["total_actions"] == 0 and not do_native:
                    self._send_json(200, {"ok": True, "already_synced": True, "message": "Everything is already up to date"})
                    return

                subjobs: List[Any] = []
                if plan["superseded_remove"] or plan["tanks_remove"] or plan["camos_remove"]:
                    def _run_cleanup(_pcb, _ce, snap_plan=plan):
                        rt = _load_runtime_cfg()
                        _remove_files(DEFAULT_OUT_DIR, snap_plan["superseded_remove"])
                        targets = sorted(
                            set(snap_plan["superseded_remove"])
                            | set(snap_plan["tanks_remove"])
                            | ({CAMOS_WOTMOD} if snap_plan["camos_remove"] else set())
                        )
                        if rt["mods_dir"]:
                            _remove_files(rt["mods_dir"], targets)
                    subjobs.append(("Cleanup", "cleanup", _run_cleanup, {"exclusive": True}))

                if do_native:
                    def _run_native(_pcb, _ce, explicit_native=(apply_native_raw is True)):
                        import shadow_patcher_gui as spg

                        rt = _load_runtime_cfg()
                        if spg.is_wot_running():
                            if explicit_native:
                                raise RuntimeError("World of Tanks is currently running. Close the game before applying native EXE/proxy patches.")
                            print("[WARN] World of Tanks is running — skipped Native EXE & Proxy patch; close the game and re-run Apply & Sync.")
                            return
                        if rt["mods_dir"]:
                            _remove_files(rt["mods_dir"], [CORE_WOTMOD])
                        sh = {**DEFAULT_SHADOWS_CONFIG, **(rt["cfg"].get("shadows") or {})}
                        settings = spg.ProxySettings(
                            use_wotmod=False,
                            use_water_mod=False,
                            use_visual_mod=False,
                            optimize_engine_config=False,
                            streaming_mode="stock",
                            frame_pacing=False,
                            universal_shadow_patch=bool(sh.get("exe_shadow_patch", False)),
                            extend_shadow_detail=bool(sh.get("extend_shadow_detail", False)),
                            volumetric_godrays=bool(sh.get("volumetric_godrays", False)),
                            asm_static_shadows=bool(sh.get("asm_static_shadows", False)),
                            universal_atlas=bool(sh.get("universal_atlas", False)),
                            atlas_scale=int(sh.get("atlas_scale", 3)),
                            max_frame_latency=int(sh.get("max_frame_latency", 1)),
                        )
                        for line in spg.apply_profile(Path(rt["game_dir"]), str(sh.get("profile", "universal")), settings):
                            print(f"[NATIVE] {line}")
                        repo_core = os.path.join(DEFAULT_OUT_DIR, CORE_WOTMOD)
                        if (
                            not plan["core_build"]
                            and not plan["core_sync"]
                            and rt["mods_dir"]
                            and os.path.isdir(rt["mods_dir"])
                            and os.path.abspath(DEFAULT_OUT_DIR) != os.path.abspath(rt["mods_dir"])
                            and os.path.isfile(repo_core)
                        ):
                            _atomic_copy(repo_core, os.path.join(rt["mods_dir"], CORE_WOTMOD))
                    subjobs.append(("Native EXE & Proxy", "native", _run_native, {"exclusive": True}))

                if plan["core_build"]:
                    subjobs.append(("Unified Core", "core", _build_core))
                elif plan["core_sync"]:
                    def _sync_core(_pcb, _ce):
                        rt = _load_runtime_cfg()
                        if rt["mods_dir"] and os.path.isdir(rt["mods_dir"]):
                            _atomic_copy(os.path.join(DEFAULT_OUT_DIR, CORE_WOTMOD), os.path.join(rt["mods_dir"], CORE_WOTMOD))
                    subjobs.append(("Sync Unified Core", "core", _sync_core))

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
                    subjobs.append((
                        t_label,
                        t_key,
                        lambda _pcb, _ce, w=spec["wotmod"]: _atomic_copy(
                            os.path.join(DEFAULT_OUT_DIR, w),
                            os.path.join(_load_runtime_cfg()["mods_dir"], w),
                        ),
                    ))

                if plan["camos_build"]:
                    subjobs.append(("4K Camouflages", "camos", lambda pcb, ce, cw=balanced_workers: _build_camos(pcb, ce, cpu_workers=cw)))
                elif plan["camos_sync"]:
                    def _sync_camos(_pcb, _ce):
                        rt = _load_runtime_cfg()
                        if rt["mods_dir"] and os.path.isdir(rt["mods_dir"]):
                            _atomic_copy(os.path.join(DEFAULT_OUT_DIR, CAMOS_WOTMOD), os.path.join(rt["mods_dir"], CAMOS_WOTMOD))
                    subjobs.append(("Sync 4K Camouflages", "camos", _sync_camos))

                map_by_key = {m["key"]: m for m in get_configured_maps(cfg)}
                for m_key in plan["maps_build"]:
                    m_name = map_by_key[m_key]["name"]
                    subjobs.append((f"{m_name} Albedo", f"map:{m_key}", lambda pcb, ce, k=m_key, cw=balanced_workers: _build_map_target(k, pcb, ce, cpu_workers=cw)))

                if plan["maps_deploy"] or plan["maps_build"]:
                    def _deploy_maps(_pcb, _ce):
                        rt = _load_runtime_cfg()
                        deploy_configured_maps(rt["game_dir"], DEFAULT_OUT_DIR, rt["cfg"])
                    subjobs.append(("Install Maps", "maps_deploy", _deploy_maps, {"depends_on": ["map:*"]}))

                def _noop(_pcb, _ce):
                    return None

                _noop._queueable = True  # type: ignore[attr-defined]
                _noop._subjobs = subjobs  # type: ignore[attr-defined]
                label = "Apply Core & Native" if apply_native_raw is True else "Apply & Sync"
                if not job_mgr.start(label, _noop):
                    self._send_json(409, {"error": "Another job is already running"})
                    return
                self._send_json(202, {"ok": True, "started": "apply-core", "subjobs": len(subjobs)})
                return

            if path == "/api/actions/build":
                target = str(payload.get("target", "all"))
                with CONFIG_IO_LOCK:
                    cfg = ensure_unified_config(config_path)
                    camo_paths = selected_camo_paths(cfg)
                    if target == "camos" and not camo_paths:
                        self._send_json(400, {"error": "Select at least one camouflage texture first"})
                        return
                    try:
                        should_build_camos = target == "camos" or (target == "all" and cfg.get("include_camos", True) and camo_paths)
                        camo_specs = resolve_camo_specs(cfg["game_dir"], camo_paths, upscale_scale(cfg, "camo_scale", 4)) if should_build_camos else []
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
                        cfg["maps"] = maps_list
                        cfg.pop("karelia_textures", None)
                        cfg.pop("karelia_scale", None)
                        save_config(cfg, config_path)

                def _run(progress_cb, cancel_event):
                    if target.startswith("map:"):
                        _build_map_target(target.removeprefix("map:"), progress_cb, cancel_event)
                        return
                    if target in ("all", "core"):
                        _build_core(progress_cb, cancel_event)
                    if target == "all":
                        rt = _load_runtime_cfg()
                        for t_key in resolve_albedo_tank_specs(rt["cfg"], rt["game_dir"]):
                            _build_single_tank(t_key, progress_cb, cancel_event)
                        if rt["cfg"].get("include_camos", True) and selected_camo_paths(rt["cfg"]):
                            _build_camos(progress_cb, cancel_event)
                    elif target == "camos":
                        _build_camos(progress_cb, cancel_event)
                    elif target != "core":
                        _build_single_tank(target, progress_cb, cancel_event)

                job_label = f"Build ({target})"
                _run._queueable = True  # type: ignore[attr-defined]
                if map_cfg and map_specs:
                    job_label = f"{map_cfg['name']} Albedo"
                    _run._job_target = target  # type: ignore[attr-defined]
                elif target == "camos":
                    job_label = "4K Camouflages"
                    _run._job_target = "camos"  # type: ignore[attr-defined]
                elif target == "core":
                    job_label = "Unified Core"
                    _run._job_target = "core"  # type: ignore[attr-defined]
                elif target == "all":
                    active_tanks = resolve_albedo_tank_specs(cfg, cfg["game_dir"])
                    balanced_workers = _balanced_cpu_workers(len(active_tanks) + (1 if camo_specs else 0))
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
                            "4K Camouflages",
                            "camos",
                            lambda pcb, ce, cw=balanced_workers: _build_camos(pcb, ce, cpu_workers=cw),
                        ))
                    _run._subjobs = subjobs  # type: ignore[attr-defined]
                else:
                    all_specs = resolve_albedo_tank_specs(cfg, cfg["game_dir"], include_disabled=True)
                    if target in all_specs:
                        job_label = all_specs[target].get("display_name") or target
                    _run._job_target = target  # type: ignore[attr-defined]

                if not job_mgr.start(job_label, _run):
                    self._send_json(409, {"error": f"{job_label} is already queued or another task is running"})
                    return
                self._send_json(202, {"ok": True, "started": f"build:{target}"})
                return

            if path == "/api/actions/verify":
                cfg = ensure_unified_config(config_path)

                def _run(progress_cb, _cancel_event):
                    return run_unified_verification(
                        repo_dir=REPO_ROOT, game_dir=cfg["game_dir"], config=cfg, progress_cb=progress_cb,
                    )

                if not job_mgr.start("Verify Unified", _run):
                    self._send_json(409, {"error": "Another job is already running"})
                    return
                self._send_json(202, {"ok": True, "started": "verify"})
                return

            if path == "/api/actions/stock":
                cfg = ensure_unified_config(config_path)

                def _run(_progress_cb, _cancel_event):
                    return restore_stock(cfg["game_dir"], cfg, out_dir=DEFAULT_OUT_DIR)

                if not job_mgr.start("Restore Stock", _run):
                    self._send_json(409, {"error": "Another job is already running"})
                    return
                self._send_json(202, {"ok": True, "started": "stock"})
                return

            self._send_json(404, {"error": "Not found"})

    return UnifiedWebGUIHandler


class _LocalHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = os.name != "nt"


def start_server(port: int = 8742, config_path: str = DEFAULT_CONFIG_PATH) -> tuple[ThreadingHTTPServer, int]:
    """Bind ThreadingHTTPServer strictly to 127.0.0.1, auto-incrementing up to +20 if busy."""
    job_mgr = JobManager()
    handler_cls = make_handler(config_path, job_mgr)
    last_err: Optional[OSError] = None
    for candidate in range(port, port + 21):
        try:
            server = _LocalHTTPServer(("127.0.0.1", candidate), handler_cls)
            return server, candidate
        except OSError as err:
            last_err = err
    raise RuntimeError(f"Could not bind to 127.0.0.1:{port}..{port + 20}: {last_err}")


def main() -> None:
    parser = argparse.ArgumentParser(description="WOT G.I.M Web GUI")
    parser.add_argument("--port", type=int, default=8742, help="Port on 127.0.0.1 (default: 8742)")
    parser.add_argument("--open", dest="open_browser", action="store_true", help="Open browser automatically")
    parser.add_argument("--no-open", dest="open_browser", action="store_false", help="Do not open browser automatically")
    parser.set_defaults(open_browser=False)
    parser.add_argument("--config", default=DEFAULT_CONFIG_PATH, help="Path to config.json")
    args = parser.parse_args()

    server, bound_port = start_server(port=args.port, config_path=args.config)
    url = f"http://127.0.0.1:{bound_port}/"
    print(f"[GUI] WOT G.I.M Web GUI running at {url}")
    if args.open_browser:
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[GUI] Shutting down...")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
