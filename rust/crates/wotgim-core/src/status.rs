//! Native status, sync_plan, garage snapshot matching, storage usage scanner, setup assessment,
//! and `/api/bootstrap` payload builder matching `unified/gui_static/`'s exact JSON contract.

use crate::config::{
    config_revision, effective_camo_scale, effective_tank_am_scale, effective_tank_anm_scale,
    fixed_models_json, hex_lower, list_installed_models,
    load_canonical_config_result, normalize_defaults, normalize_shadows, normalize_tank_wotmod,
    selected_attachment_ids, selected_camo_paths, tank_key_for, ATTACHMENT_WOTMOD, CAMOS_WOTMOD,
    CORE_WOTMOD, REPLAY_STUDIO_WOTMOD, SUPERSEDED_WOTMODS,
};
use crate::error::AppResult;
use crate::install_health::xml_text;
use crate::schema::{
    client_specific_vfs_keys, graphics_schema_json, native_feature_keys, shadow_int, vfs_feature_keys,
};
use crate::paths::{
    default_storage_dirs, detect_client_paths, dir_size_and_free, edition_config,
    file_stat_token, find_game_dirs, is_lite, load_gui_state, local_appdata_wotgim, normcase, normalize_paths_value, resolve_storage_paths,
    valid_ui_tab,
};
use crate::pkg_index::{
    clear_all_pkg_caches, resolve_attachment_assets, scan_camo_catalog, scan_style_catalog,
    scan_vehicle_catalog,
};
use crate::win32::{hardware_gpus, is_wot_running, proxy_ini_int};
use crate::worker::run_worker_sync_with_stdin;
use serde_json::{json, Map, Value};
use sha2::{Digest, Sha256};
use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};
use std::fs::{self, File};
use std::io::{BufReader, Read, Seek, SeekFrom};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Mutex, OnceLock};
use std::time::{Duration, Instant};

// ============================================================================
// Fast Cached File SHA-256 & .wotmod Metadata Inspector
// ============================================================================

static SHA256_CACHE: OnceLock<Mutex<HashMap<(String, u64, u128), String>>> = OnceLock::new();
static SHA256_DISK_LOADED: OnceLock<Mutex<bool>> = OnceLock::new();
static SHA256_DIRTY: AtomicBool = AtomicBool::new(false);
static SHA256_PERSIST_LOCK: OnceLock<Mutex<()>> = OnceLock::new();
static FILE_CACHE_GENERATION: AtomicU64 = AtomicU64::new(0);

// An explicit rescan must also notice replacements preserving size and mtime.
pub fn invalidate_status_files() {
    ensure_sha256_disk_loaded();
    FILE_CACHE_GENERATION.fetch_add(1, Ordering::AcqRel);
    if let Some(cache) = SHA256_CACHE.get() {
        cache.lock().unwrap_or_else(|e| e.into_inner()).clear();
        SHA256_DIRTY.store(true, Ordering::Release);
    }
    if let Some(cache) = WOTMOD_META_CACHE.get() {
        cache.lock().unwrap_or_else(|e| e.into_inner()).clear();
    }
}

// A scan just above capacity should not discard every other package at once.
fn insert_bounded<K: Clone + Eq + std::hash::Hash, V>(
    cache: &mut HashMap<K, V>, key: K, value: V, capacity: usize,
) {
    if cache.len() >= capacity && !cache.contains_key(&key) {
        if let Some(victim) = cache.keys().next().cloned() {
            cache.remove(&victim);
        }
    }
    cache.insert(key, value);
}

fn sha256_cache_file() -> PathBuf {
    local_appdata_wotgim()
        .join("rust_index_cache")
        .join("sha256_cache.json")
}

fn ensure_sha256_disk_loaded() {
    let flag = SHA256_DISK_LOADED.get_or_init(|| Mutex::new(false));
    let mut loaded = flag.lock().unwrap_or_else(|e| e.into_inner());
    if *loaded {
        return;
    }
    *loaded = true;
    if let Ok(raw) = fs::read(sha256_cache_file()) {
        if let Ok(map) = serde_json::from_slice::<HashMap<String, (u64, u128, String)>>(&raw) {
            let cache = SHA256_CACHE.get_or_init(|| Mutex::new(HashMap::new()));
            if let Ok(mut g) = cache.lock() {
                for (path, (sz, mt, hex)) in map.into_iter().take(512) {
                    g.insert((path, sz, mt), hex);
                }
            }
        }
    }
}

fn persist_sha256_cache(map: &HashMap<(String, u64, u128), String>) {
    let path = sha256_cache_file();
    if let Some(parent) = path.parent() {
        let _ = fs::create_dir_all(parent);
    }
    let flat: HashMap<String, (u64, u128, String)> = map
        .iter()
        .take(512)
        .map(|((p, sz, mt), h)| (p.clone(), (*sz, *mt, h.clone())))
        .collect();
    if let Ok(bytes) = serde_json::to_vec(&flat) {
        let tmp = path.with_extension(format!("json.{}.tmp", std::process::id()));
        if fs::write(&tmp, bytes).is_ok() {
            if fs::rename(&tmp, &path).is_err() {
                let _ = fs::copy(&tmp, &path);
                let _ = fs::remove_file(&tmp);
            }
        }
    }
}

pub fn sha256_file_cached(path: &Path) -> Option<String> {
    ensure_sha256_disk_loaded();
    let generation = FILE_CACHE_GENERATION.load(Ordering::Acquire);
    let (sz, mt) = file_stat_token(path)?;
    let key = (normcase(&path.to_string_lossy()), sz, mt);
    let cache = SHA256_CACHE.get_or_init(|| Mutex::new(HashMap::new()));
    if let Ok(g) = cache.lock() {
        if let Some(hit) = g.get(&key) {
            return Some(hit.clone());
        }
    }
    let f = File::open(path).ok()?;
    let mut reader = BufReader::with_capacity(256 * 1024, f);
    let mut hasher = Sha256::new();
    let mut buf = [0u8; 65536];
    loop {
        let n = reader.read(&mut buf).ok()?;
        if n == 0 {
            break;
        }
        hasher.update(&buf[..n]);
    }
    let hex = hex_lower(&hasher.finalize());
    if let Ok(mut g) = cache.lock() {
        if generation == FILE_CACHE_GENERATION.load(Ordering::Acquire) {
            insert_bounded(&mut g, key, hex.clone(), 512);
            SHA256_DIRTY.store(true, Ordering::Release);
        }
    }
    Some(hex)
}

pub fn flush_sha256_cache() {
    if !SHA256_DIRTY.swap(false, Ordering::AcqRel) {
        return;
    }
    let Some(cache) = SHA256_CACHE.get() else {
        return;
    };
    let _persist_guard = SHA256_PERSIST_LOCK
        .get_or_init(|| Mutex::new(()))
        .lock()
        .unwrap_or_else(|e| e.into_inner());
    let snap = match cache.lock() {
        Ok(g) => g.clone(),
        Err(_) => return,
    };
    persist_sha256_cache(&snap);
}

#[derive(Debug, Clone)]
pub struct WotmodMeta {
    pub meta_xml: String,
    pub meta_id: String,
    pub has_mip_badges: bool,
    pub dds_entries: Vec<String>,
}

static WOTMOD_META_CACHE: OnceLock<Mutex<HashMap<(String, u64, u128), WotmodMeta>>> =
    OnceLock::new();

pub fn read_wotmod_meta(path: &Path) -> Option<WotmodMeta> {
    let generation = FILE_CACHE_GENERATION.load(Ordering::Acquire);
    let (sz, mt) = file_stat_token(path)?;
    let key = (normcase(&path.to_string_lossy()), sz, mt);
    let cache = WOTMOD_META_CACHE.get_or_init(|| Mutex::new(HashMap::new()));
    if let Ok(g) = cache.lock() {
        if let Some(hit) = g.get(&key) {
            return Some(hit.clone());
        }
    }
    let file = File::open(path).ok()?;
    let mut zip = zip::ZipArchive::new(file).ok()?;
    let mut dds_entries = Vec::new();
    for name in zip.file_names() {
        let low = name.to_ascii_lowercase();
        if low.starts_with("res/") && low.ends_with(".dds") {
            dds_entries.push(low);
        }
    }
    let meta_xml = match zip.by_name("meta.xml") {
        Ok(mut f) => {
            let mut s = String::new();
            let _ = f.read_to_string(&mut s);
            s
        }
        Err(_) => String::new(),
    };
    let meta_id = extract_xml_tag_text(&meta_xml, "id").unwrap_or_default();
    let has_mip_badges = meta_xml.contains("[MIP badges]");
    let meta = WotmodMeta {
        meta_xml,
        meta_id,
        has_mip_badges,
        dds_entries,
    };
    if let Ok(mut g) = cache.lock() {
        if generation == FILE_CACHE_GENERATION.load(Ordering::Acquire) {
            insert_bounded(&mut g, key, meta.clone(), 256);
        }
    }
    Some(meta)
}

fn extract_xml_tag_text(xml: &str, tag: &str) -> Option<String> {
    let open = format!("<{tag}>");
    let close = format!("</{tag}>");
    let start = xml.find(&open)? + open.len();
    let end = xml[start..].find(&close)?;
    Some(xml[start..start + end].trim().to_string())
}

fn is_owned_meta_id(id: &str) -> bool {
    id.starts_with("local.tank4k.")
        || id.starts_with("local.wotgim.")
        || id.starts_with("local.wotunified.")
}

// ============================================================================
// Garage Snapshot Reader & Matcher
// ============================================================================

pub fn garage_snapshot_path() -> PathBuf {
    if let Ok(p) = std::env::var("WOT_GIM_GARAGE_SNAPSHOT") {
        if !p.trim().is_empty() {
            return PathBuf::from(p.trim());
        }
    }
    local_appdata_wotgim().join("garage_snapshot.json")
}

static GARAGE_SNAPSHOT_CACHE: OnceLock<Mutex<Option<(String, u64, u128, Value)>>> = OnceLock::new();
static GARAGE_MATCH_CACHE: OnceLock<Mutex<Option<((String, String, String, u64, u128), Value)>>> = OnceLock::new();

pub fn invalidate_garage_cache() {
    if let Some(m) = GARAGE_MATCH_CACHE.get() {
        *m.lock().unwrap_or_else(|e| e.into_inner()) = None;
    }
    if let Some(s) = GARAGE_SNAPSHOT_CACHE.get() {
        *s.lock().unwrap_or_else(|e| e.into_inner()) = None;
    }
}

pub fn load_garage_snapshot_with_status() -> (Option<Value>, &'static str) {
    let path = garage_snapshot_path();
    if !path.is_file() {
        return (None, "missing");
    }
    let Some((sz, mt)) = file_stat_token(&path) else {
        return (None, "corrupt");
    };
    let norm = normcase(&path.to_string_lossy());
    let cache = GARAGE_SNAPSHOT_CACHE.get_or_init(|| Mutex::new(None));
    if let Ok(g) = cache.lock() {
        if let Some((ref cp, csz, cmt, ref val)) = *g {
            if cp == &norm && csz == sz && cmt == mt {
                return (Some(val.clone()), "ok");
            }
        }
    }
    let Ok(raw) = fs::read_to_string(&path) else {
        return (None, "corrupt");
    };
    let Ok(data) = serde_json::from_str::<Value>(&raw) else {
        return (None, "corrupt");
    };
    if data.get("version").and_then(|v| v.as_i64()) != Some(1) {
        return (None, "corrupt");
    }
    if !data.get("vehicles").map(|v| v.is_array()).unwrap_or(false) {
        return (None, "corrupt");
    }
    if let Ok(mut g) = cache.lock() {
        *g = Some((norm, sz, mt, data.clone()));
    }
    (Some(data), "ok")
}

pub fn load_garage_snapshot() -> Option<Value> {
    load_garage_snapshot_with_status().0
}

pub fn equipped_styles() -> HashMap<String, BTreeSet<String>> {
    let Some(snapshot) = load_garage_snapshot() else { return HashMap::new() };
    snapshot["vehicles"].as_array().into_iter().flatten().filter_map(|v| {
        let dir = v.get("vehicle_dir")?.as_str()?.trim();
        let styles = v.get("styles").and_then(Value::as_array).into_iter().flatten()
            .filter_map(|s| s.get("models_set")?.as_str())
            .map(|s| s.trim().to_lowercase()).filter(|s| !s.is_empty()).collect();
        Some((dir.to_owned(), styles))
    }).collect()
}

fn tank_styles_match(meta: &WotmodMeta, equipped: &BTreeSet<String>) -> bool {
    if meta.meta_xml.contains("[styles:") {
        let names = equipped.iter().cloned().collect::<Vec<_>>().join("\n");
        let digest = hex_lower(&Sha256::digest(names.as_bytes()));
        return meta.meta_xml.contains(&format!("[styles:{digest}]"));
    }
    // Older builds have no selection tag. Inspect their existing archive index.
    let names: BTreeSet<String> = meta.dds_entries.iter().filter_map(|entry| {
        let mut parts = entry.split('/').skip(4);
        match parts.next()? {
            "_skin" | "_skins" => Some(parts.next()?.to_owned()),
            _ => None,
        }
    }).collect();
    &names == equipped
}

pub fn garage_summary() -> Value {
    let Some(snap) = load_garage_snapshot() else {
        return json!({
            "available": false,
            "vehicle_count": 0,
            "captured_at": Value::Null,
        });
    };
    let mut dirs = HashSet::new();
    if let Some(arr) = snap.get("vehicles").and_then(|v| v.as_array()) {
        for v in arr {
            if let Some(d) = v.get("vehicle_dir").and_then(|s| s.as_str()) {
                let t = d.trim();
                if !t.is_empty() {
                    dirs.insert(t.to_string());
                }
            }
        }
    }
    json!({
        "available": true,
        "vehicle_count": dirs.len(),
        "captured_at": snap.get("updated_at").cloned().unwrap_or(Value::Null),
    })
}

