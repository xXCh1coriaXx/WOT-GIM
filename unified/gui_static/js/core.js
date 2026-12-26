import { handleAutomationSSE, renderAccountsUI, renderAutomationSettings } from "./accounts.js";
import { $, MAX_LOG_LINES, state, toast } from "./state.js";
import { apiFetch } from "./api.js";
import { currentJob, isRealFailure, jobPartName } from "./apply.js";
import { tankInfo } from "./tanks.js";
import {
  openConfigConflictDialog, renderActivityQueue, renderHeader, setJobRunning, updateApplyArea,
  updateBuildingBadges,
} from "./draft.js";
import { pollGameRunning, renderApplyArea, resolveDoneWaiters, setDrawerOpen, showVerifyResults } from "./shell.js";
import { renderMyTanks } from "./dashboard.js";
import {
  camoSelectionChanged, loadActiveVehicleTextures, renderAttachmentPackage, renderCamoCatalog,
  renderCatalogPage, renderVehicleHeader, savedTexturePaths,
} from "./vehicles.js";
import { renderShadows } from "./shadows.js";
import { renderReplayCamStatus } from "./replays.js";
import { loadSetup, normPathStr, renderSettingsAndGit, scheduleRefreshStorage } from "./settings.js";

let refreshStatusTimer = null;
let saveInFlight = null;
let camoLoadPromise = null;
let camoLoadGeneration = 0;
let camoGeneration = 0;
let lastActionInfo = null;

function cloneConfig(obj) {
  return JSON.parse(JSON.stringify(obj));
}

function arraysEqual(a, b) {
  return Array.isArray(a) && Array.isArray(b) && a.length === b.length && a.every((v, i) => v === b[i]);
}

function sortedStrings(arr) {
  return [...(arr || [])].sort();
}

export function defaultScalesFor(cfg) {
  const d = cfg?.defaults || {};
  return {
    tank_am_scale: Number(d.tank_am_scale) || 4,
    tank_anm_scale: Number(d.tank_anm_scale) || 2,
    camo_scale: Number(d.camo_scale) || 4,
    attachment_scale: Number(d.attachment_scale) || 2,
  };
}

export function defaultScales() {
  return defaultScalesFor(state.config);
}

export function storagePathsDiffers(a, b) {
  if (!a || !b) return false;
  if (Boolean(a.custom_folders) !== Boolean(b.custom_folders)) return true;
  if (normPathStr(a.storage_root) !== normPathStr(b.storage_root)) return true;
  if (!a.custom_folders && !b.custom_folders) return false;
  return (
    normPathStr(a.cache_dir) !== normPathStr(b.cache_dir) ||
    normPathStr(a.out_dir) !== normPathStr(b.out_dir)
  );
}

export function syncCamoDraftFromSelection() {
  if (!state.draft) return;
  const presets = state.savedCamoSelection;
  const matchesPresets = state.savedConfig?.camo_textures === undefined
    && state.camoCatalogLoaded && presets?.size === state.camoSelection.size
    && [...state.camoSelection].every((e) => presets.has(e));
  if (matchesPresets) delete state.draft.camo_textures;
  else state.draft.camo_textures = [...state.camoSelection].sort();
  if (state.camoScaleOverride == null) delete state.draft.camo_scale;
  else state.draft.camo_scale = state.camoScaleOverride;
  updateApplyArea();
}

export function tankEffectiveScales(tank) {
  const defs = defaultScales();
  const amOverride = tank && (tank.am_scale === 2 || tank.am_scale === 4) ? tank.am_scale : null;
  const anmOverride = tank && (tank.anm_scale === 1 || tank.anm_scale === 2 || tank.anm_scale === 4) ? tank.anm_scale : null;
  return {
    amOverride,
    anmOverride,
    amScale: amOverride ?? defs.tank_am_scale,
    anmScale: anmOverride ?? defs.tank_anm_scale,
  };
}

