import { pendingSetupSteps } from "./apply.js";

// What the Settings page shows, decided in pure functions (no DOM), so tests can run them directly.
// settings.js draws their answers. Server values are never changed here.

export const SETTINGS_SECTIONS = ["game", "quality", "storage", "app", "advanced"];

// The section a key press moves to inside the side list (Up/Left go back, Down/Right forward, Home and End jump).
export function nextSettingsSection(current, key) {
  const at = Math.max(0, SETTINGS_SECTIONS.indexOf(current));
  const last = SETTINGS_SECTIONS.length - 1;
  const target = {
    ArrowDown: at === last ? 0 : at + 1, ArrowRight: at === last ? 0 : at + 1,
    ArrowUp: at === 0 ? last : at - 1, ArrowLeft: at === 0 ? last : at - 1,
    Home: 0, End: last,
  }[key];
  return target === undefined ? null : SETTINGS_SECTIONS[target];
}

// ---- The setup check ----------------------------------------------------------------------------

// A check needs the user when something is missing (action) or wrong (warning). Optional and info rows never do.
export function setupNeedsAttention(item) {
  return item.state === "action" || item.state === "warning";
}

// kind: loading | failed | ready | attention. Only the rows that need attention are listed; the rest sit behind "Show all".
export function setupSummary(setup, error = "") {
  if (error) {
    return { kind: "failed", tone: "red", title: "Couldn't check this PC", text: error, rows: [], total: 0, canInstall: false };
  }
  if (!setup) {
    return { kind: "loading", tone: "neutral", title: "Checking this PC…", text: "", rows: [], total: 0, canInstall: false };
  }
  const items = setup.items || [];
  const rows = items.filter(setupNeedsAttention);
  const total = items.length;
  if (!rows.length) {
    return { kind: "ready", tone: "green", title: "This PC is ready", text: "", rows, total, canInstall: false };
  }
  return {
    kind: "attention", tone: "amber", text: "", rows, total, canInstall: pendingSetupSteps(setup).length > 0,
    title: rows.length === 1 ? "1 thing needs attention" : `${rows.length} things need attention`,
  };
}

export function setupAllLabel(total) {
  return total ? `Show all ${total} checks` : "Show all checks";
}

// ---- Dots -----------------------------------------------------------------------------------------

// The four header tabs get a dot only for edits made on that tab. Settings also gets one when setup needs something.
export function tabDotStates(diff, setup) {
  const dirty = diff?.dirtyTabs || {};
  return {
    tanks: Boolean(dirty.vehicles),
    shadows: Boolean(dirty.shadows),
    replays: Boolean(dirty.replays),
    settings: Boolean(dirty.settings) || (setup?.items || []).some(setupNeedsAttention),
  };
}

// Which Settings section each edited setting lives in (see index.html).
export const SETTINGS_PATCH_SECTION = {
  game_dir: "game",
  profile: "quality", include_camos: "quality", defaults: "quality",
  gpu_id: "advanced", e_cores_only: "advanced", use_npu: "advanced", compute_mode: "advanced", paths: "advanced",
  ui: "app",
};

// A section gets a dot when something there needs the user: an unsaved edit, a failed setup check (disk space belongs
// to Storage, everything else to Game), or a game folder that isn't found.
export function settingsSectionDots(diff, setup, status) {
  const dots = Object.fromEntries(SETTINGS_SECTIONS.map((name) => [name, false]));
  for (const key of Object.keys(diff?.payload?.patch || {})) {
    const section = SETTINGS_PATCH_SECTION[key];
    if (section) dots[section] = true;
  }
  for (const item of (setup?.items || []).filter(setupNeedsAttention)) {
    dots[item.id === "disk" ? "storage" : "game"] = true;
  }
  if (status?.client?.valid === false) dots.game = true;
  return dots;
}

// ---- Upscaling hardware ---------------------------------------------------------------------------

// The same rule as effective_compute_mode in unified_core.py: with the NPU off, "auto" stays automatic
// but skips it, and "npu" is dropped from any list (an empty list means the graphics card).
export function effectiveComputeMode(mode, useNpu) {
  const normalized = String(mode || "auto").split("+").map((part) => part.trim().toLowerCase()).filter(Boolean).join("+") || "auto";
  if (normalized === "auto") return useNpu ? "auto" : "auto-no-npu";
  if (useNpu) return normalized;
  return normalized.split("+").filter((part) => part !== "npu").join("+") || "gpu";
}