pub fn match_garage_snapshot(game_dir: &str) -> Value {
    let path = garage_snapshot_path();
    let stat_tok = file_stat_token(&path);
    let client_ver = detect_client_paths(game_dir).version;
    let cache_key = stat_tok.map(|(sz, mt)| (normcase(game_dir), client_ver.clone(), normcase(&path.to_string_lossy()), sz, mt));
    if let Some(ref key) = cache_key {
        let cache = GARAGE_MATCH_CACHE.get_or_init(|| Mutex::new(None));
        if let Ok(g) = cache.lock() {
            if let Some((ref ck, ref val)) = *g {
                if ck == key {
                    return val.clone();
                }
            }
        }
    }
    let (snap_opt, snap_status) = load_garage_snapshot_with_status();
    let Some(snap) = snap_opt else {
        return json!({
            "available": false,
            "snapshot_status": snap_status,
            "ownership_state": "unknown",
            "stale": false,
            "stale_reason": "",
            "account": crate::accounts::parse_account_identity(None),
            "attachments_available": false,
            "updated_at": Value::Null,
            "vehicle_count": 0,
            "vehicles": {},
            "equipped_camos": {},
            "equipped_camo_entries": [],
            "missing_equipped_camos": [],
        });
    };
    let identity = crate::accounts::parse_account_identity(Some(&snap));
    let (stale, stale_reason) = crate::accounts::snapshot_staleness(snap.get("updated_at"), crate::accounts::unix_now());
    let snap_style_format = snap.get("style_format").and_then(|v| v.as_i64()).unwrap_or(0);
    let vehicles_arr = snap
        .get("vehicles")
        .and_then(|v| v.as_array())
        .cloned()
        .unwrap_or_default();

    // Collect all attachment IDs once
    let mut all_attach_ids = BTreeSet::new();
    for raw in &vehicles_arr {
        if let Some(atts) = raw.get("attachments").and_then(|v| v.as_array()) {
            for a in atts {
                if let Some(id) = a.get("id").and_then(|v| v.as_i64()) {
                    if id > 0 {
                        all_attach_ids.insert(id);
                    }
                }
            }
        }
    }
    let attach_vec: Vec<i64> = all_attach_ids.into_iter().collect();
    let attach_catalog = resolve_attachment_assets(game_dir, &attach_vec);

    // Lazy camo & style lookups
    let mut camo_lookup: Option<HashMap<String, String>> = None;
    let mut style_lookup: Option<HashMap<i64, crate::pkg_index::StyleInfo>> = None;
    let mut vehicles_out = Map::new();
    let mut equipped_camos: BTreeMap<String, BTreeSet<String>> = BTreeMap::new();
    let mut missing_camos: BTreeSet<String> = BTreeSet::new();

    for raw in &vehicles_arr {
        let Some(obj) = raw.as_object() else {
            continue;
        };
        let vdir = obj
            .get("vehicle_dir")
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .trim();
        if vdir.is_empty() {
            continue;
        }
        let display_name = obj
            .get("display_name")
            .and_then(|v| v.as_str())
            .map(|s| s.trim())
            .filter(|s| !s.is_empty())
            .unwrap_or(vdir)
            .to_string();
        let tier = obj.get("tier").and_then(|v| v.as_i64()).unwrap_or(0);

        let mut styles = Vec::new();
        let mut seen_style_keys: HashSet<(i64, String)> = HashSet::new();
        let mut skin_dirs = Vec::new();
        let mut seen_skins = HashSet::new();
        if let Some(st_arr) = obj.get("styles").and_then(|v| v.as_array()) {
            for st in st_arr {
                let Some(so) = st.as_object() else { continue };
                let sid = so.get("id").and_then(|v| v.as_i64()).unwrap_or(0);
                let mut models_set = so
                    .get("models_set")
                    .and_then(|v| v.as_str())
                    .unwrap_or("")
                    .trim()
                    .to_string();
                let mut resolved_name = String::new();
                let mut name_verified = false;
                if sid > 0 {
                    let map = style_lookup.get_or_insert_with(|| scan_style_catalog(game_dir));
                    if let Some(cat_st) = map.get(&sid) {
                        if models_set.is_empty() && !cat_st.models_set.is_empty() {
                            models_set = cat_st.models_set.clone();
                        }
                        if !cat_st.name.is_empty() {
                            resolved_name = cat_st.name.clone();
                            name_verified = true;
                        }
                    }
                }
                if resolved_name.is_empty()
                    && snap_style_format >= 2
                    && so.get("name_verified").and_then(|v| v.as_bool()) != Some(false)
                {
                    if let Some(raw_name) = so.get("name").and_then(|v| v.as_str()).map(str::trim).filter(|s| !s.is_empty()) {
                        resolved_name = raw_name.to_string();
                        name_verified = so.get("name_verified").and_then(|v| v.as_bool()).unwrap_or(true);
                    }
                }
                let is_3d = so.get("is_3d").and_then(|v| v.as_bool()).unwrap_or(false)
                    || !models_set.is_empty();
                if seen_style_keys.insert((sid, models_set.clone())) {
                    styles.push(json!({
                        "id": sid,
                        "name": resolved_name,
                        "name_verified": name_verified,
                        "is_3d": is_3d,
                        "models_set": models_set,
                    }));
                }
                if is_3d && !models_set.is_empty() && seen_skins.insert(models_set.clone()) {
                    skin_dirs.push(models_set);
                }
            }
        }

        let mut veh_camos = Vec::new();
        let mut seen_camos = HashSet::new();
        if let Some(c_arr) = obj.get("camos").and_then(|v| v.as_array()) {
            for c in c_arr {
                let Some(co) = c.as_object() else { continue };
                let raw_tex = co
                    .get("texture")
                    .and_then(|v| v.as_str())
                    .unwrap_or("")
                    .replace('\\', "/");
                let raw_tex = raw_tex.trim_start_matches('/');
                if raw_tex.is_empty() {
                    continue;
                }
                let map = camo_lookup.get_or_insert_with(|| {
                    let mut m = HashMap::new();
                    for (entry, camo) in scan_camo_catalog(game_dir, false) {
                        for cand in std::iter::once(entry.as_str())
                            .chain(std::iter::once(camo.source.as_str()))
                        {
                            let norm = cand.replace('\\', "/").trim_start_matches('/').to_ascii_lowercase();
                            m.entry(norm.clone()).or_insert_with(|| entry.clone());
                            if let Some(base) = norm.strip_suffix("_hd.dds") {
                                m.entry(format!("{base}.dds")).or_insert_with(|| entry.clone());
                            } else if let Some(base) = norm.strip_suffix(".dds") {
                                m.entry(format!("{base}_hd.dds")).or_insert_with(|| entry.clone());
                            }
                        }
                    }
                    m
                });
                match map.get(&raw_tex.to_ascii_lowercase()) {
                    Some(canonical) => {
                        equipped_camos
                            .entry(canonical.clone())
                            .or_default()
                            .insert(display_name.clone());
                        if seen_camos.insert(canonical.clone()) {
                            let cname = co
                                .get("name")
                                .and_then(|v| v.as_str())
                                .filter(|s| !s.is_empty())
                                .map(|s| s.to_string())
                                .unwrap_or_else(|| {
                                    Path::new(canonical)
                                        .file_stem()
                                        .and_then(|s| s.to_str())
                                        .unwrap_or(canonical)
                                        .to_string()
                                });
                            veh_camos.push(json!({"entry": canonical, "name": cname}));
                        }
                    }
                    None => {
                        missing_camos.insert(raw_tex.to_string());
                    }
                }
            }
        }

        let mut veh_attachments = Vec::new();
        if let Some(a_arr) = obj.get("attachments").and_then(|v| v.as_array()) {
            let mut seen_a = HashSet::new();
            for a in a_arr {
                let Some(ao) = a.as_object() else { continue };
                let id = ao.get("id").and_then(|v| v.as_i64()).unwrap_or(0);
                if id <= 0 || !seen_a.insert(id) {
                    continue;
                }
                if let Some(asset) = attach_catalog.get(&id) {
                    let mut val = serde_json::to_value(asset).unwrap_or_else(|_| json!({}));
                    if let Some(aname) = ao.get("name").and_then(|v| v.as_str()).filter(|s| !s.is_empty()) {
                        if let Some(vo) = val.as_object_mut() {
                            vo.insert("name".into(), Value::String(aname.to_string()));
                        }
                    }
                    veh_attachments.push(val);
                }
            }
        }

        // Merge duplicate vehicle_dir entries instead of overwriting.
        if let Some(existing) = vehicles_out.get_mut(vdir).and_then(|v| v.as_object_mut()) {
            let ex_name = existing.get("display_name").and_then(|v| v.as_str()).unwrap_or("");
            if ex_name.is_empty() && !display_name.is_empty() {
                existing.insert("display_name".into(), Value::String(display_name));
            }
            let ex_tier = existing.get("tier").and_then(|v| v.as_i64()).unwrap_or(0);
            if tier > ex_tier {
                existing.insert("tier".into(), json!(tier));
            }
            if let Some(ex_styles) = existing.get_mut("styles").and_then(|v| v.as_array_mut()) {
                for st in styles {
                    let sid = st.get("id").and_then(|v| v.as_i64()).unwrap_or(0);
                    let ms = st.get("models_set").and_then(|v| v.as_str()).unwrap_or("");
                    if !ex_styles.iter().any(|e| {
                        e.get("id").and_then(|v| v.as_i64()).unwrap_or(0) == sid
                            && e.get("models_set").and_then(|v| v.as_str()).unwrap_or("") == ms
                    }) {
                        ex_styles.push(st);
                    }
                }
            }
            if let Some(ex_skins) = existing.get_mut("skin_dirs").and_then(|v| v.as_array_mut()) {
                for sd in skin_dirs {
                    if !ex_skins.iter().any(|e| e.as_str() == Some(sd.as_str())) {
                        ex_skins.push(Value::String(sd));
                    }
                }
            }
            if let Some(ex_camos) = existing.get_mut("camos").and_then(|v| v.as_array_mut()) {
                for c in veh_camos {
                    let entry = c.get("entry").and_then(|v| v.as_str()).unwrap_or("");
                    if !ex_camos.iter().any(|e| e.get("entry").and_then(|v| v.as_str()) == Some(entry)) {
                        ex_camos.push(c);
                    }
                }
            }
            if let Some(ex_atts) = existing.get_mut("attachments").and_then(|v| v.as_array_mut()) {
                for a in veh_attachments {
                    let aid = a.get("id").and_then(|v| v.as_i64()).unwrap_or(0);
                    if !ex_atts.iter().any(|e| e.get("id").and_then(|v| v.as_i64()).unwrap_or(0) == aid) {
                        ex_atts.push(a);
                    }
                }
            }
        } else {
            vehicles_out.insert(
                vdir.to_string(),
                json!({
                    "in_garage": true,
                    "display_name": display_name,
                    "tier": tier,
                    "styles": styles,
                    "skin_dirs": skin_dirs,
                    "camos": veh_camos,
                    "attachments": veh_attachments,
                }),
            );
        }
    }

    let equipped_map: Map<String, Value> = equipped_camos
        .iter()
        .map(|(k, set)| {
            (
                k.clone(),
                Value::Array(set.iter().map(|s| Value::String(s.clone())).collect()),
            )
        })
        .collect();
    let equipped_entries: Vec<Value> = equipped_camos
        .keys()
        .map(|k| Value::String(k.clone()))
        .collect();
    let missing_vec: Vec<Value> = missing_camos
        .into_iter()
        .map(Value::String)
        .collect();

    let result = json!({
        "available": true,
        "snapshot_status": "ok",
        "ownership_state": if identity.reliable { "known" } else { "unknown" },
        "stale": stale,
        "stale_reason": stale_reason,
        "account": identity,
        "attachments_available": snap.get("attachments_available").and_then(|v| v.as_bool()).unwrap_or(false),
        "updated_at": snap.get("updated_at").cloned().unwrap_or(Value::Null),
        "vehicle_count": vehicles_out.len(),
        "vehicles": Value::Object(vehicles_out),
        "equipped_camos": Value::Object(equipped_map),
        "equipped_camo_entries": equipped_entries,
        "missing_equipped_camos": missing_vec,
    });
    if let Some(key) = cache_key {
        let cache = GARAGE_MATCH_CACHE.get_or_init(|| Mutex::new(None));
        if let Ok(mut g) = cache.lock() {
            *g = Some((key, result.clone()));
        }
    }
    result
}

/// Signatures the current sources, settings and client would build. Python owns the recipe.
/// `None` if the worker cannot run; packages are then only checked for carrying a marker.
fn expected_signatures(app_root: &Path, cfg: &Value) -> Option<Value> {
    let config_path = app_root.join("config.json");
    run_worker_sync_with_stdin(app_root, &config_path, &["package-signatures"], Some(cfg))
        .ok()
        .and_then(|ev| ev.get("data").cloned())
}

/// True if the package carries `[{kind}-sig:...]`, matching the expected value when known.
fn package_sig_matches(path: &Path, kind: &str, expected: Option<&Value>) -> bool {
    let marker = match expected.and_then(|v| v.get(kind)).and_then(Value::as_str) {
        Some(sig) => format!("[{kind}-sig:{sig}]"),
        None => format!("[{kind}-sig:"),
    };
    read_wotmod_meta(path).is_some_and(|m| m.meta_xml.contains(&marker))
}

/// Lightweight Camera Studio package check (avoids full `get_unified_status()` scan).
pub fn replay_studio_status(game_dir: &str, out_dir: &str, cfg: &Value, app_root: &Path) -> Value {
    let info = detect_client_paths(game_dir);
    let mods_dir = if info.valid { info.mods_dir } else { String::new() };
    let repo_p = Path::new(out_dir).join(REPLAY_STUDIO_WOTMOD);
    let client_p = if mods_dir.is_empty() {
        PathBuf::new()
    } else {
        Path::new(&mods_dir).join(REPLAY_STUDIO_WOTMOD)
    };
    let built = repo_p.is_file()
        && package_sig_matches(&repo_p, "studio", expected_signatures(app_root, cfg).as_ref());
    let installed = !mods_dir.is_empty() && client_p.is_file();
    let repo_size = if built { fs::metadata(&repo_p).map(|m| m.len()).unwrap_or(0) } else { 0 };
    let client_size = if installed { fs::metadata(&client_p).map(|m| m.len()).unwrap_or(0) } else { 0 };
    let size = if built { repo_size } else { client_size };
    let synced = built
        && installed
        && repo_size == client_size
        && sha256_file_cached(&repo_p)
            .zip(sha256_file_cached(&client_p))
            .map(|(a, b)| a == b)
            .unwrap_or(false);
    let enabled = cfg.get("replay_cam_enabled").and_then(|v| v.as_bool()).unwrap_or(true);
    let action = if enabled {
        if !built {
            "build"
        } else if !synced {
            "sync"
        } else {
            ""
        }
    } else if installed {
        "remove"
    } else {
        ""
    };
    json!({
        "enabled": enabled,
        "wotmod": REPLAY_STUDIO_WOTMOD,
        "built": built,
        "installed": installed,
        "synced": synced,
        "size": size,
        "action": action,
        "error": "",
    })
}

// ============================================================================
// Unified Status & Sync Plan Builder
// ============================================================================

fn wotmod_file_sizes(dir: &str) -> Option<Map<String, Value>> {
    if dir.is_empty() {
        return None;
    }
    let p = Path::new(dir);
    if !p.exists() {
        return Some(Map::new());
    }
    let rd = fs::read_dir(p).ok()?;
    let mut out = Map::new();
    for entry in rd.flatten() {
        let name = entry.file_name().to_string_lossy().to_string();
        if !name.to_ascii_lowercase().ends_with(".wotmod") {
            continue;
        }
        if let Ok(meta) = entry.metadata() {
            if meta.is_file() {
                out.insert(name, Value::from(meta.len()));
            }
        }
    }
    Some(out)
}

fn read_preferences_tq() -> (bool, Value) {
    let appdata = std::env::var("APPDATA").unwrap_or_default();
    if appdata.is_empty() {
        return (true, Value::Null);
    }
    let prefs = Path::new(&appdata)
        .join("Wargaming.net")
        .join("WorldOfTanks")
        .join("preferences.xml");
    let Ok(text) = fs::read_to_string(&prefs) else {
        return (true, Value::Null);
    };
    // Look for <label>TEXTURE_QUALITY</label> ... <activeOption>N</activeOption>
    if let Some(pos) = text.find("TEXTURE_QUALITY") {
        let tail = &text[pos..text.len().min(pos + 512)];
        if let Some(val_str) = extract_xml_tag_text(tail, "activeOption") {
            if let Ok(n) = val_str.parse::<i64>() {
                return (n == 0, Value::from(n));
            }
        }
    }
    (true, Value::Null)
}