function syncCamoMirrorsFromConfig() {
  const saved = state.savedConfig || {};
  const cfg = state.config || {};
  const defaultSelection = state.camoCatalogLoaded ? state.savedCamoSelection : [];
  state.savedCamoSelection = new Set(saved.camo_textures ?? defaultSelection);
  state.camoSelection = new Set(cfg.camo_textures ?? defaultSelection);
  state.savedCamoScaleOverride = saved.camo_scale ?? null;
  state.camoScaleOverride = cfg.camo_scale ?? null;
  state.savedCamoScale = state.savedCamoScaleOverride ?? saved.defaults?.camo_scale ?? 4;
  state.camoScale = state.camoScaleOverride ?? cfg.defaults?.camo_scale ?? 4;
}

export function commitSavedConfig(cfg, revision, availableModels = null, pending = null) {
  const previous = state.savedConfig;
  if (previous && (previous.game_dir !== cfg.game_dir
      || (Array.isArray(previous.camo_textures) && !Array.isArray(cfg.camo_textures)))) {
    camoGeneration += 1;
    state.camoCatalog = [];
    state.camoCatalogLoaded = false;
    state.camoCatalogError = "";
  }
  if (previous && previous.game_dir !== cfg.game_dir) {
    state.replayLab = null;
  }
  state.savedConfig = cloneConfig(cfg);
  state.draft = pending?.hasChanges ? applyDiffOnto(cfg, pending, state.draft) : cloneConfig(cfg);
  state.config = state.draft;
  if (revision !== undefined && revision !== null) state.configRevision = revision;
  if (availableModels) state.availableModels = availableModels;
  syncCamoMirrorsFromConfig();
}

export function computeConfigDiff(saved, draft) {
  const dirtyTabs = { vehicles: false, shadows: false, replays: false, settings: false };
  const payload = {
    base_revision: state.configRevision,
    patch: {},
    tanks_patch: {},
    tanks_add: [],
    tanks_remove: [],
  };
  const items = [];
  if (!saved || !draft) {
    return { hasChanges: false, items, dirtyTabs, payload };
  }

  const scalarKeys = [
    ["game_dir", "settings", "Game folder"],
    ["profile", "settings", "Video memory"],
    ["gpu_id", "settings", "Graphics card"],
    ["gpu_pinned", "settings", "Graphics card"],
    ["e_cores_only", "settings", "Efficient cores only"],
    ["upscale_mode", "settings", "Upscaling mode"],
    ["compute_mode", "settings", "Upscaling hardware"],
    ["include_camos", "vehicles", "Camouflages in game"],
    ["camo_mark_badges", "vehicles", "Camouflage size labels"],
    ["camo_scale", "vehicles", "Camouflage detail"],
  ];
  for (const [key, tab, label] of scalarKeys) {
    const sv = saved[key];
    const dv = draft[key];
    if (sv !== dv) {
      payload.patch[key] = dv === undefined ? null : dv;
      dirtyTabs[tab] = true;
      if (!items.includes(label)) items.push(label);
    }
  }

  // Omitted replay_cam_enabled defaults to true
  const sReplay = saved.replay_cam_enabled !== false;
  const dReplay = draft.replay_cam_enabled !== false;
  if (sReplay !== dReplay) {
    payload.patch.replay_cam_enabled = dReplay;
    dirtyTabs.replays = true;
    items.push("Camera Studio");
  }

  const sortedDraftCamos = sortedStrings(draft.camo_textures);
  if ((saved.camo_textures === undefined) !== (draft.camo_textures === undefined)
      || !arraysEqual(sortedStrings(saved.camo_textures), sortedDraftCamos)) {
    payload.patch.camo_textures = sortedDraftCamos;
    dirtyTabs.vehicles = true;
    items.push("Camouflages");
  }
  if (!arraysEqual(saved.attachment_ids || [], draft.attachment_ids || [])) {
    payload.patch.attachment_ids = [...(draft.attachment_ids || [])];
    dirtyTabs.vehicles = true;
    items.push("3D attachments");
  }

  for (const [section, tab, label] of [
    ["defaults", "settings", "Default detail"],
    ["paths", "settings", "Storage folders"],
    ["shadows", "shadows", "Graphics options"],
    ["ui", "settings", "App settings"],
    ["automation", "settings", "Automation"],
  ]) {
    const sObj = saved[section] || {};
    const dObj = draft[section] || {};
    const keys = new Set([...Object.keys(sObj), ...Object.keys(dObj)]);
    const secPatch = {};
    for (const k of keys) {
      if (JSON.stringify(sObj[k]) !== JSON.stringify(dObj[k])) {
        secPatch[k] = dObj[k] === undefined ? null : cloneConfig(dObj[k]);
      }
    }
    if (Object.keys(secPatch).length > 0) {
      payload.patch[section] = secPatch;
      dirtyTabs[tab] = true;
      items.push(label);
    }
  }

  const sTanks = saved.tanks || [];
  const dTanks = draft.tanks || [];
  const sMap = new Map(sTanks.map((t) => [t.key, t]));
  const dMap = new Map(dTanks.map((t) => [t.key, t]));
  for (const [key, dt] of dMap) {
    const st = sMap.get(key);
    if (!st) {
      payload.tanks_add.push(cloneConfig(dt));
      dirtyTabs.vehicles = true;
      items.push(`Add ${tankInfo(dt, state.vehicleFacts).name}`);
    } else {
      const tp = {};
      const tKeys = new Set([...Object.keys(st), ...Object.keys(dt)]);
      for (const tk of tKeys) {
        if (tk === "mark_badges" && Boolean(st[tk]) === Boolean(dt[tk])) continue;
        if (JSON.stringify(st[tk]) !== JSON.stringify(dt[tk])) {
          tp[tk] = dt[tk] === undefined ? null : cloneConfig(dt[tk]);
        }
      }
      if (Object.keys(tp).length > 0) {
        payload.tanks_patch[key] = tp;
        dirtyTabs.vehicles = true;
        items.push(tankInfo(dt, state.vehicleFacts).name);
      }
    }
  }
  for (const [key, st] of sMap) {
    if (!dMap.has(key)) {
      payload.tanks_remove.push(key);
      dirtyTabs.vehicles = true;
      items.push(`Remove ${tankInfo(st, state.vehicleFacts).name}`);
    }
  }

  const hasChanges = items.length > 0;
  return { hasChanges, items, dirtyTabs, payload };
}

