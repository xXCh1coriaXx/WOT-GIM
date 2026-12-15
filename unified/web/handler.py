"""HTTP request handler factory for WOT G.I.M. web GUI."""

import json
import os
import queue
import secrets
import threading
import traceback
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import parse_qs, urlparse

from textures.scripts import app_paths
from textures.scripts.wot_discovery import (
    CONFIG_IO_LOCK as CONFIG_IO_LOCK,
)
from unified.web.desktop_shell import (
    DESKTOP_ACTIVATE_PATH,
    STATIC_DIR,
    _runtime_paths,
    _spawn_replacement_gui,
    _tk_browse_folder,
    _wg,
)
from unified.web.hot_reload import _ReloadBusy
from unified.web.http_utils import (
    MIME_TYPES,
    _COMPRESS_MIN_BYTES,
    _COMPRESSIBLE_MIME_TYPES,
    _compress_bytes,
    _get_cached_static_asset,
    _negotiate_encoding,
)
from unified.web.router import dispatch
from unified.web.jobs import JobManager
from unified.web import routes as _registered_routes  # noqa: F401
from unified.web.textures_api import (
    _encode_texture_png,
)


def _is_allowed_open_folder(config_path: str, real_target: Path) -> bool:
    """Restrict /api/open-folder to WOT G.I.M storage/app/replay/capture folders and configured game_dir."""
    roots: list[str] = [app_paths.APP_ROOT, app_paths.DATA_ROOT]
    try:
        from unified.replay_lab.store import replay_lab_dir  # noqa: PLC0415

        roots.append(str(replay_lab_dir()))
    except Exception:
        pass
    try:
        from unified.unified_core import ensure_unified_config  # noqa: PLC0415
        from unified.web.capture_api import capture_folder  # noqa: PLC0415

        cfg = ensure_unified_config(config_path) if config_path and os.path.isfile(config_path) else {}
        if cfg.get("game_dir"):
            roots.append(str(cfg["game_dir"]))
        paths = _runtime_paths(cfg)
        for key in ("storage_root", "cache_dir", "out_dir", "ov_cache_dir", "attachment_cache_dir"):
            if paths.get(key):
                roots.append(str(paths[key]))
        roots.append(str(capture_folder(cfg)))
    except Exception:
        pass
    for raw in roots:
        if not raw:
            continue
        try:
            root = Path(os.path.realpath(os.path.abspath(raw)))
            if real_target == root or real_target.is_relative_to(root):
                return True
        except OSError:
            continue
    return False

