import { $, escapeHtml, formatBytes, isLite, state, toast } from "./state.js";
import { apiFetch } from "./api.js";
import {
  commitSavedConfig, computeConfigDiff, defaultScalesFor, refreshStatus, renderAll, storagePathsDiffers,
  triggerAction,
} from "./core.js";
import { syncDeveloperMode } from "./developer.js";
import { updateApplyArea } from "./draft.js";
import { confirmDialog, runSetupSteps } from "./shell.js";
import { renderCurrentAttachmentSelections, updateCamoControls } from "./vehicles.js";
import { tankInfo } from "./tanks.js";
import { applyShadowDeps } from "./shadows.js";
import {
  computeModeSummary, hardwareRecommendation, nextSettingsSection, SETTINGS_SECTIONS, settingsSectionDots, setupAllLabel, setupSummary, shortCardName,
  soldVehicleCacheSummary, storageFree, storageRows, tankCacheRows, videoMemoryInfo,
} from "./settings_model.js";

let refreshStorageTimer = null;

// The Settings page: a side list with five sections (Game, Quality, Storage, App, Advanced), the Setup check,
// storage and clean-up. What each part says is decided in settings_model.js; this file draws it and wires the controls.
// Every control still writes the same draft keys as before, and rendering never changes a saved value.

// ---- Small form helpers ------------------------------------------------------------------------------

function setRadio(groupId, value) {
  for (const input of $(groupId).querySelectorAll("input[type=radio]")) input.checked = input.value === String(value);
}

function radioValue(groupId) {
  return $(groupId).querySelector("input[type=radio]:checked")?.value ?? "";
}

// A hand-edited config can hold a compute mode the list doesn't offer. Keep it selectable so showing it never rewrites it.
function setSelectValue(select, value) {
  if (![...select.options].some((option) => option.value === value)) {
    const option = document.createElement("option");
    option.value = value;
    option.textContent = value;
    select.append(option);
  }
  select.value = value;
}

function plural(count, one, many) {
  return `${count} ${count === 1 ? one : many}`;
}

// ---- Sections ----------------------------------------------------------------------------------------

export function showSettingsSection(name, { focus = false, restoring = false } = {}) {
  if (!SETTINGS_SECTIONS.includes(name)) name = "game";
  state.settingsSection = name;
  document.querySelectorAll("[data-settings-section]").forEach((tab) => {
    const active = tab.dataset.settingsSection === name;
    tab.classList.toggle("active", active);
    tab.setAttribute("aria-selected", String(active));
    tab.tabIndex = active ? 0 : -1;
    if (active && focus) tab.focus();
  });
  document.querySelectorAll(".settings-section").forEach((panel) => {
    panel.hidden = panel.id !== `spanel-${name}`;
  });
  if (state.page === "settings" && storageUsageVisible()) loadStorage();
  if (!restoring) {
    apiFetch("/api/ui-state", { method: "POST", body: JSON.stringify({ settings_section: name }) }).catch(() => {});
  }
}

export async function restoreSettingsSection(uiState = null) {
  try {
    const { settings_section: section } = uiState || await apiFetch("/api/ui-state");
    if (section && SETTINGS_SECTIONS.includes(section)) showSettingsSection(section, { restoring: true });
  } catch {
    // Not critical: the page opens on Game.
  }
}

export function renderSettingsSectionDots() {
  const edits = settingsSectionDots(computeConfigDiff(state.savedConfig, state.draft));
  const warnings = settingsSectionDots(null, state.setup, state.status);
  for (const name of SETTINGS_SECTIONS) {
    const dot = $(`sdot${name[0].toUpperCase()}${name.slice(1)}`);
    if (!dot) continue;
    const failure = name === "game" && (state.setupError || state.status?.client?.valid === false);
    const reason = failure ? "Check game setup" : warnings[name] ? "Needs attention" : "";
    const label = [reason, edits[name] ? "Unsaved changes" : ""].filter(Boolean).join(" and ");
    dot.hidden = !label;
    dot.dataset.kind = failure ? "error" : reason ? "warning" : "edit";
    dot.textContent = reason ? "!" : "";
    const tab = $("stab-" + name);
    tab.title = label;
    tab.setAttribute("aria-description", label);
  }
}

// ---- Rendering the controls --------------------------------------------------------------------------

export function renderSettingsAndGit() {
  const cfg = state.draft || state.config;
  if (cfg) {
    $("cfgGameDir").value = cfg.game_dir || "";
    setRadio("cfgProfile", cfg.profile || "enthusiast");
    renderGpuOptions(cfg);
    $("cfgECoresOnly").checked = cfg.e_cores_only !== false;
    setRadio("cfgUpscaleMode", cfg.upscale_mode || "ai");
    setSelectValue($("cfgComputeMode"), cfg.compute_mode || "auto");
    $("cfgIncludeCamos").checked = cfg.include_camos !== false;

    const defs = defaultScalesFor(cfg);
    const custom = (cfg.tanks || []).filter(t => t.am_scale != null || t.anm_scale != null).length;
    $("cfgQualityScope").textContent = custom
      ? `${custom} ${custom === 1 ? "tank has" : "tanks have"} custom detail settings. Only settings marked Use global follow these defaults.`
      : "These defaults apply to all your tanks. You can change individual tanks in the Garage.";
    setRadio("cfgDefTankAm", defs.tank_am_scale);
    setRadio("cfgDefTankAnm", defs.tank_anm_scale);
    setRadio("cfgDefCamoScale", defs.camo_scale);
    setRadio("cfgDefAttachmentScale", defs.attachment_scale);

    const paths = cfg.paths || state.storage?.config_paths || {};
    $("cfgStorageRoot").value = paths.storage_root || "";
    const customFolders = Boolean(paths.custom_folders);
    $("cfgCustomFolders").checked = customFolders;
    $("customFoldersGroup").hidden = !customFolders;
    $("cfgCacheDir").value = paths.cache_dir || "";
    $("cfgOutDir").value = paths.out_dir || "";

    syncDeveloperMode();
    $("shDiagnosticLogs").checked = cfg.shadows?.diagnostic_logs !== false;
    const ui = cfg.ui || {};
    $("cfgStartupTab").value = ["tanks", "vehicles", "shadows", "replays"].includes(ui.startup_tab) ? ui.startup_tab : "tanks";
    $("cfgMinimizeToTray").checked = Boolean(ui.minimize_to_tray);
    $("cfgRememberWindow").checked = ui.remember_window !== false;

    renderGameFolderStatus();
    renderComputeNote();
  }
  renderDiagnostics();
  renderHardwareRecommendation();
  renderSettingsSectionDots();
}

