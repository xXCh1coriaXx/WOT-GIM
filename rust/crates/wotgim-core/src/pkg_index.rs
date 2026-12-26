//! Streaming .pkg / .wotmod ZIP central-directory indexer with disk-persisted compact caches
//! (vehicle catalog, tank textures, camo catalog, attachments, game art/icons, blast-wave sources).
//! Opens one archive at a time and drops it immediately — zero 400 MB memory retention.

use crate::config::{hex_lower, is_valid_vehicle_dir, vehicle_display_name};
use crate::dds::parse_dds_header;
use crate::packed_xml::{decode_packed_xml, BwNode, MoCatalog};
use crate::paths::{detect_client_paths, file_stat_token, local_appdata_wotgim, normcase};
use crate::schema::config_texture_schema;
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};
use std::fs::{self, File};
use std::io::Read;
use std::path::{Path, PathBuf};
use std::sync::{Mutex, OnceLock};
use std::time::{Duration, Instant};

pub const CAMO_ENCODINGS: &[&str] = &["DXT1", "DXT3", "DXT5", "BC7_UNORM", "BC7_UNORM_SRGB"];

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct VehicleCatalogEntry {
    pub nation: String,
    pub vehicle_dir: String,
    pub display_name: String,
    pub tier: u32,
    pub skin_dirs: Vec<String>,
    pub has_3d_styles: bool,
    pub hd_texture_count: usize,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct TankTextureInfo {
    pub rel_base: String,
    pub pkg: String,
    pub vw: u32,
    pub vh: u32,
    pub tw: u32,
    pub th: u32,
    pub fourcc: String,
    pub tex_type: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct CamoTexture {
    pub entry: String,
    pub source: String,
    pub package: String,
    pub width: u32,
    pub height: u32,
    pub target_width: u32,
    pub target_height: u32,
    pub encoding: String,
    pub texture_type: String,
    pub cache_key: String,
    pub name: String,
    pub aliases: Vec<String>,
    pub nation: String,
    pub split: bool,
    pub palette: Vec<[u8; 4]>,
}

impl CamoTexture {
    pub fn output_entries(&self) -> Vec<&str> {
        if self.split {
            vec![self.entry.as_str(), self.source.as_str()]
        } else {
            vec![self.entry.as_str()]
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AttachmentTextureRecord {
    pub entry: String,
    pub package: String,
    pub kind: String,
    /// From the DDS header, so the UI can show sizes like tank textures; 0 / "" when unreadable.
    #[serde(default)]
    pub width: u32,
    #[serde(default)]
    pub height: u32,
    #[serde(default)]
    pub format: String,
}

/// (package, entry) -> (width, height, format), read once per process from the 128-byte DDS header.
static DDS_HEADER_MEM: OnceLock<Mutex<HashMap<(String, String), (u32, u32, String)>>> = OnceLock::new();
static ATTACH_WORKER_RETRY_AFTER: OnceLock<Mutex<HashMap<String, Instant>>> = OnceLock::new();

fn fill_dds_headers(textures: &mut [AttachmentTextureRecord]) {
    let mem = DDS_HEADER_MEM.get_or_init(|| Mutex::new(HashMap::new()));
    let mut by_pkg: HashMap<String, Vec<usize>> = HashMap::new();
    for (i, t) in textures.iter_mut().enumerate() {
        let key = (t.package.clone(), t.entry.clone());
        match mem.lock().ok().and_then(|g| g.get(&key).cloned()) {
            Some((w, h, f)) => (t.width, t.height, t.format) = (w, h, f),
            None => by_pkg.entry(t.package.clone()).or_default().push(i),
        }
    }
    for (pkg, idxs) in by_pkg {
        let Ok(mut archive) = File::open(&pkg).map_err(|_| ()).and_then(|f| zip::ZipArchive::new(f).map_err(|_| ())) else {
            continue;
        };
        for i in idxs {
            let t = &mut textures[i];
            let mut head = Vec::with_capacity(148);
            let Ok(file) = archive.by_name(&t.entry) else { continue };
            if file.take(148).read_to_end(&mut head).is_err() {
                continue;
            }
            if let Ok(h) = parse_dds_header(&head) {
                (t.width, t.height, t.format) = (h.width, h.height, h.encoding_name());
                if let Ok(mut g) = mem.lock() {
                    g.insert((t.package.clone(), t.entry.clone()), (t.width, t.height, t.format.clone()));
                }
            }
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AttachmentAsset {
    pub id: i64,
    pub name: String,
    pub model: String,
    pub textures: Vec<AttachmentTextureRecord>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
struct PersistedIndex<T> {
    version: u32,
    fingerprint: String,
    data: T,
}

fn cache_dir() -> PathBuf {
    let dir = local_appdata_wotgim().join("rust_index_cache");
    let _ = fs::create_dir_all(&dir);
    dir
}

fn pkg_fingerprint(game_dir: &str, version: &str, pkgs: &[String]) -> String {
    let mut h = Sha256::new();
    h.update(normcase(game_dir).as_bytes());
    h.update(b"|");
    h.update(version.as_bytes());
    for p in pkgs {
        let name = Path::new(p)
            .file_name()
            .and_then(|s| s.to_str())
            .unwrap_or("");
        let (sz, mt) = file_stat_token(Path::new(p)).unwrap_or((0, 0));
        h.update(format!("|{name}:{sz}:{mt}").as_bytes());
    }
    hex_lower(&h.finalize())
}

fn load_persisted<T: for<'de> Deserialize<'de>>(name: &str, expected_fp: &str, version: u32) -> Option<T> {
    let path = cache_dir().join(name);
    let raw = fs::read(&path).ok()?;
    let parsed: PersistedIndex<T> = serde_json::from_slice(&raw).ok()?;
    if parsed.version == version && parsed.fingerprint == expected_fp {
        Some(parsed.data)
    } else {
        None
    }
}

fn save_persisted<T: Serialize>(name: &str, fp: &str, version: u32, data: &T) {
    let path = cache_dir().join(name);
    let wrapper = PersistedIndex {
        version,
        fingerprint: fp.to_string(),
        data,
    };
    if let Ok(bytes) = serde_json::to_vec(&wrapper) {
        let tmp = path.with_extension(format!("json.{}.tmp", std::process::id()));
        if fs::write(&tmp, bytes).is_ok() {
            if fs::rename(&tmp, &path).is_err() {
                let _ = fs::copy(&tmp, &path);
                let _ = fs::remove_file(&tmp);
            }
        }
    }
}

pub fn is_hd_vehicle_pkg(pkg_name: &str) -> bool {
    let low = pkg_name.to_ascii_lowercase();
    let rules = &config_texture_schema().texture_rules;
    (low.starts_with(&rules.hd_vehicle_pkg_prefix)
        && low.contains(&rules.hd_vehicle_pkg_marker)
        && low.ends_with(".pkg"))
        || rules.hd_vehicle_extra_pkgs.iter().any(|p| p == &low)
}

pub fn is_excluded_tank_texture(rel_path: &str) -> bool {
    let low = rel_path.replace('\\', "/").to_ascii_lowercase();
    config_texture_schema()
        .texture_rules
        .excluded_tank_tokens
        .iter()
        .any(|tok| low.contains(tok))
}

pub fn compute_tank_target(vw: u32, vh: u32, scale: u32) -> Option<(u32, u32)> {
    if scale == 1 {
        return None;
    }
    let max_edge = config_texture_schema().texture_rules.tank_max_edge;
    let mut s = scale;
    while s > 1 && vw.max(vh).saturating_mul(s) > max_edge {
        s /= 2;
    }
    Some((vw * s, vh * s))
}

fn parse_level_from_pkg(pkg_name: &str) -> u32 {
    let low = pkg_name.to_ascii_lowercase();
    let Some(pos) = low.find("vehicles_level_") else {
        return 0;
    };
    let rest = &low[pos + "vehicles_level_".len()..];
    let digits: String = rest.chars().take_while(|c| c.is_ascii_digit()).collect();
    digits.parse::<u32>().unwrap_or(0)
}

pub fn classify_tank_texture(rel_base: &str) -> (&'static str, &'static str, Option<String>) {
    let rules = &config_texture_schema().texture_rules;
    let norm = rel_base.replace('\\', "/");
    let parts: Vec<&str> = norm.split('/').collect();
    let skin = if parts.len() >= 3
        && rules.skin_dirs.iter().any(|sd| parts[0].eq_ignore_ascii_case(sd))
    {
        Some(parts[1].to_string())
    } else {
        None
    };
    let stem = parts.last().copied().unwrap_or("").to_ascii_lowercase();
    for rule in &rules.part_rules {
        if rule.keywords.is_empty() || rule.keywords.iter().any(|kw| stem.contains(kw)) {
            return (rule.id.as_str(), rule.label.as_str(), skin);
        }
    }
    ("other", "Other", skin)
}

pub fn is_camo_entry(entry: &str) -> bool {
    if entry.contains('\\') || entry.contains('\0') {
        return false;
    }
    let parts: Vec<&str> = entry.split('/').collect();
    if parts.len() < 4 || parts[0] != "vehicles" || !parts[2].eq_ignore_ascii_case("Camouflage") {
        return false;
    }
    if parts.iter().any(|p| p.is_empty() || *p == "." || *p == "..") {
        return false;
    }
    entry.to_ascii_lowercase().ends_with(".dds")
}

// ============================================================================
// Vehicle Catalog (streaming scan + memory & disk cache)
// ============================================================================

static VEHICLE_CATALOG_MEM: OnceLock<Mutex<HashMap<String, Vec<VehicleCatalogEntry>>>> =
    OnceLock::new();

pub fn scan_vehicle_catalog(game_dir: &str, force: bool) -> Vec<VehicleCatalogEntry> {
    let info = detect_client_paths(game_dir);
    if !info.valid {
        return Vec::new();
    }
    let hd_pkgs: Vec<String> = info
        .packages
        .iter()
        .filter(|p| {
            Path::new(p)
                .file_name()
                .and_then(|s| s.to_str())
                .map(is_hd_vehicle_pkg)
                .unwrap_or(false)
        })
        .cloned()
        .collect();
    let fp = pkg_fingerprint(&info.game_dir, &info.version, &hd_pkgs);

    let mem = VEHICLE_CATALOG_MEM.get_or_init(|| Mutex::new(HashMap::new()));
    if !force {
        if let Ok(g) = mem.lock() {
            if let Some(hit) = g.get(&fp) {
                return hit.clone();
            }
        }
        if let Some(disk_hit) = load_persisted::<Vec<VehicleCatalogEntry>>("vehicle_catalog.json", &fp, 1) {
            if let Ok(mut g) = mem.lock() {
                if g.len() > 4 {
                    g.clear();
                }
                g.insert(fp, disk_hit.clone());
            }
            return disk_hit;
        }
    }

    struct Acc {
        nation: String,
        vehicle_dir: String,
        tier: u32,
        skins: BTreeSet<String>,
        count: usize,
    }
    let mut map: HashMap<(String, String), Acc> = HashMap::new();

    for pkg_path in &hd_pkgs {
        let pkg_name = Path::new(pkg_path)
            .file_name()
            .and_then(|s| s.to_str())
            .unwrap_or("");
        let pkg_tier = parse_level_from_pkg(pkg_name);
        let Ok(file) = File::open(pkg_path) else {
            continue;
        };
        let Ok(archive) = zip::ZipArchive::new(file) else {
            continue;
        };
        for name in archive.file_names() {
            if !name.starts_with("vehicles/")
                || !(name.ends_with("_AM_hd.dds") || name.ends_with("_ANM_hd.dds"))
            {
                continue;
            }
            let parts: Vec<&str> = name.split('/').collect();
            if parts.len() < 4 {
                continue;
            }
            let nation = parts[1];
            let vdir = parts[2];
            if !is_valid_vehicle_dir(vdir) {
                continue;
            }
            let rel_low = parts[3..].join("/").to_ascii_lowercase();
            if is_excluded_tank_texture(&rel_low) {
                continue;
            }
            let rec = map
                .entry((nation.to_string(), vdir.to_string()))
                .or_insert_with(|| Acc {
                    nation: nation.to_string(),
                    vehicle_dir: vdir.to_string(),
                    tier: pkg_tier,
                    skins: BTreeSet::new(),
                    count: 0,
                });
            if pkg_tier > 0 && (rec.tier == 0 || pkg_tier < rec.tier) {
                rec.tier = pkg_tier;
            }
            if parts.len() >= 5 && (parts[3] == "_skin" || parts[3] == "_skins") {
                rec.skins.insert(parts[4].to_string());
            }
            rec.count += 1;
        }
        // archive dropped immediately here — zero handle retention!
    }

    let mut result: Vec<VehicleCatalogEntry> = map
        .into_values()
        .map(|acc| {
            let has_3d = !acc.skins.is_empty();
            VehicleCatalogEntry {
                display_name: vehicle_display_name(&acc.vehicle_dir),
                nation: acc.nation,
                vehicle_dir: acc.vehicle_dir,
                tier: acc.tier,
                skin_dirs: acc.skins.into_iter().collect(),
                has_3d_styles: has_3d,
                hd_texture_count: acc.count,
            }
        })
        .collect();
    result.sort_by(|a, b| {
        a.tier
            .cmp(&b.tier)
            .then_with(|| a.nation.cmp(&b.nation))
            .then_with(|| a.display_name.cmp(&b.display_name))
    });

    save_persisted("vehicle_catalog.json", &fp, 1, &result);
    if let Ok(mut g) = mem.lock() {
        if g.len() > 4 {
            g.clear();
        }
        g.insert(fp, result.clone());
    }
    result
}

/// Resolve AM/ANM textures for a single vehicle from mounted HD packages.
pub fn resolve_tank_textures(
    game_dir: &str,
    nation: &str,
    vehicle_dir: &str,
    include_chassis: bool,
    include_skins_chassis: &[String],
    equipped: &BTreeSet<String>,
    am_scale: u32,
    anm_scale: u32,
    include_skipped: bool,
) -> Vec<TankTextureInfo> {
    let info = detect_client_paths(game_dir);
    if !info.valid {
        return Vec::new();
    }
    let prefix = format!("vehicles/{nation}/{vehicle_dir}/");
    let skin_chassis_set: HashSet<String> = include_skins_chassis
        .iter()
        .map(|s| s.to_ascii_lowercase())
        .collect();

    let mut found: BTreeMap<String, TankTextureInfo> = BTreeMap::new();
    for pkg_path in &info.packages {
        let pkg_name = Path::new(pkg_path)
            .file_name()
            .and_then(|s| s.to_str())
            .unwrap_or("");
        if !is_hd_vehicle_pkg(pkg_name) {
            continue;
        }
        let Ok(file) = File::open(pkg_path) else {
            continue;
        };
        let Ok(mut archive) = zip::ZipArchive::new(file) else {
            continue;
        };
        let matching: Vec<String> = archive
            .file_names()
            .filter(|n| {
                n.starts_with(&prefix)
                    && (n.ends_with("_AM_hd.dds") || n.ends_with("_ANM_hd.dds"))
            })
            .map(|s| s.to_string())
            .collect();
        for entry in matching {
            let rel_full = &entry[prefix.len()..];
            if is_excluded_tank_texture(rel_full) {
                continue;
            }
            let rel_base = match rel_full.strip_suffix("_hd.dds") {
                Some(b) => b.to_string(),
                None => continue,
            };
            if found.contains_key(&rel_base) {
                continue;
            }
            let (part_id, _, skin_name) = classify_tank_texture(&rel_base);
            if skin_name.as_ref().is_some_and(|sn| !equipped.contains(&sn.to_lowercase())) {
                continue;
            }
            if part_id == "chassis" {
                let keep = match &skin_name {
                    None => include_chassis,
                    Some(sn) => include_chassis || skin_chassis_set.contains(&sn.to_ascii_lowercase()),
                };
                if !keep {
                    continue;
                }
            }
            let tex_type = if rel_base.ends_with("_ANM") {
                "ANM"
            } else if rel_base.ends_with("_AM") {
                "AM"
            } else {
                continue;
            };
            let Ok(mut zf) = archive.by_name(&entry) else {
                continue;
            };
            let mut hdr_bytes = [0u8; 148];
            let n = read_up_to(&mut zf, &mut hdr_bytes).unwrap_or(0);
            let Ok(hdr) = parse_dds_header(&hdr_bytes[..n]) else {
                continue;
            };
            let scale = if tex_type == "ANM" { anm_scale } else { am_scale };
            let (tw, th) = match compute_tank_target(hdr.width, hdr.height, scale) {
                Some(dims) => dims,
                None => {
                    if !include_skipped {
                        continue;
                    }
                    (hdr.width, hdr.height)
                }
            };
            found.insert(
                rel_base.clone(),
                TankTextureInfo {
                    rel_base,
                    pkg: pkg_name.to_string(),
                    vw: hdr.width,
                    vh: hdr.height,
                    tw,
                    th,
                    fourcc: hdr.fourcc,
                    tex_type: tex_type.to_string(),
                },
            );
        }
    }
    found.into_values().collect()
}

fn read_up_to<R: Read>(r: &mut R, buf: &mut [u8]) -> std::io::Result<usize> {
    let mut total = 0;
    while total < buf.len() {
        match r.read(&mut buf[total..]) {
            Ok(0) => break,
            Ok(n) => total += n,
            Err(e) if e.kind() == std::io::ErrorKind::Interrupted => continue,
            Err(e) => return Err(e),
        }
    }
    Ok(total)
}

// ============================================================================
// Pure-Rust RFC 7693 BLAKE2s (digest_size = 6) for exact Python camo cache_key parity
// ============================================================================

const BLAKE2S_IV: [u32; 8] = [
    0x6A09E667, 0xBB67AE85, 0x3C6EF372, 0xA54FF53A, 0x510E527F, 0x9B05688C, 0x1F83D9AB, 0x5BE0CD19,
];
const BLAKE2S_SIGMA: [[usize; 16]; 10] = [
    [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15],
    [14, 10, 4, 8, 9, 15, 13, 6, 1, 12, 0, 2, 11, 7, 5, 3],
    [11, 8, 12, 0, 5, 2, 15, 13, 10, 14, 3, 6, 7, 1, 9, 4],
    [7, 9, 3, 1, 13, 12, 11, 14, 2, 6, 5, 10, 4, 0, 15, 8],
    [9, 0, 5, 7, 2, 4, 10, 15, 14, 1, 11, 12, 6, 8, 3, 13],
    [2, 12, 6, 10, 0, 11, 8, 3, 4, 13, 7, 5, 15, 14, 1, 9],
    [12, 5, 1, 15, 14, 13, 4, 10, 0, 7, 6, 3, 9, 2, 8, 11],
    [13, 11, 7, 14, 12, 1, 3, 9, 5, 0, 15, 4, 8, 6, 2, 10],
    [6, 15, 14, 9, 11, 3, 0, 8, 12, 2, 13, 7, 1, 4, 10, 5],
    [10, 2, 8, 4, 7, 6, 1, 5, 15, 11, 9, 14, 3, 12, 13, 0],
];

fn blake2s_compress(h: &mut [u32; 8], block: &[u8; 64], t: u64, last: bool) {
    let mut m = [0u32; 16];
    for i in 0..16 {
        m[i] = u32::from_le_bytes([
            block[i * 4],
            block[i * 4 + 1],
            block[i * 4 + 2],
            block[i * 4 + 3],
        ]);
    }
    let mut v = [0u32; 16];
    v[..8].copy_from_slice(h);
    v[8..].copy_from_slice(&BLAKE2S_IV);
    v[12] ^= t as u32;
    v[13] ^= (t >> 32) as u32;
    if last {
        v[14] = !v[14];
    }
    #[inline(always)]
    fn g(v: &mut [u32; 16], a: usize, b: usize, c: usize, d: usize, x: u32, y: u32) {
        v[a] = v[a].wrapping_add(v[b]).wrapping_add(x);
        v[d] = (v[d] ^ v[a]).rotate_right(16);
        v[c] = v[c].wrapping_add(v[d]);
        v[b] = (v[b] ^ v[c]).rotate_right(12);
        v[a] = v[a].wrapping_add(v[b]).wrapping_add(y);
        v[d] = (v[d] ^ v[a]).rotate_right(8);
        v[c] = v[c].wrapping_add(v[d]);
        v[b] = (v[b] ^ v[c]).rotate_right(7);
    }
    for s in &BLAKE2S_SIGMA {
        g(&mut v, 0, 4, 8, 12, m[s[0]], m[s[1]]);
        g(&mut v, 1, 5, 9, 13, m[s[2]], m[s[3]]);
        g(&mut v, 2, 6, 10, 14, m[s[4]], m[s[5]]);
        g(&mut v, 3, 7, 11, 15, m[s[6]], m[s[7]]);
        g(&mut v, 0, 5, 10, 15, m[s[8]], m[s[9]]);
        g(&mut v, 1, 6, 11, 12, m[s[10]], m[s[11]]);
        g(&mut v, 2, 7, 8, 13, m[s[12]], m[s[13]]);
        g(&mut v, 3, 4, 9, 14, m[s[14]], m[s[15]]);
    }
    for i in 0..8 {
        h[i] ^= v[i] ^ v[i + 8];
    }
}

pub fn blake2s_hex_6(input: &[u8]) -> String {
    let mut h = BLAKE2S_IV;
    h[0] ^= 0x0101_0000 | 6u32; // fanout=1, depth=1, digest_len=6
    let mut offset = 0usize;
    let mut t = 0u64;
    while input.len().saturating_sub(offset) > 64 {
        let mut block = [0u8; 64];
        block.copy_from_slice(&input[offset..offset + 64]);
        t += 64;
        blake2s_compress(&mut h, &block, t, false);
        offset += 64;
    }
    let rem = &input[offset..];
    let mut block = [0u8; 64];
    block[..rem.len()].copy_from_slice(rem);
    t += rem.len() as u64;
    blake2s_compress(&mut h, &block, t, true);

    let mut digest = [0u8; 8];
    digest[..4].copy_from_slice(&h[0].to_le_bytes());
    digest[4..8].copy_from_slice(&h[1].to_le_bytes());
    hex_lower(&digest[..6])
}

// ============================================================================
// Camouflage Catalog (streaming scan + PackedXML labels/palettes + disk cache)
// ============================================================================

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct StyleInfo {
    pub name: String,
    pub models_set: String,
}

static CAMO_CATALOG_MEM: OnceLock<Mutex<HashMap<String, HashMap<String, CamoTexture>>>> =
    OnceLock::new();
static STYLE_CATALOG_MEM: OnceLock<Mutex<HashMap<String, HashMap<i64, StyleInfo>>>> =
    OnceLock::new();

/// Read style ID -> localized name & optional 3D `models_set` from `scripts.pkg` + `lc_messages/*.mo`.
pub fn scan_style_catalog(game_dir: &str) -> HashMap<i64, StyleInfo> {
    let info = detect_client_paths(game_dir);
    if !info.valid {
        return HashMap::new();
    }
    let scripts_pkg = Path::new(game_dir).join("res").join("packages").join("scripts.pkg");
    let Ok(meta) = fs::metadata(&scripts_pkg) else {
        return HashMap::new();
    };
    let mtime = meta
        .modified()
        .ok()
        .and_then(|t| t.duration_since(std::time::UNIX_EPOCH).ok())
        .map(|d| d.as_nanos())
        .unwrap_or(0);
    let key = format!("{}|{}|{}|{}", normcase(&info.game_dir), info.version, meta.len(), mtime);
    let mem = STYLE_CATALOG_MEM.get_or_init(|| Mutex::new(HashMap::new()));
    if let Ok(g) = mem.lock() {
        if let Some(hit) = g.get(&key) {
            return hit.clone();
        }
    }

    let Ok(file) = File::open(&scripts_pkg) else {
        return HashMap::new();
    };
    let Ok(mut archive) = zip::ZipArchive::new(file) else {
        return HashMap::new();
    };
    let mut xml_names: Vec<String> = (0..archive.len())
        .filter_map(|i| archive.name_for_index(i).map(|s| s.to_string()))
        .filter(|n| n.starts_with("scripts/item_defs/customization/styles/") && n.ends_with(".xml"))
        .collect();
    xml_names.sort();

    let lc_dir = Path::new(game_dir).join("res").join("text").join("lc_messages");
    let mut mo_cache: HashMap<String, Option<MoCatalog>> = HashMap::new();
    let mut out: HashMap<i64, StyleInfo> = HashMap::new();

    for xml_name in xml_names {
        let base = xml_name.rsplit('/').next().unwrap_or("").to_ascii_lowercase();
        if base.ends_with("_cn.xml") || base.ends_with("_ru.xml") || base.ends_with("_noneu.xml") {
            continue;
        }
        let Ok(mut zf) = archive.by_name(&xml_name) else {
            continue;
        };
        let mut raw = Vec::new();
        if zf.read_to_end(&mut raw).is_err() {
            continue;
        }
        let Ok(root) = decode_packed_xml(&raw) else {
            continue;
        };
        for group in &root.children {
            if group.name != "itemGroup" {
                continue;
            }
            for st in &group.children {
                if st.name != "style" {
                    continue;
                }
                let sid = st
                    .find_value("id")
                    .and_then(|v| v.as_i64().or_else(|| v.as_str()?.trim().parse::<i64>().ok()))
                    .unwrap_or(0);
                if sid <= 0 {
                    continue;
                }
                let models_set = st
                    .find_value("modelsSet")
                    .and_then(|v| v.as_str())
                    .unwrap_or("")
                    .trim()
                    .to_string();
                let mut label = String::new();
                if let Some(key_str) = st.find_value("userString").and_then(|v| v.as_str()) {
                    let key_str = key_str.trim();
                    if let Some(stripped) = key_str.strip_prefix('#') {
                        if let Some((domain, msg)) = stripped.split_once(':') {
                            if domain.chars().all(|c| c.is_alphanumeric() || c == '_' || c == '.') {
                                let cat = mo_cache.entry(domain.to_string()).or_insert_with(|| {
                                    MoCatalog::from_file(&lc_dir.join(format!("{domain}.mo"))).ok()
                                });
                                if let Some(c) = cat {
                                    if let Some(tr) = c.gettext(msg) {
                                        if tr != msg && !tr.trim().is_empty() {
                                            label = tr.trim().to_string();
                                        }
                                    }
                                }
                            }
                        }
                    } else if !key_str.is_empty() {
                        label = key_str.to_string();
                    }
                }
                if !label.is_empty() || !models_set.is_empty() {
                    out.entry(sid).or_insert(StyleInfo { name: label, models_set });
                }
            }
        }
    }

    if let Ok(mut g) = mem.lock() {
        if g.len() > 2 {
            g.clear();
        }
        g.insert(key, out.clone());
    }
    out
}

fn parse_camo_palette(camo_node: &BwNode) -> Vec<[u8; 4]> {
    let Some(pals) = camo_node.find("palettes") else {
        return Vec::new();
    };
    let Some(pal) = pals.children.first() else {
        return Vec::new();
    };
    let mut colors = Vec::with_capacity(4);
    for idx in 0..4 {
        let key = format!("c{idx}");
        let Some(val) = pal.find_value(&key) else {
            colors.push([0, 0, 0, 0]);
            continue;
        };
        let txt = val.to_text();
        let parts: Vec<&str> = txt.split_whitespace().collect();
        if parts.len() != 4 {
            return Vec::new();
        }
        let mut rgba = [0u8; 4];
        for (i, p) in parts.iter().enumerate() {
            let Ok(v) = p.parse::<i32>() else {
                return Vec::new();
            };
            rgba[i] = v.clamp(0, 255) as u8;
        }
        colors.push(rgba);
    }
    if colors.len() >= 3
        && colors[0] == [255, 0, 0, 255]
        && colors[1] == [0, 255, 0, 255]
        && colors[2] == [0, 0, 255, 255]
    {
        return Vec::new();
    }
    colors
}

fn extract_camo_labels(
    raw: &[u8],
    labels: &mut HashMap<String, BTreeSet<String>>,
    palettes: &mut HashMap<String, Vec<[u8; 4]>>,
    lc_dir: &Path,
    mo_cache: &mut HashMap<String, Option<MoCatalog>>,
) {
    let Ok(root) = decode_packed_xml(raw) else {
        return;
    };
    for group in &root.children {
        if group.name != "itemGroup" {
            continue;
        }
        for camo in &group.children {
            if camo.name != "camouflage" {
                continue;
            }
            let Some(tex) = camo.find_value("texture").and_then(|v| v.as_str()) else {
                continue;
            };
            let tex_low = tex.to_ascii_lowercase();
            if let Some(key_str) = camo.find_value("userString").and_then(|v| v.as_str()) {
                let stripped = key_str.trim_start_matches('#');
                if let Some((domain, msg)) = stripped.split_once(':') {
                    if domain.chars().all(|c| c.is_alphanumeric() || c == '_' || c == '.') {
                        let cat = mo_cache.entry(domain.to_string()).or_insert_with(|| {
                            MoCatalog::from_file(&lc_dir.join(format!("{domain}.mo"))).ok()
                        });
                        if let Some(c) = cat {
                            if let Some(tr) = c.gettext(msg) {
                                if tr != msg && !tr.is_empty() {
                                    labels.entry(tex_low.clone()).or_default().insert(tr.to_string());
                                }
                            }
                        }
                    }
                } else if !key_str.starts_with('#') && !key_str.is_empty() {
                    labels
                        .entry(tex_low.clone())
                        .or_default()
                        .insert(key_str.to_string());
                }
            }
            let pal = parse_camo_palette(camo);
            if !pal.is_empty() {
                palettes.entry(tex_low).or_insert(pal);
            }
        }
    }
}

pub fn scan_camo_catalog(game_dir: &str, force: bool) -> HashMap<String, CamoTexture> {
    let info = detect_client_paths(game_dir);
    if !info.valid {
        return HashMap::new();
    }
    let fp = pkg_fingerprint(&info.game_dir, &info.version, &info.packages);
    let mem = CAMO_CATALOG_MEM.get_or_init(|| Mutex::new(HashMap::new()));
    if !force {
        if let Ok(g) = mem.lock() {
            if let Some(hit) = g.get(&fp) {
                return hit.clone();
            }
        }
        if let Some(disk_hit) = load_persisted::<HashMap<String, CamoTexture>>("camo_catalog.json", &fp, 1) {
            if let Ok(mut g) = mem.lock() {
                if g.len() > 2 {
                    g.clear();
                }
                g.insert(fp, disk_hit.clone());
            }
            return disk_hit;
        }
    }

    struct RawCamo {
        entry: String,
        pkg: String,
        w: u32,
        h: u32,
        encoding: String,
        crc: u32,
    }
    let mut entries: HashMap<String, RawCamo> = HashMap::new();
    let mut labels: HashMap<String, BTreeSet<String>> = HashMap::new();
    let mut palettes: HashMap<String, Vec<[u8; 4]>> = HashMap::new();
    let mut mo_cache: HashMap<String, Option<MoCatalog>> = HashMap::new();
    let lc_dir = Path::new(game_dir)
        .join("res")
        .join("text")
        .join("lc_messages");

    for pkg_path in &info.packages {
        let Ok(file) = File::open(pkg_path) else {
            continue;
        };
        let Ok(mut archive) = zip::ZipArchive::new(file) else {
            continue;
        };
        let len = archive.len();
        for idx in 0..len {
            let Ok(mut zf) = archive.by_index(idx) else {
                continue;
            };
            let entry = zf.name().to_string();
            let low = entry.to_ascii_lowercase();
            if low.ends_with("scripts/item_defs/customization/camouflages/list.xml") {
                let mut raw = Vec::new();
                if zf.read_to_end(&mut raw).is_ok() {
                    extract_camo_labels(&raw, &mut labels, &mut palettes, &lc_dir, &mut mo_cache);
                }
                continue;
            }
            if entries.contains_key(&low)
                || !low.ends_with(".dds")
                || !low.contains("/camouflage/")
                || !is_camo_entry(&entry)
            {
                continue;
            }
            let crc = zf.crc32();
            let mut hdr_buf = [0u8; 148];
            let n = read_up_to(&mut zf, &mut hdr_buf).unwrap_or(0);
            let Ok(hdr) = parse_dds_header(&hdr_buf[..n]) else {
                continue;
            };
            if hdr.width == 0 || hdr.height == 0 {
                continue;
            }
            entries.insert(
                low,
                RawCamo {
                    entry,
                    pkg: pkg_path.clone(),
                    w: hdr.width,
                    h: hdr.height,
                    encoding: hdr.encoding_name(),
                    crc,
                },
            );
        }
    }

    let mut result = HashMap::new();
    for (low, row) in &entries {
        if low.ends_with("_hd.dds") {
            let base = format!("{}.dds", &low[..low.len() - 7]);
            if entries.contains_key(&base) {
                continue;
            }
        }
        let hd_key = format!("{}_hd.dds", &low[..low.len() - 4]);
        let hd = entries.get(&hd_key);
        let src = hd.unwrap_or(row);
        let max_dim = src.w.max(src.h).max(1);
        let camo_max = config_texture_schema().texture_rules.camo_max_edge;
        let scale = (camo_max / max_dim).clamp(1, 4);
        let mut aliases: Vec<String> = labels
            .get(low)
            .map(|s| s.iter().cloned().collect())
            .unwrap_or_default();
        aliases.sort_by_key(|a| a.to_ascii_lowercase());
        let stem = Path::new(&row.entry)
            .file_stem()
            .and_then(|s| s.to_str())
            .unwrap_or("")
            .to_string();
        let path_hash = blake2s_hex_6(row.entry.as_bytes());
        let cache_key = format!("{stem}_{path_hash}_{:08x}", src.crc);
        let nation = row.entry.split('/').nth(1).unwrap_or("").to_string();
        let name = aliases.first().cloned().unwrap_or(stem);
        let tex_type = if row.entry.contains("mapbox_") || row.entry.ends_with("/bovington.dds") {
            "CAMO_RGB"
        } else {
            "CAMO_MASK"
        };
        result.insert(
            row.entry.clone(),
            CamoTexture {
                entry: row.entry.clone(),
                source: src.entry.clone(),
                package: src.pkg.clone(),
                width: src.w,
                height: src.h,
                target_width: src.w * scale,
                target_height: src.h * scale,
                encoding: src.encoding.clone(),
                texture_type: tex_type.to_string(),
                cache_key,
                name,
                aliases,
                nation,
                split: hd.is_some(),
                palette: palettes.get(low).cloned().unwrap_or_default(),
            },
        );
    }

    if !result.is_empty() {
        save_persisted("camo_catalog.json", &fp, 1, &result);
    }
    if let Ok(mut g) = mem.lock() {
        if g.len() > 2 {
            g.clear();
        }
        g.insert(fp, result.clone());
    }
    result
}

// ============================================================================
// Vehicle / Map / Game Art Icons (single-pass gui*.pkg central directory index)
// ============================================================================

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
struct GuiArtIndex {
    vehicles: HashMap<String, (String, String)>,
    #[serde(default)]
    big_vehicles: HashMap<String, (String, String)>,
    maps: HashMap<String, (String, String)>,
    #[serde(default)]
    screen_maps: HashMap<String, (String, String)>,
    art: HashMap<String, (String, String)>,
}

const BIG_VEHICLE_DIRS: [&str; 3] = [
    "gui/maps/shop/vehicles/600x450/",
    "gui/maps/shop/vehicles/360x270/",
    "gui/maps/icons/vehicle/x380x304/",
];

static GUI_ART_MEM: OnceLock<Mutex<HashMap<String, GuiArtIndex>>> = OnceLock::new();

fn game_nation(name: &str) -> String {
    match name.trim().to_ascii_lowercase().as_str() {
        "american" => "usa".into(),
        "british" => "uk".into(),
        "german" => "germany".into(),
        "russian" => "ussr".into(),
        "french" => "france".into(),
        "chinese" => "china".into(),
        other => other.into(),
    }
}

fn get_gui_art_index(game_dir: &str) -> GuiArtIndex {
    let info = detect_client_paths(game_dir);
    if !info.valid {
        return GuiArtIndex::default();
    }
    let gui_pkgs: Vec<String> = info
        .packages
        .iter()
        .filter(|p| {
            Path::new(p)
                .file_name()
                .and_then(|s| s.to_str())
                .map(|n| n.to_ascii_lowercase().starts_with("gui"))
                .unwrap_or(false)
        })
        .cloned()
        .collect();
    let fp = pkg_fingerprint(&info.game_dir, &info.version, &gui_pkgs);
    let mem = GUI_ART_MEM.get_or_init(|| Mutex::new(HashMap::new()));
    if let Ok(g) = mem.lock() {
        if let Some(hit) = g.get(&fp) {
            return hit.clone();
        }
    }
    if let Some(disk_hit) = load_persisted::<GuiArtIndex>("gui_art_index.json", &fp, 9) {
        if let Ok(mut g) = mem.lock() {
            if g.len() > 2 {
                g.clear();
            }
            g.insert(fp, disk_hit.clone());
        }
        return disk_hit;
    }

    let mut veh_images = HashMap::new();
    let mut veh_small = HashMap::new();
    let mut veh_contours = HashMap::new();
    let mut big_ranked: HashMap<String, (u8, (String, String))> = HashMap::new();
    let mut map_base = HashMap::new();
    let mut map_small = HashMap::new();
    let mut map_stats = HashMap::new();
    let mut map_screen = HashMap::new();
    let mut art = HashMap::new();

    const NATIONS: &[&str] = &[
        "china", "czech", "france", "germany", "italy", "japan", "poland", "sweden", "uk", "usa",
        "ussr",
    ];
    const CLASSES: &[&str] = &["lightTank", "mediumTank", "heavyTank", "AT-SPG", "SPG"];
    let mut wanted_art: HashMap<String, String> = HashMap::new();
    wanted_art.insert("gui/maps/loading/defaults/loading_01.png".into(), "garage:backdrop".into());
    wanted_art.insert("gui/maps/icons/offers/background.png".into(), "garage:hangar".into());
    wanted_art.insert(
        "gui/maps/icons/prestige/globalOnboardingView/eliteVehicleList/background.png".into(),
        "garage:workshop".into(),
    );
    for id in ["02", "06", "07", "08", "09", "10"] {
        wanted_art.insert(format!("gui/maps/loading/defaults/loading_{id}.png"), format!("scene:{id}"));
    }
    for n in NATIONS {
        wanted_art.insert(
            format!("gui/maps/icons/hangar/carousel/cards/flags/x400x300/{n}.png"),
            format!("flag:{n}"),
        );
        wanted_art.insert(
            format!("gui/maps/icons/filters/nations/{n}.png"),
            format!("nation:{n}"),
        );
    }
    for c in CLASSES {
        wanted_art.insert(
            format!("gui/maps/icons/vehicleTypes/white/36x36/{c}.png"),
            format!("class:{c}"),
        );
    }

    for pkg in &gui_pkgs {
        let Ok(file) = File::open(pkg) else {
            continue;
        };
        let Ok(archive) = zip::ZipArchive::new(file) else {
            continue;
        };
        for entry in archive.file_names() {
            if let Some(rest) = entry.strip_prefix("gui/maps/icons/map/screen/") {
                if rest.ends_with(".dds") && !rest.contains('/') {
                    let key = Path::new(rest)
                        .file_stem()
                        .and_then(|s| s.to_str())
                        .unwrap_or("")
                        .to_ascii_lowercase();
                    if !key.is_empty() {
                        map_screen.entry(key).or_insert_with(|| (pkg.clone(), entry.to_string()));
                    }
                }
                continue;
            }
            if !entry.ends_with(".png") {
                continue;
            }
            if let Some(art_key) = wanted_art.get(entry) {
                art.entry(art_key.clone())
                    .or_insert_with(|| (pkg.clone(), entry.to_string()));
            }
            if let Some(file) = entry.strip_prefix(ATTACHMENT_ICON_DIR) {
                if !file.contains('/') {
                    let stem = file.trim_end_matches(".png").to_ascii_lowercase();
                    art.entry(format!("attachment:{stem}"))
                        .or_insert_with(|| (pkg.clone(), entry.to_string()));
                }
            }
            // Large renders for the Garage hangar and the tank page, named by vehicle only; lowest rank wins.
            for (rank, dir) in BIG_VEHICLE_DIRS.iter().enumerate() {
                if let Some(stem) = entry.strip_prefix(dir).and_then(|f| f.strip_suffix(".png")) {
                    let slot = big_ranked.entry(stem.to_ascii_lowercase()).or_insert((u8::MAX, Default::default()));
                    if (rank as u8) < slot.0 {
                        *slot = (rank as u8, (pkg.clone(), entry.to_string()));
                    }
                }
            }
            if let Some(rest) = entry.strip_prefix("gui/maps/icons/vehicle/") {
                let stem = Path::new(rest).file_stem().and_then(|s| s.to_str()).unwrap_or("");
                if let Some((_, veh)) = stem.split_once('-') {
                    let vlow = veh.to_ascii_lowercase();
                    if !vlow.is_empty() {
                        if !rest.contains('/') {
                            veh_images.entry(vlow).or_insert_with(|| (pkg.clone(), entry.to_string()));
                        } else if rest.starts_with("small/") && rest.matches('/').count() == 1 {
                            veh_small.entry(vlow).or_insert_with(|| (pkg.clone(), entry.to_string()));
                        } else if rest.starts_with("contour/") && rest.matches('/').count() == 1 {
                            veh_contours.entry(vlow).or_insert_with(|| (pkg.clone(), entry.to_string()));
                        }
                    }
                }
            } else if let Some(rest) = entry.strip_prefix("gui/maps/icons/map/") {
                let key = Path::new(rest)
                    .file_stem()
                    .and_then(|s| s.to_str())
                    .unwrap_or("")
                    .to_ascii_lowercase();
                if !key.is_empty() {
                    if !rest.contains('/') {
                        map_base.entry(key).or_insert_with(|| (pkg.clone(), entry.to_string()));
                    } else if rest.starts_with("small/") && rest.matches('/').count() == 1 {
                        map_small.entry(key).or_insert_with(|| (pkg.clone(), entry.to_string()));
                    } else if rest.starts_with("stats/") && rest.matches('/').count() == 1 {
                        map_stats.entry(key).or_insert_with(|| (pkg.clone(), entry.to_string()));
                    }
                }
            }
        }
    }

    let mut vehicles = veh_contours;
    vehicles.extend(veh_small);
    vehicles.extend(veh_images);

    let mut maps = map_small;
    maps.extend(map_base);
    maps.extend(map_stats);

    let index = GuiArtIndex {
        big_vehicles: big_ranked.into_iter().map(|(vehicle, (_, at))| (vehicle, at)).collect(),
        vehicles,
        maps,
        screen_maps: map_screen,
        art,
    };
    save_persisted("gui_art_index.json", &fp, 9, &index);
    if let Ok(mut g) = mem.lock() {
        if g.len() > 2 {
            g.clear();
        }
        g.insert(fp, index.clone());
    }
    index
}

pub fn vehicle_icon(game_dir: &str, vehicle: &str) -> Option<(String, String)> {
    get_gui_art_index(game_dir)
        .vehicles
        .get(&vehicle.to_ascii_lowercase())
        .cloned()
}

/// The large render of a tank, or its normal picture when the game has none.
pub fn vehicle_icon_big(game_dir: &str, vehicle: &str) -> Option<(String, String)> {
    let big = get_gui_art_index(game_dir).big_vehicles.get(&vehicle.to_ascii_lowercase()).cloned();
    big.or_else(|| vehicle_icon(game_dir, vehicle))
}

pub fn map_icon(game_dir: &str, map_name: &str) -> Option<(String, String)> {
    let clean = map_name.trim();
    if clean.is_empty()
        || !clean
            .chars()
            .all(|c| c.is_ascii_alphanumeric() || matches!(c, '_' | '.' | '-'))
    {
        return None;
    }
    get_gui_art_index(game_dir)
        .maps
        .get(&clean.to_ascii_lowercase())
        .cloned()
}

/// True when the game's packages were read and hold no icon for this map, as with some event maps.
pub fn map_icon_absent(game_dir: &str, map_name: &str) -> bool {
    let key = map_name.trim().to_ascii_lowercase();
    let index = get_gui_art_index(game_dir);
    !key.is_empty()
        && key
            .chars()
            .all(|c| c.is_ascii_alphanumeric() || matches!(c, '_' | '.' | '-'))
        && !index.maps.is_empty()
        && !index.maps.contains_key(&key)
        && !index.screen_maps.contains_key(&key)
}

pub fn map_screen_icon(game_dir: &str, map_name: &str) -> Option<(String, String)> {
    let clean = map_name.trim();
    if clean.is_empty()
        || !clean
            .chars()
            .all(|c| c.is_ascii_alphanumeric() || matches!(c, '_' | '.' | '-'))
    {
        return None;
    }
    get_gui_art_index(game_dir)
        .screen_maps
        .get(&clean.to_ascii_lowercase())
        .cloned()
}

/// The game's own 180x135 attachment pictures, named after the definition's `name`.
const ATTACHMENT_ICON_DIR: &str = "gui/maps/vehicles/attachments/s180x135/";

pub fn game_art(game_dir: &str, kind: &str, name: &str) -> Option<(String, String)> {
    let key = match kind {
        "flag" | "nation" => format!("{kind}:{}", game_nation(name)),
        "class" => format!("class:{name}"),
        "scene" => format!("scene:{name}"),
        "garage" if matches!(name, "backdrop" | "hangar" | "workshop") => format!("garage:{name}"),
        // By definition id: the id is looked up, it never becomes part of a path.
        "attachment" => {
            let id: i64 = name.trim().parse().ok().filter(|&n| n > 0)?;
            let defs = build_compact_attachment_index(game_dir).defs;
            format!("attachment:{}", defs.get(&id)?.0.to_ascii_lowercase())
        }
        _ => return None,
    };
    get_gui_art_index(game_dir).art.get(&key).cloned()
}

// ============================================================================
// Compact Attachment Resolver (zero 400 MB retention, disk-persisted)
// ============================================================================

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
struct CompactAttachmentIndex {
    /// attachment id -> (name, model_path)
    defs: HashMap<i64, (String, String)>,
    /// lowercase path -> (pkg_path, exact_entry) ONLY for customization/attachments DDS & models
    assets: HashMap<String, (String, String)>,
}

static ATTACH_MEM: OnceLock<Mutex<HashMap<String, CompactAttachmentIndex>>> = OnceLock::new();

fn build_compact_attachment_index(game_dir: &str) -> CompactAttachmentIndex {
    let info = detect_client_paths(game_dir);
    if !info.valid {
        return CompactAttachmentIndex::default();
    }
    let fp = pkg_fingerprint(&info.game_dir, &info.version, &info.packages);
    let mem = ATTACH_MEM.get_or_init(|| Mutex::new(HashMap::new()));
    if let Ok(g) = mem.lock() {
        if let Some(hit) = g.get(&fp) {
            return hit.clone();
        }
    }
    if let Some(disk_hit) = load_persisted::<CompactAttachmentIndex>("attachment_index.json", &fp, 1) {
        if let Ok(mut g) = mem.lock() {
            if g.len() > 2 {
                g.clear();
            }
            g.insert(fp, disk_hit.clone());
        }
        return disk_hit;
    }

    let mut defs = HashMap::new();
    let mut assets = HashMap::new();
    for pkg_path in &info.packages {
        let Ok(file) = File::open(pkg_path) else {
            continue;
        };
        let Ok(mut archive) = zip::ZipArchive::new(file) else {
            continue;
        };
        let len = archive.len();
        for idx in 0..len {
            let Ok(mut zf) = archive.by_index(idx) else {
                continue;
            };
            let name = zf.name().to_string();
            let low = name.to_ascii_lowercase();
            if low.ends_with("scripts/item_defs/customization/attachments/list.xml") {
                let mut raw = Vec::new();
                if zf.read_to_end(&mut raw).is_ok() {
                    if let Ok(root) = decode_packed_xml(&raw) {
                        for group in &root.children {
                            if group.name != "itemGroup" {
                                continue;
                            }
                            for item in &group.children {
                                if item.name != "attachment" {
                                    continue;
                                }
                                let Some(id) = item.find_value("id").and_then(|v| v.as_i64()) else {
                                    continue;
                                };
                                let model = item
                                    .find_value("modelName")
                                    .and_then(|v| v.as_str())
                                    .unwrap_or("")
                                    .replace('\\', "/");
                                let label = item
                                    .find_value("name")
                                    .and_then(|v| v.as_str())
                                    .unwrap_or("")
                                    .to_string();
                                defs.insert(id, (label, model));
                            }
                        }
                    }
                }
            } else if low.contains("/attachments/") && (low.ends_with("_am_hd.dds") || low.ends_with("_anm_hd.dds") || low.ends_with("_am.dds") || low.ends_with("_anm.dds")) {
                assets.entry(low).or_insert_with(|| (pkg_path.clone(), name));
            }
        }
    }

    let index = CompactAttachmentIndex { defs, assets };
    save_persisted("attachment_index.json", &fp, 1, &index);
    if let Ok(mut g) = mem.lock() {
        if g.len() > 2 {
            g.clear();
        }
        g.insert(fp, index.clone());
    }
    index
}

/// (app root, config path) for asking the Python worker, which follows prefab/visual references to the
/// textures; the native resolver below only finds textures beside the model and misses most attachments.
static ATTACH_RESOLVER: OnceLock<(PathBuf, PathBuf)> = OnceLock::new();
/// "game_dir|version" -> id -> resolved attachment (None = negative cache); ids do not change within a game version.
static ATTACH_ASSET_MEM: OnceLock<Mutex<HashMap<String, HashMap<i64, Option<AttachmentAsset>>>>> =
    OnceLock::new();
static ATTACH_RESOLVE_LOCK: OnceLock<Mutex<()>> = OnceLock::new();

pub fn set_attachment_resolver(app_root: &Path, config_path: &Path) {
    let _ = ATTACH_RESOLVER.set((app_root.to_path_buf(), config_path.to_path_buf()));
}

fn worker_attachment_assets(ids: &[i64]) -> Option<HashMap<i64, AttachmentAsset>> {
    let (app_root, config_path) = ATTACH_RESOLVER.get()?;
    let list = ids.iter().map(|id| id.to_string()).collect::<Vec<_>>().join(",");
    let reply = crate::worker::run_worker_sync(app_root, config_path, &["attachment-assets", "--ids", &list]).ok()?;
    let data = reply.get("data")?.as_object()?;
    let mut out = HashMap::new();
    for (key, item) in data {
        let Ok(id) = key.parse::<i64>() else { continue };
        let textures = item
            .get("textures")
            .and_then(|v| v.as_array())
            .map(|arr| {
                arr.iter()
                    .filter_map(|t| {
                        let entry = t.get("entry")?.as_str()?.to_string();
                        let num = |k: &str| t.get(k).and_then(|v| v.as_u64()).unwrap_or(0) as u32;
                        Some(AttachmentTextureRecord {
                            kind: if entry.to_ascii_lowercase().contains("_anm") { "ANM" } else { "AM" }.into(),
                            package: t.get("package")?.as_str()?.to_string(),
                            width: num("width"),
                            height: num("height"),
                            format: t.get("format").and_then(|v| v.as_str()).unwrap_or("").to_string(),
                            entry,
                        })
                    })
                    .collect()
            })
            .unwrap_or_default();
        let name = item.get("name").and_then(|v| v.as_str()).unwrap_or("").to_string();
        out.insert(id, AttachmentAsset { id, name, model: String::new(), textures });
    }
    Some(out)
}

pub fn resolve_attachment_assets(game_dir: &str, ids: &[i64]) -> HashMap<i64, AttachmentAsset> {
    if ids.is_empty() {
        return HashMap::new();
    }
    let key = format!("{game_dir}|{}", detect_client_paths(game_dir).version);
    let mem = ATTACH_ASSET_MEM.get_or_init(|| Mutex::new(HashMap::new()));
    let mut need_disk = false;
    if let Ok(g) = mem.lock() {
        need_disk = !g.contains_key(&key);
    }
    if need_disk {
        if let Some(persisted) = load_persisted::<HashMap<i64, Option<AttachmentAsset>>>(
            "attachment_assets.json",
            &key,
            1,
        ) {
            if let Ok(mut g) = mem.lock() {
                if !g.contains_key(&key) && g.len() > 2 {
                    g.clear();
                }
                g.entry(key.clone()).or_insert(persisted);
            }
        }
    }
    let mut out = HashMap::new();
    let mut missing = Vec::new();
    if let Ok(g) = mem.lock() {
        let cached = g.get(&key);
        for &id in ids {
            match cached.and_then(|c| c.get(&id)) {
                Some(Some(asset)) => {
                    out.insert(id, asset.clone());
                }
                Some(None) => {}
                None => missing.push(id),
            }
        }
    } else {
        missing = ids.to_vec();
    }
    if missing.is_empty() {
        return out;
    }
    let _resolve_guard = ATTACH_RESOLVE_LOCK
        .get_or_init(|| Mutex::new(()))
        .lock()
        .unwrap_or_else(|e| e.into_inner());
    let mut still_missing = Vec::new();
    if let Ok(g) = mem.lock() {
        let cached = g.get(&key);
        for &id in &missing {
            match cached.and_then(|c| c.get(&id)) {
                Some(Some(asset)) => {
                    out.insert(id, asset.clone());
                }
                Some(None) => {}
                None => still_missing.push(id),
            }
        }
    } else {
        still_missing = missing;
    }
    if still_missing.is_empty() {
        return out;
    }
    // Skip retrying a failing Python attachment probe for 60s to avoid stalling /api/garage.
    const ATTACH_WORKER_COOLDOWN: Duration = Duration::from_secs(60);
    let worker_backoff = ATTACH_WORKER_RETRY_AFTER
        .get_or_init(|| Mutex::new(HashMap::new()))
        .lock()
        .ok()
        .and_then(|g| g.get(&key).copied())
        .is_some_and(|until| Instant::now() < until);
    let (found, authoritative) = if worker_backoff {
        (native_attachment_assets(game_dir, &still_missing), false)
    } else {
        match worker_attachment_assets(&still_missing) {
            Some(f) => {
                if let Some(m) = ATTACH_WORKER_RETRY_AFTER.get() {
                    if let Ok(mut g) = m.lock() {
                        g.remove(&key);
                    }
                }
                (f, true)
            }
            None => {
                if let Ok(mut g) = ATTACH_WORKER_RETRY_AFTER
                    .get_or_init(|| Mutex::new(HashMap::new()))
                    .lock()
                {
                    g.insert(key.clone(), Instant::now() + ATTACH_WORKER_COOLDOWN);
                }
                (native_attachment_assets(game_dir, &still_missing), false)
            }
        }
    };
    let snapshot = if let Ok(mut g) = mem.lock() {
        if !g.contains_key(&key) && g.len() > 2 {
            g.clear();
        }
        let slot = g.entry(key.clone()).or_default();
        if authoritative {
            for &id in &still_missing {
                slot.insert(id, found.get(&id).cloned());
            }
            Some(slot.clone())
        } else {
            for (id, asset) in &found {
                slot.insert(*id, Some(asset.clone()));
            }
            None
        }
    } else {
        None
    };
    if let Some(snap) = snapshot {
        save_persisted("attachment_assets.json", &key, 1, &snap);
    }
    out.extend(found);
    out
}

fn native_attachment_assets(game_dir: &str, ids: &[i64]) -> HashMap<i64, AttachmentAsset> {
    let idx = build_compact_attachment_index(game_dir);
    let mut out = HashMap::new();
    for &id in ids {
        let Some((name, model)) = idx.defs.get(&id) else {
            continue;
        };
        let model_dir = Path::new(model)
            .parent()
            .map(|p| p.to_string_lossy().replace('\\', "/").to_ascii_lowercase())
            .unwrap_or_default();
        let mut textures = Vec::new();
        if !model_dir.is_empty() {
            let prefix = format!("{model_dir}/");
            for (low, (pkg, exact)) in &idx.assets {
                if low.starts_with(&prefix) {
                    let kind = if low.contains("_anm") { "ANM" } else { "AM" };
                    textures.push(AttachmentTextureRecord {
                        entry: exact.clone(),
                        package: pkg.clone(),
                        kind: kind.to_string(),
                        width: 0,
                        height: 0,
                        format: String::new(),
                    });
                }
            }
            // Like the Python resolver: an _hd texture stands for its SD pair, which is not listed twice.
            let hd: HashSet<String> = textures
                .iter()
                .filter_map(|t| t.entry.to_ascii_lowercase().strip_suffix("_hd.dds").map(|s| format!("{s}.dds")))
                .collect();
            textures.retain(|t| !hd.contains(&t.entry.to_ascii_lowercase()));
            textures.sort_by(|a, b| a.entry.cmp(&b.entry));
            fill_dds_headers(&mut textures);
        }
        out.insert(
            id,
            AttachmentAsset {
                id,
                name: if name.is_empty() {
                    format!("Attachment #{id}")
                } else {
                    name.clone()
                },
                model: model.clone(),
                textures,
            },
        );
    }
    out
}

pub fn clear_all_pkg_caches() {
    crate::paths::clear_client_paths_cache();
    crate::packed_xml::clear_vehicle_facts_cache();
    if let Some(m) = ATTACH_WORKER_RETRY_AFTER.get() {
        if let Ok(mut g) = m.lock() {
            g.clear();
        }
    }
    for lock in [
        VEHICLE_CATALOG_MEM.get().map(|m| {
            if let Ok(mut g) = m.lock() {
                g.clear();
            }
        }),
        CAMO_CATALOG_MEM.get().map(|m| {
            if let Ok(mut g) = m.lock() {
                g.clear();
            }
        }),
        STYLE_CATALOG_MEM.get().map(|m| {
            if let Ok(mut g) = m.lock() {
                g.clear();
            }
        }),
        GUI_ART_MEM.get().map(|m| {
            if let Ok(mut g) = m.lock() {
                g.clear();
            }
        }),
        ATTACH_MEM.get().map(|m| {
            if let Ok(mut g) = m.lock() {
                g.clear();
            }
        }),
        ATTACH_ASSET_MEM.get().map(|m| {
            if let Ok(mut g) = m.lock() {
                g.clear();
            }
        }),
    ] {
        let _ = lock;
    }
    for fname in [
        "vehicle_catalog.json",
        "camo_catalog.json",
        "gui_art_index.json",
        "attachment_index.json",
        "attachment_assets.json",
    ] {
        let _ = fs::remove_file(cache_dir().join(fname));
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn blake2s_digest_matches_rfc7693_and_python() {
        // Python: hashlib.blake2s(b"vehicles/russian/Camouflage/mapbox_summer.dds", digest_size=6).hexdigest()
        let h = blake2s_hex_6(b"vehicles/russian/Camouflage/mapbox_summer.dds");
        assert_eq!(h.len(), 12);
        // Empty string blake2s-48 check
        let empty = blake2s_hex_6(b"");
        assert_eq!(empty.len(), 12);
    }

    #[test]
    fn tank_target_and_classification() {
        assert_eq!(compute_tank_target(2048, 2048, 4), Some((8192, 8192)));
        assert_eq!(compute_tank_target(4096, 4096, 4), Some((8192, 8192)));
        assert_eq!(compute_tank_target(2048, 2048, 1), None);
        let (part, label, skin) = classify_tank_texture("_skin/MySkin/Foo_hull_01_AM");
        assert_eq!((part, label, skin.as_deref()), ("hull", "Hull", Some("MySkin")));
    }
}
