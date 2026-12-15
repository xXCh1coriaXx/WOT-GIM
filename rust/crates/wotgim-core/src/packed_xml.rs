//! Lossless BigWorld PackedSection binary XML decoder (matching textures/scripts/packed_xml.py
//! and wot_common.decode_packed_xml), GNU gettext .mo binary catalog reader, and vehicle_facts /
//! engine_config / streaming_config inspectors.

use crate::paths::{detect_client_paths, file_stat_token, normcase};
use serde::{Deserialize, Serialize};
use std::collections::HashMap;
use std::fs::File;
use std::io::Read;
use std::path::Path;
use std::sync::{Mutex, OnceLock};

pub const PACKED_SECTION_MAGIC: &[u8; 5] = b"EN\xa1b\x00";

pub const TYPE_SECTION: u8 = 0;
pub const TYPE_STRING: u8 = 1;
pub const TYPE_INT: u8 = 2;
pub const TYPE_FLOAT: u8 = 3;
pub const TYPE_BOOL: u8 = 4;
pub const TYPE_BLOB: u8 = 5;

#[derive(Debug, Clone, PartialEq)]
pub enum BwValue {
    None,
    String(String),
    Int(i64),
    Float(f32),
    Floats(Vec<f32>),
    Bool(bool),
    Blob(Vec<u8>),
}

impl BwValue {
    pub fn as_str(&self) -> Option<&str> {
        match self {
            BwValue::String(s) => Some(s.as_str()),
            _ => None,
        }
    }

    pub fn as_i64(&self) -> Option<i64> {
        match self {
            BwValue::Int(i) => Some(*i),
            BwValue::String(s) => s.trim().parse::<i64>().ok(),
            _ => None,
        }
    }

    pub fn as_bool(&self) -> Option<bool> {
        match self {
            BwValue::Bool(b) => Some(*b),
            BwValue::Int(i) => Some(*i != 0),
            BwValue::String(s) => match s.trim().to_ascii_lowercase().as_str() {
                "true" | "1" | "yes" => Some(true),
                "false" | "0" | "no" => Some(false),
                _ => None,
            },
            _ => None,
        }
    }

    pub fn to_text(&self) -> String {
        match self {
            BwValue::None => String::new(),
            BwValue::String(s) => s.clone(),
            BwValue::Int(i) => i.to_string(),
            BwValue::Float(f) => f.to_string(),
            BwValue::Floats(fs) => fs
                .iter()
                .map(|f| f.to_string())
                .collect::<Vec<_>>()
                .join(" "),
            BwValue::Bool(b) => if *b { "true" } else { "false" }.to_string(),
            BwValue::Blob(bytes) => String::from_utf8_lossy(bytes).to_string(),
        }
    }
}

#[derive(Debug, Clone)]
pub struct BwNode {
    pub name: String,
    pub val_type: u8,
    pub value: BwValue,
    pub self_type: u8,
    pub self_value: BwValue,
    pub children: Vec<BwNode>,
}

impl BwNode {
    pub fn find(&self, path: &str) -> Option<&BwNode> {
        let mut curr = self;
        for part in path.trim_matches('/').split('/') {
            if part.is_empty() {
                continue;
            }
            curr = curr.children.iter().find(|c| c.name == part)?;
        }
        Some(curr)
    }

    pub fn find_value(&self, path: &str) -> Option<&BwValue> {
        self.find(path).map(|n| &n.value)
    }
}

