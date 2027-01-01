//! Canonical config.json read/write, normalization, revision hashing (byte-identical to Python),
//! validation, and stateless 3-way merge for PATCH /api/config.

use crate::error::AppResult;
use crate::paths::{is_lite, normalize_paths_value, normalize_ui_prefs_value};
use crate::schema::{
    config_texture_schema, current_schema_version, default_shadows_map as schema_default_shadows_map, graphics_schema,
    native_feature_keys, repair_shadows, reserved_wotmods_lower,
};
use serde_json::{json, Map, Value};
use sha2::{Digest, Sha256};
use std::collections::{BTreeMap, HashMap, HashSet};
use std::fs;
use std::io::Write;
use std::path::Path;
use std::sync::{Mutex, OnceLock};

pub const DEFAULT_AM_MODEL: &str = "4x-PBRify_UpscalerSPANV4";
pub const DEFAULT_ANM_MODEL: &str = "4x-Normal-RG0-DXT5nm";
pub const DEFAULT_MASK_MODEL: &str = "4xLSDIRCompactC3";

pub const CORE_WOTMOD: &str = "zzz_wotgim_core.wotmod";
pub const CAMOS_WOTMOD: &str = "wotgim_camos.wotmod";
pub const ATTACHMENT_WOTMOD: &str = "wotgim_attachments.wotmod";
pub const REPLAY_STUDIO_WOTMOD: &str = "wotgim_camera_studio.wotmod";

pub const SUPERSEDED_WOTMODS: &[&str] = &[
    "zzz_wot_unified_v1_core.wotmod",
    "zz_eu_dynamic_tank_shadows.wotmod",
    "zz_eu_all_tanks_water_effects.wotmod",
    "zz_eu_visual_optimizations.wotmod",
    "zzz_tank_4k_streaming.wotmod",
    "zzz_wotgim_streaming.wotmod",
    "z_tank_4k_streaming.wotmod",
    "zz_shadows_300m.wotmod",
    "cruiser_iv_8k_textures.wotmod",
    "z_cruiser_iv_8k_streaming.wotmod",
    "camos_4k.wotmod",
];

static CONFIG_IO_LOCK: OnceLock<Mutex<()>> = OnceLock::new();

pub fn config_io_lock() -> &'static Mutex<()> {
    CONFIG_IO_LOCK.get_or_init(|| Mutex::new(()))
}

pub fn fixed_models_json() -> Value {
    json!({
        "am": DEFAULT_AM_MODEL,
        "anm": DEFAULT_ANM_MODEL,
        "mask": DEFAULT_MASK_MODEL,
    })
}

pub fn default_shadows_map() -> Map<String, Value> {
    schema_default_shadows_map()
}

pub fn normalize_shadows(raw: Option<&Value>) -> Map<String, Value> {
    let mut shadows = default_shadows_map();
    if let Some(obj) = raw.and_then(|v| v.as_object()) {
        shadows.extend(repair_shadows(obj));
        if !obj.contains_key("sniper_shadow_focus") {
            let atlas = shadows.get("universal_atlas").and_then(Value::as_bool).unwrap_or(false);
            shadows.insert("sniper_shadow_focus".into(), Value::Bool(atlas));
        }
        // As normalize_reflections in unified/core/schema.py: Better reflections needs the shadow proxy, its parts
        // need Better reflections, and profiles from before the parts had both kinds and the game's water surface.
        let flag = |key: &str| shadows.get(key).and_then(Value::as_bool).unwrap_or(false);
        let legacy_ssr = obj.get("ssr_v2") == Some(&Value::Bool(true))
            || obj.get("ssr_v3") == Some(&Value::Bool(true));
        let reflections = (flag("screen_space_reflections") || legacy_ssr) && flag("universal_atlas");
        let surfaces = reflections && (flag("ssr_surface_reflections") || !obj.contains_key("ssr_surface_reflections"));
        let water = reflections && (flag("ssr_water_reflections") || !obj.contains_key("ssr_water_reflections"));
        let water_shader = reflections && flag("ssr_water_shader");
        let wakes = water_shader && flag("water_wakes");
        for (key, on) in [
            ("screen_space_reflections", reflections),
            ("ssr_surface_reflections", surfaces),
            ("ssr_water_reflections", water),
            ("ssr_water_shader", water_shader),
            ("water_wakes", wakes),
        ] {
            shadows.insert(key.into(), Value::Bool(on));
        }
        if obj.get("profile").and_then(|v| v.as_str()) == Some("stock") {
            for k in native_feature_keys() {
                shadows.insert((*k).to_string(), Value::Bool(false));
            }
        }
    }
    shadows
}

pub fn normalize_defaults(raw: Option<&Value>) -> Map<String, Value> {
    let mut out = Map::new();
    let obj = raw.and_then(|v| v.as_object());
    let am = obj
        .and_then(|o| o.get("tank_am_scale"))
        .and_then(|v| v.as_i64())
        .filter(|&v| v == 2 || v == 4)
        .unwrap_or(4);
    let anm = obj
        .and_then(|o| o.get("tank_anm_scale"))
        .and_then(|v| v.as_i64())
        .filter(|&v| v == 1 || v == 2 || v == 4)
        .unwrap_or(2);
    let camo = obj
        .and_then(|o| o.get("camo_scale"))
        .and_then(|v| v.as_i64())
        .filter(|&v| v == 2 || v == 4)
        .unwrap_or(4);
    let attachment = obj
        .and_then(|o| o.get("attachment_scale"))
        .and_then(|v| v.as_i64())
        .filter(|&v| v == 2 || v == 4)
        .unwrap_or(2);
    out.insert("tank_am_scale".into(), Value::from(am));
    out.insert("tank_anm_scale".into(), Value::from(anm));
    out.insert("camo_scale".into(), Value::from(camo));
    out.insert("attachment_scale".into(), Value::from(attachment));
    out
}

pub fn vehicle_display_name(vehicle_dir: &str) -> String {
    let stripped = strip_vehicle_prefix(vehicle_dir);
    stripped.replace('_', " ").trim().to_string()
}

pub fn strip_vehicle_prefix(vehicle_dir: &str) -> &str {
    // Matches ^[A-Z][A-Za-z]*\d+_
    let bytes = vehicle_dir.as_bytes();
    if bytes.is_empty() || !bytes[0].is_ascii_uppercase() {
        return vehicle_dir;
    }
    let mut i = 1;
    while i < bytes.len() && bytes[i].is_ascii_alphabetic() {
        i += 1;
    }
    let digit_start = i;
    while i < bytes.len() && bytes[i].is_ascii_digit() {
        i += 1;
    }
    if i > digit_start && i < bytes.len() && bytes[i] == b'_' {
        &vehicle_dir[i + 1..]
    } else {
        vehicle_dir
    }
}