function applyDiffOnto(targetCfg, diff, editedDraft = null) {
  const out = cloneConfig(targetCfg);
  const p = diff?.payload || diff || {};
  const patch = p.patch || {};
  for (const [k, v] of Object.entries(patch)) {
    if (k === "defaults" || k === "paths" || k === "shadows" || k === "ui" || k === "automation") {
      out[k] = { ...(out[k] || {}) };
      for (const [sk, sv] of Object.entries(v || {})) {
        if (sv === null) delete out[k][sk];
        else out[k][sk] = cloneConfig(sv);
      }
    } else if (v === null) {
      delete out[k];
    } else {
      out[k] = cloneConfig(v);
    }
  }
  const removeSet = new Set(p.tanks_remove || []);
  let tanks = (out.tanks || []).filter((t) => !removeSet.has(t.key));
  const tpMap = p.tanks_patch || {};
  tanks = tanks.map((t) => {
    const tp = tpMap[t.key];
    if (!tp) return t;
    const nt = { ...t };
    for (const [tk, tv] of Object.entries(tp)) {
      if (tv === null) delete nt[tk];
      else nt[tk] = cloneConfig(tv);
    }
    return nt;
  });
  for (const added of p.tanks_add || []) {
    if (!tanks.some((t) => t.key === added.key)) tanks.push(cloneConfig(added));
  }
  // A concurrent save may have removed a vehicle that was edited locally.
  for (const tank of editedDraft?.tanks || []) {
    if (Object.hasOwn(tpMap, tank.key) && !tanks.some((t) => t.key === tank.key)) {
      tanks.push(cloneConfig(tank));
    }
  }
  out.tanks = tanks;
  return out;
}

