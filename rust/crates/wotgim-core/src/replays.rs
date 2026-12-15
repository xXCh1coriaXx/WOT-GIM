//! Parallel `.wotreplay` header/JSON/battle-result parser with compact disk cache (<30 ms warm)
//! and direct detached `WorldOfTanks.exe` replay launcher.

use crate::config::strip_vehicle_prefix;
use crate::paths::{local_appdata_wotgim, normcase};
use crate::pkg_index::scan_vehicle_catalog;
use crate::win32::is_wot_running;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::collections::HashMap;
use std::fs::{self, File};
use std::io::Read;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::{Mutex, OnceLock};
use std::time::UNIX_EPOCH;

pub const WOTREPLAY_MAGIC: u32 = 0x1132_3212;
pub const WOTREPLAY_MAGIC_CURRENT: u32 = 0x1134_3212;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct BattleResult {
    pub outcome: String,
    pub damage: i64,
    pub kills: i64,
    pub mastery: i64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ReplayMetadata {
    pub path: String,
    pub filename: String,
    pub size: u64,
    pub map_name: String,
    pub map_display_name: String,
    pub vehicle: String,
    pub replay_version: String,
    pub date_time: String,
    pub battle_type: Value,
    pub result: Option<BattleResult>,
    pub valid: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub mtime: Option<f64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub vehicle_dir: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub vehicle_display_name: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub vehicle_nation: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub vehicle_tier: Option<Value>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub battle_type_name: Option<String>,
}

pub fn battle_type_name(bt: i64) -> &'static str {
    match bt {
        1 | 46 => "Random Battle",
        2 => "Training",
        4 | 14 | 15 | 31 => "Tournament",
        5 => "Clan Battle",
        7 => "Team Battle",
        9 | 26 | 33 | 106 => "Special Event",
        13 => "Global Map",
        20 => "Skirmish",
        21 => "Advance",
        22 => "Ranked",
        24 | 25 => "Grand Battle",
        27 | 28 => "Frontline",
        29 | 30 | 34 | 35 => "Steel Hunter",
        37 => "Recon Mission",
        38 => "Topography",
        39 | 40 | 41 => "Art of Strategy",
        42 => "Arcade Cabinet",
        43 | 47 | 48 | 49 => "Onslaught",
        100 | 104 => "Story Mode",
        101 | 102 | 103 => "Halloween",
        107 | 108 | 109 => "Last Stand",
        _ => "",
    }
}

pub fn replay_lab_dir() -> PathBuf {
    if let Ok(over) = std::env::var("WOT_GIM_REPLAY_LAB_DIR") {
        if !over.trim().is_empty() {
            return PathBuf::from(over.trim());
        }
    }
    local_appdata_wotgim().join("replay_lab")
}

fn read_json_block(fh: &mut File, remaining: &mut u64) -> Option<Value> {
    if *remaining < 4 {
        return None;
    }
    let mut len_buf = [0u8; 4];
    fh.read_exact(&mut len_buf).ok()?;
    *remaining -= 4;
    let json_len = u32::from_le_bytes(len_buf) as u64;
    if json_len == 0 || json_len > *remaining || json_len > 16 * 1024 * 1024 {
        return None;
    }
    let mut buf = vec![0u8; json_len as usize];
    fh.read_exact(&mut buf).ok()?;
    *remaining -= json_len;
    serde_json::from_slice(&buf).ok()
}

fn parse_battle_result(block: &Value) -> Option<BattleResult> {
    let first = block.as_array()?.first()?.as_object()?;
    let personal = first.get("personal")?.as_object()?;
    let winner = first.get("common")?.get("winnerTeam")?.as_i64()?;
    let mine: Vec<&serde_json::Map<String, Value>> = personal
        .iter()
        .filter(|(k, _)| k.as_str() != "avatar")
        .filter_map(|(_, v)| v.as_object())
        .collect();
    if mine.is_empty() {
        return None;
    }
    let my_team = mine[0].get("team")?.as_i64()?;
    let outcome = if winner == 0 {
        "draw"
    } else if winner == my_team {
        "win"
    } else {
        "loss"
    };
    let mut damage = 0i64;
    let mut kills = 0i64;
    let mut mastery = 0i64;
    for entry in &mine {
        damage += entry.get("damageDealt")?.as_i64()?;
        kills += entry.get("kills")?.as_i64()?;
        mastery = mastery.max(entry.get("markOfMastery")?.as_i64()?);
    }
    Some(BattleResult {
        outcome: outcome.to_string(),
        damage,
        kills,
        mastery,
    })
}