pub fn is_valid_vehicle_dir(vehicle_dir: &str) -> bool {
    strip_vehicle_prefix(vehicle_dir).len() < vehicle_dir.len()
}

pub fn tank_key_for(entry: &Map<String, Value>) -> String {
    if let Some(k) = entry.get("key").and_then(|v| v.as_str()) {
        if !k.is_empty() {
            return k.to_string();
        }
    }
    let vdir = entry
        .get("vehicle_dir")
        .and_then(|v| v.as_str())
        .unwrap_or("");
    vehicle_display_name(vdir).to_lowercase().replace(' ', "_")
}

fn is_windows_device_name(stem: &str) -> bool {
    let up = stem.trim_end_matches(' ').to_ascii_uppercase();
    if matches!(
        up.as_str(),
        "CON" | "PRN" | "AUX" | "NUL" | "CONIN$" | "CONOUT$"
    ) {
        return true;
    }
    for prefix in ["COM", "LPT"] {
        if let Some(rest) = up.strip_prefix(prefix) {
            let mut chars = rest.chars();
            if let (Some(c), None) = (chars.next(), chars.next()) {
                if matches!(c, '1'..='9' | '\u{00b9}' | '\u{00b2}' | '\u{00b3}') {
                    return true;
                }
            }
        }
    }
    false
}

pub fn validate_wotmod_name(name: &str) -> Result<String, String> {
    if name.is_empty() {
        return Err("Package name must be a .wotmod file name".into());
    }
    let lower = name.to_ascii_lowercase();
    let stem = lower.strip_suffix(".wotmod").unwrap_or("");
    if stem.trim_matches(|c| c == ' ' || c == '.').is_empty()
        || name.encode_utf16().count() * 2 > 510
        || name != name.trim()
        || name
            .chars()
            .any(|c| (c as u32) < 32 || "<>:\"/\\|?*".contains(c))
        || is_windows_device_name(name.split('.').next().unwrap_or(""))
    {
        return Err(format!("Invalid package file name: {name:?}"));
    }
    Ok(name.to_string())
}

pub fn tank_wotmod_name(key: &str) -> Result<String, String> {
    validate_wotmod_name(&format!("wotgim_tank_{key}.wotmod"))
}

pub fn normalize_tank_wotmod(key: &str, raw: Option<&str>) -> Result<String, String> {
    let legacy = format!("{key}_4k.wotmod");
    match raw {
        None | Some("") => tank_wotmod_name(key),
        Some(r) if r.eq_ignore_ascii_case(&legacy) => tank_wotmod_name(key),
        Some(r) => {
            let valid = validate_wotmod_name(r)?;
            let low = valid.to_ascii_lowercase();
            if reserved_wotmods_lower().contains(&low) {
                return Err(format!(
                    "Vehicle {key} can't use the package name {valid}: WOT G.I.M uses it"
                ));
            }
            Ok(valid)
        }
    }
}

pub fn tank_package_names(tanks: &[Value]) -> Result<HashMap<String, String>, String> {
    let mut names = HashMap::new();
    let mut owners: HashMap<String, String> = HashMap::new();
    for item in tanks {
        let Some(entry) = item.as_object() else {
            continue;
        };
        let key = tank_key_for(entry);
        if names.contains_key(&key) {
            return Err(format!("Duplicate tank key: {key}"));
        }
        let raw_w = entry.get("wotmod").and_then(|v| v.as_str());
        let name = normalize_tank_wotmod(&key, raw_w)?;
        let folded = name.to_ascii_lowercase();
        if let Some(prev) = owners.get(&folded) {
            return Err(format!(
                "Vehicles {prev} and {key} would both use the package {name}"
            ));
        }
        owners.insert(folded, key.clone());
        names.insert(key, name);
    }
    Ok(names)
}

/// Produce canonical JSON matching Python's `json.dumps(obj, sort_keys=True, separators=(",", ":"))`
/// so SHA-256 config revisions match Python byte-for-byte.
pub fn canonical_json_string(value: &Value) -> String {
    let mut out = String::new();
    write_canonical_json(value, &mut out);
    out
}

fn write_canonical_json(value: &Value, out: &mut String) {
    match value {
        Value::Null => out.push_str("null"),
        Value::Bool(b) => out.push_str(if *b { "true" } else { "false" }),
        Value::Number(n) => out.push_str(&n.to_string()),
        Value::String(s) => {
            // Python json.dumps default ensure_ascii=True escapes non-ASCII as \uXXXX.
            out.push('"');
            for ch in s.chars() {
                match ch {
                    '"' => out.push_str("\\\""),
                    '\\' => out.push_str("\\\\"),
                    '\x08' => out.push_str("\\b"),
                    '\x0c' => out.push_str("\\f"),
                    '\n' => out.push_str("\\n"),
                    '\r' => out.push_str("\\r"),
                    '\t' => out.push_str("\\t"),
                    c if (c as u32) < 0x20 => {
                        out.push_str(&format!("\\u{:04x}", c as u32));
                    }
                    c if (c as u32) > 0x7F => {
                        let mut buf = [0u16; 2];
                        for unit in c.encode_utf16(&mut buf) {
                            out.push_str(&format!("\\u{:04x}", unit));
                        }
                    }
                    c => out.push(c),
                }
            }
            out.push('"');
        }
        Value::Array(arr) => {
            out.push('[');
            for (i, item) in arr.iter().enumerate() {
                if i > 0 {
                    out.push(',');
                }
                write_canonical_json(item, out);
            }
            out.push(']');
        }
        Value::Object(map) => {
            let sorted: BTreeMap<&String, &Value> = map.iter().collect();
            out.push('{');
            for (i, (k, v)) in sorted.into_iter().enumerate() {
                if i > 0 {
                    out.push(',');
                }
                write_canonical_json(&Value::String(k.clone()), out);
                out.push(':');
                write_canonical_json(v, out);
            }
            out.push('}');
        }
    }
}

pub fn config_revision(config: &Value) -> String {
    let canonical = canonical_json_string(config);
    let digest = Sha256::digest(canonical.as_bytes());
    hex_lower(&digest)
}

pub fn hex_lower(bytes: &[u8]) -> String {
    let mut s = String::with_capacity(bytes.len() * 2);
    for &b in bytes {
        use std::fmt::Write;
        let _ = write!(&mut s, "{b:02x}");
    }
    s
}

pub fn default_config() -> Value {
    json!({
        "schema_version": current_schema_version(),
        "game_dir": crate::paths::default_game_dir(),
        "profile": "enthusiast",
        "am_model": DEFAULT_AM_MODEL,
        "anm_model": DEFAULT_ANM_MODEL,
        "gpu_id": 0,
        "gpu_pinned": false,
        "e_cores_only": true,
        "upscale_mode": "ai",
        "compute_mode": "auto",
        "include_camos": true,
        "camo_mark_badges": false,
        "replay_cam_enabled": true,
        "defaults": normalize_defaults(None),
        "shadows": normalize_shadows(None),
        "paths": normalize_paths_value(None),
        "ui": normalize_ui_prefs_value(None),
        "tanks": [],
    })
}

