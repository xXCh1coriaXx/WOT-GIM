#!/usr/bin/env python3
"""
web_gui.py - Unified Localhost Web GUI server for WoT Unified V1.

Serves unified/gui_static/ and exposes REST + SSE endpoints on 127.0.0.1.
"""

import argparse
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

from wot_common import CAMOS_WOTMOD, camo_archive_paths  # noqa: E402
from wot_discovery import (  # noqa: E402
    DEFAULT_CONFIG_PATH,
    CAMO_ENCODINGS,
    _mounted_hd_vehicle_pkgs,
    detect_client_paths,
    list_installed_models,
    is_camo_entry,
    resolve_camo_specs,
    resolve_tank_textures,
    save_config,
    scan_vehicle_catalog,
    scan_camo_catalog,
    selected_camo_paths,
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
    resolve_active_tank_specs,
)
from unified_core import (  # noqa: E402
    CORE_WOTMOD,
    DEFAULT_SHADOWS_CONFIG,
    apply_unified,
    build_unified_core_wotmod,
    ensure_unified_config,
    restore_stock,
)
from verify_unified import get_unified_status, run_unified_verification  # noqa: E402

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "gui_static")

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

    def write(self, data: str) -> int:
        if self._orig:
            try:
                self._orig.write(data)
            except Exception:
                pass
        self._buf += data
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            stripped = line.rstrip("\r")
            if stripped:
                self._emit("log", {"line": stripped})
        return len(data)

    def flush(self) -> None:
        if self._buf.strip():
            self._emit("log", {"line": self._buf.strip()})
            self._buf = ""
        if self._orig:
            try:
                self._orig.flush()
            except Exception:
                pass