fn decode_val(val_type: u8, raw: &[u8]) -> BwValue {
    match val_type {
        TYPE_STRING => BwValue::String(String::from_utf8_lossy(raw).into_owned()),
        TYPE_INT => {
            if raw.is_empty() {
                BwValue::Int(0)
            } else {
                // Little-endian signed integer of arbitrary 1..=8 byte width
                let sign_bit = (raw[raw.len() - 1] & 0x80) != 0;
                let mut buf = [if sign_bit { 0xFF } else { 0x00 }; 8];
                let n = raw.len().min(8);
                buf[..n].copy_from_slice(&raw[..n]);
                BwValue::Int(i64::from_le_bytes(buf))
            }
        }
        TYPE_FLOAT => {
            let count = raw.len() / 4;
            if count == 0 {
                BwValue::Floats(Vec::new())
            } else if count == 1 {
                let f = f32::from_le_bytes([raw[0], raw[1], raw[2], raw[3]]);
                BwValue::Float(f)
            } else {
                let mut out = Vec::with_capacity(count);
                for chunk in raw.chunks_exact(4) {
                    out.push(f32::from_le_bytes([chunk[0], chunk[1], chunk[2], chunk[3]]));
                }
                BwValue::Floats(out)
            }
        }
        TYPE_BOOL => BwValue::Bool(!raw.is_empty() && raw[0] != 0),
        TYPE_BLOB => BwValue::Blob(raw.to_vec()),
        _ => BwValue::Blob(raw.to_vec()),
    }
}

fn parse_section(buf: &[u8], name: String, strings: &[String]) -> Result<BwNode, String> {
    if buf.len() < 6 {
        return Err(format!("Truncated PackedSection header ({} bytes)", buf.len()));
    }
    let num_children = u16::from_le_bytes([buf[0], buf[1]]) as usize;
    let own_desc = u32::from_le_bytes([buf[2], buf[3], buf[4], buf[5]]);
    let own_type = ((own_desc >> 28) & 0xF) as u8;
    let own_end = (own_desc & 0x0FFF_FFFF) as usize;
    let hdr_end = 6 + 6 * num_children;
    if hdr_end + own_end > buf.len() {
        return Err("PackedSection own_data exceeds buffer bounds".into());
    }

    let own_slice = &buf[hdr_end..hdr_end + own_end];
    let self_value = if own_slice.is_empty() {
        BwValue::None
    } else {
        decode_val(own_type, own_slice)
    };

    let mut prev_end = own_end;
    let mut children = Vec::with_capacity(num_children);
    for i in 0..num_children {
        let off = 6 + 6 * i;
        let c_name_idx = u16::from_le_bytes([buf[off], buf[off + 1]]) as usize;
        let c_desc = u32::from_le_bytes([buf[off + 2], buf[off + 3], buf[off + 4], buf[off + 5]]);
        let c_type = ((c_desc >> 28) & 0xF) as u8;
        let c_end = (c_desc & 0x0FFF_FFFF) as usize;
        if c_end < prev_end || hdr_end + c_end > buf.len() {
            return Err(format!(
                "Invalid child bounds at index {i}: prev={prev_end}, end={c_end}, len={}",
                buf.len()
            ));
        }
        let c_bytes = &buf[hdr_end + prev_end..hdr_end + c_end];
        let c_name = strings
            .get(c_name_idx)
            .cloned()
            .unwrap_or_else(|| format!("str_{c_name_idx}"));
        if c_type == TYPE_SECTION {
            children.push(parse_section(c_bytes, c_name, strings)?);
        } else {
            children.push(BwNode {
                name: c_name,
                val_type: c_type,
                value: decode_val(c_type, c_bytes),
                self_type: c_type,
                self_value: BwValue::None,
                children: Vec::new(),
            });
        }
        prev_end = c_end;
    }

    if hdr_end + prev_end != buf.len() {
        return Err(format!(
            "Trailing bytes in PackedSection: parsed {} != {}",
            hdr_end + prev_end,
            buf.len()
        ));
    }

    Ok(BwNode {
        name,
        val_type: TYPE_SECTION,
        value: BwValue::None,
        self_type: own_type,
        self_value,
        children,
    })
}

/// Decode a BigWorld PackedSection binary blob into a typed `BwNode` tree.
pub fn decode_packed_xml(raw: &[u8]) -> Result<BwNode, String> {
    if raw.len() < 6 || &raw[..5] != PACKED_SECTION_MAGIC {
        return Err("Unexpected PackedSection magic".into());
    }
    let mut pos = 5usize;
    let mut strings = Vec::new();
    while pos < raw.len() {
        let Some(rel_end) = raw[pos..].iter().position(|&b| b == 0) else {
            return Err("Unterminated string table in PackedSection".into());
        };
        if rel_end == 0 {
            pos += 1;
            break;
        }
        strings.push(String::from_utf8_lossy(&raw[pos..pos + rel_end]).into_owned());
        pos += rel_end + 1;
    }
    parse_section(&raw[pos..], String::new(), &strings)
}