pub fn normalize_upscaling(obj: &mut Map<String, Value>) {
    obj.remove("use_npu");
    let legacy_cpu = &config_texture_schema().legacy_cpu_compute_modes;
    let compute = match obj.get("compute_mode").and_then(Value::as_str) {
        Some(m) if legacy_cpu.iter().any(|x| x == m) => "cpu",
        Some("gpu") => "gpu",
        _ => "auto",
    };
    obj.insert("compute_mode".into(), json!(compute));
    let valid_upscale = &config_texture_schema().upscale_modes;
    if !obj
        .get("upscale_mode")
        .and_then(Value::as_str)
        .map(|m| valid_upscale.iter().any(|x| x == m))
        .unwrap_or(false)
    {
        obj.insert("upscale_mode".into(), json!("ai"));
    }
}

pub fn load_canonical_config_result(config_path: &Path) -> AppResult<Value> {
    crate::migrate::load_and_migrate_config(config_path, true)
}

pub fn load_canonical_config(config_path: &Path) -> Result<Value, String> {
    load_canonical_config_result(config_path).map_err(|e| e.message)
}

/// Writes `tmp` durably, then renames it over `dest`. A blocked rename is retried
/// briefly and then reported: copying over `dest` could leave it half written.
pub(crate) fn write_then_rename(tmp: &Path, dest: &Path, bytes: &[u8]) -> std::io::Result<()> {
    let written = fs::File::create(tmp).and_then(|mut f| {
        f.write_all(bytes)?;
        f.sync_all()
    });
    if let Err(err) = written {
        let _ = fs::remove_file(tmp);
        return Err(err);
    }
    let mut result = fs::rename(tmp, dest);
    for _ in 0..10 {
        if result.is_ok() || !tmp.exists() {
            break;
        }
        std::thread::sleep(std::time::Duration::from_millis(50));
        result = fs::rename(tmp, dest);
    }
    if result.is_err() {
        let _ = fs::remove_file(tmp);
    }
    result
}

pub fn save_config_atomic(config_path: &Path, cfg: &Value) -> Result<(), String> {
    if let Some(parent) = config_path.parent() {
        fs::create_dir_all(parent)
            .map_err(|e| format!("Could not create config directory: {e}"))?;
    }
    let serialized = serde_json::to_string_pretty(cfg)
        .map_err(|e| format!("Could not serialize config: {e}"))?;
    let tmp = config_path.with_extension(format!("json.{}.tmp", std::process::id()));
    write_then_rename(&tmp, config_path, serialized.as_bytes())
        .map_err(|e| format!("Could not save config to {}: {e}", config_path.display()))?;
    Ok(())
}

/// The settings WOT G.I.M Lite has controls for. Both editions use the same config.json.
const LITE_KEYS: &[&str] = &["game_dir", "profile", "replay_cam_enabled", "shadows", "ui"];

/// Save settings changed in the app. Lite writes only `LITE_KEYS` and leaves everything else as the
/// file has it: the full app's tanks, camouflages, upscaling and folders, and keys it doesn't know.
pub fn save_edition_config(config_path: &Path, cfg: &Value, app_root: &Path) -> Result<(), String> {
    if !is_lite(app_root) || !config_path.is_file() {
        return save_config_atomic(config_path, cfg);
    }
    let raw = fs::read_to_string(config_path).map_err(|e| format!("Could not read config: {e}"))?;
    let mut kept: Map<String, Value> = serde_json::from_str(raw.trim_start_matches('\u{feff}'))
        .map_err(|e| format!("Could not read config: {e}"))?;
    for key in LITE_KEYS {
        if let Some(value) = cfg.get(*key) {
            kept.insert((*key).into(), value.clone());
        }
    }
    save_config_atomic(config_path, &Value::Object(kept))
}

pub fn effective_tank_am_scale(tank: &Map<String, Value>, cfg: &Value) -> i64 {
    if let Some(v) = tank.get("am_scale").and_then(|v| v.as_i64()) {
        if v == 2 || v == 4 {
            return v;
        }
    }
    cfg.get("defaults")
        .and_then(|d| d.get("tank_am_scale"))
        .and_then(|v| v.as_i64())
        .filter(|&v| v == 2 || v == 4)
        .unwrap_or(4)
}

pub fn effective_tank_anm_scale(tank: &Map<String, Value>, cfg: &Value) -> i64 {
    if let Some(v) = tank.get("anm_scale").and_then(|v| v.as_i64()) {
        if v == 1 || v == 2 || v == 4 {
            return v;
        }
    }
    cfg.get("defaults")
        .and_then(|d| d.get("tank_anm_scale"))
        .and_then(|v| v.as_i64())
        .filter(|&v| v == 1 || v == 2 || v == 4)
        .unwrap_or(2)
}

pub fn effective_camo_scale(cfg: &Value) -> i64 {
    if let Some(v) = cfg.get("camo_scale").and_then(|v| v.as_i64()) {
        if v == 2 || v == 4 {
            return v;
        }
    }
    cfg.get("defaults")
        .and_then(|d| d.get("camo_scale"))
        .and_then(|v| v.as_i64())
        .filter(|&v| v == 2 || v == 4)
        .unwrap_or(4)
}

/// Used when config.json has no `camo_textures` key. Mirrors CAMO_SPECS in
/// textures/scripts/wot_common.py (parity test below), in sorted order.
const DEFAULT_CAMO_PATHS: [&str; 12] = [
    "vehicles/german/Camouflage/Bovington_camo.dds",
    "vehicles/russian/Camouflage/bovington.dds",
    "vehicles/russian/Camouflage/bp2025_3dstyles.dds",
    "vehicles/russian/Camouflage/generic_custom_look_3_01.dds",
    "vehicles/russian/Camouflage/generic_custom_look_3_02.dds",
    "vehicles/russian/Camouflage/generic_custom_look_3_03.dds",
    "vehicles/russian/Camouflage/lunar_NY.dds",
    "vehicles/russian/Camouflage/mapbox_2022.dds",
    "vehicles/russian/Camouflage/mapbox_2023.dds",
    "vehicles/russian/Camouflage/mapbox_desert.dds",
    "vehicles/russian/Camouflage/mapbox_summer.dds",
    "vehicles/russian/Camouflage/mapbox_winter.dds",
];