fn check_game_log_precache(game_dir: &str) -> Value {
    let log_path = Path::new(game_dir).join("game.log");
    if !log_path.is_file() {
        return json!({"checked": false, "enabled_zero": Value::Null, "line": Value::Null});
    }
    // Read tail (last 128 KiB) for fast check
    let Ok(mut f) = File::open(&log_path) else {
        return json!({"checked": true, "enabled_zero": Value::Null, "line": Value::Null});
    };
    let len = f.metadata().map(|m| m.len()).unwrap_or(0);
    let read_len = len.min(128 * 1024);
    if len > read_len {
        use std::io::{Seek, SeekFrom};
        let _ = f.seek(SeekFrom::End(-(read_len as i64)));
    }
    let mut buf = Vec::with_capacity(read_len as usize);
    let _ = f.read_to_end(&mut buf);
    let text = String::from_utf8_lossy(&buf);
    for line in text.lines().rev() {
        if line.contains("StreamedTexturePrecache") || line.contains("TexturePrecache") {
            let enabled_zero = line.contains("enabled=0") || line.contains("Mode=OFF");
            return json!({"checked": true, "enabled_zero": enabled_zero, "line": line.trim()});
        }
    }
    json!({"checked": true, "enabled_zero": Value::Null, "line": Value::Null})
}

struct ClientManifestInfo {
    version: String,
    /// version.xml's version, client build and realm, as `check_client` in shadows/build.py compares them.
    build: Option<[String; 3]>,
    off_patch_a1: Option<u64>,
    off_patch_b0: Option<u64>,
    off_patch_c0: Option<u64>,
    off_focus0: Option<u64>,
    off_patch_e_asm: Option<u64>,
}

pub fn is_client_patch_compatible(game_dir: &str, app_root: &Path) -> bool {
    let client = detect_client_paths(game_dir);
    if !client.valid {
        return false;
    }
    let manifest = read_client_manifest(app_root);
    client.version == manifest.version
}

fn read_client_manifest(app_root: &Path) -> ClientManifestInfo {
    let manifest = app_root.join("client_manifest.json");
    if let Ok(raw) = fs::read_to_string(&manifest) {
        if let Ok(v) = serde_json::from_str::<Value>(&raw) {
            let version = v
                .get("MOD_DIRECTORY")
                .or_else(|| v.get("version"))
                .and_then(|s| s.as_str())
                .unwrap_or("2.4.2.1")
                .to_string();
            let text = |key: &str| v.get(key).and_then(Value::as_str).map(str::to_owned);
            let build = text("CLIENT_VERSION").zip(text("CLIENT_BUILD")).map(|(ver, id)| [ver, id, "EU".to_owned()]);
            let off_patch_a1 = v.get("OFF_PATCH_A1").and_then(|x| x.as_u64());
            let off_patch_b0 = v
                .get("OFF_PATCH_B")
                .and_then(|x| x.as_array())
                .and_then(|a| a.first())
                .and_then(|x| x.as_u64());
            let off_patch_c0 = v
                .get("OFF_PATCH_C")
                .and_then(|x| x.as_array())
                .and_then(|a| a.first())
                .and_then(|x| x.as_u64());
            let off_focus0 = v
                .get("OFF_SHADOW_FOCUS_PATCHES")
                .and_then(|x| x.as_array())
                .and_then(|a| a.first())
                .and_then(|x| x.as_u64());
            let off_patch_e_asm = v.get("OFF_PATCH_E_ASM").and_then(|x| x.as_u64());
            return ClientManifestInfo {
                version,
                build,
                off_patch_a1,
                off_patch_b0,
                off_patch_c0,
                off_focus0,
                off_patch_e_asm,
            };
        }
    }
    ClientManifestInfo {
        version: "2.4.2.1".to_string(),
        build: None,
        off_patch_a1: None,
        off_patch_b0: None,
        off_patch_c0: None,
        off_focus0: None,
        off_patch_e_asm: None,
    }
}

/// (Enabled, logs on, PipelineHashOpt) as ParseIniFile in shadows/cpu_opt/src/config.cpp reads them: sections do not
/// count, the last value wins, only 1, true and yes are on. Without the file the optimizer is not set up.
fn read_cpu_ini(path: &Path) -> (bool, bool, bool) {
    let Ok(raw) = fs::read(path) else { return (false, true, false) };
    let blank = [' ', '\t', '\r'];
    let (mut enabled, mut logs, mut pipeline_hash) = (true, true, false);
    for line in String::from_utf8_lossy(&raw).split('\n') {
        let line = line.split([';', '#']).next().unwrap_or_default().trim_matches(blank);
        let Some((key, value)) = line.split_once('=').filter(|_| !line.starts_with('[')) else { continue };
        let value = value.trim_matches(blank);
        let on = matches!(value.to_ascii_lowercase().as_str(), "1" | "true" | "yes");
        match key.trim_matches(blank).to_ascii_lowercase().as_str() {
            "enabled" => enabled = on,
            "pipelinehashopt" => pipeline_hash = on,
            "loglevel" => {
                let digits = value.strip_prefix('+').unwrap_or(value);
                let digits = digits.split(|c: char| !c.is_ascii_digit()).next().unwrap_or_default();
                logs = digits.contains(|c| c != '0');
            }
            _ => {}
        }
    }
    (enabled, logs, pipeline_hash)
}

#[derive(Debug, Default)]
struct LightExeInspection {
    state: String,
    shadow_patched: bool,
    extend_detail: bool,
}

fn inspect_exe_light(exe_path: &Path, manifest: &ClientManifestInfo) -> LightExeInspection {
    if !exe_path.is_file() {
        return LightExeInspection {
            state: "MISSING".to_string(),
            ..Default::default()
        };
    }
    let (Some(off_a1), Some(off_b0), Some(off_c0), Some(off_f0)) = (
        manifest.off_patch_a1,
        manifest.off_patch_b0,
        manifest.off_patch_c0,
        manifest.off_focus0,
    ) else {
        return LightExeInspection {
            state: "STOCK".to_string(),
            ..Default::default()
        };
    };
    let min_size = manifest
        .off_patch_e_asm
        .unwrap_or(off_c0)
        .max(off_f0)
        + 16;
    let Ok(meta) = fs::metadata(exe_path) else {
        return LightExeInspection {
            state: "UNKNOWN".to_string(),
            ..Default::default()
        };
    };
    if meta.len() < min_size {
        return LightExeInspection {
            state: "MISMATCH".to_string(),
            ..Default::default()
        };
    }
    let Ok(mut f) = File::open(exe_path) else {
        return LightExeInspection {
            state: "UNKNOWN".to_string(),
            ..Default::default()
        };
    };

    let read_at = |file: &mut File, off: u64, len: usize| -> Option<Vec<u8>> {
        file.seek(SeekFrom::Start(off)).ok()?;
        let mut buf = vec![0u8; len];
        file.read_exact(&mut buf).ok()?;
        Some(buf)
    };

    let stock_a1: [u8; 21] = [
        0xc7, 0x45, 0x20, 0x00, 0x00, 0xc0, 0x3f, 0xc7, 0x45, 0x24, 0x00, 0x00, 0xc0, 0x3f, 0xc7,
        0x45, 0x28, 0x00, 0x00, 0x80, 0x3f,
    ];
    let Some(a1) = read_at(&mut f, off_a1, 21) else {
        return LightExeInspection {
            state: "UNKNOWN".to_string(),
            ..Default::default()
        };
    };
    let a1_stock = a1.as_slice() == stock_a1;
    let a1_patched = !a1_stock
        && a1[0..3] == [0xc7, 0x45, 0x20]
        && a1[7..10] == [0xc7, 0x45, 0x24]
        && a1[14..17] == [0xc7, 0x45, 0x28];
    if !a1_stock && !a1_patched {
        return LightExeInspection {
            state: "MISMATCH".to_string(),
            ..Default::default()
        };
    }

    let b0 = read_at(&mut f, off_b0, 4).unwrap_or_default();
    let b0_patched = b0.as_slice() == [0x0f, 0x1f, 0x40, 0x00];

    let f0 = read_at(&mut f, off_f0, 8).unwrap_or_default();
    // movss (patched) vs mulss (stock); the rip displacement after it moves with each client.
    let focus_patched = f0.len() == 8 && f0[0..4] == [0xf3, 0x0f, 0x10, 0x05];

    let state = if b0_patched {
        "SHADOWS_ONLY"
    } else if a1_patched {
        "CASTER_ONLY"
    } else {
        "STOCK"
    };
    LightExeInspection {
        state: state.to_string(),
        shadow_patched: b0_patched,
        extend_detail: focus_patched,
    }
}

// Metadata only. DLL ownership and installed state still use their original checks.
fn proxy_build_id(path: &Path) -> Option<String> {
    // Every status call asks about the same DLLs; scanning them again costs milliseconds.
    type Cache = HashMap<PathBuf, ((u64, u128), Option<String>)>;
    static CACHE: OnceLock<Mutex<Cache>> = OnceLock::new();
    let stat = file_stat_token(path)?;
    let cache = CACHE.get_or_init(Default::default);
    if let Some((seen, id)) = cache.lock().unwrap_or_else(|e| e.into_inner()).get(path) {
        if *seen == stat {
            return id.clone();
        }
    }
    let id = read_proxy_build_id(path);
    cache.lock().unwrap_or_else(|e| e.into_inner()).insert(path.to_path_buf(), (stat, id.clone()));
    id
}

fn read_proxy_build_id(path: &Path) -> Option<String> {
    let bytes = fs::read(path).ok()?;
    let hex12 = |s: &str| s.len() == 12 && s.bytes().all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase());
    bytes.split(|&b| b == b'W').skip(1).find_map(|part| {
        let value = part.strip_prefix(b"OTGIM-BUILD:")?;
        let end = value.iter().take(32).position(|&b| b == 0)?;
        let id = std::str::from_utf8(&value[..end]).ok()?;
        let (rev, source) = id.split_once(':')?;
        let valid = rev == "unknown" || hex12(rev.strip_suffix("-dirty").unwrap_or(rev));
        (valid && hex12(source)).then(|| id.to_owned())
    })
}

// Same ordered, LF-normalized inputs as build_proxy.py's proxy_source_id.
fn proxy_source_id(dir: &Path) -> Option<String> {
    if !dir.join("build_proxy.py").is_file() {
        return None;
    }
    let mut files = Vec::new();
    for folder in ["", "shaders/main", "shaders/nvidia", "shaders/amd"] {
        let Ok(entries) = fs::read_dir(dir.join(folder)) else { continue };
        let start = files.len();
        for entry in entries {
            let path = entry.ok()?.path();
            let name = path.file_name()?.to_str()?;
            if name != "test_proxy.cpp" && (name == "build_proxy.py" ||
                matches!(path.extension().and_then(|s| s.to_str()), Some("cpp" | "h" | "hlsl" | "hlsli" | "S" | "def"))) {
                files.push(path);
            }
        }
        files[start..].sort();
    }
    // Hash again only when a source's size or time changes.
    type Stamp = Vec<(PathBuf, (u64, u128))>;
    static CACHE: Mutex<Option<(Stamp, String)>> = Mutex::new(None);
    let stamp = files.iter().map(|p| Some((p.clone(), file_stat_token(p)?))).collect::<Option<Stamp>>()?;
    if let Some((seen, id)) = CACHE.lock().unwrap_or_else(|e| e.into_inner()).as_ref() {
        if *seen == stamp {
            return Some(id.clone());
        }
    }
    let mut digest = Sha256::new();
    for path in files {
        digest.update(path.strip_prefix(dir).ok()?.to_str()?.replace('\\', "/"));
        digest.update([0]);
        digest.update(fs::read_to_string(path).ok()?.replace("\r\n", "\n"));
        digest.update([0]);
    }
    let id = hex_lower(&digest.finalize())[..12].to_owned();
    *CACHE.lock().unwrap_or_else(|e| e.into_inner()) = Some((stamp, id.clone()));
    Some(id)
}

/// The game version when version.xml is not the build Apply accepts. Unreadable counts as ours.
fn other_client_build(game_dir: &str, manifest: &ClientManifestInfo) -> Option<String> {
    let expected = manifest.build.as_ref()?;
    let xml = fs::read_to_string(Path::new(game_dir).join("version.xml")).ok()?;
    let found = ["version", "client", "realm"].map(|tag| xml_text(&xml, tag));
    (found != expected.each_ref().map(String::as_str)).then(|| format!("{} ({})", found[0], found[2]))
}

/// Proxy builds from before the DLL carried its INI name. Same list as LEGACY_PROXY_SHA256 in shadows/exe_patches.py.
const LEGACY_PROXY_SHA256: [&str; 8] = [
    "8555786bccb30ed5d490b44fc1e853e3251e46166301e1aaea47ee545858311d",
    "be4bbbe7aa3ef8e4e76658857996d401ac1e545d6c2e27b424d581a991932c0c",
    "5bbd662ed3220f4b4c9d654aa2b2036a95b113f15b9f36964a7ceee1960678aa",
    "e7edcd1506daa8a6d8d09d25617c78bd93ab3c694f7820ce061f652d749b059f",
    "fe7c655a2b7315cc7d3a9d1e9241580f14019d500c805f896340a5d409d82cc9",
    "141e71cc54984ebe36476d1293a9177d2afaa55b2393925dc8161d3226ef4427",
    "751475d40df46e4ec9fa3837d6c9615fe83be436d5a89462038be12d58a3c02b",
    "23480dfe370c1cfc0f0fec5a13969bbf42b1e9dc828168023e1d311ef9d7ebe8",
];

/// Whether a DLL is one of our builds, as in `proxy_artifact_status` (shadows/profile_apply.py): it names our INI file.
fn is_our_dll(path: &Path, ini_name: &str) -> bool {
    type Cache = HashMap<PathBuf, ((u64, u128), bool)>;
    static CACHE: Mutex<Option<Cache>> = Mutex::new(None);
    let Some(stat) = file_stat_token(path) else { return false };
    if let Some((seen, ours)) = CACHE.lock().unwrap_or_else(|e| e.into_inner()).as_ref().and_then(|c| c.get(path)) {
        if *seen == stat {
            return *ours;
        }
    }
    let Ok(bytes) = fs::read(path) else { return false }; // Not cached: the file may only be locked for now.
    let marker: Vec<u8> = ini_name.encode_utf16().flat_map(u16::to_le_bytes).collect();
    let ours = bytes.windows(marker.len()).any(|part| part == marker)
        || sha256_file_cached(path).is_some_and(|hash| LEGACY_PROXY_SHA256.contains(&hash.as_str()));
    CACHE.lock().unwrap_or_else(|e| e.into_inner()).get_or_insert_default().insert(path.to_path_buf(), (stat, ours));
    ours
}

fn dll_install_state(installed_path: &Path, dist_path: &Path, ini_name: &str) -> (&'static str, bool, bool) {
    if !installed_path.is_file() {
        return ("absent", false, false);
    }
    if dist_path.is_file() {
        if let (Some(a), Some(b)) = (sha256_file_cached(installed_path), sha256_file_cached(dist_path)) {
            if a == b {
                return ("current", true, true);
            }
        }
    }
    if is_our_dll(installed_path, ini_name) { ("outdated", false, true) } else { ("unrecognized", false, false) }
}

// As in shadows/track_mud_tiles.py.
const TRACK_MUD_VERSION: u32 = 2;
const TRACK_MUD_TILES: u32 = 7;
const TRACK_MUD_TILE_BYTES: u32 = 1_463_664;
const TRACK_MUD_FILE_BYTES: u64 = 16 + (32 + TRACK_MUD_TILE_BYTES as u64) * TRACK_MUD_TILES as u64;

