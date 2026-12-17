from unified.web.textures_api import _cached_thumbnail_png, _encode_texture_png, _is_normal_preview_entry, _local_file
from unified.garage_sync.attachments import resolve_attachment_assets
from textures.scripts.wot_common import ATTACHMENT_WOTMOD, CAMOS_WOTMOD, camo_archive_paths
from textures.scripts.wot_discovery import _mounted_hd_vehicle_pkgs, is_camo_entry
from unified.web.router import route
import copy
import os
import zipfile
from pathlib import Path
from textures.scripts.wot_discovery import CAMO_ENCODINGS, CONFIG_IO_LOCK, DEFAULT_AM_MODEL, DEFAULT_ANM_MODEL, effective_camo_scale, effective_tank_am_scale, effective_tank_anm_scale, map_icon, resolve_tank_textures, save_config, scan_camo_catalog, scan_vehicle_catalog, selected_camo_paths, vehicle_icon
from unified.unified_core import ensure_unified_config

from unified.garage_sync.reader import equipped_styles, match_garage_snapshot
from unified.web.config_api import _config_revision, _load_canonical_config, _validate_and_normalize_config
from unified.web.desktop_shell import _runtime_paths
from unified.web.game_art import game_art, vehicle_facts
from unified.web.textures_api import _archive_dds_dims, _built_texture_archive, _cached_vehicle_icon_png, _classify_tank_texture, _configured_tank


@route("GET", "/api/catalog")
def handle_api_catalog(self, data):
    try:
        cfg = ensure_unified_config(self.config_file_path)
        q_str = (data.get("q", [""])[0] or "").strip().lower()
        nation = (data.get("nation", [""])[0] or "").strip().lower()
        tier_str = (data.get("tier", [""])[0] or "").strip()
        rescan = (data.get("rescan", ["0"])[0] or "0") == "1"
        vehicles = scan_vehicle_catalog(cfg["game_dir"], force=rescan)
    except (OSError, ValueError) as err:
        self._send_json(400, {"error": str(err)})
        return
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


