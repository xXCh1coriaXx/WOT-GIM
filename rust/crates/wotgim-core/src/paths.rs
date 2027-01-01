//! App roots, storage path resolution, gui_state.json persistence, WoT client path detection,
//! and Windows registry WoT installation discovery.

use serde::{Deserialize, Serialize};
use serde_json::{Map, Value};
use std::collections::{HashMap, HashSet};
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::{Mutex, OnceLock};
use std::time::UNIX_EPOCH;

pub const FALLBACK_GAME_DIR: &str = r"C:\Games\World_of_Tanks_EU";
pub const VALID_STARTUP_TABS: &[&str] = &["tanks", "vehicles", "shadows", "replays"];

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct StoragePaths {
    pub storage_root: String,
    pub custom_folders: bool,
    pub cache_dir: String,
    pub attachment_cache_dir: String,
    pub out_dir: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct DirUsage {
    pub path: String,
    pub realpath: String,
    pub exists: bool,
    pub is_link: bool,
    pub used_bytes: u64,
    pub file_count: u64,
    pub free_bytes: Option<u64>,
    pub drive: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ClientPaths {
    pub valid: bool,
    pub game_dir: String,
    pub version: String,
    pub mods_dir: String,
    pub packages: Vec<String>,
    pub source: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct WindowPlacement {
    pub x: i32,
    pub y: i32,
    pub width: u32,
    pub height: u32,
    pub maximized: bool,
    #[serde(default)]
    pub physical_outer: bool,
}

static GUI_STATE_LOCK: OnceLock<Mutex<()>> = OnceLock::new();

fn gui_state_lock() -> &'static Mutex<()> {
    GUI_STATE_LOCK.get_or_init(|| Mutex::new(()))
}

/// Expand Windows `%VAR%` environment placeholders in a path string.
pub fn expand_env_vars(input: &str) -> String {
    let mut out = String::with_capacity(input.len());
    let chars: Vec<char> = input.chars().collect();
    let mut i = 0;
    while i < chars.len() {
        if chars[i] == '%' {
            if let Some(end_rel) = chars[i + 1..].iter().position(|&c| c == '%') {
                let end = i + 1 + end_rel;
                if end > i + 1 {
                    let key: String = chars[i + 1..end].iter().collect();
                    if let Ok(val) = std::env::var(&key) {
                        out.push_str(&val);
                        i = end + 1;
                        continue;
                    }
                }
            }
        }
        out.push(chars[i]);
        i += 1;
    }
    out
}

/// Normalize path separators and `.`/`..` lexically without requiring the path to exist.
pub fn normalize_path_str(raw: &str) -> String {
    let trimmed = raw.trim();
    if trimmed.is_empty() {
        return String::new();
    }
    let expanded = expand_env_vars(trimmed);
    let path = PathBuf::from(&expanded);
    let abs = if path.is_absolute() {
        path
    } else if let Ok(cwd) = std::env::current_dir() {
        cwd.join(path)
    } else {
        path
    };
    let mut cleaned = PathBuf::new();
    for comp in abs.components() {
        use std::path::Component;
        match comp {
            Component::CurDir => {}
            Component::ParentDir => {
                cleaned.pop();
            }
            other => cleaned.push(other.as_os_str()),
        }
    }
    let s = cleaned.to_string_lossy().to_string();
    s.strip_prefix(r"\\?\").unwrap_or(&s).to_string()
}

pub fn normcase(path: &str) -> String {
    normalize_path_str(path).replace('/', "\\").to_ascii_lowercase()
}

/// Locate the WOT G.I.M application root (repo root or installed directory).
pub fn resolve_app_root() -> PathBuf {
    if let Ok(override_root) = std::env::var("WOT_GIM_APP_ROOT") {
        let trimmed = override_root.trim();
        if !trimmed.is_empty() {
            return PathBuf::from(normalize_path_str(trimmed));
        }
    }
    // Check ancestors of current executable, then current working directory.
    let mut roots_to_probe = Vec::new();
    if let Ok(exe) = std::env::current_exe() {
        if let Some(dir) = exe.parent() {
            roots_to_probe.push(dir.to_path_buf());
        }
    }
    if let Ok(cwd) = std::env::current_dir() {
        roots_to_probe.push(cwd);
    }
    for start in roots_to_probe {
        let mut cur = start.as_path();
        for _ in 0..8 {
            if cur.join("unified").join("gui_static").is_dir() || cur.join("install.json").is_file()
            {
                return cur.to_path_buf();
            }
            match cur.parent() {
                Some(p) => cur = p,
                None => break,
            }
        }
    }
    std::env::current_dir().unwrap_or_else(|_| PathBuf::from("."))
}

pub fn resolve_data_root(app_root: &Path) -> PathBuf {
    if let Ok(override_dir) = std::env::var("WOT_GIM_DATA_DIR") {
        let trimmed = override_dir.trim();
        if !trimmed.is_empty() {
            return PathBuf::from(normalize_path_str(trimmed));
        }
    }
    let marker = app_root.join("install.json");
    if let Ok(raw) = fs::read_to_string(&marker) {
        let clean = raw.trim_start_matches('\u{feff}');
        if let Ok(val) = serde_json::from_str::<Value>(clean) {
            if let Some(dir) = val.get("data_dir").and_then(|v| v.as_str()) {
                let trimmed = dir.trim();
                if !trimmed.is_empty() {
                    return PathBuf::from(normalize_path_str(trimmed));
                }
            }
        }
    }
    app_root.to_path_buf()
}

pub fn app_version(app_root: &Path) -> String {
    fs::read_to_string(app_root.join("VERSION"))
        .ok()
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| "0.0.0".to_string())
}

/// WOT G.I.M Lite: no garage, no texture upscaling. `build_installer.py` writes EDITION next to
/// VERSION; without it this is the full app. Mirrors `app_paths.is_lite`.
pub fn is_lite(app_root: &Path) -> bool {
    fs::read_to_string(app_root.join("EDITION")).is_ok_and(|s| s.trim() == "lite")
}

/// The config to plan with. Lite never builds texture packs, even for a data folder that lists
/// tanks, and leaves the saved list alone. Mirrors `app_paths.edition_config`.
pub fn edition_config(cfg: &Value, app_root: &Path) -> Value {
    let mut cfg = cfg.clone();
    if let Some(obj) = cfg.as_object_mut().filter(|_| is_lite(app_root)) {
        obj.insert("tanks".into(), Value::Array(Vec::new()));
        obj.insert("include_camos".into(), Value::Bool(false));
        obj.insert("attachment_ids".into(), Value::Array(Vec::new()));
    }
    cfg
}

pub fn local_appdata_wotgim() -> PathBuf {
    if let Ok(base) = std::env::var("LOCALAPPDATA") {
        if !base.trim().is_empty() {
            return PathBuf::from(base).join("WOT-GIM");
        }
    }
    if let Ok(home) = std::env::var("USERPROFILE") {
        if !home.trim().is_empty() {
            return PathBuf::from(home).join("WOT-GIM");
        }
    }
    PathBuf::from(".").join("WOT-GIM")
}

pub fn gui_state_path() -> PathBuf {
    if let Ok(override_p) = std::env::var("WOT_GIM_GUI_STATE_PATH") {
        if !override_p.trim().is_empty() {
            return PathBuf::from(override_p.trim());
        }
    }
    local_appdata_wotgim().join("gui_state.json")
}

pub fn valid_ui_tab(tab: &str) -> bool {
    !tab.is_empty()
        && tab.len() <= 32
        && tab
            .bytes()
            .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'-')
}

pub fn load_gui_state() -> Map<String, Value> {
    let path = gui_state_path();
    fs::read_to_string(&path)
        .ok()
        .and_then(|s| serde_json::from_str::<Value>(&s).ok())
        .and_then(|v| v.as_object().cloned())
        .unwrap_or_default()
}

pub fn update_gui_state(changes: Map<String, Value>) {
    let _guard = gui_state_lock().lock().unwrap_or_else(|e| e.into_inner());
    let path = gui_state_path();
    let mut data = load_gui_state();
    for (k, v) in changes {
        data.insert(k, v);
    }
    write_gui_state(&path, data);
}

fn write_gui_state(path: &Path, data: Map<String, Value>) {
    if let Some(parent) = path.parent() {
        let _ = fs::create_dir_all(parent);
    }
    let tmp = path.with_extension(format!("json.{}.tmp", std::process::id()));
    if let Ok(serialized) = serde_json::to_string_pretty(&Value::Object(data)) {
        if fs::write(&tmp, serialized).is_ok() {
            if fs::rename(&tmp, &path).is_err() {
                let _ = fs::copy(&tmp, &path);
                let _ = fs::remove_file(&tmp);
            }
        } else {
            let _ = fs::remove_file(&tmp);
        }
    }
}

/// Remove any developer/capture preferences from `gui_state.json` when Developer mode is disabled.
pub fn clear_developer_gui_state() {
    let _guard = gui_state_lock().lock().unwrap_or_else(|e| e.into_inner());
    let path = gui_state_path();
    if !path.is_file() {
        return;
    }
    let mut data = load_gui_state();
    let mut changed = false;
    for key in ["f10_capture", "replay_f10", "replayF10", "capture", "launch_capture"] {
        if data.remove(key).is_some() {
            changed = true;
        }
    }
    if matches!(
        data.get("tab").and_then(|v| v.as_str()),
        Some("inspector" | "engineering" | "development")
    ) {
        data.remove("tab");
        changed = true;
    }
    if !changed {
        return;
    }
    write_gui_state(&path, data);
}

pub fn load_window_placement() -> Option<WindowPlacement> {
    let state = load_gui_state();
    let win = state.get("window")?;
    let p: WindowPlacement = serde_json::from_value(win.clone()).ok()?;
    if p.width >= 300 && p.height >= 200 {
        Some(p)
    } else {
        None
    }
}

pub fn save_window_placement(placement: &WindowPlacement) {
    if placement.width == 0 || placement.height == 0 {
        return;
    }
    if let Ok(val) = serde_json::to_value(placement) {
        let mut m = Map::new();
        m.insert("window".to_string(), val);
        update_gui_state(m);
    }
}

pub fn normalize_paths_value(raw: Option<&Value>) -> Map<String, Value> {
    let mut out = Map::new();
    let obj = raw.and_then(|v| v.as_object());
    let custom = obj
        .and_then(|o| o.get("custom_folders"))
        .and_then(|v| v.as_bool())
        .unwrap_or(false);
    out.insert("custom_folders".to_string(), Value::Bool(custom));
    for key in ["storage_root", "cache_dir", "out_dir"] {
        let val = obj
            .and_then(|o| o.get(key))
            .and_then(|v| v.as_str())
            .map(|s| s.trim().to_string())
            .unwrap_or_default();
        out.insert(key.to_string(), Value::String(val));
    }
    out
}

pub fn normalize_ui_prefs_value(raw: Option<&Value>) -> Map<String, Value> {
    let mut out = Map::new();
    let obj = raw.and_then(|v| v.as_object());
    let min_tray = obj
        .and_then(|o| o.get("minimize_to_tray"))
        .and_then(|v| v.as_bool())
        .unwrap_or(false);
    let remember = obj
        .and_then(|o| o.get("remember_window"))
        .and_then(|v| v.as_bool())
        .unwrap_or(true);
    let tab = obj
        .and_then(|o| o.get("startup_tab"))
        .and_then(|v| v.as_str())
        .filter(|t| VALID_STARTUP_TABS.contains(t))
        .unwrap_or("tanks");
    out.insert("minimize_to_tray".to_string(), Value::Bool(min_tray));
    out.insert("remember_window".to_string(), Value::Bool(remember));
    out.insert("startup_tab".to_string(), Value::String(tab.to_string()));
    if obj
        .and_then(|o| o.get("developer_mode"))
        .and_then(|v| v.as_bool())
        == Some(true)
    {
        out.insert("developer_mode".to_string(), Value::Bool(true));
    }
    out
}

pub fn default_storage_dirs(data_root: &Path) -> (String, String) {
    let out_dir = data_root.join("MOD").to_string_lossy().to_string();
    let cache_dir = data_root.join("cache_upscaled").to_string_lossy().to_string();
    (out_dir, cache_dir)
}

pub fn resolve_storage_paths(cfg: &Value, data_root: &Path) -> StoragePaths {
    let (default_out, default_cache) = default_storage_dirs(data_root);
    let paths = normalize_paths_value(cfg.get("paths"));
    let root_raw = paths
        .get("storage_root")
        .and_then(|v| v.as_str())
        .unwrap_or("");
    let root = normalize_path_str(root_raw);

    let (mut cache_dir, mut out_dir) = if !root.is_empty() {
        let r = Path::new(&root);
        (
            r.join("cache_upscaled").to_string_lossy().to_string(),
            r.join("MOD").to_string_lossy().to_string(),
        )
    } else {
        (
            normalize_path_str(&default_cache),
            normalize_path_str(&default_out),
        )
    };

    let custom = paths
        .get("custom_folders")
        .and_then(|v| v.as_bool())
        .unwrap_or(false);
    if custom {
        if let Some(c) = paths.get("cache_dir").and_then(|v| v.as_str()) {
            let n = normalize_path_str(c);
            if !n.is_empty() {
                cache_dir = n;
            }
        }
        if let Some(o) = paths.get("out_dir").and_then(|v| v.as_str()) {
            let n = normalize_path_str(o);
            if !n.is_empty() {
                out_dir = n;
            }
        }
    }

    let attachment_cache_dir = Path::new(&cache_dir)
        .join("attachments")
        .to_string_lossy()
        .to_string();

    StoragePaths {
        storage_root: root,
        custom_folders: custom,
        cache_dir,
        attachment_cache_dir,
        out_dir,
    }
}

fn scan_dir_usage(root: &Path) -> (u64, u64) {
    let mut used_bytes = 0u64;
    let mut file_count = 0u64;
    let mut stack = vec![root.to_path_buf()];
    while let Some(dir) = stack.pop() {
        let Ok(entries) = fs::read_dir(&dir) else {
            continue;
        };
        for entry in entries.flatten() {
            let Ok(meta) = fs::symlink_metadata(entry.path()) else {
                continue;
            };
            let ft = meta.file_type();
            if ft.is_symlink() {
                continue;
            }
            if ft.is_dir() {
                stack.push(entry.path());
            } else if ft.is_file() {
                used_bytes += meta.len();
                file_count += 1;
            }
        }
    }
    (used_bytes, file_count)
}

fn split_drive(path: &str) -> String {
    let bytes = path.as_bytes();
    if bytes.len() >= 2 && bytes[1] == b':' {
        return path[..2].to_string();
    }
    if path.starts_with(r"\\") {
        let rest = &path[2..];
        let mut parts = rest.split('\\');
        if let (Some(h), Some(s)) = (parts.next(), parts.next()) {
            if !h.is_empty() && !s.is_empty() {
                return format!(r"\\{h}\{s}");
            }
        }
    }
    String::new()
}

pub fn dir_size_and_free(raw: &str) -> DirUsage {
    if raw.trim().is_empty() {
        return DirUsage {
            path: String::new(),
            realpath: String::new(),
            exists: false,
            is_link: false,
            used_bytes: 0,
            file_count: 0,
            free_bytes: None,
            drive: String::new(),
        };
    }
    let abs_path = normalize_path_str(raw);
    let p = Path::new(&abs_path);
    let exists = p.is_dir();
    let realpath = fs::canonicalize(p)
        .ok()
        .map(|rp| {
            let s = rp.to_string_lossy().to_string();
            s.strip_prefix(r"\\?\").unwrap_or(&s).to_string()
        })
        .unwrap_or_else(|| abs_path.clone());
    let is_symlink = fs::symlink_metadata(p)
        .map(|m| m.file_type().is_symlink())
        .unwrap_or(false);
    // An 8.3 short name (RUNNER~1) differs from its real path without being a link.
    let is_link = if abs_path.contains('~') {
        Path::new(&abs_path)
            .ancestors()
            .any(|a| fs::symlink_metadata(a).is_ok_and(|m| m.file_type().is_symlink()))
    } else {
        is_symlink || normcase(&realpath) != normcase(&abs_path)
    };
    let (used_bytes, file_count) = if exists {
        scan_dir_usage(p)
    } else {
        (0, 0)
    };

    let mut probe = PathBuf::from(&abs_path);
    while !probe.exists() {
        if !probe.pop() {
            probe = PathBuf::new();
            break;
        }
    }
    let free_bytes = if !probe.as_os_str().is_empty() {
        crate::win32::disk_free_bytes(&probe)
    } else {
        None
    };

    DirUsage {
        drive: split_drive(&abs_path),
        path: abs_path,
        realpath,
        exists,
        is_link,
        used_bytes,
        file_count,
        free_bytes,
    }
}

pub fn is_game_dir(path: &Path) -> bool {
    path.join("WorldOfTanks.exe").is_file()
        && path.join("version.xml").is_file()
        && path.join("paths.xml").is_file()
}

pub fn find_game_dirs() -> Vec<String> {
    let mut candidates = crate::win32::registry_wot_install_locations();
    // Scan C:\Games\World_of_Tanks* matching wot_locate.py
    let games_root = Path::new(r"C:\Games");
    if let Ok(rd) = fs::read_dir(games_root) {
        let mut extra: Vec<String> = rd
            .flatten()
            .filter_map(|e| {
                let name = e.file_name().to_string_lossy().to_string();
                if name.to_ascii_lowercase().starts_with("world_of_tanks") {
                    Some(e.path().to_string_lossy().to_string())
                } else {
                    None
                }
            })
            .collect();
        extra.sort();
        candidates.extend(extra);
    }
    let mut out = Vec::new();
    let mut seen = HashSet::new();
    for raw in candidates {
        let cleaned = normalize_path_str(raw.trim().trim_matches('"'));
        let key = normcase(&cleaned);
        if key.is_empty() || !seen.insert(key) {
            continue;
        }
        if is_game_dir(Path::new(&cleaned)) {
            out.push(cleaned);
        }
    }
    out.sort_by_key(|dir| is_common_test(Path::new(dir)));
    out
}

/// Common Test clients sort last, so a new setup picks the game people play.
fn is_common_test(game_dir: &Path) -> bool {
    fs::read(game_dir.join("version.xml"))
        .is_ok_and(|xml| String::from_utf8_lossy(&xml).to_ascii_lowercase().contains("common test"))
}

pub fn default_game_dir() -> String {
    if let Ok(env_dir) = std::env::var("WOT_GAME_DIR") {
        if !env_dir.trim().is_empty() {
            return env_dir;
        }
    }
    find_game_dirs()
        .into_iter()
        .next()
        .unwrap_or_else(|| FALLBACK_GAME_DIR.to_string())
}

/// Extract `X.Y.Z(.W)` version from `paths.xml` (`mask="*.wotmod"`) or `version.xml`.
pub fn detect_wot_version(game_dir: &str) -> String {
    if !game_dir.is_empty() {
        let root = Path::new(game_dir);
        if let Ok(xml) = fs::read_to_string(root.join("paths.xml")) {
            for line in extract_tag_contents(&xml, "Path") {
                if line.attrs.contains("mask=\"*.wotmod\"") || line.attrs.contains("mask='*.wotmod'") {
                    if let Some(ver) = extract_mods_version(&line.text) {
                        return ver;
                    }
                }
            }
        }
        if let Ok(xml) = fs::read_to_string(root.join("version.xml")) {
            if let Some(ver) = extract_v_dot_version(&xml) {
                return ver;
            }
        }
    }
    "2.4.2.0".to_string()
}

struct XmlTag<'a> {
    attrs: &'a str,
    text: &'a str,
}

fn extract_tag_contents<'a>(xml: &'a str, tag: &str) -> Vec<XmlTag<'a>> {
    let mut out = Vec::new();
    let open = format!("<{tag}");
    let close = format!("</{tag}>");
    let mut pos = 0;
    while let Some(rel) = xml[pos..].find(&open) {
        let start = pos + rel + open.len();
        let rest = &xml[start..];
        let Some(first_ch) = rest.chars().next() else {
            break;
        };
        if !matches!(first_ch, '>' | ' ' | '\t' | '\r' | '\n') {
            pos = start;
            continue;
        }
        let Some(gt_rel) = rest.find('>') else {
            break;
        };
        let attrs = &rest[..gt_rel];
        let body_start = start + gt_rel + 1;
        let Some(close_rel) = xml[body_start..].find(&close) else {
            break;
        };
        let text = xml[body_start..body_start + close_rel].trim();
        out.push(XmlTag { attrs, text });
        pos = body_start + close_rel + close.len();
    }
    out
}