pub fn selected_camo_paths(cfg: &Value) -> Vec<String> {
    if let Some(arr) = cfg.get("camo_textures").and_then(|v| v.as_array()) {
        let mut set: Vec<String> = arr
            .iter()
            .filter_map(|v| v.as_str().map(|s| s.to_string()))
            .collect();
        set.sort();
        set.dedup();
        return set;
    }
    DEFAULT_CAMO_PATHS.iter().map(|s| s.to_string()).collect()
}

pub fn selected_attachment_ids(cfg: &Value) -> Vec<i64> {
    let mut ids: Vec<i64> = cfg
        .get("attachment_ids")
        .and_then(|v| v.as_array())
        .map(|arr| {
            arr.iter()
                .filter_map(|v| v.as_i64())
                .filter(|&id| id > 0 && id <= i32::MAX as i64)
                .collect()
        })
        .unwrap_or_default();
    ids.sort_unstable();
    ids.dedup();
    ids
}

pub fn validate_and_normalize_config(cfg_data: &mut Value, current: &Value) -> Result<(), String> {
    let obj = cfg_data
        .as_object_mut()
        .ok_or_else(|| "Expected a config object".to_string())?;

    if obj.contains_key("upscale_mode") && !matches!(obj["upscale_mode"].as_str(), Some("ai" | "light" | "fast")) {
        return Err("Invalid upscaling mode".into());
    }
    normalize_upscaling(obj);
    if !obj.get("game_dir").map(|v| v.is_string()).unwrap_or(false) {
        return Err("Game directory must be a string".into());
    }
    for key in [
        "e_cores_only",
        "include_camos",
        "camo_mark_badges",
        "replay_cam_enabled",
    ] {
        if let Some(v) = obj.get(key) {
            if !v.is_boolean() {
                return Err(format!("Invalid configuration setting: {key}"));
            }
        }
    }
    if let Some(sh) = obj.get("shadows") {
        if !sh.is_object() {
            return Err("Shadows must be an object".into());
        }
    }

    {
        let tanks = obj
            .get_mut("tanks")
            .and_then(|v| v.as_array_mut())
            .ok_or_else(|| "Tanks must be a list of objects".to_string())?;
        let mut seen_keys = HashSet::new();
        for item in tanks.iter_mut() {
            let entry = item
                .as_object_mut()
                .ok_or_else(|| "Tanks must be a list of objects".to_string())?;
            if let Some(k) = entry.get("key").filter(|v| !v.is_null()) {
                let ks = k
                    .as_str()
                    .map(|s| s.to_string())
                    .unwrap_or_else(|| k.to_string());
                if !seen_keys.insert(ks.clone()) {
                    return Err(format!("Duplicate tank key: {ks}"));
                }
            }
            if let Some(v) = entry.get("am_scale").cloned() {
                if v.is_null() {
                    entry.remove("am_scale");
                } else if v.as_i64().filter(|&n| n == 2 || n == 4).is_none() || v.is_boolean() {
                    return Err("Tank AM scale must be Default, 2×, or 4×".into());
                }
            }
            if let Some(v) = entry.get("anm_scale").cloned() {
                if v.is_null() {
                    entry.remove("anm_scale");
                } else if v.as_i64().filter(|&n| n == 1 || n == 2 || n == 4).is_none()
                    || v.is_boolean()
                {
                    return Err("Tank ANM scale must be Default, 1×, 2×, or 4×".into());
                }
            }
        }
        tank_package_names(tanks)?;
    }

    if let Some(raw_defs) = obj.get("defaults") {
        let map = raw_defs
            .as_object()
            .ok_or_else(|| "Defaults must be an object".to_string())?;
        for (k, allowed) in [
            ("tank_am_scale", &[2i64, 4][..]),
            ("tank_anm_scale", &[1i64, 2, 4][..]),
            ("camo_scale", &[2i64, 4][..]),
            ("attachment_scale", &[2i64, 4][..]),
        ] {
            if let Some(v) = map.get(k) {
                if v.is_boolean() || v.as_i64().map(|n| !allowed.contains(&n)).unwrap_or(true) {
                    return Err(format!("Invalid default scale for {k}"));
                }
            }
        }
        let norm = normalize_defaults(Some(raw_defs));
        obj.insert("defaults".into(), Value::Object(norm));
    } else {
        obj.insert(
            "defaults".into(),
            Value::Object(normalize_defaults(current.get("defaults"))),
        );
    }

    if let Some(ids_val) = obj.get("attachment_ids") {
        let arr = ids_val
            .as_array()
            .ok_or_else(|| "Attachment IDs must be positive integers".to_string())?;
        let mut ids = Vec::with_capacity(arr.len());
        for v in arr {
            if v.is_boolean() {
                return Err("Attachment IDs must be positive integers".into());
            }
            let Some(n) = v.as_i64() else {
                return Err("Attachment IDs must be positive integers".into());
            };
            if n <= 0 || n > i32::MAX as i64 {
                return Err("Attachment IDs must be positive integers".into());
            }
            ids.push(n);
        }
        ids.sort_unstable();
        ids.dedup();
        obj.insert(
            "attachment_ids".into(),
            Value::Array(ids.into_iter().map(Value::from).collect()),
        );
    }

    if let Some(c_s) = obj.get("camo_scale").cloned() {
        if c_s.is_null() {
            obj.remove("camo_scale");
        } else if c_s.is_boolean() || c_s.as_i64().filter(|&n| n == 2 || n == 4).is_none() {
            return Err("Camo scale must be Default, 2×, or 4×".into());
        }
    }

    obj.insert("am_model".into(), Value::String(DEFAULT_AM_MODEL.into()));
    obj.insert("anm_model".into(), Value::String(DEFAULT_ANM_MODEL.into()));

    // Checked as sent: normalize_shadows repairs what an old or hand-edited file holds, not what is being saved.
    for opt in &graphics_schema().options {
        let Some(value) = obj.get("shadows").and_then(|s| s.get(&opt.key)) else { continue };
        let valid = match opt.kind.as_str() {
            "int" => value.as_i64().is_some_and(|n| opt.allowed_values.contains(&n)),
            _ => value.is_boolean(),
        };
        if !valid {
            return Err(match opt.key.as_str() {
                "atlas_scale" => "Atlas scale must be 2, 3, or 4".into(),
                key => format!("Invalid shadow setting: {key}"),
            });
        }
    }
    let shadows = normalize_shadows(obj.get("shadows"));
    obj.insert("shadows".into(), Value::Object(shadows));

    if let Some(p) = obj.get("paths") {
        if !p.is_object() {
            return Err("Paths must be an object".into());
        }
        let norm = normalize_paths_value(Some(p));
        obj.insert("paths".into(), Value::Object(norm));
    } else if let Some(cur_p) = current.get("paths") {
        obj.insert(
            "paths".into(),
            Value::Object(normalize_paths_value(Some(cur_p))),
        );
    }

    if let Some(u) = obj.get("ui") {
        let Some(u_obj) = u.as_object() else {
            return Err("UI preferences must be an object".into());
        };
        if let Some(dm) = u_obj.get("developer_mode") {
            if !dm.is_boolean() && !dm.is_null() {
                return Err("Invalid configuration setting: ui.developer_mode".into());
            }
        }
        let norm = normalize_ui_prefs_value(Some(u));
        obj.insert("ui".into(), Value::Object(norm));
    } else if let Some(cur_u) = current.get("ui") {
        obj.insert(
            "ui".into(),
            Value::Object(normalize_ui_prefs_value(Some(cur_u))),
        );
    }

    if let Some(auto_val) = obj.get("automation") {
        let Some(a_obj) = auto_val.as_object() else {
            return Err("Automation preferences must be an object".into());
        };
        if let Some(m) = a_obj.get("mode") {
            if !matches!(m.as_str(), Some("manual" | "prepare" | "auto")) {
                return Err("Automation mode must be manual, prepare, or auto".into());
            }
        }
        if let Some(p) = a_obj.get("new_vehicle_policy") {
            if !matches!(p.as_str(), Some("ask" | "enable" | "skip")) {
                return Err("New vehicle policy must be ask, enable, or skip".into());
            }
        }
        if let Some(n) = a_obj.get("notifications") {
            if !n.is_boolean() {
                return Err("Invalid configuration setting: automation.notifications".into());
            }
        }
        let norm = crate::accounts::normalize_automation_prefs(Some(auto_val));
        obj.insert("automation".into(), Value::Object(norm));
    } else if let Some(cur_a) = current.get("automation") {
        let norm = crate::accounts::normalize_automation_prefs(Some(cur_a));
        obj.insert("automation".into(), Value::Object(norm));
    }

    if let Some(camo_arr) = obj.get("camo_textures") {
        let arr = camo_arr
            .as_array()
            .ok_or_else(|| "A list of texture paths is required".to_string())?;
        let mut sorted: Vec<String> = Vec::with_capacity(arr.len());
        for entry in arr {
            let s = entry
                .as_str()
                .ok_or_else(|| "A list of texture paths is required".to_string())?;
            sorted.push(s.to_string());
        }
        sorted.sort();
        sorted.dedup();
        obj.insert(
            "camo_textures".into(),
            Value::Array(sorted.into_iter().map(Value::String).collect()),
        );
    }

    obj.insert("schema_version".into(), json!(current_schema_version()));
    obj.remove("mark_badges");
    Ok(())
}

