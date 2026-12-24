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
  page: "shadows",
  sectionLabel: "Graphics",
  controls: () => getGraphicsSchema(state).options,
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
  page: "tanks",
  sectionLabel: "Garage",
  controls: () => state.draft.tanks || [],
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
  page: "settings",
  sectionLabel: "Settings",
  controls: () => [
    { key: "compute_mode", label: "Processing", id: "cfgComputeMode" },
    { key: "gpu_id", label: "Graphics card index", id: "cfgGpuId" },
    { key: "e_cores_only", label: "Efficient cores only", id: "cfgECoresOnly" },
  ],
  dependencies: () => [],
  preview: (control, cfg) => control.key === "gpu_id" && !cfg.gpu_id && !cfg.gpu_pinned
    ? "Automatic" : cfg[control.key] ?? "Default",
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
      const offPage = module.page && state.page && module.page !== state.page;
      const context = (offPage && module.sectionLabel ? ` (${module.sectionLabel})` : "")
        + (missing.length ? " (requires " + missing.join(", ") + ")" : "");
      changes.push(label + context + " · " + before + " → " + after);
    }
  }
  return changes;
}

const palettes = { gunmetal: "Gunmetal", olive: "Olive Drab", brass: "Desert Brass", steel: "Steel Blue" };
export function bindPalette(initial) {
  const field = $("accentPalette");
  field.insertAdjacentHTML("beforeend", Object.entries(palettes).map(([id, label]) =>
    `<label class="swatch"><input type="radio" name="accent" value="${id}"><span class="swatch-chip swatch-${id}" aria-hidden="true"></span>${label}</label>`).join(""));
  const select = id => {
    const known = Object.hasOwn(palettes, id) ? id : "gunmetal";
    field.querySelector(`input[value="${known}"]`).checked = true;
    document.documentElement.dataset.palette = known;
  };
  select(initial);
  field.addEventListener("change", async ({ target }) => {
    select(target.value);
    field.disabled = true;
    try {
      await apiFetch("/api/ui-state", { method: "POST", body: { palette: target.value } });
    } catch {
      toast("Palette changed for this session only.", "warn");
    } finally {
      field.disabled = false;
    }
  });
}