export async function flushUnsavedEdits() {
  if (saveInFlight) return saveInFlight;
  const base = state.savedConfig;
  if (!computeConfigDiff(base, state.draft).hasChanges) return true;
  state.savingAll = true;
  updateApplyArea();

  async function save(overwrite = null) {
    const submitted = cloneConfig(state.draft);
    const diff = computeConfigDiff(base, submitted);
    if (overwrite) {
      // A vehicle another writer removed is restored whole; a field patch has nothing to land on.
      const onServer = new Set((overwrite.server_config.tanks || []).map((t) => t.key));
      for (const key of Object.keys(diff.payload.tanks_patch)) {
        if (onServer.has(key)) continue;
        const full = (submitted.tanks || []).find((t) => t.key === key);
        if (!full) continue; // left as a patch, so the server reports the conflict instead of dropping it
        delete diff.payload.tanks_patch[key];
        diff.payload.tanks_add.push(full);
      }
    }
    try {
      const body = { ...diff.payload, base };
      if (overwrite) {
        body.force = true;
        body.base_revision = overwrite.server_revision;
      }
      const res = await apiFetch("/api/config", { method: "PATCH", body });
      const pending = computeConfigDiff(submitted, state.draft);
      commitSavedConfig(res.config, res.revision, res.available_models, pending);
      renderAll();
      refreshActiveSubpages();
      scheduleRefreshStatus();
      return true;
    } catch (err) {
      if (err.status === 409 && err.data?.code === "config_conflict") {
        if (overwrite) {
          // The overwrite itself conflicted (the file changed again): report it instead of asking again.
          toast("Your settings changed again while saving. Review them and save again.", "err");
          return false;
        }
        const serverCfg = err.data.server_config;
        const serverRev = err.data.server_revision;
        const choice = await openConfigConflictDialog(err.data.conflicts || []);
        if (choice === "reload" && serverCfg) {
          state.vehicleTextures = {};
          commitSavedConfig(serverCfg, serverRev, null);
          renderAll();
          refreshActiveSubpages();
          const ae = document.activeElement;
          const hidden = !ae || ae === document.body || ae.disabled
            || (typeof ae.getClientRects === "function" && ae.getClientRects().length === 0);
          if (hidden) $(`tab-${state.page}`)?.focus?.();
          return false;
        }
        if (choice === "keep") {
          if (serverCfg) {
            const pending = computeConfigDiff(base, state.draft);
            commitSavedConfig(serverCfg, serverRev, null, pending);
            renderAll();
            refreshActiveSubpages();
          }
          return false;
        }
        if (choice === "overwrite" && serverCfg && serverRev) return save(err.data);
        return false;
      }
      toast(err.message || "Couldn't save your settings.", "err");
      return false;
    }
  }

  saveInFlight = save().finally(() => {
    state.savingAll = false;
    saveInFlight = null;
    updateApplyArea();
  });
  return saveInFlight;
}

// Saves until nothing is left unsaved: an edit made during a save is not in that save.
export async function flushBeforeReload(maxPasses = 3) {
  for (let pass = 0; pass < maxPasses; pass += 1) {
    if (!(await flushUnsavedEdits())) return false;
    if (!computeConfigDiff(state.savedConfig, state.draft).hasChanges) return true;
  }
  return false;
}

function refreshActiveSubpages() {
  if (state.page === "camos" || $("panel-camos")?.classList.contains("active")) {
    renderCamoCatalog();
  }
  if (state.page === "vehicles" || $("panel-vehicles")?.classList.contains("active")) {
    if (state.vehicleView === "catalog" || ($("vehiclesCatalog") && !$("vehiclesCatalog").hidden)) {
      renderCatalogPage();
    } else if (state.activeVehicle) {
      loadActiveVehicleTextures(state.activeVehicle, { force: true });
    }
  }
}

export function discardUnsavedEdits() {
  if (!state.savedConfig) return;
  state.draft = cloneConfig(state.savedConfig);
  state.config = state.draft;
  state.lastOutcome = null;
  state.vehicleTextures = {};
  syncCamoMirrorsFromConfig();
  renderAll();
  refreshActiveSubpages();
}

