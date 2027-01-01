// Used when the host sends no schema.
// <generated> from schema/graphics_settings.json by scripts/dev/graphics_schema.py
export const DEFAULT_GRAPHICS_SCHEMA = {
  "version": 1,
  "scenery_shadow_members": [
    "shaders/shadow/asm.10.dx11.fxo",
    "shaders/shadow/asm.11.dx11.fxo"
  ],
  "options": [
    {
      "key": "dynamic_shadows",
      "type": "bool",
      "default": true,
      "tier": "mod",
      "group": "vfs",
      "client_specific": true,
      "affects_core_sig": true,
      "requires": [],
      "shader_members": [
        "shaders/shadow/dynamic_shadows.10.dx11.fxo",
        "shaders/shadow/dynamic_shadows.11.dx11.fxo",
        "shaders/shadow/volumetric_shadows.10.dx11.fxo",
        "shaders/shadow/volumetric_shadows.11.dx11.fxo"
      ],
      "dom_id": "shDynamicShadows",
      "label": "Improved shadow filtering"
    },
    {
      "key": "soft_scenery_shadows",
      "type": "bool",
      "default": true,
      "tier": "mod",
      "group": "vfs",
      "client_specific": true,
      "affects_core_sig": true,
      "requires": [],
      "shader_members": [],
      "dom_id": "shSoftScenery",
      "label": "Realistic soft shadows"
    },
    {
      "key": "screen_space_reflections",
      "type": "bool",
      "default": false,
      "tier": "program",
      "group": "native_shadow",
      "client_specific": true,
      "affects_core_sig": false,
      "requires": [
        "universal_atlas"
      ],
      "shader_members": [],
      "dom_id": "shSSR",
      "hint_id": "shSSRHint",
      "dependency_hint": "Turn on High-resolution shadows first.",
      "label": "Better reflections"
    },
    {
      "key": "ssr_surface_reflections",
      "type": "bool",
      "default": false,
      "tier": "program",
      "group": "native_shadow",
      "client_specific": true,
      "affects_core_sig": false,
      "requires": [
        "screen_space_reflections"
      ],
      "shader_members": [],
      "dom_id": "shSsrSurfaces",
      "hint_id": "shSsrSurfacesHint",
      "dependency_hint": "Turn on Better reflections first.",
      "label": "Ice & glossy surface reflections"
    },
    {
      "key": "ssr_water_reflections",
      "type": "bool",
      "default": false,
      "tier": "program",
      "group": "native_shadow",
      "client_specific": true,
      "affects_core_sig": false,
      "requires": [
        "screen_space_reflections"
      ],
      "shader_members": [],
      "dom_id": "shSsrWater",
      "hint_id": "shSsrWaterHint",
      "dependency_hint": "Turn on Better reflections first.",
      "label": "Water reflections & shoreline recovery"
    },
    {
      "key": "ssr_water_shader",
      "type": "bool",
      "default": false,
      "tier": "program",
      "group": "native_shadow",
      "client_specific": true,
      "affects_core_sig": true,
      "requires": [
        "screen_space_reflections"
      ],
      "shader_members": [],
      "dom_id": "shWaterSurface",
      "hint_id": "shWaterSurfaceHint",
      "dependency_hint": "Turn on Better reflections first.",
      "label": "Enhanced water surface, waves & foam"
    },
    {
      "key": "water_wakes",
      "type": "bool",
      "default": false,
      "tier": "program",
      "group": "native_shadow",
      "client_specific": true,
      "affects_core_sig": false,
      "requires": [
        "ssr_water_shader"
      ],
      "shader_members": [],
      "dom_id": "shWaterWakes",
      "hint_id": "shWaterWakesHint",
      "dependency_hint": "Turn on Enhanced water surface, waves & foam first.",
      "label": "New wake and foam"
    },
    {
      "key": "water_effects",
      "type": "bool",
      "default": true,
      "tier": "mod",
      "group": "vfs",
      "client_specific": true,
      "affects_core_sig": true,
      "requires": [],
      "shader_members": [],
      "dom_id": "shWaterEffects",
      "label": "Water trails for every tank"
    },
    {
      "key": "terrain_visuals",
      "type": "bool",
      "default": true,
      "tier": "mod",
      "group": "vfs",
      "client_specific": false,
      "affects_core_sig": true,
      "requires": [],
      "shader_members": [],
      "dom_id": "shTerrainVisuals",
      "label": "Smoother ground blending"
    },
    {
      "key": "particle_optimization",
      "type": "bool",
      "default": false,
      "tier": "mod",
      "group": "vfs",
      "client_specific": true,
      "affects_core_sig": true,
      "requires": [],
      "shader_members": [
        "shaders/gpu_particles/six_way_r.10.dx11.fxo"
      ],
      "dom_id": "shParticles",
      "label": "Particle optimization V3"
    },
    {
      "key": "wet_tank_shading",
      "type": "bool",
      "default": false,
      "tier": "mod",
      "group": "vfs",
      "client_specific": true,
      "affects_core_sig": true,
      "requires": [],
      "shader_members": [],
      "dom_id": "shWetTanks",
      "label": "Realistic wet tanks"
    },
    {
      "key": "exe_shadow_patch",
      "type": "bool",
      "default": false,
      "tier": "program",
      "group": "native_shadow",
      "client_specific": true,
      "affects_core_sig": false,
      "requires": [],
      "shader_members": [],
      "dom_id": "shExePatch",
      "hint_id": "shExePatchHint",
      "label": "Longer shadow distance"
    },
    {
      "key": "extend_shadow_detail",
      "type": "bool",
      "default": false,
      "tier": "program",
      "group": "native_shadow",
      "client_specific": true,
      "affects_core_sig": false,
      "requires": [
        "exe_shadow_patch"
      ],
      "shader_members": [],
      "dom_id": "shExtendDetail",
      "hint_id": "shExtendDetailHint",
      "dependency_hint": "Turn on Longer shadow distance first.",
      "label": "Sharper distant shadows"
    },
    {
      "key": "universal_atlas",
      "type": "bool",
      "default": false,
      "tier": "program",
      "group": "native_shadow",
      "client_specific": true,
      "affects_core_sig": false,
      "requires": [],
      "shader_members": [],
      "dom_id": "shUniversalAtlas",
      "hint_id": "shAtlasHint",
      "label": "High-resolution shadows"
    },
    {
      "key": "atlas_scale",
      "type": "int",
      "default": 3,
      "allowed_values": [
        2,
        3,
        4
      ],
      "tier": "program",
      "group": "native_shadow",
      "client_specific": true,
      "affects_core_sig": false,
      "requires": [
        "universal_atlas"
      ],
      "shader_members": [],
      "dom_id": "shAtlasScale",
      "label": "Shadow detail"
    },
    {
      "key": "sharp_scenery_shadows",
      "type": "bool",
      "default": false,
      "tier": "program",
      "group": "native_shadow",
      "client_specific": true,
      "affects_core_sig": false,
      "requires": [
        "universal_atlas"
      ],
      "shader_members": [],
      "dom_id": "shSharpScenery",
      "hint_id": "shSharpHint",
      "dependency_hint": "Turn on High-resolution shadows first.",
      "label": "Extended scenery detail"
    },
    {
      "key": "sniper_shadow_focus",
      "type": "bool",
      "default": false,
      "tier": "program",
      "group": "native_shadow",
      "client_specific": true,
      "affects_core_sig": false,
      "requires": [
        "universal_atlas"
      ],
      "shader_members": [],
      "dom_id": "shSniperShadowFocus",
      "hint_id": "shSniperShadowFocusHint",
      "dependency_hint": "Turn on High-resolution shadows first.",
      "label": "Adaptive sniper shadows"
    },
    {
      "key": "own_tank_sss",
      "type": "bool",
      "default": false,
      "tier": "program",
      "group": "native_shadow",
      "client_specific": true,
      "affects_core_sig": false,
      "requires": [
        "universal_atlas"
      ],
      "shader_members": [],
      "dom_id": "shOwnTankSSS",
      "hint_id": "shOwnTankSSSHint",
      "dependency_hint": "Turn on High-resolution shadows first.",
      "label": "Crisp own-tank shadows"
    },
    {
      "key": "track_mud",
      "type": "bool",
      "default": false,
      "tier": "program",
      "group": "native_shadow",
      "client_specific": true,
      "affects_core_sig": false,
      "requires": [
        "universal_atlas"
      ],
      "shader_members": [],
      "dom_id": "shTrackMud",
      "hint_id": "shTrackMudHint",
      "dependency_hint": "Turn on High-resolution shadows first.",
      "label": "3D mud and snow on tracks"
    },
    {
      "key": "track_blur",
      "type": "bool",
      "default": false,
      "tier": "program",
      "group": "native_shadow",
      "client_specific": true,
      "affects_core_sig": false,
      "requires": [
        "universal_atlas"
      ],
      "shader_members": [],
      "dom_id": "shTrackBlur",
      "hint_id": "shTrackBlurHint",
      "dependency_hint": "Turn on High-resolution shadows first.",
      "label": "Track motion blur"
    },
    {
      "key": "track_blur_strength",
      "type": "int",
      "default": 5,
      "allowed_values": [
        1,
        2,
        3,
        4,
        5,
        6,
        7,
        8,
        9,
        10
      ],
      "tier": "program",
      "group": "native_shadow",
      "client_specific": true,
      "affects_core_sig": false,
      "requires": [
        "universal_atlas",
        "track_blur"
      ],
      "shader_members": [],
      "dom_id": "shTrackBlurStrength",
      "label": "Track motion blur strength"
    },
    {
      "key": "fast_taa",
      "type": "bool",
      "default": false,
      "tier": "program",
      "group": "native_shadow",
      "client_specific": true,
      "affects_core_sig": false,
      "requires": [
        "universal_atlas"
      ],
      "shader_members": [],
      "dom_id": "shFastTaa",
      "hint_id": "shFastTaaHint",
      "dependency_hint": "Turn on High-resolution shadows first.",
      "label": "TAA V8"
    },
    {
      "key": "taa_sharpness",
      "type": "int",
      "default": 3,
      "allowed_values": [
        0,
        1,
        2,
        3,
        4,
        5,
        6,
        7,
        8,
        9,
        10
      ],
      "tier": "program",
      "group": "native_shadow",
      "client_specific": true,
      "affects_core_sig": false,
      "requires": [
        "universal_atlas",
        "fast_taa"
      ],
      "shader_members": [],
      "dom_id": "shTaaSharpness",
      "label": "TAA V8 sharpness"
    },
    {
      "key": "spread_bone_uploads",
      "type": "bool",
      "default": false,
      "tier": "program",
      "group": "native_shadow",
      "client_specific": true,
      "affects_core_sig": false,
      "requires": [
        "universal_atlas"
      ],
      "shader_members": [],
      "dom_id": "shSpreadBones",
      "hint_id": "shSpreadBonesHint",
      "dependency_hint": "Turn on High-resolution shadows first.",
      "label": "Smoother tank animation uploads"
    },
    {
      "key": "cpu_opt",
      "type": "bool",
      "default": true,
      "tier": "program",
      "group": "native_cpu",
      "client_specific": true,
      "affects_core_sig": false,
      "requires": [],
      "shader_members": [],
      "dom_id": "shCpuOpt",
      "hint_id": "shCpuOptHint",
      "label": "CPU & frame-time optimizer"
    },
    {
      "key": "pipeline_hash_opt",
      "type": "bool",
      "default": false,
      "tier": "program",
      "group": "native_cpu",
      "client_specific": true,
      "affects_core_sig": false,
      "requires": [
        "cpu_opt"
      ],
      "shader_members": [],
      "dom_id": "shPipelineHash",
      "hint_id": "shPipelineHashHint",
      "dependency_hint": "Turn on CPU & frame-time optimizer first.",
      "label": "Faster render-state lookup"
    },
    {
      "key": "diagnostic_logs",
      "type": "bool",
      "default": true,
      "tier": "diagnostic",
      "group": "diagnostic",
      "client_specific": false,
      "affects_core_sig": false,
      "requires": [],
      "shader_members": [],
      "dom_id": "shDiagnosticLogs",
      "label": "Diagnostic logs"
    }
  ]
};
// </generated>

export function getGraphicsSchema(state) {
  return state?.graphicsSchema?.options?.length ? state.graphicsSchema : DEFAULT_GRAPHICS_SCHEMA;
}

export function programOptionKeys(schema = DEFAULT_GRAPHICS_SCHEMA) {
  return (schema?.options || [])
    .filter((o) => o.tier === "program" && o.type === "bool")
    .map((o) => o.key);
}

export function graphicsOptionKeys(schema = DEFAULT_GRAPHICS_SCHEMA) {
  return (schema?.options || [])
    .filter((o) => (o.tier === "mod" || o.tier === "program") && o.type === "bool")
    .map((o) => o.key);
}

// The whole number a saved value stands for: held to the setting's limits, the default for anything else.
// Same rule as shadow_int in unified/core/schema.py and wotgim-core/src/schema.rs.
export function shadowInt(opt, value) {
  if (!Number.isInteger(value)) return opt.default;
  return Math.min(Math.max(value, opt.allowed_values[0]), opt.allowed_values[opt.allowed_values.length - 1]);
}
