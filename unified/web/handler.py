"""HTTP request handler factory for WOT G.I.M. web GUI."""

import copy
import json
import os
import queue
import secrets
import subprocess
import sys
import threading
import time
import traceback
import zipfile
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import parse_qs, urlparse

import app_paths
import cache_report
import hw_compute
import ov_upscaler
import wot_locate
from wot_common import CAMOS_WOTMOD, camo_archive_paths, normalize_tank_wotmod
from wot_discovery import (
    CAMO_ENCODINGS,
    CONFIG_IO_LOCK,
    DEFAULT_AM_MODEL,
    DEFAULT_ANM_MODEL,
    DEFAULT_CONFIG_PATH,
    DEFAULT_MASK_MODEL,
    _mounted_hd_vehicle_pkgs,
    detect_client_paths,
    effective_camo_scale,
    effective_tank_am_scale,
    effective_tank_anm_scale,
    is_camo_entry,
    list_installed_models,
    normalize_paths,
    rescan_client_catalogs,
    resolve_camo_specs,
    resolve_tank_textures,
    save_config,
    scan_camo_catalog,
    scan_vehicle_catalog,
    scaled_dimensions,
    selected_camo_paths,
    vehicle_icon,
)
from attachment_textures import ATTACHMENT_WOTMOD, DEFAULT_ATTACHMENT_CACHE_DIR, build_attachment_wotmod
from build_mod import (
    DEFAULT_CACHE_DIR,
    DEFAULT_OUT_DIR,
    DEFAULT_REALESRGAN,
    camo_cache_model,
    find_tank_cache_path,
)
from unified_core import (
    CORE_WOTMOD,
    ClientDeploymentTarget,
    REPLAY_CAM_MOD_ENTRY,
    clean_stale_version_packages,
    cleanup_sync_packages,
    effective_compute_mode,
    ensure_unified_config,
    finalize_storage_migration_cleanup,
    migrate_storage_folders,
    mutation_lock,
    plan_sync,
    resolve_albedo_tank_specs,
    restore_stock,
    selected_attachment_ids,
    stale_version_packages,
    wotmod_has_entry,
)
from replay_lab import (
    delete_capture,
    delete_scene,
    is_wot_running,
    launch_replay,
    list_captures,
    list_client_replays,
    load_scenes,
    parse_wotreplay_metadata,
    replay_lab_dir,
    resolve_capture_path,
    upsert_scene,
)
from garage_sync.attachments import clear_attachment_discovery_cache, resolve_attachment_assets
from garage_sync.reader import match_garage_snapshot
from verify_unified import get_unified_status
from unified.web.config_api import (
    _config_revision,
    _load_canonical_config,
    _merge_config_patch,
    _validate_and_normalize_config,
)
from unified.web.desktop_shell import (
    DESKTOP_ACTIVATE_PATH,
    STATIC_DIR,
    _browse_replay_file,
    _load_gui_state,
    _runtime_paths,
    _spawn_replacement_gui,
    _tk_browse_folder,
    _update_gui_state,
    _valid_ui_tab,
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
from unified.web.jobs import JobManager
from unified.web.capture_api import ACTIVE_BENCHMARK, capture_tools_for
from unified.web.perf_api import list_recordings, read_recording, recorder_for
from unified.web.shadows_api import _dispatch_apply_sync, _make_build_runtime, start_apply_sync_job, start_verify_job
from unified.web.textures_api import (
    _archive_dds_dims,
    _built_texture_archive,
    _cached_thumbnail_png,
    _cached_vehicle_icon_png,
    _classify_tank_texture,
    _configured_tank,
    _encode_texture_png,
    _is_normal_preview_entry,
    _local_file,
)


def _garage_summary(cfg: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Return lightweight garage snapshot summary, or None if unavailable."""
    try:
        from garage_sync.reader import match_garage_snapshot
        snap = match_garage_snapshot(cfg.get("game_dir", ""))
        if not isinstance(snap, dict):
            return None
        return {
            "available": bool(snap.get("available", False)),
            "vehicle_count": len(snap.get("vehicles") or []),
            "captured_at": snap.get("captured_at"),
        }
    except Exception:
        return None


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

            if path == "/api/bootstrap":
                try:
                    cfg = _load_canonical_config(config_path)
                    paths = _runtime_paths(cfg)
                    status = get_unified_status(cfg["game_dir"], paths["out_dir"], cfg)
                    job_state = job_mgr.state()
                    status["job_running"] = job_state["running"]
                    status["jobs"] = job_state["jobs"]
                    status["job_revision"] = job_state["revision"]
                except (OSError, ValueError, TypeError, KeyError) as err:
                    self._send_json(400, {"error": f"Could not load bootstrap state: {err}"})
                    return
                self._send_json(200, {
                    "status": status,
                    "config": cfg,
                    "revision": _config_revision(cfg),
                    "garage_summary": _garage_summary(cfg),
                })
                return

            if path == "/api/status":
                try:
                    cfg = ensure_unified_config(config_path)
                    paths = _runtime_paths(cfg)
                    if qs.get("rescan") == ["1"]:
                        rescan_client_catalogs(cfg["game_dir"])
                        clear_attachment_discovery_cache()
                    status = get_unified_status(cfg["game_dir"], paths["out_dir"], cfg)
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
                            "out_dir": _wg("DEFAULT_OUT_DIR", _wg("DEFAULT_OUT_DIR", DEFAULT_OUT_DIR)),
                            "cache_dir": _wg("DEFAULT_CACHE_DIR", _wg("DEFAULT_CACHE_DIR", DEFAULT_CACHE_DIR)),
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
                    cfg = _load_canonical_config(config_path)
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
                if "include_skins_chassis" in qs:
                    raw_skins = qs["include_skins_chassis"][0] or ""
                    include_skins_chassis = [s.strip() for s in raw_skins.split(",") if s.strip()]
                else:
                    include_skins_chassis = list(tank.get("include_skins_chassis") or [])
                raw_tex = resolve_tank_textures(
                    cfg["game_dir"], nation, vehicle_dir,
                    include_chassis=include_chassis, include_skins_chassis=include_skins_chassis,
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
                    "include_skins_chassis": include_skins_chassis,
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

            if path == "/api/texture-image":
                cfg = ensure_unified_config(config_path)
                paths = _runtime_paths(cfg)
                entry = qs.get("entry", [""])[0]
                variant = qs.get("variant", [""])[0]
                parts = entry.split("/")
                attachment_id = (qs.get("attachment", [""])[0] or "").strip()
                is_camo = is_camo_entry(entry)
                is_tank = (len(parts) >= 4 and parts[0] == "vehicles"
                           and not any(part in ("", ".", "..") for part in parts)
                           and "\\" not in entry and "\0" not in entry
                           and (entry.endswith("_AM_hd.dds") or entry.endswith("_ANM_hd.dds")))
                if variant not in ("vanilla", "built") or not (is_camo or is_tank or attachment_id.isdecimal()):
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
                            from PIL import Image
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
                preview_root = paths["attachment_cache_dir"] if scope == "attachments" else paths["cache_dir"]
                full = _local_file(preview_root, fname, ".png")
                if full is None:
                    self._send_json(400, {"error": "Invalid preview filename"})
                    return
                try:
                    if qs.get("full") == ["1"] and full.suffix.lower() == ".png":
                        self._send_bytes(200, "image/png", full.read_bytes(), cache_control="private, max-age=300")
                    else:
                        from PIL import Image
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

            if path == "/api/performance":
                self._send_json(200, recorder_for(self.server, config_path).status())
                return

            if path == "/api/performance/tools":
                try:
                    self._send_json(200, capture_tools_for(self.server).status(_load_canonical_config(config_path)))
                except (OSError, ValueError) as err:
                    self._send_json(400, {"error": str(err)})
                return

            if path == "/api/performance/recordings":
                try:
                    folder = app_paths.perf_captures_dir(_load_canonical_config(config_path))
                except (OSError, ValueError) as err:
                    self._send_json(400, {"error": f"Could not find the recordings folder: {err}"})
                    return
                self._send_json(200, {"folder": folder, "recordings": list_recordings(folder)})
                return

            if path == "/api/performance/recording":
                try:
                    folder = app_paths.perf_captures_dir(_load_canonical_config(config_path))
                    self._send_json(200, read_recording(folder, (qs.get("name", [""])[0] or "").strip()))
                except FileNotFoundError:
                    self._send_json(404, {"error": "This recording has no report"})
                except (OSError, ValueError) as err:
                    self._send_json(400, {"error": f"Could not read the recording: {err}"})
                return

            if path == "/api/replay-lab":
                try:
                    cfg = _load_canonical_config(config_path)
                    paths = _runtime_paths(cfg)
                    core_has_mod = wotmod_has_entry(
                        os.path.join(paths["out_dir"], CORE_WOTMOD), REPLAY_CAM_MOD_ENTRY
                    )
                    self._send_json(200, {
                        "enabled": bool(cfg.get("replay_cam_enabled", True)),
                        "core_has_mod": core_has_mod,
                        "scenes": load_scenes(),
                        "captures": list_captures(),
                        "client_replays": list_client_replays(cfg["game_dir"]),
                        "wot_running": _wg("is_wot_running", is_wot_running)(),
                        "data_dir": str(replay_lab_dir()),
                    })
                except (OSError, ValueError) as err:
                    self._send_json(400, {"error": f"Could not load Replay Lab state: {err}"})
                return

            if path == "/api/replay-lab/capture-image":
                scene_id = (qs.get("scene", [""])[0] or "").strip()
                filename = (qs.get("file", [""])[0] or "").strip()
                try:
                    target = resolve_capture_path(scene_id, filename)
                except ValueError as err:
                    self._send_json(400, {"error": str(err)})
                    return
                if not target.is_file():
                    self._send_json(404, {"error": "Capture image not found"})
                    return
                try:
                    data = target.read_bytes()
                except OSError as err:
                    self._send_json(500, {"error": f"Could not read capture image: {err}"})
                    return
                self._send_bytes(200, "image/png", data, cache_control="private, max-age=60")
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
            if path != "/api/config":
                self._send_json(404, {"error": "Not found"})
                return
            try:
                with CONFIG_IO_LOCK:
                    disk = _load_canonical_config(config_path)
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
                    _validate_and_normalize_config(candidate, disk, config_path, validate_camos=camos_touched)
                    save_config(candidate, config_path)
                    saved = _load_canonical_config(config_path)
                self._send_json(200, {
                    "config": saved,
                    "revision": _config_revision(saved),
                    "merged": merged,
                    "available_models": list_installed_models(DEFAULT_REALESRGAN),
                    "fixed_models": {"am": DEFAULT_AM_MODEL, "anm": DEFAULT_ANM_MODEL, "mask": DEFAULT_MASK_MODEL},
                })
            except Exception as err:
                self._send_json(400, {"error": str(err)})

        def do_POST(self) -> None:
            host = self.headers.get("Host", "").lower()
            if urlparse(self.path).path == DESKTOP_ACTIVATE_PATH:
                self._handle_desktop_activate(host)
                return
            payload = self._verify_mutating_request()
            if payload is None:
                return
            path = urlparse(self.path).path

            if path == "/api/camo-selection":
                try:
                    paths = payload.get("camo_textures")
                    if not isinstance(paths, list) or not all(isinstance(entry, str) for entry in paths):
                        raise ValueError("A list of texture paths is required")
                    with CONFIG_IO_LOCK:
                        current = _load_canonical_config(config_path)
                        cfg_data = copy.deepcopy(current)
                        raw_scale = payload.get("scale", current.get("camo_scale"))
                        if raw_scale in (None, "", "default"):
                            scale_override = None
                            cfg_data.pop("camo_scale", None)
                        elif type(raw_scale) is int and raw_scale in (2, 4):
                            scale_override = raw_scale
                            cfg_data["camo_scale"] = raw_scale
                        else:
                            raise ValueError("Upscale factor must be Default, 2×, or 4×")
                        cfg_data["camo_textures"] = paths
                        _validate_and_normalize_config(cfg_data, current, config_path, validate_camos=True)
                        save_config(cfg_data, config_path)
                        saved = _load_canonical_config(config_path)
                    scale = effective_camo_scale(saved)
                    self._send_json(200, {
                        "camo_textures": saved["camo_textures"],
                        "scale": scale,
                        "scale_override": scale_override,
                        "config": saved,
                        "revision": _config_revision(saved),
                    })
                except (ValueError, OSError, AttributeError) as err:
                    self._send_json(400, {"error": str(err)})
                return

            if path == "/api/config":
                try:
                    with CONFIG_IO_LOCK:
                        current = _load_canonical_config(config_path)
                        if payload.get("revision") != _config_revision(current):
                            self._send_json(409, {"error": "Configuration changed; reload settings and try again"})
                            return
                        cfg_data = payload.get("config")
                        _validate_and_normalize_config(cfg_data, current, config_path, validate_camos=False)
                        save_config(cfg_data, config_path)
                        saved = _load_canonical_config(config_path)
                    self._send_json(200, {
                        "config": saved,
                        "revision": _config_revision(saved),
                        "available_models": list_installed_models(DEFAULT_REALESRGAN),
                        "fixed_models": {"am": DEFAULT_AM_MODEL, "anm": DEFAULT_ANM_MODEL, "mask": DEFAULT_MASK_MODEL},
                    })
                except Exception as err:
                    self._send_json(400, {"error": str(err)})
                return

            if path == "/api/performance/recorder":
                try:
                    cfg = _load_canonical_config(config_path)
                    benchmark = capture_tools_for(self.server).benchmark_status(Path(app_paths.perf_captures_dir(cfg)))
                    if benchmark["state"] in ACTIVE_BENCHMARK and payload.get("action") not in ("stop", "off"):
                        self._send_json(409, {"error": "The replay benchmark controls the recorder right now"})
                        return
                    recorder = recorder_for(self.server, config_path)
                    recorder.send(payload.get("action"))
                    self._send_json(200, recorder.status())
                except (OSError, ValueError) as err:
                    self._send_json(400, {"error": f"Could not control the recorder: {err}"})
                return

            if path == "/api/performance/tools":
                try:
                    cfg = _load_canonical_config(config_path)
                    capture_tools = capture_tools_for(self.server)
                    if payload.get("action") == "benchmark":
                        recorder = recorder_for(self.server, config_path)
                        if recorder.busy or job_mgr.is_running():
                            self._send_json(409, {"error": "Finish the current recording or G.I.M. job first"})
                            return
                        recorder.close()
                    self._send_json(200, capture_tools.action(cfg, payload))
                except subprocess.TimeoutExpired:
                    self._send_json(408, {"error": "The capture comparison took too long"})
                except (OSError, ValueError, RuntimeError) as err:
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
                if not isinstance(payload, dict) or ("tab" not in payload and "dirty" not in payload):
                    self._send_json(400, {"error": "Invalid ui-state payload"})
                    return
                if "tab" in payload and not _valid_ui_tab(payload["tab"]):
                    self._send_json(400, {"error": "Invalid tab"})
                    return
                if "dirty" in payload and type(payload["dirty"]) is not bool:
                    self._send_json(400, {"error": "Invalid dirty flag"})
                    return
                if "tab" in payload:
                    _update_gui_state(tab=payload["tab"])
                if "dirty" in payload:
                    self.server.has_unsaved_edits = payload["dirty"]
                self._send_json(200, {"ok": True})
                return

            if path in ("/api/shutdown", "/api/restart"):
                if path == "/api/restart":
                    if job_mgr.is_running():
                        self._send_json(409, {"error": "Wait for the running job to finish (or cancel it) before restarting"})
                        return
                    reload_app = getattr(self.server, "reload_app", None)
                    if reload_app is not None:
                        try:
                            reloaded = reload_app()
                        except _ReloadBusy:
                            self._send_json(409, {"error": "Wait for the running job to finish (or cancel it) before restarting"})
                            return
                        except Exception as err:
                            traceback.print_exc()
                            self._send_json(500, {"error": f"The new code did not load, so the app is still running "
                                                           f"the previous version. {type(err).__name__}: {err}"})
                            return
                        if reloaded:
                            self._send_json(200, {"ok": True, "reloaded": True})
                            return
                    if recorder_for(self.server, config_path).busy:
                        self._send_json(409, {"error": "Stop the battle recording before restarting"})
                        return
                    try:
                        _wg("_spawn_replacement_gui", _spawn_replacement_gui)()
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
                            fresh_cfg = _load_canonical_config(config_path)
                            fresh_cfg["paths"] = norm_paths
                            save_config(fresh_cfg, config_path)
                            saved = _load_canonical_config(config_path)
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

            if path == "/api/actions/apply-core":
                status_code, body = _dispatch_apply_sync(
                    config_path, job_mgr, apply_native_raw=payload.get("apply_native"),
                )
                self._send_json(status_code, body)
                return

            if path == "/api/actions/build":
                explicit_mark = payload.get("mark")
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
                    except ValueError as err:
                        self._send_json(400, {"error": str(err)})
                        return

                ops = _make_build_runtime(cfg, deployment, job_mgr, explicit_mark=explicit_mark)
                _load_runtime_cfg = ops["load_runtime_cfg"]
                _balanced_cpu_workers = ops["balanced_cpu_workers"]
                _build_single_tank = ops["build_single_tank"]
                _build_core = ops["build_core"]
                _build_camos = ops["build_camos"]

                def _run(progress_cb, cancel_event):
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
                job_target = None
                subjobs = None
                if target == "camos":
                    job_label = "Camouflages"
                    job_target = "camos"
                elif target == "core":
                    job_label = "Unified Core"
                    job_target = "core"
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
                            "Camouflages",
                            "camos",
                            lambda pcb, ce, cw=balanced_workers: _build_camos(pcb, ce, cpu_workers=cw),
                        ))
                    if selected_attachment_ids(cfg):
                        subjobs.append(("3D Attachments", "attachments", ops["build_attachments"], {"exclusive": True}))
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

            if path == "/api/replay-lab/browse-replay":
                try:
                    initial_dir = str(payload.get("initial_dir") or "").strip()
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

            if path == "/api/replay-lab/scenes":
                try:
                    saved = upsert_scene(payload)
                except ValueError as err:
                    self._send_json(400, {"error": str(err)})
                    return
                except OSError as err:
                    self._send_json(500, {"error": str(err)})
                    return
                self._send_json(200, {"scene": saved, "scenes": load_scenes()})
                return

            if path == "/api/replay-lab/scenes/delete":
                raw_id = payload.get("id")
                delete_captures = bool(payload.get("delete_captures", False))
                try:
                    removed = delete_scene(str(raw_id or ""), delete_captures=delete_captures)
                except ValueError as err:
                    self._send_json(400, {"error": str(err)})
                    return
                except OSError as err:
                    self._send_json(500, {"error": str(err)})
                    return
                if not removed:
                    self._send_json(404, {"error": "Scene not found"})
                    return
                self._send_json(200, {"ok": True, "scenes": load_scenes()})
                return

            if path == "/api/replay-lab/captures/delete":
                scene_id = payload.get("scene_id")
                filename = payload.get("file") if "file" in payload else payload.get("filename")
                try:
                    existed = delete_capture(str(scene_id or ""), str(filename or ""))
                except ValueError as err:
                    self._send_json(400, {"error": str(err)})
                    return
                except OSError as err:
                    self._send_json(500, {"error": str(err)})
                    return
                if not existed:
                    self._send_json(404, {"error": "Capture not found"})
                    return
                self._send_json(200, {"ok": True})
                return

            if path == "/api/replay-lab/launch":
                try:
                    cfg = _load_canonical_config(config_path)
                    if _wg("is_wot_running", is_wot_running)():
                        self._send_json(409, {"error": "Close World of Tanks before launching a replay"})
                        return
                    mode = str(payload.get("mode") or "scene").strip()
                    screenshot_out: Optional[str] = None
                    if mode == "capture":
                        replay_path = str(payload.get("replay_path") or "").strip()
                        if not replay_path:
                            raise ValueError("replay_path is required")
                        job: Dict[str, Any] = {
                            "mode": "capture",
                            "replay_path": replay_path,
                            "auto_accept_version": True,
                        }
                        launch_res = _wg("launch_replay", launch_replay)(cfg["game_dir"], replay_path, job)
                    elif mode == "scene":
                        scene_id = str(payload.get("scene_id") or "").strip()
                        if not scene_id:
                            raise ValueError("scene_id is required")
                        scene = next((s for s in load_scenes() if s.get("id") == scene_id), None)
                        if scene is None:
                            self._send_json(404, {"error": f"Scene not found: {scene_id}"})
                            return
                        replay_path = str(payload.get("replay_path") or scene.get("replay_path") or "").strip()
                        if not replay_path:
                            raise ValueError("Scene has no replay_path")
                        hide_hud = (
                            bool(payload["hide_hud"])
                            if "hide_hud" in payload and payload["hide_hud"] is not None
                            else not bool(scene.get("hud_visible", True))
                        )
                        auto_screenshot = bool(payload.get("auto_screenshot", scene.get("auto_screenshot", False)))
                        auto_close = bool(payload.get("auto_close", scene.get("auto_close", False)))
                        raw_label = payload.get("label") if payload.get("label") is not None else (scene.get("name") or scene["id"])
                        label = str(raw_label or "").strip()
                        job = {
                            "mode": "scene",
                            "scene_id": scene["id"],
                            "replay_path": replay_path,
                            "auto_accept_version": True,
                            "time_sec": scene.get("time_sec", 0.0),
                            "camera": scene.get("camera"),
                            "hud_visible": not hide_hud,
                            "hide_hud": hide_hud,
                            "capture": auto_screenshot,
                            "quit_after": auto_close,
                        }
                        if auto_screenshot:
                            capture_id = f"cap_{time.strftime('%Y%m%d_%H%M%S')}_{secrets.token_hex(2)}"
                            screenshot_out = str(replay_lab_dir() / "captures" / scene["id"] / f"{capture_id}.png")
                            shadows_cfg = cfg.get("shadows") if isinstance(cfg.get("shadows"), dict) else {}
                            job["capture_path"] = screenshot_out
                            job["screenshot_out"] = screenshot_out
                            job["meta"] = {
                                "label": label,
                                "profile": cfg.get("profile", "stock"),
                                "atlas_scale": shadows_cfg.get("atlas_scale", 3),
                                "tanks_count": sum(
                                    1 for t in cfg.get("tanks", []) if isinstance(t, dict) and t.get("enabled", True)
                                ),
                                "include_camos": bool(cfg.get("include_camos", True)),
                                "replay_cam_enabled": bool(cfg.get("replay_cam_enabled", True)),
                            }
                        launch_res = _wg("launch_replay", launch_replay)(cfg["game_dir"], replay_path, job)
                    else:
                        raise ValueError(f"Unsupported launch mode: {mode}")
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
                    "mode": mode,
                    "screenshot_out": screenshot_out,
                    "pid": launch_res.get("pid"),
                })
                return

            self._send_json(404, {"error": "Not found"})

    UnifiedWebGUIHandler.job_manager = job_mgr
    return UnifiedWebGUIHandler