export async function loadCamoCatalog(rescan = false) {
  if (camoLoadPromise) {
    const pendingGeneration = camoLoadGeneration;
    const result = await camoLoadPromise;
    if (pendingGeneration !== camoGeneration && (rescan || !state.camoCatalogLoaded)) {
      return loadCamoCatalog(rescan);
    }
    return result;
  }
  if (!rescan && state.camoCatalogLoaded) return true;
  camoLoadGeneration = camoGeneration;
  const requestGeneration = camoLoadGeneration;
  state.camoCatalogError = "";
  camoLoadPromise = (async () => {
    if ($("camoSummary")) $("camoSummary").textContent = "Scanning camouflage textures…";
    try {
      const data = await apiFetch(`/api/camo-textures${rescan ? "?rescan=1" : ""}`);
      if (requestGeneration !== camoGeneration) return false;
      const dirty = camoSelectionChanged();
      state.camoCatalog = data.textures || [];
      state.camoCatalogLoaded = true;
      state.camoCatalogError = "";
      state.savedCamoSelection = savedTexturePaths(data);
      state.savedCamoScale = data.scale;
      state.savedCamoScaleOverride = data.scale_override ?? null;
      if (!dirty) {
        state.camoSelection = new Set(state.savedCamoSelection);
        state.camoScale = data.scale;
        state.camoScaleOverride = state.savedCamoScaleOverride;
      }
      renderCamoCatalog();
      const tank = (state.config?.tanks || []).find((t) => t.key === state.activeVehicle);
      if (tank) renderVehicleHeader(tank);
      return true;
    } catch (err) {
      if (requestGeneration === camoGeneration) state.camoCatalogError = err.message || "Unknown error";
      if ($("camoSummary")) $("camoSummary").textContent = `Camouflage catalog error: ${err.message}`;
      const list = $("vehGarageCamosList");
      if (list) list.textContent = `Could not load camouflage patterns: ${err.message}`;
      return false;
    }
  })();
  try {
    return await camoLoadPromise;
  } finally {
    camoLoadPromise = null;
  }
}

let pendingLog = [];

export function clearPendingLog() { pendingLog = []; }

export function flushPendingLog() {
  const lines = pendingLog;
  pendingLog = [];
  if (!lines.length) return;
  const tail = $("logTail");
  const fragment = document.createDocumentFragment();
  for (const [line, level] of lines) fragment.appendChild(logLine(line, level));
  appendLogNodes(tail, fragment);
}

function appendLog(line, level = "info") {
  if (state.drawerCollapsed || document.hidden) {
    pendingLog.push([line, level]);
    if (pendingLog.length > MAX_LOG_LINES) pendingLog.shift();
    return;
  }
  const tail = $("logTail");
  if (tail) appendLogNodes(tail, logLine(line, level));
}

function logLine(line, level) {
  const div = document.createElement("div");
  let cls = "log-info";
  if (level === "ok" || /\[OK\]|SUCCESS|PASS/i.test(line)) cls = "log-ok";
  else if (level === "warn" || /\[WARN\]|WARNING/i.test(line)) cls = "log-warn";
  else if (level === "err" || level === "error" || /\[ERR\]|ERROR|FAIL/i.test(line)) cls = "log-err";
  div.className = `log-line ${cls}`;
  div.textContent = line;
  return div;
}

function appendLogNodes(tail, nodes) {
  // Follow new lines only while the log is at its end, so reading older lines is not interrupted.
  const following = tail.scrollHeight - tail.scrollTop - tail.clientHeight < 24;
  tail.appendChild(nodes);
  while (tail.childElementCount > MAX_LOG_LINES) {
    tail.firstElementChild.remove();
  }
  if (following) tail.scrollTop = tail.scrollHeight;
}

let progressTimer = null;
function scheduleProgressRender() {
  if (document.hidden || progressTimer !== null) return;
  progressTimer = setTimeout(() => {
    progressTimer = null;
    if (!state.jobRunning || document.hidden) return;
    const runningCount = (state.jobs || []).filter((j) => j.status === "running").length;
    const queuedCount = (state.jobs || []).filter((j) => j.status === "queued").length;
    if ($("activityStatusText")) {
      $("activityStatusText").textContent = runningCount + queuedCount > 1
        ? `${runningCount} running · ${queuedCount} queued`
        : (jobPartName(currentJob(state.jobs)) || "Working…");
    }
    renderActivityQueue();
    updateBuildingBadges();
    renderApplyArea();
  }, 100);
}

