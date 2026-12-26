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
  gpu_id: "advanced", gpu_pinned: "advanced", e_cores_only: "advanced", upscale_mode: "quality", compute_mode: "advanced", paths: "advanced",
  ui: "app",
  automation: "app",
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

export function effectiveComputeMode(mode) {
  if (["cpu", "npu", "npu+cpu"].includes(mode)) return "cpu";
  return mode === "gpu" ? "gpu" : "auto";
}

export function computeModeSummary(mode, directml = false) {
  const effective = effectiveComputeMode(mode);
  const text = effective === "cpu" ? "AI upscaling uses only the CPU."
    : effective === "gpu" ? "AI upscaling requires a compatible graphics card."
    : directml ? "AI upscaling uses your graphics card and switches to the CPU if needed."
    : "AI upscaling tries your graphics card first, then the CPU.";
  return { text, effective };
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

const PROFILE_LABELS = { enthusiast: "16 GB or more", midrange: "8 to 12 GB", stock: "Less than 8 GB" };
const UPSCALE_LABELS = { ai: "Full AI", light: "Light AI", fast: "Fast (No AI)" };

// Rule-of-thumb draft recommendations from detected VRAM, DirectML readiness, and hybrid CPU topology.
// Never enables Experimental options, never modifies Game program patches, and never fabricates missing specs.
export function hardwareRecommendation(setup, diagnostics, draft) {
  if (!setup) {
    return { ready: false, hardware: "", items: [], patch: {}, changesCount: 0 };
  }
  const vm = videoMemoryInfo(setup);
  const compute = diagnostics?.compute || null;
  const dml = compute?.directml;
  if (!vm && !compute) {
    return { ready: false, hardware: "No hardware details detected yet.", items: [], patch: {}, changesCount: 0 };
  }

  const profile = vm?.profile || (vm ? (vm.gb >= 16 ? "enthusiast" : vm.gb >= 8 ? "midrange" : "stock") : "");
  const hwParts = [];
  if (vm) hwParts.push(`${vm.name} (${vm.gb} GB VRAM)`);
  else hwParts.push("No graphics card detected");
  if (compute?.hybrid && (compute.e_cores || []).length) {
    hwParts.push(`hybrid CPU (${compute.e_cores.length} E-cores)`);
  } else if (compute?.total_cores) {
    hwParts.push(`${compute.total_cores} CPU cores`);
  }

  const curDefs = draft?.defaults || {};
  const items = [];
  const patch = {};
  const push = (field, label, value, current, valueLabel, currentLabel, reason) => {
    const changed = current !== value;
    items.push({ field, label, value, valueLabel, currentLabel, reason, changed });
    if (changed) patch[field] = value;
  };

  if (profile && PROFILE_LABELS[profile]) {
    const cur = draft?.profile || "enthusiast";
    const reason = vm
      ? `Matches ${vm.gb} GB detected video memory.`
      : "Conservative default when no graphics card is detected.";
    push("profile", "Video memory profile", profile, cur, PROFILE_LABELS[profile], PROFILE_LABELS[cur] || cur, reason);

    const scalePlan = profile === "enthusiast"
      ? { am: 4, anm: 2, camo: 4, att: 2, reason: "Fits 16 GB or more of video memory." }
      : profile === "midrange"
        ? { am: 4, anm: 2, camo: 2, att: 2, reason: "Balanced detail for 8 to 12 GB of video memory." }
        : { am: 2, anm: 1, camo: 2, att: 2, reason: "Lower memory footprint for under 8 GB of video memory." };

    const scaleRow = (key, label, rec, fallback) => {
      const curVal = Number(curDefs[key]) || fallback;
      const fmt = (v) => (v === 1 ? "Original (1×)" : `${v}×`);
      const changed = curVal !== rec;
      items.push({ field: `defaults.${key}`, label, value: rec, valueLabel: fmt(rec), currentLabel: fmt(curVal), reason: scalePlan.reason, changed });
      if (changed) {
        patch.defaults = { ...(patch.defaults || {}), [key]: rec };
      }
    };
    scaleRow("tank_am_scale", "Color detail", scalePlan.am, 4);
    scaleRow("tank_anm_scale", "Surface detail", scalePlan.anm, 2);
    scaleRow("camo_scale", "Camouflage detail", scalePlan.camo, 4);
    scaleRow("attachment_scale", "3D attachment detail", scalePlan.att, 2);
  }

  if (dml && typeof dml.ready === "boolean") {
    const recMode = dml.ready && (!vm || vm.gb >= 4) ? "ai" : "fast";
    const curMode = draft?.upscale_mode || "ai";
    const modeReason = recMode === "ai"
      ? "DirectML GPU upscaling is ready."
      : "No compatible GPU upscaling detected; Fast avoids slow CPU AI runs.";
    push("upscale_mode", "Upscaling mode", recMode, curMode, UPSCALE_LABELS[recMode], UPSCALE_LABELS[curMode] || curMode, modeReason);
  }

  if (compute?.hybrid === true && (compute.e_cores || []).length > 0) {
    const curE = draft?.e_cores_only !== false;
    push(
      "e_cores_only",
      "Efficiency cores only",
      true,
      curE,
      "On",
      curE ? "On" : "Off",
      "Hybrid CPU detected; keeps background upscaling off performance cores.",
    );
  }

  const changesCount = items.filter((i) => i.changed).length;
  return { ready: true, hardware: hwParts.join(" · "), items, patch, changesCount };
}

// ---- Storage --------------------------------------------------------------------------------------

export const STORAGE_ROWS = [
  { key: "cache_dir", label: "Finished upscales" },
  { key: "out_dir", label: "Built packages" },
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
  const u = [usage?.cache_dir, usage?.out_dir].find((entry) => entry && entry.free_bytes != null);
  return u ? { bytes: u.free_bytes, drive: u.drive || "" } : null;
}

// "Finished upscales per tank": largest first. `nameFor(key)` gives the shown name (tankInfo); the server's name is a fallback.
export function tankCacheRows(tanks, nameFor = () => "") {
  return (tanks || []).map((t) => ({
    key: t.key, name: nameFor(t.key) || t.name || t.key,
    files: Number(t.files) || 0, bytes: Number(t.bytes) || 0, shared: Number(t.shared_files) || 0,
  })).sort((a, b) => b.bytes - a.bytes || a.name.localeCompare(b.name));
}

// Identify configured tanks with exclusive cache files that are absent from the active EU account snapshot.
export function soldVehicleCacheSummary(rows, configTanks, accounts) {
  const known = accounts?.ownership_state === "known" && Array.isArray(accounts?.active_owned_dirs);
  if (!known) {
    return { status: "unknown", stale: false, soldKeys: [], recoverable: [], totalBytes: 0, totalFiles: 0 };
  }
  const owned = new Set(accounts.active_owned_dirs.map((d) => String(d || "").trim().toLowerCase()).filter(Boolean));
  const dirByKey = new Map((configTanks || []).map((t) => [t.key, String(t.vehicle_dir || "").trim().toLowerCase()]));
  const soldKeys = [];
  const recoverable = [];
  let totalBytes = 0;
  let totalFiles = 0;
  for (const r of rows || []) {
    const dir = dirByKey.get(r.key);
    if (!dir || owned.has(dir)) continue;
    soldKeys.push(r.key);
    if (r.files > 0 && r.bytes > 0) {
      recoverable.push(r);
      totalBytes += r.bytes;
      totalFiles += r.files;
    }
  }
  return { status: "ready", stale: Boolean(accounts?.snapshot_stale || accounts?.stale), soldKeys, recoverable, totalBytes, totalFiles };
}
