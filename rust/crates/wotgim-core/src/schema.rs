//! Single source of truth schema loader (embeds `schema/*.json` at compile time).

use serde::Deserialize;
use serde_json::{Map, Value};
use std::collections::HashSet;
use std::sync::OnceLock;

const GRAPHICS_SCHEMA_RAW: &str = include_str!("../../../../schema/graphics_settings.json");
const CONFIG_TEXTURE_SCHEMA_RAW: &str = include_str!("../../../../schema/config_and_textures.json");

#[derive(Debug, Clone, Deserialize)]
pub struct GraphicsOptionDef {
    pub key: String,
    #[serde(rename = "type")]
    pub kind: String,
    pub default: Value,
    #[serde(default)]
    pub allowed_values: Vec<i64>,
    pub tier: String,
    pub group: String,
    #[serde(default)]
    pub client_specific: bool,
    #[serde(default)]
    pub affects_core_sig: bool,
    #[serde(default)]
    pub requires: Vec<String>,
    #[serde(default)]
    pub shader_members: Vec<String>,
    #[serde(default)]
    pub dom_id: String,
    #[serde(default)]
    pub hint_id: Option<String>,
    #[serde(default)]
    pub dependency_hint: Option<String>,
    #[serde(default)]
    pub label: String,
}

#[derive(Debug, Clone, Deserialize)]
pub struct GraphicsSchema {
    pub version: u32,
    pub scenery_shadow_members: Vec<String>,
    pub options: Vec<GraphicsOptionDef>,
}

#[derive(Debug, Clone, Deserialize)]
pub struct PartRule {
    pub id: String,
    pub label: String,
    pub keywords: Vec<String>,
}

#[derive(Debug, Clone, Deserialize)]
pub struct TextureRulesSchema {
    pub tank_max_edge: u32,
    pub camo_max_edge: u32,
    pub camo_encodings: Vec<String>,
    pub excluded_tank_tokens: Vec<String>,
    pub hd_vehicle_pkg_prefix: String,
    pub hd_vehicle_pkg_marker: String,
    pub hd_vehicle_extra_pkgs: Vec<String>,
    pub skin_dirs: Vec<String>,
    pub part_rules: Vec<PartRule>,
}

#[derive(Debug, Clone, Deserialize)]
pub struct PackagesSchema {
    pub core: String,
    pub streaming: String,
    pub camos: String,
    pub attachments: String,
    pub replay_studio: String,
    pub legacy: Vec<String>,
    pub superseded: Vec<String>,
}

#[derive(Debug, Clone, Deserialize)]
pub struct FixedModelsSchema {
    pub am: String,
    pub anm: String,
    pub mask: String,
}

#[derive(Debug, Clone, Deserialize)]
pub struct DefaultsSchema {
    pub tank_am_scale: i64,
    pub tank_anm_scale: i64,
    pub camo_scale: i64,
    pub attachment_scale: i64,
}

#[derive(Debug, Clone, Deserialize)]
pub struct ScaleChoicesSchema {
    pub tank_am_scale: Vec<i64>,
    pub tank_anm_scale: Vec<i64>,
    pub camo_scale: Vec<i64>,
    pub attachment_scale: Vec<i64>,
}

#[derive(Debug, Clone, Deserialize)]
pub struct ConfigTextureSchema {
    pub schema_version: i64,
    pub fixed_models: FixedModelsSchema,
    pub defaults: DefaultsSchema,
    pub scale_choices: ScaleChoicesSchema,
    pub fast_mode_defaults: Map<String, Value>,
    pub upscale_modes: Vec<String>,
    pub compute_modes: Vec<String>,
    pub legacy_cpu_compute_modes: Vec<String>,
    pub texture_rules: TextureRulesSchema,
    pub packages: PackagesSchema,
}

static GRAPHICS_JSON: OnceLock<Value> = OnceLock::new();
static GRAPHICS_SCHEMA: OnceLock<GraphicsSchema> = OnceLock::new();
static CONFIG_TEXTURE_SCHEMA: OnceLock<ConfigTextureSchema> = OnceLock::new();
static NATIVE_KEYS: OnceLock<Vec<&'static str>> = OnceLock::new();
static VFS_KEYS: OnceLock<Vec<&'static str>> = OnceLock::new();
static CLIENT_SPECIFIC_VFS_KEYS: OnceLock<Vec<&'static str>> = OnceLock::new();
static RESERVED_WOTMODS_LOWER: OnceLock<HashSet<String>> = OnceLock::new();

pub fn graphics_schema_json() -> &'static Value {
    GRAPHICS_JSON.get_or_init(|| {
        serde_json::from_str(GRAPHICS_SCHEMA_RAW).expect("valid schema/graphics_settings.json")
    })
}

pub fn graphics_schema() -> &'static GraphicsSchema {
    GRAPHICS_SCHEMA.get_or_init(|| {
        serde_json::from_str(GRAPHICS_SCHEMA_RAW).expect("valid schema/graphics_settings.json")
    })
}