export function connectSSE() {
  if (state.eventSource) state.eventSource.close();
  const es = new EventSource("/api/events");
  state.eventSource = es;

  es.onopen = () => {
    if ($("sseDot")) $("sseDot").className = state.jobRunning ? "status-dot running" : "status-dot connected";
  };

  es.onerror = () => {
    if ($("sseDot")) $("sseDot").className = "status-dot";
  };

  function acceptEvent(data) {
    if (typeof data.revision !== "number") return true;
    if (data.revision < state.eventRevision) return false;
    state.eventRevision = data.revision;
    return true;
  }

  function outcomeAction(jobs = state.jobs) {
    if (lastActionInfo?.action) return lastActionInfo;
    if ((jobs || []).some((j) => j.target?.startsWith("setup:"))) return { action: "setup" };
    if ((jobs || []).some((j) => j.label === "Removing everything")) return { action: "stock" };
    return null;
  }

  // The host's fast status checks for a signature marker. Verify compares
  // the actual recipe, so a routine status refresh cannot clear this result.
  function rememberCoreCheck(outcome) {
    const core = outcome?.checks?.find((check) => check.name === "Graphics pack");
    if (core) {
      state.verifiedCoreRepair = !core.ok && core.repair === "core_build"
        ? state.savedConfig?.game_dir : null;
    } else if (outcome?.ok && (["apply", "stock"].includes(outcome.action)
        || (outcome.action === "rebuild" && ["core", "all"].includes(outcome.target)))) {
      state.verifiedCoreRepair = null;
    }
  }

  let receivedState = false;
  es.addEventListener("state", (ev) => {
    let snapshot;
    try {
      snapshot = JSON.parse(ev.data);
    } catch {
      return;
    }
    state.eventRevision = -1;
    acceptEvent(snapshot);
    state.jobs = sanitizeJobs(snapshot.jobs, Boolean(snapshot.running));
    const watched = state.jobRunning;
    setJobRunning(snapshot.running);
    // The server remembers how the last run ended, so a failure survives a page reload.
    if (snapshot.running) {
      state.lastOutcome = null;
    } else if (snapshot.last_outcome) {
      const prevAction = state.lastOutcome?.revision === snapshot.last_outcome.revision && state.lastOutcome?.action
        ? { action: state.lastOutcome.action, ...(state.lastOutcome.target ? { target: state.lastOutcome.target } : {}), ...(state.lastOutcome.mark != null ? { mark: state.lastOutcome.mark } : {}) }
        : null;
      const inferred = prevAction || outcomeAction(snapshot.jobs);
      // "played" retires the just-applied message. It is kept for the same run, and set for a run this page never
      // watched: a window reopened from the tray is a new page, and the player may well have played since.
      const played = state.lastOutcome?.revision === snapshot.last_outcome.revision ? state.lastOutcome?.played : !watched;
      state.lastOutcome = inferred && !snapshot.last_outcome.action
        ? { ...inferred, ...snapshot.last_outcome }
        : snapshot.last_outcome;
      if (played) state.lastOutcome = { ...state.lastOutcome, played: true };
    } else {
      state.lastOutcome = null;
    }
    // A first-start setup step waiting for its job to end (after a dropped connection) gets the outcome the server kept.
    if (!snapshot.running) rememberCoreCheck(state.lastOutcome);
    if (!snapshot.running) resolveDoneWaiters(state.lastOutcome);
    renderActivityQueue();
    updateBuildingBadges();
    if (isRealFailure(state.lastOutcome)) $("activityStatusText").textContent = state.lastOutcome.message || "That didn't work";
    renderApplyArea();
    if (receivedState || snapshot.revision !== state.status?.job_revision) {
      scheduleRefreshStatus();
    }
    receivedState = true;
  });

  es.addEventListener("log", (ev) => {
    try {
      const d = JSON.parse(ev.data);
      appendLog(d.line ?? d.message ?? ev.data, d.level);
    } catch {
      appendLog(ev.data);
    }
  });

  es.addEventListener("queue", (ev) => {
    try {
      const d = JSON.parse(ev.data);
      if (!acceptEvent(d)) return;
      const finished = (jobs) => jobs.filter((j) => j.status === "done").length;
      const finishedBefore = finished(state.jobs);
      state.jobs = Array.isArray(d.jobs) ? d.jobs : [];
      // One finished step of a longer run: read the new tank status now, job_done comes only at the very end.
      if (finished(state.jobs) > finishedBefore) scheduleRefreshStatus();
      const running = state.jobs.some((j) => j.status === "running" || j.status === "queued");
      renderActivityQueue();
      updateBuildingBadges();
      if (running !== state.jobRunning) setJobRunning(running);
      renderApplyArea();
    } catch {
      // ignore malformed queue event
    }
  });

  let configRefresh = 0;
  es.addEventListener("notification", (ev) => {
    try { handleAutomationSSE("notification", JSON.parse(ev.data)); } catch { /* ignore */ }
  });
  es.addEventListener("automation", (ev) => {
    try { handleAutomationSSE("automation", JSON.parse(ev.data)); } catch { /* ignore */ }
  });

  es.addEventListener("job_done", (ev) => {
    scheduleRefreshStatus();
    let job;
    try {
      job = JSON.parse(ev.data);
    } catch {
      return;
    }
    if (!job.ok || (job.target !== "storage:migrate" && !job.target?.startsWith("setup:"))) return;
    loadSetup();
    const request = ++configRefresh;
    const configRevision = state.configRevision;
    apiFetch("/api/config").then((data) => {
      if (!data?.config || request !== configRefresh || configRevision !== state.configRevision) return;
      const pending = computeConfigDiff(state.savedConfig, state.draft);
      commitSavedConfig(data.config, data.revision, data.available_models, pending);
      renderAll();
    }).catch(() => {});
  });

  es.addEventListener("progress", (ev) => {
    try {
      const d = JSON.parse(ev.data);
      if (!acceptEvent(d)) return;
      const pct = d.total > 0 ? Math.round((d.current / d.total) * 100) : (d.percent ?? 0);
      const stage = String(d.stage || "");
      const prevTarget = d.target ?? state.activeBuild?.target ?? null;
      state.activeBuild = { target: prevTarget, stage, percent: pct };
      const job = state.jobs.find((item) => item.id === d.job_id);
      if (job) {
        job.percent = pct;
        job.detail = d.label || job.detail;
        Object.assign(job, { tank: d.tank || null, current: d.current, total: d.total });
      }
      if (!state.jobRunning) setJobRunning(true);
      scheduleProgressRender();
    } catch {
      // ignore malformed progress
    }
  });

  es.addEventListener("done", (ev) => {
    try {
      const d = JSON.parse(ev.data);
      if (!acceptEvent(d)) return;
      state.unusedCache = null;
      setJobRunning(false);
      const inferred = outcomeAction(state.jobs);
      state.lastOutcome = inferred && !d.action ? { ...inferred, ...d } : d;
      lastActionInfo = null;
      const failed = isRealFailure(state.lastOutcome);
      rememberCoreCheck(state.lastOutcome);
      if (d.checks) showVerifyResults(d.checks);
      else toast(d.message || (d.ok === false ? "That didn't finish." : "Done."), d.ok !== false ? "ok" : d.cancelled ? "warn" : "err");
      if (d.data_cache_refreshed) toast("The next game start takes a little longer.");
      if (failed) {
        $("activityStatusText").textContent = d.message || "That didn't work";
        setDrawerOpen(true);
      }
      renderApplyArea();
      resolveDoneWaiters(state.lastOutcome);
    } catch {
      lastActionInfo = null;
      toast("Done.", "ok");
      resolveDoneWaiters(null);
    }
    scheduleRefreshStatus();
    scheduleRefreshStorage();
    if ($("panel-vehicles")?.classList.contains("active") && state.vehicleView === "mine") {
      loadActiveVehicleTextures(state.activeVehicle, { force: true });
    }
    if (state.page === "camos" && state.camoCatalogLoaded) {
      loadCamoCatalog(true);
    }
  });
}

