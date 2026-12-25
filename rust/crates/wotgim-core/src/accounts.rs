//! EU-only account identity, multi-account vehicle inventory tracking, one-time discovery
//! state, automation policy, and isolated applied-baseline persistence for Checkpoint 3.

use crate::config::{save_config_atomic, tank_key_for, vehicle_display_name};
use crate::paths::{normcase, normalize_path_str};
use serde::{Deserialize, Serialize};
use serde_json::{json, Map, Value};
use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Mutex, OnceLock};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

pub const STALE_SNAPSHOT_SECONDS: i64 = 90 * 24 * 60 * 60;
pub const FUTURE_CLOCK_SKEW_SECONDS: i64 = 24 * 60 * 60;
pub const VALID_AUTOMATION_MODES: &[&str] = &["manual", "prepare", "auto"];
pub const VALID_NEW_VEHICLE_POLICIES: &[&str] = &["ask", "enable", "skip"];

static ACCOUNTS_LOCK: OnceLock<Mutex<()>> = OnceLock::new();
static AUTOMATION_LOCK: OnceLock<Mutex<()>> = OnceLock::new();
static ID_SEQ: AtomicU64 = AtomicU64::new(1);

fn next_id_seq() -> u64 {
    ID_SEQ.fetch_add(1, Ordering::Relaxed)
}

fn accounts_lock() -> &'static Mutex<()> {
    ACCOUNTS_LOCK.get_or_init(|| Mutex::new(()))
}

fn automation_lock() -> &'static Mutex<()> {
    AUTOMATION_LOCK.get_or_init(|| Mutex::new(()))
}

pub fn unix_now() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs() as i64)
        .unwrap_or(0)
}

pub fn accounts_state_path(data_root: &Path) -> PathBuf {
    if let Ok(p) = std::env::var("WOT_GIM_ACCOUNTS_STATE_PATH") {
        let t = p.trim();
        if !t.is_empty() {
            return PathBuf::from(t);
        }
    }
    data_root.join("accounts_state.json")
}

pub fn automation_state_path(data_root: &Path) -> PathBuf {
    if let Ok(p) = std::env::var("WOT_GIM_AUTOMATION_STATE_PATH") {
        let t = p.trim();
        if !t.is_empty() {
            return PathBuf::from(t);
        }
    }
    data_root.join("automation_state.json")
}

pub fn applied_config_path(data_root: &Path) -> PathBuf {
    data_root.join("applied_config.json")
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct AccountIdentity {
    pub reliable: bool,
    pub status: String,
    pub account_id: String,
    pub raw_id: String,
    pub realm: String,
    pub name: String,
    pub reason: String,
}

fn is_valid_account_id_chars(s: &str) -> bool {
    !s.is_empty()
        && s.len() <= 64
        && s.bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'.' | b':' | b'-'))
}

pub fn parse_account_identity(snapshot: Option<&Value>) -> AccountIdentity {
    let Some(obj) = snapshot.and_then(|v| v.as_object()) else {
        return AccountIdentity {
            reliable: false,
            status: "missing".to_string(),
            account_id: String::new(),
            raw_id: String::new(),
            realm: String::new(),
            name: String::new(),
            reason: "No account identity in snapshot.".to_string(),
        };
    };
    let nested = obj.get("account").and_then(|v| v.as_object());
    let raw_id = obj
        .get("account_id")
        .and_then(|v| {
            v.as_str()
                .map(|s| s.to_string())
                .or_else(|| v.as_i64().map(|n| n.to_string()))
        })
        .or_else(|| {
            nested.and_then(|n| {
                n.get("id").and_then(|v| {
                    v.as_str()
                        .map(|s| s.to_string())
                        .or_else(|| v.as_i64().map(|n| n.to_string()))
                })
            })
        })
        .unwrap_or_default()
        .trim()
        .to_string();
    let realm = obj
        .get("account_realm")
        .and_then(|v| v.as_str())
        .or_else(|| nested.and_then(|n| n.get("realm").and_then(|v| v.as_str())))
        .unwrap_or("")
        .trim()
        .to_ascii_uppercase();
    let name: String = obj
        .get("account_name")
        .and_then(|v| v.as_str())
        .or_else(|| nested.and_then(|n| n.get("name").and_then(|v| v.as_str())))
        .unwrap_or("")
        .trim()
        .chars()
        .take(64)
        .collect();

    let id_low = raw_id.to_ascii_lowercase();
    let stripped_id = id_low.strip_prefix("eu:").unwrap_or(&id_low);
    if matches!(
        stripped_id,
        "" | "0" | "none" | "null" | "unknown" | "nan"
    ) || !is_valid_account_id_chars(&raw_id)
    {
        return AccountIdentity {
            reliable: false,
            status: "missing".to_string(),
            account_id: String::new(),
            raw_id: String::new(),
            realm,
            name,
            reason: "Snapshot lacks a reliable account ID.".to_string(),
        };
    }
    if realm.is_empty() {
        return AccountIdentity {
            reliable: false,
            status: "missing_realm".to_string(),
            account_id: String::new(),
            raw_id,
            realm,
            name,
            reason: "Snapshot does not specify the World of Tanks region (EU required)."
                .to_string(),
        };
    }
    if realm != "EU" {
        return AccountIdentity {
            reliable: false,
            status: "unsupported_region".to_string(),
            account_id: String::new(),
            raw_id,
            realm: realm.clone(),
            name,
            reason: format!(
                "Region {realm} is unsupported. Automation supports World of Tanks EU only."
            ),
        };
    }
    let canonical_id = if id_low.starts_with("eu:") {
        id_low
    } else {
        format!("eu:{id_low}")
    };
    AccountIdentity {
        reliable: true,
        status: "reliable".to_string(),
        account_id: canonical_id,
        raw_id,
        realm: "EU".to_string(),
        name,
        reason: String::new(),
    }
}

pub fn snapshot_staleness(updated_at: Option<&Value>, now: i64) -> (bool, String) {
    let Some(ts) = updated_at
        .filter(|v| !v.is_boolean())
        .and_then(|v| v.as_i64().or_else(|| v.as_f64().map(|f| f as i64)))
        .filter(|&n| n > 0)
    else {
        return (true, "Snapshot has no valid timestamp.".to_string());
    };
    if ts > now + FUTURE_CLOCK_SKEW_SECONDS {
        return (true, "Snapshot timestamp is in the future.".to_string());
    }
    if now - ts > STALE_SNAPSHOT_SECONDS {
        return (true, "Snapshot is older than 90 days.".to_string());
    }
    (false, String::new())
}

