import { apiFetch } from "./api.js";
import { $, state, toast } from "./state.js";
import { getGraphicsSchema, shadowInt } from "./graphics_schema.js";
import { tankInfo } from "./tanks.js";
import { defaultScalesFor } from "./core.js";

// Resolve controls at review time. The host can replace the graphics schema after bootstrap.
const modules = new Map();
export function registerModule(id, definition) {
  if (modules.has(id)) throw new Error("Duplicate UI module " + id);
  modules.set(id, definition);
}

const onOff = value => value ? "On" : "Off";
registerModule("graphics", {
  controls: () => getGraphicsSchema(state).options,
  visible: opt => Boolean($(opt.dom_id)?.getClientRects().length),
  dependencies: (opt, cfg) => (opt.requires || []).map(key => {
    const parent = getGraphicsSchema(state).options.find(entry => entry.key === key);
    return { label: parent?.label || key, enabled: cfg.shadows?.[key] ?? parent?.default };
  }),
  preview(opt, cfg) {
    const value = cfg.shadows?.[opt.key];
    return opt.type === "int" ? shadowInt(opt, value) : onOff(value ?? opt.default);
  },
});
registerModule("garage", {
  controls: () => state.draft.tanks || [],
  visible: tank => Boolean(document.querySelector('[data-upscale="' + CSS.escape(tank.key) + '"]')?.getClientRects().length),
  dependencies: tank => tank.am_scale == null ? [{ label: "Global quality", enabled: true }] : [],
  preview(tank, cfg) {
    const row = cfg.tanks?.find(t => t.key === tank.key);
    if (!row) return "Absent";
    const scale = row.am_scale ? "Custom " + row.am_scale : "Default " + defaultScalesFor(cfg).tank_am_scale;
    return onOff(row.enabled !== false) + " · " + scale + "×";
  },
  label: tank => tankInfo(tank, state.vehicleFacts).name,
});

registerModule("processing", {
  controls: () => [
    { key: "compute_mode", label: "Processing", id: "cfgComputeMode" },
    { key: "gpu_id", label: "Graphics card index", id: "cfgGpuId" },
    { key: "e_cores_only", label: "Efficient cores only", id: "cfgECoresOnly" },
  ],
  visible: control => Boolean($(control.id)?.getClientRects().length),
  dependencies: () => [],
  preview: (control, cfg) => cfg[control.key] ?? "Default",
});

export function reviewControls() {
  const changes = [];
  if (!state.savedConfig || !state.draft) return changes;
  for (const module of modules.values()) {
    for (const control of module.controls()) {
      const before = module.preview(control, state.savedConfig);
      const after = module.preview(control, state.draft);
      if (before === after) continue;
      const label = module.label?.(control) || control.label || control.key;
      const missing = module.dependencies(control, state.draft).filter(d => !d.enabled).map(d => d.label);
      const context = (module.visible(control) ? "" : " (outside this view)")
        + (missing.length ? " (requires " + missing.join(", ") + ")" : "");
      changes.push(label + context + " · " + before + " → " + after);
    }
  }
  return changes;
}

const palettes = { gunmetal: "Gunmetal", olive: "Olive Drab", brass: "Desert Brass", steel: "Steel Blue" };
export function bindPalette(initial) {
  const field = $("accentPalette");
  for (const [id, label] of Object.entries(palettes)) field.add(new Option(label, id));
  const select = id => {
    field.value = Object.hasOwn(palettes, id) ? id : "gunmetal";
    document.documentElement.dataset.palette = field.value;
  };
  select(initial);
  field.addEventListener("change", async () => {
    select(field.value);
    field.disabled = true;
    try {
      await apiFetch("/api/ui-state", { method: "POST", body: { palette: field.value } });
    } catch {
      toast("Palette changed for this session only.", "warn");
    } finally {
      field.disabled = false;
    }
  });
}
