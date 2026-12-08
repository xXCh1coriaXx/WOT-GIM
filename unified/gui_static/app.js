import { openTextureComparison, bindComparisonDialog } from "/static/comparison.js";

(() => {
  "use strict";

  const PAGE_SIZE = 60;
  const MAX_LOG_LINES = 300;
  let refreshStatusTimer = null;
  let refreshStorageTimer = null;

  const state = {
    status: null,
    config: null,
    configRevision: null,
    storage: null,
    staleVersions: null,
    unusedCache: null,
    availableModels: [],
    catalog: [],
    catalogPage: 1,
    garage: null,
    vehicleView: "mine",
    activeVehicle: "",
    vehicleTextures: {},
    vehicleEdits: {},
    attachmentEdits: null,
    attachmentSaving: false,
    activeMap: "",
    camoCatalog: [],
    camoSelection: new Set(),
    savedCamoSelection: null,
    camoScale: 4,
    savedCamoScale: 4,
    camoScaleOverride: null,
    savedCamoScaleOverride: null,
    camoSaving: false,
    savingAll: false,
    maps: {},
    clientMaps: [],
    jobRunning: false,
    jobs: [],
    activeBuild: null,
    drawerCollapsed: false,
    shadowsDirty: false,
    settingsDirty: false,
    userSwitchedTab: false,
    eventSource: null,
    eventRevision: -1,
  };

  const $ = (id) => document.getElementById(id);

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function formatBytes(bytes) {
    if (bytes == null || Number.isNaN(Number(bytes))) return "—";
    const num = Number(bytes);
    if (num === 0) return "0 B";
    const units = ["B", "KB", "MB", "GB"];
    const i = Math.min(units.length - 1, Math.floor(Math.log(num) / Math.log(1024)));
    return `${(num / Math.pow(1024, i)).toFixed(i === 0 ? 0 : 1)} ${units[i]}`;
  }

  function toast(message, kind = "ok") {
    const el = document.createElement("div");
    el.className = `toast ${kind}`;
    el.textContent = message;
    $("toastContainer").appendChild(el);
    setTimeout(() => el.remove(), 4000);
  }

  let sessionPromise;
  async function getSession() {
    if (!sessionPromise) {
      const pending = fetch("/api/session").then((response) => {
        if (!response.ok) throw new Error("Could not establish local session");
        return response.json();
      }).then((data) => data.token);
      sessionPromise = pending;
      pending.catch(() => { if (sessionPromise === pending) sessionPromise = null; });
    }
    return sessionPromise;
  }

  async function apiFetch(url, options = {}, retrySession = true) {
    const mutating = (options.method || "GET").toUpperCase() !== "GET";
    const token = mutating ? await getSession() : null;
    const res = await fetch(url, {
      ...options,
      headers: { "Content-Type": "application/json", ...(options.headers || {}),
        ...(mutating ? { "X-Session-Token": token } : {}) },
    });
    const text = await res.text();
    let data = {};
    try {
      data = text ? JSON.parse(text) : {};
    } catch {
      data = { error: text };
    }
    if (!res.ok) {
      if (mutating && retrySession && res.status === 403 && data.error === "Invalid local session") {
        sessionPromise = null;
        return apiFetch(url, options, false);
      }
      const err = new Error(data.error || data.message || `HTTP ${res.status}`);
      err.status = res.status;
      throw err;
    }
    if (mutating && data.config && data.revision) {
      state.config = data.config;
      state.configRevision = data.revision;
    }
    return data;
  }

  // =========================================================================
  // Header & Status Strip
  // =========================================================================

  // True only when the status says the configured folder is not a WoT client (e.g. a new
  // install where no game was detected); unknown validity is not treated as missing.
  function clientMissing() {
    const s = state.status || {};
    const client = s.client || {};
    return (client.valid ?? client.game_dir_valid ?? s.game_dir_valid) === false;
  }

  function renderHeader() {
    const s = state.status;
    if (!s) return;

    const client = s.client || {};
    const gameDir = client.game_dir ?? s.game_dir ?? "";
    const version = client.version ?? s.version;
    const valid = client.valid ?? client.game_dir_valid ?? s.game_dir_valid;
    const tq = s.preferences?.texture_quality ?? client.texture_quality ?? s.texture_quality;

    $("headerGamePath").textContent = !gameDir ? "Client path not configured"
      : valid === false ? `World of Tanks not found at ${gameDir}` : gameDir;

    const verEl = $("pillVersion");
    verEl.textContent = version ? `WoT v${version}` : "WoT v?";
    verEl.className = `pill-badge ${valid === false ? "pill-red" : "pill-neutral"}`;

    const syncEl = $("pillSync");
    const syncRaw = (s.sync_state || s.sync_status || s.sync_health || "").toLowerCase();
    if (valid === false) {
      syncEl.textContent = "No client";
      syncEl.className = "pill-badge pill-red";
    } else if (syncRaw === "synced" || syncRaw === "ok") {
      syncEl.textContent = "Synced";
      syncEl.className = "pill-badge pill-green";
    } else if (syncRaw === "outdated" || syncRaw === "patch_update_needed" || syncRaw === "stale") {
      syncEl.textContent = "Outdated";
      syncEl.className = "pill-badge pill-amber";
    } else {
      syncEl.textContent = s.sync_label || "Missing";
      syncEl.className = "pill-badge pill-red";
    }
    const precache = s.game_log_precache;
    const precacheWarn = Boolean(precache?.checked && precache.enabled_zero === false);
    syncEl.title = precacheWarn
      ? "Unified Core & Mod Sync State · Precache: active (check game.log)"
      : "Unified Core & Mod Sync State";

    const tqEl = $("pillTexQuality");
    if (tq === 0 || tq === "0") {
      tqEl.textContent = "TQ: Max";
      tqEl.className = "pill-badge pill-green";
      tqEl.title = "preferences.xml TEXTURE_QUALITY: 0 (Maximum)";
    } else if (tq != null) {
      tqEl.textContent = `TQ: Low (${tq})`;
      tqEl.className = "pill-badge pill-amber";
      tqEl.title = `preferences.xml TEXTURE_QUALITY: ${tq} — Set Graphics -> Texture Quality to Maximum in World of Tanks`;
    } else {
      tqEl.textContent = "TQ: —";
      tqEl.className = "pill-badge pill-neutral";
      tqEl.title = "Set Graphics -> Texture Quality to Maximum in World of Tanks settings";
    }

    const git = s.git || {};
    const gitEl = $("pillGit");
    if (git.branch || git.tag || git.commit) {
      const ref = git.tag || git.branch || "HEAD";
      const shortRef = String(ref).replace(/-\d+-g[0-9a-f]+$/i, "");
      const sha = git.commit ? ` @ ${git.commit}` : "";
      const dirty = git.dirty ? " *" : "";
      gitEl.textContent = `${shortRef}${dirty}`;
      gitEl.title = `${ref}${sha}${dirty}`;
      gitEl.className = `pill-badge ${git.dirty ? "pill-amber" : "pill-blue"}`;
    } else {
      gitEl.textContent = "git: —";
      gitEl.title = "Git Repository Status";
      gitEl.className = "pill-badge pill-neutral";
    }

    setJobRunning(Boolean(s.job_running ?? state.jobRunning));
    updateApplySyncButton();
  }

  function defaultScales() {
    const d = state.config?.defaults || {};
    return {
      tank_am_scale: Number(d.tank_am_scale) || 4,
      tank_anm_scale: Number(d.tank_anm_scale) || 2,
      camo_scale: Number(d.camo_scale) || 4,
      map_scale: Number(d.map_scale) || 4,
      map_normal_scale: Number(d.map_normal_scale) || 2,
    };
  }

  function tankEffectiveScales(tank) {
    const defs = defaultScales();
    const edit = tank ? state.vehicleEdits[tank.key] : null;
    const savedAm = tank && (tank.am_scale === 2 || tank.am_scale === 4) ? tank.am_scale : null;
    const savedAnm = tank && (tank.anm_scale === 1 || tank.anm_scale === 2 || tank.anm_scale === 4) ? tank.anm_scale : null;
    const amOverride = edit ? edit.am_scale : savedAm;
    const anmOverride = edit ? edit.anm_scale : savedAnm;
    return {
      amOverride,
      anmOverride,
      amScale: amOverride ?? defs.tank_am_scale,
      anmScale: anmOverride ?? defs.tank_anm_scale,
    };
  }

  function vehicleSelectionChanged(key) {
    const edit = state.vehicleEdits[key];
    if (!edit) return false;
    const tank = (state.config?.tanks || []).find((t) => t.key === key);
    if (!tank) return false;
    const savedAm = (tank.am_scale === 2 || tank.am_scale === 4) ? tank.am_scale : null;
    const savedAnm = (tank.anm_scale === 1 || tank.anm_scale === 2 || tank.anm_scale === 4) ? tank.anm_scale : null;
    return edit.am_scale !== savedAm || edit.anm_scale !== savedAnm;
  }

  function computeUnsavedEdits() {
    const items = [];
    if (state.settingsDirty) items.push("Save Settings & Global Defaults");
    if (state.shadowsDirty) items.push("Save Shadows & Visuals changes");
    for (const t of state.config?.tanks || []) {
      if (vehicleSelectionChanged(t.key)) items.push(`Save ${t.display_name || t.key} scales`);
    }
    if (camoSelectionChanged()) items.push("Save Camouflage selection");
    if (state.attachmentEdits) items.push("Save 3D attachment selection");
    for (const key of Object.keys(state.maps || {})) {
      if (mapSelectionChanged(key)) items.push(`Save ${key} map selection`);
    }
    return items;
  }

  function updateSaveConfigButton() {
    const btn = $("btnSaveConfig");
    if (!btn) return;
    const unsaved = computeUnsavedEdits();
    if (unsaved.length > 0) {
      btn.textContent = state.savingAll ? "Saving…" : `Save Config (${unsaved.length})`;
      btn.className = "btn btn-save-dirty";
      btn.disabled = state.savingAll;
      btn.title = `Save unsaved changes:\n${unsaved.join("\n")}`;
    } else {
      btn.textContent = "Saved ✓";
      btn.className = "btn btn-secondary btn-saved";
      btn.disabled = true;
      btn.title = "All configuration changes are saved";
    }
  }

  function computePendingSync() {
    const plan = state.status?.sync_plan;
    const summary = Array.isArray(plan?.summary) ? [...plan.summary] : [];
    for (const item of computeUnsavedEdits()) {
      summary.push(item);
    }
    return {
      count: summary.length,
      summary,
      nativeBlocked: plan?.native_blocked_reason || "",
    };
  }

  function renderSyncPlanAndTabDots() {
    const plan = state.status?.sync_plan;
    const unsaved = computeUnsavedEdits();
    const summaryItems = [...unsaved, ...((plan && Array.isArray(plan.summary)) ? plan.summary : [])];
    const card = $("syncPlanCard");
    if (card) {
      const show = !clientMissing() && summaryItems.length > 0;
      card.hidden = !show;
      if (show) {
        if ($("syncPlanCount")) $("syncPlanCount").textContent = `${summaryItems.length} Pending`;
        if ($("syncPlanList")) {
          $("syncPlanList").innerHTML = summaryItems
            .map((item) => `<span class="sync-plan-chip">${escapeHtml(item)}</span>`)
            .join("");
        }
        const dashBtn = $("btnDashboardApplySync");
        const topBtn = $("btnApplySync");
        if (dashBtn && topBtn) {
          dashBtn.disabled = topBtn.disabled;
          dashBtn.textContent = topBtn.textContent;
        }
      }
    }

    const tanksDirty = (state.config?.tanks || []).some((t) => vehicleSelectionChanged(t.key));
    const tanksPending = Boolean(
      plan && ((plan.tanks_build || []).length || (plan.tanks_sync || []).length || (plan.tanks_remove || []).length)
    );
    if ($("tabDotVehicles")) $("tabDotVehicles").hidden = !(tanksDirty || tanksPending);

    const mapsDirty = Object.keys(state.maps || {}).some((k) => mapSelectionChanged(k));
    const mapsPending = Boolean(plan && ((plan.maps_build || []).length || plan.maps_deploy));
    if ($("tabDotMaps")) $("tabDotMaps").hidden = !(mapsDirty || mapsPending);

    if ($("tabDotShadows")) $("tabDotShadows").hidden = !(state.shadowsDirty || Boolean(plan?.native_apply));

    const setupPending = Boolean(
      state.setup?.items?.some((i) => i.state === "action" && !i.blocked && i.action !== "set-game-dir")
    );
    if ($("tabDotSettings")) $("tabDotSettings").hidden = !(state.settingsDirty || setupPending);
  }

  function updateApplySyncButton() {
    updateSaveConfigButton();
    const btn = $("btnApplySync");
    if (!btn) return;
    if (!state.status) return;
    if (clientMissing()) {
      btn.textContent = "Set game folder";
      btn.className = "btn btn-primary";
      btn.title = "World of Tanks was not found. Choose its folder in Settings & Git.";
      renderSyncPlanAndTabDots();
      return;
    }
    const pending = computePendingSync();
    if (pending.count > 0) {
      btn.textContent = `Apply & Sync (${pending.count})`;
      btn.className = "btn btn-primary";
      const note = pending.nativeBlocked ? `\nNote: ${pending.nativeBlocked}` : "";
      btn.title = `${pending.summary.join("\n")}${note}`;
    } else {
      const problem = state.status.sync_plan?.attachments_error || state.status.sync_plan?.camos_error;
      if (problem) {
        btn.textContent = "Check texture selections";
        btn.className = "btn btn-secondary";
        btn.title = problem;
        renderSyncPlanAndTabDots();
        return;
      }
      btn.textContent = "Synced ✓";
      btn.className = "btn btn-secondary btn-synced";
      btn.title = pending.nativeBlocked
        ? `VFS synced · Native skipped: ${pending.nativeBlocked}`
        : "Everything is built and synced to World of Tanks";
    }
    renderSyncPlanAndTabDots();
  }

  function buildingLabel(pct) {
    return pct != null ? `Building ${pct}%` : "Building…";
  }

  function activeJobForTarget(target) {
    const found = (state.jobs || []).find(
      (j) => j.target === target && (j.status === "running" || j.status === "queued")
    );
    if (found) return found;
    if (state.jobRunning && state.activeBuild) {
      if (state.activeBuild.target === target || state.activeBuild.stage === target
          || (target.startsWith("map:") && state.activeBuild.stage === target.slice(4))) {
        return { status: "running", percent: state.activeBuild.percent ?? null, target };
      }
    }
    return null;
  }

  function targetBadgeState(target) {
    const job = activeJobForTarget(target);
    if (!job) return null;
    if (job.status === "queued") return { text: "Queued", cls: "pill-amber" };
    return { text: buildingLabel(job.percent), cls: "pill-blue" };
  }

  function canQueueTarget(target) {
    if (!state.jobRunning) return true;
    if (activeJobForTarget(target)) return false;
    if (!state.jobs.length) return false;
    return state.jobs.some((j) => j.target && (j.status === "running" || j.status === "queued"));
  }

  function renderActivityQueue() {
    const el = $("activityQueue");
    if (!el) return;
    const jobs = state.jobs || [];
    if (!jobs.length || (!state.jobRunning && jobs.length <= 1)) {
      el.hidden = true;
      el.innerHTML = "";
      return;
    }
    el.hidden = false;
    el.innerHTML = jobs.map((j) => {
      const pct = Math.min(100, Math.max(0, Number(j.percent ?? 0)));
      const detailText = j.status === "running"
        ? (j.detail ? `${pct}% — ${j.detail}` : `${pct}%`)
        : (j.detail || j.status);
      return `
        <div class="queue-row">
          <span class="queue-dot ${escapeHtml(j.status)}" aria-hidden="true"></span>
          <span class="queue-name" title="${escapeHtml(j.label)}">${escapeHtml(j.label)}</span>
          <div class="queue-bar"><div class="queue-fill ${escapeHtml(j.status)}" style="width: ${pct}%"></div></div>
          <span class="queue-detail" title="${escapeHtml(detailText)}">${escapeHtml(detailText)}</span>
        </div>`;
    }).join("");

    const runningCount = jobs.filter((j) => j.status === "running").length;
    const queuedCount = jobs.filter((j) => j.status === "queued").length;
    if (state.jobRunning && (runningCount + queuedCount > 1)) {
      $("activityStatusText").textContent = `${runningCount} running · ${queuedCount} queued`;
    }
  }

  function updateBuildingBadges() {
    for (const pkg of state.status?.maps || []) {
      const badge = document.querySelector(`[data-map-badge="${pkg.key}"]`);
      if (!badge) continue;
      const active = targetBadgeState(`map:${pkg.key}`);
      if (active) {
        badge.textContent = active.text;
        badge.className = `pill-badge ${active.cls}`;
      } else {
        const info = mapPackageBadge(pkg);
        badge.textContent = info.text;
        badge.className = `pill-badge ${info.cls}`;
      }
    }
    const corePill = $("coreSyncPill");
    const activeCore = corePill && targetBadgeState("core");
    if (corePill && activeCore) {
      corePill.textContent = activeCore.text;
      corePill.className = `pill-badge ${activeCore.cls}`;
    }
    const camosBadge = $("camosSummaryBadge");
    if (camosBadge) {
      const activeCamos = targetBadgeState("camos");
      if (activeCamos) {
        camosBadge.textContent = activeCamos.text;
        camosBadge.className = `pill-badge ${activeCamos.cls}`;
      }
    }
    for (const t of state.config?.tanks || []) {
      const badge = document.querySelector(`[data-tank-badge="${t.key}"]`);
      const activeTank = badge && targetBadgeState(t.key);
      if (badge && activeTank) {
        badge.textContent = activeTank.text;
        badge.className = `pill-badge ${activeTank.cls}`;
      }
    }
    if (state.activeVehicle) {
      const vehBadge = $("vehHeaderBadge");
      const activeVeh = vehBadge && targetBadgeState(state.activeVehicle);
      if (vehBadge && activeVeh) {
        vehBadge.textContent = activeVeh.text;
        vehBadge.className = `pill-badge ${activeVeh.cls}`;
      }
    }
    const camoHeaderBadge = $("camoHeaderBadge");
    if (camoHeaderBadge) {
      const activeCamos = targetBadgeState("camos");
      if (activeCamos) {
        camoHeaderBadge.textContent = activeCamos.text;
        camoHeaderBadge.className = `pill-badge ${activeCamos.cls}`;
      }
    }
  }

  function setJobRunning(running) {
    state.jobRunning = running;
    if (!running) state.activeBuild = null;
    $("btnApplySync").disabled = running;
    $("btnRebuildAll").disabled = running;
    $("btnVerifyAll").disabled = running;
    $("btnRestartGui").disabled = running || state.restarting;
    if (state.setup) renderSetup();
    $("btnRebuildCore").disabled = !canQueueTarget("core");
    $("btnSaveApplyCore").disabled = running;
    $("btnRestoreStock").disabled = running;
    $("btnCancelJob").hidden = !running;
    $("progressWrap").hidden = !running;
    updateCamoControls();
    updateMapControls();
    if (state.activeVehicle) {
      const tank = (state.config?.tanks || []).find((t) => t.key === state.activeVehicle);
      if (tank) renderVehicleHeader(tank);
    }
    if ($("btnAddMap")) $("btnAddMap").disabled = running || !$("addMapSelect")?.value;
    if ($("btnBuildCamos")) {
      $("btnBuildCamos").disabled = !canQueueTarget("camos") || !(state.status?.camos?.selected_count);
    }
    document.querySelectorAll("[data-tank-key]").forEach((card) => {
      const btn = card.querySelector(".btn-build-single");
      if (btn) btn.disabled = !canQueueTarget(card.dataset.tankKey);
    });
    updateBuildingBadges();
    renderActivityQueue();
    updateMaintenanceButtons();
    $("sseDot").className = running ? "status-dot running" : "status-dot connected";
    if (!running) {
      $("activityStatusText").textContent = "Idle";
    }
  }

  function vehiclePreview(vehicle) {
    return `<div class="vehicle-preview"><img class="vehicle-preview-image" alt="" loading="lazy" decoding="async" src="/api/vehicle-icon?vehicle=${encodeURIComponent(vehicle)}"></div>`;
  }

  // =========================================================================
  // Tab 1: My 4K Tanks & Unified Core Summary
  // =========================================================================

  function renderCoreSummary() {
    const cfg = state.config || {};
    const sh = cfg.shadows || {};
    const core = state.status?.core_wotmod || state.status?.core || {};
    const exists = core.built ?? core.exists ?? core.installed ?? false;
    const synced = core.synced ?? exists;

    $("coreSizePill").textContent = exists ? formatBytes(core.size) : "Not built";
    const syncPill = $("coreSyncPill");
    const activeCore = targetBadgeState("core");
    if (activeCore) {
      syncPill.textContent = activeCore.text;
      syncPill.className = `pill-badge ${activeCore.cls}`;
    } else if (exists && core.rebuild) {
      syncPill.textContent = "Rebuild needed";
      syncPill.className = "pill-badge pill-amber";
    } else if (exists && synced) {
      syncPill.textContent = "Synced";
      syncPill.className = "pill-badge pill-green";
    } else if (exists) {
      syncPill.textContent = "Outdated";
      syncPill.className = "pill-badge pill-amber";
    } else {
      syncPill.textContent = "Missing";
      syncPill.className = "pill-badge pill-red";
    }
    if ($("btnRebuildCore")) $("btnRebuildCore").disabled = !canQueueTarget("core");

    const features = [
      { label: `VRAM: ${cfg.profile || "enthusiast"}`, on: (cfg.profile || "enthusiast") !== "stock" },
      { label: "Dynamic & Tree Shadows", on: Boolean(sh.dynamic_shadows) },
      { label: "Contact Shadows", on: Boolean(sh.dynamic_shadows && sh.contact_shadows) },
      { label: "Shallow Water Effects", on: Boolean(sh.water_effects) },
      { label: "Terrain2 & Texture No-Split", on: Boolean(sh.terrain_visuals) },
      { label: "CPU / I/O Tuning", on: Boolean(sh.cpu_io_tuning) },
      { label: "P-core Pinning", on: Boolean(sh.p_cores_only ?? sh.cpu_io_tuning) },
      { label: "Frame Pacing", on: Boolean(sh.frame_pacing) },
    ];
    const precache = state.status?.game_log_precache;
    if (precache?.checked && precache.enabled_zero === false) {
      features.push({
        label: "Precache: active (check game.log)",
        on: false,
        title: precache.line || "Texture precaching is active in game.log",
      });
    }

    $("coreFeaturesList").innerHTML = features
      .map((f) => `<span class="feature-chip ${f.on ? "on" : ""}"${f.title ? ` title="${escapeHtml(f.title)}"` : ""}>${f.on ? "✓ " : ""}${escapeHtml(f.label)}</span>`)
      .join("");
  }

  function tankStatusInfo(t) {
    const rawTanks = state.status?.tanks;
    const statusTanks = Array.isArray(rawTanks)
      ? Object.fromEntries(rawTanks.map((item) => [item.key, item]))
      : (rawTanks || {});
    const st = statusTanks[t.key] || {};
    const exists = st.built ?? st.exists ?? st.installed ?? false;
    const synced = st.synced ?? exists;
    const needsRebuild = Boolean(exists && (st.rebuild || (st.marked != null && Boolean(st.marked) !== Boolean(t.mark_badges))));
    let pillClass = "pill-red";
    let pillText = "Missing";
    const activeTank = targetBadgeState(t.key);
    if (activeTank) {
      pillClass = activeTank.cls;
      pillText = activeTank.text;
    } else if (needsRebuild) {
      pillClass = "pill-amber";
      pillText = "Rebuild needed";
    } else if (exists && synced) {
      pillClass = "pill-green";
      pillText = "Synced";
    } else if (exists) {
      pillClass = "pill-amber";
      pillText = "Outdated";
    }
    return { st, exists, synced, needsRebuild, pillClass, pillText };
  }

  function renderMyTanks() {
    renderCoreSummary();
    const cfg = state.config;
    const grid = $("myTanksGrid");
    if (!cfg) {
      grid.innerHTML = `<p class="muted">Loading configuration...</p>`;
      return;
    }

    const tanks = cfg.tanks || [];
    if ($("tabCountVehicles")) $("tabCountVehicles").textContent = String(tanks.length);

    if (tanks.length === 0) {
      grid.innerHTML = `<div class="card"><p class="muted">No 4K tanks configured yet. Click "+ Add Vehicle" to browse the client catalog.</p></div>`;
    } else {
      grid.innerHTML = tanks
        .map((t) => {
          const { st, exists, needsRebuild, pillClass, pillText } = tankStatusInfo(t);
          const { amScale, anmScale } = tankEffectiveScales(t);
          const scaleLabel = `AM ${amScale}× · ANM ${anmScale === 1 ? "Stock" : `${anmScale}×`}`;
          const tierLabel = t.tier ? `Tier ${t.tier}` : "";
          const buildDisabled = !canQueueTarget(t.key);
          return `
            <article class="card ${t.enabled === false ? "disabled-card" : ""}" data-tank-key="${escapeHtml(t.key)}">
              ${vehiclePreview(t.vehicle_dir)}
              <div class="card-top">
                <div>
                  <h3 class="card-title">${escapeHtml(t.display_name || t.vehicle_dir || t.key)}</h3>
                  <div class="card-meta">
                    <span>${escapeHtml(t.nation || "—")}</span>
                    ${tierLabel ? `<span>• ${escapeHtml(tierLabel)}</span>` : ""}
                    <span>• ${escapeHtml(t.vehicle_dir || "")}</span>
                  </div>
                </div>
                <span class="pill-badge ${pillClass}" data-tank-badge="${escapeHtml(t.key)}">${pillText}</span>
              </div>

              <div class="card-file">
                <span>${escapeHtml(t.wotmod || `wotgim_tank_${t.key}.wotmod`)}</span>
                <span>${scaleLabel} · ${exists ? `${formatBytes(st.size)}${t.include_chassis ? " · Chassis" : ""}${st.marked ? " · MIP badges" : ""}` : "Not built"}</span>
              </div>

              <div class="card-actions">
                <label class="toggle-row">
                  <input type="checkbox" class="chk-tank-enabled" ${t.enabled !== false ? "checked" : ""} />
                  <span>Enabled</span>
                </label>
                <button class="btn btn-secondary btn-sm" data-manage-tank="${escapeHtml(t.key)}">Manage</button>
                <button class="btn btn-primary btn-sm btn-build-single" ${buildDisabled ? "disabled" : ""}>${needsRebuild ? "Rebuild" : "Build &amp; Sync"}</button>
              </div>
            </article>
          `;
        })
        .join("");
    }

    const camosSt = state.status?.camos || {};
    const camosExists = camosSt.built;
    const selectedCamos = camosSt.selected_count;
    const rebuildCamos = selectedCamos > 0 && camosExists && (
      Boolean(camosSt.rebuild) ||
      !camosSt.selection_matches ||
      (camosSt.marked != null && Boolean(camosSt.marked) !== Boolean(cfg.camo_mark_badges))
    );
    const activeCamos = targetBadgeState("camos");
    const camosLabel = activeCamos ? activeCamos.text
      : selectedCamos == null ? "Checking…"
      : camosSt.error ? "Check selection"
      : selectedCamos === 0 ? "None selected"
      : rebuildCamos ? "Rebuild needed"
      : camosSt.synced ? "Synced" : camosExists ? "Built" : "Not built";
    const camosCls = activeCamos ? activeCamos.cls
      : camosSt.error ? "pill-red" : rebuildCamos ? "pill-amber" : camosSt.synced ? "pill-green" : "pill-neutral";
    const garageEquipped = state.garage?.available ? (state.garage.equipped_camo_entries || []) : [];
    const configuredCamos = new Set(cfg.camo_textures || []);
    const missingGarageCamos = state.savedCamoSelection
      ? garageEquipped.filter((e) => !state.camoSelection.has(e)).length
      : garageEquipped.filter((e) => !configuredCamos.has(e)).length;
    $("camosCardContainer").innerHTML = `
      <article class="card package-summary ${cfg.include_camos === false ? "disabled-card" : ""}" aria-labelledby="camoSummaryTitle">
        <div>
          <div class="core-title-row">
            <h2 class="card-title" id="camoSummaryTitle">Camouflages &amp; Style Patterns</h2>
            <span class="pill-badge ${camosCls}" id="camosSummaryBadge">${camosLabel}</span>
          </div>
          <div class="card-meta">
            ${selectedCamos == null ? "" : `<span>${selectedCamos} selected</span>`}
            ${camosSt.error ? `<span>${escapeHtml(camosSt.error)}</span>` : ""}
            ${missingGarageCamos > 0 ? `<span class="pill pill-accent">${missingGarageCamos} equipped in garage not selected</span>` : ""}
            ${camosExists ? `<code>${escapeHtml(camosSt.wotmod || "wotgim_camos.wotmod")}</code><span>${formatBytes(camosSt.size)}${camosSt.marked ? " · MIP badges" : ""}</span>` : ""}
          </div>
        </div>
        <div class="card-actions">
          <label class="toggle-row">
            <input type="checkbox" id="chkCamosEnabled" ${cfg.include_camos !== false ? "checked" : ""} />
            <span>Enabled</span>
          </label>
          <button class="btn btn-secondary btn-sm" id="btnInspectCamos">Manage</button>
          <button class="btn btn-primary btn-sm" id="btnBuildCamos" ${selectedCamos === 0 || !canQueueTarget("camos") ? "disabled" : ""}>${rebuildCamos ? "Rebuild" : "Build &amp; Sync"}</button>
        </div>
      </article>
    `;
    syncVehicleSelectors();
    if ($("panel-vehicles")?.classList.contains("active") && state.vehicleView === "mine") {
      const activeTank = tanks.find((t) => t.key === state.activeVehicle);
      if (activeTank) renderVehicleHeader(activeTank);
    }
  }

  async function saveConfigPatch(nextConfig) {
    const res = await apiFetch("/api/config", {
      method: "POST",
      body: JSON.stringify({ config: nextConfig, revision: state.configRevision }),
    });
    state.config = res.config || res;
    state.configRevision = res.revision;
    if (res.available_models) state.availableModels = res.available_models;
    await refreshStatus();
  }

  // =========================================================================
  // Tab 2: Vehicles Workspace (My Vehicles, + Add from Client, Camouflages)
  // =========================================================================

  function getVehicleState(key) {
    if (!state.vehicleTextures[key]) {
      state.vehicleTextures[key] = {
        textures: [],
        skinDirs: [],
        includeSkinsChassis: [],
        category: "all",
        loading: false,
        loaded: false,
      };
    }
    return state.vehicleTextures[key];
  }

  function syncVehicleSelectors() {
    const tanks = state.config?.tanks || [];
    if ($("tabCountVehicles")) $("tabCountVehicles").textContent = String(tanks.length);
    if (tanks.length && !tanks.some((t) => t.key === state.activeVehicle)) {
      state.activeVehicle = tanks[0].key;
    } else if (!tanks.length) {
      state.activeVehicle = "";
    }
    const emptyEl = $("vehiclesEmptyState");
    const wsEl = $("vehicleWorkspace");
    if (emptyEl) emptyEl.hidden = tanks.length > 0;
    if (wsEl) wsEl.hidden = tanks.length === 0;
    const strip = $("vehiclesListStrip");
    if (strip) {
      strip.innerHTML = tanks.map((t) => {
        const { pillClass } = tankStatusInfo(t);
        const dotCls = pillClass === "pill-green" ? "dot-green" : pillClass === "pill-red" ? "dot-red" : "dot-amber";
        const active = t.key === state.activeVehicle;
        return `<button type="button" class="map-chip ${active ? "active" : ""} ${t.enabled === false ? "disabled-chip" : ""}" role="tab" aria-selected="${active}" data-select-active-vehicle="${escapeHtml(t.key)}">
          <span class="map-chip-dot ${dotCls}"></span>
          <span>${escapeHtml(t.display_name || t.vehicle_dir || t.key)}</span>
          <span class="map-chip-meta">${escapeHtml(t.nation || "")}${t.tier ? ` · T${t.tier}` : ""}</span>
        </button>`;
      }).join("");
    }
  }

  function renderVehicleHeader(tank) {
    if (!tank) return;
    const { st, exists, synced, needsRebuild, pillClass, pillText } = tankStatusInfo(tank);
    $("vehHeaderIcon").innerHTML = `<img class="vehicle-preview-image" src="/api/vehicle-icon?vehicle=${encodeURIComponent(tank.vehicle_dir)}" alt="" loading="lazy" />`;
    $("vehHeaderTitle").textContent = tank.display_name || tank.vehicle_dir || tank.key;
    $("vehHeaderDir").textContent = tank.vehicle_dir || "";
    const badge = $("vehHeaderBadge");
    badge.textContent = pillText;
    badge.className = `pill-badge ${pillClass}`;

    const vehState = getVehicleState(tank.key);
    const defs = defaultScales();
    const { amOverride, anmOverride, amScale, anmScale } = tankEffectiveScales(tank);
    const metaParts = [
      tank.nation || "",
      tank.tier ? `Tier ${tank.tier}` : "",
      `AM ${amScale}× · ANM ${anmScale === 1 ? "Stock (1×)" : `${anmScale}×`}`,
      exists ? `Local archive: ${formatBytes(st.size)}` : "Not built yet",
      vehState.loaded ? `${vehState.textures.length} textures (AM + ANM)` : "",
      st.marked ? "MIP badges on" : "",
    ].filter(Boolean);
    $("vehHeaderMeta").textContent = metaParts.join(" · ");

    const amSel = $("vehAmScale");
    if (amSel) {
      amSel.options[0].textContent = `Default (${defs.tank_am_scale}×)`;
      amSel.value = amOverride == null ? "" : String(amOverride);
    }
    const anmSel = $("vehAnmScale");
    if (anmSel) {
      anmSel.options[0].textContent = defs.tank_anm_scale === 1 ? "Default (1× Stock)" : `Default (${defs.tank_anm_scale}×)`;
      anmSel.value = anmOverride == null ? "" : String(anmOverride);
    }

    $("vehOptEnabled").checked = tank.enabled !== false;
    $("vehOptChassis").checked = Boolean(tank.include_chassis);
    $("vehOptBadges").checked = Boolean(tank.mark_badges);

    const skinDirs = vehState.skinDirs || [];
    const garageVeh = state.garage?.available ? state.garage.vehicles?.[tank.vehicle_dir] : null;
    const equippedSkins = new Set(garageVeh?.skin_dirs || []);
    const styleNames = new Map((garageVeh?.styles || []).filter((style) => style.is_3d)
      .map((style) => [style.models_set, style.name]));
    const skinsRow = $("vehSkinsRow");
    const skinsToggles = $("vehSkinsToggles");
    if (skinDirs.length > 0) {
      const enabledSkins = new Set(tank.include_skins_chassis || []);
      skinsToggles.innerHTML = skinDirs.map((skin) => `
        <label class="toggle-row">
          <input type="checkbox" data-veh-skin-chassis="${escapeHtml(skin)}" ${enabledSkins.has(skin) ? "checked" : ""} />
          <span>${escapeHtml(styleNames.get(skin) || skin)}</span>
          ${equippedSkins.has(skin) ? '<span class="pill pill-accent">Equipped</span>' : ""}
        </label>
      `).join("");
      skinsRow.hidden = false;
    } else {
      skinsToggles.innerHTML = "";
      skinsRow.hidden = true;
    }

    renderVehicleAttachments(garageVeh);
    const garageCamosRow = $("vehGarageCamosRow");
    const garageCamosList = $("vehGarageCamosList");
    if (garageCamosRow && garageCamosList) {
      const vehCamos = garageVeh?.camos || [];
      garageCamosRow.hidden = false;
      if (!state.garage?.available) {
        garageCamosList.innerHTML = '<p class="muted">Garage data is unavailable. Open the game hangar to update it.</p>';
      } else if (!vehCamos.length) {
        garageCamosList.innerHTML = '<p class="muted">No matched equipped camouflage patterns in the garage snapshot.</p>';
      } else if (state.savedCamoSelection === null) {
        garageCamosList.innerHTML = '<p class="muted">Loading camouflage patterns…</p>';
        loadCamoCatalog();
      } else {
        const textures = vehCamos.map((c) => state.camoCatalog.find((tex) => tex.entry === c.entry)).filter(Boolean);
        garageCamosList.innerHTML = vehCamos.map((c) => {
          const tex = textures.find((item) => item.entry === c.entry);
          const selected = state.camoSelection.has(c.entry);
          if (!tex) return `<p class="muted">${escapeHtml(c.name || c.entry)}: unavailable in this client</p>`;
          const reason = textureBuildLimit(tex, state.camoScale);
          const params = new URLSearchParams({ entry: tex.entry, variant: "vanilla", thumb: "1" });
          return `<article class="catalog-card camo-card">
            <button type="button" class="camo-card-preview" data-vehicle-camo-preview="${textures.indexOf(tex)}" aria-label="Inspect ${escapeHtml(tex.name)}"><img class="catalog-preview-image" src="/api/texture-image?${escapeHtml(params)}" alt="" loading="lazy" decoding="async"></button>
            <div class="catalog-card-name">${escapeHtml(c.name || tex.name)}</div>
            <div class="catalog-stats"><span class="pill">${escapeHtml(textureTargetLabel(tex, state.camoScale, reason))}</span>${tex.built ? '<span class="pill pill-green">Built</span>' : tex.cache_file ? '<span class="pill">Cached</span>' : ''}</div>
            <label class="toggle-row"><input type="checkbox" data-vehicle-camo="${escapeHtml(tex.entry)}" data-blocked="${Boolean(reason)}" ${selected ? 'checked' : ''} ${state.camoSaving || (reason && !selected) ? 'disabled' : ''}> ${escapeHtml(reason || 'Upscale')}</label>
          </article>`;
        }).join("");
        garageCamosList.onclick = (event) => {
          const button = event.target.closest("[data-vehicle-camo-preview]");
          if (button) openTextureComparison(textures, Number(button.dataset.vehicleCamoPreview));
        };
      }
    }

    const buildBtn = $("btnBuildVehicle");
    const scaleChanged = vehicleSelectionChanged(tank.key);
    buildBtn.textContent = (needsRebuild || scaleChanged) ? "Rebuild & Sync" : (exists && synced ? "Synced ✓" : "Build & Sync");
    buildBtn.disabled = !canQueueTarget(tank.key) || (exists && synced && !needsRebuild && !scaleChanged);
    $("btnVehicleRefresh").disabled = state.jobRunning || vehState.loading;
    $("btnDeleteVehicle").disabled = state.jobRunning;
  }

  function selectedAttachments() {
    return state.attachmentEdits ?? new Set(state.config?.attachment_ids || []);
  }

  function renderVehicleAttachments(vehicle) {
    const row = $("vehGarageAttachmentsRow");
    const list = $("vehGarageAttachmentsList");
    const attachments = vehicle?.attachments || [];
    if (!row || !list) return;
    row.hidden = !vehicle || (state.garage?.attachments_available && !attachments.length);
    if (row.hidden) {
      list.replaceChildren();
      return;
    }
    if (!attachments.length) {
      list.innerHTML = '<p class="muted">Open the hangar with the updated core mod to detect equipped attachments.</p>';
      return;
    }
    const selected = selectedAttachments();
    const status = state.status?.attachments;
    const savedIds = new Set(state.config?.attachment_ids || []);
    const previews = [];
    list.innerHTML = attachments.map((item) => {
      const assets = item.textures || [];
      const previewButtons = assets.map((asset) => {
        const name = asset.entry.split("/").at(-1).replace(/\.dds$/i, "");
        const params = new URLSearchParams({ attachment: item.id, entry: asset.entry, variant: "vanilla", thumb: "1" });
        const index = previews.push({
          attachment: item.id, entry: asset.entry, name, fourcc: asset.format,
          vw: asset.width, vh: asset.height,
          built: Boolean(status?.built && savedIds.has(item.id)),
        }) - 1;
        return `<button type="button" class="camo-card-preview" data-attachment-preview="${index}" aria-label="Inspect ${escapeHtml(name)}">
          <img class="catalog-preview-image" src="/api/texture-image?${escapeHtml(params)}" alt="" loading="lazy" decoding="async">
        </button>`;
      }).join("");
      const checked = selected.has(item.id);
      return `<article class="catalog-card camo-card">
        <div class="catalog-card-name">${escapeHtml(item.name || item.id)}</div>
        ${previewButtons}
        <label class="toggle-row"><input type="checkbox" data-attachment-id="${item.id}" ${checked ? "checked" : ""} ${state.attachmentSaving || (!checked && !assets.length) ? "disabled" : ""}>
          ${assets.length ? "Upscale shared textures (2×)" : escapeHtml(item.blocked_reason || "No supported textures")}
        </label>
      </article>`;
    }).join("");
    list.onclick = (event) => {
      const button = event.target.closest("[data-attachment-preview]");
      if (button) openTextureComparison(previews, Number(button.dataset.attachmentPreview));
    };
  }

  function renderAttachmentPackage() {
    const section = $("attachmentPackage");
    const status = state.status?.attachments;
    const selected = selectedAttachments();
    section.hidden = !selected.size && !status?.installed && !status?.error;
    const messages = { build: "Build pending", sync: "Install pending", remove: "Removal pending" };
    $("attachmentPackageStatus").textContent = status?.error || messages[status?.action]
      || (status?.installed ? "Synced" : "Use Apply & Sync to build selected attachments");
    const badge = $("attachmentPackageBadge");
    if (badge) {
      badge.textContent = status?.error ? "Issue"
        : status?.action === "build" ? "Not built"
        : status?.action === "sync" ? "Needs sync"
        : status?.action === "remove" ? "Removal pending"
        : status?.installed ? `Synced · ${selected.size}` : `${selected.size} selected`;
      badge.className = `pill-badge ${
        status?.error ? "pill-red"
        : status?.action ? "pill-amber"
        : status?.installed ? "pill-green"
        : "pill-neutral"
      }`;
    }
    const names = new Map((status?.items || []).map((item) => [item.id, item.name]));
    $("attachmentPackageItems").innerHTML = [...selected].map((id) =>
      `<label class="toggle-row"><input type="checkbox" data-attachment-id="${id}" checked ${state.attachmentSaving ? "disabled" : ""}> ${escapeHtml(names.get(id) || `Attachment ${id}`)}</label>`
    ).join("");
  }

  function renderCurrentAttachmentSelections() {
    const tank = state.config?.tanks.find((item) => item.key === state.activeVehicle);
    renderVehicleAttachments(state.garage?.vehicles?.[tank?.vehicle_dir]);
    renderAttachmentPackage();
  }

  function vehicleShownTextures(tankKey) {
    const vehState = getVehicleState(tankKey);
    const q = ($("vehTexSearch")?.value || "").trim().toLowerCase();
    const tType = $("vehTexType")?.value || "all";
    const builtOnly = Boolean($("vehTexBuiltOnly")?.checked);
    const cachedOnly = Boolean($("vehTexCachedOnly")?.checked);
    return vehState.textures.filter((tex) => {
      if (q) {
        const hay = `${tex.name} ${tex.rel_base} ${tex.part_label || ""} ${tex.skin || ""} ${tex.pkg}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      if (vehState.category === "skins") {
        if (!tex.skin) return false;
      } else if (vehState.category !== "all" && tex.part !== vehState.category) {
        return false;
      }
      if (tType !== "all" && tex.tex_type !== tType) return false;
      if (builtOnly && !tex.built) return false;
      if (cachedOnly && !tex.cache_file) return false;
      return true;
    });
  }

  function renderVehicleCategories(tankKey) {
    const bar = $("vehCategoryBar");
    if (!bar) return;
    const vehState = getVehicleState(tankKey);
    const counts = {};
    let skinCount = 0;
    for (const tex of vehState.textures) {
      counts[tex.part || "other"] = (counts[tex.part || "other"] || 0) + 1;
      if (tex.skin) skinCount += 1;
    }
    const defs = [
      { id: "all", label: "All", count: vehState.textures.length },
      { id: "hull", label: "Hull", count: counts.hull || 0 },
      { id: "turret", label: "Turret", count: counts.turret || 0 },
      { id: "gun", label: "Gun", count: counts.gun || 0 },
      { id: "chassis", label: "Chassis", count: counts.chassis || 0 },
      { id: "other", label: "Other", count: counts.other || 0 },
    ].filter((p) => p.id === "all" || p.count > 0);
    if (skinCount > 0) defs.push({ id: "skins", label: "3D Styles", count: skinCount });
    if (!defs.some((p) => p.id === vehState.category)) vehState.category = "all";
    bar.innerHTML = defs.map((p) => `
      <button type="button" class="map-cat-pill ${vehState.category === p.id ? "active" : ""}" role="tab" aria-selected="${vehState.category === p.id}" data-veh-cat="${escapeHtml(p.id)}">
        <span>${escapeHtml(p.label)}</span>
        <span class="map-cat-count">${p.count}</span>
      </button>
    `).join("");
  }

  function renderActiveVehicleTextures() {
    const key = state.activeVehicle;
    syncVehicleSelectors();
    const tank = (state.config?.tanks || []).find((t) => t.key === key);
    if (!tank) return;
    renderVehicleHeader(tank);
    renderVehicleCategories(key);
    const vehState = getVehicleState(key);
    const grid = $("vehTexGrid");
    const summary = $("vehTexSummary");
    if (vehState.loading) {
      summary.textContent = "Inspecting vehicle DDS textures…";
      grid.innerHTML = "";
      return;
    }
    const shown = vehicleShownTextures(key);
    summary.textContent = `${shown.length} of ${vehState.textures.length} textures`;
    grid.innerHTML = shown.map((tex, idx) => {
      const params = new URLSearchParams({ entry: tex.entry, variant: "vanilla", pkg: tex.pkg, thumb: "1" });
      const subLabel = tex.skin ? `${tex.part_label} · 3D: ${tex.skin}` : (tex.part_label || tex.pkg);
      const statusPill = tex.skipped
        ? '<span class="pill">Stock (1×)</span>'
        : tex.built
          ? '<span class="pill pill-green">Built</span>'
          : tex.cache_file
            ? '<span class="pill">Cached</span>'
            : '<span class="pill">Pending</span>';
      const dimsLabel = tex.skipped ? `${tex.vw}×${tex.vh} (Vanilla)` : `${tex.vw}×${tex.vh} → ${tex.tw}×${tex.th}`;
      return `<article class="catalog-card camo-card ${tex.skipped ? "tex-card-skipped" : ""}">
        <button class="camo-card-preview" type="button" data-veh-texture="${idx}" aria-label="Compare ${escapeHtml(tex.name)}">
          <img class="catalog-preview-image" src="/api/texture-image?${escapeHtml(params)}" alt="" loading="lazy" decoding="async">
        </button>
        <div class="catalog-card-name">${escapeHtml(tex.name)}</div>
        <div class="catalog-card-dir" title="${escapeHtml(`${tex.rel_base} (${tex.pkg})`)}">${escapeHtml(subLabel)}</div>
        <div class="catalog-stats">
          <span class="pill">${dimsLabel}</span>
          <span class="pill">${escapeHtml(tex.tex_type)} · ${escapeHtml(tex.fourcc)}</span>
          ${statusPill}
        </div>
      </article>`;
    }).join("") || '<p class="muted">No matching textures for this vehicle.</p>';
    grid.onclick = (event) => {
      const button = event.target.closest("[data-veh-texture]");
      if (button) openTextureComparison(shown, Number(button.dataset.vehTexture));
    };
  }

  async function loadActiveVehicleTextures(tankKey = state.activeVehicle, { force = false } = {}) {
    syncVehicleSelectors();
    const key = state.activeVehicle;
    const tank = (state.config?.tanks || []).find((t) => t.key === key);
    if (!tank) return;
    const vehState = getVehicleState(key);
    renderVehicleHeader(tank);
    if (vehState.loaded && !force) {
      renderActiveVehicleTextures();
      return;
    }
    vehState.loading = true;
    renderActiveVehicleTextures();
    try {
      const { amScale, anmScale } = tankEffectiveScales(tank);
      const qs = new URLSearchParams({
        nation: tank.nation,
        vehicle_dir: tank.vehicle_dir,
        include_chassis: tank.include_chassis ? "1" : "0",
        am_scale: String(amScale),
        anm_scale: String(anmScale),
      });
      const data = await apiFetch(`/api/tank-textures?${qs}`);
      vehState.textures = data.textures || [];
      vehState.skinDirs = data.skin_dirs || [];
      vehState.includeSkinsChassis = data.include_skins_chassis || [];
      vehState.loaded = true;
    } catch (err) {
      $("vehTexSummary").textContent = `Texture scan error: ${err.message}`;
    } finally {
      vehState.loading = false;
      renderActiveVehicleTextures();
    }
  }

  // =========================================================================
  // Tab 2: Shadows, Visuals & Proxy
  // =========================================================================

  function setShadowsDirty(dirty) {
    state.shadowsDirty = dirty;
    updateApplySyncButton();
  }

  function setSettingsDirty(dirty) {
    state.settingsDirty = dirty;
    updateApplySyncButton();
  }

  function renderShadows() {
    if (!state.shadowsDirty) {
      const sh = state.config?.shadows || {};
      $("shDynamicShadows").checked = Boolean(sh.dynamic_shadows);
      $("shContactShadows").checked = Boolean(sh.contact_shadows ?? true);
      $("shWaterEffects").checked = Boolean(sh.water_effects);
      $("shTerrainVisuals").checked = Boolean(sh.terrain_visuals);
      $("shCpuIoTuning").checked = Boolean(sh.cpu_io_tuning);
      $("shPCoresOnly").checked = Boolean(sh.p_cores_only ?? sh.cpu_io_tuning);
      $("shFramePacing").checked = Boolean(sh.frame_pacing);

      $("shProfile").value = sh.profile || "universal";
      $("shMaxFrameLatency").value = sh.max_frame_latency ?? 1;
      $("shExePatch").checked = Boolean(sh.exe_shadow_patch);
      $("shExtendDetail").checked = Boolean(sh.extend_shadow_detail);
      $("shGodrays").checked = Boolean(sh.volumetric_godrays);
      $("shAsmStatic").checked = Boolean(sh.asm_static_shadows);
      $("shUniversalAtlas").checked = Boolean(sh.universal_atlas);
      $("shAtlasScale").value = String(sh.atlas_scale ?? 3);
    }

    const ns = state.status?.native_shadow || {};
    const pills = [];
    if (ns.exe_state != null) {
      const exeCls = ns.exe_state === "PATCHED"
        ? "pill-green"
        : ns.exe_state === "STOCK"
          ? "pill-neutral"
          : ns.exe_state === "MISSING"
            ? "pill-red"
            : "pill-amber";
      pills.push(`<span class="pill-badge ${exeCls}">EXE: ${escapeHtml(ns.exe_state)}</span>`);
    }
    const proxyStates = {
      current: ["pill-green", "Current"],
      outdated: ["pill-amber", "Outdated"],
      unrecognized: ["pill-red", "Unrecognized"],
      absent: ["pill-neutral", "Not installed"],
    };
    if (proxyStates[ns.proxy_state]) {
      const [cls, text] = proxyStates[ns.proxy_state];
      pills.push(`<span class="pill-badge ${cls}">D3D11 Proxy: ${text}</span>`);
    } else if (ns.proxy_installed != null) {
      pills.push(`<span class="pill-badge ${ns.proxy_installed ? "pill-green" : "pill-neutral"}">D3D11 Proxy: ${ns.proxy_installed ? "Installed" : "Not Installed"}</span>`);
    }
    if (ns.atlas_scale != null) {
      pills.push(`<span class="pill-badge pill-blue">Atlas: ${escapeHtml(ns.atlas_scale)}×</span>`);
    }
    if (pills.length === 0) {
      pills.push(`<span class="pill-badge pill-neutral">Native status unavailable</span>`);
    }
    $("nativeStatusStrip").innerHTML = pills.join("");

    const warnEl = $("nativeVersionWarn");
    if (warnEl) {
      if (ns.version_match === false) {
        const expected = ns.expected_version ? ` (${ns.expected_version})` : "";
        warnEl.textContent = `Installed WoT version does not match TankPort's verified native EXE version${expected}. VFS Core sync still works.`;
        warnEl.hidden = false;
      } else {
        warnEl.textContent = "";
        warnEl.hidden = true;
      }
    }

    const vramLine = $("shVramLine");
    if (vramLine) {
      vramLine.innerHTML = `VRAM streaming profile: ${escapeHtml(state.config?.profile || "enthusiast")} — change in <a href="#" data-goto-tab="settings">Settings</a>`;
    }
    applyShadowDeps(false);
    renderShadowFeatureChips();
  }

  const SHADOW_CHIPS = {
    applied: ["pill-green", "Applied"],
    pending: ["pill-amber", "Pending apply"],
    blocked: ["pill-red", "Blocked"],
    inactive: ["pill-neutral", "Inactive"],
  };

  function renderShadowFeatureChips() {
    const features = state.status?.shadow_features;
    document.querySelectorAll("#panel-shadows [data-sh-state]").forEach((el) => {
      const info = features?.[el.dataset.shState];
      const chip = info && SHADOW_CHIPS[info.state];
      el.innerHTML = chip
        ? `<span class="pill-badge ${chip[0]}"${info.detail ? ` title="${escapeHtml(info.detail)}"` : ""}>${chip[1]}</span>`
        : "";
    });
  }

  // Keeps dependent controls consistent. Only a user edit changes values; a render
  // shows the saved config as-is (greyed out with a hint if it is inconsistent).
  function applyShadowDeps(fromUser) {
    const stock = $("shProfile").value === "stock";
    const exe = $("shExePatch");
    const extend = $("shExtendDetail");
    const atlas = $("shUniversalAtlas");
    if (fromUser && !exe.checked && extend.checked) {
      extend.checked = false;
    }
    const setOff = (el, off, wrapSel) => {
      el.disabled = off;
      el.closest(wrapSel)?.classList.toggle("is-disabled", off);
    };
    for (const id of ["shPCoresOnly", "shExePatch", "shGodrays", "shAsmStatic"]) {
      setOff($(id), stock, ".toggle-card");
    }
    setOff(extend, stock || !exe.checked, ".toggle-card");
    setOff(atlas, stock, ".toggle-row");
    setOff($("shAtlasScale"), stock || !atlas.checked, ".atlas-scale-wrap");
    const needsProxy = !atlas.checked && !$("shPCoresOnly").checked;
    setOff($("shMaxFrameLatency"), stock || needsProxy, ".form-group");
    const noVram = state.config?.profile === "stock";
    setOff($("shFramePacing"), noVram, ".toggle-card");

    const showHint = (id, text) => {
      const el = $(id);
      el.textContent = text || "";
      el.hidden = !text;
    };
    showHint("shProfileHint", stock ? "Stock: Save & Apply removes all native patches" : "");
    showHint("shExtendDetailHint", !stock && !exe.checked ? "Needs EXE Shadow Patch" : "");
    showHint("shMaxFrameLatencyHint", !stock && needsProxy ? "Needs D32 Shadow Atlas or P-core Pinning (D3D11 proxy)" : "");
    showHint("shFramePacingHint", noVram ? "Needs a VRAM streaming profile other than stock" : "");
  }

  function collectShadowsConfig() {
    return {
      ...(state.config?.shadows || {}),
      dynamic_shadows: $("shDynamicShadows").checked,
      contact_shadows: $("shContactShadows").checked,
      water_effects: $("shWaterEffects").checked,
      terrain_visuals: $("shTerrainVisuals").checked,
      cpu_io_tuning: $("shCpuIoTuning").checked,
      p_cores_only: $("shPCoresOnly").checked,
      frame_pacing: $("shFramePacing").checked,
      profile: $("shProfile").value,
      max_frame_latency: (() => {
        const v = parseInt($("shMaxFrameLatency").value, 10);
        return Number.isFinite(v) ? Math.min(16, Math.max(0, v)) : 1;
      })(),
      exe_shadow_patch: $("shExePatch").checked,
      extend_shadow_detail: $("shExtendDetail").checked,
      volumetric_godrays: $("shGodrays").checked,
      asm_static_shadows: $("shAsmStatic").checked,
      universal_atlas: $("shUniversalAtlas").checked,
      atlas_scale: Number($("shAtlasScale").value) || 3,
    };
  }

  // =========================================================================
  // Tab 3: Browse All Client Tanks
  // =========================================================================

  async function loadCatalog(rescan = false) {
    const q = $("catalogSearch").value.trim();
    const nation = $("catalogNation").value;
    const tier = $("catalogTier").value;
    const qs = new URLSearchParams();
    if (q) qs.set("q", q);
    if (nation) qs.set("nation", nation);
    if (tier) qs.set("tier", tier);
    if (rescan) qs.set("rescan", "1");

    $("catalogSummary").textContent = "Loading catalog...";
    try {
      const data = await apiFetch(`/api/catalog?${qs.toString()}`);
      state.catalog = data.vehicles || data.catalog || (Array.isArray(data) ? data : []);
      state.catalogPage = 1;

      if ($("catalogNation").options.length <= 1 && state.catalog.length > 0) {
        const nations = [...new Set(state.catalog.map((v) => v.nation).filter(Boolean))].sort();
        nations.forEach((n) => {
          const opt = document.createElement("option");
          opt.value = n;
          opt.textContent = n;
          $("catalogNation").appendChild(opt);
        });
      }
      if (!q && !nation && !tier) {
        $("tabCountCatalog").textContent = String(state.catalog.length);
      }
      renderCatalogPage();
    } catch (err) {
      $("catalogSummary").textContent = `Catalog error: ${err.message}`;
    }
  }

  function renderCatalogPage() {
    const garageOnly = Boolean($("catalogGarageOnly")?.checked);
    const garageVehicles = state.garage?.available ? (state.garage.vehicles || {}) : null;
    const garageWrap = $("catalogGarageWrap");
    if (garageWrap) {
      garageWrap.hidden = !garageVehicles;
      if (garageVehicles && $("catalogGarageLabel")) {
        const gCount = state.catalog.filter((v) => Boolean(garageVehicles[v.vehicle_dir])).length;
        $("catalogGarageLabel").textContent = `In My Garage (${gCount})`;
      }
    }
    const hintBanner = $("garageHintBanner");
    if (hintBanner) hintBanner.hidden = Boolean(state.garage?.available);

    const items = garageOnly && garageVehicles
      ? state.catalog.filter((v) => Boolean(garageVehicles[v.vehicle_dir]))
      : state.catalog;
    const totalPages = Math.max(1, Math.ceil(items.length / PAGE_SIZE));
    state.catalogPage = Math.min(state.catalogPage, totalPages);
    const start = (state.catalogPage - 1) * PAGE_SIZE;
    const slice = items.slice(start, start + PAGE_SIZE);

    $("catalogSummary").textContent = `${items.length} vehicle${items.length === 1 ? "" : "s"} • Page ${state.catalogPage} of ${totalPages}`;

    const configuredByDir = new Map((state.config?.tanks || []).map((t) => [`${t.nation}:${t.vehicle_dir}`, t]));
    const grid = $("catalogGrid");

    if (slice.length === 0) {
      grid.innerHTML = `<p class="muted">No matching vehicles found.</p>`;
    } else {
      grid.innerHTML = slice
        .map((v) => {
          const existingTank = configuredByDir.get(`${v.nation}:${v.vehicle_dir}`);
          const styleCount = Array.isArray(v.skin_dirs) ? v.skin_dirs.length : 0;
          const gVeh = garageVehicles ? garageVehicles[v.vehicle_dir] : null;
          const equipped3d = (gVeh?.styles || []).filter((s) => s.is_3d);
          const styleBadge = equipped3d.length > 0
            ? `<span class="pill pill-accent" title="Equipped 3D style: ${escapeHtml(equipped3d.map((s) => s.name).join(", "))}">3D: ${escapeHtml(equipped3d[0].name)}</span>`
            : "";
          return `
            <article class="catalog-card">
              ${vehiclePreview(v.vehicle_dir)}
              <div class="catalog-card-head">
                <div>
                  <div class="catalog-card-name">${escapeHtml(v.display_name || v.vehicle_dir)}</div>
                  <div class="catalog-card-dir">${escapeHtml(v.vehicle_dir)}</div>
                </div>
                <span class="pill">T${v.tier ?? "?"}</span>
              </div>
              <div class="catalog-stats">
                <span class="pill">${escapeHtml(v.nation)}</span>
                <span class="pill">${v.hd_texture_count ?? 0} HD tex</span>
                ${styleCount > 0 ? `<span class="pill">${styleCount} 3D style${styleCount > 1 ? "s" : ""}</span>` : ""}
                ${gVeh ? '<span class="pill pill-green">In Garage</span>' : ""}
                ${styleBadge}
              </div>
              ${existingTank
                ? `<button class="btn btn-secondary btn-sm" data-manage-added-tank="${escapeHtml(existingTank.key)}">Manage in My Vehicles</button>`
                : `<button
                    class="btn btn-primary btn-sm btn-add-catalog"
                    data-nation="${escapeHtml(v.nation)}"
                    data-dir="${escapeHtml(v.vehicle_dir)}"
                    data-name="${escapeHtml(v.display_name || v.vehicle_dir)}"
                    data-tier="${v.tier ?? ""}"
                  >+ Add to 4K</button>`}
            </article>
          `;
        })
        .join("");
    }

    $("catalogPagination").innerHTML =
      totalPages > 1
        ? `
        <button class="btn btn-secondary btn-sm" id="btnPrevPage" ${state.catalogPage <= 1 ? "disabled" : ""}>Previous</button>
        <span class="muted">Page ${state.catalogPage} / ${totalPages}</span>
        <button class="btn btn-secondary btn-sm" id="btnNextPage" ${state.catalogPage >= totalPages ? "disabled" : ""}>Next</button>
      `
        : "";
  }

  function renderPagination(el, page, pages, dataAttr) {
    el.innerHTML = pages > 1 ? `
      <button class="btn btn-secondary btn-sm" ${dataAttr}="-1" ${page <= 1 ? "disabled" : ""}>Previous</button>
      <span class="muted">Page ${page} / ${pages}</span>
      <button class="btn btn-secondary btn-sm" ${dataAttr}="1" ${page >= pages ? "disabled" : ""}>Next</button>` : "";
  }

  function switchVehicleView(view) {
    state.vehicleView = view === "catalog" ? "catalog" : "mine";
    document.querySelectorAll("[data-vehicle-view]").forEach((button) => {
      const active = button.dataset.vehicleView === state.vehicleView;
      button.classList.toggle("active", active);
      button.setAttribute("aria-selected", String(active));
    });
    $("myVehiclesView").hidden = state.vehicleView !== "mine";
    $("vehiclesCatalog").hidden = state.vehicleView !== "catalog";
    if (state.vehicleView === "mine") {
      loadActiveVehicleTextures(state.activeVehicle);
    } else if (state.catalog.length === 0) {
      loadCatalog();
    }
  }

  function getMapState(mapKey) {
    if (!state.maps[mapKey]) {
      state.maps[mapKey] = {
        textures: [],
        categories: [],
        category: "all",
        chosen: new Set(),
        saved: null,
        scale: 4,
        savedScale: 4,
        scaleOverride: null,
        savedScaleOverride: null,
        normalScale: 2,
        savedNormalScale: 2,
        normalScaleOverride: null,
        savedNormalScaleOverride: null,
        saving: false,
        detailsOpen: false,
        page: 1,
        package: null,
      };
    }
    return state.maps[mapKey];
  }

  function syncMapSelectors() {
    const maps = state.status?.maps || [];
    $("tabCountMaps").textContent = String(maps.length);
    if (maps.length && !maps.some((m) => m.key === state.activeMap)) {
      state.activeMap = maps[0].key;
    } else if (!maps.length) {
      state.activeMap = "";
    }
    const emptyEl = $("mapsEmptyState");
    const wsEl = $("mapWorkspace");
    if (emptyEl) emptyEl.hidden = maps.length > 0;
    if (wsEl) wsEl.hidden = maps.length === 0;
    const strip = $("mapsListStrip");
    if (strip) {
      strip.innerHTML = maps.map((pkg) => {
        const { cls, installed, conflict } = mapPackageBadge(pkg);
        const dotCls = conflict ? "dot-amber" : installed ? "dot-green" : cls === "pill-amber" ? "dot-amber" : "";
        const active = pkg.key === state.activeMap;
        return `<button type="button" class="map-chip ${active ? "active" : ""} ${pkg.enabled === false ? "disabled-chip" : ""}" role="tab" aria-selected="${active}" data-select-active-map="${escapeHtml(pkg.key)}">
          <span class="map-chip-dot ${dotCls}"></span>
          <span>${escapeHtml(pkg.name)}</span>
          <span class="map-chip-meta">${pkg.selected_count} · AM ${pkg.scale}× · NM ${pkg.normal_scale}×</span>
        </button>`;
      }).join("");
    }
  }

  async function loadClientMapList() {
    const sel = $("addMapSelect");
    const btn = $("btnAddMap");
    if (!sel || !btn) return;
    try {
      const data = await apiFetch("/api/maps/catalog");
      state.clientMaps = data.maps || [];
      const available = state.clientMaps.filter((m) => !m.configured);
      sel.replaceChildren(
        ...(available.length
          ? available.map((m) => new Option(`${m.name} (${m.map_id})`, m.map_id))
          : [new Option("All client maps added", "")])
      );
      btn.disabled = !available.length || state.jobRunning;
    } catch {
      sel.replaceChildren(new Option("Unavailable", ""));
      btn.disabled = true;
    }
  }

  function shortTexFolder(entry) {
    const parts = String(entry || "").split("/");
    if (parts.length <= 2) return entry;
    return parts.slice(Math.max(0, parts.length - 3), -1).join("/");
  }

  function mapTextureCard(tex, index, dimensions, control = "") {
    const params = new URLSearchParams({ map: tex.map, entry: tex.entry, variant: "vanilla", thumb: "1" });
    const sharedCount = Array.isArray(tex.shared_maps) ? tex.shared_maps.length : 0;
    const originText = tex.local
      ? "Map-local"
      : sharedCount > 0
        ? `Shared · ${sharedCount} map${sharedCount === 1 ? "" : "s"}`
        : "Shared";
    const originTitle = tex.local
      ? `Stored in ${tex.pkg}`
      : sharedCount > 0
        ? `Shared across ${tex.shared_maps.join(", ")} (${tex.pkg})`
        : `Shared package (${tex.pkg})`;
    const folder = shortTexFolder(tex.entry);
    const textureKind = tex.normal ? "NM" : "AM";
    const typeCls = tex.normal ? "pill-type-nm" : "pill-type-am";
    const subLabel = tex.category_label ? `${tex.category_label} · ${folder}` : folder;
    const statusPill = tex.built
      ? '<span class="pill pill-green">Built</span>'
      : tex.cache_file
        ? '<span class="pill">Cached</span>'
        : "";
    const atlasPill = tex.atlas
      ? `<span class="pill pill-accent" title="Coupled atlas: ${escapeHtml(tex.atlas)} (${(tex.atlas_tiles || []).length} tiles)">Atlas</span>`
      : "";
    return `<article class="catalog-card camo-card">
      <button class="camo-card-preview" type="button" data-map-texture="${index}" aria-label="Inspect ${escapeHtml(tex.name)}">
        <img class="catalog-preview-image" src="/api/texture-image?${escapeHtml(params)}" alt="" loading="lazy" decoding="async">
      </button>
      <div class="catalog-card-name">${escapeHtml(tex.name)}</div>
      <div class="catalog-card-dir" title="${escapeHtml(`${tex.entry} (${tex.pkg})`)}">${escapeHtml(subLabel)}</div>
      <div class="catalog-stats">
        <span class="pill ${typeCls}">${textureKind}</span>
        <span class="pill">${escapeHtml(dimensions)}</span>
        <span class="pill" title="${escapeHtml(originTitle)}">${escapeHtml(originText)}</span>
        ${atlasPill}
        ${statusPill}
      </div>
      ${control}
    </article>`;
  }

  function mapShownTextures(mapKey, ignoreCategory = false) {
    const map = getMapState(mapKey);
    const q = ($("mapSearch")?.value || "").trim().toLowerCase();
    const builtOnly = Boolean($("mapBuiltOnly")?.checked);
    const selectedOnly = Boolean($("mapSelectedOnly")?.checked);
    const unselectedOnly = Boolean($("mapUnselectedOnly")?.checked);
    const origin = $("mapOriginFilter")?.value || "all";
    const texType = $("mapTypeFilter")?.value || "all";
    return map.textures.filter((tex) => {
      if (q) {
        const hay = `${tex.name} ${tex.entry} ${tex.category_label || ""} ${tex.pkg} ${tex.atlas || ""}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      if (!ignoreCategory) {
        if (map.category === "blocked") {
          if (!textureBuildLimit(tex, map)) return false;
        } else if (map.category !== "all" && tex.category !== map.category) {
          return false;
        }
      }
      if (builtOnly && !tex.built) return false;
      const isChosen = map.chosen.has(tex.entry);
      if (selectedOnly && !isChosen) return false;
      if (unselectedOnly && isChosen) return false;
      if (origin === "local" && !tex.local) return false;
      if (origin === "shared" && tex.local) return false;
      if (texType === "albedo" && tex.normal) return false;
      if (texType === "normal" && !tex.normal) return false;
      return true;
    });
  }

  function renderMapCategories(mapKey) {
    const bar = $("mapCategoryBar");
    if (!bar) return;
    const map = getMapState(mapKey);
    const counts = {};
    let totalElig = 0;
    let totalSel = 0;
    let totalBlocked = 0;
    for (const tex of map.textures) {
      const blocked = Boolean(textureBuildLimit(tex, map));
      const selected = map.chosen.has(tex.entry);
      if (blocked) totalBlocked += 1;
      else totalElig += 1;
      if (selected) totalSel += 1;
      const cid = tex.category || "other";
      const c = counts[cid] || (counts[cid] = { eligible: 0, selected: 0 });
      if (!blocked) c.eligible += 1;
      if (selected) c.selected += 1;
    }
    const pills = [
      { id: "all", label: "All", count: `${totalSel}/${totalElig}` },
      ...(map.categories || []).map((cat) => {
        const c = counts[cat.id] || { eligible: 0, selected: 0 };
        return { id: cat.id, label: cat.label, count: `${c.selected}/${c.eligible}` };
      }),
    ];
    if (totalBlocked > 0) {
      pills.push({ id: "blocked", label: "Blocked", count: String(totalBlocked) });
    }
    if (!pills.some((p) => p.id === map.category)) map.category = "all";
    bar.innerHTML = pills.map((p) =>
      `<button type="button" class="map-cat-pill ${map.category === p.id ? "active" : ""}" role="tab" aria-selected="${map.category === p.id}" data-map-cat="${escapeHtml(p.id)}">
        <span>${escapeHtml(p.label)}</span>
        <span class="map-cat-count">${escapeHtml(p.count)}</span>
      </button>`
    ).join("");
  }

  function renderActiveMapCatalog() {
    const mapKey = state.activeMap;
    if (!mapKey) {
      syncMapSelectors();
      updateMapControls();
      return;
    }
    const map = getMapState(mapKey);
    renderMapCategories(mapKey);
    const grid = $("mapGrid");
    const summary = $("mapSummary");
    const shown = mapShownTextures(mapKey);
    const pages = Math.max(1, Math.ceil(shown.length / PAGE_SIZE));
    map.page = Math.max(1, Math.min(map.page, pages));
    const start = (map.page - 1) * PAGE_SIZE;
    const page = shown.slice(start, start + PAGE_SIZE);
    summary.textContent = `${shown.length} of ${map.textures.length} textures · Page ${map.page} of ${pages}`;
    grid.innerHTML = page.map((tex, i) => {
      const idx = start + i;
      const disabledReason = textureBuildLimit(tex, map);
      return mapTextureCard(tex, idx, textureTargetLabel(tex, map, disabledReason),
        `<label class="toggle-row"><input type="checkbox" data-select-map="${idx}" ${disabledReason ? 'class="texture-ineligible"' : ""}
          ${map.chosen.has(tex.entry) ? "checked" : disabledReason ? "disabled" : ""}>
          ${escapeHtml(disabledReason || "Upscale")}</label>`);
    }).join("") || '<p class="muted">No matching map textures.</p>';
    renderPagination($("mapPagination"), map.page, pages, "data-map-page");
    grid.onclick = (event) => {
      const button = event.target.closest("[data-map-texture]");
      if (button) openTextureComparison(shown, Number(button.dataset.mapTexture));
    };
    grid.onchange = (event) => {
      const idx = event.target.dataset.selectMap;
      if (idx === undefined) return;
      const tex = shown[Number(idx)];
      if (!tex) return;
      const checked = event.target.checked;
      const coupled = Array.isArray(tex.atlas_tiles) && tex.atlas_tiles.length > 1
        ? tex.atlas_tiles.filter((entry) => {
            const rec = map.textures.find((item) => item.entry === entry);
            return rec && !textureBuildLimit(rec, map);
          })
        : [tex.entry];
      for (const entry of coupled) {
        if (checked) map.chosen.add(entry);
        else map.chosen.delete(entry);
      }
      if (coupled.length > 1) {
        toast(`${checked ? "Selected" : "Cleared"} ${coupled.length} coupled tiles in ${tex.atlas}`, "ok");
        renderActiveMapCatalog();
        return;
      }
      if ($("mapSelectedOnly").checked || $("mapUnselectedOnly").checked) renderActiveMapCatalog();
      else updateMapControls();
    };
    updateMapControls();
  }

  async function loadMapCatalog(mapKey = state.activeMap, { rescan = false } = {}) {
    syncMapSelectors();
    if (!mapKey) {
      updateMapControls();
      return;
    }
    state.activeMap = mapKey;
    const map = getMapState(mapKey);
    $("mapSummary").textContent = rescan ? "Rescanning client packages for map textures…" : "Scanning map textures…";
    try {
      const qs = new URLSearchParams({ map: mapKey });
      if (rescan) qs.set("rescan", "1");
      const data = await apiFetch(`/api/map-albedo?${qs}`);
      const dirty = mapSelectionChanged(mapKey);
      map.textures = data.textures || [];
      map.categories = data.categories || [];
      map.package = data.package;
      map.saved = savedTexturePaths(data);
      map.savedScale = data.scale;
      map.savedScaleOverride = data.scale_override ?? null;
      map.savedNormalScale = data.normal_scale;
      map.savedNormalScaleOverride = data.normal_scale_override ?? null;
      if (!dirty) {
        map.chosen = new Set(map.saved);
        map.scale = map.savedScale;
        map.scaleOverride = map.savedScaleOverride;
        map.normalScale = map.savedNormalScale;
        map.normalScaleOverride = map.savedNormalScaleOverride;
      }
      renderActiveMapCatalog();
    } catch (err) {
      $("mapSummary").textContent = `Map catalog error: ${err.message}`;
    }
  }

  function savedTexturePaths(data) {
    return new Set([...data.missing, ...data.textures.filter((tex) => tex.selected).map((tex) => tex.entry)]);
  }

  // Decals share a client atlas capped at 1024 px; other map textures cap at 4096 px (and atlases at 8192 px).
  const isDecal = (tex) => String(tex.entry || "").toLowerCase().startsWith("maps/decals_pbs/");
  const sizeCap = (tex) => (isDecal(tex) ? 1024 : 4096);
  const ATLAS_MAX_DIM = 8192;

  function requestedTextureScale(tex, scale) {
    if (typeof scale === "number") return scale;
    if (tex.coupled_scales) return Math.min(scale.scale, scale.normalScale);
    return tex.normal ? scale.normalScale : scale.scale;
  }

  function effectiveScale(tex, scale) {
    scale = requestedTextureScale(tex, scale);
    const longest = Math.max(tex.vw, tex.vh);
    const cap = sizeCap(tex);
    const atlasDim = Number(tex.atlas_max_dim || 0);
    const fits = (f) => longest * f <= cap && (!atlasDim || atlasDim * f <= ATLAS_MAX_DIM);
    if (scale === 4 && !fits(4) && fits(2)) return 2;
    return scale;
  }

  function textureBuildLimit(tex, scale) {
    if (tex.blocker) return tex.blocker;
    if (tex.supported === false) return "Unsupported layout";
    const cap = sizeCap(tex);
    const eff = effectiveScale(tex, scale);
    if (Math.max(tex.vw, tex.vh) * eff > cap) return `Exceeds ${cap} px`;
    if (tex.atlas_max_dim && tex.atlas_max_dim * eff > ATLAS_MAX_DIM) return `Exceeds ${ATLAS_MAX_DIM} px atlas`;
    return "";
  }

  function bindBulkTextureSelection(button, results, chosen, scale, render, label = "results") {
    const eligible = results.filter((tex) => !textureBuildLimit(tex, scale));
    const allSelected = eligible.length > 0 && eligible.every((tex) => chosen.has(tex.entry));
    button.textContent = allSelected ? `Clear ${label}` : `Select all ${label} (${eligible.length})`;
    button.onclick = eligible.length ? () => {
      for (const tex of eligible) {
        if (allSelected) chosen.delete(tex.entry);
        else chosen.add(tex.entry);
      }
      render();
    } : null;
  }

  function textureTargetLabel(tex, scale, limited) {
    const source = `${tex.vw}×${tex.vh}`;
    if (limited) return source;
    const eff = effectiveScale(tex, scale);
    const suffix = eff !== requestedTextureScale(tex, scale) ? ` (${eff}× cap)` : "";
    return `${source} → ${tex.vw * eff}×${tex.vh * eff}${suffix}`;
  }

  function unavailableTextures(textures, chosen, scale) {
    if (!chosen.size) return [];
    const available = new Set(textures.filter((tex) => chosen.has(tex.entry) && !textureBuildLimit(tex, scale)).map((tex) => tex.entry));
    return [...chosen].filter((entry) => !available.has(entry));
  }

  function selectionChanged(saved, chosen, savedScale, scale) {
    return saved !== null && (savedScale !== scale || saved.size !== chosen.size || [...chosen].some((entry) => !saved.has(entry)));
  }

  function mapSelectionChanged(mapKey = state.activeMap) {
    const map = getMapState(mapKey);
    return selectionChanged(map.saved, map.chosen, map.savedScaleOverride, map.scaleOverride)
      || map.savedScale !== map.scale
      || map.savedNormalScaleOverride !== map.normalScaleOverride
      || map.savedNormalScale !== map.normalScale;
  }

  function mapPackageBadge(pkg) {
    const active = pkg && targetBadgeState(`map:${pkg.key}`);
    if (active) {
      return {
        text: active.text,
        cls: active.cls,
        installed: Boolean(pkg.installed && pkg.ok && !pkg.local_differs),
        conflict: pkg.status === "conflict" || pkg.status === "error",
      };
    }
    const conflict = pkg?.status === "conflict" || pkg?.status === "error";
    const installed = Boolean(pkg?.installed && pkg.ok && !pkg.local_differs);
    const text = !pkg ? "Checking…"
      : conflict ? "Install issue"
      : pkg.built && pkg.rebuild ? "Rebuild needed"
      : pkg.installed && !pkg.ok ? "Installed package needs attention"
      : installed ? "Installed"
      : pkg.local_differs ? "Earlier build installed"
      : pkg.desired && !pkg.installed ? "Needs sync"
      : pkg.built ? "Ready to install"
      : pkg.selected_count ? "Not built" : "None selected";
    const cls = conflict || pkg?.rebuild || pkg?.ok === false || pkg?.local_differs
      ? "pill-amber" : installed ? "pill-green" : "pill-neutral";
    return { text, cls, installed, conflict };
  }

  function parseStatusDetail(raw) {
    const text = String(raw || "").trim();
    if (!text) return { summary: "", items: [] };
    const parts = text.split(/;\s+/).map((s) => s.trim()).filter(Boolean);
    if (parts.length <= 1) return { summary: parts[0] || "", items: [] };
    const reasonCounts = new Map();
    for (const part of parts) {
      const idx = part.indexOf(": ");
      const reason = idx > 0 ? part.slice(idx + 2).trim() : part;
      reasonCounts.set(reason, (reasonCounts.get(reason) || 0) + 1);
    }
    const topReason = [...reasonCounts.entries()].sort((a, b) => b[1] - a[1])[0]?.[0] || "";
    const summary = topReason
      ? `Previous build has ${parts.length} outdated entries (${topReason})`
      : `Previous build has ${parts.length} items requiring rebuild`;
    return { summary, items: parts };
  }

  function renderMapSummaries() {
    const container = $("mapCardsContainer");
    const maps = state.status?.maps || [];
    const tabCountMaps = $("tabCountMaps");
    if (tabCountMaps) tabCountMaps.textContent = String(maps.length);
    if (!container) return;
    container.innerHTML = maps.map((pkg) => {
      const { text, cls, installed, conflict } = mapPackageBadge(pkg);
      const mapState = getMapState(pkg.key);
      mapState.package = pkg;
      const busy = state.jobRunning || mapState.saving;
      const buildBlocked = mapState.saving || !canQueueTarget(`map:${pkg.key}`) || !pkg.selected_count;
      const readyToInstallOnly = Boolean(pkg.built && !pkg.rebuild && !conflict && !installed);
      const primaryAction = readyToInstallOnly ? "install" : "build-install";
      const primaryLabel = readyToInstallOnly
        ? (pkg.installed && pkg.local_differs ? "Reinstall" : "Install")
        : (pkg.built && pkg.rebuild ? "Rebuild & Install" : "Build & Install");
      const primaryDisabled = readyToInstallOnly ? busy : (buildBlocked || (installed && !pkg.rebuild));
      const rawTitle = pkg.local_ok === false ? pkg.local_detail : (pkg.ok === false ? pkg.detail : "");
      const titleAttr = parseStatusDetail(rawTitle).summary;
      return `
        <article class="card package-summary ${pkg.enabled === false ? "disabled-card" : ""}" data-map-key="${escapeHtml(pkg.key)}">
          <div>
            <div class="core-title-row">
              <h2 class="card-title">${escapeHtml(pkg.name)} Map Textures</h2>
              <span class="pill-badge ${cls}" data-map-badge="${escapeHtml(pkg.key)}" title="${escapeHtml(titleAttr)}" role="status">${escapeHtml(text)}</span>
            </div>
            <div class="card-meta">
              <span>${pkg.selected_count} selected · AM ${pkg.scale}× · NM ${pkg.normal_scale}×</span>
              <code>${escapeHtml(pkg.wotmod)}</code>
              <span>${pkg.built ? `${formatBytes(pkg.size)}${pkg.marked ? " · MIP badges" : ""}` : ""}</span>
            </div>
          </div>
          <div class="card-actions">
            <label class="toggle-row">
              <input type="checkbox" class="chk-map-enabled" data-map-enabled="${escapeHtml(pkg.key)}" ${pkg.enabled !== false ? "checked" : ""} ${mapState.saving ? "disabled" : ""} />
              <span>Enabled</span>
            </label>
            <button class="btn btn-secondary btn-sm" data-browse-map="${escapeHtml(pkg.key)}">Manage</button>
            <button class="btn btn-primary btn-sm" data-map-primary="${primaryAction}" data-map-target="${escapeHtml(pkg.key)}" ${primaryDisabled ? "disabled" : ""}>${primaryLabel}</button>
          </div>
        </article>`;
    }).join("") || '<p class="muted">No map packages configured. Click + Add Map to open the Maps workspace.</p>';
  }

  function updateMapControls() {
    const mapKey = state.activeMap;
    syncMapSelectors();
    if (!mapKey) {
      renderMapSummaries();
      updateApplySyncButton();
      return;
    }
    const map = getMapState(mapKey);
    const { textures, chosen, saving } = map;
    const bulk = $("btnBulkMap");
    const catLabel = map.category === "all"
      ? "results"
      : (map.categories || []).find((c) => c.id === map.category)?.label || "results";
    bindBulkTextureSelection(bulk, mapShownTextures(mapKey), chosen, map, renderActiveMapCatalog, catLabel);
    const unavailable = unavailableTextures(textures, chosen, map).length;
    $("mapSelection").textContent = `${chosen.size} selected${unavailable ? ` · ${unavailable} unavailable` : ""}`;
    $("btnRemoveMissingMap").hidden = !unavailable;
    $("btnRemoveMissingMap").disabled = saving;
    bulk.disabled = saving || !bulk.onclick;

    const pkg = map.package || (state.status?.maps || []).find((m) => m.key === mapKey);
    const changed = mapSelectionChanged(mapKey);
    const defaults = defaultScales();
    $("mapScale").options[0].textContent = `Default (${defaults.map_scale}×)`;
    $("mapScale").value = map.scaleOverride ?? "";
    $("mapNormalScale").options[0].textContent = `Default (${defaults.map_normal_scale}×)`;
    $("mapNormalScale").value = map.normalScaleOverride ?? "";

    const eligible = textures.filter((tex) => !textureBuildLimit(tex, map));
    const unselectedEligible = eligible.filter((tex) => !chosen.has(tex.entry));
    const banner = $("mapDiscoveryBanner");
    if (banner) {
      if (unselectedEligible.length > 0 && eligible.length > 0) {
        const missingCats = [...new Set(unselectedEligible.map((t) => t.category_label).filter(Boolean))].slice(0, 3);
        $("mapDiscoveryText").textContent = `${unselectedEligible.length} more eligible texture${unselectedEligible.length === 1 ? "" : "s"} available on ${pkg?.name || mapKey}${missingCats.length ? ` (${missingCats.join(", ")})` : ""}.`;
        $("btnSelectAllEligibleMap").textContent = `Select All Eligible (${eligible.length})`;
        $("btnSelectAllEligibleMap").disabled = saving;
        banner.hidden = false;
      } else {
        banner.hidden = true;
      }
    }

    const { text: badgeText, cls: badgeCls, installed, conflict } = mapPackageBadge(pkg);
    $("mapHeaderTitle").textContent = pkg?.name || mapKey;
    $("mapHeaderId").textContent = pkg?.map_id || "";
    const badgeEl = $("mapHeaderBadge");
    badgeEl.textContent = badgeText;
    badgeEl.className = `pill-badge ${badgeCls}`;

    const detail = pkg?.local_exists && pkg.local_ok === false ? pkg.local_detail : (pkg?.ok === false ? pkg.detail : "");
    const metaParts = [
      `${chosen.size} of ${eligible.length} eligible selected`,
      pkg?.built ? `Local archive: ${formatBytes(pkg.size)}` : "Not built yet",
      pkg?.marked ? "MIP badges on" : "",
    ].filter(Boolean);
    $("mapHeaderMeta").textContent = metaParts.join(" · ");

    const parsedDetail = parseStatusDetail(detail);
    const noticeEl = $("mapHeaderNotice");
    if (noticeEl) {
      if (!parsedDetail.summary) {
        noticeEl.hidden = true;
      } else {
        noticeEl.hidden = false;
        $("mapHeaderNoticeSummary").textContent = parsedDetail.summary;
        const detBtn = $("btnMapHeaderDetails");
        const detList = $("mapHeaderDetailList");
        if (parsedDetail.items.length > 0) {
          detBtn.hidden = false;
          detList.innerHTML = parsedDetail.items.map((item) => `<li>${escapeHtml(item)}</li>`).join("");
          detList.hidden = !map.detailsOpen;
          detBtn.textContent = map.detailsOpen ? "Hide details" : `Show details (${parsedDetail.items.length})`;
        } else {
          detBtn.hidden = true;
          detList.hidden = true;
          detList.innerHTML = "";
        }
      }
    }

    $("mapOptEnabled").checked = pkg ? pkg.enabled !== false : true;
    $("mapOptEnabled").disabled = saving || !pkg;
    $("mapOptBadges").checked = pkg ? Boolean(pkg.mark_badges) : false;
    $("mapOptBadges").disabled = saving || !pkg;

    const cta = $("btnBuildInstallMap");
    const readyToInstallOnly = Boolean(pkg?.built && !pkg.rebuild && !changed && !conflict && !installed);
    if (readyToInstallOnly) {
      cta.textContent = pkg?.installed && pkg.local_differs ? "Reinstall" : "Install";
      cta.disabled = saving || state.jobRunning || !chosen.size || !!unavailable;
    } else if (installed && !pkg?.rebuild && !changed) {
      cta.textContent = "Installed ✓";
      cta.disabled = true;
    } else {
      cta.textContent = pkg?.built && (pkg.rebuild || changed) ? "Rebuild & Install" : "Build & Install";
      cta.disabled = saving || !canQueueTarget(`map:${mapKey}`) || !chosen.size || !!unavailable;
    }

    $("btnMapRescan").disabled = saving || state.jobRunning;
    $("btnRemoveMap").disabled = saving || state.jobRunning || !(pkg?.installed || pkg?.desired);
    $("btnDeleteMap").disabled = saving || state.jobRunning || Boolean(pkg?.installed);
    $("btnDeleteMap").title = pkg?.installed ? "Uninstall from game first before deleting" : "Remove map from configured list";

    renderMapSummaries();
    updateApplySyncButton();
  }

  async function saveMapSelection(mapKey = state.activeMap) {
    if (!mapSelectionChanged(mapKey)) return true;
    const map = getMapState(mapKey);
    const chosen = new Set(map.chosen);
    const scalePayload = map.scaleOverride;
    const normalScalePayload = map.normalScaleOverride;
    map.saving = true;
    updateMapControls();
    try {
      const data = await apiFetch("/api/map-selection", {
        method: "POST", body: JSON.stringify({ map: mapKey, textures: [...chosen], scale: scalePayload, normal_scale: normalScalePayload }),
      });
      const normalized = new Set(Array.isArray(data.textures) ? data.textures : [...chosen]);
      map.saved = normalized;
      map.chosen = new Set(normalized);
      map.savedScale = data.scale;
      map.scale = data.scale;
      map.savedScaleOverride = data.scale_override ?? null;
      map.savedNormalScale = data.normal_scale;
      map.savedNormalScaleOverride = data.normal_scale_override ?? null;
      map.scaleOverride = map.savedScaleOverride;
      map.normalScale = map.savedNormalScale;
      map.normalScaleOverride = map.savedNormalScaleOverride;
      await refreshStatus();
      if (state.activeMap === mapKey) await loadMapCatalog(mapKey);
      toast("Map selection saved");
      return true;
    } catch (err) {
      toast(`Could not save map selection: ${err.message}`, "err");
      return false;
    } finally {
      map.saving = false;
      updateMapControls();
    }
  }

  function camoSelectionChanged() {
    if (state.savedCamoSelection === null) return false;
    return selectionChanged(
      state.savedCamoSelection,
      state.camoSelection,
      state.savedCamoScaleOverride,
      state.camoScaleOverride,
    ) || state.savedCamoScale !== state.camoScale;
  }

  let camoLoadPromise = null;
  let camoGeneration = 0;
  let camoLoadGeneration = 0;

  function updateCamoControls() {
    if (state.savedCamoSelection === null) return;
    const unavailable = unavailableTextures(state.camoCatalog, state.camoSelection, state.camoScale);
    $("camoScale").options[0].textContent = `Default (${defaultScales().camo_scale}×)`;
    $("camoScale").value = state.camoScaleOverride == null ? "" : String(state.camoScaleOverride);
    $("camoScale").disabled = state.camoSaving;
    $("btnCamoRescan").disabled = state.camoSaving;
    $("camoCatalogGrid").querySelectorAll("[data-camo-remove]").forEach((el) => { el.disabled = state.camoSaving; });
    $("vehGarageCamosList").querySelectorAll("[data-vehicle-camo]").forEach((el) => { el.disabled = state.camoSaving || (el.dataset.blocked === "true" && !el.checked); });
    $("camoOptEnabled").checked = state.config?.include_camos !== false;
    $("camoOptBadges").checked = Boolean(state.config?.camo_mark_badges);
    $("camoHeaderMeta").textContent = `${state.camoSelection.size} selected · ${state.camoScale}×`;
    $("camoSummary").textContent = unavailable.length ? `${unavailable.length} selected pattern(s) unavailable at this resolution. Remove them or restore their client files before building.` : "";
    $("btnRemoveMissingCamos").hidden = !unavailable.length;
    $("btnRemoveMissingCamos").disabled = state.camoSaving;
    $("btnBuildCatalogCamos").disabled = state.camoSaving || state.jobRunning || !state.camoSelection.size || Boolean(unavailable.length);
    const badge = targetBadgeState("camos");
    $("camoHeaderBadge").textContent = badge?.text || (camoSelectionChanged() ? "Unsaved" : state.status?.camos?.synced ? "Synced" : "Not synced");
    $("camoHeaderBadge").className = `pill-badge ${badge?.cls || (camoSelectionChanged() ? "pill-amber" : "pill-neutral")}`;
    updateApplySyncButton();
  }

  async function loadCamoCatalog(rescan = false) {
    if (camoLoadPromise) {
      const pendingGeneration = camoLoadGeneration;
      const result = await camoLoadPromise;
      if (rescan && pendingGeneration !== camoGeneration) return loadCamoCatalog(true);
      return result;
    }
    if (!rescan && state.savedCamoSelection !== null) return true;
    camoLoadGeneration = camoGeneration;
    const requestGeneration = camoLoadGeneration;
    camoLoadPromise = (async () => {
      $("camoSummary").textContent = "Scanning camouflage textures…";
      try {
        const data = await apiFetch(`/api/camo-textures${rescan ? "?rescan=1" : ""}`);
        if (requestGeneration !== camoGeneration) return false;
        const dirty = camoSelectionChanged();
        state.camoCatalog = data.textures;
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
        $("camoSummary").textContent = `Camouflage catalog error: ${err.message}`;
        const list = $("vehGarageCamosList");
        if (list) list.textContent = `Could not load camouflage patterns: ${err.message}`;
        return false;
      }
    })();
    try { return await camoLoadPromise; } finally { camoLoadPromise = null; }
  }

  function renderCamoCatalog() {
    if (state.savedCamoSelection === null) return;
    const items = state.camoCatalog.filter((tex) => state.camoSelection.has(tex.entry));
    const missing = [...state.camoSelection].filter((entry) => !state.camoCatalog.some((tex) => tex.entry === entry));
    $("camoCatalogGrid").innerHTML = items.map((tex, index) => {
      const params = new URLSearchParams({ entry: tex.entry, variant: "vanilla", thumb: "1" });
      const reason = textureBuildLimit(tex, state.camoScale);
      return `<article class="catalog-card camo-card"><button class="camo-card-preview" type="button" data-camo-preview="${index}" aria-label="Inspect ${escapeHtml(tex.name)}"><img class="catalog-preview-image" src="/api/texture-image?${escapeHtml(params)}" alt="" loading="lazy" decoding="async"></button><div class="catalog-card-name">${escapeHtml(tex.name)}</div><div class="catalog-stats"><span class="pill">${escapeHtml(textureTargetLabel(tex, state.camoScale, reason))}</span></div><label class="toggle-row"><input type="checkbox" data-camo-remove="${escapeHtml(tex.entry)}" checked> ${escapeHtml(reason || "Upscale")}</label></article>`;
    }).join("") + missing.map((entry) => `<article class="catalog-card"><div class="catalog-card-name">${escapeHtml(entry)}</div><p class="muted">Unavailable in this client</p><button type="button" class="btn btn-secondary btn-sm" data-camo-remove="${escapeHtml(entry)}">Remove</button></article>`).join("") || '<p class="muted">No patterns selected.</p>';
    $("camoCatalogGrid").onclick = (event) => {
      const preview = event.target.closest("[data-camo-preview]");
      if (preview) openTextureComparison(items, Number(preview.dataset.camoPreview));
      const remove = event.target.closest("button[data-camo-remove]");
      if (remove && !state.camoSaving) { state.camoSelection.delete(remove.dataset.camoRemove); renderCamoCatalog(); }
    };
    updateCamoControls();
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

  async function addVehicleToConfig(nation, vehicleDir, displayName, tier) {
    if (!state.config) return;
    const existingKeys = new Set((state.config.tanks || []).map((t) => t.key));
    const keyBase = vehicleDir.replace(/^[A-Z][A-Za-z]*\d+_/, "").toLowerCase().replace(/[^a-z0-9]+/g, "_") || vehicleDir.toLowerCase();
    let key = keyBase;
    if (existingKeys.has(key)) {
      const nationKey = `${nation.toLowerCase()}_${keyBase}`;
      if (!existingKeys.has(nationKey)) {
        key = nationKey;
      } else {
        let suffix = 2;
        while (existingKeys.has(`${keyBase}_${suffix}`)) {
          suffix += 1;
        }
        key = `${keyBase}_${suffix}`;
      }
    }
    const catalogRec = state.catalog.find((v) => v.nation === nation && v.vehicle_dir === vehicleDir);
    const catalogSkins = new Set(catalogRec?.skin_dirs || []);
    const garageVeh = state.garage?.available ? state.garage.vehicles?.[vehicleDir] : null;
    const equippedSkinChassis = (garageVeh?.skin_dirs || []).filter((s) => catalogSkins.has(s));

    const nextTanks = [
      ...(state.config.tanks || []),
      {
        key,
        wotmod: `wotgim_tank_${key}.wotmod`,
        nation,
        vehicle_dir: vehicleDir,
        display_name: displayName,
        tier: tier ? Number(tier) : undefined,
        enabled: true,
        include_chassis: false,
        mark_badges: false,
        include_skins_chassis: equippedSkinChassis,
      },
    ];
    await saveConfigPatch({ ...state.config, tanks: nextTanks });
    state.activeVehicle = key;
    renderMyTanks();
    renderCatalogPage();
    toast(
      equippedSkinChassis.length > 0
        ? `Added ${displayName} (enabled equipped 3D style chassis)`
        : `Added ${displayName}`,
      "ok",
    );
  }

  // =========================================================================
  // Tab 4: Settings & Git
  // =========================================================================

  function renderSettingsAndGit() {
    const cfg = state.config;
    if (cfg) {
      if (!state.settingsDirty) {
        $("cfgGameDir").value = cfg.game_dir || "";
        $("cfgProfile").value = cfg.profile || "enthusiast";
        $("cfgGpuId").value = cfg.gpu_id ?? 0;
        $("cfgECoresOnly").checked = cfg.e_cores_only !== false;
        $("cfgUseNpu").checked = cfg.use_npu !== false;
        $("cfgComputeMode").value = cfg.compute_mode || "gpu+npu";
        $("cfgIncludeCamos").checked = cfg.include_camos !== false;

        const defs = defaultScales();
        if ($("cfgDefTankAm")) $("cfgDefTankAm").value = String(defs.tank_am_scale);
        if ($("cfgDefTankAnm")) $("cfgDefTankAnm").value = String(defs.tank_anm_scale);
        if ($("cfgDefCamoScale")) $("cfgDefCamoScale").value = String(defs.camo_scale);
        if ($("cfgDefMapScale")) $("cfgDefMapScale").value = String(defs.map_scale);
        $("cfgDefMapNormalScale").value = String(defs.map_normal_scale);

        const paths = cfg.paths || state.storage?.config_paths || {};
        if ($("cfgStorageRoot")) $("cfgStorageRoot").value = paths.storage_root || "";
        const customFolders = Boolean(paths.custom_folders);
        if ($("cfgCustomFolders")) $("cfgCustomFolders").checked = customFolders;
        if ($("customFoldersGroup")) $("customFoldersGroup").hidden = !customFolders;
        if ($("cfgCacheDir")) $("cfgCacheDir").value = paths.cache_dir || "";
        if ($("cfgOutDir")) $("cfgOutDir").value = paths.out_dir || "";
        if ($("cfgOvCacheDir")) $("cfgOvCacheDir").value = paths.ov_cache_dir || "";

        const ui = cfg.ui || {};
        const startupSel = $("cfgStartupTab");
        if (startupSel) {
          startupSel.value = ["tanks", "vehicles", "maps", "shadows"].includes(ui.startup_tab) ? ui.startup_tab : "tanks";
        }
        if ($("cfgMinimizeToTray")) $("cfgMinimizeToTray").checked = Boolean(ui.minimize_to_tray);
        if ($("cfgRememberWindow")) $("cfgRememberWindow").checked = ui.remember_window !== false;
      }
      updateStorageMigrationBanner();

      const client = state.status?.client || {};
      const valid = client.valid ?? client.game_dir_valid ?? state.status?.game_dir_valid;
      const version = client.version ?? state.status?.version;
      const hint = $("cfgGameDirStatus");
      if (valid === true) {
        hint.textContent = `Valid WoT client detected (v${version || "?"})`;
        hint.className = "field-hint ok";
      } else if (valid === false) {
        hint.textContent = "Invalid or missing WoT client directory";
        hint.className = "field-hint err";
      } else {
        hint.textContent = "Save to validate client path";
        hint.className = "field-hint";
      }
    }

    const compute = state.status?.compute;
    const badgesEl = $("computeStatusBadges");
    if (badgesEl) {
      if (compute) {
        const cpuLabel = compute.hybrid
          ? `${(compute.e_cores || []).length} E-cores`
          : `${compute.total_cores ?? "?"} CPU cores`;
        const cpuCls = compute.hybrid ? "pill-blue" : "pill-neutral";
        const npuCls = compute.npu_available ? "pill-green" : "pill-neutral";
        const gpuReady = compute.igpu_available || Boolean(compute.dgpu_name);
        const gpuCls = gpuReady ? "pill-green" : "pill-neutral";
        badgesEl.innerHTML = [
          `<span class="pill-badge ${cpuCls}">${escapeHtml(cpuLabel)}</span>`,
          `<span class="pill-badge ${npuCls}">NPU: ${compute.npu_available ? "Ready" : "Unavailable"}</span>`,
          `<span class="pill-badge ${gpuCls}">GPU: ${gpuReady ? "Ready" : "Unavailable"}</span>`,
        ].join("");
      } else {
        badgesEl.innerHTML = `<span class="pill-badge pill-neutral">Detecting hardware...</span>`;
      }
    }

    const git = state.status?.git || {};
    $("gitInfoGrid").innerHTML = `
      <dl class="git-grid" style="display:contents">
        <dt>Branch</dt><dd>${escapeHtml(git.branch || "—")}</dd>
        <dt>Tag</dt><dd>${escapeHtml(git.tag || "—")}</dd>
        <dt>Commit</dt><dd>${escapeHtml(git.commit || "—")}</dd>
        <dt>Working Tree</dt><dd>${git.dirty == null ? "—" : (git.dirty ? "Dirty" : "Clean")}</dd>
      </dl>
    `;
  }

  // =========================================================================
  // Storage & Maintenance Helpers
  // =========================================================================

  function normPathStr(p) {
    return String(p || "").trim().replace(/[\\/]+$/, "").toLowerCase();
  }

  function collectStoragePaths() {
    return {
      storage_root: ($("cfgStorageRoot")?.value || "").trim(),
      custom_folders: Boolean($("cfgCustomFolders")?.checked),
      cache_dir: ($("cfgCacheDir")?.value || "").trim(),
      out_dir: ($("cfgOutDir")?.value || "").trim(),
      ov_cache_dir: ($("cfgOvCacheDir")?.value || "").trim(),
    };
  }

  function savedStoragePaths() {
    const p = state.config?.paths || state.storage?.config_paths || {};
    return {
      storage_root: String(p.storage_root || "").trim(),
      custom_folders: Boolean(p.custom_folders),
      cache_dir: String(p.cache_dir || "").trim(),
      out_dir: String(p.out_dir || "").trim(),
      ov_cache_dir: String(p.ov_cache_dir || "").trim(),
    };
  }

  function storagePathsChanged() {
    const cur = collectStoragePaths();
    const saved = savedStoragePaths();
    if (normPathStr(cur.storage_root) !== normPathStr(saved.storage_root)) return true;
    if (cur.custom_folders !== saved.custom_folders) return true;
    if (cur.custom_folders) {
      if (
        normPathStr(cur.cache_dir) !== normPathStr(saved.cache_dir)
        || normPathStr(cur.out_dir) !== normPathStr(saved.out_dir)
        || normPathStr(cur.ov_cache_dir) !== normPathStr(saved.ov_cache_dir)
      ) return true;
    }
    return false;
  }

  function updateStorageMigrationBanner() {
    const banner = $("storageMigrationBanner");
    if (!banner) return;
    const changed = storagePathsChanged();
    banner.hidden = !changed;
    if (!changed) return;
    const cur = collectStoragePaths();
    const hint = $("storageMigrationHint");
    if (!hint) return;
    const targetDesc = cur.custom_folders
      ? "the customized folder paths"
      : (cur.storage_root || "the default %LOCALAPPDATA%\\WOT-GIM location");
    hint.textContent = `Target: ${targetDesc}. When checked, existing cached textures, built .wotmod packages, and OpenVINO caches will be moved on Save Config.`;
  }

  function formatFolderMeta(u) {
    if (!u) return "";
    const parts = [];
    if (u.path) parts.push(`Active: ${u.path}`);
    if (u.is_link && u.realpath) parts.push(`-> ${u.realpath}`);
    if (u.exists) {
      parts.push(`${formatBytes(u.used_bytes)} (${u.file_count ?? 0} file${u.file_count === 1 ? "" : "s"})`);
    } else {
      parts.push("Not created yet");
    }
    if (u.free_bytes != null) {
      parts.push(`${formatBytes(u.free_bytes)} free${u.drive ? ` on ${u.drive}` : ""}`);
    }
    return parts.join(" · ");
  }

  function renderStorage() {
    const st = state.storage;
    if (!st) return;
    const usage = st.usage || {};
    const defaults = st.defaults || {};

    if ($("cfgCacheDir") && defaults.cache_dir) $("cfgCacheDir").placeholder = defaults.cache_dir;
    if ($("cfgOutDir") && defaults.out_dir) $("cfgOutDir").placeholder = defaults.out_dir;
    if ($("cfgOvCacheDir") && defaults.ov_cache_dir) $("cfgOvCacheDir").placeholder = defaults.ov_cache_dir;

    if ($("storageRootMeta")) $("storageRootMeta").textContent = formatFolderMeta(usage.storage_root);
    if ($("cfgCacheDirMeta")) $("cfgCacheDirMeta").textContent = formatFolderMeta(usage.cache_dir);
    if ($("cfgOutDirMeta")) $("cfgOutDirMeta").textContent = formatFolderMeta(usage.out_dir);
    if ($("cfgOvCacheDirMeta")) $("cfgOvCacheDirMeta").textContent = formatFolderMeta(usage.ov_cache_dir);

    const list = $("storageUsageList");
    if (list) {
      const rows = [
        { key: "storage_root", label: "Storage Root" },
        { key: "cache_dir", label: "Texture Cache" },
        { key: "out_dir", label: "Built Packages (.wotmod)" },
        { key: "ov_cache_dir", label: "OpenVINO Cache" },
      ].filter((r) => Boolean(usage[r.key]));

      list.innerHTML = rows.map(({ key, label }) => {
        const u = usage[key];
        const pathTitle = u.is_link && u.realpath ? `${u.path} -> ${u.realpath}` : (u.path || "");
        return `
          <div class="storage-usage-row">
            <div class="storage-usage-head">
              <strong>${escapeHtml(label)}</strong>
              <span class="pill">${u.exists ? escapeHtml(formatBytes(u.used_bytes)) : "Empty"}</span>
            </div>
            <div class="storage-usage-path" title="${escapeHtml(pathTitle)}">${escapeHtml(u.path || "—")}</div>
            <div class="storage-usage-meta">
              <span>${u.exists ? `${u.file_count ?? 0} file${u.file_count === 1 ? "" : "s"}${u.is_link ? " · symlink" : ""}` : "Folder not created yet"}</span>
              <span>${u.free_bytes != null ? `${escapeHtml(formatBytes(u.free_bytes))} free${u.drive ? ` (${escapeHtml(u.drive)})` : ""}` : ""}</span>
            </div>
          </div>
        `;
      }).join("") || '<p class="muted">No storage details available.</p>';
    }

    if (!state.settingsDirty && st.config_paths && !state.config?.paths) {
      const p = st.config_paths;
      if ($("cfgStorageRoot")) $("cfgStorageRoot").value = p.storage_root || "";
      const custom = Boolean(p.custom_folders);
      if ($("cfgCustomFolders")) $("cfgCustomFolders").checked = custom;
      if ($("customFoldersGroup")) $("customFoldersGroup").hidden = !custom;
      if ($("cfgCacheDir")) $("cfgCacheDir").value = p.cache_dir || "";
      if ($("cfgOutDir")) $("cfgOutDir").value = p.out_dir || "";
      if ($("cfgOvCacheDir")) $("cfgOvCacheDir").value = p.ov_cache_dir || "";
    }
    updateStorageMigrationBanner();
  }

  async function loadStorage() {
    try {
      state.storage = await apiFetch("/api/storage");
      renderStorage();
    } catch {
      const list = $("storageUsageList");
      if (list) list.innerHTML = '<p class="muted">Could not inspect storage usage.</p>';
    }
  }

  function scheduleRefreshStorage() {
    clearTimeout(refreshStorageTimer);
    refreshStorageTimer = setTimeout(() => {
      refreshStorageTimer = null;
      loadStorage();
    }, 150);
  }

  function updateMaintenanceButtons() {
    const hasStale = Boolean(
      (state.staleVersions?.groups || []).some((g) => (Array.isArray(g.files) ? g.files.length : Number(g.files) || 0) > 0)
    );
    const hasUnused = Number(state.unusedCache?.unused_count || 0) > 0;
    if ($("btnCleanStaleVersions")) $("btnCleanStaleVersions").disabled = state.jobRunning || !hasStale;
    if ($("btnPruneUnusedCache")) $("btnPruneUnusedCache").disabled = state.jobRunning || !hasUnused;
  }

  async function browseIntoInput(inputId, title, fallbackPath = "") {
    const input = $(inputId);
    if (!input) return;
    try {
      const res = await apiFetch("/api/browse-folder", {
        method: "POST",
        body: JSON.stringify({
          initial_dir: input.value.trim() || fallbackPath || "",
          title,
        }),
      });
      if (!res.cancelled && res.path) {
        input.value = res.path;
        setSettingsDirty(true);
        updateStorageMigrationBanner();
      }
    } catch (err) {
      toast(`Could not browse folder: ${err.message}`, "err");
    }
  }

  async function openFolderPath(path) {
    if (!path) {
      toast("No folder path to open", "warn");
      return;
    }
    try {
      await apiFetch("/api/open-folder", {
        method: "POST",
        body: JSON.stringify({ path }),
      });
    } catch (err) {
      toast(`Could not open folder: ${err.message}`, "err");
    }
  }

  async function detectGameDirs() {
    const btn = $("btnDetectGameDirs");
    const box = $("detectedGameDirs");
    if (!box) return;
    if (btn) btn.disabled = true;
    try {
      await loadStorage();
      const dirs = state.storage?.detected_game_dirs || [];
      box.hidden = false;
      if (!dirs.length) {
        box.innerHTML = '<span class="muted">No World of Tanks installations detected automatically.</span>';
        return;
      }
      box.innerHTML = `<span class="muted">Detected:</span> ${dirs.map((item) => {
        const dirPath = typeof item === "string" ? item : (item.path || item.game_dir || "");
        const label = typeof item === "object" && item?.version ? `${dirPath} (v${item.version})` : dirPath;
        return `<button type="button" class="btn btn-secondary btn-xs" data-detected-game-dir="${escapeHtml(dirPath)}">${escapeHtml(label)}</button>`;
      }).join("")}`;
    } catch (err) {
      toast(`Auto-detect failed: ${err.message}`, "err");
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  async function scanStaleVersions() {
    const btn = $("btnScanStaleVersions");
    const summary = $("staleVersionsSummary");
    if (!summary) return;
    if (btn) btn.disabled = true;
    summary.textContent = "Scanning WoT mods folders…";
    try {
      const data = await apiFetch("/api/maintenance/stale-versions");
      state.staleVersions = data;
      const groups = data.groups || [];
      const totalFiles = groups.reduce((acc, g) => acc + (Array.isArray(g.files) ? g.files.length : Number(g.files) || 0), 0);
      const otherFiles = groups.reduce((acc, g) => acc + (Array.isArray(g.other_files) ? g.other_files.length : Number(g.other_files) || 0), 0);
      if (groups.length === 0 || totalFiles === 0) {
        summary.textContent = "No stale WOT-GIM mods found in older version folders.";
      } else {
        const versions = groups.map((g) => g.version || g.dir).filter(Boolean).join(", ");
        const otherNote = otherFiles > 0 ? ` (${otherFiles} non-WOT-GIM file(s) will be kept)` : "";
        summary.textContent = `Found ${totalFiles} stale WOT-GIM file(s) across ${groups.length} older version folder(s): ${versions}${otherNote}.`;
      }
    } catch (err) {
      summary.textContent = `Scan error: ${err.message}`;
    } finally {
      if (btn) btn.disabled = false;
      updateMaintenanceButtons();
    }
  }

  async function cleanStaleVersions() {
    const groups = state.staleVersions?.groups || [];
    const totalFiles = groups.reduce((acc, g) => acc + (Array.isArray(g.files) ? g.files.length : Number(g.files) || 0), 0);
    if (!totalFiles) return;
    if (!window.confirm(`Remove ${totalFiles} stale WOT-GIM .wotmod file(s) from ${groups.length} older WoT version folder(s)? Other mods will not be touched.`)) {
      return;
    }
    const cleanBtn = $("btnCleanStaleVersions");
    const scanBtn = $("btnScanStaleVersions");
    if (cleanBtn) cleanBtn.disabled = true;
    if (scanBtn) scanBtn.disabled = true;
    try {
      const res = await apiFetch("/api/maintenance/clean-stale-versions", {
        method: "POST",
        body: JSON.stringify({}),
      });
      const removedCount = Array.isArray(res.removed) ? res.removed.length : (Number(res.removed) || 0);
      const removedDirs = Array.isArray(res.removed_dirs) ? res.removed_dirs.length : (Number(res.removed_dirs) || 0);
      const errors = res.errors || [];
      state.staleVersions = null;
      const summary = $("staleVersionsSummary");
      if (summary) {
        const dirText = removedDirs ? `, ${removedDirs} empty folder(s)` : "";
        const errText = errors.length ? ` · ${errors.length} error(s): ${errors[0]}` : "";
        summary.textContent = `Removed ${removedCount} stale file(s)${dirText}.${errText}`;
      }
      toast(errors.length ? `Cleaned ${removedCount} file(s) with ${errors.length} error(s)` : `Cleaned ${removedCount} stale file(s)`, errors.length ? "warn" : "ok");
      await Promise.all([loadStorage(), refreshStatus()]);
    } catch (err) {
      toast(`Clean stale failed: ${err.message}`, "err");
    } finally {
      if (scanBtn) scanBtn.disabled = false;
      updateMaintenanceButtons();
    }
  }

  async function scanUnusedCache() {
    const btn = $("btnScanUnusedCache");
    const summary = $("unusedCacheSummary");
    if (!summary) return;
    if (btn) btn.disabled = true;
    summary.textContent = "Scanning texture cache…";
    try {
      const data = await apiFetch("/api/maintenance/unused-cache");
      state.unusedCache = data;
      const unusedCount = Number(data.unused_count || 0);
      const unusedBytes = Number(data.unused_bytes || 0);
      const liveCount = Number(data.live_count || 0);
      const liveBytes = Number(data.live_bytes || 0);
      const warnings = Array.isArray(data.warnings) ? data.warnings : [];
      const catParts = Object.entries(data.by_category || {}).map(([k, v]) => {
        const cnt = typeof v === "object" && v !== null ? Number(v.count || 0) : Number(v || 0);
        return cnt > 0 ? `${k}: ${cnt}` : "";
      }).filter(Boolean);
      const catText = catParts.length ? ` [${catParts.join(", ")}]` : "";
      const warnText = warnings.length ? ` · Warning: ${warnings.join("; ")}` : "";
      if (unusedCount === 0) {
        summary.textContent = `No unused cache files found (${liveCount} active file(s), ${formatBytes(liveBytes)}).${warnText}`;
      } else {
        summary.textContent = `${unusedCount} unused file(s) (${formatBytes(unusedBytes)})${catText} can be pruned. ${liveCount} active (${formatBytes(liveBytes)}).${warnText}`;
      }
    } catch (err) {
      summary.textContent = `Scan error: ${err.message}`;
    } finally {
      if (btn) btn.disabled = false;
      updateMaintenanceButtons();
    }
  }

  async function pruneUnusedCache() {
    const unusedCount = Number(state.unusedCache?.unused_count || 0);
    const unusedBytes = Number(state.unusedCache?.unused_bytes || 0);
    if (!unusedCount) return;
    if (!window.confirm(`Delete ${unusedCount} unused cached texture file(s) (${formatBytes(unusedBytes)}) from disk? Active caches for configured tanks, camos, attachments, and maps will be kept.`)) {
      return;
    }
    const pruneBtn = $("btnPruneUnusedCache");
    const scanBtn = $("btnScanUnusedCache");
    if (pruneBtn) pruneBtn.disabled = true;
    if (scanBtn) scanBtn.disabled = true;
    try {
      const res = await apiFetch("/api/maintenance/prune-unused-cache", {
        method: "POST",
        body: JSON.stringify({}),
      });
      const removedCount = Number(res.removed_count || 0);
      const removedBytes = Number(res.removed_bytes || 0);
      const errors = res.errors || [];
      const warnings = res.warnings || [];
      state.unusedCache = null;
      const summary = $("unusedCacheSummary");
      if (summary) {
        const extra = [...warnings, ...errors].slice(0, 2).join("; ");
        summary.textContent = `Pruned ${removedCount} file(s) (${formatBytes(removedBytes)}).${extra ? ` ${extra}` : ""}`;
      }
      toast(errors.length ? `Pruned ${removedCount} file(s) with ${errors.length} error(s)` : `Pruned ${removedCount} unused file(s) (${formatBytes(removedBytes)})`, errors.length ? "warn" : "ok");
      await loadStorage();
    } catch (err) {
      toast(`Prune cache failed: ${err.message}`, "err");
    } finally {
      if (scanBtn) scanBtn.disabled = false;
      updateMaintenanceButtons();
    }
  }

  // =========================================================================
  // SSE & Live Activity Drawer
  // =========================================================================

  function appendLog(line, level = "info") {
    const tail = $("logTail");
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
      $("sseDot").className = state.jobRunning ? "status-dot running" : "status-dot connected";
    };

    es.onerror = () => {
      $("sseDot").className = "status-dot";
    };

    function acceptEvent(data) {
      if (typeof data.revision !== "number") return true;
      if (data.revision < state.eventRevision) return false;
      state.eventRevision = data.revision;
      return true;
    }

    es.addEventListener("state", (ev) => {
      const snapshot = JSON.parse(ev.data);
      state.eventRevision = -1;
      acceptEvent(snapshot);
      state.jobs = snapshot.jobs || [];
      setJobRunning(snapshot.running);
      renderActivityQueue();
      updateBuildingBadges();
      if (snapshot.last_outcome?.checks) renderVerifyResults(snapshot.last_outcome.checks);
      if (!snapshot.running && snapshot.last_outcome) {
        $("activityStatusText").textContent = snapshot.last_outcome.message || "Finished";
      }
      scheduleRefreshStatus();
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
        renderMapSummaries();
        updateMapControls();
        if (running !== state.jobRunning) setJobRunning(running);
      } catch {
        // ignore malformed queue event
      }
    });

    es.addEventListener("job_done", () => {
      loadSetup();
      scheduleRefreshStorage();
      const revision = state.configRevision;
      apiFetch("/api/config").then((data) => {
        if (state.configRevision === revision) {
          state.config = data.config;
          state.configRevision = data.revision;
        }
      }).catch(() => {});
      scheduleRefreshStatus();
      if ($("panel-vehicles").classList.contains("active") && state.vehicleView === "mine") {
        loadActiveVehicleTextures(state.activeVehicle, { force: true });
      }
      if (!$("camoManager").hidden && state.savedCamoSelection !== null) {
        loadCamoCatalog(true);
      }
      if ($("panel-maps").classList.contains("active")) {
        loadMapCatalog(state.activeMap);
      }
    });

    es.addEventListener("progress", (ev) => {
      try {
        const d = JSON.parse(ev.data);
        if (!acceptEvent(d)) return;
        const pct = d.total > 0 ? Math.round((d.current / d.total) * 100) : (d.percent ?? 0);
        const stage = String(d.stage || "");
        const prevTarget = d.target ?? state.activeBuild?.target ?? (stage ? `map:${stage}` : null);
        state.activeBuild = { target: prevTarget, stage, percent: pct };
        const job = state.jobs.find((item) => item.id === d.job_id);
        if (job) {
          job.percent = pct;
          job.detail = d.label || job.detail;
          renderActivityQueue();
          updateBuildingBadges();
        }
        setJobRunning(true);
        $("progressFill").style.width = `${Math.min(100, Math.max(0, pct))}%`;
        $("progressLabel").textContent = d.label ? `${pct}% — ${d.label}` : `${pct}%`;
        const runningCount = (state.jobs || []).filter((j) => j.status === "running").length;
        const queuedCount = (state.jobs || []).filter((j) => j.status === "queued").length;
        $("activityStatusText").textContent = runningCount + queuedCount > 1
          ? `${runningCount} running · ${queuedCount} queued`
          : (d.stage || d.label || "Running...");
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
      if ($("panel-vehicles").classList.contains("active") && state.vehicleView === "mine") {
        loadActiveVehicleTextures(state.activeVehicle, { force: true });
      }
      if (!$("camoManager").hidden && state.savedCamoSelection !== null) {
        loadCamoCatalog(true);
      }
      if ($("panel-maps").classList.contains("active")) {
        loadMapCatalog(state.activeMap);
      }
    });
  }

  // =========================================================================
  // Data Loading & Actions
  // =========================================================================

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
      if ($("panel-vehicles")?.classList.contains("active")) {
        if (state.vehicleView === "catalog") renderCatalogPage();
        else if (state.activeVehicle) {
          const tank = (state.config?.tanks || []).find((t) => t.key === state.activeVehicle);
          if (tank) renderVehicleHeader(tank);
        }
      }
      if (!$("camoManager").hidden && state.savedCamoSelection !== null) {
        renderCamoCatalog();
      }
    } catch {
      // Non-critical: GUI works identically without a garage snapshot.
    }
  }

  async function refreshStatus({ rescan = false } = {}) {
    try {
      state.status = await apiFetch(rescan ? "/api/status?rescan=1" : "/api/status");
      if (state.status.job_revision < state.eventRevision) {
        state.status.job_running = state.jobRunning;
      } else if (Array.isArray(state.status.jobs)) {
        state.jobs = state.status.jobs;
        state.eventRevision = state.status.job_revision ?? state.eventRevision;
      }
      for (const pkg of state.status.maps || []) {
        getMapState(pkg.key).package = pkg;
      }
      syncMapSelectors();
      renderAttachmentPackage();
      renderMapSummaries();
      updateMapControls();
      renderHeader();
      renderMyTanks();
      renderShadows();
      renderSettingsAndGit();
    } catch (err) {
      toast(`Status error: ${err.message}`, "err");
    }
  }

  async function refreshConfig() {
    try {
      const data = await apiFetch("/api/config");
      state.config = data.config || data;
      state.configRevision = data.revision;
      state.availableModels = data.available_models || [];
      renderMyTanks();
      renderShadows();
      renderSettingsAndGit();
    } catch (err) {
      toast(`Config error: ${err.message}`, "err");
    }
  }

  async function saveSettingsForm() {
    if (!state.config) return true;
    const prevDefs = defaultScales();
    const previousGameDir = state.config.game_dir;
    const nextDefs = {
      tank_am_scale: Number($("cfgDefTankAm")?.value) || 4,
      tank_anm_scale: Number($("cfgDefTankAnm")?.value) || 2,
      camo_scale: Number($("cfgDefCamoScale")?.value) || 4,
      map_scale: Number($("cfgDefMapScale")?.value) || 4,
      map_normal_scale: Number($("cfgDefMapNormalScale").value) || 2,
    };
    const nextPaths = collectStoragePaths();
    const pathsChanged = storagePathsChanged();
    const moveFiles = Boolean($("cfgMoveStorageFiles")?.checked);
    const nextUi = {
      ...(state.config.ui || {}),
      startup_tab: $("cfgStartupTab")?.value || "tanks",
      minimize_to_tray: Boolean($("cfgMinimizeToTray")?.checked),
      remember_window: $("cfgRememberWindow") ? $("cfgRememberWindow").checked : true,
    };

    const basePayload = {
      ...state.config,
      game_dir: $("cfgGameDir").value.trim(),
      profile: $("cfgProfile").value,
      gpu_id: Number($("cfgGpuId").value) || 0,
      e_cores_only: $("cfgECoresOnly").checked,
      use_npu: $("cfgUseNpu").checked,
      compute_mode: $("cfgComputeMode").value,
      include_camos: $("cfgIncludeCamos").checked,
      defaults: nextDefs,
      ui: nextUi,
      paths: (pathsChanged && moveFiles) ? (state.config.paths || savedStoragePaths()) : nextPaths,
    };
    await saveConfigPatch(basePayload);

    let migrationJobStarted = false;
    if (pathsChanged && moveFiles) {
      const migRes = await apiFetch("/api/storage/migrate", {
        method: "POST",
        body: JSON.stringify({ paths: nextPaths, move_files: true }),
      });
      if (migRes.job_id) {
        migrationJobStarted = true;
        setJobRunning(true);
        $("activityStatusText").textContent = "Migrating storage...";
        toast("Settings saved — migrating storage files...", "ok");
      } else {
        await Promise.all([refreshConfig(), loadStorage(), loadSetup()]);
      }
    } else if (pathsChanged) {
      await Promise.all([loadStorage(), loadSetup()]);
    }

    setSettingsDirty(false);
    if (!migrationJobStarted) {
      renderSettingsAndGit();
    }
    if (previousGameDir !== state.config.game_dir) {
      camoGeneration += 1;
      if (state.savedCamoSelection !== null || camoLoadPromise) await loadCamoCatalog(true);
    }
    for (const map of Object.values(state.maps || {})) {
      if (map.scaleOverride == null) {
        map.scale = nextDefs.map_scale;
      }
      if (map.savedScaleOverride == null) map.savedScale = nextDefs.map_scale;
      if (map.normalScaleOverride == null) map.normalScale = nextDefs.map_normal_scale;
      if (map.savedNormalScaleOverride == null) map.savedNormalScale = nextDefs.map_normal_scale;
    }
    if (state.camoScaleOverride == null) {
      state.camoScale = nextDefs.camo_scale;
      state.savedCamoScale = nextDefs.camo_scale;
    }
    if (prevDefs.tank_am_scale !== nextDefs.tank_am_scale || prevDefs.tank_anm_scale !== nextDefs.tank_anm_scale) {
      for (const t of state.config.tanks || []) {
        if (t.am_scale == null || t.anm_scale == null) {
          delete state.vehicleTextures[t.key];
        }
      }
    }
    renderMyTanks();
    if (state.activeVehicle) renderActiveVehicleTextures();
    if (state.maps[state.activeMap]?.saved && (prevDefs.map_scale !== nextDefs.map_scale
        || prevDefs.map_normal_scale !== nextDefs.map_normal_scale)) {
      await loadMapCatalog(state.activeMap);
    }
    updateCamoControls();
    return true;
  }

  async function saveVehicleScales() {
    if (!state.config) return true;
    const dirtyKeys = (state.config.tanks || []).map((t) => t.key).filter((k) => vehicleSelectionChanged(k));
    if (!dirtyKeys.length) return true;
    const nextTanks = (state.config.tanks || []).map((t) => {
      const edit = state.vehicleEdits[t.key];
      if (!edit || !vehicleSelectionChanged(t.key)) return t;
      const updated = { ...t };
      if (edit.am_scale == null) delete updated.am_scale;
      else updated.am_scale = edit.am_scale;
      if (edit.anm_scale == null) delete updated.anm_scale;
      else updated.anm_scale = edit.anm_scale;
      return updated;
    });
    await saveConfigPatch({ ...state.config, tanks: nextTanks });
    for (const k of dirtyKeys) {
      delete state.vehicleEdits[k];
      delete state.vehicleTextures[k];
    }
    renderMyTanks();
    if (state.activeVehicle && dirtyKeys.includes(state.activeVehicle)) {
      loadActiveVehicleTextures(state.activeVehicle, { force: true });
    }
    return true;
  }

  async function flushUnsavedEdits() {
    if (state.shadowsDirty && state.config) {
      await saveConfigPatch({ ...state.config, shadows: collectShadowsConfig() });
      setShadowsDirty(false);
    }
    if (state.settingsDirty && state.config) {
      await saveSettingsForm();
    }
    if (!(await saveVehicleScales())) return false;
    if (camoSelectionChanged()) {
      if (!(await saveCamoCatalogSelection())) return false;
    }
    if (state.attachmentEdits) {
      if (state.attachmentSaving) return false;
      state.attachmentSaving = true;
      renderCurrentAttachmentSelections();
      try {
        await saveConfigPatch({ ...state.config, attachment_ids: [...state.attachmentEdits] });
        state.attachmentEdits = null;
      } finally {
        state.attachmentSaving = false;
        renderCurrentAttachmentSelections();
      }
    }
    for (const key of Object.keys(state.maps || {})) {
      if (mapSelectionChanged(key)) {
        if (!(await saveMapSelection(key))) return false;
      }
    }
    updateApplySyncButton();
    return true;
  }

  async function triggerAction(url, body = null, label = "Job") {
    try {
      if (url === "/api/actions/build") {
        state.activeBuild = { target: body?.target || null, stage: "", percent: null };
      } else {
        state.activeBuild = null;
      }
      setJobRunning(true);
      $("activityStatusText").textContent = `${label}...`;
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

  // =========================================================================
  // Event Wiring
  // =========================================================================

  function bindEvents() {
    // Tabs
    const mainTabs = document.querySelectorAll("[data-tab]");
    mainTabs.forEach((btn) => {
      btn.addEventListener("click", () => {
        const tab = btn.dataset.tab;
        mainTabs.forEach((b) => {
          b.classList.toggle("active", b === btn);
          b.setAttribute("aria-selected", String(b === btn));
        });
        document.querySelectorAll(".tab-panel").forEach((p) => {
          p.classList.toggle("active", p.id === `panel-${tab}`);
        });
        if (tab === "vehicles") switchVehicleView(state.vehicleView);
        if (tab === "maps") {
          syncMapSelectors();
          loadClientMapList();
          loadMapCatalog(state.activeMap);
        }
        if (tab === "settings") {
          loadStorage();
        }
        // Remember the tab so the next launch (or a GUI restart) reopens it.
        if (!state.restoringTab) {
          state.userSwitchedTab = true;
          apiFetch("/api/ui-state", { method: "POST", body: JSON.stringify({ tab }) }).catch(() => {});
        }
      });
    });
    document.querySelectorAll("[data-vehicle-view]").forEach((button) => {
      button.addEventListener("click", () => switchVehicleView(button.dataset.vehicleView));
    });
    document.addEventListener("error", (event) => {
      if (!event.target.matches?.(".vehicle-preview-image, .catalog-preview-image")) return;
      const fallback = document.createElement("span");
      fallback.className = "muted";
      fallback.textContent = "Preview unavailable";
      event.target.replaceWith(fallback);
    }, true);

    // Header & Core Actions
    $("btnSaveConfig").addEventListener("click", async () => {
      if (state.savingAll) return;
      state.savingAll = true;
      updateSaveConfigButton();
      try {
        if (await flushUnsavedEdits()) {
          await refreshStatus();
          toast("Configuration saved", "ok");
        }
      } catch (err) {
        toast(`Could not save configuration: ${err.message}`, "err");
      } finally {
        state.savingAll = false;
        updateSaveConfigButton();
      }
    });
    $("btnApplySync").addEventListener("click", async () => {
      if (clientMissing()) {
        document.querySelector('[data-tab="settings"]').click();
        $("cfgGameDir").focus();
        return;
      }
      try {
        if (!(await flushUnsavedEdits())) return;
        if (state.jobRunning) {
          toast("Storage migration is in progress; wait for it to finish before syncing.", "warn");
          return;
        }
        await triggerAction("/api/actions/apply-core", {}, "Apply & Sync");
      } catch (err) {
        toast(`Apply & Sync failed: ${err.message}`, "err");
      }
    });
    $("btnRebuildCore").addEventListener("click", () => triggerAction("/api/actions/build", { target: "core" }, "Rebuilding Core"));
    $("btnRebuildAll").addEventListener("click", async () => {
      if (!(await flushUnsavedEdits())) return;
      if (state.jobRunning) {
        toast("Storage migration is in progress; wait for it to finish before rebuilding.", "warn");
        return;
      }
      triggerAction("/api/actions/build", { target: "all" }, "Rebuilding All");
    });
    $("btnVerifyAll").addEventListener("click", () => triggerAction("/api/actions/verify", {}, "Verifying"));
    // The new server issues a new session token; reload once it answers with one.
    async function reloadWhenRestarted(oldToken) {
      const deadline = Date.now() + 90000;
      while (Date.now() < deadline) {
        await new Promise((resolve) => setTimeout(resolve, 750));
        try {
          const res = await fetch("/api/session", { cache: "no-store" });
          if (res.ok && (await res.json()).token !== oldToken) {
            window.location.reload();
            return;
          }
        } catch {
          // Old server gone, new one not listening yet.
        }
      }
      throw new Error("the new GUI did not come up; start it again manually");
    }

    $("btnSetupRecheck").addEventListener("click", loadSetup);
    $("btnOpenSetup").addEventListener("click", openSetupAssistant);
    $("setupItems").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-setup-action]");
      if (!btn) return;
      const action = btn.dataset.setupAction;
      if (action === "set-game-dir") {
        $("cfgGameDir").scrollIntoView({ block: "center" });
        $("cfgGameDir").focus();
        return;
      }
      const item = (state.setup?.items || []).find((i) => i.action === action);
      triggerAction("/api/setup/run", { action }, item?.action_label || "Setup");
    });
    $("btnRestartGui").addEventListener("click", async () => {
      if (state.jobRunning) {
        toast("Wait for the running job to finish (or cancel it) before restarting.", "warn");
        return;
      }
      state.restarting = true;
      $("btnRestartGui").disabled = true;
      try {
        if (!(await flushUnsavedEdits())) throw new Error("unsaved changes could not be saved");
        if (state.jobRunning) throw new Error("storage migration is still running");
        const oldToken = await getSession();
        await apiFetch("/api/restart", { method: "POST" });
        toast("Restarting the GUI...", "warn");
        await reloadWhenRestarted(oldToken);
      } catch (err) {
        state.restarting = false;
        $("btnRestartGui").disabled = state.jobRunning;
        toast(`Restart failed: ${err.message}`, "err");
      }
    });
    $("btnShutdown").addEventListener("click", async () => {
      try {
        await apiFetch("/api/shutdown", { method: "POST" });
        toast("Server shutting down. You may close this tab.", "warn");
      } catch (err) {
        toast(`Shutdown error: ${err.message}`, "err");
      }
    });

    const deleteConfiguredTank = async (key) => {
      const tank = (state.config?.tanks || []).find((t) => t.key === key);
      if (!tank) return;
      const label = tank.display_name || key;
      if (!window.confirm(`Delete "${label}" from configured 4K vehicles? Click Apply & Sync afterwards to clean up its .wotmod from the client.`)) {
        return;
      }
      try {
        const nextTanks = state.config.tanks.filter((t) => t.key !== key);
        delete state.vehicleTextures[key];
        if (state.activeVehicle === key) state.activeVehicle = "";
        await saveConfigPatch({ ...state.config, tanks: nextTanks });
        renderMyTanks();
        if (state.catalog.length > 0) renderCatalogPage();
        loadActiveVehicleTextures(state.activeVehicle);
        toast(`Deleted ${label}`, "ok");
      } catch (err) {
        toast(`Delete failed: ${err.message}`, "err");
      }
    };

    const updateTankField = async (key, patch, onRevert) => {
      if (!state.config) return;
      const nextTanks = (state.config.tanks || []).map((t) => (t.key === key ? { ...t, ...patch } : t));
      try {
        await saveConfigPatch({ ...state.config, tanks: nextTanks });
        renderMyTanks();
        if ("include_chassis" in patch || "include_skins_chassis" in patch) {
          delete state.vehicleTextures[key];
          if ($("panel-vehicles").classList.contains("active") && state.vehicleView === "mine" && state.activeVehicle === key) {
            loadActiveVehicleTextures(key, { force: true });
          }
        }
      } catch (err) {
        if (onRevert) onRevert();
        renderMyTanks();
        toast(`Save failed: ${err.message}`, "err");
      }
    };

    $("btnGoAddVehicle").addEventListener("click", () => {
      state.vehicleView = "catalog";
      document.querySelector('[data-tab="vehicles"]').click();
    });
    $("btnOpenAddVehicles").addEventListener("click", () => switchVehicleView("catalog"));
    $("btnEmptyAddVehicle").addEventListener("click", () => switchVehicleView("catalog"));

    // My Tanks Grid Delegation (Dashboard)
    $("myTanksGrid").addEventListener("click", (e) => {
      const card = e.target.closest("[data-tank-key]");
      if (!card || !state.config) return;
      const key = card.dataset.tankKey;
      const tank = (state.config.tanks || []).find((t) => t.key === key);
      if (!tank) return;

      if (e.target.closest("[data-manage-tank]")) {
        state.activeVehicle = key;
        state.vehicleView = "mine";
        document.querySelector('[data-tab="vehicles"]').click();
      } else if (e.target.closest(".btn-build-single")) {
        triggerAction("/api/actions/build", { target: tank.key, mark: Boolean(tank.mark_badges) }, `Building ${tank.display_name || tank.key}`);
      }
    });

    $("myTanksGrid").addEventListener("change", (e) => {
      const card = e.target.closest("[data-tank-key]");
      if (!card || !state.config) return;
      const key = card.dataset.tankKey;
      if (e.target.classList.contains("chk-tank-enabled")) {
        updateTankField(key, { enabled: e.target.checked }, () => {
          e.target.checked = !e.target.checked;
        });
      }
    });

    // Vehicles Workspace Delegation
    $("vehiclesListStrip").addEventListener("click", (e) => {
      const chip = e.target.closest("[data-select-active-vehicle]");
      if (!chip) return;
      const key = chip.dataset.selectActiveVehicle;
      if (key && key !== state.activeVehicle) {
        state.activeVehicle = key;
        loadActiveVehicleTextures(key);
      }
    });

    $("vehCategoryBar").addEventListener("click", (e) => {
      const pill = e.target.closest("[data-veh-cat]");
      if (!pill || !state.activeVehicle) return;
      getVehicleState(state.activeVehicle).category = pill.dataset.vehCat;
      renderActiveVehicleTextures();
    });

    const onVehicleScaleChange = () => {
      const key = state.activeVehicle;
      if (!key || !state.config) return;
      const amVal = $("vehAmScale")?.value || "";
      const anmVal = $("vehAnmScale")?.value || "";
      state.vehicleEdits[key] = {
        am_scale: amVal ? Number(amVal) : null,
        anm_scale: anmVal ? Number(anmVal) : null,
      };
      if (!vehicleSelectionChanged(key)) delete state.vehicleEdits[key];
      updateApplySyncButton();
      loadActiveVehicleTextures(key, { force: true });
    };
    $("vehAmScale").addEventListener("change", onVehicleScaleChange);
    $("vehAnmScale").addEventListener("change", onVehicleScaleChange);
    $("vehOptEnabled").addEventListener("change", (e) => {
      if (!state.activeVehicle) return;
      updateTankField(state.activeVehicle, { enabled: e.target.checked }, () => {
        e.target.checked = !e.target.checked;
      });
    });
    $("vehOptChassis").addEventListener("change", (e) => {
      if (!state.activeVehicle) return;
      updateTankField(state.activeVehicle, { include_chassis: e.target.checked }, () => {
        e.target.checked = !e.target.checked;
      });
    });
    $("vehOptBadges").addEventListener("change", (e) => {
      if (!state.activeVehicle) return;
      updateTankField(state.activeVehicle, { mark_badges: e.target.checked }, () => {
        e.target.checked = !e.target.checked;
      });
    });
    $("vehSkinsToggles").addEventListener("change", (e) => {
      const skin = e.target.dataset.vehSkinChassis;
      if (!skin || !state.activeVehicle || !state.config) return;
      const tank = (state.config.tanks || []).find((t) => t.key === state.activeVehicle);
      if (!tank) return;
      const next = new Set(tank.include_skins_chassis || []);
      if (e.target.checked) next.add(skin);
      else next.delete(skin);
      updateTankField(state.activeVehicle, { include_skins_chassis: [...next].sort() }, () => {
        e.target.checked = !e.target.checked;
      });
    });

    $("btnBuildVehicle").addEventListener("click", async () => {
      if (!(await flushUnsavedEdits())) return;
      if (state.jobRunning) {
        toast("Storage migration is in progress; wait for it to finish.", "warn");
        return;
      }
      const tank = (state.config?.tanks || []).find((t) => t.key === state.activeVehicle);
      if (tank) triggerAction("/api/actions/build", { target: tank.key, mark: Boolean(tank.mark_badges) }, `Building ${tank.display_name || tank.key}`);
    });
    $("btnVehicleRefresh").addEventListener("click", () => {
      if (state.activeVehicle) loadActiveVehicleTextures(state.activeVehicle, { force: true });
    });
    $("btnDeleteVehicle").addEventListener("click", () => {
      if (state.activeVehicle) deleteConfiguredTank(state.activeVehicle);
    });
    ["vehTexSearch", "vehTexType", "vehTexBuiltOnly", "vehTexCachedOnly"].forEach((id) => {
      $(id).addEventListener(id === "vehTexSearch" ? "input" : "change", () => renderActiveVehicleTextures());
    });

    // Camos Card Delegation (Dashboard)
    $("camosCardContainer").addEventListener("click", async (e) => {
      if (e.target.closest("#btnInspectCamos")) {
        $("camoManager").hidden = !$("camoManager").hidden;
        if (!$("camoManager").hidden) { loadCamoCatalog(); $("camoManager").scrollIntoView({ block: "start" }); }
      } else if (e.target.closest("#btnBuildCamos")) {
        if (await flushUnsavedEdits()) {
          if (state.jobRunning) {
            toast("Storage migration is in progress; wait for it to finish.", "warn");
            return;
          }
          triggerAction("/api/actions/build", { target: "camos", mark: Boolean(state.config?.camo_mark_badges) }, "Building Selected Camouflages");
        }
      }
    });

    $("camosCardContainer").addEventListener("change", async (e) => {
      if (e.target.id === "chkCamosEnabled" && state.config) {
        await saveConfigPatch({ ...state.config, include_camos: e.target.checked });
        renderMyTanks();
        renderSettingsAndGit();
      }
    });

    $("camoOptEnabled").addEventListener("change", async (e) => {
      if (!state.config) return;
      await saveConfigPatch({ ...state.config, include_camos: e.target.checked });
      renderMyTanks();
      renderSettingsAndGit();
      updateCamoControls();
    });
    $("camoOptBadges").addEventListener("change", async (e) => {
      if (!state.config) return;
      await saveConfigPatch({ ...state.config, camo_mark_badges: e.target.checked });
      renderMyTanks();
      updateCamoControls();
    });

    // Shadows, Visuals & Proxy
    const onShadowsEdit = (e) => {
      if (e.target.matches("input, select")) {
        setShadowsDirty(true);
        applyShadowDeps(true);
      }
    };
    $("panel-shadows").addEventListener("click", (e) => {
      if (e.target.closest("[data-goto-tab]")) {
        e.preventDefault();
        document.querySelector(`[data-tab="${e.target.closest("[data-goto-tab]").dataset.gotoTab}"]`)?.click();
      }
    });
    $("panel-shadows").addEventListener("input", onShadowsEdit);
    $("panel-shadows").addEventListener("change", onShadowsEdit);

    $("btnSaveApplyCore").addEventListener("click", async () => {
      if (!state.config) return;
      try {
        await saveConfigPatch({
          ...state.config,
          shadows: collectShadowsConfig(),
        });
        setShadowsDirty(false);
        const applyNative = $("chkApplyNative").checked;
        await triggerAction("/api/actions/apply-core", { apply_native: applyNative }, "Applying Core");
      } catch (err) {
        toast(`Save & Apply failed: ${err.message}`, "err");
      }
    });

    $("btnRestoreStock").addEventListener("click", () => {
      if (!window.confirm("Restore stock World of Tanks EXE and remove the D3D11 shadow proxy? This reverts native shadow patches on the client.")) {
        return;
      }
      triggerAction("/api/actions/stock", {}, "Restoring Stock");
    });

    // Catalog Filters & Actions
    let searchTimer = null;
    $("catalogSearch").addEventListener("input", () => {
      clearTimeout(searchTimer);
      searchTimer = setTimeout(() => loadCatalog(false), 200);
    });
    $("catalogNation").addEventListener("change", () => loadCatalog(false));
    $("catalogTier").addEventListener("change", () => loadCatalog(false));
    $("btnCatalogRescan").addEventListener("click", () => loadCatalog(true));
    $("catalogGarageOnly")?.addEventListener("change", () => {
      state.catalogPage = 1;
      renderCatalogPage();
    });
    const updateAttachmentSelection = (event) => {
      const id = Number(event.target.dataset.attachmentId);
      if (!Number.isInteger(id) || id <= 0 || !state.config || state.attachmentSaving) return;
      const selected = new Set(selectedAttachments());
      if (event.target.checked) selected.add(id); else selected.delete(id);
      const saved = state.config.attachment_ids || [];
      state.attachmentEdits = selected.size === saved.length && saved.every((item) => selected.has(item)) ? null : selected;
      renderCurrentAttachmentSelections();
      updateApplySyncButton();
    };
    $("vehGarageAttachmentsList").addEventListener("change", updateAttachmentSelection);
    $("attachmentPackageItems").addEventListener("change", updateAttachmentSelection);
    $("vehGarageCamosList").addEventListener("change", (event) => {
      const entry = event.target.dataset.vehicleCamo;
      if (!entry || state.savedCamoSelection === null || state.camoSaving) return;
      if (event.target.checked) state.camoSelection.add(entry); else state.camoSelection.delete(entry);
      renderCamoCatalog();
    });
    $("camoScale").addEventListener("change", (event) => {
      if (state.camoSaving) return;
      state.camoScaleOverride = event.target.value ? Number(event.target.value) : null;
      state.camoScale = state.camoScaleOverride ?? defaultScales().camo_scale;
      renderCamoCatalog();
      const tank = (state.config?.tanks || []).find((t) => t.key === state.activeVehicle);
      if (tank) renderVehicleHeader(tank);
    });
    $("camoCatalogGrid").addEventListener("change", (event) => {
      const entry = event.target.dataset.camoRemove;
      if (entry && !event.target.checked && !state.camoSaving) { state.camoSelection.delete(entry); renderCamoCatalog(); }
    });
    $("btnRemoveMissingCamos").addEventListener("click", () => {
      if (state.camoSaving) return;
      for (const entry of unavailableTextures(state.camoCatalog, state.camoSelection, state.camoScale)) state.camoSelection.delete(entry);
      renderCamoCatalog();
    });
    $("btnCamoRescan").addEventListener("click", () => loadCamoCatalog(true));
    $("btnBuildCatalogCamos").addEventListener("click", async () => {
      if (await flushUnsavedEdits()) {
        if (state.jobRunning) {
          toast("Storage migration is in progress; wait for it to finish.", "warn");
          return;
        }
        triggerAction("/api/actions/build", { target: "camos" }, "Building Selected Camouflages");
      }
    });
    const buildAndInstallMap = (key) => {
      const pkg = (state.status?.maps || []).find((m) => m.key === key);
      return triggerAction("/api/actions/build",
        { target: `map:${key}`, mark: Boolean(pkg?.mark_badges), install: true },
        `Building & Installing ${pkg?.name || key}`);
    };
    const installMap = (key) => {
      const pkg = (state.status?.maps || []).find((m) => m.key === key);
      return triggerAction("/api/actions/map-install", { map: key }, `Installing ${pkg?.name || key}`);
    };
    const removeMap = (key) => {
      const pkg = (state.status?.maps || []).find((m) => m.key === key);
      return triggerAction("/api/actions/map-remove", { map: key }, `Uninstalling ${pkg?.name || key}`);
    };
    const updateMapOption = async (key, field, checked, onRevert) => {
      const pkg = (state.status?.maps || []).find((m) => m.key === key);
      if (pkg) {
        pkg[field] = checked;
        if (field === "mark_badges" && pkg.built && pkg.marked != null) {
          pkg.rebuild = Boolean(pkg.marked) !== checked;
        }
        renderMapSummaries();
        updateMapControls();
      }
      try {
        await apiFetch("/api/maps/options", {
          method: "POST",
          body: JSON.stringify({ map: key, [field]: checked }),
        });
        await refreshStatus();
      } catch (err) {
        if (pkg) pkg[field] = !checked;
        if (onRevert) onRevert();
        renderMapSummaries();
        updateMapControls();
        toast(`Could not update map option: ${err.message}`, "err");
      }
    };
    const deleteConfiguredMap = async (key) => {
      try {
        await apiFetch("/api/maps/remove", { method: "POST", body: JSON.stringify({ map: key }) });
        delete state.maps[key];
        if (state.activeMap === key) state.activeMap = "";
        await refreshStatus();
        await loadClientMapList();
        await loadMapCatalog(state.activeMap);
        toast("Map deleted from list", "ok");
      } catch (err) {
        toast(`Could not delete map: ${err.message}`, "err");
      }
    };

    $("btnGoAddMap").addEventListener("click", () => {
      document.querySelector('[data-tab="maps"]').click();
      $("addMapSelect")?.focus();
    });

    $("mapCardsContainer").addEventListener("click", async (event) => {
      const browse = event.target.closest("[data-browse-map]");
      if (browse) {
        state.activeMap = browse.dataset.browseMap;
        document.querySelector('[data-tab="maps"]').click();
        return;
      }
      const primary = event.target.closest("[data-map-primary]");
      if (primary) {
        const key = primary.dataset.mapTarget;
        if (primary.dataset.mapPrimary === "install") installMap(key);
        else buildAndInstallMap(key);
      }
    });

    $("mapCardsContainer").addEventListener("change", async (event) => {
      const enabledToggle = event.target.closest(".chk-map-enabled");
      if (!enabledToggle) return;
      const key = enabledToggle.dataset.mapEnabled;
      await updateMapOption(key, "enabled", enabledToggle.checked, () => {
        enabledToggle.checked = !enabledToggle.checked;
      });
    });

    $("mapsListStrip").addEventListener("click", (event) => {
      const chip = event.target.closest("[data-select-active-map]");
      if (!chip) return;
      const key = chip.dataset.selectActiveMap;
      if (key && key !== state.activeMap) loadMapCatalog(key);
    });

    $("mapCategoryBar").addEventListener("click", (event) => {
      const pill = event.target.closest("[data-map-cat]");
      if (!pill || !state.activeMap) return;
      const map = getMapState(state.activeMap);
      map.category = pill.dataset.mapCat;
      map.page = 1;
      renderActiveMapCatalog();
    });

    $("btnAddMap").addEventListener("click", async () => {
      const mapId = $("addMapSelect").value;
      if (!mapId) return;
      try {
        const data = await apiFetch("/api/maps/add", {
          method: "POST",
          body: JSON.stringify({ map_id: mapId, auto_select: true }),
        });
        state.activeMap = data.map.key;
        await refreshStatus();
        await loadClientMapList();
        await loadMapCatalog(state.activeMap);
        const cnt = (data.map.textures || []).length;
        toast(`Added ${data.map.name} (${cnt} eligible textures selected)`, "ok");
      } catch (err) {
        toast(`Could not add map: ${err.message}`, "err");
      }
    });

    $("mapOptEnabled").addEventListener("change", (event) => {
      if (!state.activeMap) return;
      updateMapOption(state.activeMap, "enabled", event.target.checked, () => {
        event.target.checked = !event.target.checked;
      });
    });
    $("mapOptBadges").addEventListener("change", (event) => {
      if (!state.activeMap) return;
      updateMapOption(state.activeMap, "mark_badges", event.target.checked, () => {
        event.target.checked = !event.target.checked;
      });
    });

    $("mapSearch").addEventListener("input", () => { getMapState(state.activeMap).page = 1; renderActiveMapCatalog(); });
    $("mapOriginFilter").addEventListener("change", () => { getMapState(state.activeMap).page = 1; renderActiveMapCatalog(); });
    $("mapTypeFilter").addEventListener("change", () => { getMapState(state.activeMap).page = 1; renderActiveMapCatalog(); });
    $("mapBuiltOnly").addEventListener("change", () => { getMapState(state.activeMap).page = 1; renderActiveMapCatalog(); });
    $("btnMapHeaderDetails").addEventListener("click", () => {
      if (!state.activeMap) return;
      const map = getMapState(state.activeMap);
      map.detailsOpen = !map.detailsOpen;
      updateMapControls();
    });
    $("btnDashboardApplySync").addEventListener("click", () => $("btnApplySync").click());
    $("mapSelectedOnly").addEventListener("change", () => { getMapState(state.activeMap).page = 1; renderActiveMapCatalog(); });
    $("mapUnselectedOnly").addEventListener("change", () => { getMapState(state.activeMap).page = 1; renderActiveMapCatalog(); });
    $("mapScale").addEventListener("change", (event) => {
      const map = getMapState(state.activeMap);
      const val = event.target.value;
      map.scaleOverride = val ? Number(val) : null;
      map.scale = map.scaleOverride ?? defaultScales().map_scale;
      renderActiveMapCatalog();
    });
    $("mapNormalScale").addEventListener("change", (event) => {
      const map = getMapState(state.activeMap);
      const val = event.target.value;
      map.normalScaleOverride = val ? Number(val) : null;
      map.normalScale = map.normalScaleOverride ?? defaultScales().map_normal_scale;
      renderActiveMapCatalog();
    });
    $("mapPagination").addEventListener("click", (event) => {
      const button = event.target.closest("[data-map-page]");
      if (!button) return;
      const map = getMapState(state.activeMap);
      map.page += Number(button.dataset.mapPage);
      renderActiveMapCatalog();
      $("mapSummary").scrollIntoView({ block: "nearest" });
    });
    $("btnSelectAllEligibleMap").addEventListener("click", () => {
      const map = getMapState(state.activeMap);
      for (const tex of map.textures) {
        if (!textureBuildLimit(tex, map)) map.chosen.add(tex.entry);
      }
      renderActiveMapCatalog();
    });
    $("btnRemoveMissingMap").addEventListener("click", () => {
      const map = getMapState(state.activeMap);
      for (const entry of unavailableTextures(map.textures, map.chosen, map)) map.chosen.delete(entry);
      renderActiveMapCatalog();
    });
    $("btnMapRescan").addEventListener("click", () => loadMapCatalog(state.activeMap, { rescan: true }));
    $("btnBuildInstallMap").addEventListener("click", async () => {
      const key = state.activeMap;
      if (!key) return;
      const pkg = getMapState(key).package || (state.status?.maps || []).find((m) => m.key === key);
      const changed = mapSelectionChanged(key);
      if (pkg?.built && !pkg.rebuild && !changed && !pkg.installed) {
        installMap(key);
        return;
      }
      if (await saveMapSelection(key)) buildAndInstallMap(key);
    });
    $("btnRemoveMap").addEventListener("click", () => removeMap(state.activeMap));
    $("btnDeleteMap").addEventListener("click", () => deleteConfiguredMap(state.activeMap));

    $("catalogGrid").addEventListener("click", async (e) => {
      const manageBtn = e.target.closest("[data-manage-added-tank]");
      if (manageBtn) {
        state.activeVehicle = manageBtn.dataset.manageAddedTank;
        switchVehicleView("mine");
        return;
      }
      const btn = e.target.closest(".btn-add-catalog");
      if (!btn) return;
      await addVehicleToConfig(btn.dataset.nation, btn.dataset.dir, btn.dataset.name, btn.dataset.tier);
    });

    $("catalogPagination").addEventListener("click", (e) => {
      if (e.target.id === "btnPrevPage" && state.catalogPage > 1) {
        state.catalogPage -= 1;
        renderCatalogPage();
      } else if (e.target.id === "btnNextPage") {
        state.catalogPage += 1;
        renderCatalogPage();
      }
    });

    // Settings Form
    const onSettingsEdit = (e) => {
      if (e.target.id === "cfgMoveStorageFiles") return;
      if (e.target.matches("input, select")) {
        setSettingsDirty(true);
        if (e.target.id === "cfgCustomFolders" && $("customFoldersGroup")) {
          $("customFoldersGroup").hidden = !e.target.checked;
        }
        updateStorageMigrationBanner();
      }
    };
    $("settingsForm").addEventListener("input", onSettingsEdit);
    $("settingsForm").addEventListener("change", onSettingsEdit);

    $("btnBrowseGameDir")?.addEventListener("click", () => browseIntoInput("cfgGameDir", "Select World of Tanks Client Folder"));
    $("btnOpenGameDir")?.addEventListener("click", () => openFolderPath($("cfgGameDir")?.value.trim()));
    $("btnDetectGameDirs")?.addEventListener("click", detectGameDirs);
    $("detectedGameDirs")?.addEventListener("click", (e) => {
      const btn = e.target.closest("[data-detected-game-dir]");
      if (!btn) return;
      $("cfgGameDir").value = btn.dataset.detectedGameDir;
      setSettingsDirty(true);
      $("detectedGameDirs").hidden = true;
    });

    $("btnBrowseStorageRoot")?.addEventListener("click", () => browseIntoInput("cfgStorageRoot", "Select Storage Root Folder", state.storage?.paths?.storage_root));
    $("btnOpenStorageRoot")?.addEventListener("click", () => openFolderPath($("cfgStorageRoot")?.value.trim() || state.storage?.paths?.storage_root || state.storage?.usage?.storage_root?.path));
    $("btnResetStoragePaths")?.addEventListener("click", () => {
      const saved = savedStoragePaths();
      const willChange = Boolean(
        $("cfgStorageRoot")?.value.trim()
        || $("cfgCustomFolders")?.checked
        || $("cfgCacheDir")?.value.trim()
        || $("cfgOutDir")?.value.trim()
        || $("cfgOvCacheDir")?.value.trim()
      );
      if ($("cfgStorageRoot")) $("cfgStorageRoot").value = "";
      if ($("cfgCustomFolders")) $("cfgCustomFolders").checked = false;
      if ($("customFoldersGroup")) $("customFoldersGroup").hidden = true;
      if ($("cfgCacheDir")) $("cfgCacheDir").value = "";
      if ($("cfgOutDir")) $("cfgOutDir").value = "";
      if ($("cfgOvCacheDir")) $("cfgOvCacheDir").value = "";
      if (willChange || saved.storage_root || saved.custom_folders || saved.cache_dir || saved.out_dir || saved.ov_cache_dir) {
        setSettingsDirty(true);
      }
      updateStorageMigrationBanner();
    });

    $("btnBrowseCacheDir")?.addEventListener("click", () => browseIntoInput("cfgCacheDir", "Select Upscaled Texture Cache Folder", state.storage?.paths?.cache_dir || state.storage?.defaults?.cache_dir));
    $("btnOpenCacheDir")?.addEventListener("click", () => openFolderPath($("cfgCacheDir")?.value.trim() || state.storage?.paths?.cache_dir || state.storage?.defaults?.cache_dir));
    $("btnBrowseOutDir")?.addEventListener("click", () => browseIntoInput("cfgOutDir", "Select Built Packages Output Folder", state.storage?.paths?.out_dir || state.storage?.defaults?.out_dir));
    $("btnOpenOutDir")?.addEventListener("click", () => openFolderPath($("cfgOutDir")?.value.trim() || state.storage?.paths?.out_dir || state.storage?.defaults?.out_dir));
    $("btnBrowseOvCacheDir")?.addEventListener("click", () => browseIntoInput("cfgOvCacheDir", "Select OpenVINO Model Cache Folder", state.storage?.paths?.ov_cache_dir || state.storage?.defaults?.ov_cache_dir));
    $("btnOpenOvCacheDir")?.addEventListener("click", () => openFolderPath($("cfgOvCacheDir")?.value.trim() || state.storage?.paths?.ov_cache_dir || state.storage?.defaults?.ov_cache_dir));

    $("btnRefreshStorage")?.addEventListener("click", async () => {
      const btn = $("btnRefreshStorage");
      if (btn) btn.disabled = true;
      try {
        await loadStorage();
      } finally {
        if (btn) btn.disabled = false;
      }
    });
    $("btnScanStaleVersions")?.addEventListener("click", scanStaleVersions);
    $("btnCleanStaleVersions")?.addEventListener("click", cleanStaleVersions);
    $("btnScanUnusedCache")?.addEventListener("click", scanUnusedCache);
    $("btnPruneUnusedCache")?.addEventListener("click", pruneUnusedCache);

    $("settingsForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      if (!state.config) return;
      try {
        await saveSettingsForm();
        $("settingsSaveMsg").textContent = "Saved";
        setTimeout(() => ($("settingsSaveMsg").textContent = ""), 2500);
        toast("Settings saved", "ok");
      } catch (err) {
        toast(`Failed to save settings: ${err.message}`, "err");
      }
    });

    bindComparisonDialog();

    // Drawer Controls
    $("btnCancelJob").addEventListener("click", () => apiFetch("/api/actions/cancel", { method: "POST" }).catch((err) => toast(`Could not cancel: ${err.message}`, "err")));
    $("btnClearLog").addEventListener("click", () => {
      $("logTail").innerHTML = "";
      renderVerifyResults([]);
      if (!state.jobRunning) {
        state.jobs = [];
        renderActivityQueue();
      }
    });
    $("btnToggleDrawer").addEventListener("click", () => {
      state.drawerCollapsed = !state.drawerCollapsed;
      $("activityDrawer").classList.toggle("collapsed", state.drawerCollapsed);
      $("btnToggleDrawer").textContent = state.drawerCollapsed ? "Expand ▲" : "Collapse ▼";
    });
    $("drawerHeader").addEventListener("click", (event) => {
      if (event.target.closest("button")) return;
      $("btnToggleDrawer").click();
    });
  }

  // Init
  async function init() {
    window.addEventListener("pagehide", () => {
      if (state.eventSource) {
        state.eventSource.close();
        state.eventSource = null;
      }
    });
    bindEvents();
    connectSSE();
    await Promise.all([refreshConfig(), refreshStatus({ rescan: true }), loadSetup(), loadStorage()]);
    const startupApplied = applyStartupTab();
    await Promise.all([loadGarageSnapshot(), startupApplied ? Promise.resolve() : restoreLastTab()]);
  }

  // ---- Setup Assistant ----------------------------------------------------
  const SETUP_STATE = {
    ok: ["OK", "pill-green"], action: ["Recommended", "pill-amber"], optional: ["Optional", "pill-neutral"],
    warning: ["Attention", "pill-red"], info: ["Info", "pill-neutral"],
  };

  async function loadSetup() {
    try {
      state.setup = await apiFetch("/api/setup");
    } catch (err) {
      $("setupMeta").textContent = `Could not check this PC: ${err.message}`;
      return;
    }
    renderSetup();
  }

  function renderSetup() {
    const setup = state.setup;
    if (!setup) return;
    const where = setup.installed ? "installed copy" : "development checkout";
    $("setupMeta").textContent = `WOT G.I.M ${setup.version} (${where}) · data folder: ${setup.data_dir}`;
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
    $("setupBanner").hidden = pending.length === 0;
    $("setupBannerText").textContent = pending.length === 1
      ? `Setup: 1 recommended step for this PC (${pending[0].title}).`
      : `Setup: ${pending.length} recommended steps for this PC.`;
    renderSyncPlanAndTabDots();
  }

  function openSetupAssistant() {
    document.querySelector('[data-tab="settings"]').click();
    $("setupAssistant").scrollIntoView({ block: "start" });
  }

  function applyStartupTab() {
    if (state.userSwitchedTab) return false;
    const tab = state.config?.ui?.startup_tab;
    if (!tab) return false;
    const button = document.querySelector(`[data-tab="${CSS.escape(tab)}"]`);
    if (!button) return false;
    if (!button.classList.contains("active")) {
      state.restoringTab = true;
      try {
        button.click();
      } finally {
        state.restoringTab = false;
      }
    }
    return true;
  }

  async function restoreLastTab() {
    if (state.userSwitchedTab) return;
    try {
      const { tab } = await apiFetch("/api/ui-state");
      if (state.userSwitchedTab) return;
      const mapped = tab === "catalog" || tab === "camos" ? "vehicles" : tab;
      const button = mapped ? document.querySelector(`[data-tab="${CSS.escape(mapped)}"]`) : null;
      if (!button || button.classList.contains("active")) return;
      state.restoringTab = true;
      try {
        button.click();
      } finally {
        state.restoringTab = false;
      }
    } catch {
      // Not critical: stay on the default tab.
    }
  }

  init();
})();