fn track_mud_header() -> [u8; 16] {
    let mut header = [0; 16];
    for (to, value) in header.chunks_exact_mut(4).zip([0x5454_4757, TRACK_MUD_VERSION, TRACK_MUD_TILES, TRACK_MUD_TILE_BYTES]) {
        to.copy_from_slice(&value.to_le_bytes());
    }
    header
}

/// The proxy starts a new log at 512 KB, so this covers all of it in practice.
const TRACK_MUD_LOG_BYTES: u64 = 1 << 20;

/// Whether the installed ground textures are complete and of this version.
fn track_mud_tiles_valid(path: &Path) -> bool {
    let mut header = [0; 16];
    File::open(path).is_ok_and(|mut file| {
        file.metadata().is_ok_and(|m| m.len() == TRACK_MUD_FILE_BYTES)
            && file.read_exact(&mut header).is_ok()
            && header == track_mud_header()
    })
}

/// What the proxy last logged about 3D track mud, in plain words. None if the DLL or the ground textures were written after the log.
fn track_mud_last_status(win64: &Path) -> Option<&'static str> {
    let modified = |name: &str| fs::metadata(win64.join(name)).and_then(|m| m.modified()).ok();
    let log = modified("eu_shadow_proxy.log")?;
    if ["eu_shadow_track_mud.bin", "d3d11.dll"].iter().any(|name| modified(name).is_none_or(|applied| applied > log)) {
        return None;
    }
    let mut file = File::open(win64.join("eu_shadow_proxy.log")).ok()?;
    let length = file.metadata().ok()?.len();
    file.seek(SeekFrom::Start(length.saturating_sub(TRACK_MUD_LOG_BYTES))).ok()?;
    let mut bytes = Vec::new();
    file.take(TRACK_MUD_LOG_BYTES).read_to_end(&mut bytes).ok()?;
    let text = String::from_utf8_lossy(&bytes);
    let code = text.lines().rev().find_map(|line| line.split_once("Track mud status: "))?.1.trim();
    // kStatusNames in shadows/proxy/track_mud.cpp, and the two start lines in config.cpp.
    Some(match code {
        "started" => "the game started, but no battle was seen",
        "inactive" => "off, because of safe mode or an unsupported game version",
        "no-mod" => "no data from the in-game mod",
        "wrong-data" => "the in-game mod and the graphics DLL don't match",
        "waiting" => "ready, but no battle was seen",
        "stale" => "the in-game mod stopped sending data",
        "no-shader" => "the game's track shaders weren't recognized",
        "no-draw" => "no tracks were drawn",
        "no-tank" => "tracks were drawn, but matched no tank",
        "wrong-pass" => "tracks were drawn in an unexpected way",
        "building" => "still preparing the mud",
        "no-mesh" => "the mud couldn't be prepared",
        "clean" => "ready, but the tracks near you were clean",
        "drawing" => "mud was drawn",
        "no-textures" => "the ground textures could not be loaded, apply again",
        "failed" => "the graphics card refused the effect",
        _ => return None,
    })
}

fn inspect_native_shadow(
    game_dir: &str,
    shadows: &Map<String, Value>,
    version: &str,
    manifest: &ClientManifestInfo,
    app_root: &Path,
) -> (Value, Map<String, Value>) {
    let verified_ver = manifest.version.as_str();
    let win64 = Path::new(game_dir).join("win64");
    let exe_path = win64.join("WorldOfTanks.exe");
    let exe_present = exe_path.is_file();
    let proxy_dll_path = win64.join("d3d11.dll");
    let proxy_dll = proxy_dll_path.is_file();
    let proxy_ini_path = win64.join("eu_shadow_proxy.ini");
    let cpu_dll_path = win64.join("version.dll");
    let cpu_dll = cpu_dll_path.is_file();
    let cpu_ini_path = win64.join("wot_cpu_opt.ini");


    let exe_insp = inspect_exe_light(&exe_path, manifest);
    let other_version = if version.is_empty() || version == verified_ver {
        other_client_build(game_dir, manifest)
    } else {
        Some(version.to_owned())
    };
    let mut version_match = other_version.is_none();
    let mut blocked_reason = other_version.as_ref().map_or_else(String::new, |found| {
        format!("This needs game version {verified_ver}; yours is {found}.")
    });
    if matches!(exe_insp.state.as_str(), "MISMATCH" | "UNKNOWN") {
        version_match = false;
        if blocked_reason.is_empty() {
            blocked_reason = format!(
                "WorldOfTanks.exe build does not match verified {verified_ver} offsets ({})",
                exe_insp.state
            );
        }
    }

    let want_atlas = shadows.get("universal_atlas").and_then(|v| v.as_bool()).unwrap_or(false);
    let want_cpu = shadows.get("cpu_opt").and_then(|v| v.as_bool()).unwrap_or(true);
    let want_exe = shadows.get("exe_shadow_patch").and_then(|v| v.as_bool()).unwrap_or(false);
    let want_ext = shadows.get("extend_shadow_detail").and_then(|v| v.as_bool()).unwrap_or(false);
    let want_sharp = shadows.get("sharp_scenery_shadows").and_then(|v| v.as_bool()).unwrap_or(false);
    let want_focus = shadows.get("sniper_shadow_focus").and_then(|v| v.as_bool()).unwrap_or(want_atlas);
    let want_sss = shadows.get("own_tank_sss").and_then(|v| v.as_bool()).unwrap_or(false);
    let want_track_mud = shadows.get("track_mud").and_then(|v| v.as_bool()).unwrap_or(false);
    let want_track_blur = shadows.get("track_blur").and_then(|v| v.as_bool()).unwrap_or(false);
    let want_track_blur_strength = shadow_int(shadows, "track_blur_strength");
    let want_fast_taa = shadows.get("fast_taa").and_then(|v| v.as_bool()).unwrap_or(false);
    let want_taa_sharpness = shadow_int(shadows, "taa_sharpness");
    let want_spread_bones = shadows.get("spread_bone_uploads").and_then(|v| v.as_bool()).unwrap_or(false);
    let want_pipeline_hash = shadows.get("pipeline_hash_opt").and_then(|v| v.as_bool()).unwrap_or(false);
    let want_reflections = ["screen_space_reflections", "ssr_surface_reflections", "ssr_water_reflections", "ssr_water_shader", "water_wakes"]
        .map(|key| shadows.get(key).and_then(Value::as_bool).unwrap_or(false));
    let want_logs = shadows.get("diagnostic_logs").and_then(|v| v.as_bool()).unwrap_or(true);
    let want_scale = shadow_int(shadows, "atlas_scale");
    let any_want = want_atlas || want_cpu || want_exe || want_ext;

    let dist_proxy = app_root.join("shadows").join("dist").join("proxy").join("d3d11.dll");
    let dist_cpu = app_root.join("shadows").join("dist").join("cpu_opt").join("version.dll");
    let app_build = proxy_build_id(&dist_proxy);
    let stale = app_build.as_deref().is_some_and(|id| {
        proxy_source_id(&app_root.join("shadows/proxy")).is_some_and(|hash| !id.ends_with(&hash))
    });
    let (proxy_state, current_proxy, recognized_proxy) = if proxy_dll {
        if dist_proxy.is_file() {
            dll_install_state(&proxy_dll_path, &dist_proxy, "eu_shadow_proxy.ini")
        } else {
            // Without a local dist build to hash-compare against, treat proxy+INI as current
            let has_ini = proxy_ini_path.is_file();
            if has_ini { ("current", true, true) } else { ("unrecognized", false, false) }
        }
    } else {
        ("absent", false, false)
    };
    let (cpu_opt_state, current_cpu, recognized_cpu) = if cpu_dll {
        if dist_cpu.is_file() {
            dll_install_state(&cpu_dll_path, &dist_cpu, "wot_cpu_opt.ini")
        } else {
            let has_ini = cpu_ini_path.is_file();
            if has_ini { ("current", true, true) } else { ("unrecognized", false, false) }
        }
    } else {
        ("absent", false, false)
    };

    // The game runs an empty INI with its defaults, and reads encodings this program does not.
    let ini_present = proxy_ini_path.is_file();
    // Defaults and limits as in shadows/proxy/config.cpp, so this is what the game runs with.
    let ini_int = |key: &str, default: i32| proxy_ini_int(&proxy_ini_path, key, default);
    let ini_on = |key: &str, default: i32| ini_int(key, default) != 0;
    let ini_enabled = ini_present && ini_on("Enabled", 1);
    let ini_atlas_scale = i64::from(ini_int("AtlasScale", 3).clamp(1, 4));
    let ini_scenery_detail = ini_on("SceneryDistanceDetail", 0);
    let ini_sniper_shadow_focus = ini_on("SniperShadowFocus", 1);
    let ini_own_tank_sss = ini_on("OwnTankSSS", 0);
    // The proxy keeps the stock look without the ground textures that Apply makes.
    let ini_track_mud = ini_on("TrackMud", 0) && track_mud_tiles_valid(&proxy_ini_path.with_file_name("eu_shadow_track_mud.bin"));
    let ini_track_blur = ini_on("TrackBlur", 0);
    let ini_track_blur_strength = i64::from(ini_int("TrackBlurStrength", 5).clamp(1, 10));
    let ini_fast_taa = ini_on("FastTAA", 0);
    let ini_taa_sharpness = i64::from(ini_int("TAASharpness", 0).min(10));
    let ini_spread_bones = ini_on("SpreadBoneUploads", 0);
    // The proxy ignores the parts unless SSRv34 is on, and the wakes without its water.
    let ini_ssr_v34 = ini_on("SSRv34", 0);
    let ini_water_shader = ini_ssr_v34 && ini_on("WaterSurfaceShader", 0);
    let ini_reflections = [
        ini_ssr_v34,
        ini_ssr_v34 && ini_on("SSRSurfaces", 1),
        ini_ssr_v34 && ini_on("SSRWaterRec", 1),
        ini_water_shader,
        ini_water_shader && ini_on("WaterWakes", 0),
    ];
    let ini_logs = ini_int("LogLevel", 1) as i32 > 0;

    let (cpu_ini_ok, cpu_ini_logs, cpu_ini_pipeline_hash) = read_cpu_ini(&cpu_ini_path);

    let expected_exe_state = if want_exe {
        "SHADOWS_ONLY"
    } else if want_atlas {
        "CASTER_ONLY"
    } else {
        "STOCK"
    };
    let exe_matches = if any_want {
        exe_insp.state == expected_exe_state && exe_insp.extend_detail == want_ext
    } else {
        exe_insp.state == "STOCK"
    };
    let proxy_matches = if want_atlas {
        current_proxy
            && ini_enabled
            && ini_atlas_scale == want_scale
            && ini_scenery_detail == want_sharp
            && ini_sniper_shadow_focus == want_focus
            && ini_own_tank_sss == want_sss
            && ini_track_mud == want_track_mud
            && ini_track_blur == want_track_blur
            && ini_track_blur_strength == want_track_blur_strength
            && ini_fast_taa == want_fast_taa
            && ini_taa_sharpness == want_taa_sharpness
            && ini_spread_bones == want_spread_bones
            && ini_reflections == want_reflections
            && ini_logs == want_logs
    } else {
        !recognized_proxy
    };
    let cpu_opt_matches = if want_cpu {
        current_cpu && cpu_ini_ok && cpu_ini_logs == want_logs && cpu_ini_pipeline_hash == want_pipeline_hash
    } else {
        !recognized_cpu
    };

    let recognized_patch = matches!(exe_insp.state.as_str(), "SHADOWS_ONLY" | "CASTER_ONLY");
    let needs_apply = exe_present
        && ((any_want && (!exe_matches || !proxy_matches || !cpu_opt_matches))
            || (!any_want && (recognized_proxy || recognized_cpu || recognized_patch)));
    // Apply removes our files from a game version we do not support, unless its EXE is one we patched.
    let cleanup_only = needs_apply && !any_want && !recognized_patch && other_version.is_some();
    if cleanup_only {
        blocked_reason.clear();
    }

    let atlas_active = proxy_dll && ini_enabled;
    let cpu_active = cpu_dll && cpu_ini_ok;
    let sharp_active = atlas_active && ini_scenery_detail;
    let focus_active = atlas_active && ini_sniper_shadow_focus;
    let sss_active = atlas_active && ini_own_tank_sss;
    let track_mud_active = atlas_active && ini_track_mud;
    let track_blur_active = atlas_active && ini_track_blur;
    let fast_taa_active = atlas_active && ini_fast_taa;
    let spread_bones_active = atlas_active && ini_spread_bones;
    let pipeline_hash_active = cpu_active && cpu_ini_pipeline_hash;
    let [ssr_active, surfaces_active, water_active, water_shader_active, wakes_active] = ini_reflections.map(|on| atlas_active && on);

    let native_shadow = json!({
        "supported": true,
        "exe_present": exe_present,
        "exe_state": exe_insp.state,
        "proxy_state": proxy_state,
        "proxy_build": proxy_build_id(&proxy_dll_path),
        "proxy_app_build": app_build,
        "proxy_build_stale": stale,
        "cpu_opt_state": cpu_opt_state,
        "exe_matches": exe_matches,
        "proxy_matches": proxy_matches,
        "cpu_opt_matches": cpu_opt_matches,
        "atlas_scale": if ini_present { Value::from(ini_atlas_scale) } else { Value::Null },
        "expected_version": verified_ver,
        "version_match": version_match,
        "verified_version": verified_ver,
        "blocked_reason": blocked_reason,
        "any_enabled": any_want,
        "proxy_installed": proxy_dll,
        "cpu_opt_installed": cpu_dll,
        "needs_apply": needs_apply,
        "cleanup_only": cleanup_only,
    });

    let mut feature_states = Map::new();
    for key in native_feature_keys() {
        let want = shadows.get(*key).and_then(|v| v.as_bool()).unwrap_or(false);
        let active = match *key {
            "exe_shadow_patch" => exe_insp.shadow_patched,
            "extend_shadow_detail" => exe_insp.extend_detail,
            "universal_atlas" => atlas_active,
            "sharp_scenery_shadows" => sharp_active,
            "sniper_shadow_focus" => focus_active,
            "own_tank_sss" => sss_active,
            "track_mud" => track_mud_active,
            "track_blur" => track_blur_active,
            "fast_taa" => fast_taa_active,
            "spread_bone_uploads" => spread_bones_active,
            "screen_space_reflections" => ssr_active,
            "ssr_surface_reflections" => surfaces_active,
            "ssr_water_reflections" => water_active,
            "ssr_water_shader" => water_shader_active,
            "water_wakes" => wakes_active,
            "cpu_opt" => cpu_active,
            "pipeline_hash_opt" => pipeline_hash_active,
            _ => false,
        };
        let matches = match *key {
            "exe_shadow_patch" => exe_insp.shadow_patched == want && (!want || exe_matches),
            "extend_shadow_detail" => exe_insp.extend_detail == want && (!want || exe_matches),
            "universal_atlas" => proxy_matches && atlas_active == want,
            "sharp_scenery_shadows" => proxy_matches && sharp_active == want,
            "sniper_shadow_focus" => proxy_matches && focus_active == want,
            "own_tank_sss" => proxy_matches && sss_active == want,
            "track_mud" => proxy_matches && track_mud_active == want,
            "track_blur" => proxy_matches && track_blur_active == want,
            "fast_taa" => proxy_matches && fast_taa_active == want,
            "spread_bone_uploads" => proxy_matches && spread_bones_active == want,
            "screen_space_reflections" | "ssr_surface_reflections" | "ssr_water_reflections" | "ssr_water_shader" | "water_wakes" => {
                proxy_matches && active == want
            }
            "cpu_opt" => cpu_opt_matches && cpu_active == want,
            "pipeline_hash_opt" => cpu_opt_matches && pipeline_hash_active == want,
            _ => active == want,
        };
        let (st, detail) = if want && !version_match {
            ("paused", "Paused until WOT G.I.M supports this game version")
        } else if !exe_present {
            if want {
                ("pending", "WorldOfTanks.exe wasn't found")
            } else {
                ("off", "Not turned on")
            }
        } else if want {
            if active && matches {
                ("applied", "Active in the game")
            } else {
                ("pending", "Apply to game to use this")
            }
        } else if active {
            ("pending", "Goes away at the next apply")
        } else {
            ("off", "Not turned on")
        };
        let last = if *key == "track_mud" && st == "applied" { track_mud_last_status(&win64) } else { None };
        let detail = last.map_or_else(|| detail.to_owned(), |last| format!("{detail}. Last game: {last}."));
        feature_states.insert((*key).to_string(), json!({"state": st, "detail": detail}));
    }

    (native_shadow, feature_states)
}