// Found, Not found, or "not checked yet" while the folder is edited (the check runs on the saved folder).
function renderGameFolderStatus() {
  const client = state.status?.client || {};
  const valid = client.valid ?? client.game_dir_valid ?? state.status?.game_dir_valid;
  const shown = String(state.draft?.game_dir ?? "").trim();
  const edited = Boolean(state.savedConfig) && shown !== String(state.savedConfig.game_dir ?? "").trim();
  let label = "Checking…";
  let tone = "neutral";
  let version = "";
  if (edited) {
    label = "Not checked yet";
    tone = "amber";
  } else if (valid === true) {
    label = "Found";
    tone = "green";
    const number = client.version ?? state.status?.version;
    version = number ? `Version ${number}` : "";
  } else if (valid === false) {
    label = "Not found";
    tone = "red";
  }
  const badge = $("cfgGameDirStatus");
  badge.className = `pill-badge pill-${tone}`;
  badge.textContent = label;
  badge.title = edited ? "Apply to game or save your changes to check this folder." : "";
  $("cfgGameVersion").textContent = version;
}

function renderComputeNote() {
  const cfg = state.draft || state.config;
  const summary = computeModeSummary(cfg.compute_mode || "auto",
    Boolean(state.diagnostics?.compute?.directml?.ready));
  const fast = cfg.upscale_mode === "fast";
  $("cfgComputeMode").disabled = fast;
  $("computeNote").textContent = fast ? "Fast mode uses the CPU without AI." : summary.text;
}

function renderDiagnostics() {
  const compute = state.diagnostics?.compute;
  const badgesEl = $("computeStatusBadges");
  if (compute) {
    const cpuLabel = compute.hybrid
      ? plural((compute.e_cores || []).length, "efficient core", "efficient cores")
      : plural(compute.total_cores ?? 0, "CPU core", "CPU cores");
    badgesEl.innerHTML = [
      `<span class="pill-badge pill-neutral">${escapeHtml(cpuLabel)}</span>`,
      directmlBadge(compute.directml),
    ].join("");
    renderGpuOptions(state.draft || state.config);
  } else {
    badgesEl.innerHTML = '<span class="pill-badge pill-neutral">Checking this PC…</span>';
  }

  const git = state.diagnostics?.git || {};
  $("gitInfoGrid").innerHTML = [
    ["Branch", git.branch || "—"], ["Tag", git.tag || "—"], ["Commit", git.commit || "—"],
    ["Working tree", git.dirty == null ? "—" : git.dirty ? "Has changes" : "Clean"],
  ].map(([name, value]) => `<tr><th scope="row">${name}</th><td>${escapeHtml(value)}</td></tr>`).join("");
}

function renderGpuOptions(cfg) {
  const select = $("cfgGpuId");
  if (!select) return;
  const saved = Number(cfg?.gpu_id);
  const id = Number.isFinite(saved) ? Math.max(0, Math.trunc(saved)) : 0;
  const auto = id === 0 && !cfg?.gpu_pinned;
  if (select.tagName === "SELECT") {
    const compute = state.diagnostics?.compute;
    const raw = Array.isArray(compute?.gpus) ? compute.gpus : [];
    const seen = new Set();
    const options = [];
    for (const g of raw) {
      const idx = Number(g.index ?? g.id);
      if (!Number.isFinite(idx) || idx < 0 || seen.has(idx)) continue;
      seen.add(idx);
      const name = shortCardName(g.name) || `Graphics card ${idx}`;
      const vramMb = g.vram_mb ?? (g.vram_bytes ? Math.round(g.vram_bytes / (1024 * 1024)) : 0);
      const vram = vramMb >= 1024 ? ` (${Math.round(vramMb / 1024)} GB)` : vramMb > 0 ? ` (${vramMb} MB)` : "";
      options.push([idx, `${idx} — ${name}${vram}`]);
    }
    if (!auto && !seen.has(id)) options.push([id, `${id} — Graphics card ${id}`]);
    options.sort((a, b) => a[0] - b[0]);
    const nodes = options.map(([value, label]) => {
      const opt = document.createElement("option");
      opt.value = String(value);
      opt.textContent = label;
      return opt;
    });
    const autoOption = document.createElement("option");
    autoOption.value = "auto";
    autoOption.textContent = "Automatic (fastest card)";
    select.replaceChildren(autoOption, ...nodes);
  }
  select.value = auto ? "auto" : String(id);
}

// Older hosts send no directml field: show nothing rather than a misleading "off".
function directmlBadge(dml) {
  if (!dml) return "";
  const label = dml.ready ? `DirectML on ${shortCardName(dml.gpu)}` : "No GPU upscaling";
  return `<span class="pill-badge ${dml.ready ? "pill-green" : "pill-neutral"}" title="${escapeHtml(dml.reason || "")}">${escapeHtml(label)}</span>`;
}

export async function loadDiagnostics() {
  try {
    state.diagnostics = await apiFetch("/api/diagnostics");
    renderDiagnostics();
    if (state.draft || state.config) renderComputeNote();
    renderHardwareRecommendation();
  } catch (err) {
    $("computeStatusBadges").textContent = `Couldn't check the hardware: ${err.message}`;
  }
}

// ---- Setup check -------------------------------------------------------------------------------------

export async function loadSetup() {
  try {
    state.setup = await apiFetch("/api/setup");
    state.setupError = "";
  } catch (err) {
    state.setupError = err.message || "Unknown error";
  }
  renderSetup();
}

function setupRowElement(item) {
  const row = document.createElement("li");
  row.className = "setup-item";
  const dot = document.createElement("span");
  dot.className = `status-dot ${item.state === "warning" ? "bad" : "warn"}`;
  dot.setAttribute("aria-hidden", "true");
  const body = document.createElement("div");
  const title = document.createElement("strong");
  title.textContent = item.title;
  const detail = document.createElement("span");
  detail.className = "setup-item-detail";
  detail.textContent = item.detail;
  body.append(title, detail);
  if (item.blocked) {
    const blocked = document.createElement("span");
    blocked.className = "setup-item-blocked";
    blocked.textContent = item.blocked;
    body.append(blocked);
  }
  const actions = document.createElement("div");
  actions.className = "setup-item-actions";
  if (item.action) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "btn btn-sm btn-secondary";
    button.textContent = item.action_label || "Install";
    button.dataset.setupAction = item.action;
    button.disabled = Boolean(item.blocked) || (state.jobRunning && item.action !== "set-game-dir");
    actions.append(button);
  }
  if (item.link) {
    const link = document.createElement("a");
    link.href = item.link;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    link.className = "btn btn-sm btn-secondary";
    link.textContent = item.link_label || "Open";
    actions.append(link);
  }
  row.append(dot, body, actions);
  return row;
}