@route("GET", "/api/tank-textures")
def handle_api_tank_textures(self, data):
    try:
        cfg = ensure_unified_config(self.config_file_path)
        paths = _runtime_paths(cfg)
    except (OSError, ValueError) as err:
        self._send_json(400, {"error": str(err)})
        return
    nation = (data.get("nation", [""])[0] or "").strip()
    vehicle_dir = (data.get("vehicle_dir", [""])[0] or "").strip()
    include_chassis = (data.get("include_chassis", ["0"])[0] or "0") in ("1", "true", "True")
    if not nation or not vehicle_dir:
        self._send_json(400, {"error": "nation and vehicle_dir are required"})
        return
    tank = _configured_tank(cfg, nation, vehicle_dir)
    am_override = tank.get("am_scale") if type(tank.get("am_scale")) is int and tank.get("am_scale") in (2, 4) else None
    anm_override = tank.get("anm_scale") if type(tank.get("anm_scale")) is int and tank.get("anm_scale") in (1, 2, 4) else None
    am_scale = effective_tank_am_scale(tank, cfg)
    anm_scale = effective_tank_anm_scale(tank, cfg)
    q_am = (data.get("am_scale", [""])[0] or "").strip()
    q_anm = (data.get("anm_scale", [""])[0] or "").strip()
    if q_am in ("2", "4"):
        am_scale = int(q_am)
    if q_anm in ("1", "2", "4"):
        anm_scale = int(q_anm)
    if "include_skins_chassis" in data:
        raw_skins = data["include_skins_chassis"][0] or ""
        include_skins_chassis = [s.strip() for s in raw_skins.split(",") if s.strip()]
    else:
        include_skins_chassis = list(tank.get("include_skins_chassis") or [])
    raw_tex = resolve_tank_textures(
        cfg["game_dir"], nation, vehicle_dir,
        include_chassis=include_chassis, include_skins_chassis=include_skins_chassis,
        equipped=equipped_styles().get(vehicle_dir, set()),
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
        from textures.scripts.tank_packer import texture_model
        model = texture_model(tex_type, cfg.get("upscale_mode", "ai"), am_model, anm_model)
        if skipped:
            cached_file = None
        else:
            try:
                from textures.scripts.tank_packer import find_tank_cache_path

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


@route("GET", "/api/camo-textures")
def handle_api_camo_textures(self, data):
    try:
        cfg = ensure_unified_config(self.config_file_path)
        paths = _runtime_paths(cfg)
        selected = selected_camo_paths(cfg)
        scale = effective_camo_scale(cfg)
        scale_override = cfg.get("camo_scale") if type(cfg.get("camo_scale")) is int and cfg.get("camo_scale") in (2, 4) else None
        camos_path = Path(paths["out_dir"]) / CAMOS_WOTMOD
        built = camo_archive_paths(str(camos_path)) or set()
        built_dims = _archive_dds_dims(camos_path)
        am_model = cfg.get("am_model", DEFAULT_AM_MODEL)
        upscale_mode = cfg.get("upscale_mode", "ai")
        catalog = scan_camo_catalog(cfg["game_dir"], force=data.get("rescan") == ["1"])
    except (OSError, ValueError) as err:
        self._send_json(400, {"error": str(err)})
        return
    items = []
    from textures.scripts.camo_packer import camo_cache_model

    models = {kind: camo_cache_model(kind, am_model, upscale_mode)
              for kind in ("CAMO_MASK", "CAMO_RGB")}
    cache_path_obj = Path(paths["cache_dir"])
    cached_names = {item.name for item in cache_path_obj.glob("*.png")} if cache_path_obj.is_dir() else set()
    for item in sorted(catalog.values(), key=lambda camo: (camo.name.casefold(), camo.entry)):
        model, _ = models[item.texture_type]
        tw, th = item.width * scale, item.height * scale
        cache_name = f"{item.cache_key}_{model}_{tw}x{th}.png"
        if cache_name not in cached_names and "~onnx-" in model:
            from textures.scripts.tank_packer import legacy_cache_paths
            legacy = next(legacy_cache_paths(cache_path_obj / cache_name), None)
            if legacy:
                cache_name = legacy.name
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


@route("GET", "/api/garage")
def handle_api_garage(self, data):
    try:
        cfg = ensure_unified_config(self.config_file_path)
        self._send_json(200, match_garage_snapshot(cfg["game_dir"]))
    except (OSError, ValueError) as err:
        self._send_json(400, {"error": str(err)})
    return


@route("GET", "/api/vehicle-icon")
def handle_api_vehicle_icon(self, data):
    vehicle = data.get("vehicle", [""])[0]
    try:
        cfg = ensure_unified_config(self.config_file_path)
    except (OSError, ValueError) as err:
        self._send_json(400, {"error": str(err)})
        return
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
    self._send_json(404, {"error": "Tank picture unavailable"})
    return


@route("GET", "/api/vehicle-facts")
def handle_api_vehicle_facts(self, data):
    try:
        cfg = ensure_unified_config(self.config_file_path)
        self._send_json(200, vehicle_facts(cfg["game_dir"]))
    except (OSError, ValueError) as err:
        self._send_json(400, {"error": str(err)})
    return


@route("GET", "/api/game-art")
def handle_api_game_art(self, data):
    try:
        cfg = ensure_unified_config(self.config_file_path)
    except (OSError, ValueError) as err:
        self._send_json(400, {"error": str(err)})
        return
    art = game_art(cfg["game_dir"], data.get("kind", [""])[0], data.get("name", [""])[0])
    if art is not None:
        archive, entry = art
        try:
            mtime_ns = os.stat(archive).st_mtime_ns
            data = _cached_vehicle_icon_png(str(archive), entry, mtime_ns)
            self._send_bytes(200, "image/png", data, cache_control="private, max-age=3600")
            return
        except (OSError, zipfile.BadZipFile, KeyError):
            pass
    self._send_json(404, {"error": "Picture unavailable"})
    return


@route("GET", "/api/map-icon")
def handle_api_map_icon(self, data):
    map_name = data.get("map", [""])[0]
    try:
        cfg = ensure_unified_config(self.config_file_path)
    except (OSError, ValueError) as err:
        self._send_json(400, {"error": str(err)})
        return
    icon = map_icon(cfg["game_dir"], map_name)
    if icon is not None:
        archive, entry = icon
        try:
            mtime_ns = os.stat(archive).st_mtime_ns
            data = _cached_vehicle_icon_png(str(archive), entry, mtime_ns)
            self._send_bytes(200, "image/png", data, cache_control="private, max-age=3600")
            return
        except (OSError, zipfile.BadZipFile, KeyError):
            pass
    self._send_json(404, {"error": "Map preview unavailable"})
    return


@route("POST", "/api/camo-selection")
def post_api_camo_selection(self, data):
    try:
        paths = data.get("camo_textures")
        if not isinstance(paths, list) or not all(isinstance(entry, str) for entry in paths):
            raise ValueError("A list of texture paths is required")
        with CONFIG_IO_LOCK:
            current = _load_canonical_config(self.config_file_path)
            cfg_data = copy.deepcopy(current)
            raw_scale = data.get("scale", current.get("camo_scale"))
            if raw_scale in (None, "", "default"):
                scale_override = None
                cfg_data.pop("camo_scale", None)
            elif type(raw_scale) is int and raw_scale in (2, 4):
                scale_override = raw_scale
                cfg_data["camo_scale"] = raw_scale
            else:
                raise ValueError("Upscale factor must be Default, 2×, or 4×")
            cfg_data["camo_textures"] = paths
            _validate_and_normalize_config(cfg_data, current, self.config_file_path, validate_camos=True)
            save_config(cfg_data, self.config_file_path)
            saved = _load_canonical_config(self.config_file_path)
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


@route("GET", "/api/texture-image")
def handle_api_texture_image(self, data):
    try:
        cfg = ensure_unified_config(self.config_file_path)
        paths = _runtime_paths(cfg)
    except (OSError, ValueError) as err:
        self._send_json(400, {"error": str(err)})
        return
    entry = data.get("entry", [""])[0]
    variant = data.get("variant", [""])[0]
    parts = entry.split("/")
    attachment_id = (data.get("attachment", [""])[0] or "").strip()
    is_camo = is_camo_entry(entry)
    is_tank = (len(parts) >= 4 and parts[0] == "vehicles"
               and not any(part in ("", ".", "..") for part in parts)
               and "\\" not in entry and "\0" not in entry
               and (entry.endswith("_AM_hd.dds") or entry.endswith("_ANM_hd.dds")))
    if variant not in ("vanilla", "built") or not (is_camo or is_tank or attachment_id.isdecimal()):
        self._send_json(400, {"error": "Invalid texture selection"})
        return

    camo_palette: tuple[tuple[int, int, int, int], ...] = ()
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
            self._send_json(404, {"error": "This camouflage texture isn't in the game files"})
            return
        camo_palette = camo.palette
        if variant == "vanilla":
            archive, entry = camo.package, camo.source
        else:
            archive = Path(paths["out_dir"]) / CAMOS_WOTMOD
            entry = f"res/{camo.source}"
    elif variant == "vanilla":
        pkg_name = data.get("pkg", [""])[0]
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
        thumb = data.get("thumb") == ["1"]
        is_normal = _is_normal_preview_entry(entry)
        if thumb:
            mtime_ns = os.stat(archive).st_mtime_ns
            data = _cached_thumbnail_png(str(archive), entry, mtime_ns, normal_map=is_normal, palette=camo_palette)
            self._send_bytes(200, "image/png", data, cache_control="private, max-age=300")
        else:
            if not self.texture_preview_slots.acquire(timeout=2):
                self._send_json(503, {"error": "Texture preview is busy. Try again."})
                return
            try:
                from PIL import Image
                with zipfile.ZipFile(archive) as zf, zf.open(entry) as dds, Image.open(dds) as image:
                    data = _encode_texture_png(image, normal_map=is_normal, palette=camo_palette)
            finally:
                self.texture_preview_slots.release()
            self._send_bytes(200, "image/png", data, cache_control="private, max-age=300")
    except (FileNotFoundError, KeyError):
        self._send_json(404, {"error": "Texture not found in archive"})
    except (OSError, ValueError, NotImplementedError, zipfile.BadZipFile) as err:
        self._send_json(500, {"error": f"Couldn't show this texture: {err}"})
    return


@route("GET", "/api/preview")
def handle_api_preview(self, data):
    try:
        cfg = ensure_unified_config(self.config_file_path) if self.config_file_path and os.path.isfile(self.config_file_path) else {}
        paths = _runtime_paths(cfg)
    except (OSError, ValueError) as err:
        self._send_json(400, {"error": str(err)})
        return
    fname = (data.get("file", [""])[0] or "").strip()
    scope = (data.get("scope", [""])[0] or "").strip().lower()
    preview_root = paths["attachment_cache_dir"] if scope == "attachments" else paths["cache_dir"]
    full = _local_file(preview_root, fname, ".png")
    if full is None:
        self._send_json(400, {"error": "Invalid preview filename"})
        return
    try:
        camo_entry = (data.get("entry", [""])[0] or "").strip()
        camo_palette: tuple[tuple[int, int, int, int], ...] = ()
        if camo_entry and is_camo_entry(camo_entry) and cfg.get("game_dir"):
            camo = scan_camo_catalog(cfg["game_dir"]).get(camo_entry)
            if camo is not None:
                camo_palette = camo.palette
        if data.get("full") == ["1"] and full.suffix.lower() == ".png" and not camo_palette:
            self._send_bytes(200, "image/png", full.read_bytes(), cache_control="private, max-age=300")
        else:
            from PIL import Image
            with Image.open(full) as im:
                self._send_texture_image(
                    im,
                    thumbnail=data.get("full") != ["1"],
                    cache_control="private, max-age=300",
                    palette=camo_palette,
                )
    except FileNotFoundError:
        self._send_json(404, {"error": "Preview file not found"})
    except Exception as err:
        self._send_json(500, {"error": f"Couldn't show this preview: {err}"})
    return