pub fn normalize_automation_prefs(raw: Option<&Value>) -> Map<String, Value> {
    let mut out = Map::new();
    let obj = raw.and_then(|v| v.as_object());
    let mode = obj
        .and_then(|o| o.get("mode"))
        .and_then(|v| v.as_str())
        .filter(|m| VALID_AUTOMATION_MODES.contains(m))
        .unwrap_or("manual");
    let policy = obj
        .and_then(|o| o.get("new_vehicle_policy"))
        .and_then(|v| v.as_str())
        .filter(|p| VALID_NEW_VEHICLE_POLICIES.contains(p))
        .unwrap_or("ask");
    let notifications = obj
        .and_then(|o| o.get("notifications"))
        .and_then(|v| v.as_bool())
        .unwrap_or(true);
    out.insert("mode".into(), Value::String(mode.to_string()));
    out.insert(
        "new_vehicle_policy".into(),
        Value::String(policy.to_string()),
    );
    out.insert("notifications".into(), Value::Bool(notifications));
    out
}

pub fn read_automation_prefs(cfg: &Value) -> (String, String, bool) {
    let norm = normalize_automation_prefs(cfg.get("automation"));
    let mode = norm["mode"].as_str().unwrap_or("manual").to_string();
    let policy = norm["new_vehicle_policy"]
        .as_str()
        .unwrap_or("ask")
        .to_string();
    let notifications = norm["notifications"].as_bool().unwrap_or(true);
    (mode, policy, notifications)
}

fn write_json_atomic(path: &Path, value: &Value) -> Result<(), String> {
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent)
            .map_err(|e| format!("Could not create directory {}: {e}", parent.display()))?;
    }
    let serialized = serde_json::to_string_pretty(value)
        .map_err(|e| format!("Could not serialize JSON: {e}"))?;
    let tmp = path.with_extension(format!("json.{}.{}.tmp", std::process::id(), next_id_seq()));
    fs::write(&tmp, serialized.as_bytes())
        .map_err(|e| format!("Could not write {}: {e}", tmp.display()))?;
    let mut last_err = None;
    for attempt in 0..4 {
        match fs::rename(&tmp, path) {
            Ok(()) => return Ok(()),
            Err(e) => {
                last_err = Some(e);
                if attempt < 3 {
                    std::thread::sleep(Duration::from_millis(15));
                }
            }
        }
    }
    let _ = fs::remove_file(&tmp);
    Err(format!(
        "Could not replace {}: {}",
        path.display(),
        last_err.map(|e| e.to_string()).unwrap_or_default()
    ))
}

fn load_json_object(path: &Path) -> Option<Map<String, Value>> {
    let raw = fs::read_to_string(path).ok()?;
    let val: Value = serde_json::from_str(&raw).ok()?;
    val.as_object().cloned()
}

pub fn default_accounts_state() -> Map<String, Value> {
    let mut m = Map::new();
    m.insert("version".into(), json!(1));
    m.insert("active_account_id".into(), Value::Null);
    m.insert("accounts".into(), json!({}));
    m.insert("manual_exclusions".into(), json!([]));
    m.insert("last_identity_warning".into(), Value::Null);
    m
}

pub fn load_accounts_state(data_root: &Path) -> Map<String, Value> {
    let path = accounts_state_path(data_root);
    let Some(mut data) = load_json_object(&path) else {
        return default_accounts_state();
    };
    if data.get("version").and_then(|v| v.as_i64()) != Some(1) {
        return default_accounts_state();
    }
    if !data.get("accounts").map(|v| v.is_object()).unwrap_or(false) {
        data.insert("accounts".into(), json!({}));
    }
    if !data
        .get("manual_exclusions")
        .map(|v| v.is_array())
        .unwrap_or(false)
    {
        data.insert("manual_exclusions".into(), json!([]));
    }
    data
}

pub fn save_accounts_state(data_root: &Path, state: &Map<String, Value>) -> Result<(), String> {
    write_json_atomic(
        &accounts_state_path(data_root),
        &Value::Object(state.clone()),
    )
}

pub fn default_automation_state() -> Map<String, Value> {
    let mut m = Map::new();
    m.insert("version".into(), json!(1));
    m.insert("jobs".into(), json!([]));
    m.insert("notifications".into(), json!([]));
    m
}

pub fn load_automation_state(data_root: &Path) -> Map<String, Value> {
    let path = automation_state_path(data_root);
    let Some(mut data) = load_json_object(&path) else {
        return default_automation_state();
    };
    if data.get("version").and_then(|v| v.as_i64()) != Some(1) {
        return default_automation_state();
    }
    if !data.get("jobs").map(|v| v.is_array()).unwrap_or(false) {
        data.insert("jobs".into(), json!([]));
    }
    if !data
        .get("notifications")
        .map(|v| v.is_array())
        .unwrap_or(false)
    {
        data.insert("notifications".into(), json!([]));
    }
    data
}

pub fn save_automation_state(data_root: &Path, state: &Map<String, Value>) -> Result<(), String> {
    write_json_atomic(
        &automation_state_path(data_root),
        &Value::Object(state.clone()),
    )
}

/// On host startup, convert any previously "running" background job record into a
/// recoverable "paused" record with reason "interrupted".
pub fn recover_interrupted_automation_jobs(data_root: &Path) -> bool {
    let _g = automation_lock().lock().unwrap_or_else(|e| e.into_inner());
    let mut state = load_automation_state(data_root);
    let now = unix_now();
    let mut changed = false;
    if let Some(jobs) = state.get_mut("jobs").and_then(|v| v.as_array_mut()) {
        for job in jobs.iter_mut() {
            if job.get("status").and_then(|v| v.as_str()) == Some("running") {
                if let Some(obj) = job.as_object_mut() {
                    obj.insert("status".into(), json!("paused"));
                    obj.insert("reason_code".into(), json!("interrupted"));
                    obj.insert(
                        "reason".into(),
                        json!("Paused: previous run was interrupted. Retry to continue."),
                    );
                    obj.insert("updated_at".into(), json!(now));
                    changed = true;
                }
            }
        }
    }
    if changed {
        let _ = save_automation_state(data_root, &state);
    }
    changed
}

pub fn push_notification(
    data_root: &Path,
    level: &str,
    title: &str,
    message: &str,
    enabled: bool,
) -> Option<Value> {
    if !enabled {
        return None;
    }
    let _g = automation_lock().lock().unwrap_or_else(|e| e.into_inner());
    let mut state = load_automation_state(data_root);
    let now = unix_now();
    let arr = state.get_mut("notifications").and_then(|v| v.as_array_mut())?;
    let id = format!("notif-{}-{}", now, next_id_seq());
    let item = json!({
        "id": id,
        "level": level,
        "title": title,
        "message": message,
        "created_at": now,
        "read": false,
    });
    arr.insert(0, item.clone());
    if arr.len() > 40 {
        arr.truncate(40);
    }
    let _ = save_automation_state(data_root, &state);
    Some(item)
}