function setupTableRow(item) {
  const row = document.createElement("tr");
  const name = document.createElement("th");
  name.scope = "row";
  name.textContent = item.title;
  const value = document.createElement("td");
  value.textContent = item.detail;
  row.append(name, value);
  return row;
}

export function renderSetup({ skipApply = false } = {}) {
  const setup = state.setup && { ...state.setup, items: (state.setup.items || []).filter(item => item.id !== "renderdoc") };
  const summary = setupSummary(setup, state.setupError);
  const badge = $("setupBadge");
  badge.className = `pill-badge pill-${summary.tone}`;
  badge.textContent = summary.title;
  const note = state.setupNote || summary.text;
  $("setupNote").hidden = !note;
  $("setupNote").textContent = note;
  const install = $("btnSetupInstall");
  install.hidden = !summary.canInstall;
  install.disabled = state.setupRunning || state.jobRunning;
  $("setupItems").replaceChildren(...summary.rows.map(setupRowElement));
  $("setupTable").replaceChildren(...(setup?.items || []).map(setupTableRow));
  $("setupAllSummary").textContent = setupAllLabel(summary.total);
  $("setupAll").hidden = !summary.total;

  $("btnInstallRenderdoc").disabled = state.jobRunning;
  if (state.f10Info && setup?.renderdoc_ready && !state.f10Info.renderdoc) {
    state.f10Info.renderdoc = true;
    $("btnInstallRenderdoc").hidden = true;
    $("replayModeNote").textContent = "RenderDoc is ready. Turn on F10 to capture.";
  }

  if (setup) {
    $("appVersion").textContent = `${setup.version} (${setup.installed ? "installed copy" : "run from source"}${isLite ? ", Lite" : ""})`;
    $("appDataDir").textContent = setup.data_dir;
  }
  $("gitCard").hidden = !(state.developerMode && setup && setup.installed === false);
  renderVideoMemory();
  renderHardwareRecommendation();
  if (!skipApply) updateApplyArea();
}

function renderHardwareRecommendation() {
  const summaryEl = $("hardwareRecSummary");
  const tableEl = $("hardwareRecTable");
  const listEl = $("hardwareRecList");
  const btn = $("btnApplyHardwareRec");
  if (!summaryEl || !tableEl || !listEl || !btn) return;
  const rec = hardwareRecommendation(state.setup, state.diagnostics, state.draft || state.config);
  if (!rec.ready) {
    summaryEl.textContent = rec.hardware || "Checking detected hardware…";
    tableEl.hidden = true;
    listEl.innerHTML = "";
    btn.hidden = true;
    return;
  }
  summaryEl.textContent = rec.changesCount
    ? `${rec.hardware} — ${plural(rec.changesCount, "suggested change", "suggested changes")}.`
    : `${rec.hardware} — your current settings already match the suggestions.`;
  listEl.innerHTML = rec.items.map((item) => `
    <tr>
      <th scope="row">${escapeHtml(item.label)}</th>
      <td>${escapeHtml(item.valueLabel)}${item.changed ? ` <span class="muted">(now ${escapeHtml(item.currentLabel)})</span>` : ""}</td>
      <td class="muted">${escapeHtml(item.reason)}</td>
    </tr>`).join("");
  tableEl.hidden = !rec.items.length;
  btn.hidden = rec.changesCount === 0;
  btn.disabled = rec.changesCount === 0;
}

function applyHardwareRecommendation() {
  if (!state.draft) return;
  const rec = hardwareRecommendation(state.setup, state.diagnostics, state.draft);
  if (!rec.ready || !rec.changesCount) return;
  const p = rec.patch;
  if (p.profile) state.draft.profile = p.profile;
  if (p.upscale_mode) state.draft.upscale_mode = p.upscale_mode;
  if (typeof p.e_cores_only === "boolean") state.draft.e_cores_only = p.e_cores_only;
  if (p.defaults) {
    const nextDefs = { ...(state.draft.defaults || defaultScalesFor(state.draft)) };
    for (const [k, v] of Object.entries(p.defaults)) {
      if (k === "attachment_scale" && v === 2 && state.savedConfig?.defaults?.attachment_scale == null) {
        delete nextDefs.attachment_scale;
      } else {
        nextDefs[k] = v;
      }
    }
    state.draft.defaults = nextDefs;
    if (state.camoScaleOverride == null && nextDefs.camo_scale) {
      state.camoScale = nextDefs.camo_scale;
    }
  }
  renderSettingsAndGit();
  updateCamoControls();
  updateApplyArea();
  toast(`Applied ${plural(rec.changesCount, "recommended setting", "recommended settings")} to your draft.`, "ok");
}

// The detected card, and the video memory choice that fits it.
function renderVideoMemory() {
  const info = videoMemoryInfo(state.setup);
  $("cfgProfileCard").textContent = info ? info.text : state.setup ? "No graphics card was found." : "Looking for your graphics card…";
  for (const profile of ["enthusiast", "midrange", "stock"]) {
    $(`cfgProfileTag${profile[0].toUpperCase()}${profile.slice(1)}`).hidden = !(info && info.profile === profile);
  }
}

// ---- Storage -----------------------------------------------------------------------------------------

export function normPathStr(p) {
  return String(p || "").trim().replace(/[\\/]+$/, "").toLowerCase();
}

function collectStoragePaths() {
  return {
    storage_root: $("cfgStorageRoot").value.trim(),
    custom_folders: $("cfgCustomFolders").checked,
    cache_dir: $("cfgCacheDir").value.trim(),
    out_dir: $("cfgOutDir").value.trim(),
  };
}

function savedStoragePaths() {
  const p = state.savedConfig?.paths || state.storage?.config_paths || {};
  return {
    storage_root: String(p.storage_root || "").trim(),
    custom_folders: Boolean(p.custom_folders),
    cache_dir: String(p.cache_dir || "").trim(),
    out_dir: String(p.out_dir || "").trim(),
  };
}

function storagePathsChanged() {
  return storagePathsDiffers(savedStoragePaths(), collectStoragePaths());
}