pub fn config_texture_schema() -> &'static ConfigTextureSchema {
    CONFIG_TEXTURE_SCHEMA.get_or_init(|| {
        serde_json::from_str(CONFIG_TEXTURE_SCHEMA_RAW)
            .expect("valid schema/config_and_textures.json")
    })
}

pub fn current_schema_version() -> i64 {
    config_texture_schema().schema_version
}

pub fn default_shadows_map() -> Map<String, Value> {
    let mut m = Map::new();
    for opt in &graphics_schema().options {
        m.insert(opt.key.clone(), opt.default.clone());
    }
    m
}

/// The whole number a saved value stands for: held to the setting's limits, the default for anything else.
/// Same rule as shadow_int in unified/core/schema.py and shadowInt in graphics_schema.js.
pub fn shadow_int(shadows: &Map<String, Value>, key: &str) -> i64 {
    let opt = graphics_schema()
        .options
        .iter()
        .find(|o| o.key == key && !o.allowed_values.is_empty())
        .expect("a whole-number setting in schema/graphics_settings.json");
    let value = shadows.get(key).and_then(Value::as_f64).filter(|n| n.fract() == 0.0);
    value.map_or_else(
        || opt.default.as_i64().unwrap_or_default(),
        |n| (n as i64).clamp(opt.allowed_values[0], opt.allowed_values[opt.allowed_values.len() - 1]),
    )
}

/// The known settings of a saved profile, each with a value the app could have saved: see shadow_int. An on/off
/// setting is on only when it is true, so a repair never turns anything on. Same rule as repair_shadows in unified/core/schema.py.
pub fn repair_shadows(raw: &Map<String, Value>) -> Map<String, Value> {
    let repair = |opt: &GraphicsOptionDef, value: &Value| match opt.kind.as_str() {
        "int" => Value::from(shadow_int(raw, &opt.key)),
        _ => Value::Bool(value == &Value::Bool(true)),
    };
    graphics_schema()
        .options
        .iter()
        .filter_map(|opt| raw.get(&opt.key).map(|value| (opt.key.clone(), repair(opt, value))))
        .collect()
}

pub fn native_feature_keys() -> &'static [&'static str] {
    NATIVE_KEYS
        .get_or_init(|| {
            graphics_schema()
                .options
                .iter()
                .filter(|o| o.tier == "program" && o.kind == "bool")
                .map(|o| o.key.as_str())
                .collect()
        })
        .as_slice()
}

pub fn vfs_feature_keys() -> &'static [&'static str] {
    VFS_KEYS
        .get_or_init(|| {
            graphics_schema()
                .options
                .iter()
                .filter(|o| o.group == "vfs")
                .map(|o| o.key.as_str())
                .collect()
        })
        .as_slice()
}

pub fn client_specific_vfs_keys() -> &'static [&'static str] {
    CLIENT_SPECIFIC_VFS_KEYS
        .get_or_init(|| {
            graphics_schema()
                .options
                .iter()
                .filter(|o| o.group == "vfs" && o.client_specific)
                .map(|o| o.key.as_str())
                .collect()
        })
        .as_slice()
}

pub fn reserved_wotmods_lower() -> &'static HashSet<String> {
    RESERVED_WOTMODS_LOWER.get_or_init(|| {
        let p = &config_texture_schema().packages;
        let mut set = HashSet::new();
        for name in [
            p.core.as_str(),
            p.streaming.as_str(),
            p.camos.as_str(),
            p.attachments.as_str(),
            p.replay_studio.as_str(),
        ] {
            set.insert(name.to_ascii_lowercase());
        }
        for name in &p.legacy {
            set.insert(name.to_ascii_lowercase());
        }
        for name in &p.superseded {
            set.insert(name.to_ascii_lowercase());
        }
        set
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn schemas_load_and_expose_expected_keys() {
        assert_eq!(current_schema_version(), 1);
        assert!(native_feature_keys().contains(&"sharp_scenery_shadows"));
        assert!(native_feature_keys().contains(&"own_tank_sss"));
        assert!(native_feature_keys().contains(&"track_mud"));
        assert!(native_feature_keys().contains(&"track_blur"));
        assert!(!native_feature_keys().contains(&"track_blur_strength"));
        assert!(!native_feature_keys().contains(&"atlas_scale"));
        assert!(native_feature_keys().contains(&"sniper_shadow_focus"));
        assert!(native_feature_keys().contains(&"fast_taa"));
        assert!(native_feature_keys().contains(&"spread_bone_uploads"));
        assert!(native_feature_keys().contains(&"pipeline_hash_opt"));
        assert!(native_feature_keys().contains(&"screen_space_reflections"));
        assert!(!native_feature_keys().contains(&"ssr_v2"));
        assert!(!native_feature_keys().contains(&"ssr_v3"));
        assert_eq!(native_feature_keys().len(), 17);
        assert!(vfs_feature_keys().contains(&"terrain_visuals"));
        assert!(!client_specific_vfs_keys().contains(&"terrain_visuals"));
        assert!(client_specific_vfs_keys().contains(&"dynamic_shadows"));
    }
}