pub fn parse_wotreplay_metadata(path: &Path) -> ReplayMetadata {
    let filename = path
        .file_name()
        .and_then(|s| s.to_str())
        .unwrap_or("")
        .to_string();
    let size = fs::metadata(path)
        .ok()
        .filter(|m| m.is_file())
        .map(|m| m.len())
        .unwrap_or(0);
    parse_wotreplay_with_size(path, &filename, size)
}

fn parse_wotreplay_with_size(path: &Path, filename: &str, size: u64) -> ReplayMetadata {
    let mut result = ReplayMetadata {
        path: path.to_string_lossy().to_string(),
        filename: filename.to_string(),
        size,
        map_name: String::new(),
        map_display_name: String::new(),
        vehicle: String::new(),
        replay_version: String::new(),
        date_time: String::new(),
        battle_type: Value::Null,
        result: None,
        valid: false,
        mtime: None,
        vehicle_dir: None,
        vehicle_display_name: None,
        vehicle_nation: None,
        vehicle_tier: None,
        battle_type_name: None,
    };
    if size < 12 {
        return result;
    }
    let Ok(mut fh) = File::open(path) else {
        return result;
    };
    let mut hdr = [0u8; 8];
    if fh.read_exact(&mut hdr).is_err() {
        return result;
    }
    let magic = u32::from_le_bytes([hdr[0], hdr[1], hdr[2], hdr[3]]);
    let block_count = u32::from_le_bytes([hdr[4], hdr[5], hdr[6], hdr[7]]);
    if (magic != WOTREPLAY_MAGIC && magic != WOTREPLAY_MAGIC_CURRENT) || block_count < 1 {
        return result;
    }
    let mut remaining = size.saturating_sub(8);
    let Some(meta_val) = read_json_block(&mut fh, &mut remaining) else {
        return result;
    };
    let Some(meta) = meta_val.as_object() else {
        return result;
    };
    if block_count > 1 {
        if let Some(b2) = read_json_block(&mut fh, &mut remaining) {
            result.result = parse_battle_result(&b2);
        }
    }

    let get_str = |k: &str| -> String {
        meta.get(k)
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .to_string()
    };
    let map_name = get_str("mapName");
    let map_display = {
        let md = get_str("mapDisplayName");
        if md.is_empty() {
            map_name.clone()
        } else {
            md
        }
    };
    let vehicle = {
        let pv = get_str("playerVehicle");
        if pv.is_empty() {
            get_str("vehicle")
        } else {
            pv
        }
    };
    let replay_ver = ["clientVersionFromExe", "clientVersionFromXml", "version"]
        .iter()
        .find_map(|k| {
            let s = get_str(k);
            if s.is_empty() { None } else { Some(s) }
        })
        .unwrap_or_default();
    let date_time = get_str("dateTime");
    let battle_type = match meta.get("battleType") {
        Some(v @ Value::Number(_)) | Some(v @ Value::String(_)) => v.clone(),
        _ => Value::Null,
    };

    result.map_name = map_name;
    result.map_display_name = map_display;
    result.vehicle = vehicle;
    result.replay_version = replay_ver;
    result.date_time = date_time;
    result.battle_type = battle_type;
    result.valid = true;
    result
}

pub fn extract_vehicle_dir(raw_vehicle: &str) -> String {
    let text = raw_vehicle.trim();
    if text.is_empty() {
        return String::new();
    }
    if let Some(sep_idx) = text.find(['-', ':']) {
        let prefix = &text[..sep_idx];
        let rest = &text[sep_idx + 1..];
        if !prefix.is_empty() && !rest.is_empty() && prefix.bytes().all(|b| b.is_ascii_alphabetic())
        {
            return rest.to_string();
        }
    }
    text.to_string()
}