function syncSettingsFormToDraft() {
  if (!state.draft) return;
  const prevDefs = defaultScalesFor(state.draft);
  state.draft.game_dir = $("cfgGameDir").value.trim();
  state.draft.profile = radioValue("cfgProfile") || state.draft.profile;
  state.draft.ui = {
    ...(state.draft.ui || {}),
    startup_tab: $("cfgStartupTab").value || "tanks",
    minimize_to_tray: $("cfgMinimizeToTray").checked,
    remember_window: $("cfgRememberWindow").checked,
  };
  if (isLite) { // the other settings belong to the full app, which can share this file
    renderGameFolderStatus();
    applyShadowDeps(false);
    updateApplyArea();
    return;
  }
  const gpuVal = parseInt($("cfgGpuId").value, 10);
  state.draft.gpu_id = Number.isFinite(gpuVal) ? Math.max(0, gpuVal) : 0;
  // gpu_pinned only matters for card 0, which otherwise means automatic.
  const pinned = gpuVal === 0;
  if (pinned || state.draft.gpu_pinned) state.draft.gpu_pinned = pinned;
  state.draft.e_cores_only = $("cfgECoresOnly").checked;
  state.draft.upscale_mode = radioValue("cfgUpscaleMode") || "ai";
  state.draft.compute_mode = $("cfgComputeMode").value;
  state.draft.include_camos = $("cfgIncludeCamos").checked;
  state.draft.defaults = {
    tank_am_scale: Number(radioValue("cfgDefTankAm")) || 4,
    tank_anm_scale: Number(radioValue("cfgDefTankAnm")) || 2,
    camo_scale: Number(radioValue("cfgDefCamoScale")) || 4,
  };
  // Older configs have no attachment_scale; the default 2 is only written once it was saved or changed.
  const attachmentScale = Number(radioValue("cfgDefAttachmentScale")) || 2;
  if (attachmentScale !== 2 || state.savedConfig?.defaults?.attachment_scale != null) {
    state.draft.defaults.attachment_scale = attachmentScale;
  }
  if (storagePathsChanged() || state.draft.paths) {
    state.draft.paths = collectStoragePaths();
  }
  if (state.camoScaleOverride == null) {
    state.camoScale = state.draft.defaults.camo_scale;
  }
  renderCurrentAttachmentSelections();  // sizes and "Unsaved" follow the 3D attachment detail
  if (prevDefs.tank_am_scale !== state.draft.defaults.tank_am_scale
      || prevDefs.tank_anm_scale !== state.draft.defaults.tank_anm_scale) {
    for (const t of state.draft.tanks || []) {
      if (t.am_scale == null || t.anm_scale == null) {
        delete state.vehicleTextures[t.key];
      }
    }
  }
  renderGameFolderStatus();
  renderComputeNote();
  applyShadowDeps(false);
  updateCamoControls();
  if (state.savedCamoSelection === null) updateApplyArea();
}

// What the Advanced folder fields show under each path: where it is, how big it is, how much room is left.
function formatFolderMeta(u) {
  if (!u) return "";
  const parts = [];
  if (u.path) parts.push(`In use: ${u.path}`);
  if (u.is_link && u.realpath) parts.push(`→ ${u.realpath}`);
  parts.push(u.exists ? `${formatBytes(u.used_bytes)} in ${plural(u.file_count ?? 0, "file", "files")}` : "Not created yet");
  if (u.free_bytes != null) parts.push(`${formatBytes(u.free_bytes)} free${u.drive ? ` on ${u.drive}` : ""}`);
  return parts.join(" · ");
}

function renderStorage() {
  const st = state.storage;
  if (!st) return;
  const usage = st.usage || {};
  const defaults = st.defaults || {};

  if (defaults.cache_dir) $("cfgCacheDir").placeholder = defaults.cache_dir;
  if (defaults.out_dir) $("cfgOutDir").placeholder = defaults.out_dir;
  $("storageRootMeta").textContent = formatFolderMeta(usage.storage_root);
  $("cfgCacheDirMeta").textContent = formatFolderMeta(usage.cache_dir);
  $("cfgOutDirMeta").textContent = formatFolderMeta(usage.out_dir);

  const { rows, total } = storageRows(isLite ? { out_dir: usage?.out_dir } : usage);
  $("storageBar").innerHTML = rows.filter((r) => r.share > 0).map((r, i) =>
    `<span class="storage-seg storage-seg-${i}" style="width: ${r.share.toFixed(2)}%" title="${escapeHtml(`${r.label}: ${formatBytes(r.bytes)}`)}"></span>`).join("");
  $("storageBar").setAttribute("aria-label", rows.map((r) => `${r.label} ${formatBytes(r.bytes)}`).join(", ") || "Nothing stored yet");
  $("storageUsageList").innerHTML = rows.map((r) => `
    <tr>
      <th scope="row" title="${escapeHtml(r.realpath ? `${r.path} → ${r.realpath}` : r.path)}">${escapeHtml(r.label)}</th>
      <td class="check-value">${r.exists ? escapeHtml(formatBytes(r.bytes)) : "Empty"}</td>
      <td class="check-action"><button type="button" class="btn btn-secondary btn-xs" data-open-folder="${escapeHtml(r.key)}"${r.exists ? "" : " disabled"}>Open folder</button></td>
    </tr>`).join("") + (rows.length
      ? `<tr class="check-total"><th scope="row">Total</th><td class="check-value">${escapeHtml(formatBytes(total))}</td><td></td></tr>`
      : '<tr><td colspan="3" class="muted">Nothing to show.</td></tr>');
  const free = storageFree(usage);
  $("storageFree").textContent = free ? `${formatBytes(free.bytes)} free${free.drive ? ` on ${free.drive}` : ""}.` : "";

  if (!state.draft?.paths && st.config_paths) {
    const p = st.config_paths;
    $("cfgStorageRoot").value = p.storage_root || "";
    const custom = Boolean(p.custom_folders);
    $("cfgCustomFolders").checked = custom;
    $("customFoldersGroup").hidden = !custom;
    $("cfgCacheDir").value = p.cache_dir || "";
    $("cfgOutDir").value = p.out_dir || "";
  }
}

function storageUsageVisible() {
  return state.settingsSection === "storage" || (state.settingsSection === "advanced" && $("foldersFold").open);
}