const PATCH_SCALAR_KEYS: &[&str] = &[
    "game_dir",
    "profile",
    "gpu_id",
    "gpu_pinned",
    "e_cores_only",
    "upscale_mode",
    "compute_mode",
    "include_camos",
    "camo_mark_badges",
    "replay_cam_enabled",
    "camo_textures",
    "camo_scale",
    "attachment_ids",
];
const PATCH_DICT_KEYS: &[&str] = &["shadows", "defaults", "paths", "ui", "automation"];

fn patch_label(path: &str) -> String {
    match path {
        "game_dir" => "Game folder".into(),
        "profile" => "VRAM streaming profile".into(),
        "gpu_id" | "gpu_pinned" => "GPU adapter".into(),
        "e_cores_only" => "E-cores only".into(),
        "upscale_mode" => "Upscaling mode".into(),
        "compute_mode" => "Compute mode".into(),
        "include_camos" => "Include camouflages".into(),
        "camo_mark_badges" => "Camouflage watermark badges".into(),
        "replay_cam_enabled" => "Camera Studio Mod".into(),
        "camo_textures" => "Camouflage selection".into(),
        "camo_scale" => "Camouflage upscale factor".into(),
        "attachment_ids" => "3D attachments".into(),
        "defaults.tank_am_scale" => "Default tank AM scale".into(),
        "defaults.tank_anm_scale" => "Default tank ANM scale".into(),
        "defaults.camo_scale" => "Default camo scale".into(),
        "defaults.attachment_scale" => "Default 3D attachment scale".into(),
        "ui.developer_mode" => "Developer mode".into(),
        other => {
            if let Some((sec, sub)) = other.split_once('.') {
                format!("{}: {}", title_word(sec), title_words(sub))
            } else {
                title_words(other)
            }
        }
    }
}

fn title_word(s: &str) -> String {
    let mut chars = s.chars();
    match chars.next() {
        None => String::new(),
        Some(c) => c.to_uppercase().collect::<String>() + chars.as_str(),
    }
}

fn title_words(s: &str) -> String {
    s.split('_').map(title_word).collect::<Vec<_>>().join(" ")
}

fn normalize_cmp_value(key: &str, val: Option<&Value>) -> Value {
    let Some(v) = val else {
        return Value::Null;
    };
    if matches!(
        key,
        "camo_textures" | "attachment_ids" | "include_skins_chassis"
    ) {
        if let Some(arr) = v.as_array() {
            if arr.iter().all(|x| x.is_string()) {
                let mut list: Vec<String> = arr
                    .iter()
                    .filter_map(|x| x.as_str().map(|s| s.to_string()))
                    .collect();
                list.sort();
                list.dedup();
                return Value::Array(list.into_iter().map(Value::String).collect());
            }
            if arr.iter().all(|x| x.is_i64()) {
                let mut list: Vec<i64> = arr.iter().filter_map(|x| x.as_i64()).collect();
                list.sort_unstable();
                list.dedup();
                return Value::Array(list.into_iter().map(Value::from).collect());
            }
        }
    }
    v.clone()
}

fn patch_values_equal(key: &str, a: Option<&Value>, b: Option<&Value>) -> bool {
    normalize_cmp_value(key, a) == normalize_cmp_value(key, b)
}

fn tank_maps_equal(a: &Map<String, Value>, b: &Map<String, Value>) -> bool {
    let mut keys: HashSet<&String> = a.keys().collect();
    keys.extend(b.keys());
    keys.into_iter()
        .all(|k| patch_values_equal(k, a.get(k), b.get(k)))
}

pub struct MergeResult {
    pub candidate: Value,
    pub conflicts: Vec<Value>,
    pub camos_touched: bool,
    pub diverged: bool,
}