pub fn record_automation_job(
    data_root: &Path,
    mut job: Map<String, Value>,
) -> Result<Value, String> {
    let _g = automation_lock().lock().unwrap_or_else(|e| e.into_inner());
    let mut state = load_automation_state(data_root);
    let now = unix_now();
    let arr = state
        .get_mut("jobs")
        .and_then(|v| v.as_array_mut())
        .ok_or_else(|| "Invalid automation jobs list".to_string())?;
    let id = job
        .get("id")
        .and_then(|v| v.as_str())
        .filter(|s| !s.is_empty())
        .map(|s| s.to_string())
        .unwrap_or_else(|| format!("auto-{}-{}", now, next_id_seq()));
    job.insert("id".into(), Value::String(id.clone()));
    job.entry("created_at".to_string()).or_insert(json!(now));
    job.insert("updated_at".into(), json!(now));
    let val = Value::Object(job);
    if let Some(existing) = arr
        .iter_mut()
        .find(|item| item.get("id").and_then(|v| v.as_str()) == Some(id.as_str()))
    {
        *existing = val.clone();
    } else {
        arr.insert(0, val.clone());
    }
    if arr.len() > 50 {
        arr.truncate(50);
    }
    save_automation_state(data_root, &state)?;
    Ok(val)
}

pub fn update_automation_job(
    data_root: &Path,
    id: &str,
    mut patch: impl FnMut(&mut Map<String, Value>),
) -> Option<Value> {
    let _g = automation_lock().lock().unwrap_or_else(|e| e.into_inner());
    let mut state = load_automation_state(data_root);
    let now = unix_now();
    let mut updated = None;
    if let Some(arr) = state.get_mut("jobs").and_then(|v| v.as_array_mut()) {
        for item in arr.iter_mut() {
            if item.get("id").and_then(|v| v.as_str()) == Some(id) {
                if let Some(obj) = item.as_object_mut() {
                    patch(obj);
                    obj.insert("updated_at".into(), json!(now));
                    updated = Some(Value::Object(obj.clone()));
                }
                break;
            }
        }
    }
    if updated.is_some() {
        let _ = save_automation_state(data_root, &state);
    }
    updated
}

/// Marks every prepared job done after an Apply and returns the changed jobs.
pub fn finish_prepared_jobs(data_root: &Path) -> Vec<Value> {
    let _g = automation_lock().lock().unwrap_or_else(|e| e.into_inner());
    let mut state = load_automation_state(data_root);
    let mut changed = Vec::new();
    for job in state.get_mut("jobs").and_then(Value::as_array_mut).into_iter().flatten() {
        if job["status"] == "ready_to_apply" {
            job["status"] = json!("done");
            job["reason"] = json!("Installed with Apply to game.");
            job["updated_at"] = json!(unix_now());
            changed.push(job.clone());
        }
    }
    if !changed.is_empty() {
        let _ = save_automation_state(data_root, &state);
    }
    changed
}

pub fn dismiss_automation_job(data_root: &Path, id: &str) -> bool {
    let _g = automation_lock().lock().unwrap_or_else(|e| e.into_inner());
    let mut state = load_automation_state(data_root);
    let before = state["jobs"].as_array().map(|a| a.len()).unwrap_or(0);
    if let Some(arr) = state.get_mut("jobs").and_then(|v| v.as_array_mut()) {
        arr.retain(|item| item.get("id").and_then(|v| v.as_str()) != Some(id));
    }
    let after = state["jobs"].as_array().map(|a| a.len()).unwrap_or(0);
    if after != before {
        let _ = save_automation_state(data_root, &state);
        return true;
    }
    false
}

pub fn mark_notifications_read(data_root: &Path) -> Result<(), String> {
    let _g = automation_lock().lock().unwrap_or_else(|e| e.into_inner());
    let mut state = load_automation_state(data_root);
    if let Some(arr) = state.get_mut("notifications").and_then(|v| v.as_array_mut()) {
        for n in arr.iter_mut() {
            if let Some(obj) = n.as_object_mut() {
                obj.insert("read".into(), json!(true));
            }
        }
    }
    save_automation_state(data_root, &state)
}

/// Save a snapshot of the last manually applied configuration so background auto-delta
/// jobs never leak saved-for-later or unsaved edits.
pub fn save_applied_config(data_root: &Path, cfg: &Value) -> Result<(), String> {
    let _g = automation_lock().lock().unwrap_or_else(|e| e.into_inner());
    let path = applied_config_path(data_root);
    let payload = json!({
        "version": 1,
        "applied_at": unix_now(),
        "config": cfg,
    });
    save_config_atomic(&path, &payload)
}

pub fn load_applied_config(data_root: &Path) -> Option<Value> {
    let path = applied_config_path(data_root);
    let data = load_json_object(&path)?;
    if data.get("version").and_then(|v| v.as_i64()) != Some(1) {
        return None;
    }
    let cfg = data.get("config")?;
    if !cfg.is_object() {
        return None;
    }
    Some(cfg.clone())
}

/// Build an isolated config derived strictly from `applied_config.json` plus ONLY the
/// specified delta tank entries from `global_cfg`. Returns `Err(reason)` when safe
/// isolation cannot be guaranteed (e.g., missing/corrupt applied baseline).
pub fn build_isolated_delta_config(
    data_root: &Path,
    global_cfg: &Value,
    target_tank_keys: &[String],
) -> Result<Value, String> {
    let Some(mut base) = load_applied_config(data_root) else {
        return Err("Apply manually once to establish a baseline before automatic installation.".to_string());
    };
    let global_tanks = global_cfg
        .get("tanks")
        .and_then(|v| v.as_array())
        .ok_or_else(|| "Global configuration tanks list is invalid.".to_string())?;
    let base_obj = base
        .as_object_mut()
        .ok_or_else(|| "Applied baseline config is invalid.".to_string())?;
    let base_game = base_obj
        .get("game_dir")
        .and_then(|v| v.as_str())
        .unwrap_or("");
    let global_game = global_cfg
        .get("game_dir")
        .and_then(|v| v.as_str())
        .unwrap_or("");
    if normcase(&normalize_path_str(base_game)) != normcase(&normalize_path_str(global_game)) {
        return Err("Game folder changed since last Apply. Apply manually first.".to_string());
    }

    let wanted: BTreeSet<&str> = target_tank_keys.iter().map(|s| s.as_str()).collect();
    if wanted.is_empty() {
        return Err("No eligible vehicles selected for delta processing.".to_string());
    }

    let mut base_tanks = base_obj
        .get("tanks")
        .and_then(|v| v.as_array())
        .cloned()
        .unwrap_or_default();

    let mut matched_any = false;
    for gt in global_tanks {
        let Some(g_obj) = gt.as_object() else { continue };
        let key = tank_key_for(g_obj);
        if !wanted.contains(key.as_str()) {
            continue;
        }
        if g_obj.get("enabled").and_then(|v| v.as_bool()) == Some(false) {
            continue;
        }
        matched_any = true;
        if let Some(existing) = base_tanks.iter_mut().find(|bt| {
            bt.as_object()
                .map(|o| tank_key_for(o) == key)
                .unwrap_or(false)
        }) {
            *existing = gt.clone();
        } else {
            base_tanks.push(gt.clone());
        }
    }
    if !matched_any {
        return Err("Selected delta vehicles are not eligible or were disabled.".to_string());
    }
    base_obj.insert("tanks".into(), Value::Array(base_tanks));
    Ok(base)
}

