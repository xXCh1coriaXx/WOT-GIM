#!/usr/bin/env python3
"""
web_gui.py - Localhost Web GUI server for World of Tanks 4K Texture Manager.

Serves scripts/gui_static/ and exposes REST + SSE endpoints on 127.0.0.1.
"""

import io
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import json
import queue
import argparse
import threading
import webbrowser
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import parse_qs, urlparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from PIL import Image

from wot_common import CAMOS_WOTMOD, STREAMING_WOTMOD
from wot_discovery import (
    DEFAULT_CONFIG_PATH,
    detect_client_paths,
    list_installed_models,
    load_config,
    resolve_tank_textures,
    save_config,
    scan_vehicle_catalog,
)
from build_mod import (
    BuildCancelled,
    DEFAULT_CACHE_DIR,
    DEFAULT_OUT_DIR,
    DEFAULT_REALESRGAN,
    _sync_wotmod,
    build_camos_wotmod,
    build_streaming_wotmod,
    build_texture_wotmod,
    patch_sync,
    resolve_active_tank_specs,
)
from verify_mod import get_health_status, run_full_verification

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
    """Thread-safe stdout/stderr interceptor that forwards lines to SSE subscribers."""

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


def _find_cached_png(base_name: str, tw: int, th: int, tex_type: str, config: Dict[str, Any]) -> Optional[str]:
    """Checks model-keyed cache name first, then legacy {base}_{w}x{h}.png fallback."""
    if tex_type == "ANM":
        model_token = config.get("anm_model", "4x-Normal-RG0-DXT5nm")
        allow_legacy = model_token == "4x-Normal-RG0-DXT5nm"
    else:
        model_token = config.get("am_model", "ultrasharp-4x")
        allow_legacy = model_token == "ultrasharp-4x"

    model_file = f"{base_name}_{model_token}_{tw}x{th}.png"
    if os.path.isfile(os.path.join(DEFAULT_CACHE_DIR, model_file)):
        return model_file
    if allow_legacy:
        legacy_file = f"{base_name}_{tw}x{th}.png"
        if os.path.isfile(os.path.join(DEFAULT_CACHE_DIR, legacy_file)):
            return legacy_file
    return None