/// Pure-Rust GNU gettext `.mo` catalog reader (supports LE `0x950412de` and BE `0xde120495`).
#[derive(Debug, Default, Clone)]
pub struct MoCatalog {
    entries: HashMap<String, String>,
}

impl MoCatalog {
    pub fn from_bytes(data: &[u8]) -> Result<Self, String> {
        if data.len() < 28 {
            return Err("Truncated .mo header".into());
        }
        let magic_le = u32::from_le_bytes([data[0], data[1], data[2], data[3]]);
        let big_endian = match magic_le {
            0x9504_12de => false,
            0xde12_0495 => true,
            _ => return Err("Invalid .mo magic".into()),
        };
        let read_u32 = |offset: usize| -> Result<u32, String> {
            let slice = data
                .get(offset..offset + 4)
                .ok_or_else(|| "Truncated .mo table".to_string())?;
            let arr = [slice[0], slice[1], slice[2], slice[3]];
            Ok(if big_endian {
                u32::from_be_bytes(arr)
            } else {
                u32::from_le_bytes(arr)
            })
        };

        let _version = read_u32(4)?;
        let count = read_u32(8)? as usize;
        let orig_table = read_u32(12)? as usize;
        let trans_table = read_u32(16)? as usize;

        let mut entries = HashMap::with_capacity(count);
        for i in 0..count {
            let orig_len = read_u32(orig_table + i * 8)? as usize;
            let orig_off = read_u32(orig_table + i * 8 + 4)? as usize;
            let trans_len = read_u32(trans_table + i * 8)? as usize;
            let trans_off = read_u32(trans_table + i * 8 + 4)? as usize;

            let orig_bytes = data
                .get(orig_off..orig_off + orig_len)
                .ok_or_else(|| "Invalid .mo original string bounds".to_string())?;
            let trans_bytes = data
                .get(trans_off..trans_off + trans_len)
                .ok_or_else(|| "Invalid .mo translation string bounds".to_string())?;

            if orig_bytes.is_empty() {
                continue; // metadata header entry
            }
            let k = String::from_utf8_lossy(orig_bytes).into_owned();
            let v = String::from_utf8_lossy(trans_bytes).into_owned();
            entries.insert(k, v);
        }
        Ok(Self { entries })
    }

    pub fn from_file(path: &Path) -> Result<Self, String> {
        let data = std::fs::read(path).map_err(|e| e.to_string())?;
        Self::from_bytes(&data)
    }

    pub fn gettext<'a>(&'a self, key: &str) -> Option<&'a str> {
        self.entries.get(key).map(|s| s.as_str())
    }
}

pub const GAME_NATIONS: &[&str] = &[
    "china", "czech", "france", "germany", "italy", "japan", "poland", "sweden", "uk", "usa",
    "ussr",
];

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct VehicleFact {
    #[serde(skip_serializing_if = "Option::is_none")]
    pub name: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub short: Option<String>,
    #[serde(rename = "class", skip_serializing_if = "Option::is_none")]
    pub vehicle_class: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub tier: Option<i64>,
}

type VehicleFactsCacheKey = (String, (u64, u128));
static VEHICLE_FACTS_CACHE: OnceLock<Mutex<HashMap<VehicleFactsCacheKey, HashMap<String, VehicleFact>>>> =
    OnceLock::new();

pub fn clear_vehicle_facts_cache() {
    if let Some(m) = VEHICLE_FACTS_CACHE.get() {
        if let Ok(mut g) = m.lock() {
            g.clear();
        }
    }
}