/// Stateless 3-way merge of a `PATCH /api/config` payload onto disk config.
pub fn merge_config_patch(disk: &Value, payload: &Value) -> Result<MergeResult, String> {
    let pobj = payload
        .as_object()
        .ok_or_else(|| "Expected a JSON object".to_string())?;
    let base_rev = pobj
        .get("base_revision")
        .and_then(|v| v.as_str())
        .filter(|s| !s.is_empty())
        .ok_or_else(|| "base_revision is required".to_string())?;

    let empty_obj = Map::new();
    let base = match pobj.get("base") {
        None => &empty_obj,
        Some(v) => v
            .as_object()
            .ok_or_else(|| "base must be an object".to_string())?,
    };
    let patch = match pobj.get("patch") {
        None => &empty_obj,
        Some(v) => v
            .as_object()
            .ok_or_else(|| "patch must be an object".to_string())?,
    };
    let tanks_patch = match pobj.get("tanks_patch") {
        None => &empty_obj,
        Some(v) => v
            .as_object()
            .ok_or_else(|| "tanks_patch must be an object".to_string())?,
    };
    for (k, v) in tanks_patch {
        if k.is_empty() || !v.is_object() {
            return Err("Invalid tanks_patch entry".into());
        }
    }
    let empty_arr = Vec::new();
    let tanks_add = match pobj.get("tanks_add") {
        None => &empty_arr,
        Some(v) => {
            let a = v
                .as_array()
                .ok_or_else(|| "tanks_add must be a list of objects".to_string())?;
            if a.iter().any(|item| !item.is_object()) {
                return Err("tanks_add must be a list of objects".into());
            }
            a
        }
    };
    let tanks_remove = match pobj.get("tanks_remove") {
        None => &empty_arr,
        Some(v) => {
            let a = v
                .as_array()
                .ok_or_else(|| "tanks_remove must be a list of tank keys".to_string())?;
            if a.iter().any(|x| x.as_str().map(|s| s.is_empty()).unwrap_or(true)) {
                return Err("tanks_remove must be a list of tank keys".into());
            }
            a
        }
    };
    let force_raw = match pobj.get("force") {
        None => false,
        Some(v) => v
            .as_bool()
            .ok_or_else(|| "force must be a boolean".to_string())?,
    };

    let disk_rev = config_revision(disk);
    let diverged = base_rev != disk_rev;
    let force = force_raw && !diverged;

    let mut candidate = disk.clone();
    let cand_obj = candidate
        .as_object_mut()
        .ok_or_else(|| "Disk config must be an object".to_string())?;
    let disk_obj = disk
        .as_object()
        .ok_or_else(|| "Disk config must be an object".to_string())?;
    let mut conflicts: Vec<Value> = Vec::new();

    for (k, new_val) in patch {
        if PATCH_SCALAR_KEYS.contains(&k.as_str()) {
            if diverged {
                let disk_val = disk_obj.get(k);
                let base_val = base.get(k);
                if !patch_values_equal(k, disk_val, base_val)
                    && !patch_values_equal(k, disk_val, Some(new_val))
                {
                    conflicts.push(json!({
                        "path": k,
                        "label": patch_label(k),
                        "yours": new_val,
                        "disk": disk_val.cloned().unwrap_or(Value::Null),
                    }));
                }
            }
            if k == "camo_scale" && new_val.is_null() {
                cand_obj.remove("camo_scale");
            } else {
                cand_obj.insert(k.clone(), new_val.clone());
            }
        } else if PATCH_DICT_KEYS.contains(&k.as_str()) {
            let sub_patch = new_val
                .as_object()
                .ok_or_else(|| format!("{k} patch must be an object"))?;
            let disk_sub = disk_obj
                .get(k)
                .and_then(|v| v.as_object())
                .unwrap_or(&empty_obj);
            let base_sub = base
                .get(k)
                .and_then(|v| v.as_object())
                .unwrap_or(&empty_obj);
            if !cand_obj.get(k).map(|v| v.is_object()).unwrap_or(false) {
                cand_obj.insert(k.clone(), Value::Object(Map::new()));
            }
            let cand_sub = cand_obj
                .get_mut(k)
                .and_then(|v| v.as_object_mut())
                .ok_or_else(|| format!("Config field '{k}' must be an object"))?;
            for (sub_k, new_sub_v) in sub_patch {
                if diverged {
                    let disk_v = disk_sub.get(sub_k);
                    let base_v = base_sub.get(sub_k);
                    let field_path = format!("{k}.{sub_k}");
                    if !patch_values_equal(&field_path, disk_v, base_v)
                        && !patch_values_equal(&field_path, disk_v, Some(new_sub_v))
                    {
                        conflicts.push(json!({
                            "path": field_path,
                            "label": patch_label(&field_path),
                            "yours": new_sub_v,
                            "disk": disk_v.cloned().unwrap_or(Value::Null),
                        }));
                    }
                }
                cand_sub.insert(sub_k.clone(), new_sub_v.clone());
            }
        } else {
            return Err(format!("Unsupported patch key: {k}"));
        }
    }

    let disk_tanks = disk_obj
        .get("tanks")
        .and_then(|v| v.as_array())
        .unwrap_or(&empty_arr);
    let mut disk_by_key: HashMap<String, &Map<String, Value>> = HashMap::new();
    for t in disk_tanks {
        if let Some(m) = t.as_object() {
            if let Some(k) = m.get("key").and_then(|v| v.as_str()) {
                disk_by_key.insert(k.to_string(), m);
            }
        }
    }

    let mut base_by_key: HashMap<String, &Map<String, Value>> = HashMap::new();
    if let Some(tbk) = base.get("tanks_by_key") {
        let m = tbk
            .as_object()
            .ok_or_else(|| "base.tanks_by_key must be an object".to_string())?;
        for (k, v) in m {
            if let Some(tm) = v.as_object() {
                base_by_key.insert(k.clone(), tm);
            }
        }
    } else if let Some(bt) = base.get("tanks") {
        let arr = bt
            .as_array()
            .ok_or_else(|| "base.tanks must be a list".to_string())?;
        for t in arr {
            if let Some(tm) = t.as_object() {
                if let Some(k) = tm.get("key").and_then(|v| v.as_str()) {
                    base_by_key.insert(k.to_string(), tm);
                }
            }
        }
    }

    if !cand_obj.get("tanks").map(|v| v.is_array()).unwrap_or(false) {
        cand_obj.insert("tanks".into(), Value::Array(Vec::new()));
    }
    let cand_tanks = cand_obj
        .get_mut("tanks")
        .and_then(|v| v.as_array_mut())
        .ok_or_else(|| "Config field 'tanks' must be a list".to_string())?;

    for (key, fields_val) in tanks_patch {
        let fields = fields_val
            .as_object()
            .ok_or_else(|| format!("tanks_patch.{key} must be an object"))?;
        let Some(&disk_tank) = disk_by_key.get(key) else {
            if diverged || force {
                conflicts.push(json!({
                    "path": format!("tanks.{key}"),
                    "label": format!("Vehicle {key}"),
                    "yours": fields_val,
                    "disk": Value::Null,
                }));
                continue;
            }
            return Err(format!("Unknown tank key: {key}"));
        };
        let base_tank = base_by_key.get(key).copied().unwrap_or(&empty_obj);
        if let Some(cand_tank) = cand_tanks.iter_mut().find_map(|t| {
            let m = t.as_object_mut()?;
            if m.get("key").and_then(|v| v.as_str()) == Some(key.as_str()) {
                Some(m)
            } else {
                None
            }
        }) {
            for (fk, fv) in fields {
                if diverged {
                    let disk_v = disk_tank.get(fk);
                    let base_v = base_tank.get(fk);
                    if !patch_values_equal(fk, disk_v, base_v)
                        && !patch_values_equal(fk, disk_v, Some(fv))
                    {
                        conflicts.push(json!({
                            "path": format!("tanks.{key}.{fk}"),
                            "label": format!("Vehicle {key}: {fk}"),
                            "yours": fv,
                            "disk": disk_v.cloned().unwrap_or(Value::Null),
                        }));
                    }
                }
                if (fk == "am_scale" || fk == "anm_scale") && fv.is_null() {
                    cand_tank.remove(fk);
                } else {
                    cand_tank.insert(fk.clone(), fv.clone());
                }
            }
        }
    }

    for added in tanks_add {
        let added_map = added
            .as_object()
            .ok_or_else(|| "Added tank must be an object".to_string())?;
        let key = added_map
            .get("key")
            .and_then(|v| v.as_str())
            .filter(|s| !s.is_empty())
            .ok_or_else(|| "Added tank must have a string key".to_string())?;
        if let Some(&disk_tank) = disk_by_key.get(key) {
            if !tank_maps_equal(disk_tank, added_map) && !force {
                conflicts.push(json!({
                    "path": format!("tanks.{key}"),
                    "label": format!("Vehicle {key}"),
                    "yours": added,
                    "disk": Value::Object(disk_tank.clone()),
                }));
                continue;
            }
            if let Some(slot) = cand_tanks.iter_mut().find(|t| {
                t.as_object()
                    .and_then(|m| m.get("key"))
                    .and_then(|v| v.as_str())
                    == Some(key)
            }) {
                *slot = added.clone();
            }
        } else {
            let already = cand_tanks.iter().any(|t| {
                t.as_object()
                    .and_then(|m| m.get("key"))
                    .and_then(|v| v.as_str())
                    == Some(key)
            });
            if already {
                return Err(format!("Duplicate tank key: {key}"));
            }
            cand_tanks.push(added.clone());
        }
    }

    let mut remove_set = HashSet::new();
    for key_val in tanks_remove {
        let key = key_val
            .as_str()
            .ok_or_else(|| "Removed tank key must be a string".to_string())?;
        if let Some(&disk_tank) = disk_by_key.get(key) {
            if diverged {
                let base_tank = base_by_key.get(key).copied();
                if base_tank.map(|bt| !tank_maps_equal(disk_tank, bt)).unwrap_or(true) {
                    conflicts.push(json!({
                        "path": format!("tanks.{key}"),
                        "label": format!("Vehicle {key}"),
                        "yours": Value::Null,
                        "disk": Value::Object(disk_tank.clone()),
                    }));
                    continue;
                }
            }
            remove_set.insert(key.to_string());
        }
    }
    if !remove_set.is_empty() {
        cand_tanks.retain(|t| {
            t.as_object()
                .and_then(|m| m.get("key"))
                .and_then(|v| v.as_str())
                .map(|k| !remove_set.contains(k))
                .unwrap_or(true)
        });
    }

    let camos_touched = patch.contains_key("camo_textures")
        || patch.contains_key("camo_scale")
        || patch
            .get("defaults")
            .and_then(|v| v.as_object())
            .map(|d| d.contains_key("camo_scale"))
            .unwrap_or(false);

    Ok(MergeResult {
        candidate,
        conflicts,
        camos_touched,
        diverged,
    })
}