let storageRequest = 0;
export async function loadStorage() {
  const request = ++storageRequest;
  try {
    const result = await apiFetch(storageUsageVisible() ? "/api/storage" : "/api/storage?usage=0");
    if (request !== storageRequest) return;
    state.storage = result;
    renderStorage();
  } catch (err) {
    if (request !== storageRequest) return;
    const tr = document.createElement("tr");
    const td = document.createElement("td");
    td.colSpan = 3;
    td.className = "muted";
    td.textContent = err?.message
      ? `Couldn't read the storage folders: ${err.message}`
      : "Couldn't read the storage folders.";
    tr.appendChild(td);
    $("storageUsageList").replaceChildren(tr);
  }
}

export function scheduleRefreshStorage() {
  clearTimeout(refreshStorageTimer);
  refreshStorageTimer = setTimeout(() => {
    refreshStorageTimer = null;
    if ($("panel-settings")?.classList.contains("active") && storageUsageVisible()) loadStorage();
  }, 150);
}

export function updateMaintenanceButtons() {
  const hasStale = Boolean(
    (state.staleVersions?.groups || []).some((g) => (Array.isArray(g.files) ? g.files.length : Number(g.files) || 0) > 0)
  );
  const hasUnused = Number(state.unusedCache?.unused_count || 0) > 0;
  $("btnCleanStaleVersions").disabled = state.jobRunning || !hasStale;
  $("btnPruneUnusedCache").disabled = state.jobRunning || !hasUnused;
  if ($("btnMoveStorage")) $("btnMoveStorage").disabled = Boolean(state.jobRunning);
  $("tankCacheList")?.querySelectorAll?.("[data-clear-tank]").forEach((btn) => {
    const hasFiles = Number(btn.dataset.tankFiles ?? (Number(btn.dataset.tankBytes) > 0 ? 1 : 0)) > 0;
    btn.disabled = Boolean(state.jobRunning) || !hasFiles || btn.dataset.clearing === "1";
  });
  const clearSoldBtn = $("btnClearSoldCache");
  if (clearSoldBtn) {
    clearSoldBtn.disabled = Boolean(state.jobRunning) || !soldCacheRecoverable.length;
  }
}

// Move everything to a new storage folder. Unlike the folder fields in Advanced, this copies the files too.
async function moveStorage() {
  if (state.jobRunning) {
    toast("Wait for the running job to finish first.", "warn");
    return;
  }
  if (storagePathsChanged()) {
    toast("Apply or discard your folder changes in Advanced first.", "warn");
    return;
  }
  try {
    const picked = await apiFetch("/api/browse-folder", {
      method: "POST",
      body: JSON.stringify({ initial_dir: state.storage?.paths?.storage_root || "", title: "Choose where WOT G.I.M keeps its files" }),
    });
    if (picked.cancelled || !picked.path) return;
    const ok = await confirmDialog({
      title: "Move your files?",
      text: `Finished upscales, built packages and the AI model cache are copied to ${picked.path}, then the old copies are deleted. `
        + "A big cache can take a while, and the new drive needs enough free space. A folder that is a link keeps its original files. "
        + "Keep the app open until it's done.",
      action: "Move", danger: true,
    });
    if (!ok) return;
    const paths = { storage_root: picked.path, custom_folders: false, cache_dir: "", out_dir: "" };
    const res = await apiFetch("/api/storage/migrate", { method: "POST", body: JSON.stringify({ paths, move_files: true }) });
    if (res.config) {
      // Nothing needed copying: the new folder is already saved.
      commitSavedConfig(res.config, res.revision, null, computeConfigDiff(state.savedConfig, state.draft));
      renderAll();
      await loadStorage();
      toast("Storage folder changed. There was nothing to move.", "ok");
    } else {
      toast("Moving your files…", "ok");
    }
  } catch (err) {
    toast(err.status === 409 ? "Another job is already running." : `Couldn't move the files: ${err.message}`, "err");
  }
}

async function browseIntoInput(inputId, title, fallbackPath = "") {
  const input = $(inputId);
  try {
    const res = await apiFetch("/api/browse-folder", {
      method: "POST",
      body: JSON.stringify({ initial_dir: input.value.trim() || fallbackPath || "", title }),
    });
    if (!res.cancelled && res.path) {
      input.value = res.path;
      syncSettingsFormToDraft();
    }
  } catch (err) {
    toast(`Couldn't open the folder picker: ${err.message}`, "err");
  }
}

async function openFolderPath(path) {
  if (!path) {
    toast("There's no folder to open.", "warn");
    return;
  }
  try {
    await apiFetch("/api/open-folder", { method: "POST", body: JSON.stringify({ path }) });
  } catch (err) {
    toast(`Couldn't open the folder: ${err.message}`, "err");
  }
}

async function detectGameDirs() {
  const btn = $("btnDetectGameDirs");
  const box = $("detectedGameDirs");
  btn.disabled = true;
  try {
    const found = await apiFetch("/api/storage?usage=0&game_dirs=1");
    const dirs = found.detected_game_dirs || [];
    box.hidden = false;
    if (!dirs.length) {
      box.innerHTML = '<span class="muted">No World of Tanks folder was found.</span>';
      return;
    }
    box.innerHTML = `<span class="muted">Found:</span> ${dirs.map((item) => {
      const dirPath = typeof item === "string" ? item : (item.path || item.game_dir || "");
      const label = typeof item === "object" && item?.version ? `${dirPath} (v${item.version})` : dirPath;
      return `<button type="button" class="btn btn-secondary btn-xs" data-detected-game-dir="${escapeHtml(dirPath)}">${escapeHtml(label)}</button>`;
    }).join("")}`;
  } catch (err) {
    toast(`Couldn't look for the game: ${err.message}`, "err");
  } finally {
    btn.disabled = false;
  }
}

// ---- Clean up ----------------------------------------------------------------------------------------

function staleVersionTotals() {
  const groups = state.staleVersions?.groups || [];
  const count = (value) => (Array.isArray(value) ? value.length : Number(value) || 0);
  return {
    groups,
    files: groups.reduce((sum, g) => sum + count(g.files), 0),
    other: groups.reduce((sum, g) => sum + count(g.other_files), 0),
    versions: groups.map((g) => g.version || g.dir).filter(Boolean).join(", "),
  };
}