fn clean_vehicle_fallback(vdir: &str) -> String {
    let cleaned = strip_vehicle_prefix(vdir).replace('_', " ");
    let trimmed = cleaned.trim();
    if trimmed.is_empty() {
        vdir.to_string()
    } else {
        trimmed.to_string()
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
struct CachedReplayRow {
    size: u64,
    mtime_ns: u128,
    meta: ReplayMetadata,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
struct ReplayDiskCache {
    version: u32,
    entries: HashMap<String, CachedReplayRow>,
}

static REPLAY_MEM_CACHE: OnceLock<Mutex<HashMap<String, CachedReplayRow>>> = OnceLock::new();
static REPLAY_DISK_LOADED: OnceLock<Mutex<bool>> = OnceLock::new();

fn replay_cache_file() -> PathBuf {
    local_appdata_wotgim()
        .join("rust_index_cache")
        .join("replay_metadata_cache.json")
}

fn ensure_replay_cache_loaded() {
    let flag = REPLAY_DISK_LOADED.get_or_init(|| Mutex::new(false));
    let mut loaded = flag.lock().unwrap_or_else(|e| e.into_inner());
    if *loaded {
        return;
    }
    *loaded = true;
    let path = replay_cache_file();
    if let Ok(raw) = fs::read(&path) {
        if let Ok(parsed) = serde_json::from_slice::<ReplayDiskCache>(&raw) {
            if parsed.version == 1 {
                let mem = REPLAY_MEM_CACHE.get_or_init(|| Mutex::new(HashMap::new()));
                if let Ok(mut g) = mem.lock() {
                    *g = parsed.entries;
                }
            }
        }
    }
}

fn persist_replay_cache(entries: &HashMap<String, CachedReplayRow>) {
    let path = replay_cache_file();
    if let Some(parent) = path.parent() {
        let _ = fs::create_dir_all(parent);
    }
    let trimmed: HashMap<String, CachedReplayRow> = if entries.len() > 8192 {
        entries.iter().take(8192).map(|(k, v)| (k.clone(), v.clone())).collect()
    } else {
        entries.clone()
    };
    let payload = ReplayDiskCache {
        version: 1,
        entries: trimmed,
    };
    if let Ok(bytes) = serde_json::to_vec(&payload) {
        let tmp = path.with_extension(format!("json.{}.tmp", std::process::id()));
        if fs::write(&tmp, bytes).is_ok() {
            if fs::rename(&tmp, &path).is_err() {
                let _ = fs::copy(&tmp, &path);
                let _ = fs::remove_file(&tmp);
            }
        }
    }
}

pub struct ListedReplays {
    pub replays: Vec<ReplayMetadata>,
    pub total: usize,
}

/// Scan `<game_dir>/replays/*.wotreplay` newest-first, parsing misses in parallel across threads,
/// with disk-persisted metadata cache + pagination (`offset`, `limit`; `limit=0` means all).
pub fn list_and_enrich_replays(game_dir: &str, limit: usize, offset: usize) -> ListedReplays {
    if game_dir.is_empty() {
        return ListedReplays {
            replays: Vec::new(),
            total: 0,
        };
    }
    ensure_replay_cache_loaded();
    let replays_dir = Path::new(game_dir).join("replays");
    let Ok(rd) = fs::read_dir(&replays_dir) else {
        return ListedReplays {
            replays: Vec::new(),
            total: 0,
        };
    };

    struct Candidate {
        path: PathBuf,
        key: String,
        filename: String,
        size: u64,
        mtime_ns: u128,
        mtime_sec: f64,
    }

    let mut candidates = Vec::new();
    for entry in rd.flatten() {
        let fname = entry.file_name().to_string_lossy().to_string();
        if !fname.to_ascii_lowercase().ends_with(".wotreplay") {
            continue;
        }
        let Ok(meta) = entry.metadata() else {
            continue;
        };
        if !meta.is_file() {
            continue;
        }
        let dur = meta
            .modified()
            .ok()
            .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
            .unwrap_or_default();
        let path = entry.path();
        candidates.push(Candidate {
            key: normcase(&path.to_string_lossy()),
            path,
            filename: fname,
            size: meta.len(),
            mtime_ns: dur.as_nanos(),
            mtime_sec: dur.as_secs_f64(),
        });
    }

    candidates.sort_by(|a, b| b.mtime_ns.cmp(&a.mtime_ns));
    let total = candidates.len();
    let start = offset.min(total);
    let end = if limit > 0 {
        (start + limit).min(total)
    } else {
        total
    };
    let slice = &candidates[start..end];

    let mem = REPLAY_MEM_CACHE.get_or_init(|| Mutex::new(HashMap::new()));
    let mut results: Vec<Option<ReplayMetadata>> = vec![None; slice.len()];
    let mut misses: Vec<usize> = Vec::new();

    {
        let g = mem.lock().unwrap_or_else(|e| e.into_inner());
        for (i, cand) in slice.iter().enumerate() {
            if let Some(cached) = g.get(&cand.key) {
                if cached.size == cand.size && cached.mtime_ns == cand.mtime_ns {
                    let mut m = cached.meta.clone();
                    m.mtime = Some(cand.mtime_sec);
                    results[i] = Some(m);
                    continue;
                }
            }
            misses.push(i);
        }
    }

    if !misses.is_empty() {
        let threads = std::thread::available_parallelism()
            .map(|n| n.get().clamp(1, 8))
            .unwrap_or(4);
        let chunk_size = misses.len().div_ceil(threads).max(1);
        let parsed: Vec<(usize, ReplayMetadata)> = std::thread::scope(|s| {
            let mut handles = Vec::new();
            for chunk in misses.chunks(chunk_size) {
                handles.push(s.spawn(move || {
                    chunk
                        .iter()
                        .map(|&idx| {
                            let c = &slice[idx];
                            let mut m = parse_wotreplay_with_size(&c.path, &c.filename, c.size);
                            m.mtime = Some(c.mtime_sec);
                            (idx, m)
                        })
                        .collect::<Vec<_>>()
                }));
            }
            handles
                .into_iter()
                .flat_map(|h| h.join().unwrap_or_default())
                .collect()
        });

        let mut g = mem.lock().unwrap_or_else(|e| e.into_inner());
        for (idx, meta) in parsed {
            let c = &slice[idx];
            g.insert(
                c.key.clone(),
                CachedReplayRow {
                    size: c.size,
                    mtime_ns: c.mtime_ns,
                    meta: meta.clone(),
                },
            );
            results[idx] = Some(meta);
        }
        persist_replay_cache(&g);
    }

    // Enrich with vehicle catalog
    let catalog = scan_vehicle_catalog(game_dir, false);
    let mut by_dir = HashMap::with_capacity(catalog.len());
    for item in catalog {
        by_dir
            .entry(item.vehicle_dir.to_ascii_lowercase())
            .or_insert(item);
    }

    let mut enriched = Vec::with_capacity(slice.len());
    for item_opt in results {
        let Some(mut item) = item_opt else {
            continue;
        };
        let vdir = extract_vehicle_dir(&item.vehicle);
        let cat = if vdir.is_empty() {
            None
        } else {
            by_dir.get(&vdir.to_ascii_lowercase())
        };
        if let Some(c) = cat {
            item.vehicle_display_name = Some(if c.display_name.is_empty() {
                clean_vehicle_fallback(&vdir)
            } else {
                c.display_name.clone()
            });
            item.vehicle_nation = Some(c.nation.clone());
            item.vehicle_tier = Some(Value::from(c.tier));
        } else {
            item.vehicle_display_name = Some(if vdir.is_empty() {
                String::new()
            } else {
                clean_vehicle_fallback(&vdir)
            });
            item.vehicle_nation = Some(String::new());
            item.vehicle_tier = Some(Value::Null);
        }
        item.vehicle_dir = Some(vdir);
        let bt_int = match &item.battle_type {
            Value::Number(n) => n.as_i64(),
            Value::String(s) => s.trim().parse::<i64>().ok(),
            _ => None,
        };
        item.battle_type_name = Some(
            bt_int
                .map(|b| battle_type_name(b).to_string())
                .unwrap_or_default(),
        );
        enriched.push(item);
    }

    ListedReplays {
        replays: enriched,
        total,
    }
}

/// Launch `WorldOfTanks.exe` detached with the chosen `.wotreplay` file.
pub fn launch_replay(game_dir: &str, replay_path: &str) -> Result<Value, (u16, String)> {
    if is_wot_running() {
        return Err((
            409,
            "Close World of Tanks before launching a replay".to_string(),
        ));
    }
    let root = Path::new(game_dir);
    let mut wot_exe = root.join("win64").join("WorldOfTanks.exe");
    if !wot_exe.is_file() {
        wot_exe = root.join("WorldOfTanks.exe");
    }
    if !wot_exe.is_file() {
        return Err((
            400,
            format!("WorldOfTanks.exe not found under {game_dir}"),
        ));
    }
    let replay = Path::new(replay_path);
    let is_rep = replay
        .extension()
        .and_then(|s| s.to_str())
        .map(|s| s.eq_ignore_ascii_case("wotreplay"))
        .unwrap_or(false);
    if !is_rep {
        return Err((
            400,
            format!("Replay file must have .wotreplay extension: {replay_path}"),
        ));
    }
    if !replay.is_file() {
        return Err((400, format!("Replay file not found: {replay_path}")));
    }

    let mut cmd = Command::new(&wot_exe);
    cmd.arg(replay)
        .current_dir(root)
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null());

    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        const DETACHED_PROCESS: u32 = 0x0000_0008;
        const CREATE_NEW_PROCESS_GROUP: u32 = 0x0000_0200;
        cmd.creation_flags(DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP);
    }

    let child = cmd.spawn().map_err(|e| (500, e.to_string()))?;
    Ok(json!({
        "ok": true,
        "pid": child.id(),
        "exe": wot_exe.to_string_lossy(),
        "replay_path": replay.to_string_lossy(),
    }))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_synthetic_wotreplay_with_battle_result() {
        let dir = std::env::temp_dir().join(format!("wotgim_rep_test_{}", std::process::id()));
        let _ = fs::create_dir_all(&dir);
        let fpath = dir.join("sample.wotreplay");
        let b1 = br#"{"mapName":"01_karelia","mapDisplayName":"Karelia","playerVehicle":"germany-G73_E50_Ausf_M","clientVersionFromExe":"2.4.2.0","dateTime":"15.12.2026 20:00:00","battleType":1}"#;
        let b2 = br#"[{"common":{"winnerTeam":1},"personal":{"12345":{"team":1,"damageDealt":4200,"kills":4,"markOfMastery":4},"avatar":{}}}]"#;
        let mut raw = Vec::new();
        raw.extend_from_slice(&WOTREPLAY_MAGIC_CURRENT.to_le_bytes());
        raw.extend_from_slice(&2u32.to_le_bytes());
        raw.extend_from_slice(&(b1.len() as u32).to_le_bytes());
        raw.extend_from_slice(b1);
        raw.extend_from_slice(&(b2.len() as u32).to_le_bytes());
        raw.extend_from_slice(b2);
        fs::write(&fpath, &raw).unwrap();

        let meta = parse_wotreplay_metadata(&fpath);
        assert!(meta.valid);
        assert_eq!(meta.map_name, "01_karelia");
        assert_eq!(extract_vehicle_dir(&meta.vehicle), "G73_E50_Ausf_M");
        let res = meta.result.unwrap();
        assert_eq!(res.outcome, "win");
        assert_eq!(res.damage, 4200);
        assert_eq!(res.kills, 4);
        assert_eq!(res.mastery, 4);

        let _ = fs::remove_dir_all(&dir);
    }
}
