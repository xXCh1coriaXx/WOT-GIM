//! Ordered, idempotent configuration schema migrations with one-time backups.

use crate::config::{
    default_config, normalize_defaults, normalize_shadows, normalize_tank_wotmod,
    normalize_upscaling, save_config_atomic, tank_package_names, DEFAULT_AM_MODEL,
    DEFAULT_ANM_MODEL,
};
use crate::error::{AppError, AppResult, ErrorCode};
use crate::paths::{default_game_dir, normalize_paths_value, normalize_ui_prefs_value};
use crate::schema::current_schema_version;
use serde_json::{json, Value};
use std::fs;
use std::path::{Path, PathBuf};

fn migrate_v0_to_v1(raw: &Value) -> AppResult<Value> {
    let mut out = raw.clone();
    let obj = out
        .as_object_mut()
        .ok_or_else(|| AppError::validation("config.json must contain a JSON object"))?;

    obj.remove("mark_badges");
    normalize_upscaling(obj);

    let upscale_mode = obj
        .get("upscale_mode")
        .and_then(Value::as_str)
        .unwrap_or("ai")
        .to_string();
    let mut defs = normalize_defaults(obj.get("defaults"));
    if upscale_mode == "fast" {
        for key in ["tank_am_scale", "camo_scale"] {
            if obj.get("defaults").and_then(|d| d.get(key)).is_none() {
                defs.insert(key.into(), json!(2));
            }
        }
    }
    obj.insert("defaults".into(), Value::Object(defs));
    obj.insert("am_model".into(), Value::String(DEFAULT_AM_MODEL.into()));
    obj.insert("anm_model".into(), Value::String(DEFAULT_ANM_MODEL.into()));

    let sh = normalize_shadows(obj.get("shadows"));
    obj.insert("shadows".into(), Value::Object(sh));

    if !obj
        .get("game_dir")
        .and_then(Value::as_str)
        .map(|s| !s.is_empty())
        .unwrap_or(false)
    {
        obj.insert("game_dir".into(), Value::String(default_game_dir()));
    }
    if !obj
        .get("profile")
        .and_then(Value::as_str)
        .map(|s| !s.is_empty())
        .unwrap_or(false)
    {
        obj.insert("profile".into(), Value::String("stock".into()));
    }
    if obj.get("gpu_id").and_then(Value::as_i64).is_none() || obj.get("gpu_id").map(Value::is_boolean).unwrap_or(false) {
        obj.insert("gpu_id".into(), json!(0));
    }
    if !obj.get("e_cores_only").map(Value::is_boolean).unwrap_or(false) {
        obj.insert("e_cores_only".into(), Value::Bool(true));
    }
    if !obj.get("include_camos").map(Value::is_boolean).unwrap_or(false) {
        obj.insert("include_camos".into(), Value::Bool(true));
    }

    if let Some(tanks_arr) = obj.get("tanks").and_then(Value::as_array).cloned() {
        let mut norm_tanks = Vec::with_capacity(tanks_arr.len());
        for mut t in tanks_arr {
            if let Some(tm) = t.as_object_mut() {
                if let (Some(k), Some(raw_w)) = (
                    tm.get("key").and_then(Value::as_str).map(str::to_string),
                    tm.get("wotmod").and_then(Value::as_str).map(str::to_string),
                ) {
                    if !k.is_empty() {
                        let norm_w = normalize_tank_wotmod(&k, Some(&raw_w))
                            .map_err(AppError::validation)?;
                        tm.insert("wotmod".into(), Value::String(norm_w));
                    }
                }
            }
            norm_tanks.push(t);
        }
        tank_package_names(&norm_tanks).map_err(AppError::validation)?;
        obj.insert("tanks".into(), Value::Array(norm_tanks));
    } else {
        obj.insert("tanks".into(), Value::Array(Vec::new()));
    }

    if obj.contains_key("paths") {
        let paths = normalize_paths_value(obj.get("paths"));
        obj.insert("paths".into(), Value::Object(paths));
    }
    if obj.contains_key("ui") {
        let ui = normalize_ui_prefs_value(obj.get("ui"));
        obj.insert("ui".into(), Value::Object(ui));
    }

    obj.insert("schema_version".into(), json!(1));
    Ok(out)
}

/// Migrate a raw config JSON value to `current_schema_version()`.
/// Returns `(migrated_value, did_migrate, from_version)`.
pub fn migrate_config_value(raw: &Value) -> AppResult<(Value, bool, i64)> {
    let obj = raw
        .as_object()
        .ok_or_else(|| AppError::validation("config.json must contain a JSON object"))?;

    let from_version = match obj.get("schema_version") {
        None => 0i64,
        Some(v) => {
            if v.is_boolean() {
                return Err(AppError::validation(format!(
                    "Invalid config schema_version: {v}"
                )));
            }
            let Some(n) = v.as_i64() else {
                return Err(AppError::validation(format!(
                    "Invalid config schema_version: {v}"
                )));
            };
            if n < 0 {
                return Err(AppError::validation(format!(
                    "Invalid config schema_version: {n}"
                )));
            }
            n
        }
    };

    let target = current_schema_version();
    if from_version > target {
        return Err(AppError::new(
            ErrorCode::ConfigVersionUnsupported,
            format!(
                "Config schema_version {from_version} is newer than supported version {target}"
            ),
        )
        .with_details(json!({ "found": from_version, "supported": target })));
    }

    let mut cur = raw.clone();
    let mut did_migrate = false;
    let mut ver = from_version;
    while ver < target {
        cur = match ver {
            0 => migrate_v0_to_v1(&cur)?,
            other => {
                return Err(AppError::new(
                    ErrorCode::ConfigVersionUnsupported,
                    format!("No migration path from config schema_version {other}"),
                )
                .with_details(json!({ "found": other, "supported": target })));
            }
        };
        ver += 1;
        did_migrate = true;
    }

    if !did_migrate {
        cur = migrate_v0_to_v1(&cur)?;
    }

    Ok((cur, did_migrate, from_version))
}