async function scanStaleVersions() {
  const btn = $("btnScanStaleVersions");
  const summary = $("staleVersionsSummary");
  btn.disabled = true;
  summary.textContent = "Looking…";
  try {
    state.staleVersions = await apiFetch("/api/maintenance/stale-versions");
    const t = staleVersionTotals();
    if (!t.files) {
      summary.textContent = "No old packages found.";
    } else {
      summary.textContent = `Found ${plural(t.files, "package", "packages")} for older game versions (${t.versions}).`
        + (t.other ? ` ${plural(t.other, "other file", "other files")} stay.` : "");
    }
  } catch (err) {
    summary.textContent = `Couldn't check: ${err.message}`;
  } finally {
    btn.disabled = false;
    updateMaintenanceButtons();
  }
}

async function cleanStaleVersions() {
  const t = staleVersionTotals();
  if (!t.files) return;
  if (!(await confirmDialog({
    title: "Remove old packages?",
    text: `This deletes ${plural(t.files, "WOT G.I.M package", "WOT G.I.M packages")} from the mods ${t.groups.length === 1 ? "folder" : "folders"} `
      + `of older game versions (${t.versions}). Other mods stay, and a folder left empty is removed too. World of Tanks must be closed.`,
    action: "Remove", danger: true,
  }))) return;
  const cleanBtn = $("btnCleanStaleVersions");
  const scanBtn = $("btnScanStaleVersions");
  cleanBtn.disabled = true;
  scanBtn.disabled = true;
  try {
    const res = await apiFetch("/api/maintenance/clean-stale-versions", { method: "POST", body: JSON.stringify({}) });
    const removed = Array.isArray(res.removed) ? res.removed.length : (Number(res.removed) || 0);
    const errors = res.errors || [];
    state.staleVersions = null;
    $("staleVersionsSummary").textContent = `Removed ${plural(removed, "package", "packages")}.`
      + (errors.length ? ` ${plural(errors.length, "package", "packages")} couldn't be removed.` : "");
    toast(errors.length ? `Removed ${removed}, but ${errors.length} couldn't be removed.` : `Removed ${plural(removed, "old package", "old packages")}.`,
      errors.length ? "warn" : "ok");
    await Promise.all([loadStorage(), refreshStatus()]);
  } catch (err) {
    toast(`Couldn't remove the old packages: ${err.message}`, "err");
  } finally {
    scanBtn.disabled = false;
    updateMaintenanceButtons();
  }
}

async function scanUnusedCache() {
  const btn = $("btnScanUnusedCache");
  const summary = $("unusedCacheSummary");
  btn.disabled = true;
  summary.textContent = "Looking…";
  try {
    const data = await apiFetch("/api/maintenance/unused-cache");
    state.unusedCache = data;
    const unusedCount = Number(data.unused_count || 0);
    const note = (data.warnings || []).length ? " Some files couldn't be checked, so they are kept." : "";
    summary.textContent = unusedCount === 0
      ? `Nothing to delete. ${formatBytes(data.live_bytes)} is in use.${note}`
      : `${plural(unusedCount, "finished upscale", "finished upscales")} (${formatBytes(data.unused_bytes)}) can go. ${formatBytes(data.live_bytes)} is in use.${note}`;
  } catch (err) {
    summary.textContent = `Couldn't check: ${err.message}`;
  } finally {
    btn.disabled = false;
    updateMaintenanceButtons();
  }
}

async function pruneUnusedCache() {
  const unusedCount = Number(state.unusedCache?.unused_count || 0);
  const unusedBytes = Number(state.unusedCache?.unused_bytes || 0);
  if (!unusedCount) return;
  if (!(await confirmDialog({
    title: "Delete finished upscales?",
    text: `This deletes ${plural(unusedCount, "finished upscale", "finished upscales")} (${formatBytes(unusedBytes)}) that none of your tanks, `
      + "camouflages or 3D attachments use. What they use stays. If you add them again later, they have to be made again, which can take hours.",
    action: "Delete", danger: true,
  }))) return;
  const pruneBtn = $("btnPruneUnusedCache");
  const scanBtn = $("btnScanUnusedCache");
  pruneBtn.disabled = true;
  scanBtn.disabled = true;
  try {
    const res = await apiFetch("/api/maintenance/prune-unused-cache", { method: "POST", body: JSON.stringify({}) });
    const removedCount = Number(res.removed_count || 0);
    const removedBytes = Number(res.removed_bytes || 0);
    const errors = res.errors || [];
    state.unusedCache = null;
    $("unusedCacheSummary").textContent = `Deleted ${plural(removedCount, "finished upscale", "finished upscales")} (${formatBytes(removedBytes)}).`
      + (errors.length ? ` ${plural(errors.length, "file", "files")} couldn't be deleted.` : "");
    toast(errors.length ? `Deleted ${removedCount}, but ${errors.length} couldn't be deleted.` : `Deleted ${plural(removedCount, "finished upscale", "finished upscales")} (${formatBytes(removedBytes)}).`,
      errors.length ? "warn" : "ok");
    await loadStorage();
  } catch (err) {
    toast(`Couldn't delete the finished upscales: ${err.message}`, "err");
  } finally {
    scanBtn.disabled = false;
    updateMaintenanceButtons();
  }
}

// ---- Finished upscales per tank ----------------------------------------------------------------------

let soldCacheRecoverable = [];
let soldCacheStale = false;