pub fn get_unified_status(
    game_dir: &str,
    out_dir: &str,
    cfg: &Value,
    app_root: &Path,
    include_diagnostics: bool,
) -> Value {
    let cfg = &edition_config(cfg, app_root);
    let client_info = detect_client_paths(game_dir);
    let mods_dir = &client_info.mods_dir;
    let version = &client_info.version;
    let valid_client = client_info.valid;

    let shadows_cfg = normalize_shadows(cfg.get("shadows"));
    let camo_paths = selected_camo_paths(cfg);
    let include_camos = cfg
        .get("include_camos")
        .and_then(|v| v.as_bool())
        .unwrap_or(true)
        && !camo_paths.is_empty();

    let mode = cfg["upscale_mode"].as_str().unwrap_or("ai");
    let marker = format!("[upscale:{mode}]");
    let mode_matches = |xml: &str| xml.contains(&marker) || (mode == "ai" && !xml.contains("[upscale:"));
    let inspect_pkg = |w_name: &str| -> (bool, bool, bool, u64) {
        let repo_p = Path::new(out_dir).join(w_name);
        let client_p = if mods_dir.is_empty() {
            PathBuf::new()
        } else {
            Path::new(mods_dir).join(w_name)
        };
        let built = repo_p.is_file();
        let client_exists = !mods_dir.is_empty() && client_p.is_file();
        let repo_size = if built {
            fs::metadata(&repo_p).map(|m| m.len()).unwrap_or(0)
        } else {
            0
        };
        let client_size = if client_exists {
            fs::metadata(&client_p).map(|m| m.len()).unwrap_or(0)
        } else {
            0
        };
        let size = if built { repo_size } else { client_size };
        let synced = built
            && client_exists
            && repo_size == client_size
            && sha256_file_cached(&repo_p)
                .zip(sha256_file_cached(&client_p))
                .map(|(a, b)| a == b)
                .unwrap_or(false);
        (built, synced, client_exists, size)
    };

    // Core package
    let (core_built, core_copy_synced, core_client_exists, core_size) = inspect_pkg(CORE_WOTMOD);
    let studio_path = Path::new(out_dir).join(REPLAY_STUDIO_WOTMOD);
    // Texture packages depend on settings (detail scales, models, overrides) only Python can turn into a recipe.
    let has_textures = Path::new(out_dir).join(CAMOS_WOTMOD).is_file()
        || cfg["tanks"].as_array().is_some_and(|tanks| !tanks.is_empty());
    let signatures = if core_built || has_textures || studio_path.is_file() {
        let mut request = cfg.clone();
        if let Some(obj) = request.as_object_mut() {
            obj.insert("_out_dir".to_string(), Value::from(out_dir));
        }
        expected_signatures(app_root, &request)
    } else {
        None
    };
    let core_sig_ok = core_built
        && package_sig_matches(&Path::new(out_dir).join(CORE_WOTMOD), "core", signatures.as_ref());
    let core_rebuild = core_built && !core_sig_ok;
    let core_synced = core_copy_synced && core_sig_ok;
    let mut core_features = Map::new();
    for k in vfs_feature_keys() {
        core_features.insert(
            (*k).to_string(),
            Value::Bool(shadows_cfg.get(*k).and_then(|v| v.as_bool()).unwrap_or(false)),
        );
    }
    let core_status = json!({
        "wotmod": CORE_WOTMOD,
        "built": core_built,
        "synced": core_synced,
        "rebuild": core_rebuild,
        "size": core_size,
        "features": core_features,
    });

    // Tanks
    let styles = equipped_styles();
    let no_styles = BTreeSet::new();
    let mut tanks_list = Vec::new();
    let mut tanks_build = Vec::new();
    let mut tanks_sync = Vec::new();
    let mut enabled_wotmods = HashSet::new();
    enabled_wotmods.insert(CORE_WOTMOD.to_ascii_lowercase());

    if let Some(arr) = cfg.get("tanks").and_then(|v| v.as_array()) {
        for item in arr {
            let Some(entry) = item.as_object() else { continue };
            let key = tank_key_for(entry);
            let raw_w = entry.get("wotmod").and_then(|v| v.as_str());
            let w_name = normalize_tank_wotmod(&key, raw_w)
                .unwrap_or_else(|_| format!("wotgim_tank_{key}.wotmod"));
            let enabled = entry.get("enabled").and_then(|v| v.as_bool()).unwrap_or(true);
            let (built, copy_synced, _ce, size) = inspect_pkg(&w_name);
            let w_path = Path::new(out_dir).join(&w_name);
            let meta = if built { read_wotmod_meta(&w_path) } else { None };
            let marked = meta.as_ref().map(|m| m.has_mip_badges).unwrap_or(false);
            let want_badges = entry
                .get("mark_badges")
                .and_then(|v| v.as_bool())
                .unwrap_or(false);
            let has_dds = meta.as_ref().map(|m| !m.dds_entries.is_empty()).unwrap_or(false);
            let dir = entry.get("vehicle_dir").and_then(Value::as_str).unwrap_or("");
            let equipped = styles.get(dir).unwrap_or(&no_styles);
            let matches = built && has_dds && marked == want_badges
                && meta.as_ref().is_some_and(|m| mode_matches(&m.meta_xml) && tank_styles_match(m, equipped))
                && signatures.as_ref().and_then(|s| s["tanks"][key.as_str()].as_bool()) != Some(false);
            let rebuild = built && !matches;
            let synced = copy_synced && matches;

            if enabled {
                enabled_wotmods.insert(w_name.to_ascii_lowercase());
                if !matches {
                    tanks_build.push(key.clone());
                } else if !copy_synced {
                    tanks_sync.push(key.clone());
                }
            }

            let am_override = entry
                .get("am_scale")
                .and_then(|v| v.as_i64())
                .filter(|&v| v == 2 || v == 4);
            let anm_override = entry
                .get("anm_scale")
                .and_then(|v| v.as_i64())
                .filter(|&v| v == 1 || v == 2 || v == 4);
            let display = entry
                .get("display_name")
                .and_then(|v| v.as_str())
                .or_else(|| entry.get("vehicle_dir").and_then(|v| v.as_str()))
                .unwrap_or(&key);
            tanks_list.push(json!({
                "key": key,
                "display_name": display,
                "nation": entry.get("nation").and_then(|v| v.as_str()).unwrap_or(""),
                "vehicle_dir": entry.get("vehicle_dir").and_then(|v| v.as_str()).unwrap_or(""),
                "wotmod": w_name,
                "enabled": enabled,
                "built": built,
                "synced": synced,
                "size": size,
                "marked": marked,
                "rebuild": rebuild,
                "am_scale": effective_tank_am_scale(entry, cfg),
                "anm_scale": effective_tank_anm_scale(entry, cfg),
                "am_scale_override": am_override,
                "anm_scale_override": anm_override,
            }));
        }
    }

    // Camos
    let (camos_built, camos_copy_synced, camos_client_exists, camos_size) =
        inspect_pkg(CAMOS_WOTMOD);
    let c_meta = if camos_built {
        read_wotmod_meta(&Path::new(out_dir).join(CAMOS_WOTMOD))
    } else {
        None
    };
    let camos_marked = c_meta.as_ref().map(|m| m.has_mip_badges).unwrap_or(false);
    let want_camo_badges = cfg
        .get("camo_mark_badges")
        .and_then(|v| v.as_bool())
        .unwrap_or(false);
    let selection_matches = include_camos
        && camos_built
        && c_meta
            .as_ref()
            .map(|m| mode_matches(&m.meta_xml) && camos_entries_match(m, &camo_paths))
            .unwrap_or(false)
        && signatures.as_ref().and_then(|s| s["camos"].as_bool()) != Some(false);
    let camos_rebuild = camos_built && include_camos && (!selection_matches || camos_marked != want_camo_badges);
    let camos_synced = camos_copy_synced && selection_matches && !camos_rebuild;
    let camo_scale_override = cfg
        .get("camo_scale")
        .and_then(|v| v.as_i64())
        .filter(|&v| v == 2 || v == 4);
    let camos_status = json!({
        "enabled": include_camos,
        "wotmod": CAMOS_WOTMOD,
        "built": camos_built,
        "synced": camos_synced,
        "size": camos_size,
        "selected_count": camo_paths.len(),
        "selection_matches": selection_matches,
        "error": "",
        "marked": camos_marked,
        "mark_badges": want_camo_badges,
        "rebuild": camos_rebuild,
        "scale": effective_camo_scale(cfg),
        "scale_override": camo_scale_override,
    });

    // Attachments
    let att_ids = selected_attachment_ids(cfg);
    let att_assets = resolve_attachment_assets(game_dir, &att_ids);
    let att_packed = without_tank_textures(&att_assets, cfg);
    // Everything picked is already in a tank package: there is nothing to put in this one.
    let att_all_owned = !att_assets.is_empty() && att_packed.values().all(|a| a.textures.is_empty());
    let want_att_scale = cfg
        .get("defaults")
        .and_then(|d| d.get("attachment_scale"))
        .and_then(|v| v.as_i64())
        .filter(|&v| v == 2 || v == 4)
        .unwrap_or(2);
    let (att_built, att_synced, att_client_exists, att_size) = inspect_pkg(ATTACHMENT_WOTMOD);
    let att_built = att_built
        && read_wotmod_meta(&Path::new(out_dir).join(ATTACHMENT_WOTMOD))
            .is_some_and(|m| mode_matches(&m.meta_xml) && attachments_entries_match(&m, &att_packed, want_att_scale));
    let att_synced = att_built && att_synced;
    let att_action = if !att_ids.is_empty() && !att_all_owned {
        if !att_built {
            "build"
        } else if !att_synced {
            "sync"
        } else {
            ""
        }
    } else if att_client_exists {
        "remove"
    } else {
        ""
    };
    // Names and texture sizes for the 3D attachments page (the same fields the Python planner sends).
    let att_items: Vec<Value> = att_ids
        .iter()
        .filter_map(|id| att_assets.get(id))
        .map(|a| json!({"id": a.id, "name": a.name, "textures": a.textures}))
        .collect();
    let attachments_status = json!({
        "enabled": !att_ids.is_empty(),
        "items": att_items,
        "wotmod": ATTACHMENT_WOTMOD,
        "selected_count": att_ids.len(),
        "built": att_built,
        "installed": att_client_exists,
        "synced": att_synced,
        "size": att_size,
        "action": att_action,
        "error": "",
    });

    // Camera Studio
    let studio_enabled = cfg
        .get("replay_cam_enabled")
        .and_then(|v| v.as_bool())
        .unwrap_or(true);
    let (st_file, st_copy_synced, st_client_exists, st_size) = inspect_pkg(REPLAY_STUDIO_WOTMOD);
    let st_built = st_file && package_sig_matches(&studio_path, "studio", signatures.as_ref());
    let st_synced = st_built && st_copy_synced;
    let st_action = if studio_enabled {
        if !st_built {
            "build"
        } else if !st_synced {
            "sync"
        } else {
            ""
        }
    } else if st_client_exists {
        "remove"
    } else {
        ""
    };
    let replay_studio = json!({
        "enabled": studio_enabled,
        "wotmod": REPLAY_STUDIO_WOTMOD,
        "built": st_built,
        "installed": st_client_exists,
        "synced": st_synced,
        "size": st_size,
        "action": st_action,
        "error": "",
    });

    // Native shadow & client patch version check
    let manifest = read_client_manifest(app_root);
    let verified_ver = manifest.version.clone();
    let (native_shadow, native_feature_states) =
        inspect_native_shadow(game_dir, &shadows_cfg, version, &manifest, app_root);
    let client_match = native_shadow
        .get("version_match")
        .and_then(|v| v.as_bool())
        .unwrap_or(!valid_client || version == &verified_ver);

    // Detect standalone WOT-GIM-particles*.wotmod conflicts in mods_dir
    let mut particle_conflicts = Vec::new();
    if valid_client {
        if let Ok(rd) = fs::read_dir(mods_dir) {
            for entry in rd.flatten() {
                let name = entry.file_name().to_string_lossy().to_string();
                let low = name.to_ascii_lowercase();
                if low.ends_with(".wotmod") && low.contains("particles") && low.contains("wot-gim") {
                    particle_conflicts.push(name);
                }
            }
        }
    }

    let mut shadow_features = Map::new();
    for key in vfs_feature_keys() {
        let want = shadows_cfg.get(*key).and_then(|v| v.as_bool()).unwrap_or(false);
        let (st, detail) = if *key == "particle_optimization" && want && !particle_conflicts.is_empty() {
            ("conflict", "Duplicate standalone particle mod found in mods folder")
        } else if client_specific_vfs_keys().contains(key) && want && !client_match {
            ("paused", "Paused until WOT G.I.M supports this game version")
        } else if want {
            if core_synced {
                ("applied", "In the graphics pack")
            } else {
                ("pending", "Apply to game to use this")
            }
        } else if core_synced {
            ("off", "Not in the graphics pack")
        } else if core_client_exists {
            ("pending", "Goes away at the next apply")
        } else {
            ("off", "Not turned on")
        };
        shadow_features.insert((*key).to_string(), json!({"state": st, "detail": detail}));
    }
    for (k, v) in native_feature_states {
        shadow_features.insert(k, v);
    }

    // Detect disabled or orphan owned tank .wotmod files installed in mods_dir
    let mut tanks_remove = Vec::new();
    if valid_client {
        if let Ok(rd) = fs::read_dir(mods_dir) {
            for entry in rd.flatten() {
                let fp = entry.path();
                if !fp.is_file() {
                    continue;
                }
                let fname = entry.file_name().to_string_lossy().to_string();
                let low = fname.to_ascii_lowercase();
                if !low.ends_with(".wotmod")
                    || enabled_wotmods.contains(&low)
                    || low == CAMOS_WOTMOD
                    || low == ATTACHMENT_WOTMOD
                    || low == REPLAY_STUDIO_WOTMOD
                    || SUPERSEDED_WOTMODS.iter().any(|s| s.eq_ignore_ascii_case(&low))
                {
                    continue;
                }
                if let Some(meta) = read_wotmod_meta(&fp) {
                    if meta.meta_id.starts_with("local.tank4k.") {
                        tanks_remove.push(fname);
                    }
                }
            }
        }
        tanks_remove.sort();
    }

    // Superseded / orphan cleanup check
    let mut superseded_remove = Vec::new();
    if valid_client {
        for &legacy in SUPERSEDED_WOTMODS {
            let in_mods = Path::new(mods_dir).join(legacy).is_file();
            let in_out = Path::new(out_dir).join(legacy).is_file();
            if in_mods || in_out {
                let p = if in_mods {
                    Path::new(mods_dir).join(legacy)
                } else {
                    Path::new(out_dir).join(legacy)
                };
                if read_wotmod_meta(&p)
                    .map(|m| is_owned_meta_id(&m.meta_id))
                    .unwrap_or(false)
                {
                    superseded_remove.push(legacy.to_string());
                }
            }
        }
    }

    let core_build = !core_sig_ok;
    let core_sync = !core_build && !core_copy_synced;
    let camos_build = include_camos && (!selection_matches || camos_rebuild);
    let camos_sync = include_camos && selection_matches && !camos_rebuild && !camos_copy_synced;
    let camos_remove = !include_camos && camos_client_exists;
    let native_needed = native_shadow["needs_apply"].as_bool().unwrap_or(false);
    let native_apply = native_needed
        && ["version_match", "cleanup_only"]
            .iter()
            .any(|key| native_shadow[*key].as_bool().unwrap_or(false));

    let mut summary = Vec::new();
    if !superseded_remove.is_empty() || camos_remove || !tanks_remove.is_empty() {
        summary.push("Clean up outdated packages".to_string());
    }
    if core_build {
        summary.push(format!("Build & sync {CORE_WOTMOD}"));
    } else if core_sync {
        summary.push(format!("Sync {CORE_WOTMOD}"));
    }
    for k in &tanks_build {
        summary.push(format!("Build & sync {k}"));
    }
    for k in &tanks_sync {
        summary.push(format!("Sync {k}"));
    }
    if camos_build {
        summary.push(format!("Build & sync {CAMOS_WOTMOD}"));
    } else if camos_sync {
        summary.push(format!("Sync {CAMOS_WOTMOD}"));
    }
    if !att_action.is_empty() {
        summary.push(format!("{} 3D Attachments", att_action));
    }
    if !st_action.is_empty() {
        summary.push(format!("{} Camera Studio", st_action));
    }
    if native_apply {
        summary.push("Apply Native EXE, Proxy & CPU Optimizer".to_string());
    }

    let total_actions = summary.len();
    let sync_state = if total_actions == 0 {
        "synced"
    } else if !core_built || !core_client_exists {
        "missing"
    } else {
        "outdated"
    };

    let sync_plan = json!({
        "valid": valid_client,
        "total_actions": total_actions,
        "summary": summary,
        "core_build": core_build,
        "core_sync": core_sync,
        "data_cache_refresh": false,
        "tanks_build": tanks_build,
        "tanks_sync": tanks_sync,
        "tanks_remove": tanks_remove,
        "camos_build": camos_build,
        "camos_sync": camos_sync,
        "camos_remove": camos_remove,
        "camos_error": "",
        "attachments_action": att_action,
        "attachments_error": "",
        "replay_studio_action": st_action,
        "replay_studio_error": "",
        "native_apply": native_apply,
        "native_blocked_reason": if native_needed { native_shadow["blocked_reason"].clone() } else { json!("") },
        "superseded_remove": superseded_remove,
        "cleanup_preserved": [],
        "package_errors": [],
    });

    // Patch day: the options waiting for an app update, which the header banner names.
    let paused: Vec<&String> = shadow_features
        .iter()
        .filter(|(_, v)| v["state"] == "paused")
        .map(|(k, _)| k)
        .collect();
    let (prefs_ok, tq_val) = read_preferences_tq();
    let game_log_precache = check_game_log_precache(game_dir);

    let mut result = json!({
        "client": {
            "valid": valid_client,
            "version": version,
            "mods_dir": mods_dir,
            "game_dir": game_dir,
        },
        "sync_state": sync_state,
        "sync_plan": sync_plan,
        "core": core_status,
        "tanks": tanks_list,
        "camos": camos_status,
        "attachments": attachments_status,
        "replay_studio": replay_studio,
        "wotmod_files": {
            "output": wotmod_file_sizes(out_dir),
            "installed": if valid_client { wotmod_file_sizes(mods_dir) } else { None },
        },
        "preferences": {"ok": prefs_ok, "texture_quality": tq_val},
        "game_log_precache": game_log_precache,
        "native_shadow": native_shadow,
        "shadow_features": shadow_features,
        "install_health": crate::install_health::install_health(game_dir, if valid_client { mods_dir } else { "" }),
        "client_patch": {
            "match": client_match,
            "verified_version": verified_ver,
            "paused": paused,
        },
        "defaults": normalize_defaults(cfg.get("defaults")),
    });

    if include_diagnostics {
        if let Some(obj) = result.as_object_mut() {
            obj.insert("compute".into(), native_compute_info(app_root));
            obj.insert("git".into(), git_info_fast(app_root));
        }
    }
    flush_sha256_cache();
    result
}

