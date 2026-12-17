// Single-source-of-truth graphics options schema (synced with schema/graphics_settings.json).
export const DEFAULT_GRAPHICS_SCHEMA = {
  version: 1,
  scenery_shadow_members: [
    "shaders/shadow/asm.10.dx11.fxo",
    "shaders/shadow/asm.11.dx11.fxo",
  ],
  options: [
    {
      key: "dynamic_shadows",
      type: "bool",
      default: true,
      tier: "mod",
      group: "vfs",
      client_specific: true,
      affects_core_sig: true,
      requires: [],
      shader_members: [
        "shaders/shadow/dynamic_shadows.10.dx11.fxo",
        "shaders/shadow/dynamic_shadows.11.dx11.fxo",
      ],
      dom_id: "shDynamicShadows",
      label: "Softer tank and tree shadows",
    },
    {
      key: "soft_scenery_shadows",
      type: "bool",
      default: true,
      tier: "mod",
      group: "vfs",
      client_specific: true,
      affects_core_sig: true,
      requires: [],
      shader_members: [],
      dom_id: "shSoftScenery",
      label: "Soft building shadows",
    },
    {
      key: "screen_space_reflections",
      type: "bool",
      default: true,
      tier: "mod",
      group: "vfs",
      client_specific: true,
      affects_core_sig: true,
      requires: [],
      shader_members: ["shaders/std_effects/ssr.10.dx11.fxo"],
      dom_id: "shSSR",
      label: "Extended screen-space reflections (SSR)",
    },
    {
      key: "water_effects",
      type: "bool",
      default: true,
      tier: "mod",
      group: "vfs",
      client_specific: true,
      affects_core_sig: true,
      requires: [],
      shader_members: [],
      dom_id: "shWaterEffects",
      label: "Water trails for every tank",
    },
    {
      key: "terrain_visuals",
      type: "bool",
      default: true,
      tier: "mod",
      group: "vfs",
      client_specific: false,
      affects_core_sig: true,
      requires: [],
      shader_members: [],
      dom_id: "shTerrainVisuals",
      label: "Smoother ground blending",
    },
    {
      key: "particle_optimization",
      type: "bool",
      default: false,
      tier: "mod",
      group: "vfs",
      client_specific: true,
      affects_core_sig: true,
      requires: [],
      shader_members: [
        "shaders/wg_particles/default_particles.10.dx11.fxo",
        "shaders/gpu_particles/six_way_r.10.dx11.fxo",
      ],
      dom_id: "shParticles",
      label: "Particle optimization V3",
    },
    {
      key: "exe_shadow_patch",
      type: "bool",
      default: false,
      tier: "program",
      group: "native_shadow",
      client_specific: true,
      affects_core_sig: false,
      requires: [],
      shader_members: [],
      dom_id: "shExePatch",
      hint_id: "shExePatchHint",
      label: "Longer shadow distance",
    },
    {
      key: "extend_shadow_detail",
      type: "bool",
      default: false,
      tier: "program",
      group: "native_shadow",
      client_specific: true,
      affects_core_sig: false,
      requires: ["exe_shadow_patch"],
      shader_members: [],
      dom_id: "shExtendDetail",
      hint_id: "shExtendDetailHint",
      dependency_hint: "Turn on Longer shadow distance first.",
      label: "Sharper shadows far away",
    },
    {
      key: "universal_atlas",
      type: "bool",
      default: false,
      tier: "program",
      group: "native_shadow",
      client_specific: true,
      affects_core_sig: false,
      requires: [],
      shader_members: [],
      dom_id: "shUniversalAtlas",
      hint_id: "shAtlasHint",
      label: "High-resolution shadows",
    },
    {
      key: "atlas_scale",
      type: "int",
      default: 3,
      allowed_values: [2, 3, 4],
      tier: "program",
      group: "native_shadow",
      client_specific: true,
      affects_core_sig: false,
      requires: ["universal_atlas"],
      shader_members: [],
      dom_id: "shAtlasScale",
      label: "Shadow detail",
    },
    {
      key: "sharp_scenery_shadows",
      type: "bool",
      default: false,
      tier: "program",
      group: "native_shadow",
      client_specific: true,
      affects_core_sig: false,
      requires: ["universal_atlas"],
      shader_members: [],
      dom_id: "shSharpScenery",
      hint_id: "shSharpHint",
      dependency_hint: "Turn on High-resolution shadows first.",
      label: "Sharper building shadows",
    },
    {
      key: "own_tank_sss",
      type: "bool",
      default: false,
      tier: "program",
      group: "native_shadow",
      client_specific: true,
      affects_core_sig: false,
      requires: ["universal_atlas"],
      shader_members: [],
      dom_id: "shOwnTankSSS",
      hint_id: "shOwnTankSSSHint",
      dependency_hint: "Turn on High-resolution shadows first.",
      label: "Crisp own-tank shadows",
    },
    {
      key: "cpu_opt",
      type: "bool",
      default: true,
      tier: "program",
      group: "native_cpu",
      client_specific: true,
      affects_core_sig: false,
      requires: [],
      shader_members: [],
      dom_id: "shCpuOpt",
      hint_id: "shCpuOptHint",
      label: "CPU & frame-time optimizer",
    },
    {
      key: "diagnostic_logs",
      type: "bool",
      default: true,
      tier: "diagnostic",
      group: "diagnostic",
      client_specific: false,
      affects_core_sig: false,
      requires: [],
      shader_members: [],
      dom_id: "shDiagnosticLogs",
      label: "Diagnostic logs",
    },
  ],
};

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

export function optionDependencies(schema = DEFAULT_GRAPHICS_SCHEMA) {
  const deps = {};
  for (const opt of schema?.options || []) {
    if (Array.isArray(opt.requires) && opt.requires.length) {
      deps[opt.key] = opt.requires;
    }
  }
  return deps;
}