fn backup_path_for(config_path: &Path, from_version: i64) -> PathBuf {
    let parent = config_path.parent().unwrap_or_else(|| Path::new("."));
    let stem = config_path
        .file_stem()
        .and_then(|s| s.to_str())
        .unwrap_or("config");
    parent.join(format!("{stem}.v{from_version}.bak.json"))
}

pub fn backup_config_file(config_path: &Path, from_version: i64) -> AppResult<Option<PathBuf>> {
    if !config_path.is_file() {
        return Ok(None);
    }
    let bak = backup_path_for(config_path, from_version);
    if bak.exists() {
        return Ok(Some(bak));
    }
    let raw = fs::read(config_path)?;
    let tmp = bak.with_extension(format!("tmp.{}", std::process::id()));
    fs::write(&tmp, &raw)?;
    if fs::rename(&tmp, &bak).is_err() {
        fs::copy(&tmp, &bak)?;
        let _ = fs::remove_file(&tmp);
    }
    Ok(Some(bak))
}

pub fn load_and_migrate_config(config_path: &Path, persist: bool) -> AppResult<Value> {
    if !config_path.is_file() {
        return Ok(default_config());
    }
    let raw = fs::read_to_string(config_path)
        .map_err(|e| AppError::io(format!("Failed to read {}: {e}", config_path.display())))?;
    let clean = raw.trim_start_matches('\u{feff}');
    let parsed: Value = serde_json::from_str(clean)
        .map_err(|e| AppError::validation(format!("Invalid JSON in {}: {e}", config_path.display())))?;
    let (migrated, did_migrate, from_ver) = migrate_config_value(&parsed)?;
    if did_migrate && persist {
        backup_config_file(config_path, from_ver)?;
        save_config_atomic(config_path, &migrated).map_err(AppError::io)?;
    }
    Ok(migrated)
}

#[cfg(test)]
mod tests {
    use super::*;

    struct TestDir(PathBuf);
    impl TestDir {
        fn new(name: &str) -> Self {
            let p = std::env::temp_dir().join(format!("wotgim_migrate_{name}_{}", std::process::id()));
            let _ = fs::remove_dir_all(&p);
            fs::create_dir_all(&p).unwrap();
            Self(p)
        }
        fn path(&self) -> &Path {
            &self.0
        }
    }
    impl Drop for TestDir {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    #[test]
    fn migrates_v0_to_v1_with_one_time_backup() {
        let dir = TestDir::new("v0_v1");
        let cfg_path = dir.path().join("config.json");
        let v0 = json!({
            "game_dir": "C:\\Games\\WoT",
            "use_npu": true,
            "compute_mode": "npu+cpu",
            "mark_badges": true,
            "shadows": { "dynamic_shadows": false }
        });
        fs::write(&cfg_path, serde_json::to_string_pretty(&v0).unwrap()).unwrap();

        let migrated = load_and_migrate_config(&cfg_path, true).unwrap();
        assert_eq!(migrated["schema_version"], 1);
        assert_eq!(migrated["compute_mode"], "cpu");
        assert!(migrated.get("use_npu").is_none());
        assert!(migrated.get("mark_badges").is_none());
        assert!(migrated.get("camo_textures").is_none());
        assert_eq!(migrated["shadows"]["screen_space_reflections"], false);

        for (ssr, v2, v3, atlas) in [
            (false, false, false, true),
            (true, false, true, true),
            (false, true, false, true),
            (false, false, true, true),
            (true, true, true, false),
        ] {
            let sh = normalize_shadows(Some(&json!({
                "screen_space_reflections": ssr, "ssr_v2": v2, "ssr_v3": v3, "universal_atlas": atlas
            })));
            assert_eq!(sh["screen_space_reflections"], (ssr || v2 || v3) && atlas);
            assert!(sh.get("ssr_v2").is_none());
            assert!(sh.get("ssr_v3").is_none());
        }

        let bak = dir.path().join("config.v0.bak.json");
        assert!(bak.is_file());
        let bak_raw: Value = serde_json::from_str(&fs::read_to_string(&bak).unwrap()).unwrap();
        assert!(bak_raw.get("schema_version").is_none());
    }

    #[test]
    fn rejects_future_schema_version() {
        let future = json!({ "schema_version": 99 });
        let err = migrate_config_value(&future).unwrap_err();
        assert_eq!(err.code, ErrorCode::ConfigVersionUnsupported);
        assert_eq!(err.http_status(), 422);
    }
}