/// Read vehicle names/tiers/classes from `scripts.pkg` (opening it ONCE!) + `lc_messages/*.mo`.
pub fn vehicle_facts(game_dir: &str) -> HashMap<String, VehicleFact> {
    if !detect_client_paths(game_dir).valid {
        return HashMap::new();
    }
    let scripts_pkg = Path::new(game_dir)
        .join("res")
        .join("packages")
        .join("scripts.pkg");
    let Some(scripts_stat) = file_stat_token(&scripts_pkg) else {
        return HashMap::new();
    };

    let cache_key = (normcase(game_dir), scripts_stat);
    let cache = VEHICLE_FACTS_CACHE.get_or_init(|| Mutex::new(HashMap::new()));
    if let Ok(guard) = cache.lock() {
        if let Some(hit) = guard.get(&cache_key) {
            return hit.clone();
        }
    }

    let Ok(file) = File::open(&scripts_pkg) else {
        return HashMap::new();
    };
    let Ok(mut archive) = zip::ZipArchive::new(file) else {
        return HashMap::new();
    };

    let lc_dir = Path::new(game_dir)
        .join("res")
        .join("text")
        .join("lc_messages");
    let mut result = HashMap::new();

    for nation in GAME_NATIONS {
        let entry_name = format!("scripts/item_defs/vehicles/{nation}/list.xml");
        let Ok(mut zf) = archive.by_name(&entry_name) else {
            continue;
        };
        let mut buf = Vec::new();
        if zf.read_to_end(&mut buf).is_err() {
            continue;
        }
        let Ok(root) = decode_packed_xml(&buf) else {
            continue;
        };
        let mo = MoCatalog::from_file(&lc_dir.join(format!("{nation}_vehicles.mo"))).ok();
        let lookup = |raw_ref: &str| -> Option<String> {
            let cat = mo.as_ref()?;
            let (_, key) = raw_ref.split_once(':')?;
            let val = cat.gettext(key)?;
            if val == key {
                None
            } else {
                Some(val.to_string())
            }
        };

        for child in &root.children {
            let mut fact = VehicleFact::default();
            let user_str = child
                .children
                .iter()
                .find(|s| s.name == "userString")
                .and_then(|s| s.value.as_str());
            let short_str = child
                .children
                .iter()
                .find(|s| s.name == "shortUserString")
                .and_then(|s| s.value.as_str());
            if let Some(us) = user_str {
                if let Some(name) = lookup(us) {
                    let short = short_str
                        .and_then(&lookup)
                        .or_else(|| lookup(&format!("{us}_short")))
                        .unwrap_or_else(|| name.clone());
                    fact.name = Some(name);
                    fact.short = Some(short);
                }
            }
            if let Some(tags) = child
                .children
                .iter()
                .find(|s| s.name == "tags")
                .and_then(|s| s.value.as_str())
            {
                if let Some(first) = tags.split_whitespace().next() {
                    fact.vehicle_class = Some(first.to_string());
                }
            }
            if let Some(level) = child
                .children
                .iter()
                .find(|s| s.name == "level")
                .and_then(|s| s.value.as_i64())
            {
                fact.tier = Some(level);
            }
            if fact.name.is_some() || fact.vehicle_class.is_some() || fact.tier.is_some() {
                result.insert(child.name.to_ascii_lowercase(), fact);
            }
        }
    }

    if let Ok(mut guard) = cache.lock() {
        if guard.len() > 4 {
            guard.clear();
        }
        guard.insert(cache_key, result.clone());
    }
    result
}

/// Inspect `engine_config.xml` and `streaming_config.xml` inside a built core `.wotmod`.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct CoreConfigInspection {
    pub precache_mode: Option<String>,
    pub max_detail_distance: Option<i64>,
    pub streaming_loadrate: Option<i64>,
    pub streaming_textures_tanks: Option<i64>,
    pub has_min_scale: bool,
}