function scheduleRefreshStatus() {
  clearTimeout(refreshStatusTimer);
  refreshStatusTimer = setTimeout(() => {
    refreshStatusTimer = null;
    refreshStatus();
  }, 150);
}

// The flag keeps the overlay up through the page load; --reload-phase keeps the ring turning without a jump.
export function setReloading(on, detail = "") {
  const root = document.documentElement;
  try {
    if (on) sessionStorage.setItem("wotgim-reloading", "1");
    else sessionStorage.removeItem("wotgim-reloading");
  } catch {
    // Storage unavailable: the overlay still covers this page
  }
  if (on) {
    $("reloadDetail").textContent = detail;
    root.style.setProperty("--reload-phase", `-${Date.now() % 1200}ms`);
  }
  root.classList.toggle("reloading", on);
  // The overlay only stops the pointer; inert also stops keyboard edits that the reload would lose.
  for (const el of document.body?.children || []) {
    if (el.id !== "reloadOverlay") el.inert = on;
  }
}

function sanitizeJobs(jobs, running) {
  const list = Array.isArray(jobs) ? jobs : [];
  if (running) return list;
  return list.map((j) => (j && (j.status === "running" || j.status === "queued") ? { ...j, status: "cancelled" } : j));
}

export async function refreshStatus({ rescan = false } = {}) {
  try {
    state.status = await apiFetch(`/api/status?diagnostics=0${rescan ? "&rescan=1" : ""}`);
    if (state.status.job_revision < state.eventRevision) {
      state.status.job_running = state.jobRunning;
    } else if (Array.isArray(state.status.jobs)) {
      const running = Boolean(state.status.job_running);
      state.jobs = sanitizeJobs(state.status.jobs, running);
      if (!running && state.jobRunning) setJobRunning(false);
    }
    renderAll();
    pollGameRunning();
  } catch (err) {
    toast(err.message || "Couldn't read the game's status.", "err");
  }
}