export const COMPUTE_DEVICE_NAMES = { gpu: "the graphics card", npu: "the NPU", cpu: "the CPU" };

// What the two controls (mode and NPU switch) add up to, said once and without contradicting each other.
// npuRelevant is false when the chosen mode never uses an NPU, so the switch has nothing to do.
// directml: the probe found DirectML ready, which then does all AI upscaling whenever the mode allows the card.
export function computeModeSummary(mode, useNpu, directml = false) {
  const normalized = effectiveComputeMode(mode, true);
  const parts = normalized.split("+");
  const npuRelevant = normalized === "auto" || parts.includes("npu");
  const effective = effectiveComputeMode(mode, useNpu);
  let text;
  if (directml && (effective.startsWith("auto") || effective.split("+").includes("gpu"))) {
    text = "Upscaling runs on the graphics card with DirectML.";
    if (npuRelevant && useNpu) text += " The NPU is only used if DirectML fails.";
  } else if (effective === "auto") text = "Upscaling uses the best devices on this PC, including the NPU if there is one.";
  else if (effective === "auto-no-npu") text = "Upscaling uses the best devices on this PC, except the NPU.";
  else {
    const names = effective.split("+").map((part) => COMPUTE_DEVICE_NAMES[part] || part);
    const list = names.length > 1 ? `${names.slice(0, -1).join(", ")} and ${names.at(-1)}` : names[0];
    text = `Upscaling uses ${list}.`;
    if (!useNpu && parts.includes("npu")) text += " The NPU is switched off.";
  }
  if (!npuRelevant) text += " The NPU switch has no effect with this choice.";
  return { text, effective, npuRelevant };
}

// ---- Quality ----------------------------------------------------------------------------------------

// "AMD Radeon RX 9070 XT" -> "RX 9070 XT"
export function shortCardName(name) {
  return String(name || "").replace(/^(AMD|NVIDIA|Intel\(R\)|Intel)\s+/i, "").replace(/^(Radeon|GeForce)\s+/i, "").trim();
}

// The detected card and the video memory choice that fits it, from the Setup check (null when no card was found).
export function videoMemoryInfo(setup) {
  const cards = setup?.gpus || [];
  if (!cards.length) return null;
  const card = cards.reduce((best, next) => (next.vram_bytes > best.vram_bytes ? next : best));
  const gb = Math.round(card.vram_bytes / (1 << 30));
  return { name: shortCardName(card.name), gb, profile: setup.streaming_profile || "", text: `Your card: ${shortCardName(card.name)}, ${gb} GB` };
}

// ---- Storage --------------------------------------------------------------------------------------

export const STORAGE_ROWS = [
  { key: "cache_dir", label: "Finished upscales" },
  { key: "out_dir", label: "Built packages" },
  { key: "ov_cache_dir", label: "AI model cache" },
];

// One row per kept folder with its size and its share of the total, for the bar and the table.
export function storageRows(usage) {
  const rows = STORAGE_ROWS.filter((r) => usage?.[r.key]).map((r) => {
    const u = usage[r.key];
    return { ...r, bytes: u.exists ? Number(u.used_bytes) || 0 : 0, path: u.path || "", realpath: u.is_link ? u.realpath || "" : "", exists: Boolean(u.exists) };
  });
  const total = rows.reduce((sum, r) => sum + r.bytes, 0);
  return { rows: rows.map((r) => ({ ...r, share: total ? (r.bytes / total) * 100 : 0 })), total };
}

// Free space once: on the drive of the finished upscales (the biggest folder), else the first folder that reports it.
export function storageFree(usage) {
  const u = [usage?.cache_dir, usage?.out_dir, usage?.ov_cache_dir].find((entry) => entry && entry.free_bytes != null);
  return u ? { bytes: u.free_bytes, drive: u.drive || "" } : null;
}

// "Finished upscales per tank": largest first. `nameFor(key)` gives the shown name (tankInfo); the server's name is a fallback.
export function tankCacheRows(tanks, nameFor = () => "") {
  return (tanks || []).map((t) => ({
    key: t.key, name: nameFor(t.key) || t.name || t.key,
    files: Number(t.files) || 0, bytes: Number(t.bytes) || 0, shared: Number(t.shared_files) || 0,
  })).sort((a, b) => b.bytes - a.bytes || a.name.localeCompare(b.name));
}