/// After an `auto_install` delta succeeds, update ONLY those delta tank entries in
/// `applied_config.json`, preserving all other applied fields (e.g. shadows).
pub fn record_delta_applied_tanks(
    data_root: &Path,
    delta_cfg: &Value,
    target_tank_keys: &[String],
) -> Result<(), String> {
    let _g = automation_lock().lock().unwrap_or_else(|e| e.into_inner());
    let Some(mut baseline) = load_applied_config(data_root) else {
        return Ok(());
    };
    let wanted: BTreeSet<&str> = target_tank_keys.iter().map(|s| s.as_str()).collect();
    let delta_tanks = delta_cfg
        .get("tanks")
        .and_then(|v| v.as_array())
        .cloned()
        .unwrap_or_default();
    let base_obj = baseline
        .as_object_mut()
        .ok_or_else(|| "Applied baseline config is invalid.".to_string())?;
    let mut base_tanks = base_obj
        .get("tanks")
        .and_then(|v| v.as_array())
        .cloned()
        .unwrap_or_default();
    for dt in delta_tanks {
        let Some(d_obj) = dt.as_object() else { continue };
        let key = tank_key_for(d_obj);
        if !wanted.contains(key.as_str()) {
            continue;
        }
        if let Some(existing) = base_tanks.iter_mut().find(|bt| {
            bt.as_object()
                .map(|o| tank_key_for(o) == key)
                .unwrap_or(false)
        }) {
            *existing = dt;
        } else {
            base_tanks.push(dt);
        }
    }
    base_obj.insert("tanks".into(), Value::Array(base_tanks));
    let payload = json!({
        "version": 1,
        "applied_at": unix_now(),
        "config": baseline,
    });
    save_config_atomic(&applied_config_path(data_root), &payload)
}

fn canonical_nation(tag: &str) -> String {
    match tag.trim().to_ascii_lowercase().as_str() {
        "germany" | "german" => "germany".to_string(),
        "ussr" | "russian" => "ussr".to_string(),
        "usa" | "american" => "usa".to_string(),
        "uk" | "british" => "uk".to_string(),
        "france" | "french" => "france".to_string(),
        "china" | "chinese" => "china".to_string(),
        "japan" | "japanese" => "japan".to_string(),
        "czech" => "czech".to_string(),
        "sweden" => "sweden".to_string(),
        "poland" => "poland".to_string(),
        "italy" => "italy".to_string(),
        other => other.to_string(),
    }
}

fn nation_from_vehicle_dir(vdir: &str) -> String {
    let first = vdir.as_bytes().first().copied().unwrap_or(b' ');
    match first {
        b'A' => "usa",
        b'G' => "germany",
        b'R' => "ussr",
        b'F' => "france",
        b'S' => "sweden",
        b'C' => "china",
        b'J' => "japan",
        b'P' => "poland",
        b'I' => "italy",
        _ => {
            if vdir.starts_with("GB") {
                "uk"
            } else if vdir.starts_with("Cz") {
                "czech"
            } else {
                ""
            }
        }
    }
    .to_string()
}

pub struct SnapshotSyncResult {
    pub newly_seen_dirs: Vec<String>,
    pub identity: AccountIdentity,
    pub stale: bool,
    pub stale_reason: String,
    pub snapshot_status: String,
}