def make_handler(config_path: str, job_mgr: JobManager):
    class WebGUIHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            pass  # Keep console clean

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
            self.end_headers()
            self.wfile.write(data)

        def _read_json_body(self) -> Dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0") or "0")
            if length <= 0:
                return {}
            raw = self.rfile.read(length)
            return json.loads(raw.decode("utf-8"))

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
            mime = MIME_TYPES.get(ext, "application/octet-stream")
            with open(full, "rb") as f:
                self._send_bytes(200, mime, f.read())

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)

            if path == "/api/status":
                cfg = load_config(config_path)
                status = get_health_status(cfg["game_dir"], DEFAULT_OUT_DIR, cfg)
                status["job_running"] = job_mgr.is_running()
                self._send_json(200, status)
                return

            if path == "/api/config":
                cfg = load_config(config_path)
                self._send_json(
                    200,
                    {
                        "config": cfg,
                        "available_models": list_installed_models(DEFAULT_REALESRGAN),
                    },
                )
                return

            if path == "/api/catalog":
                cfg = load_config(config_path)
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
                    if q_str:
                        hay = f"{v.get('display_name', '')} {v.get('vehicle_dir', '')}".lower()
                        if q_str not in hay:
                            continue
                    filtered.append(v)
                self._send_json(200, {"vehicles": filtered, "total": len(filtered)})
                return

            if path == "/api/tank-textures":
                cfg = load_config(config_path)
                nation = (qs.get("nation", [""])[0] or "").strip()
                vehicle_dir = (qs.get("vehicle_dir", [""])[0] or "").strip()
                include_chassis = (qs.get("include_chassis", ["0"])[0] or "0") in ("1", "true", "True")
                if not nation or not vehicle_dir:
                    self._send_json(400, {"error": "nation and vehicle_dir are required"})
                    return
                skin_chassis: List[str] = []
                for t in cfg.get("tanks", []):
                    if t.get("nation") == nation and t.get("vehicle_dir") == vehicle_dir:
                        skin_chassis = list(t.get("include_skins_chassis", []))
                        break
                raw_tex = resolve_tank_textures(
                    cfg["game_dir"],
                    nation,
                    vehicle_dir,
                    include_chassis=include_chassis,
                    include_skins_chassis=skin_chassis,
                )
                items = []
                for rel_base, pkg_name, vw, vh, tw, th, fourcc, tex_type in raw_tex:
                    base_name = Path(rel_base).name
                    cached_file = _find_cached_png(base_name, tw, th, tex_type, cfg)
                    items.append(
                        {
                            "rel_base": rel_base,
                            "name": base_name,
                            "pkg": pkg_name,
                            "vw": vw,
                            "vh": vh,
                            "tw": tw,
                            "th": th,
                            "fourcc": fourcc,
                            "tex_type": tex_type,
                            "cached": cached_file is not None,
                            "cache_file": cached_file,
                            "preview_file": cached_file,
                        }
                    )
                self._send_json(200, {"textures": items})
                return

            if path == "/api/preview":
                fname = (qs.get("file", [""])[0] or "").strip()
                if (
                    not fname
                    or "/" in fname
                    or "\\" in fname
                    or ".." in fname
                    or not fname.lower().endswith(".png")
                ):
                    self._send_json(400, {"error": "Invalid preview filename"})
                    return
                full = os.path.abspath(os.path.join(DEFAULT_CACHE_DIR, fname))
                if not full.startswith(os.path.abspath(DEFAULT_CACHE_DIR) + os.sep):
                    self._send_json(400, {"error": "Invalid preview path"})
                    return
                if not os.path.isfile(full):
                    self._send_json(404, {"error": "Preview file not found"})
                    return
                try:
                    with Image.open(full) as im:
                        thumb = im.copy()
                        thumb.thumbnail((512, 512), Image.Resampling.LANCZOS)
                        buf = io.BytesIO()
                        thumb.save(buf, format="PNG")
                    self._send_bytes(200, "image/png", buf.getvalue())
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
            parsed = urlparse(self.path)
            path = parsed.path

            if path == "/api/config":
                try:
                    payload = self._read_json_body()
                    cfg_data = payload.get("config", payload)
                    saved = save_config(cfg_data, config_path)
                    self._send_json(
                        200,
                        {
                            "config": saved,
                            "available_models": list_installed_models(DEFAULT_REALESRGAN),
                        },
                    )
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

            if path == "/api/actions/patch-sync":
                cfg = load_config(config_path)

                def _run(progress_cb, cancel_event):
                    return patch_sync(
                        game_dir=cfg["game_dir"],
                        config=cfg,
                        out_dir=DEFAULT_OUT_DIR,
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
                cfg = load_config(config_path)

                def _run(progress_cb, cancel_event):
                    game_dir = cfg["game_dir"]
                    client_info = detect_client_paths(game_dir)
                    mods_dir = client_info.get("mods_dir", "")
                    active_specs = resolve_active_tank_specs(cfg, game_dir, include_disabled=False)
                    all_specs = resolve_active_tank_specs(cfg, game_dir, include_disabled=True)
                    profile = cfg.get("profile", "enthusiast")
                    am_model = cfg.get("am_model", "ultrasharp-4x")
                    anm_model = cfg.get("anm_model", "4x-Normal-RG0-DXT5nm")
                    gpu_id = int(cfg.get("gpu_id", 0))
                    include_camos = bool(cfg.get("include_camos", True))

                    if target in ("all", "streaming"):
                        s_out = os.path.join(DEFAULT_OUT_DIR, STREAMING_WOTMOD)
                        build_streaming_wotmod(
                            game_dir=game_dir,
                            out_path=s_out,
                            profile=profile,
                            mods_dir=mods_dir,
                            tank_specs=active_specs,
                            progress_cb=progress_cb,
                            cancel_event=cancel_event,
                        )
                        if mods_dir and os.path.isdir(mods_dir):
                            _sync_wotmod(s_out, STREAMING_WOTMOD, DEFAULT_OUT_DIR, False, mods_dir)

                    if target == "all":
                        for t_key, spec in active_specs.items():
                            t_out = build_texture_wotmod(
                                tank_key=t_key,
                                game_dir=game_dir,
                                out_dir=DEFAULT_OUT_DIR,
                                use_ai=True,
                                mark_badges=mark,
                                rebuild_cache=False,
                                am_model=am_model,
                                anm_model=anm_model,
                                gpu_id=gpu_id,
                                tank_spec=spec,
                                progress_cb=progress_cb,
                                cancel_event=cancel_event,
                            )
                            if mods_dir and os.path.isdir(mods_dir):
                                _sync_wotmod(t_out, spec["wotmod"], DEFAULT_OUT_DIR, False, mods_dir)
                        if include_camos:
                            c_out = build_camos_wotmod(
                                game_dir=game_dir,
                                out_dir=DEFAULT_OUT_DIR,
                                use_ai=True,
                                rebuild_cache=False,
                                am_model=am_model,
                                gpu_id=gpu_id,
                                progress_cb=progress_cb,
                                cancel_event=cancel_event,
                            )
                            if mods_dir and os.path.isdir(mods_dir):
                                _sync_wotmod(c_out, CAMOS_WOTMOD, DEFAULT_OUT_DIR, False, mods_dir)
                    elif target == "camos":
                        c_out = build_camos_wotmod(
                            game_dir=game_dir,
                            out_dir=DEFAULT_OUT_DIR,
                            use_ai=True,
                            rebuild_cache=False,
                            am_model=am_model,
                            gpu_id=gpu_id,
                            progress_cb=progress_cb,
                            cancel_event=cancel_event,
                        )
                        if mods_dir and os.path.isdir(mods_dir):
                            _sync_wotmod(c_out, CAMOS_WOTMOD, DEFAULT_OUT_DIR, False, mods_dir)
                    elif target != "streaming":
                        if target not in all_specs:
                            raise ValueError(f"Unknown build target: {target}")
                        spec = all_specs[target]
                        t_out = build_texture_wotmod(
                            tank_key=target,
                            game_dir=game_dir,
                            out_dir=DEFAULT_OUT_DIR,
                            use_ai=True,
                            mark_badges=mark,
                            rebuild_cache=False,
                            am_model=am_model,
                            anm_model=anm_model,
                            gpu_id=gpu_id,
                            tank_spec=spec,
                            progress_cb=progress_cb,
                            cancel_event=cancel_event,
                        )
                        if mods_dir and os.path.isdir(mods_dir):
                            _sync_wotmod(t_out, spec["wotmod"], DEFAULT_OUT_DIR, False, mods_dir)

                if not job_mgr.start(f"Build ({target})", _run):
                    self._send_json(409, {"error": "Another job is already running"})
                    return
                self._send_json(202, {"ok": True, "started": f"build:{target}"})
                return

            if path == "/api/actions/verify":
                cfg = load_config(config_path)

                def _run(progress_cb, _cancel_event):
                    return run_full_verification(
                        repo_dir=DEFAULT_OUT_DIR,
                        game_dir=cfg["game_dir"],
                        config=cfg,
                        profile=cfg.get("profile", "enthusiast"),
                        check_marks_flag=bool(cfg.get("mark_badges", False)),
                        progress_cb=progress_cb,
                    )

                if not job_mgr.start("Verify All", _run):
                    self._send_json(409, {"error": "Another job is already running"})
                    return
                self._send_json(202, {"ok": True, "started": "verify"})
                return

            self._send_json(404, {"error": "Not found"})

    return WebGUIHandler


def start_server(port: int = 8742, config_path: str = DEFAULT_CONFIG_PATH) -> tuple[ThreadingHTTPServer, int]:
    """Binds ThreadingHTTPServer strictly to 127.0.0.1, auto-incrementing up to +20 if busy."""
    job_mgr = JobManager()
    handler_cls = make_handler(config_path, job_mgr)
    last_err: Optional[OSError] = None
    for candidate in range(port, port + 21):
        try:
            server = ThreadingHTTPServer(("127.0.0.1", candidate), handler_cls)
            return server, candidate
        except OSError as err:
            last_err = err
            continue
    raise RuntimeError(f"Could not bind to 127.0.0.1:{port}..{port + 20}: {last_err}")


def main() -> None:
    parser = argparse.ArgumentParser(description="WoT 4K Texture Manager Web GUI")
    parser.add_argument("--port", type=int, default=8742, help="Port to bind on 127.0.0.1 (default: 8742)")
    parser.add_argument("--open", dest="open_browser", action="store_true", help="Open browser automatically")
    parser.add_argument("--no-open", dest="open_browser", action="store_false", help="Do not open browser automatically")
    parser.set_defaults(open_browser=False)
    parser.add_argument("--config", default=DEFAULT_CONFIG_PATH, help=f"Path to config.json (default: {DEFAULT_CONFIG_PATH})")
    args = parser.parse_args()

    server, bound_port = start_server(port=args.port, config_path=args.config)
    url = f"http://127.0.0.1:{bound_port}/"
    print(f"[GUI] WoT 4K Texture Manager running at {url}")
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