pub fn inspect_core_configs(core_wotmod: &Path) -> Result<CoreConfigInspection, String> {
    let file = File::open(core_wotmod).map_err(|e| e.to_string())?;
    let mut archive = zip::ZipArchive::new(file).map_err(|e| e.to_string())?;

    let mut precache_mode = None;
    let mut max_detail_distance = None;
    if let Ok(mut zf) = archive.by_name("res/engine_config.xml") {
        let mut buf = Vec::new();
        zf.read_to_end(&mut buf).map_err(|e| e.to_string())?;
        let node = decode_packed_xml(&buf)?;
        precache_mode = node
            .find_value("renderer/StreamedTexturePrecache/Mode")
            .and_then(|v| v.as_str())
            .map(|s| s.to_string());
        max_detail_distance = node
            .find_value("renderer/maxDetailDistance")
            .and_then(|v| v.as_i64());
    }

    let mut streaming_loadrate = None;
    let mut streaming_textures_tanks = None;
    let mut has_min_scale = false;
    if let Ok(mut zf) = archive.by_name("res/streaming_config.xml") {
        let mut buf = Vec::new();
        zf.read_to_end(&mut buf).map_err(|e| e.to_string())?;
        let node = decode_packed_xml(&buf)?;
        has_min_scale = node.find("minScale").is_some();
        streaming_loadrate = node.find_value("loadrate").and_then(|v| v.as_i64());
        streaming_textures_tanks = node.find_value("textures/tanks").and_then(|v| v.as_i64());
    }

    Ok(CoreConfigInspection {
        precache_mode,
        max_detail_distance,
        streaming_loadrate,
        streaming_textures_tanks,
        has_min_scale,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn decodes_packed_section_and_mo() {
        // Construct minimal valid PackedSection: root with 2 children: "name" (str) & "level" (int 10)
        let mut blob = Vec::new();
        blob.extend_from_slice(PACKED_SECTION_MAGIC);
        blob.extend_from_slice(b"name\0level\0\0");
        // Section header: 2 children, own_type=1, own_end=0
        blob.extend_from_slice(&2u16.to_le_bytes());
        blob.extend_from_slice(&((1u32 << 28) | 0).to_le_bytes());
        // Child 0: name_idx=0, type=1 (STRING), end=5 ("E 50M")
        blob.extend_from_slice(&0u16.to_le_bytes());
        blob.extend_from_slice(&((1u32 << 28) | 5).to_le_bytes());
        // Child 1: name_idx=1, type=2 (INT), end=6 (1 byte: 10)
        blob.extend_from_slice(&1u16.to_le_bytes());
        blob.extend_from_slice(&((2u32 << 28) | 6).to_le_bytes());
        // Data
        blob.extend_from_slice(b"E 50M");
        blob.push(10);

        let root = decode_packed_xml(&blob).unwrap();
        assert_eq!(
            root.find_value("name").and_then(|v| v.as_str()),
            Some("E 50M")
        );
        assert_eq!(root.find_value("level").and_then(|v| v.as_i64()), Some(10));

        // Construct minimal valid LE .mo with 1 entry: "k1" -> "Tank One"
        let mut mo = Vec::new();
        mo.extend_from_slice(&0x9504_12deu32.to_le_bytes()); // magic
        mo.extend_from_slice(&0u32.to_le_bytes()); // rev
        mo.extend_from_slice(&1u32.to_le_bytes()); // count
        mo.extend_from_slice(&28u32.to_le_bytes()); // orig_table
        mo.extend_from_slice(&36u32.to_le_bytes()); // trans_table
        mo.extend_from_slice(&0u32.to_le_bytes()); // hash size
        mo.extend_from_slice(&0u32.to_le_bytes()); // hash off
        // orig entry: len=2, off=44
        mo.extend_from_slice(&2u32.to_le_bytes());
        mo.extend_from_slice(&44u32.to_le_bytes());
        // trans entry: len=8, off=47
        mo.extend_from_slice(&8u32.to_le_bytes());
        mo.extend_from_slice(&47u32.to_le_bytes());
        mo.extend_from_slice(b"k1\0Tank One\0");

        let cat = MoCatalog::from_bytes(&mo).unwrap();
        assert_eq!(cat.gettext("k1"), Some("Tank One"));
    }
}