/// Reconcile a loaded garage snapshot into persistent per-account state.
/// Never clears or overwrites known account inventories when snapshot is missing,
/// corrupt, stale, or lacks reliable EU identity.
pub fn sync_snapshot_into_accounts(
    data_root: &Path,
    snapshot: Option<&Value>,
    snapshot_status: &str,
    global_cfg: &Value,
) -> SnapshotSyncResult {
    let now = unix_now();
    if snapshot_status != "ok" || snapshot.is_none() {
        return SnapshotSyncResult {
            newly_seen_dirs: Vec::new(),
            identity: parse_account_identity(None),
            stale: false,
            stale_reason: String::new(),
            snapshot_status: snapshot_status.to_string(),
        };
    }
    let snap = snapshot.unwrap();
    let identity = parse_account_identity(Some(snap));
    let (stale, stale_reason) = snapshot_staleness(snap.get("updated_at"), now);
    if !identity.reliable {
        let _g = accounts_lock().lock().unwrap_or_else(|e| e.into_inner());
        let mut st = load_accounts_state(data_root);
        st.insert(
            "last_identity_warning".into(),
            json!({
                "status": identity.status,
                "reason": identity.reason,
                "realm": identity.realm,
                "at": now,
            }),
        );
        let _ = save_accounts_state(data_root, &st);
        return SnapshotSyncResult {
            newly_seen_dirs: Vec::new(),
            identity,
            stale,
            stale_reason,
            snapshot_status: "ok".to_string(),
        };
    }

    let updated_at = snap
        .get("updated_at")
        .filter(|v| !v.is_boolean())
        .and_then(|v| v.as_i64().or_else(|| v.as_f64().map(|f| f as i64)))
        .filter(|&n| n > 0)
        .unwrap_or(now);

    // Deduplicate vehicles within the snapshot by vehicle_dir.
    let mut dedup: BTreeMap<String, Value> = BTreeMap::new();
    if let Some(arr) = snap.get("vehicles").and_then(|v| v.as_array()) {
        for raw in arr {
            let Some(obj) = raw.as_object() else { continue };
            let vdir = obj
                .get("vehicle_dir")
                .and_then(|v| v.as_str())
                .unwrap_or("")
                .trim();
            if vdir.is_empty() {
                continue;
            }
            let raw_name = obj
                .get("display_name")
                .and_then(|v| v.as_str())
                .map(|s| s.trim())
                .filter(|s| !s.is_empty())
                .map(|s| s.to_string())
                .unwrap_or_else(|| vehicle_display_name(vdir));
            let nation_raw = obj
                .get("nation_tag")
                .and_then(|v| v.as_str())
                .unwrap_or("");
            let nation = if nation_raw.trim().is_empty() {
                nation_from_vehicle_dir(vdir)
            } else {
                canonical_nation(nation_raw)
            };
            let tier = obj.get("tier").and_then(|v| v.as_i64()).unwrap_or(0);
            dedup.entry(vdir.to_string()).or_insert_with(|| {
                json!({
                    "vehicle_dir": vdir,
                    "display_name": raw_name,
                    "nation_tag": nation,
                    "tier": tier,
                    "first_seen_at": updated_at,
                    "last_seen_at": updated_at,
                })
            });
        }
    }

    let global_dirs: BTreeSet<String> = global_cfg
        .get("tanks")
        .and_then(|v| v.as_array())
        .map(|arr| {
            arr.iter()
                .filter_map(|t| t.get("vehicle_dir").and_then(|v| v.as_str()))
                .map(|s| s.trim().to_string())
                .filter(|s| !s.is_empty())
                .collect()
        })
        .unwrap_or_default();

    let _g = accounts_lock().lock().unwrap_or_else(|e| e.into_inner());
    let mut st = load_accounts_state(data_root);
    st.insert("last_identity_warning".into(), Value::Null);
    let excluded: BTreeSet<String> = st["manual_exclusions"]
        .as_array()
        .map(|arr| {
            arr.iter()
                .filter_map(|v| v.as_str().map(|s| s.to_string()))
                .collect()
        })
        .unwrap_or_default();

    let accounts = st
        .get_mut("accounts")
        .and_then(|v| v.as_object_mut())
        .unwrap();
    let entry = accounts
        .entry(identity.account_id.clone())
        .or_insert_with(|| {
            json!({
                "account_id": identity.account_id,
                "raw_id": identity.raw_id,
                "realm": "EU",
                "name": if identity.name.is_empty() {
                    format!("EU {}", identity.raw_id)
                } else {
                    identity.name.clone()
                },
                "last_synced_at": now,
                "snapshot_updated_at": updated_at,
                "baseline_acknowledged": false,
                "baseline_choice": Value::Null,
                "baseline_acknowledged_at": Value::Null,
                "seen_vehicle_dirs": [],
                "pending_new_dirs": [],
                "vehicles": {},
            })
        });

    let mut newly_seen_dirs = Vec::new();
    if let Some(acc) = entry.as_object_mut() {
        if !identity.name.is_empty() {
            acc.insert("name".into(), Value::String(identity.name.clone()));
        }
        let prev_updated = acc
            .get("snapshot_updated_at")
            .filter(|v| !v.is_boolean())
            .and_then(|v| v.as_i64().or_else(|| v.as_f64().map(|f| f as i64)))
            .unwrap_or(0);
        let is_empty = acc["vehicles"]
            .as_object()
            .map(|m| m.is_empty())
            .unwrap_or(true);
        // Never regress stored ownership to an older or stale snapshot.
        let accept_inventory = !stale && (updated_at >= prev_updated || is_empty);
        if accept_inventory {
            acc.insert("last_synced_at".into(), json!(now));
            acc.insert("snapshot_updated_at".into(), json!(updated_at));
            let acknowledged = acc
                .get("baseline_acknowledged")
                .and_then(|v| v.as_bool())
                .unwrap_or(false);
            let mut seen: BTreeSet<String> = acc["seen_vehicle_dirs"]
                .as_array()
                .map(|a| {
                    a.iter()
                        .filter_map(|v| v.as_str().map(|s| s.to_string()))
                        .collect()
                })
                .unwrap_or_default();
            let mut pending: BTreeSet<String> = acc["pending_new_dirs"]
                .as_array()
                .map(|a| {
                    a.iter()
                        .filter_map(|v| v.as_str().map(|s| s.to_string()))
                        .collect()
                })
                .unwrap_or_default();
            let mut merged_vehicles = acc["vehicles"].as_object().cloned().unwrap_or_default();
            // Keep first_seen_at for known vehicles and record newly observed vehicles.
            for (vdir, mut vrec) in dedup {
                if let Some(existing) = merged_vehicles.get(&vdir) {
                    if let (Some(vo), Some(fs)) = (
                        vrec.as_object_mut(),
                        existing.get("first_seen_at").cloned(),
                    ) {
                        vo.insert("first_seen_at".into(), fs);
                    }
                }
                merged_vehicles.insert(vdir.clone(), vrec);
                if acknowledged && !seen.contains(&vdir) {
                    seen.insert(vdir.clone());
                    if !global_dirs.contains(&vdir) && !excluded.contains(&vdir) {
                        pending.insert(vdir.clone());
                        newly_seen_dirs.push(vdir);
                    }
                }
            }
            acc.insert("vehicles".into(), Value::Object(merged_vehicles));
            acc.insert(
                "seen_vehicle_dirs".into(),
                Value::Array(seen.into_iter().map(Value::String).collect()),
            );
            acc.insert(
                "pending_new_dirs".into(),
                Value::Array(pending.into_iter().map(Value::String).collect()),
            );
        }
    }

    if st
        .get("active_account_id")
        .and_then(|v| v.as_str())
        .map(|s| s.is_empty())
        .unwrap_or(true)
    {
        st.insert(
            "active_account_id".into(),
            Value::String(identity.account_id.clone()),
        );
    }
    let _ = save_accounts_state(data_root, &st);

    SnapshotSyncResult {
        newly_seen_dirs,
        identity,
        stale,
        stale_reason,
        snapshot_status: "ok".to_string(),
    }
}

