"use strict";

function cloneConfig(obj) {
  return JSON.parse(JSON.stringify(obj));
}

function arraysEqual(a, b) {
  return Array.isArray(a) && Array.isArray(b) && a.length === b.length && a.every((v, i) => v === b[i]);
}

function defaultScalesFor(cfg) {
  const d = cfg?.defaults || {};
  return {
    tank_am_scale: Number(d.tank_am_scale) || 4,
    tank_anm_scale: Number(d.tank_anm_scale) || 2,
    camo_scale: Number(d.camo_scale) || 4,
  };
}

function defaultScales() {
  return defaultScalesFor(state.config);
}

function storagePathsDiffers(a, b) {
  if (!a || !b) return false;
  if (Boolean(a.custom_folders) !== Boolean(b.custom_folders)) return true;
  if (normPathStr(a.storage_root) !== normPathStr(b.storage_root)) return true;
  if (!a.custom_folders && !b.custom_folders) return false;
  return (
    normPathStr(a.cache_dir) !== normPathStr(b.cache_dir) ||
    normPathStr(a.out_dir) !== normPathStr(b.out_dir) ||
    normPathStr(a.ov_cache_dir) !== normPathStr(b.ov_cache_dir)
  );
}

function syncCamoDraftFromSelection() {
  if (!state.draft) return;
  state.draft.camo_textures = [...state.camoSelection];
  if (state.camoScaleOverride == null) delete state.draft.camo_scale;
  else state.draft.camo_scale = state.camoScaleOverride;
  updateApplySyncButton();
}