async function scanTankCache() {
  const btn = $("btnScanTankCache");
  btn.disabled = true;
  $("tankCacheSummary").textContent = "Looking…";
  try {
    const data = await apiFetch("/api/storage/tanks");
    const entries = new Map((state.config?.tanks || []).map((t) => [t.key, t]));
    const rows = tankCacheRows(data.tanks, (key) => (entries.has(key) ? tankInfo(entries.get(key), state.vehicleFacts).name : ""));
    const total = rows.reduce((sum, r) => sum + r.bytes, 0);
    const note = (data.warnings || []).length ? " Some files couldn't be checked, so they are kept." : "";
    $("tankCacheSummary").textContent = rows.length
      ? `${formatBytes(total)} belongs to one tank alone.${note}` : `No tanks yet.${note}`;

    const sold = soldVehicleCacheSummary(rows, state.config?.tanks, state.accounts);
    const soldSet = new Set(sold.soldKeys);
    soldCacheRecoverable = sold.recoverable;
    soldCacheStale = sold.stale;
    const soldSummary = $("soldCacheSummary");
    const clearSoldBtn = $("btnClearSoldCache");
    if (soldSummary) {
      if (sold.status === "unknown") {
        soldSummary.textContent = "Sync your EU Garage to detect vehicles no longer in your garage.";
        soldSummary.hidden = !rows.length;
      } else if (sold.recoverable.length > 0) {
        const staleWarn = sold.stale ? " Snapshot is older than 90 days; sync again before clearing." : "";
        soldSummary.textContent = `${plural(sold.recoverable.length, "vehicle", "vehicles")} not in your active EU Garage hold ${formatBytes(sold.totalBytes)} of exclusive upscales. Shared files stay.${staleWarn}`;
        soldSummary.hidden = false;
      } else {
        soldSummary.textContent = sold.stale
          ? "Snapshot is older than 90 days; sync again to check not-in-garage storage."
          : "No finished upscales belong only to vehicles outside your active EU Garage.";
        soldSummary.hidden = !rows.length;
      }
    }
    if (clearSoldBtn) {
      clearSoldBtn.hidden = sold.recoverable.length === 0;
      clearSoldBtn.disabled = Boolean(state.jobRunning) || sold.recoverable.length === 0;
      clearSoldBtn.textContent = sold.recoverable.length
        ? `Clear ${plural(sold.recoverable.length, "not-in-garage tank", "not-in-garage tanks")}…`
        : "Clear not-in-garage…";
    }

    $("tankCacheList").innerHTML = rows.map((r) => `
    <tr>
      <th scope="row">${escapeHtml(r.name)}</th>
      <td class="check-value" title="${escapeHtml(plural(r.files, "file", "files") + (r.shared ? `, ${r.shared} shared and kept` : ""))}">${soldSet.has(r.key) ? '<span class="tank-ownership-tag">Not in garage</span> ' : ""}${r.files ? escapeHtml(formatBytes(r.bytes)) : "None"}</td>
      <td class="check-action"><button type="button" class="btn btn-danger-ghost btn-xs" data-clear-tank="${escapeHtml(r.key)}"
        data-tank-name="${escapeHtml(r.name)}" data-tank-bytes="${r.bytes}" data-tank-files="${r.files}"${r.files && !state.jobRunning ? "" : " disabled"}>Delete…</button></td>
    </tr>`).join("");
    $("tankCacheTable").hidden = !rows.length;
  } catch (err) {
    soldCacheRecoverable = [];
    soldCacheStale = false;
    if ($("soldCacheSummary")) {
      $("soldCacheSummary").textContent = "";
      $("soldCacheSummary").hidden = true;
    }
    if ($("btnClearSoldCache")) {
      $("btnClearSoldCache").hidden = true;
      $("btnClearSoldCache").disabled = true;
    }
    $("tankCacheSummary").textContent = `Couldn't check: ${err.message}`;
  } finally {
    btn.disabled = false;
  }
}

async function clearSoldTankCaches() {
  if (state.jobRunning) {
    toast("Wait for the running job to finish first.", "warn");
    return;
  }
  const targets = soldCacheRecoverable.slice();
  if (!targets.length) return;
  const totalBytes = targets.reduce((sum, r) => sum + r.bytes, 0);
  const staleWarn = soldCacheStale ? " Warning: your EU Garage snapshot is older than 90 days." : "";
  if (!(await confirmDialog({
    title: `Clear upscales for ${plural(targets.length, "vehicle", "vehicles")} not in garage?`,
    text: `This deletes ${formatBytes(totalBytes)} of exclusive finished upscales for ${targets.map((r) => r.name).join(", ")}. `
      + "Shared files, your config list, and installed game packages are not touched. If you add these vehicles back later, "
      + `they must be upscaled again, which can take hours.${staleWarn}`,
    action: "Clear", danger: true,
  }))) return;
  if (state.jobRunning) {
    toast("Wait for the running job to finish first.", "warn");
    return;
  }
  const btn = $("btnClearSoldCache");
  const scanBtn = $("btnScanTankCache");
  if (btn) btn.disabled = true;
  if (scanBtn) scanBtn.disabled = true;
  let clearedCount = 0;
  let clearedFiles = 0;
  let clearedBytes = 0;
  let failedErr = "";
  try {
    for (const r of targets) {
      const res = await apiFetch("/api/storage/tanks/clear", { method: "POST", body: JSON.stringify({ tank: r.key }) });
      clearedCount += 1;
      clearedFiles += Number(res.deleted_files || 0);
      clearedBytes += Number(res.deleted_bytes || 0);
      if ((res.errors || []).length) {
        failedErr = `${plural(res.errors.length, "file", "files")} on ${r.name} couldn't be deleted.`;
        break;
      }
    }
    toast(failedErr
      ? `Cleared ${clearedCount} of ${targets.length} tanks (${formatBytes(clearedBytes)}). ${failedErr}`
      : `Cleared ${plural(clearedFiles, "finished upscale", "finished upscales")} (${formatBytes(clearedBytes)}) across ${plural(clearedCount, "vehicle", "vehicles")}.`,
    failedErr ? "warn" : "ok");
  } catch (err) {
    toast(`Stopped after ${clearedCount} of ${targets.length} tanks: ${err.message}`, "err");
  } finally {
    if (scanBtn) scanBtn.disabled = false;
    state.unusedCache = null;
    await Promise.all([scanTankCache(), loadStorage()]);
    updateMaintenanceButtons();
  }
}

async function clearTankCache(btn) {
  if (state.jobRunning || btn.disabled) {
    if (state.jobRunning) toast("Wait for the running job to finish first.", "warn");
    return;
  }
  const name = btn.dataset.tankName;
  if (!(await confirmDialog({
    title: `Delete the finished upscales of ${name}?`,
    text: `This deletes ${formatBytes(Number(btn.dataset.tankBytes))} of finished upscales that only ${name} uses. Files other tanks use stay. `
      + "Its package in the game is not touched, but its next build has to make them again, which can take hours.",
    action: "Delete", danger: true,
  }))) return;
  btn.dataset.clearing = "1";
  btn.disabled = true;
  try {
    const res = await apiFetch("/api/storage/tanks/clear", { method: "POST", body: JSON.stringify({ tank: btn.dataset.clearTank }) });
    const errors = res.errors || [];
    toast(errors.length
      ? `Deleted ${res.deleted_files}, but ${plural(errors.length, "file", "files")} couldn't be deleted.`
      : `Deleted ${plural(res.deleted_files, "finished upscale", "finished upscales")} (${formatBytes(res.deleted_bytes)}).`,
    errors.length ? "warn" : "ok");
  } catch (err) {
    toast(err.status === 409 ? "Another job is running. Try again when it's done." : `Couldn't delete them: ${err.message}`, "err");
  } finally {
    delete btn.dataset.clearing;
    updateMaintenanceButtons();
  }
  state.unusedCache = null;
  await Promise.all([scanTankCache(), loadStorage()]);
}