def make_handler(config_path: str, job_mgr: JobManager):
    session_token = secrets.token_urlsafe(32)
    full_preview_slots = threading.BoundedSemaphore(2)
    class UnifiedWebGUIHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        config_file_path = config_path
        texture_preview_slots = full_preview_slots

        def log_message(self, format: str, *args: Any) -> None:
            pass

        def handle(self) -> None:
            try:
                super().handle()
            except ConnectionError:
                self.close_connection = True

        def parse_request(self) -> bool:
            # A kept-alive connection outlives an in-place reload; hand its next request to the new code.
            ok = super().parse_request()
            current = self.server.RequestHandlerClass
            if ok and type(self) is not current:
                self.__class__ = current
            return ok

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
            image: Any,
            thumbnail: bool = False,
            cache_control: Optional[str] = None,
            palette: tuple[tuple[int, int, int, int], ...] = (),
        ) -> None:
            self._send_bytes(
                200,
                "image/png",
                _encode_texture_png(image, thumbnail=thumbnail, palette=palette),
                cache_control=cache_control,
            )

        def _serve_static(self, rel_path: str) -> None:
            clean = rel_path.lstrip("/")
            if clean.startswith("static/"):
                clean = clean[len("static/") :]
            if not clean:
                clean = "index.html"
            if ".." in clean or "\\" in clean:
                self._send_json(400, {"error": "Invalid static path"})
                return
            static_root = Path(_wg("STATIC_DIR", STATIC_DIR)).resolve()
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
            qs = parse_qs(parsed.query, keep_blank_values=True)
            if dispatch(self, "GET", path, qs):
                return

            if path == "/api/session":
                self._send_json(200, {"token": session_token})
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

            if path == "/" or path in ("/index.html", "/styles.css", "/app.js", "/favicon.ico") or path.startswith("/static/") or path.startswith("/js/"):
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

        def _verify_mutating_request(self) -> Optional[Dict[str, Any]]:
            host = self.headers.get("Host", "").lower()
            token = self.headers.get("X-Session-Token", "")
            if (host not in (f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}")
                    or not token.isascii() or not secrets.compare_digest(token, session_token)):
                self.close_connection = True
                self._drain_small_body()
                self._send_json(403, {"error": "Invalid local session"})
                return None
            origin = self.headers.get("Origin")
            if origin is not None:
                port = self.server.server_port
                if origin not in (f"http://127.0.0.1:{port}", f"http://localhost:{port}"):
                    self.close_connection = True
                    self._drain_small_body()
                    self._send_json(403, {"error": "Cross-origin request rejected"})
                    return None
            content_type = self.headers.get("Content-Type")
            if content_type is not None:
                media_type = content_type.split(";", 1)[0].strip().lower()
                if media_type in ("text/plain", "application/x-www-form-urlencoded", "multipart/form-data"):
                    self.close_connection = True
                    self._drain_small_body()
                    self._send_json(415, {"error": "Unsupported Content-Type"})
                    return None
            # Consume the body even when the action has no arguments.
            try:
                return self._read_json_body()
            except (ValueError, OverflowError) as err:
                self._send_json(400, {"error": str(err)})
                return None

        def do_PATCH(self) -> None:
            payload = self._verify_mutating_request()
            if payload is None:
                return
            path = urlparse(self.path).path
            if not dispatch(self, "PATCH", path, payload):
                self._send_json(404, {"error": "Not found"})

        def do_POST(self) -> None:
            host = self.headers.get("Host", "").lower()
            if urlparse(self.path).path == DESKTOP_ACTIVATE_PATH:
                self._handle_desktop_activate(host)
                return
            payload = self._verify_mutating_request()
            if payload is None:
                return
            path = urlparse(self.path).path
            if dispatch(self, "POST", path, payload):
                return

            if path in ("/api/shutdown", "/api/restart"):
                if path == "/api/restart":
                    if job_mgr.is_running():
                        self._send_json(409, {"error": "Wait for the running job to finish, or cancel it, before reloading"})
                        return
                    reload_app = getattr(self.server, "reload_app", None)
                    if reload_app is not None:
                        try:
                            reloaded = reload_app()
                        except _ReloadBusy:
                            self._send_json(409, {"error": "Wait for the running job to finish, or cancel it, before reloading"})
                            return
                        except Exception as err:
                            traceback.print_exc()
                            self._send_json(500, {"error": f"The new code did not load, so the app is still running "
                                                           f"the previous version. {type(err).__name__}: {err}"})
                            return
                        if reloaded:
                            self._send_json(200, {"ok": True, "reloaded": True})
                            return
                    try:
                        _wg("_spawn_replacement_gui", _spawn_replacement_gui)()
                    except OSError as err:
                        self._send_json(500, {"error": f"Couldn't start the app again: {err}"})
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
                    self._send_json(400, {"error": f"That folder doesn't exist yet: {target}"})
                    return
                real_target = Path(os.path.realpath(target))
                if not _is_allowed_open_folder(self.config_file_path, real_target):
                    self._send_json(403, {"error": "That folder is outside WOT G.I.M and game directories"})
                    return
                try:
                    if hasattr(os, "startfile"):
                        os.startfile(str(real_target))
                    self._send_json(200, {"ok": True})
                except OSError as err:
                    self._send_json(500, {"error": f"Could not open folder: {err}"})
                return

            self._send_json(404, {"error": "Not found"})

    UnifiedWebGUIHandler.job_manager = job_mgr
    return UnifiedWebGUIHandler