pub fn list_installed_models(app_root: &Path) -> Vec<String> {
    let mut all = Vec::new();
    if let Ok(entries) = fs::read_dir(app_root.join("tools").join("onnx_models")) {
        for entry in entries.flatten() {
            let path = entry.path();
            if path.extension().is_some_and(|e| e.eq_ignore_ascii_case("onnx"))
                && entry.metadata().is_ok_and(|m| m.is_file() && m.len() > 0)
            {
                if let Some(name) = path.file_stem().and_then(|s| s.to_str()) {
                    all.push(name.to_owned());
                }
            }
        }
    }
    all.sort();
    all
}

#[cfg(test)]
pub(crate) mod tests {
    use super::*;

    #[test]
    fn missing_camo_key_means_the_same_presets_as_python() {
        let python = include_str!("../../../../textures/scripts/wot_common.py");
        let specs = python.split_once("CAMO_SPECS: list").unwrap().1;
        let specs = specs.split_once("\n]").unwrap().0;
        let mut expected: Vec<String> = specs
            .lines()
            .filter_map(|l| l.trim().strip_prefix("(\"")?.split('"').next().map(str::to_string))
            .collect();
        expected.sort();
        assert_eq!(expected.len(), 12);
        assert_eq!(selected_camo_paths(&json!({})), expected);
        assert!(selected_camo_paths(&json!({"camo_textures": []})).is_empty());
    }

    /// Opens `path` so Windows refuses to rename it (or over it) but still allows writes.
    #[cfg(windows)]
    pub(crate) fn hold_against_rename(path: &Path) -> fs::File {
        use std::os::windows::fs::OpenOptionsExt;
        const SHARE_READ_WRITE: u32 = 3;
        fs::OpenOptions::new().read(true).share_mode(SHARE_READ_WRITE).open(path).unwrap()
    }

    #[cfg(windows)]
    #[test]
    fn a_failed_write_never_replaces_the_old_file() {
        let dir = std::env::temp_dir().join(format!("wotgim_failed_write_{}", std::process::id()));
        fs::create_dir_all(&dir).unwrap();
        let (tmp, dest) = (dir.join("c.tmp"), dir.join("c.json"));
        fs::write(&dest, "old").unwrap();
        // Another handle's lock lets the file be created but makes writing its contents fail.
        let locked = fs::File::create(&tmp).unwrap();
        locked.lock().unwrap();
        let result = write_then_rename(&tmp, &dest, b"new");
        let kept = fs::read_to_string(&dest);
        drop(locked);
        let _ = fs::remove_dir_all(&dir);
        assert!(result.is_err(), "a failed write must be reported");
        assert_eq!(kept.unwrap(), "old");
    }