// ---- Diagnostics -------------------------------------------------------------------------------------

export async function exportDiagnostics() {
  const btn = $("btnExportDiagnostics");
  btn.disabled = true;
  $("diagExportResult").textContent = "Collecting the logs and checking the installation…";
  try {
    const res = await apiFetch("/api/diagnostics/export", { method: "POST", body: JSON.stringify({}) });
    state.diagnosticsZip = res.path;
    const missing = (res.missing || []).length ? ` Not found: ${res.missing.join(", ")}.` : "";
    $("diagExportResult").textContent = `Saved ${res.path}.${missing}`;
    $("btnOpenDiagnostics").hidden = false;
    $("diagExportResult").scrollIntoView?.({ block: "nearest" });
  } catch (err) {
    $("diagExportResult").textContent = `Couldn't export: ${err.message}`;
  } finally {
    btn.disabled = false;
  }
}

// ---- Wiring ------------------------------------------------------------------------------------------

export function bindSettings() {
  $("foldersFold").addEventListener("toggle", () => {
    if (state.page === "settings" && $("foldersFold").open) loadStorage();
  });
  const nav = $("settingsNav");
  const mql = window.matchMedia?.("(max-width: 900px)");
  if (mql) {
    const syncOrientation = () => nav.setAttribute("aria-orientation", mql.matches ? "horizontal" : "vertical");
    syncOrientation();
    mql.addEventListener?.("change", syncOrientation);
  }
  nav.addEventListener("click", (e) => {
    const tab = e.target.closest("[data-settings-section]");
    if (tab) showSettingsSection(tab.dataset.settingsSection);
  });
  nav.addEventListener("keydown", (e) => {
    const target = nextSettingsSection(state.settingsSection, e.key);
    if (!target || !e.target.closest("[data-settings-section]")) return;
    e.preventDefault();
    showSettingsSection(target, { focus: true });
  });

  const onSettingsEdit = (e) => {
    if (["cfgDeveloperMode", "shDiagnosticLogs"].includes(e.target.id) || e.target.name === "accent") return;
    if (e.target.matches("input, select")) {
      if (e.target.id === "cfgCustomFolders") $("customFoldersGroup").hidden = !e.target.checked;
      syncSettingsFormToDraft();
    }
  };
  $("settingsForm").addEventListener("input", onSettingsEdit);
  $("settingsForm").addEventListener("change", onSettingsEdit);

  $("btnBrowseGameDir").addEventListener("click", () => browseIntoInput("cfgGameDir", "Choose the World of Tanks folder"));
  $("btnOpenGameDir").addEventListener("click", () => openFolderPath($("cfgGameDir").value.trim()));
  $("btnDetectGameDirs").addEventListener("click", detectGameDirs);
  $("detectedGameDirs").addEventListener("click", (e) => {
    const btn = e.target.closest("[data-detected-game-dir]");
    if (!btn) return;
    $("cfgGameDir").value = btn.dataset.detectedGameDir;
    $("detectedGameDirs").hidden = true;
    syncSettingsFormToDraft();
  });

  $("btnBrowseStorageRoot").addEventListener("click", () => browseIntoInput("cfgStorageRoot", "Choose the storage folder", state.storage?.paths?.storage_root));
  $("btnOpenStorageRoot").addEventListener("click", () => openFolderPath($("cfgStorageRoot").value.trim() || state.storage?.paths?.storage_root || state.storage?.usage?.storage_root?.path));
  $("btnResetStoragePaths").addEventListener("click", () => {
    $("cfgStorageRoot").value = "";
    $("cfgCustomFolders").checked = false;
    $("customFoldersGroup").hidden = true;
    $("cfgCacheDir").value = "";
    $("cfgOutDir").value = "";
    syncSettingsFormToDraft();
  });
  for (const [name, key, title] of [["CacheDir", "cache_dir", "finished upscales"], ["OutDir", "out_dir", "built packages"]]) {
    const fallback = () => state.storage?.paths?.[key] || state.storage?.defaults?.[key];
    $(`btnBrowse${name}`).addEventListener("click", () => browseIntoInput(`cfg${name}`, `Choose the folder for ${title}`, fallback()));
    $(`btnOpen${name}`).addEventListener("click", () => openFolderPath($(`cfg${name}`).value.trim() || fallback()));
  }

  $("btnMoveStorage").addEventListener("click", moveStorage);
  $("storageUsageList").addEventListener("click", (e) => {
    const btn = e.target.closest("[data-open-folder]");
    if (btn) openFolderPath(state.storage?.usage?.[btn.dataset.openFolder]?.path);
  });
  $("btnScanStaleVersions").addEventListener("click", scanStaleVersions);
  $("btnCleanStaleVersions").addEventListener("click", cleanStaleVersions);
  $("btnScanUnusedCache").addEventListener("click", scanUnusedCache);
  $("btnPruneUnusedCache").addEventListener("click", pruneUnusedCache);
  $("btnScanTankCache").addEventListener("click", scanTankCache);
  $("btnClearSoldCache")?.addEventListener("click", clearSoldTankCaches);
  $("btnApplyHardwareRec")?.addEventListener("click", applyHardwareRecommendation);
  $("tankCacheList").addEventListener("click", (e) => {
    const btn = e.target.closest("[data-clear-tank]");
    if (btn) clearTankCache(btn);
  });
  $("btnExportDiagnostics").addEventListener("click", exportDiagnostics);
  $("btnOpenDiagnostics").addEventListener("click", () => openFolderPath(state.diagnosticsZip?.replace(/[\\/][^\\/]*$/, "")));
  $("btnOpenDataDir").addEventListener("click", () => openFolderPath(state.setup?.data_dir));

  $("btnSetupRecheck").addEventListener("click", () => {
    state.setupNote = "";
    loadSetup();
  });
  $("btnSetupInstall").addEventListener("click", () => runSetupSteps());
  $("panel-settings").addEventListener("click", (e) => {
    const btn = e.target.closest("[data-setup-action]");
    if (!btn) return;
    const action = btn.dataset.setupAction;
    if (action === "set-game-dir") {
      showSettingsSection("game");
      $("cfgGameDir").scrollIntoView({ block: "center" });
      $("cfgGameDir").focus();
      return;
    }
    const item = (state.setup?.items || []).find((i) => i.action === action);
    triggerAction("/api/setup/run", { action }, item?.action_label || "Setup");
  });
}