/// Fast native GPU + CPU diagnostics via DXGI (matching `settings.js` `compute` schema).
pub fn native_compute_info(app_root: &Path) -> Value {
    let hw_gpus = hardware_gpus();
    let mut dgpu_name: Option<String> = None;
    let mut igpu_available = false;
    let mut igpu_name: Option<String> = None;
    let gpus: Vec<Value> = hw_gpus
        .iter()
        .map(|g| {
            let is_intel = g.vendor_id == 0x8086;
            if is_intel && g.dedicated_vram_mb < 2048 {
                igpu_available = true;
                if igpu_name.is_none() {
                    igpu_name = Some(g.name.clone());
                }
            } else if dgpu_name.is_none() {
                dgpu_name = Some(g.name.clone());
            }
            json!({
                "id": g.index,
                "name": g.name,
                "vram_mb": g.dedicated_vram_mb,
                "vendor_id": g.vendor_id,
                "device_id": g.device_id,
            })
        })
        .collect();
    if dgpu_name.is_none() {
        dgpu_name = hw_gpus.first().map(|g| g.name.clone());
    }
    let cpu = crate::cpu_topology::detect();
    let models = list_installed_models(app_root);
    json!({
        "hybrid": cpu.hybrid(),
        "e_cores": cpu.e_cores,
        "total_cores": cpu.logical_cpus,
        "logical_cpus": cpu.logical_cpus,
        "recommended_workers": cpu.recommended_workers(),
        "igpu_available": igpu_available,
        "igpu_name": igpu_name,
        "dgpu_name": dgpu_name,
        "gpus": gpus,
        "available_models": models,
        "directml": {"ready": false, "reason": "Could not check DirectML."},
        "backend": "rust-dxgi",
    })
}

pub fn git_info_fast(app_root: &Path) -> Value {
    let head_path = app_root.join(".git").join("HEAD");
    let mut branch = String::new();
    let mut commit = String::new();
    if let Ok(head) = fs::read_to_string(&head_path) {
        let trimmed = head.trim();
        if let Some(ref_path) = trimmed.strip_prefix("ref: ") {
            branch = ref_path
                .rsplit('/')
                .next()
                .unwrap_or(ref_path)
                .to_string();
            let full_ref = app_root.join(".git").join(ref_path);
            if let Ok(sha) = fs::read_to_string(&full_ref) {
                commit = sha.trim().chars().take(7).collect();
            }
        } else {
            commit = trimmed.chars().take(7).collect();
        }
    }
    json!({
        "branch": branch,
        "commit": commit,
        "version": crate::paths::app_version(app_root),
    })
}

/// Build the exact `GET /api/bootstrap` payload matching `@backend-perf`'s #10 schema.
pub fn bootstrap_payload_result(
    config_path: &Path,
    app_root: &Path,
    data_root: &Path,
    job_state: &Value,
    rescan: bool,
) -> AppResult<Value> {
    let cfg = load_canonical_config_result(config_path)?;
    let rev = config_revision(&cfg);
    let paths = resolve_storage_paths(&cfg, data_root);
    let game_dir = cfg.get("game_dir").and_then(|v| v.as_str()).unwrap_or("");
    if rescan {
        clear_all_pkg_caches();
        invalidate_status_files();
        let _ = scan_vehicle_catalog(game_dir, true);
    }
    let mut status = get_unified_status(game_dir, &paths.out_dir, &cfg, app_root, false);
    if let Some(so) = status.as_object_mut() {
        so.insert(
            "job_running".into(),
            job_state
                .get("running")
                .cloned()
                .unwrap_or(Value::Bool(false)),
        );
        so.insert(
            "jobs".into(),
            job_state
                .get("jobs")
                .cloned()
                .unwrap_or_else(|| Value::Array(Vec::new())),
        );
        so.insert(
            "job_revision".into(),
            job_state
                .get("revision")
                .cloned()
                .unwrap_or(Value::from(0)),
        );
        so.insert("config_revision".into(), Value::String(rev.clone()));
    }

    let gui_state = load_gui_state();
    let tab = gui_state
        .get("tab")
        .and_then(|v| v.as_str())
        .filter(|t| valid_ui_tab(t))
        .map(|s| Value::String(s.to_string()))
        .unwrap_or(Value::Null);
    let mut ui_state = Map::new();
    ui_state.insert("tab".into(), tab);
    ui_state.insert("release_seen".into(), json!(gui_state.get("release_seen").and_then(Value::as_str) == Some(env!("CARGO_PKG_VERSION"))));
    ui_state.insert("first_launch".into(), json!(!config_path.is_file() && gui_state.get("welcome_done") != Some(&Value::Bool(true))));
    if let Some(mode) = gui_state.get("interface_mode").and_then(Value::as_str) {
        ui_state.insert("interface_mode".into(), Value::String(mode.into()));
    }
    if let Some(audio) = gui_state.get("audio").filter(|v| v.is_object()) {
        ui_state.insert("audio".into(), audio.clone());
    }
    if let Some(favs) = gui_state.get("favorite_vehicles").and_then(Value::as_array) {
        let clean: Vec<Value> = favs
            .iter()
            .filter_map(Value::as_str)
            .filter(|s| !s.is_empty() && s.len() <= 96)
            .take(500)
            .map(|s| Value::String(s.to_string()))
            .collect();
        ui_state.insert("favorite_vehicles".into(), Value::Array(clean));
    }
    if let Some(declined) = gui_state.get("declined_customization").filter(|v| v.is_array()) {
        ui_state.insert("declined_customization".into(), declined.clone());
    }
    if let Some(sec) = gui_state
        .get("settings_section")
        .and_then(|v| v.as_str())
        .filter(|s| valid_ui_tab(s))
    {
        ui_state.insert("settings_section".into(), Value::String(sec.to_string()));
    }

    Ok(json!({
        "config": cfg,
        "revision": rev,
        "status": status,
        "ui_state": Value::Object(ui_state),
        "garage_summary": if is_lite(app_root) { json!({"available": false}) } else { garage_summary() },
        "game_running": is_wot_running(),
        "available_models": list_installed_models(app_root),
        "fixed_models": fixed_models_json(),
        "graphics_schema": graphics_schema_json(),
    }))
}

pub fn bootstrap_payload(
    config_path: &Path,
    app_root: &Path,
    data_root: &Path,
    job_state: &Value,
    rescan: bool,
) -> Result<Value, String> {
    bootstrap_payload_result(config_path, app_root, data_root, job_state, rescan)
        .map_err(|e| e.message)
}

/// Build `GET /api/storage` payload natively.
static STORAGE_USAGE_CACHE: OnceLock<Mutex<HashMap<String, (Instant, Value)>>> =
    OnceLock::new();
const STORAGE_USAGE_TTL: Duration = Duration::from_secs(20);
static STORAGE_GENERATION: AtomicU64 = AtomicU64::new(0);

pub fn invalidate_storage_usage_cache() {
    STORAGE_GENERATION.fetch_add(1, Ordering::AcqRel);
    if let Some(m) = STORAGE_USAGE_CACHE.get() {
        if let Ok(mut g) = m.lock() {
            g.clear();
        }
    }
}

pub fn storage_payload(
    cfg: &Value,
    data_root: &Path,
    include_usage: bool,
    include_game_dirs: bool,
) -> Value {
    let resolved = resolve_storage_paths(cfg, data_root);
    let (def_out, def_cache) = default_storage_dirs(data_root);
    let mut body = json!({
        "paths": resolved,
        "config_paths": normalize_paths_value(cfg.get("paths")),
        "defaults": {
            "out_dir": def_out,
            "cache_dir": def_cache,
        },
    });
    if include_usage {
        let generation = STORAGE_GENERATION.load(Ordering::Acquire);
        let cache = STORAGE_USAGE_CACHE.get_or_init(|| Mutex::new(HashMap::new()));
        let now = Instant::now();
        let mut scanned: HashMap<String, Value> = HashMap::new();
        let mut usage = Map::new();
        for (key, dir) in [
            ("cache_dir", resolved.cache_dir.as_str()),
            ("out_dir", resolved.out_dir.as_str()),
            ("storage_root", resolved.storage_root.as_str()),
        ] {
            let norm = normcase(dir);
            let entry = if let Some(v) = scanned.get(&norm) {
                v.clone()
            } else {
                let cached = cache.lock().ok().and_then(|g| {
                    g.get(&norm)
                        .filter(|(ts, _)| now.saturating_duration_since(*ts) < STORAGE_USAGE_TTL)
                        .map(|(_, v)| v.clone())
                });
                let val = match cached {
                    Some(v) => v,
                    None => {
                        let computed = serde_json::to_value(dir_size_and_free(dir))
                            .unwrap_or_else(|_| json!({}));
                        if let Ok(mut g) = cache.lock() {
                            if generation == STORAGE_GENERATION.load(Ordering::Acquire) {
                                insert_bounded(&mut g, norm.clone(), (Instant::now(), computed.clone()), 32);
                            }
                        }
                        computed
                    }
                };
                scanned.insert(norm, val.clone());
                val
            };
            usage.insert(key.to_string(), entry);
        }
        if let Some(map) = body.as_object_mut() {
            map.insert("usage".into(), Value::Object(usage));
        }
    }
    if include_game_dirs {
        if let Some(map) = body.as_object_mut() {
            map.insert(
                "detected_game_dirs".into(),
                Value::Array(find_game_dirs().into_iter().map(Value::String).collect()),
            );
        }
    }
    body
}