    #[test]
    fn lite_saves_graphics_and_leaves_the_full_apps_settings_alone() {
        let dir = std::env::temp_dir().join(format!("wotgim-shared-{}", std::process::id()));
        fs::create_dir_all(&dir).unwrap();
        let path = dir.join("config.json");
        let marker = dir.join("EDITION");

        // Written by the full app, with values a normal save would tidy up or drop.
        let mut full = default_config();
        full["game_dir"] = json!("C:\\Games\\WoT");
        full["tanks"] = json!([{"key": "b_tank", "am_scale": null, "note": 1}, {"key": "a_tank", "enabled": false}]);
        full["camo_textures"] = json!(["z.dds", "a.dds", "a.dds"]);
        full["attachment_ids"] = json!([9, 3]);
        full["defaults"]["tank_am_scale"] = json!(2);
        full["upscale_mode"] = json!("light");
        full["paths"]["cache_dir"] = json!("E:\\cache");
        full["from_a_newer_version"] = json!({"keep": [1, 2]});
        save_config_atomic(&path, &full).unwrap();
        let before = fs::read_to_string(&path).unwrap();
        assert!(before.contains("\"dynamic_shadows\": true"));

        let save = |patch: Value| {
            let disk = load_canonical_config(&path).unwrap();
            let mut payload = patch;
            payload["base"] = disk.clone();
            payload["base_revision"] = json!(config_revision(&disk));
            let mut merged = merge_config_patch(&disk, &payload).unwrap();
            assert!(merged.conflicts.is_empty());
            validate_and_normalize_config(&mut merged.candidate, &disk).unwrap();
            save_edition_config(&path, &merged.candidate, &dir).unwrap();
            fs::read_to_string(&path).unwrap()
        };

        fs::write(&marker, "lite\n").unwrap();
        let expected = before.replace("\"dynamic_shadows\": true", "\"dynamic_shadows\": false");
        assert_eq!(save(json!({"patch": {"shadows": {"dynamic_shadows": false}}})), expected);
        // Even a request that names the full app's settings cannot change them from Lite.
        assert_eq!(save(json!({
            "patch": {"upscale_mode": "fast", "camo_textures": [], "include_camos": false,
                      "defaults": {"tank_am_scale": 4}, "paths": {"cache_dir": ""}},
            "tanks_remove": ["a_tank"],
        })), expected);

        fs::remove_file(&marker).unwrap();
        let read_back = load_canonical_config(&path).unwrap();
        assert_eq!(read_back["shadows"]["dynamic_shadows"], false);
        assert_eq!(read_back["tanks"], full["tanks"]);
        assert_eq!(read_back["camo_textures"], full["camo_textures"]);
        let saved_by_full = save(json!({"patch": {"upscale_mode": "ai"}}));
        fs::remove_dir_all(&dir).unwrap();
        assert!(saved_by_full.contains("\"upscale_mode\": \"ai\""));
        assert!(saved_by_full.contains("\"dynamic_shadows\": false"));
    }

    #[test]
    fn save_config_reports_a_blocked_rename_and_keeps_the_old_file() {
        let dir = std::env::temp_dir().join(format!("wotgim-atomic-{}", std::process::id()));
        fs::create_dir_all(&dir).unwrap();
        let path = dir.join("config.json");
        fs::write(&path, "old").unwrap();
        let held = hold_against_rename(&path);
        let blocked = save_config_atomic(&path, &json!({"a": 1}));
        let content = fs::read_to_string(&path).unwrap();
        // A short lock (antivirus, indexer) is retried.
        let release = std::thread::spawn(move || {
            std::thread::sleep(std::time::Duration::from_millis(120));
            drop(held);
        });
        let retried = save_config_atomic(&path, &json!({"a": 2}));
        release.join().unwrap();
        let entries = fs::read_dir(&dir).unwrap().count();
        fs::remove_dir_all(&dir).unwrap();
        assert!(blocked.is_err(), "blocked rename must fail, not copy over the file");
        assert_eq!(content, "old");
        assert!(retried.is_ok(), "{retried:?}");
        assert_eq!(entries, 1, "temp file left behind");
    }

    #[test]
    fn migrate_legacy_upscaling() {
        for (old, new) in [("auto-no-npu", "auto"), ("gpu+npu", "auto"), ("gpu+npu+cpu", "auto"),
                           ("gpu+cpu", "auto"), ("npu", "cpu"), ("npu+cpu", "cpu"), ("gpu", "gpu")] {
            let mut cfg = json!({"compute_mode": old, "use_npu": true});
            normalize_upscaling(cfg.as_object_mut().unwrap());
            assert_eq!(cfg, json!({"compute_mode":new, "upscale_mode":"ai"}));
        }
    }


    #[test]
    fn canonical_revision_matches_python() {
        let val = json!({"b": 1, "a": [true, "hi"], "c": {"z": 0, "y": "×"}});
        let s = canonical_json_string(&val);
        assert_eq!(s, r#"{"a":[true,"hi"],"b":1,"c":{"y":"\u00d7","z":0}}"#);
        let rev = config_revision(&val);
        assert_eq!(rev.len(), 64);
    }

    #[test]
    fn three_way_merge_detects_conflict_and_merges_non_conflicting() {
        let disk = json!({
            "game_dir": "C:\\Games\\WoT",
            "profile": "midrange",
            "tanks": [{"key": "e50m", "enabled": true}],
            "shadows": {"dynamic_shadows": true, "cpu_opt": true}
        });
        let base_cfg = json!({
            "game_dir": "C:\\Games\\WoT",
            "profile": "enthusiast",
            "tanks": [{"key": "e50m", "enabled": true}],
            "shadows": {"dynamic_shadows": true, "cpu_opt": true}
        });
        let base_rev = config_revision(&base_cfg);
        // Non-conflicting edit to shadows.cpu_opt
        let payload = json!({
            "base_revision": base_rev,
            "base": base_cfg,
            "patch": {"shadows": {"cpu_opt": false}}
        });
        let res = merge_config_patch(&disk, &payload).unwrap();
        assert!(res.diverged);
        assert!(res.conflicts.is_empty());
        assert_eq!(res.candidate["profile"], "midrange");
        assert_eq!(res.candidate["shadows"]["cpu_opt"], false);

        // Conflicting edit to profile
        let payload2 = json!({
            "base_revision": base_rev,
            "base": base_cfg,
            "patch": {"profile": "stock"}
        });
        let res2 = merge_config_patch(&disk, &payload2).unwrap();
        assert_eq!(res2.conflicts.len(), 1);
        assert_eq!(res2.conflicts[0]["path"], "profile");
    }

    #[test]
    fn wotmod_name_validation() {
        assert_eq!(
            normalize_tank_wotmod("e50m", None).unwrap(),
            "wotgim_tank_e50m.wotmod"
        );
        assert_eq!(
            normalize_tank_wotmod("e50m", Some("e50m_4k.wotmod")).unwrap(),
            "wotgim_tank_e50m.wotmod"
        );
        assert!(normalize_tank_wotmod("e50m", Some("zzz_wotgim_core.wotmod")).is_err());
        assert!(validate_wotmod_name("../evil.wotmod").is_err());
        assert!(validate_wotmod_name("CON.wotmod").is_err());
    }
}