pub fn build_accounts_summary(
    data_root: &Path,
    global_cfg: &Value,
    snapshot_status: &str,
    identity: &AccountIdentity,
    stale: bool,
    stale_reason: &str,
) -> Value {
    let _g = accounts_lock().lock().unwrap_or_else(|e| e.into_inner());
    let st = load_accounts_state(data_root);
    let excluded: BTreeSet<String> = st["manual_exclusions"]
        .as_array()
        .map(|arr| {
            arr.iter()
                .filter_map(|v| v.as_str().map(|s| s.to_string()))
                .collect()
        })
        .unwrap_or_default();
    let global_tanks = global_cfg
        .get("tanks")
        .and_then(|v| v.as_array())
        .cloned()
        .unwrap_or_default();
    let global_enabled: BTreeSet<String> = global_tanks
        .iter()
        .filter(|t| t.get("enabled").and_then(|v| v.as_bool()) != Some(false))
        .filter_map(|t| t.get("vehicle_dir").and_then(|v| v.as_str()))
        .map(|s| s.trim().to_string())
        .collect();
    let global_disabled: BTreeSet<String> = global_tanks
        .iter()
        .filter(|t| t.get("enabled").and_then(|v| v.as_bool()) == Some(false))
        .filter_map(|t| t.get("vehicle_dir").and_then(|v| v.as_str()))
        .map(|s| s.trim().to_string())
        .collect();
    let global_all: BTreeSet<String> = global_enabled
        .union(&global_disabled)
        .cloned()
        .collect();

    let active_id = st
        .get("active_account_id")
        .and_then(|v| v.as_str())
        .filter(|s| !s.is_empty())
        .map(|s| s.to_string());
    let accounts_map = st["accounts"].as_object().cloned().unwrap_or_default();
    let mut accounts_list = Vec::new();
    let mut active_owned_dirs: Vec<String> = Vec::new();
    let mut discovery_prompt: Option<Value> = None;
    let mut new_observations: Vec<Value> = Vec::new();

    for (aid, val) in &accounts_map {
        let Some(acc) = val.as_object() else { continue };
        let veh_map = acc["vehicles"].as_object().cloned().unwrap_or_default();
        let mut known_count = 0usize;
        let mut new_count = 0usize;
        let mut excluded_count = 0usize;
        let mut new_items = Vec::new();
        for (vdir, vrec) in &veh_map {
            if global_disabled.contains(vdir) || excluded.contains(vdir) {
                excluded_count += 1;
            } else if global_all.contains(vdir) {
                known_count += 1;
            } else {
                new_count += 1;
                new_items.push(json!({
                    "vehicle_dir": vdir,
                    "display_name": vrec.get("display_name").and_then(|v| v.as_str()).unwrap_or(vdir),
                    "nation_tag": vrec.get("nation_tag").and_then(|v| v.as_str()).unwrap_or(""),
                    "tier": vrec.get("tier").and_then(|v| v.as_i64()).unwrap_or(0),
                }));
            }
        }
        let acknowledged = acc
            .get("baseline_acknowledged")
            .and_then(|v| v.as_bool())
            .unwrap_or(false);
        let pending_dirs: Vec<String> = acc["pending_new_dirs"]
            .as_array()
            .map(|arr| {
                arr.iter()
                    .filter_map(|v| v.as_str().map(|s| s.to_string()))
                    .filter(|d| !global_all.contains(d) && !excluded.contains(d))
                    .collect()
            })
            .unwrap_or_default();
        let is_active = active_id.as_deref() == Some(aid.as_str());
        if is_active {
            active_owned_dirs = veh_map.keys().cloned().collect();
            if !acknowledged {
                discovery_prompt = Some(json!({
                    "account_id": aid,
                    "account_name": acc.get("name").and_then(|v| v.as_str()).unwrap_or(aid),
                    "realm": "EU",
                    "snapshot_updated_at": acc.get("snapshot_updated_at").cloned().unwrap_or(Value::Null),
                    "known_count": known_count,
                    "new_count": new_count,
                    "excluded_count": excluded_count,
                    "new_vehicles": new_items,
                }));
            } else if !pending_dirs.is_empty() {
                for d in &pending_dirs {
                    if let Some(vrec) = veh_map.get(d) {
                        new_observations.push(json!({
                            "account_id": aid,
                            "account_name": acc.get("name").and_then(|v| v.as_str()).unwrap_or(aid),
                            "vehicle_dir": d,
                            "display_name": vrec.get("display_name").and_then(|v| v.as_str()).unwrap_or(d),
                            "nation_tag": vrec.get("nation_tag").and_then(|v| v.as_str()).unwrap_or(""),
                            "tier": vrec.get("tier").and_then(|v| v.as_i64()).unwrap_or(0),
                        }));
                    }
                }
            }
        }
        accounts_list.push(json!({
            "account_id": aid,
            "raw_id": acc.get("raw_id").and_then(|v| v.as_str()).unwrap_or(""),
            "realm": "EU",
            "name": acc.get("name").and_then(|v| v.as_str()).unwrap_or(aid),
            "vehicle_count": veh_map.len(),
            "known_count": known_count,
            "new_count": new_count,
            "excluded_count": excluded_count,
            "baseline_acknowledged": acknowledged,
            "baseline_choice": acc.get("baseline_choice").cloned().unwrap_or(Value::Null),
            "last_synced_at": acc.get("last_synced_at").cloned().unwrap_or(Value::Null),
            "snapshot_updated_at": acc.get("snapshot_updated_at").cloned().unwrap_or(Value::Null),
            "pending_new_count": pending_dirs.len(),
            "active": is_active,
        }));
    }

    let ownership_state = if active_id.is_some() && accounts_map.contains_key(active_id.as_deref().unwrap()) {
        "known"
    } else {
        "unknown"
    };

    json!({
        "ownership_state": ownership_state,
        "active_account_id": active_id,
        "active_owned_dirs": active_owned_dirs,
        "accounts": accounts_list,
        "manual_exclusions": excluded.into_iter().collect::<Vec<_>>(),
        "snapshot_status": snapshot_status,
        "snapshot_stale": stale,
        "snapshot_stale_reason": stale_reason,
        "identity": identity,
        "discovery_prompt": discovery_prompt,
        "new_observations": new_observations,
    })
}

pub fn select_active_account(data_root: &Path, account_id: &str) -> Result<String, String> {
    let _g = accounts_lock().lock().unwrap_or_else(|e| e.into_inner());
    let mut st = load_accounts_state(data_root);
    let target = account_id.trim().to_ascii_lowercase();
    if !st["accounts"]
        .as_object()
        .is_some_and(|m| m.contains_key(&target))
    {
        return Err("Unknown EU account.".to_string());
    }
    st.insert("active_account_id".into(), Value::String(target.clone()));
    save_accounts_state(data_root, &st)?;
    Ok(target)
}

pub struct DiscoveryAckOutcome {
    pub added_tank_keys: Vec<String>,
    pub added_labels: Vec<String>,
    pub choice: String,
    pub updated_config: Option<Value>,
}