/// Scan `<game_dir>/mods/<old_version>/` for stale WOT G.I.M `.wotmod` packages.
pub fn stale_version_packages(game_dir: &str) -> Vec<Value> {
    let info = detect_client_paths(game_dir);
    if !info.valid {
        return Vec::new();
    }
    let mods_root = Path::new(&info.game_dir).join("mods");
    let Ok(rd) = fs::read_dir(&mods_root) else {
        return Vec::new();
    };
    let mut groups = Vec::new();
    for entry in rd.flatten() {
        let path = entry.path();
        if !path.is_dir() {
            continue;
        }
        let ver = entry.file_name().to_string_lossy().to_string();
        if ver == info.version || !ver.chars().next().map(|c| c.is_ascii_digit()).unwrap_or(false) {
            continue;
        }
        let mut owned = Vec::new();
        let mut other_files = 0usize;
        let mut total_bytes = 0u64;
        if let Ok(sub) = fs::read_dir(&path) {
            for f in sub.flatten() {
                let fp = f.path();
                if fp
                    .extension()
                    .and_then(|s| s.to_str())
                    .map(|s| s.eq_ignore_ascii_case("wotmod"))
                    .unwrap_or(false)
                {
                    if let Some(meta) = read_wotmod_meta(&fp) {
                        if is_owned_meta_id(&meta.meta_id) {
                            let sz = fs::metadata(&fp).map(|m| m.len()).unwrap_or(0);
                            total_bytes += sz;
                            owned.push(f.file_name().to_string_lossy().to_string());
                            continue;
                        }
                    }
                }
                other_files += 1;
            }
        }
        if !owned.is_empty() {
            owned.sort();
            groups.push(json!({
                "version": ver,
                "dir": path.to_string_lossy(),
                "files": owned,
                "other_files": other_files,
                "bytes": total_bytes,
            }));
        }
    }
    groups
}

/// Remove verified WOT G.I.M-owned `.wotmod` files from stale `<game_dir>/mods/<old_version>/` folders.
pub fn clean_stale_version_packages(game_dir: &str) -> Result<Value, String> {
    let groups = stale_version_packages(game_dir);
    let mut removed_files = Vec::new();
    let mut removed_bytes = 0u64;
    let mut removed_dirs = Vec::new();
    let mut errors = Vec::new();

    for grp in groups {
        let dir_str = grp.get("dir").and_then(|v| v.as_str()).unwrap_or("");
        let dir = Path::new(dir_str);
        if let Some(files) = grp.get("files").and_then(|v| v.as_array()) {
            for f in files {
                let Some(fname) = f.as_str() else { continue };
                let fp = dir.join(fname);
                let sz = fs::metadata(&fp).map(|m| m.len()).unwrap_or(0);
                match fs::remove_file(&fp) {
                    Ok(()) => {
                        removed_files.push(fp.to_string_lossy().to_string());
                        removed_bytes += sz;
                    }
                    Err(err) => errors.push(format!("Could not remove {}: {err}", fp.display())),
                }
            }
        }
        // Remove now-empty stale version folder if nothing else remains.
        if fs::read_dir(dir)
            .map(|mut it| it.next().is_none())
            .unwrap_or(false)
        {
            if fs::remove_dir(dir).is_ok() {
                removed_dirs.push(dir_str.to_string());
            }
        }
    }

    Ok(json!({
        "ok": errors.is_empty(),
        "removed": removed_files,
        "removed_files": removed_files,
        "removed_count": removed_files.len(),
        "removed_bytes": removed_bytes,
        "removed_dirs": removed_dirs,
        "errors": errors,
    }))
}

fn fmt_gib(bytes: u64) -> String {
    format!("{:.1} GB", bytes as f64 / (1024.0 * 1024.0 * 1024.0))
}

pub(crate) fn vram_streaming_profile(vram_bytes: u64) -> &'static str {
    let gib = vram_bytes as f64 / (1024.0 * 1024.0 * 1024.0);
    if gib >= 15.0 {
        "enthusiast"
    } else if gib >= 7.5 {
        "midrange"
    } else {
        "stock"
    }
}

/// RenderDoc readiness check matching `frame_inspector/renderdoc_engine.py:ready`.
pub fn renderdoc_ready(app_root: &Path) -> bool {
    let dir = app_root.join("tools").join("renderdoc");
    dir.join("renderdoc.dll").is_file() && dir.join("qrenderdoc.exe").is_file()
}

/// Fast native readiness check matching `unified/setup_assistant.py:assess` JSON contract.
pub fn setup_assessment(cfg: &Value, app_root: &Path, data_root: &Path, runtime_ok: bool) -> Value {
    let game_dir = cfg.get("game_dir").and_then(|v| v.as_str()).unwrap_or("");
    let client = detect_client_paths(game_dir);
    let client_ok = client.valid;
    let lite = is_lite(app_root);
    let tools_dir = app_root.join("tools");
    let tools_ok = tools_dir.join("texconv.exe").is_file();
    let mode = cfg.get("upscale_mode").and_then(Value::as_str).unwrap_or("ai");
    let fast = mode == "fast";
    let models = list_installed_models(app_root);
    let has = |name| models.iter().any(|m| m == name);
    // Download sizes in MB, rounded up. The normal-map model is blended from two 67 MB source files.
    let model_downloads = [
        (crate::config::DEFAULT_AM_MODEL, 9, true),
        (crate::config::DEFAULT_ANM_MODEL, 134, mode != "light"),
        (crate::config::DEFAULT_MASK_MODEL, 2, mode != "light"),
    ];
    let models_mb: u64 = model_downloads
        .iter()
        .filter(|(name, _, needed)| !fast && *needed && !has(name))
        .map(|(_, mb, _)| mb)
        .sum();
    let models_ok = models_mb == 0;
    let renderdoc_ok = renderdoc_ready(app_root);
    let hw_gpus = hardware_gpus();

    let gpus: Vec<Value> = hw_gpus
        .iter()
        .map(|g| {
            let vram_bytes = g.dedicated_vram_mb.saturating_mul(1024 * 1024);
            json!({
                "name": g.name,
                "vram_bytes": vram_bytes,
                "dedicated_vram_bytes": vram_bytes,
                "vram_mb": g.dedicated_vram_mb,
            })
        })
        .collect();

    let max_vram_bytes = hw_gpus
        .iter()
        .map(|g| g.dedicated_vram_mb.saturating_mul(1024 * 1024))
        .max()
        .unwrap_or(0);
    let streaming_profile = vram_streaming_profile(max_vram_bytes);
    let current_profile = cfg.get("profile").and_then(|v| v.as_str()).unwrap_or("stock");

    let mut items = Vec::new();
    if !hw_gpus.is_empty() {
        let gpu_text = hw_gpus
            .iter()
            .map(|g| format!("{} ({})", g.name, fmt_gib(g.dedicated_vram_mb.saturating_mul(1024 * 1024))))
            .collect::<Vec<_>>()
            .join(", ");
        items.push(json!({"id": "gpu", "title": "Graphics card", "state": "ok", "detail": gpu_text}));
    } else if !fast && !lite {
        items.push(json!({
            "id": "gpu",
            "title": "Graphics card",
            "state": "warning",
            "detail": "No graphics card was found. Upscaling will run on the CPU and be slow."
        }));
    }

    if tools_ok {
        items.push(json!({
            "id": "tools",
            "title": "Upscaler tools",
            "state": "ok",
            "detail": "texconv is installed."
        }));
    } else {
        items.push(json!({
            "id": "tools",
            "title": "Upscaler tools",
            "state": "action",
            "detail": "Microsoft texconv, which converts the game's texture files (1 MB download).",
            "action": "tools",
            "action_label": "Download tools",
            "download_mb": 1
        }));
    }

    if fast {
        for (key, title) in [("directml", "AI upscaling"), ("models", "AI models")] {
            items.push(json!({"id": key, "title": title, "state": "optional", "detail": "Fast mode needs no AI downloads."}));
        }
    } else {
        items.push(if runtime_ok {
            json!({"id":"directml","title":"AI upscaling","state":"ok","detail":"DirectML is installed."})
        } else {
            json!({"id":"directml","title":"AI upscaling","state":"action","detail":"Microsoft DirectML and ONNX Runtime, which run the AI on your graphics card (54 MB download).",
                   "action":"directml","action_label":"Install DirectML",
                   "download_mb":54})
        });
    }
    if !fast && models_ok {
        items.push(json!({
            "id": "models",
            "title": "AI models",
            "state": "ok",
            "detail": "All required models are installed."
        }));
    } else if !fast {
        let blocked = if !tools_ok {
            Value::String("Download the texture converter first.".into())
        } else if !runtime_ok {
            json!("Install DirectML first.")
        } else {
            Value::Null
        };
        items.push(json!({
            "id": "models",
            "title": "AI models",
            "state": "action",
            "detail": format!("The trained files that sharpen the textures ({models_mb} MB download)."),
            "action": "models",
            "action_label": "Download models",
            "download_mb": models_mb,
            "blocked": blocked
        }));
    }

    if renderdoc_ok {
        items.push(json!({
            "id": "renderdoc",
            "title": "Frame Inspector (RenderDoc)",
            "state": "ok",
            "detail": "Ready to save frames."
        }));
    } else {
        items.push(json!({
            "id": "renderdoc",
            "title": "Frame Inspector (RenderDoc)",
            "state": "optional",
            "detail": "Only needed to save frames with F10. A free tool from renderdoc.org, 97 MB (204 MB once installed).",
            "action": "renderdoc",
            "action_label": "Download RenderDoc"
        }));
    }

    if client_ok {
        items.push(json!({
            "id": "game",
            "title": "World of Tanks",
            "state": "ok",
            "detail": format!("{} at {}", client.version, game_dir)
        }));
        let manifest = read_client_manifest(app_root);
        if client.version == manifest.version {
            items.push(json!({
                "id": "shadows",
                "title": "Graphics patch",
                "state": "ok",
                "detail": "Works with this game version."
            }));
        } else {
            items.push(json!({
                "id": "shadows",
                "title": "Graphics patch",
                "state": "info",
                "detail": format!("Not available for game version {} yet. It returns with a WOT G.I.M update (made for {}).", client.version, manifest.version)
            }));
        }
    } else {
        items.push(json!({
            "id": "game",
            "title": "World of Tanks",
            "state": "warning",
            "detail": format!("World of Tanks isn't at {}. Choose the game folder.", if game_dir.is_empty() { "(no folder set)" } else { game_dir }),
            "action": "set-game-dir",
            "action_label": "Set game folder"
        }));
    }

    let mut vram_note = if max_vram_bytes > 0 {
        format!("{} video memory → {} profile", fmt_gib(max_vram_bytes), streaming_profile)
    } else {
        format!("Video memory unknown → {} profile", streaming_profile)
    };
    if current_profile != streaming_profile {
        vram_note.push_str(&format!(" (your setting: {current_profile})"));
    }
    vram_note.push('.');
    items.push(json!({"id": "vram", "title": "Video memory", "state": "info", "detail": vram_note}));

    let storage = resolve_storage_paths(cfg, data_root);
    let usage = dir_size_and_free(&storage.cache_dir);
    let min_free = 20u64 * 1024 * 1024 * 1024;
    match usage.free_bytes {
        None => items.push(json!({
            "id": "disk",
            "title": "Disk space",
            "state": "warning",
            "detail": "Couldn't read the free space where finished upscales are kept."
        })),
        Some(free) if free < min_free => items.push(json!({
            "id": "disk",
            "title": "Disk space",
            "state": "warning",
            "detail": format!("Only {} free where finished upscales are kept. They can grow past 10 GB.", fmt_gib(free))
        })),
        Some(free) => items.push(json!({
            "id": "disk",
            "title": "Disk space",
            "state": "ok",
            "detail": format!("{} free at {}.", fmt_gib(free), storage.cache_dir)
        })),
    }

    if lite {
        // These rows are about upscaling.
        items.retain(|i| !matches!(i["id"].as_str(), Some("tools" | "directml" | "models" | "disk")));
    }

    let pending: Vec<String> = items
        .iter()
        .filter(|i| {
            i.get("state").and_then(|s| s.as_str()) == Some("action")
                && i.get("action").and_then(|s| s.as_str()).is_some()
                && i.get("blocked").map(|b| b.is_null()).unwrap_or(true)
        })
        .filter_map(|i| i.get("id").and_then(|s| s.as_str()).map(|s| s.to_string()))
        .collect();

    let installed = normcase(&app_root.to_string_lossy()) != normcase(&data_root.to_string_lossy());
    let ready = client_ok && (lite || (tools_ok && models_ok && (fast || runtime_ok)));
    json!({
        "items": items,
        "pending": pending,
        "data_dir": data_root.to_string_lossy(),
        "gpus": gpus,
        "streaming_profile": streaming_profile,
        "installed": installed,
        "version": crate::paths::app_version(app_root),
        "ready": ready,
        "client_valid": client_ok,
        "tools_ready": tools_ok,
        "models_ready": models_ok,
        "renderdoc_ready": renderdoc_ok,
        "host": "rust-native",
    })
}

fn norm_res_dds(entry: &str) -> String {
    let low = entry.trim().replace('\\', "/").to_ascii_lowercase();
    if low.starts_with("res/") {
        low
    } else {
        format!("res/{}", low.trim_start_matches('/'))
    }
}

fn camos_entries_match(meta: &WotmodMeta, camo_paths: &[String]) -> bool {
    if meta.dds_entries.is_empty() {
        return false;
    }
    if camo_paths.is_empty() {
        return true;
    }
    let expected: HashSet<String> = camo_paths.iter().map(|p| norm_res_dds(p)).collect();
    let actual: HashSet<&str> = meta.dds_entries.iter().map(|s| s.as_str()).collect();
    expected.len() == actual.len() && expected.iter().all(|e| actual.contains(e.as_str()))
}

/// Mirrors `_without_tank_textures` in planner.py: an enabled tank's own package holds the textures in its folder,
/// and the game rejects a package that shares a file with another one.
fn without_tank_textures(
    assets: &HashMap<i64, crate::pkg_index::AttachmentAsset>,
    cfg: &Value,
) -> HashMap<i64, crate::pkg_index::AttachmentAsset> {
    let owned: Vec<String> = cfg
        .get("tanks")
        .and_then(Value::as_array)
        .into_iter()
        .flatten()
        .filter(|t| t.get("enabled").and_then(Value::as_bool).unwrap_or(true))
        .filter_map(|t| Some(norm_res_dds(&format!("vehicles/{}/{}/", t.get("nation")?.as_str()?, t.get("vehicle_dir")?.as_str()?))))
        .collect();
    let mut packed = assets.clone();
    for asset in packed.values_mut() {
        asset.textures.retain(|t| {
            let entry = norm_res_dds(&t.entry);
            !owned.iter().any(|dir| entry.starts_with(dir.as_str()))
        });
    }
    packed
}