fn is_version_digits(s: &str) -> bool {
    let parts: Vec<&str> = s.split('.').collect();
    (parts.len() == 3 || parts.len() == 4)
        && parts
            .iter()
            .all(|p| !p.is_empty() && p.bytes().all(|b| b.is_ascii_digit()))
}

fn extract_mods_version(text: &str) -> Option<String> {
    let normalized = text.replace('\\', "/");
    let lower = normalized.to_ascii_lowercase();
    let idx = lower.find("mods/")?;
    let after = &normalized[idx + 5..];
    let candidate = after.split('/').next().unwrap_or("").trim();
    if is_version_digits(candidate) {
        Some(candidate.to_string())
    } else {
        None
    }
}

fn extract_v_dot_version(text: &str) -> Option<String> {
    let bytes = text.as_bytes();
    for i in 0..bytes.len().saturating_sub(2) {
        if bytes[i] == b'v' && bytes[i + 1] == b'.' && bytes[i + 2].is_ascii_digit() {
            let mut end = i + 2;
            while end < bytes.len() && (bytes[end].is_ascii_digit() || bytes[end] == b'.') {
                end += 1;
            }
            let cand = text[i + 2..end].trim_end_matches('.');
            if is_version_digits(cand) {
                return Some(cand.to_string());
            }
        }
    }
    None
}