function tankEffectiveScales(tank) {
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

function commitSavedConfig(cfg, revision, availableModels = null, pending = null) {
  const previous = state.savedConfig;
  if (previous && (previous.game_dir !== cfg.game_dir
      || (Array.isArray(previous.camo_textures) && !Array.isArray(cfg.camo_textures)))) {
    camoGeneration += 1;
    state.camoCatalog = [];
    state.camoCatalogLoaded = false;
  }
  state.savedConfig = cloneConfig(cfg);
  state.draft = pending?.hasChanges ? applyDiffOnto(cfg, pending, state.draft) : cloneConfig(cfg);
  state.config = state.draft;
  if (revision !== undefined && revision !== null) state.configRevision = revision;
  if (availableModels) state.availableModels = availableModels;
  syncCamoMirrorsFromConfig();
}

function computeConfigDiff(saved, draft) {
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
    ["profile", "settings", "VRAM profile"],
    ["gpu_id", "settings", "GPU device"],
    ["e_cores_only", "settings", "E-cores only"],
    ["use_npu", "settings", "NPU"],
    ["compute_mode", "settings", "Compute mode"],
    ["include_camos", "vehicles", "Include camos"],
    ["camo_mark_badges", "vehicles", "Camo MIP badges"],
    ["camo_scale", "vehicles", "Camo scale"],
  ];
  for (const [key, tab, label] of scalarKeys) {
    const sv = saved[key];
    const dv = draft[key];
    if (sv !== dv) {
      payload.patch[key] = dv === undefined ? null : dv;
      dirtyTabs[tab] = true;
      items.push(label);
    }
  }

  // Omitted replay_cam_enabled defaults to true
  const sReplay = saved.replay_cam_enabled !== false;
  const dReplay = draft.replay_cam_enabled !== false;
  if (sReplay !== dReplay) {
    payload.patch.replay_cam_enabled = dReplay;
    dirtyTabs.replays = true;
    items.push("Camera Studio Mod");
  }

  if (!arraysEqual(saved.camo_textures || [], draft.camo_textures || [])) {
    payload.patch.camo_textures = [...(draft.camo_textures || [])];
    dirtyTabs.vehicles = true;
    items.push("Camouflages");
  }
  if (!arraysEqual(saved.attachment_ids || [], draft.attachment_ids || [])) {
    payload.patch.attachment_ids = [...(draft.attachment_ids || [])];
    dirtyTabs.vehicles = true;
    items.push("3D Attachments");
  }

  for (const [section, tab, label] of [
    ["defaults", "settings", "Global defaults"],
    ["paths", "settings", "Storage paths"],
    ["shadows", "shadows", "Shadow & proxy settings"],
    ["ui", "settings", "UI preferences"],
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
      items.push(`Add ${dt.display_name || dt.vehicle_dir || key}`);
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
        items.push(`Vehicle ${dt.display_name || dt.vehicle_dir || key}`);
      }
    }
  }
  for (const [key, st] of sMap) {
    if (!dMap.has(key)) {
      payload.tanks_remove.push(key);
      dirtyTabs.vehicles = true;
      items.push(`Remove ${st.display_name || st.vehicle_dir || key}`);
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
    if (k === "defaults" || k === "paths" || k === "shadows" || k === "ui") {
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

async function flushUnsavedEdits() {
  if (saveInFlight) return saveInFlight;
  const base = state.savedConfig;
  if (!computeConfigDiff(base, state.draft).hasChanges) return true;
  state.savingAll = true;
  updateApplySyncButton();

  async function save(force = false) {
    const submitted = cloneConfig(state.draft);
    const diff = computeConfigDiff(base, submitted);
    try {
      const body = { ...diff.payload, base };
      if (force) body.force = true;
      const res = await apiFetch("/api/config", { method: "PATCH", body });
      const pending = computeConfigDiff(submitted, state.draft);
      commitSavedConfig(res.config, res.revision, res.available_models, pending);
      renderAll();
      scheduleRefreshStatus();
      return true;
    } catch (err) {
      if (err.status === 409 && err.data?.code === "config_conflict") {
        const serverCfg = err.data.server_config;
        const serverRev = err.data.server_revision;
        const choice = await openConfigConflictDialog(err.data.conflicts || []);
        if (choice === "reload" && serverCfg) {
          commitSavedConfig(serverCfg, serverRev, null);
          renderAll();
          return false;
        }
        if (choice === "keep") {
          if (serverCfg) {
            const pending = computeConfigDiff(base, state.draft);
            commitSavedConfig(serverCfg, serverRev, null, pending);
            renderAll();
          }
          return false;
        }
        if (choice === "overwrite") {
          if (serverRev !== undefined) state.configRevision = serverRev;
          return save(true);
        }
        return false;
      }
      toast(err.message || "Failed to save configuration", "err");
      return false;
    }
  }

  saveInFlight = save().finally(() => {
    state.savingAll = false;
    saveInFlight = null;
    updateApplySyncButton();
  });
  return saveInFlight;
}

function discardUnsavedEdits() {
  if (!state.savedConfig) return;
  state.draft = cloneConfig(state.savedConfig);
  state.config = state.draft;
  syncCamoMirrorsFromConfig();
  renderAll();
}

async function loadCamoCatalog(rescan = false) {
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
  camoLoadPromise = (async () => {
    if ($("camoSummary")) $("camoSummary").textContent = "Scanning camouflage textures…";
    try {
      const data = await apiFetch(`/api/camo-textures${rescan ? "?rescan=1" : ""}`);
      if (requestGeneration !== camoGeneration) return false;
      const dirty = camoSelectionChanged();
      state.camoCatalog = data.textures || [];
      state.camoCatalogLoaded = true;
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

async function saveCamoCatalogSelection() {
  if (state.camoSaving) return false;
  if (!camoSelectionChanged()) return true;
  state.camoSaving = true;
  camoGeneration += 1;
  updateCamoControls();
  const chosen = new Set(state.camoSelection);
  try {
    const data = await apiFetch("/api/camo-selection", {
      method: "POST",
      body: JSON.stringify({ camo_textures: [...chosen], scale: state.camoScaleOverride }),
    });
    camoGeneration += 1;
    if (state.config) {
      state.config.camo_textures = data.camo_textures;
      if (data.scale_override == null) delete state.config.camo_scale;
      else state.config.camo_scale = data.scale_override;
    }
    state.savedCamoSelection = chosen;
    state.savedCamoScale = data.scale;
    state.camoScale = data.scale;
    state.savedCamoScaleOverride = data.scale_override ?? null;
    state.camoScaleOverride = state.savedCamoScaleOverride;
    await refreshStatus();
    toast("Camouflage selection saved");
    return true;
  } catch (err) {
    toast(`Could not save camouflage selection: ${err.message}`, "err");
    return false;
  } finally {
    state.camoSaving = false;
    updateCamoControls();
  }
}

function appendLog(line, level = "info") {
  const tail = $("logTail");
  if (!tail) return;
  const div = document.createElement("div");
  let cls = "log-info";
  if (level === "ok" || /\[OK\]|SUCCESS|PASS/i.test(line)) cls = "log-ok";
  else if (level === "warn" || /\[WARN\]|WARNING/i.test(line)) cls = "log-warn";
  else if (level === "err" || level === "error" || /\[ERR\]|ERROR|FAIL/i.test(line)) cls = "log-err";
  div.className = `log-line ${cls}`;
  div.textContent = line;
  tail.appendChild(div);
  while (tail.childElementCount > MAX_LOG_LINES) {
    tail.firstElementChild.remove();
  }
  tail.scrollTop = tail.scrollHeight;
}

function renderVerifyResults(checks) {
  const box = $("verifyResults");
  if (!box) return;
  if (!Array.isArray(checks) || checks.length === 0) {
    box.hidden = true;
    box.innerHTML = "";
    return;
  }
  box.hidden = false;
  box.innerHTML = checks
    .map(
      (c) => `
      <div class="verify-item ${c.ok ? "ok" : "fail"}">
        <span>${c.ok ? "✓" : "✕"}</span>
        <div>
          <strong>${escapeHtml(c.name)}</strong>
          <div class="muted">${escapeHtml(c.detail || "")}</div>
        </div>
      </div>
    `
    )
    .join("");
}

function connectSSE() {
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

  let receivedState = false;
  es.addEventListener("state", (ev) => {
    const snapshot = JSON.parse(ev.data);
    state.eventRevision = -1;
    acceptEvent(snapshot);
    state.jobs = snapshot.jobs || [];
    setJobRunning(snapshot.running);
    renderActivityQueue();
    updateBuildingBadges();
    if (snapshot.last_outcome?.checks) renderVerifyResults(snapshot.last_outcome.checks);
    if (!snapshot.running && snapshot.last_outcome && $("activityStatusText")) {
      $("activityStatusText").textContent = snapshot.last_outcome.message || "Finished";
    }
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
      state.jobs = Array.isArray(d.jobs) ? d.jobs : [];
      const running = state.jobs.some((j) => j.status === "running" || j.status === "queued");
      renderActivityQueue();
      updateBuildingBadges();
      if (running !== state.jobRunning) setJobRunning(running);
    } catch {
      // ignore malformed queue event
    }
  });

  let configRefresh = 0;
  es.addEventListener("job_done", (ev) => {
    scheduleRefreshStatus();
    const job = JSON.parse(ev.data);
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
        renderActivityQueue();
        updateBuildingBadges();
      }
      setJobRunning(true);
      if ($("progressFill")) $("progressFill").style.width = `${Math.min(100, Math.max(0, pct))}%`;
      if ($("progressLabel")) $("progressLabel").textContent = d.label ? `${pct}% — ${d.label}` : `${pct}%`;
      const runningCount = (state.jobs || []).filter((j) => j.status === "running").length;
      const queuedCount = (state.jobs || []).filter((j) => j.status === "queued").length;
      if ($("activityStatusText")) {
        $("activityStatusText").textContent = runningCount + queuedCount > 1
          ? `${runningCount} running · ${queuedCount} queued`
          : (d.stage || d.label || "Running...");
      }
    } catch {
      // ignore malformed progress
    }
  });

  es.addEventListener("done", (ev) => {
    try {
      const d = JSON.parse(ev.data);
      if (!acceptEvent(d)) return;
      setJobRunning(false);
      if (d.checks) renderVerifyResults(d.checks);
      const ok = d.ok !== false;
      toast(d.message || (ok ? "Task completed" : "Task finished with errors"), ok ? "ok" : "err");
    } catch {
      toast("Task completed", "ok");
    }
    scheduleRefreshStatus();
    scheduleRefreshStorage();
    if ($("panel-vehicles")?.classList.contains("active") && state.vehicleView === "mine") {
      loadActiveVehicleTextures(state.activeVehicle, { force: true });
    }
    if ($("camoManager") && !$("camoManager").hidden && state.camoCatalogLoaded) {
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

async function loadGarageSnapshot() {
  try {
    state.garage = await apiFetch("/api/garage");
    renderMyTanks();
    if ($("panel-vehicles")?.classList.contains("active") && state.vehicleView === "catalog") {
      renderCatalogPage();
    }
    if ($("camoManager") && !$("camoManager").hidden && state.camoCatalogLoaded) {
      renderCamoCatalog();
    }
  } catch {
    // Non-critical: GUI works identically without a garage snapshot.
  }
}

async function refreshConfig() {
  try {
    const data = await apiFetch("/api/config");
    commitSavedConfig(data.config, data.revision, data.available_models || null);
    renderAll();
  } catch (err) {
    toast(err.message || "Failed to load config", "err");
  }
}

// The flag keeps the overlay up through the page load; --reload-phase keeps the ring turning without a jump.
function setReloading(on, detail = "") {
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
}

async function refreshStatus({ rescan = false } = {}) {
  try {
    state.status = await apiFetch(`/api/status?diagnostics=0${rescan ? "&rescan=1" : ""}`);
    if (state.status.job_revision < state.eventRevision) {
      state.status.job_running = state.jobRunning;
    } else if (Array.isArray(state.status.jobs)) {
      state.jobs = state.status.jobs;
    }
    renderAll();
  } catch (err) {
    toast(err.message || "Failed to load status", "err");
  }
}

async function triggerAction(url, body = null, label = "Job") {
  try {
    if (url === "/api/actions/build") {
      state.activeBuild = { target: body?.target || null, stage: "", percent: null };
    } else {
      state.activeBuild = null;
    }
    setJobRunning(true);
    if ($("activityStatusText")) $("activityStatusText").textContent = `${label}...`;
    if (url.includes("verify")) renderVerifyResults([]);
    const data = await apiFetch(url, {
      method: "POST",
      body: body ? JSON.stringify(body) : undefined,
    });
    if (data && data.already_synced) {
      state.activeBuild = null;
      setJobRunning(false);
      toast(data.message || "Everything is already up to date", "ok");
      await refreshStatus();
    }
  } catch (err) {
    state.activeBuild = null;
    setJobRunning(false);
    toast(err.status === 409 ? "Another job is already running" : `${label} failed: ${err.message}`, "warn");
  }
}

function renderAll() {
  renderHeader();
  renderMyTanks();
  renderShadows();
  renderSettingsAndGit();
  renderAttachmentPackage();
  if (typeof renderReplayCamStatus === "function") renderReplayCamStatus();
  updateApplySyncButton();
}

async function loadSetup() {
  try {
    state.setup = await apiFetch("/api/setup");
  } catch (err) {
    if ($("setupMeta")) $("setupMeta").textContent = `Could not check this PC: ${err.message}`;
    return;
  }
  renderSetup();
}

function renderSetup() {
  const setup = state.setup;
  if (!setup || !$("setupItems")) return;
  const where = setup.installed ? "installed copy" : "development checkout";
  if ($("setupMeta")) $("setupMeta").textContent = `WOT G.I.M ${setup.version} (${where}) · data folder: ${setup.data_dir}`;
  const list = $("setupItems");
  list.replaceChildren();
  for (const item of setup.items) {
    const [label, cls] = SETUP_STATE[item.state] || SETUP_STATE.info;
    const li = document.createElement("li");
    li.className = "setup-item";
    const badge = document.createElement("span");
    badge.className = `pill-badge ${cls}`;
    badge.textContent = label;
    const body = document.createElement("div");
    const title = document.createElement("div");
    title.className = "setup-item-title";
    title.textContent = item.title;
    const detail = document.createElement("div");
    detail.className = "setup-item-detail";
    detail.textContent = item.detail;
    body.append(title, detail);
    if (item.blocked) {
      const blocked = document.createElement("div");
      blocked.className = "setup-item-blocked";
      blocked.textContent = item.blocked;
      body.append(blocked);
    }
    const actions = document.createElement("div");
    actions.className = "setup-item-actions";
    if (item.action) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = `btn btn-sm ${item.state === "action" ? "btn-primary" : "btn-secondary"}`;
      btn.textContent = item.action_label || "Install";
      btn.dataset.setupAction = item.action;
      btn.disabled = Boolean(item.blocked) || (state.jobRunning && item.action !== "set-game-dir");
      actions.append(btn);
    }
    if (item.link) {
      const a = document.createElement("a");
      a.href = item.link;
      a.target = "_blank";
      a.rel = "noopener noreferrer";
      a.className = "btn btn-sm btn-secondary";
      a.textContent = item.link_label || "Open";
      actions.append(a);
    }
    li.append(badge, body, actions);
    list.append(li);
  }
  const pending = setup.items.filter((i) => i.state === "action" && !i.blocked && i.action !== "set-game-dir");
  if ($("setupBanner")) $("setupBanner").hidden = pending.length === 0;
  if ($("setupBannerText")) {
    $("setupBannerText").textContent = pending.length === 1
      ? `Setup: 1 recommended step for this PC (${pending[0].title}).`
      : `Setup: ${pending.length} recommended steps for this PC.`;
  }
  renderSyncPlanAndTabDots();
}

function openSetupAssistant() {
  document.querySelector('[data-tab="settings"]')?.click();
  $("setupAssistant")?.scrollIntoView({ block: "start" });
}