class JobManager:
    """Manages a single background job at a time and broadcasts SSE events."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._running = False
        self._cancel_event = threading.Event()
        self._subscribers: List[queue.Queue] = []
        self._sub_lock = threading.Lock()

    def is_running(self) -> bool:
        with self._lock:
            return self._running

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
        self.emit("log", {"line": "[CANCEL] Cancellation requested...", "level": "warn"})
        return True

    def start(self, label: str, fn: Callable[[Callable[[Dict[str, Any]], None], threading.Event], Any]) -> bool:
        with self._lock:
            if self._running:
                return False
            self._running = True
            self._cancel_event.clear()

        def _progress_cb(ev: Dict[str, Any]) -> None:
            cur = int(ev.get("current", 0))
            tot = int(ev.get("total", 0))
            pct = int(round((cur / tot) * 100)) if tot > 0 else 0
            self.emit(
                "progress",
                {
                    "current": cur,
                    "total": tot,
                    "percent": pct,
                    "stage": ev.get("phase", label),
                    "label": ev.get("message", label),
                },
            )

        def _runner() -> None:
            orig_out, orig_err = sys.stdout, sys.stderr
            stream = _SSELogStream(self.emit, orig_out)
            sys.stdout = stream  # type: ignore[assignment]
            sys.stderr = stream  # type: ignore[assignment]
            try:
                self.emit("log", {"line": f"[JOB] Starting: {label}"})
                result = fn(_progress_cb, self._cancel_event)
                stream.flush()
                if isinstance(result, dict) and "checks" in result:
                    self.emit("verify_result", result)
                    self.emit(
                        "done",
                        {
                            "ok": bool(result.get("ok", False)),
                            "message": "Verification passed" if result.get("ok") else "Verification found issues",
                            "checks": result["checks"],
                        },
                    )
                else:
                    self.emit("done", {"ok": True, "message": f"{label} completed"})
            except BuildCancelled:
                stream.flush()
                self.emit("log", {"line": f"[CANCELLED] {label} was cancelled.", "level": "warn"})
                self.emit("done", {"ok": False, "message": f"{label} cancelled"})
            except Exception as err:
                stream.flush()
                self.emit("log", {"line": f"[ERROR] {err}", "level": "err"})
                self.emit("done", {"ok": False, "message": f"{label} failed: {err}"})
            finally:
                sys.stdout = orig_out
                sys.stderr = orig_err
                with self._lock:
                    self._running = False

        threading.Thread(target=_runner, daemon=True).start()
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


def make_handler(config_path: str, job_mgr: JobManager):
    class UnifiedWebGUIHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            pass

        def _send_json(self, code: int, data: Any) -> None:
            body = json.dumps(data).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _send_bytes(self, code: int, content_type: str, data: bytes) -> None:
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            if content_type == "image/png":
                self.send_header("Cache-Control", "no-store")
            self.end_headers()
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass

        def _read_json_body(self) -> Dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0") or "0")
            if length <= 0:
                return {}
            return json.loads(self.rfile.read(length).decode("utf-8"))

        def _send_texture_image(self, image: Image.Image, thumbnail: bool = False) -> None:
            buf = io.BytesIO()
            if thumbnail:
                image.thumbnail((112, 112), Image.Resampling.LANCZOS)
            preview = image if image.mode == "RGB" else image.convert("RGB")
            preview.save(buf, format="PNG", compress_level=1)
            self._send_bytes(200, "image/png", buf.getvalue())

        def _serve_static(self, rel_path: str) -> None:
            clean = rel_path.lstrip("/")
            if clean.startswith("static/"):
                clean = clean[len("static/") :]
            if not clean:
                clean = "index.html"
            if ".." in clean or "\\" in clean:
                self._send_json(400, {"error": "Invalid static path"})
                return
            full = os.path.abspath(os.path.join(STATIC_DIR, clean))
            if not full.startswith(os.path.abspath(STATIC_DIR)) or not os.path.isfile(full):
                self._send_json(404, {"error": "Not found"})
                return
            ext = Path(full).suffix.lower()
            with open(full, "rb") as f:
                self._send_bytes(200, MIME_TYPES.get(ext, "application/octet-stream"), f.read())

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)

            if path == "/api/status":
                cfg = ensure_unified_config(config_path)
                status = get_unified_status(cfg["game_dir"], DEFAULT_OUT_DIR, cfg)
                status["job_running"] = job_mgr.is_running()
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
                for rel_base, pkg_name, vw, vh, tw, th, fourcc, tex_type in raw_tex:
                    base_name = Path(rel_base).name
                    setting, default = ("anm_model", "4x-Normal-RG0-DXT5nm") if tex_type == "ANM" else ("am_model", "ultrasharp-4x")
                    model = cfg.get(setting, default)
                    cached_file = _find_cached_png(base_name, tw, th, model, model == default)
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
                    cache_name = f"{item.cache_key}_{model}_{item.target_width}x{item.target_height}.png"
                    items.append({
                        "entry": item.entry, "name": item.name, "pkg": os.path.basename(item.package),
                        "aliases": item.aliases, "nation": item.nation,
                        "vw": item.width, "vh": item.height, "tw": item.target_width, "th": item.target_height,
                        "fourcc": item.encoding, "supported": item.encoding in CAMO_ENCODINGS,
                        "built": all(entry in built for entry in item.output_entries),
                        "cache_file": cache_name if cache_name in cached_names else None,
                        "selected": item.entry in selected,
                    })
                self._send_json(200, {"textures": items, "missing": sorted(selected - catalog.keys())})
                return

            if path == "/api/texture-image":
                cfg = ensure_unified_config(config_path)
                entry = qs.get("entry", [""])[0]
                variant = qs.get("variant", [""])[0]
                parts = entry.split("/")
                is_camo = is_camo_entry(entry)
                is_tank = (len(parts) >= 4 and parts[0] == "vehicles"
                           and not any(part in ("", ".", "..") for part in parts)
                           and "\\" not in entry and "\0" not in entry
                           and entry.endswith(("_AM_hd.dds", "_ANM_hd.dds")))
                if variant not in ("vanilla", "built") or not (is_camo or is_tank):
                    self._send_json(400, {"error": "Invalid texture selection"})
                    return

                if is_camo:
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
                    with zipfile.ZipFile(archive) as zf, zf.open(entry) as dds, Image.open(dds) as image:
                        self._send_texture_image(image, thumbnail=qs.get("thumb") == ["1"])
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
                        with zipfile.ZipFile(archive) as zf:
                            self._send_bytes(200, "image/png", zf.read(entry))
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
                    with Image.open(full) as im:
                        self._send_texture_image(im, thumbnail=qs.get("full") != ["1"])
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
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                    pass
                finally:
                    job_mgr.unsubscribe(q)
                return

            if path == "/" or path in ("/index.html", "/styles.css", "/app.js") or path.startswith("/static/"):
                self._serve_static(path)
                return

            self._send_json(404, {"error": "Not found"})

        def do_POST(self) -> None:
            path = urlparse(self.path).path

            if path == "/api/camo-selection":
                try:
                    paths = self._read_json_body().get("camo_textures")
                    if not isinstance(paths, list) or not all(isinstance(entry, str) for entry in paths):
                        raise ValueError("A list of camouflage texture paths is required")
                    cfg = ensure_unified_config(config_path)
                    catalog = scan_camo_catalog(cfg["game_dir"])
                    selectable = {entry for entry, camo in catalog.items() if camo.encoding in CAMO_ENCODINGS}
                    if set(paths) - (selectable | selected_camo_paths(cfg)):
                        raise ValueError("The selection contains unavailable or unsupported camouflage textures")
                    cfg["camo_textures"] = sorted(set(paths))
                    save_config(cfg, config_path)
                    self._send_json(200, {"camo_textures": cfg["camo_textures"]})
                except (ValueError, OSError, AttributeError) as err:
                    self._send_json(400, {"error": str(err)})
                return

            if path == "/api/config":
                try:
                    payload = self._read_json_body()
                    cfg_data = payload.get("config", payload)
                    shadows = dict(DEFAULT_SHADOWS_CONFIG)
                    if isinstance(cfg_data.get("shadows"), dict):
                        shadows.update(cfg_data["shadows"])
                    cfg_data["shadows"] = shadows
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

            if path == "/api/actions/apply-core":
                try:
                    body = self._read_json_body()
                except Exception as err:
                    self._send_json(400, {"error": str(err)})
                    return
                apply_native = bool(body.get("apply_native", False))
                cfg = ensure_unified_config(config_path)

                def _run(progress_cb, cancel_event):
                    return apply_unified(
                        game_dir=cfg["game_dir"],
                        config=cfg,
                        out_dir=DEFAULT_OUT_DIR,
                        build_missing_textures=True,
                        apply_native=apply_native,
                        progress_cb=progress_cb,
                        cancel_event=cancel_event,
                    )

                if not job_mgr.start("Apply Unified Core", _run):
                    self._send_json(409, {"error": "Another job is already running"})
                    return
                self._send_json(202, {"ok": True, "started": "apply-core"})
                return

            if path == "/api/actions/patch-sync":
                cfg = ensure_unified_config(config_path)

                def _run(progress_cb, cancel_event):
                    return apply_unified(
                        game_dir=cfg["game_dir"],
                        config=cfg,
                        out_dir=DEFAULT_OUT_DIR,
                        build_missing_textures=True,
                        apply_native=False,
                        progress_cb=progress_cb,
                        cancel_event=cancel_event,
                    )

                if not job_mgr.start("Patch Sync", _run):
                    self._send_json(409, {"error": "Another job is already running"})
                    return
                self._send_json(202, {"ok": True, "started": "patch-sync"})
                return

            if path == "/api/actions/build":
                try:
                    body = self._read_json_body()
                except Exception as err:
                    self._send_json(400, {"error": str(err)})
                    return
                target = str(body.get("target", "all"))
                mark = bool(body.get("mark", False))
                cfg = ensure_unified_config(config_path)
                camo_paths = selected_camo_paths(cfg)
                if target == "camos" and not camo_paths:
                    self._send_json(400, {"error": "Select at least one camouflage texture first"})
                    return
                try:
                    should_build_camos = target == "camos" or (target == "all" and cfg.get("include_camos", True) and camo_paths)
                    camo_specs = resolve_camo_specs(cfg["game_dir"], camo_paths) if should_build_camos else []
                except ValueError as err:
                    self._send_json(400, {"error": str(err)})
                    return

                def _run(progress_cb, cancel_event):
                    game_dir = cfg["game_dir"]
                    mods_dir = detect_client_paths(game_dir).get("mods_dir", "")
                    active_specs = resolve_active_tank_specs(cfg, game_dir, include_disabled=False)
                    all_specs = resolve_active_tank_specs(cfg, game_dir, include_disabled=True)
                    am_model = cfg.get("am_model", "ultrasharp-4x")
                    anm_model = cfg.get("anm_model", "4x-Normal-RG0-DXT5nm")
                    gpu_id = int(cfg.get("gpu_id", 0))
                    e_cores_only = bool(cfg.get("e_cores_only", True))
                    use_npu = bool(cfg.get("use_npu", True))
                    compute_mode = str(cfg.get("compute_mode", "gpu+npu"))

                    if target in ("all", "core"):
                        res = build_unified_core_wotmod(game_dir, cfg, out_dir=DEFAULT_OUT_DIR, progress_cb=progress_cb)
                        if mods_dir and os.path.isdir(mods_dir):
                            _sync_wotmod(res["path"], CORE_WOTMOD, DEFAULT_OUT_DIR, False, mods_dir)

                    if target == "all":
                        for t_key, spec in active_specs.items():
                            t_out = build_texture_wotmod(
                                tank_key=t_key, game_dir=game_dir, out_dir=DEFAULT_OUT_DIR,
                                use_ai=True, mark_badges=mark, rebuild_cache=False,
                                am_model=am_model, anm_model=anm_model, gpu_id=gpu_id,
                                tank_spec=spec, progress_cb=progress_cb, cancel_event=cancel_event,
                                e_cores_only=e_cores_only, use_npu=use_npu, compute_mode=compute_mode,
                            )
                            if mods_dir and os.path.isdir(mods_dir):
                                _sync_wotmod(t_out, spec["wotmod"], DEFAULT_OUT_DIR, False, mods_dir)
                    elif target not in ("core", "camos"):
                        if target not in all_specs:
                            raise ValueError(f"Unknown build target: {target}")
                        spec = all_specs[target]
                        t_out = build_texture_wotmod(
                            tank_key=target, game_dir=game_dir, out_dir=DEFAULT_OUT_DIR,
                            use_ai=True, mark_badges=mark, rebuild_cache=False,
                            am_model=am_model, anm_model=anm_model, gpu_id=gpu_id,
                            tank_spec=spec, progress_cb=progress_cb, cancel_event=cancel_event,
                            e_cores_only=e_cores_only, use_npu=use_npu, compute_mode=compute_mode,
                        )
                        if mods_dir and os.path.isdir(mods_dir):
                            _sync_wotmod(t_out, spec["wotmod"], DEFAULT_OUT_DIR, False, mods_dir)

                    if camo_specs:
                        c_out = build_camos_wotmod(
                            game_dir=game_dir, out_dir=DEFAULT_OUT_DIR,
                            use_ai=True, rebuild_cache=False, am_model=am_model, gpu_id=gpu_id,
                            progress_cb=progress_cb, cancel_event=cancel_event,
                            e_cores_only=e_cores_only, use_npu=use_npu, compute_mode=compute_mode,
                            camo_specs=camo_specs,
                        )
                        if mods_dir and os.path.isdir(mods_dir):
                            _sync_wotmod(c_out, CAMOS_WOTMOD, DEFAULT_OUT_DIR, False, mods_dir)

                if not job_mgr.start(f"Build ({target})", _run):
                    self._send_json(409, {"error": "Another job is already running"})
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
                    return restore_stock(cfg["game_dir"], cfg)

                if not job_mgr.start("Restore Stock", _run):
                    self._send_json(409, {"error": "Another job is already running"})
                    return
                self._send_json(202, {"ok": True, "started": "stock"})
                return

            self._send_json(404, {"error": "Not found"})

    return UnifiedWebGUIHandler


def start_server(port: int = 8742, config_path: str = DEFAULT_CONFIG_PATH) -> tuple[ThreadingHTTPServer, int]:
    """Bind ThreadingHTTPServer strictly to 127.0.0.1, auto-incrementing up to +20 if busy."""
    job_mgr = JobManager()
    handler_cls = make_handler(config_path, job_mgr)
    last_err: Optional[OSError] = None
    for candidate in range(port, port + 21):
        try:
            server = ThreadingHTTPServer(("127.0.0.1", candidate), handler_cls)
            return server, candidate
        except OSError as err:
            last_err = err
    raise RuntimeError(f"Could not bind to 127.0.0.1:{port}..{port + 20}: {last_err}")


def main() -> None:
    parser = argparse.ArgumentParser(description="WoT Unified V1 Web GUI")
    parser.add_argument("--port", type=int, default=8742, help="Port on 127.0.0.1 (default: 8742)")
    parser.add_argument("--open", dest="open_browser", action="store_true", help="Open browser automatically")
    parser.add_argument("--no-open", dest="open_browser", action="store_false", help="Do not open browser automatically")
    parser.set_defaults(open_browser=False)
    parser.add_argument("--config", default=DEFAULT_CONFIG_PATH, help="Path to config.json")
    args = parser.parse_args()

    server, bound_port = start_server(port=args.port, config_path=args.config)
    url = f"http://127.0.0.1:{bound_port}/"
    print(f"[GUI] WoT Unified V1 Web GUI running at {url}")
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