/// Acknowledge the one-time discovery prompt (or subsequent new observations) for an account.
/// Preserves existing choices and manual exclusions (`enabled: false` and `manual_exclusions`).
pub fn acknowledge_account_discovery(
    data_root: &Path,
    account_id: &str,
    choice: &str,
    vehicle_dirs_filter: Option<&[String]>,
    global_cfg: &Value,
    config_path: &Path,
) -> Result<DiscoveryAckOutcome, String> {
    if !matches!(choice, "review" | "enable" | "skip") {
        return Err("Choice must be review, enable, or skip.".to_string());
    }
    let now = unix_now();
    let _g = accounts_lock().lock().unwrap_or_else(|e| e.into_inner());
    let mut st = load_accounts_state(data_root);
    let target_id = if account_id.trim().is_empty() {
        st.get("active_account_id")
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .to_string()
    } else {
        account_id.trim().to_ascii_lowercase()
    };
    let mut excluded: BTreeSet<String> = st["manual_exclusions"]
        .as_array()
        .map(|arr| {
            arr.iter()
                .filter_map(|v| v.as_str().map(|s| s.to_string()))
                .collect()
        })
        .unwrap_or_default();

    let Some(acc) = st
        .get_mut("accounts")
        .and_then(|v| v.as_object_mut())
        .and_then(|m| m.get_mut(&target_id))
        .and_then(|v| v.as_object_mut())
    else {
        return Err("Account not found. Sync a reliable EU Garage snapshot first.".to_string());
    };

    let veh_map = acc["vehicles"].as_object().cloned().unwrap_or_default();
    let mut seen: BTreeSet<String> = acc["seen_vehicle_dirs"]
        .as_array()
        .map(|a| {
            a.iter()
                .filter_map(|v| v.as_str().map(|s| s.to_string()))
                .collect()
        })
        .unwrap_or_default();
    let mut pending: BTreeSet<String> = acc["pending_new_dirs"]
        .as_array()
        .map(|a| {
            a.iter()
                .filter_map(|v| v.as_str().map(|s| s.to_string()))
                .collect()
        })
        .unwrap_or_default();

    let filter_set: Option<BTreeSet<String>> = vehicle_dirs_filter.map(|list| {
        list.iter()
            .map(|s| s.trim().to_string())
            .filter(|s| !s.is_empty())
            .collect()
    });

    let mut added_tank_keys = Vec::new();
    let mut added_labels = Vec::new();
    let mut updated_config = None;

    if choice == "enable" {
        let mut cfg = global_cfg.clone();
        let tanks = cfg
            .as_object_mut()
            .and_then(|o| o.get_mut("tanks"))
            .and_then(|v| v.as_array_mut())
            .ok_or_else(|| "Invalid global config tanks list.".to_string())?;
        let existing_dirs: BTreeSet<String> = tanks
            .iter()
            .filter_map(|t| t.get("vehicle_dir").and_then(|v| v.as_str()))
            .map(|s| s.trim().to_string())
            .collect();
        let mut existing_keys: BTreeSet<String> = tanks
            .iter()
            .filter_map(|t| t.as_object().map(tank_key_for))
            .collect();

        for (vdir, vrec) in &veh_map {
            if let Some(ref fs) = filter_set {
                if !fs.contains(vdir) {
                    continue;
                }
            }
            if existing_dirs.contains(vdir) || excluded.contains(vdir) {
                continue;
            }
            let nation_raw = vrec
                .get("nation_tag")
                .and_then(|v| v.as_str())
                .unwrap_or("");
            let nation = if nation_raw.is_empty() {
                nation_from_vehicle_dir(vdir)
            } else {
                canonical_nation(nation_raw)
            };
            let display_name = vrec
                .get("display_name")
                .and_then(|v| v.as_str())
                .filter(|s| !s.is_empty())
                .map(|s| s.to_string())
                .unwrap_or_else(|| vehicle_display_name(vdir));
            let tier = vrec.get("tier").and_then(|v| v.as_i64()).unwrap_or(0);
            let mut base_key = vehicle_display_name(vdir)
                .to_ascii_lowercase()
                .replace(|c: char| !c.is_ascii_alphanumeric(), "_")
                .trim_matches('_')
                .to_string();
            if base_key.is_empty() {
                base_key = vdir.to_ascii_lowercase();
            }
            let mut key = base_key.clone();
            let mut suffix = 2u32;
            while existing_keys.contains(&key) {
                key = format!("{base_key}_{suffix}");
                suffix += 1;
            }
            existing_keys.insert(key.clone());
            let mut entry = json!({
                "key": key,
                "nation": nation,
                "vehicle_dir": vdir,
                "display_name": display_name,
                "wotmod": format!("wotgim_tank_{key}.wotmod"),
                "enabled": true,
                "include_chassis": false,
                "include_skins_chassis": [],
                "mark_badges": false,
            });
            if tier > 0 {
                entry.as_object_mut().unwrap().insert("tier".into(), json!(tier));
            }
            tanks.push(entry);
            added_tank_keys.push(key);
            added_labels.push(display_name);
        }
        if !added_tank_keys.is_empty() {
            crate::config::validate_and_normalize_config(&mut cfg, global_cfg)?;
            save_config_atomic(config_path, &cfg)?;
            updated_config = Some(cfg);
        }
    } else if choice == "skip" && filter_set.is_some() {
        // Dismissing specific post-baseline observations records them as manually excluded.
        if let Some(ref fs) = filter_set {
            for d in fs {
                excluded.insert(d.clone());
            }
        }
    }

    // Mark all observed vehicles in this account as seen on baseline acknowledgement.
    if let Some(ref fs) = filter_set {
        for d in fs {
            seen.insert(d.clone());
            pending.remove(d);
        }
    } else {
        for vdir in veh_map.keys() {
            seen.insert(vdir.clone());
        }
        pending.clear();
        acc.insert("baseline_acknowledged".into(), json!(true));
        acc.insert("baseline_choice".into(), json!(choice));
        acc.insert("baseline_acknowledged_at".into(), json!(now));
    }
    acc.insert(
        "seen_vehicle_dirs".into(),
        Value::Array(seen.into_iter().map(Value::String).collect()),
    );
    acc.insert(
        "pending_new_dirs".into(),
        Value::Array(pending.into_iter().map(Value::String).collect()),
    );
    st.insert(
        "manual_exclusions".into(),
        Value::Array(excluded.into_iter().map(Value::String).collect()),
    );
    save_accounts_state(data_root, &st)?;

    Ok(DiscoveryAckOutcome {
        added_tank_keys,
        added_labels,
        choice: choice.to_string(),
        updated_config,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn temp_dir(name: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!("wotgim-acc-{name}-{}", unix_now()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    #[test]
    fn an_apply_finishes_only_prepared_jobs() {
        let dir = temp_dir("prepared");
        for (id, status) in [("a", "ready_to_apply"), ("b", "paused")] {
            let job = json!({"id": id, "status": status});
            record_automation_job(&dir, job.as_object().unwrap().clone()).unwrap();
        }
        let done = finish_prepared_jobs(&dir);
        assert_eq!(done.len(), 1);
        assert_eq!((&done[0]["id"], &done[0]["status"]), (&json!("a"), &json!("done")));
        assert!(finish_prepared_jobs(&dir).is_empty());
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn validates_eu_identity_and_rejects_missing_or_other_regions() {
        assert!(!parse_account_identity(None).reliable);
        let no_id = json!({"version": 1, "vehicles": []});
        assert_eq!(parse_account_identity(Some(&no_id)).status, "missing");

        let no_realm = json!({"version": 1, "account_id": "51234", "vehicles": []});
        assert_eq!(parse_account_identity(Some(&no_realm)).status, "missing_realm");

        let ru = json!({"version": 1, "account_id": "51234", "account_realm": "RU", "vehicles": []});
        assert_eq!(parse_account_identity(Some(&ru)).status, "unsupported_region");

        let bare_prefix = json!({"version": 1, "account_id": "eu:", "account_realm": "EU", "vehicles": []});
        assert_eq!(parse_account_identity(Some(&bare_prefix)).status, "missing");

        let eu = json!({"version": 1, "account_id": "51234", "account_realm": "eu", "account_name": "Ace", "vehicles": []});
        let id = parse_account_identity(Some(&eu));
        assert!(id.reliable);
        assert_eq!(id.account_id, "eu:51234");
        assert_eq!(id.realm, "EU");
        assert_eq!(id.name, "Ace");
    }

    #[test]
    fn isolated_delta_config_excludes_saved_shadow_changes() {
        let root = temp_dir("delta");
        let applied = json!({
            "game_dir": "C:\\WoT",
            "shadows": {"dynamic_shadows": true, "water_effects": false},
            "tanks": [{"key": "leopard", "vehicle_dir": "G89_Leopard1", "enabled": true}],
        });
        save_applied_config(&root, &applied).unwrap();
        let global = json!({
            "game_dir": "C:\\WoT",
            "shadows": {"dynamic_shadows": true, "water_effects": true},
            "tanks": [
                {"key": "leopard", "vehicle_dir": "G89_Leopard1", "enabled": true},
                {"key": "e_100", "vehicle_dir": "G56_E-100", "enabled": true},
            ],
        });
        let delta = build_isolated_delta_config(&root, &global, &["e_100".to_string()]).unwrap();
        assert_eq!(delta["shadows"]["water_effects"], false);
        assert_eq!(delta["tanks"].as_array().unwrap().len(), 2);

        record_delta_applied_tanks(&root, &delta, &["e_100".to_string()]).unwrap();
        let next_applied = load_applied_config(&root).unwrap();
        assert_eq!(next_applied["shadows"]["water_effects"], false);
        assert_eq!(next_applied["tanks"].as_array().unwrap().len(), 2);
        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn overlapping_accounts_deduplicate_and_preserve_exclusions() {
        let root = temp_dir("overlap");
        let cfg_path = root.join("config.json");
        let now = unix_now();
        let cfg = json!({
            "schema_version": 1,
            "game_dir": "C:\\WoT",
            "tanks": [{"key": "maus", "nation": "germany", "vehicle_dir": "G42_Maus", "enabled": false, "wotmod": "wotgim_tank_maus.wotmod"}],
            "defaults": {"tank_am_scale": 4, "tank_anm_scale": 2, "camo_scale": 4, "attachment_scale": 2},
            "shadows": {},
        });
        save_config_atomic(&cfg_path, &cfg).unwrap();
        let snap_a = json!({
            "version": 1, "account_id": "111", "account_realm": "EU", "account_name": "Alpha", "updated_at": now,
            "vehicles": [
                {"vehicle_dir": "G42_Maus", "display_name": "Maus", "nation_tag": "germany", "tier": 10},
                {"vehicle_dir": "G89_Leopard1", "display_name": "Leopard 1", "nation_tag": "germany", "tier": 10},
                {"vehicle_dir": "G89_Leopard1", "display_name": "Leopard 1", "nation_tag": "germany", "tier": 10},
            ],
        });
        sync_snapshot_into_accounts(&root, Some(&snap_a), "ok", &cfg);
        let ack = acknowledge_account_discovery(&root, "eu:111", "enable", None, &cfg, &cfg_path).unwrap();
        assert_eq!(ack.added_labels, vec!["Leopard 1".to_string()]);
        let cfg2 = ack.updated_config.unwrap();
        // Disabled Maus must stay disabled.
        assert_eq!(cfg2["tanks"][0]["enabled"], false);

        // Account B shares Leopard 1 and adds IS-7.
        let snap_b = json!({
            "version": 1, "account_id": "222", "account_realm": "EU", "account_name": "Bravo", "updated_at": now,
            "vehicles": [
                {"vehicle_dir": "G89_Leopard1", "display_name": "Leopard 1", "nation_tag": "germany", "tier": 10},
                {"vehicle_dir": "R45_IS-7", "display_name": "IS-7", "nation_tag": "ussr", "tier": 10},
            ],
        });
        sync_snapshot_into_accounts(&root, Some(&snap_b), "ok", &cfg2);
        select_active_account(&root, "eu:222").unwrap();
        let sum = build_accounts_summary(&root, &cfg2, "ok", &parse_account_identity(Some(&snap_b)), false, "");
        assert_eq!(sum["discovery_prompt"]["known_count"], 1);
        assert_eq!(sum["discovery_prompt"]["new_count"], 1);
        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn rejects_stale_or_older_float_snapshot_and_generates_unique_ids_at_cap() {
        let root = temp_dir("guards");
        let now = unix_now();
        let cfg = json!({"schema_version": 1, "game_dir": "C:\\WoT", "tanks": [], "shadows": {}});

        // Stale snapshot must not populate an empty account.
        let stale_snap = json!({
            "version": 1, "account_id": "333", "account_realm": "EU", "updated_at": now - STALE_SNAPSHOT_SECONDS - 10,
            "vehicles": [{"vehicle_dir": "R45_IS-7", "display_name": "IS-7", "nation_tag": "ussr", "tier": 10}],
        });
        let res_stale = sync_snapshot_into_accounts(&root, Some(&stale_snap), "ok", &cfg);
        assert!(res_stale.stale);
        let st = load_accounts_state(&root);
        assert!(st["accounts"]["eu:333"]["vehicles"].as_object().unwrap().is_empty());

        // Newer float timestamp followed by older float timestamp must not regress.
        let fresh_snap = json!({
            "version": 1, "account_id": "333", "account_realm": "EU", "updated_at": (now - 10) as f64 + 0.5,
            "vehicles": [{"vehicle_dir": "R45_IS-7", "display_name": "IS-7", "nation_tag": "ussr", "tier": 10}],
        });
        sync_snapshot_into_accounts(&root, Some(&fresh_snap), "ok", &cfg);
        let older_snap = json!({
            "version": 1, "account_id": "333", "account_realm": "EU", "updated_at": (now - 100) as f64 + 0.25,
            "vehicles": [{"vehicle_dir": "G42_Maus", "display_name": "Maus", "nation_tag": "germany", "tier": 10}],
        });
        sync_snapshot_into_accounts(&root, Some(&older_snap), "ok", &cfg);
        let st2 = load_accounts_state(&root);
        let vehs = st2["accounts"]["eu:333"]["vehicles"].as_object().unwrap();
        assert!(vehs.contains_key("R45_IS-7"));
        assert!(!vehs.contains_key("G42_Maus"));

        // Rapid job/notification insertion beyond cap must keep distinct IDs.
        let mut job_ids = BTreeSet::new();
        for i in 0..55 {
            let mut m = Map::new();
            m.insert("status".into(), json!("done"));
            m.insert("labels".into(), json!([format!("T{i}")]));
            let rec = record_automation_job(&root, m).unwrap();
            job_ids.insert(rec["id"].as_str().unwrap().to_string());
            push_notification(&root, "ok", "Title", &format!("Msg {i}"), true);
        }
        assert_eq!(job_ids.len(), 55);
        let auto_st = load_automation_state(&root);
        assert_eq!(auto_st["jobs"].as_array().unwrap().len(), 50);
        assert_eq!(auto_st["notifications"].as_array().unwrap().len(), 40);
        let _ = fs::remove_dir_all(&root);
    }
}