fn attachments_entries_match(
    meta: &WotmodMeta,
    att_assets: &HashMap<i64, crate::pkg_index::AttachmentAsset>,
    want_scale: i64,
) -> bool {
    if let Some(idx) = meta.meta_xml.find("wotgim-attachments-recipe:") {
        let rest = &meta.meta_xml[idx + "wotgim-attachments-recipe:".len()..];
        if let Some(end) = rest.find("-->") {
            if let Ok(recipe) = serde_json::from_str::<Value>(rest[..end].trim()) {
                if let Some(built_scale) = recipe.get("scale").and_then(|v| v.as_i64()) {
                    if built_scale != want_scale {
                        return false;
                    }
                }
            }
        }
    }
    if att_assets.is_empty() {
        return true;
    }
    let mut expected = HashSet::new();
    let mut allowed = HashSet::new();
    for asset in att_assets.values() {
        for tex in &asset.textures {
            let norm = norm_res_dds(&tex.entry);
            expected.insert(norm.clone());
            allowed.insert(norm.clone());
            if let Some(stem) = norm.strip_suffix("_hd.dds") {
                allowed.insert(format!("{stem}.dds"));
            } else if let Some(stem) = norm.strip_suffix(".dds") {
                allowed.insert(format!("{stem}_hd.dds"));
            }
        }
    }
    if expected.is_empty() {
        return true;
    }
    let actual: HashSet<&str> = meta.dds_entries.iter().map(|s| s.as_str()).collect();
    expected.iter().all(|e| actual.contains(e.as_str()))
        && actual.iter().all(|a| allowed.contains(*a))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn attachments_leave_out_textures_of_enabled_tanks() {
        let tex = |entry: &str| json!({"entry": entry, "package": "p.pkg", "kind": "AM"});
        let assets: HashMap<i64, crate::pkg_index::AttachmentAsset> = HashMap::from([(
            139,
            serde_json::from_value(json!({"id": 139, "name": "style", "model": "", "textures": [
                tex("vehicles/german/G73_E50_Ausf_M/_skin/a_AM_hd.dds"),
                tex("vehicles/german/G73_E50_Ausf_M2/_skin/a_AM_hd.dds"),
                tex("content/3D_Customization/lamp_AM_hd.dds"),
            ]}))
            .unwrap(),
        )]);
        let count = |enabled: bool| {
            let cfg = json!({"tanks": [{"nation": "german", "vehicle_dir": "G73_E50_Ausf_M", "enabled": enabled}]});
            without_tank_textures(&assets, &cfg)[&139].textures.len()
        };
        assert_eq!((count(true), count(false)), (2, 3));
    }

    #[test]
    fn bounded_cache_preserves_other_entries_at_capacity() {
        let mut cache = HashMap::from([(1, 10), (2, 20), (3, 30)]);
        insert_bounded(&mut cache, 2, 21, 3);
        assert_eq!(cache.len(), 3);
        assert_eq!(cache[&2], 21);
        insert_bounded(&mut cache, 4, 40, 3);
        assert_eq!(cache.len(), 3);
        assert_eq!(cache[&4], 40);
    }

    #[test]
    fn proxy_build_metadata_is_optional_and_line_ending_independent() {
        let dir = std::env::temp_dir().join(format!("proxy_stamp_{}", std::process::id()));
        fs::create_dir_all(&dir).unwrap();
        let dll = dir.join("d3d11.dll");
        for sample in ["foreign", "eu_shadow_proxy.ini", "WOTGIM-BUILD:bad:0123456789ab\0"] {
            fs::write(&dll, sample).unwrap();
            assert_eq!(proxy_build_id(&dll), None);
        }
        fs::write(dir.join("build_proxy.py"), "build\r\n").unwrap();
        fs::write(dir.join("config.cpp"), "config\n").unwrap();
        assert_eq!(proxy_source_id(&dir).as_deref(), Some("5645578b1a27"));
        for (folder, name) in [("main", "a.hlsl"), ("main", "b.hlsli"), ("nvidia", "a.hlsl"), ("amd", "a.hlsl")] {
            fs::create_dir_all(dir.join("shaders").join(folder)).unwrap();
            fs::write(dir.join("shaders").join(folder).join(name), format!("{folder}\r\n")).unwrap();
        }
        assert_eq!(proxy_source_id(&dir).as_deref(), Some("6e4b6b5f320e"));  // as in test_shadow_feature_status.py
        for rev in ["0123456789ab", "0123456789ab-dirty", "unknown"] {
            let id = format!("{rev}:5645578b1a27");
            fs::write(&dll, format!("MZ\0WOTGIM-BUILD:{id}\0more")).unwrap();
            assert_eq!(proxy_build_id(&dll), Some(id));
        }
        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn tank_matches_only_the_equipped_style_selection() {
        let mut meta = WotmodMeta {
            meta_xml: String::new(),
            meta_id: String::new(),
            has_mip_badges: false,
            dds_entries: vec!["res/vehicles/german/test/hull_am.dds".into()],
        };
        let active = BTreeSet::from(["style_a".to_string()]);
        assert!(tank_styles_match(&meta, &BTreeSet::new()));
        assert!(!tank_styles_match(&meta, &active));
        meta.dds_entries.push("res/vehicles/german/test/_skin/style_a/hull_am.dds".into());
        assert!(tank_styles_match(&meta, &active));
        meta.dds_entries.push("res/vehicles/german/test/_skins/style_b/gun_am.dds".into());
        assert!(!tank_styles_match(&meta, &active));
        meta.dds_entries.clear();
        meta.meta_xml = "[styles:321cd243ab673091b1cf98ad17a0c2a2101d2940169dbe64b9ce45372c10a5f1]".into();
        assert!(tank_styles_match(&meta, &active));
        assert!(!tank_styles_match(&meta, &BTreeSet::new()));
    }

    #[test]
    fn manifest_reads_mod_directory_and_native_checks_version_dll() {
        let tmp = std::env::temp_dir().join(format!("wotgim_status_test_{}", std::process::id()));
        let _ = fs::remove_dir_all(&tmp);
        let app_root = tmp.join("app");
        let game_dir = tmp.join("game");
        let win64 = game_dir.join("win64");
        fs::create_dir_all(&app_root).unwrap();
        fs::create_dir_all(&win64).unwrap();
        fs::write(
            app_root.join("client_manifest.json"),
            r#"{"MOD_DIRECTORY":"2.4.2.1","CLIENT_VERSION":"v.2.4.2.1 #1011"}"#,
        )
        .unwrap();
        fs::write(win64.join("WorldOfTanks.exe"), b"dummy").unwrap();
        fs::write(win64.join("d3d11.dll"), b"proxy").unwrap();
        fs::write(
            win64.join("eu_shadow_proxy.ini"),
            "[ShadowProxy]\nEnabled=1\nAtlasScale=3\nSceneryDistanceDetail=1\nOwnTankSSS=0\nSSRv34=1\nTAASharpness=3\nLogLevel=1\n",
        )
        .unwrap();
        fs::write(win64.join("version.dll"), b"cpuopt").unwrap();
        fs::write(win64.join("wot_cpu_opt.ini"), "Enabled=1\nLogLevel=1\n").unwrap();

        let manifest = read_client_manifest(&app_root);
        assert_eq!(manifest.version, "2.4.2.1");

        let shadows = crate::config::normalize_shadows(Some(&json!({
            "universal_atlas": true,
            "atlas_scale": 3,
            "sharp_scenery_shadows": true,
            "own_tank_sss": false,
            "screen_space_reflections": true,
            "cpu_opt": true,
            "diagnostic_logs": true
        })));
        let (ns, features) = inspect_native_shadow(
            &game_dir.to_string_lossy(),
            &shadows,
            "2.4.2.1",
            &manifest,
            &app_root,
        );
        assert_eq!(ns["version_match"], true);
        assert_eq!(ns["cpu_opt_installed"], true);
        assert_eq!(ns["proxy_matches"], true);
        assert_eq!(ns["cpu_opt_matches"], true);
        assert_eq!(ns["expected_version"], "2.4.2.1");
        assert_eq!(features["sharp_scenery_shadows"]["state"], "applied");
        assert_eq!(features["screen_space_reflections"]["state"], "applied");
        assert_eq!(features["ssr_water_reflections"]["state"], "applied");
        assert_eq!(features["ssr_water_shader"]["state"], "off");
        assert_eq!(features["water_wakes"]["state"], "off");
        assert_eq!(features["cpu_opt"]["state"], "applied");
        assert_eq!(features["track_mud"]["state"], "off");

        // 3D track mud needs both its INI line and the ground textures.
        let mut mud = shadows.clone();
        mud.insert("track_mud".into(), json!(true));
        let state = || {
            let (ns, features) =
                inspect_native_shadow(&game_dir.to_string_lossy(), &mud, "2.4.2.1", &manifest, &app_root);
            (ns["proxy_matches"].clone(), features["track_mud"]["state"].clone())
        };
        let ini = fs::read_to_string(win64.join("eu_shadow_proxy.ini")).unwrap();
        fs::write(win64.join("eu_shadow_proxy.ini"), ini + "TrackMud=1\n").unwrap();
        assert_eq!(state(), (json!(false), json!("pending")));
        let tiles = win64.join("eu_shadow_track_mud.bin");
        fs::write(&tiles, b"damaged").unwrap();
        assert_eq!(state(), (json!(false), json!("pending")));
        fs::write(&tiles, track_mud_header()).unwrap();
        assert_eq!(state(), (json!(false), json!("pending")));
        fs::OpenOptions::new().write(true).open(&tiles).unwrap().set_len(TRACK_MUD_FILE_BYTES).unwrap();
        assert_eq!(state(), (json!(true), json!("applied")));

        // What the last game said about it.
        let detail = || {
            let (_, features) =
                inspect_native_shadow(&game_dir.to_string_lossy(), &mud, "2.4.2.1", &manifest, &app_root);
            features["track_mud"]["detail"].as_str().unwrap().to_owned()
        };
        let log = win64.join("eu_shadow_proxy.log");
        let write_log = |text: &[u8], age: i64| {
            fs::write(&log, text).unwrap();
            let base = std::time::SystemTime::now() + Duration::from_secs(1000);
            let time = if age >= 0 { base - Duration::from_secs(age as u64) } else { base };
            fs::OpenOptions::new().write(true).open(&log).unwrap().set_modified(time).unwrap();
        };
        let line = |code: &str| format!("[02:40:05.777][L0][T18732] Track mud status: {code}\r\n");
        let plain = "Active in the game";
        assert_eq!(detail(), plain, "no log");
        write_log((line("started") + &line("no-mod")).as_bytes(), 0);
        assert_eq!(detail(), format!("{plain}. Last game: no data from the in-game mod."));
        let mut bytes = (line("no-mod") + &line("drawing")).into_bytes();
        bytes.extend_from_slice(b"\xff\xfe cut off");
        write_log(&bytes, 0);
        assert_eq!(detail(), format!("{plain}. Last game: mud was drawn."));
        write_log(&bytes, 5000);
        assert_eq!(detail(), plain, "a log older than the last Apply");
        for text in ["", "Track mud status:", "[02:40:05.777][L0][T1] Track mud status: draw", "no status here\n"] {
            write_log(text.as_bytes(), 0);
            assert_eq!(detail(), plain, "{text:?}");
        }
        // Every status the proxy can write has a text.
        let source = fs::read_to_string(
            Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../shadows/proxy/track_mud.cpp"),
        )
        .unwrap();
        let names = source.split_once("kStatusNames[] = {").unwrap().1.split_once("};").unwrap().0;
        let codes: Vec<&str> = names.split('"').skip(1).step_by(2).filter(|code| !code.is_empty()).collect();
        assert_eq!(codes.len(), 14);
        for code in codes.into_iter().chain(["started", "inactive"]) {
            write_log(line(code).as_bytes(), 0);
            assert_ne!(detail(), plain, "{code}");
        }

        let setup = setup_assessment(&json!({"game_dir": game_dir.to_string_lossy()}), &app_root, &tmp, false);
        assert!(setup["items"].is_array());
        assert!(setup["version"].is_string());
        assert!(setup["streaming_profile"].is_string());

        let _ = fs::remove_dir_all(&tmp);
    }

    // The same examples as tests/test_settings_examples.py.
    #[test]
    fn native_settings_examples() {
        let examples: Value =
            serde_json::from_str(include_str!("../../../../tests/shared/native_settings.json")).unwrap();
        for case in examples["saved"].as_array().unwrap() {
            let shadows = crate::config::normalize_shadows(Some(&case["shadows"]));
            assert_eq!(shadow_int(&shadows, "taa_sharpness"), case["want"].as_i64().unwrap(), "{}", case["name"]);
        }
        for case in examples["saved_atlas"].as_array().unwrap() {
            let shadows = crate::config::normalize_shadows(Some(&case["shadows"]));
            assert_eq!(shadow_int(&shadows, "atlas_scale"), case["want"].as_i64().unwrap(), "{}", case["name"]);
        }
        for case in examples["saved_switches"].as_array().unwrap() {
            let shadows = crate::config::normalize_shadows(Some(&case["shadows"]));
            for (key, want) in case["want"].as_object().unwrap() {
                assert_eq!(&shadows[key], want, "{}: {key}", case["name"]);
            }
        }
        let ini = std::env::temp_dir().join(format!("wotgim_sharpness_{}.ini", std::process::id()));
        for case in examples["ini"].as_array().unwrap() {
            fs::write(&ini, case["lines"].as_str().unwrap()).unwrap();
            let read = i64::from(proxy_ini_int(&ini, "TAASharpness", 0).min(10));
            assert_eq!(read, case["runs"].as_i64().unwrap(), "{}", case["name"]);
        }
        for case in examples["cpu_ini"].as_array().unwrap() {
            fs::write(&ini, case["text"].as_str().unwrap()).unwrap();
            let on = |key: &str| case.get(key).and_then(Value::as_bool).unwrap_or(false);
            let want = (on("enabled"), on("logs"), on("pipeline_hash"));
            assert_eq!(read_cpu_ini(&ini), want, "{}", case["name"]);
        }
        fs::remove_file(ini).unwrap();
    }

    #[test]
    fn renderdoc_ready_matches_python_engine_files() {
        let tmp = std::env::temp_dir().join(format!("wotgim_renderdoc_test_{}", std::process::id()));
        let _ = fs::remove_dir_all(&tmp);
        let rd_dir = tmp.join("tools").join("renderdoc");
        fs::create_dir_all(&rd_dir).unwrap();

        fs::write(rd_dir.join("renderdoccmd.exe"), b"cmd").unwrap();
        assert!(!renderdoc_ready(&tmp));

        fs::write(rd_dir.join("renderdoc.dll"), b"dll").unwrap();
        assert!(!renderdoc_ready(&tmp));

        fs::write(rd_dir.join("qrenderdoc.exe"), b"app").unwrap();
        assert!(renderdoc_ready(&tmp));

        let _ = fs::remove_dir_all(&tmp);
    }

    #[test]
    fn setup_assessment_models_blocked_order_and_modes() {
        let tmp = std::env::temp_dir().join(format!("wotgim_setup_test_{}", std::process::id()));
        let _ = fs::remove_dir_all(&tmp);
        let app_root = tmp.join("app");
        fs::create_dir_all(app_root.join("tools")).unwrap();

        let cfg = json!({"game_dir": ""});
        let s1 = setup_assessment(&cfg, &app_root, &tmp, false);
        let models1 = s1["items"].as_array().unwrap().iter().find(|i| i["id"] == "models").unwrap();
        assert_eq!(models1["blocked"], "Download the texture converter first.");

        fs::write(app_root.join("tools").join("texconv.exe"), b"exe").unwrap();
        let s2 = setup_assessment(&cfg, &app_root, &tmp, false);
        let models2 = s2["items"].as_array().unwrap().iter().find(|i| i["id"] == "models").unwrap();
        assert_eq!(models2["blocked"], "Install DirectML first.");
        assert_eq!(models2["download_mb"], 145);
        let s_light = setup_assessment(&json!({"game_dir": "", "upscale_mode": "light"}), &app_root, &tmp, false);
        let models_light = s_light["items"].as_array().unwrap().iter().find(|i| i["id"] == "models").unwrap();
        assert_eq!(models_light["download_mb"], 9);

        let s_fast = setup_assessment(&json!({"game_dir": "", "upscale_mode": "fast"}), &app_root, &tmp, false);
        let models_fast = s_fast["items"].as_array().unwrap().iter().find(|i| i["id"] == "models").unwrap();
        assert_eq!(models_fast["state"], "optional");
        assert_eq!(s_fast["models_ready"], true);

        let _ = fs::remove_dir_all(&tmp);
    }
}