function actionInfoFor(url, body) {
  if (url === "/api/actions/apply-core") return { action: "apply" };
  if (url === "/api/setup/run") return { action: "setup", step: body?.action || null };
  if (url === "/api/actions/stock") return { action: "stock" };
  if (url === "/api/actions/build") {
    return {
      action: "rebuild",
      target: body?.target || "all",
      ...(body?.mark != null ? { mark: Boolean(body.mark) } : {}),
    };
  }
  if (url === "/api/actions/verify") return { action: "verify" };
  return null;
}

export async function triggerAction(url, body = null, label = "Job") {
  try {
    lastActionInfo = actionInfoFor(url, body);
    if (url === "/api/actions/build") {
      state.activeBuild = { target: body?.target || null, stage: "", percent: null };
    } else {
      state.activeBuild = null;
    }
    state.jobs = []; // the finished jobs of the last run must not count as steps of this one
    setJobRunning(true);
    if ($("activityStatusText")) $("activityStatusText").textContent = `${label}...`;
    const data = await apiFetch(url, {
      method: "POST",
      body: body ? JSON.stringify(body) : undefined,
    });
    if (data && data.already_synced) {
      lastActionInfo = null;
      state.activeBuild = null;
      setJobRunning(false);
      toast(data.message || "Everything is already up to date.", "ok");
      await refreshStatus();
      return false;
    }
    return true;
  } catch (err) {
    lastActionInfo = null;
    state.activeBuild = null;
    setJobRunning(false);
    toast(err.status === 409 ? "Another job is already running." : `${label} didn't work: ${err.message}`, "warn");
    return false;
  }
}

const pendingPageRenders = new Set();
const pageRenderers = {
  tanks: () => renderMyTanks(),
  shadows: () => renderShadows(),
  settings: () => renderSettingsAndGit(),
  attachments: () => renderAttachmentPackage(),
  replays: () => renderReplayCamStatus(),
};

// A status refresh invalidates all page views; only paint the visible one now.
export function renderPendingPage(page) {
  if (!pendingPageRenders.delete(page)) return false;
  pageRenderers[page]?.();
  return true;
}

export function renderAll() {
  renderHeader();
  for (const page of Object.keys(pageRenderers)) pendingPageRenders.add(page);
  renderPendingPage(state.page);
  if (state.page === "vehicles" && state.vehicleView === "mine") {
    const tank = state.config?.tanks?.find((item) => item.key === state.activeVehicle);
    if (tank) renderVehicleHeader(tank);
  }
  renderAccountsUI();
  renderAutomationSettings();
  updateApplyArea();
}