pub fn file_stat_token(path: &Path) -> Option<(u64, u128)> {
    let meta = fs::metadata(path).ok()?;
    let mtime = meta
        .modified()
        .ok()
        .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
        .map(|d| d.as_nanos())
        .unwrap_or(0);
    Some((meta.len(), mtime))
}

#[allow(clippy::type_complexity)]
static CLIENT_PATHS_CACHE: OnceLock<
    Mutex<HashMap<(String, Option<(u64, u128)>, Option<(u64, u128)>), ClientPaths>>,
> = OnceLock::new();

pub fn clear_client_paths_cache() {
    if let Some(m) = CLIENT_PATHS_CACHE.get() {
        if let Ok(mut guard) = m.lock() {
            guard.clear();
        }
    }
}

pub fn detect_client_paths(game_dir: &str) -> ClientPaths {
    let norm_dir = normalize_path_str(game_dir);
    let version = detect_wot_version(&norm_dir);
    let default_mods = if norm_dir.is_empty() {
        String::new()
    } else {
        Path::new(&norm_dir)
            .join("mods")
            .join(&version)
            .to_string_lossy()
            .to_string()
    };

    if norm_dir.is_empty() || !Path::new(&norm_dir).is_dir() {
        return ClientPaths {
            valid: false,
            game_dir: norm_dir,
            version,
            mods_dir: default_mods,
            packages: Vec::new(),
            source: "none".to_string(),
        };
    }

    let root = Path::new(&norm_dir);
    let paths_xml = root.join("paths.xml");
    let version_xml = root.join("version.xml");
    let cache_key = (
        normcase(&norm_dir),
        file_stat_token(&paths_xml),
        file_stat_token(&version_xml),
    );
    let cache = CLIENT_PATHS_CACHE.get_or_init(|| Mutex::new(HashMap::new()));
    if let Ok(guard) = cache.lock() {
        if let Some(hit) = guard.get(&cache_key) {
            return hit.clone();
        }
    }

    let mut mods_dir = default_mods;
    let mut packages = Vec::new();
    let mut source = "none".to_string();

    if let Ok(xml) = fs::read_to_string(&paths_xml) {
        for tag in extract_tag_contents(&xml, "Path") {
            if (tag.attrs.contains("mask=\"*.wotmod\"") || tag.attrs.contains("mask='*.wotmod'"))
                && !tag.text.is_empty()
            {
                mods_dir = normalize_path_str(&root.join(tag.text).to_string_lossy());
                break;
            }
        }
        let mut seen = HashSet::new();
        for tag in extract_tag_contents(&xml, "Package") {
            if tag.text.is_empty() {
                continue;
            }
            let pkg_path = normalize_path_str(&root.join(tag.text).to_string_lossy());
            let key = normcase(&pkg_path);
            if seen.insert(key) && Path::new(&pkg_path).is_file() {
                packages.push(pkg_path);
            }
        }
        if !packages.is_empty() {
            source = "paths.xml".to_string();
        }
    }

    if packages.is_empty() {
        let pkg_dir = root.join("res").join("packages");
        if let Ok(rd) = fs::read_dir(&pkg_dir) {
            let mut found: Vec<String> = rd
                .flatten()
                .filter_map(|e| {
                    let p = e.path();
                    let is_pkg = p
                        .extension()
                        .and_then(|s| s.to_str())
                        .map(|s| s.eq_ignore_ascii_case("pkg"))
                        .unwrap_or(false);
                    if is_pkg && p.is_file() {
                        Some(normalize_path_str(&p.to_string_lossy()))
                    } else {
                        None
                    }
                })
                .collect();
            found.sort();
            if !found.is_empty() {
                packages = found;
                source = "fallback".to_string();
            }
        }
    }

    let info = ClientPaths {
        valid: !packages.is_empty(),
        game_dir: norm_dir,
        version,
        mods_dir,
        packages,
        source,
    };

    // An invalid result is not cached: the key does not see packages appearing later.
    if info.valid {
        if let Ok(mut guard) = cache.lock() {
            if guard.len() > 32 {
                guard.clear();
            }
            guard.insert(cache_key, info.clone());
        }
    }
    info
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_the_lite_marker_drops_texture_work() {
        let root = std::env::temp_dir().join(format!("wotgim-edition-{}", std::process::id()));
        fs::create_dir_all(&root).unwrap();
        let cfg = serde_json::json!({"tanks": [{"key": "a"}], "include_camos": true, "attachment_ids": [1], "x": 1});
        let full = edition_config(&cfg, &root);
        fs::write(root.join("EDITION"), "lite\n").unwrap();
        let lite = edition_config(&cfg, &root);
        fs::remove_dir_all(&root).unwrap();
        assert_eq!(full, cfg);
        assert_eq!(lite, serde_json::json!({"tanks": [], "include_camos": false, "attachment_ids": [], "x": 1}));
    }

    #[test]
    fn parses_paths_and_version_xml() {
        assert_eq!(
            extract_mods_version("./mods/2.4.2.0/"),
            Some("2.4.2.0".to_string())
        );
        assert_eq!(
            extract_v_dot_version("<version> v.2.4.2.0 #1234 </version>"),
            Some("2.4.2.0".to_string())
        );
    }

    #[test]
    fn ui_tab_validation() {
        assert!(valid_ui_tab("tanks"));
        assert!(valid_ui_tab("replay-lab"));
        assert!(!valid_ui_tab(""));
        assert!(!valid_ui_tab("BadTab"));
        assert!(!valid_ui_tab("../etc"));
    }

    #[test]
    fn window_placement_backwards_compat_and_roundtrip() {
        let legacy = r#"{"x":-7,"y":0,"width":1278,"height":1360,"maximized":false}"#;
        let parsed: WindowPlacement = serde_json::from_str(legacy).unwrap();
        assert!(!parsed.physical_outer);
        assert_eq!(parsed.width, 1278);

        let modern = WindowPlacement {
            x: 2600,
            y: 40,
            width: 1400,
            height: 900,
            maximized: true,
            physical_outer: true,
        };
        let encoded = serde_json::to_string(&modern).unwrap();
        let decoded: WindowPlacement = serde_json::from_str(&encoded).unwrap();
        assert_eq!(decoded, modern);
    }
}
