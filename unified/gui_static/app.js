import { openTextureComparison, bindComparisonDialog } from "/static/comparison.js";

(() => {
  "use strict";

  const PAGE_SIZE = 60;
  const CAMO_PAGE_SIZE = 24;
  const MAX_LOG_LINES = 300;
  let refreshStatusTimer = null;

  const state = {
    status: null,
    config: null,
    configRevision: null,
    availableModels: [],
    catalog: [],
    catalogPage: 1,
    catalogView: "vehicles",
    activeMap: "",
    camoCatalog: [],
    camoPage: 1,
    camoSelection: new Set(),
    savedCamoSelection: null,
    camoScale: 4,
    savedCamoScale: 4,
    camoSaving: false,
    maps: {},
    clientMaps: [],
    jobRunning: false,
    jobs: [],
    activeBuild: null,
    drawerCollapsed: false,
    shadowsDirty: false,
    settingsDirty: false,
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
      tqEl.textContent = "TEXTURE_QUALITY: 0";
      tqEl.className = "pill-badge pill-green";
      tqEl.title = "preferences.xml TEXTURE_QUALITY";
    } else if (tq != null) {
      tqEl.textContent = `TEXTURE_QUALITY: ${tq}`;
      tqEl.className = "pill-badge pill-amber";
      tqEl.title = "Set Graphics -> Texture Quality to Maximum in World of Tanks settings";
    } else {
      tqEl.textContent = "TEXTURE_QUALITY: —";
      tqEl.className = "pill-badge pill-neutral";
      tqEl.title = "Set Graphics -> Texture Quality to Maximum in World of Tanks settings";
    }

    const git = s.git || {};
    const gitEl = $("pillGit");
    if (git.branch || git.tag || git.commit) {
      const ref = git.tag || git.branch || "HEAD";
      const sha = git.commit ? ` @ ${git.commit}` : "";
      const dirty = git.dirty ? " *" : "";
      gitEl.textContent = `${ref}${sha}${dirty}`;
      gitEl.className = `pill-badge ${git.dirty ? "pill-amber" : "pill-blue"}`;
    } else {
      gitEl.textContent = "git: —";
      gitEl.className = "pill-badge pill-neutral";
    }

    setJobRunning(Boolean(s.job_running ?? state.jobRunning));
    updateApplySyncButton();
  }

  function computePendingSync() {
    const plan = state.status?.sync_plan;
    const summary = Array.isArray(plan?.summary) ? [...plan.summary] : [];
    if (state.shadowsDirty) summary.push("Save Shadows & Visuals changes");
    if (state.settingsDirty) summary.push("Save Settings changes");
    if (camoSelectionChanged()) summary.push("Save Camouflage selection");
    for (const key of Object.keys(state.maps || {})) {
      if (mapSelectionChanged(key)) summary.push(`Save ${key} map selection`);
    }
    return {
      count: summary.length,
      summary,
      nativeBlocked: plan?.native_blocked_reason || "",
    };
  }

  function updateApplySyncButton() {
    const btn = $("btnApplySync");
    if (!btn) return;
    if (!state.status) return;
    if (clientMissing()) {
      btn.textContent = "Set game folder";
      btn.className = "btn btn-primary";
      btn.title = "World of Tanks was not found. Choose its folder in Settings & Git.";
      return;
    }
    const pending = computePendingSync();
    if (pending.count > 0) {
      btn.textContent = `Apply & Sync (${pending.count})`;
      btn.className = "btn btn-primary";
      const note = pending.nativeBlocked ? `\nNote: ${pending.nativeBlocked}` : "";
      btn.title = `${pending.summary.join("\n")}${note}`;
    } else {
      btn.textContent = "Synced ✓";
      btn.className = "btn btn-secondary btn-synced";
      btn.title = pending.nativeBlocked
        ? `VFS synced · Native skipped: ${pending.nativeBlocked}`
        : "Everything is built and synced to World of Tanks";
    }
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

  function renderMyTanks() {
    renderCoreSummary();
    const cfg = state.config;
    const rawTanks = state.status?.tanks;
    const statusTanks = Array.isArray(rawTanks)
      ? Object.fromEntries(rawTanks.map((item) => [item.key, item]))
      : (rawTanks || {});
    const grid = $("myTanksGrid");
    if (!cfg) {
      grid.innerHTML = `<p class="muted">Loading configuration...</p>`;
      return;
    }

    const tanks = cfg.tanks || [];
    $("tabCountTanks").textContent = String(tanks.length);

    if (tanks.length === 0) {
      grid.innerHTML = `<div class="card"><p class="muted">No 4K tanks configured yet. Use "Browse All Client Tanks" to add vehicles.</p></div>`;
    } else {
      grid.innerHTML = tanks
        .map((t) => {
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
          const tierLabel = t.tier ? `Tier ${t.tier}` : "";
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
                <span>${escapeHtml(t.wotmod || `${t.key}_4k.wotmod`)}</span>
                <span>${exists ? `${formatBytes(st.size)}${st.marked ? " · MIP badges" : ""}` : "Not built"}</span>
              </div>

              <div class="card-toggles">
                <label class="toggle-row">
                  <input type="checkbox" class="chk-tank-enabled" ${t.enabled !== false ? "checked" : ""} />
                  <span>Enabled</span>
                </label>
                <label class="toggle-row">
                  <input type="checkbox" class="chk-tank-chassis" ${t.include_chassis ? "checked" : ""} />
                  <span>Include Chassis</span>
                </label>
                <label class="toggle-row">
                  <input type="checkbox" class="chk-tank-badges" ${t.mark_badges ? "checked" : ""} />
                  <span>MIP Badges</span>
                </label>
              </div>

              <div class="card-actions">
                <button class="btn btn-secondary btn-sm btn-inspect">Inspect / Preview</button>
                <button class="btn btn-primary btn-sm btn-build-single">${needsRebuild ? "Rebuild" : "Build Single"}</button>
                <button class="btn btn-danger-ghost btn-sm btn-remove-tank">Remove</button>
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
      : selectedCamos === 0 ? "None selected"
      : rebuildCamos ? "Rebuild needed"
      : camosSt.synced ? "Synced" : camosExists ? "Built" : "Not built";
    const camosCls = activeCamos ? activeCamos.cls
      : rebuildCamos ? "pill-amber" : camosSt.synced ? "pill-green" : "pill-neutral";
    $("camosCardContainer").innerHTML = `
      <article class="card package-summary ${cfg.include_camos === false ? "disabled-card" : ""}" aria-labelledby="camoSummaryTitle">
        <div>
          <div class="core-title-row">
            <h2 class="card-title" id="camoSummaryTitle">4K Camouflages &amp; Style Patterns</h2>
            <span class="pill-badge ${camosCls}" id="camosSummaryBadge">${camosLabel}</span>
          </div>
          <div class="card-meta">
            ${selectedCamos == null ? "" : `<span>${selectedCamos} selected</span>`}
            ${camosExists ? `<code>camos_4k.wotmod</code><span>${formatBytes(camosSt.size)}${camosSt.marked ? " · MIP badges" : ""}</span>` : ""}
          </div>
        </div>
        <div class="card-actions">
          <label class="toggle-row">
            <input type="checkbox" id="chkCamosEnabled" ${cfg.include_camos !== false ? "checked" : ""} />
            <span>Include in build and sync</span>
          </label>
          <label class="toggle-row" title="Blend resolution &amp; MIP level stencils into each camo's colors">
            <input type="checkbox" id="chkCamosBadges" ${cfg.camo_mark_badges ? "checked" : ""} />
            <span>MIP Badges</span>
          </label>
          <button class="btn btn-secondary btn-sm" id="btnInspectCamos">Browse Camouflages</button>
          <button class="btn btn-primary btn-sm" id="btnBuildCamos" ${selectedCamos === 0 ? "disabled" : ""}>${rebuildCamos ? "Rebuild" : "Build Selected"}</button>
        </div>
      </article>
    `;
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
  // Texture Inspector Modal
  // =========================================================================

  async function openInspector(tank) {
    const modal = $("inspectorModal");
    $("inspectorTitle").textContent = `${tank.display_name || tank.vehicle_dir} — Textures (AM + ANM)`;
    $("inspectorSubtitle").textContent = `${tank.nation} / ${tank.vehicle_dir} (Chassis: ${tank.include_chassis ? "Included" : "Excluded"})`;
    $("inspectorBody").innerHTML = `<p class="muted">Inspecting DDS headers from client .pkg archives...</p>`;
    if (!modal.open) modal.showModal();

    try {
      const endpoint = `/api/tank-textures?${new URLSearchParams({
        nation: tank.nation,
        vehicle_dir: tank.vehicle_dir,
        include_chassis: tank.include_chassis ? "1" : "0",
      })}`;
      const data = await apiFetch(endpoint);
      const textures = data.textures || [];
      if (textures.length === 0) {
        $("inspectorBody").innerHTML = `<p class="muted">No HD textures found for this vehicle.</p>`;
        return;
      }

      const rows = textures
        .map((tex, index) => {
          const thumb = tex.cache_file
            ? `<img class="tex-thumb" src="/api/preview?file=${encodeURIComponent(tex.cache_file)}" alt="" loading="lazy" />`
            : "";
          const action = tex.built || tex.cache_file ? "Compare" : "View vanilla";
          return `
            <tr>
              <td><button class="btn btn-secondary btn-sm" data-texture-index="${index}" aria-label="${action}: ${escapeHtml(tex.name)}">${thumb}${action}</button></td>
              <td><code>${escapeHtml(tex.rel_base || tex.name)}</code><br><span class="muted">${escapeHtml(tex.pkg || "")}</span></td>
              <td>${tex.vw}×${tex.vh} → <strong>${tex.tw}×${tex.th}</strong></td>
              <td><code>${escapeHtml(tex.fourcc || "")}</code> (${escapeHtml(tex.tex_type || "")})</td>
              <td><span class="pill-badge ${tex.cache_file ? "pill-green" : "pill-neutral"}">${tex.cache_file ? "Cached" : "Pending"}</span></td>
            </tr>
          `;
        })
        .join("");

      $("inspectorBody").innerHTML = `
        <table class="tex-table">
          <thead>
            <tr>
              <th>Preview</th>
              <th>Texture / Package</th>
              <th>Resolution (Vanilla → 4K)</th>
              <th>Format</th>
              <th>Cache</th>
            </tr>
          </thead>
          <tbody>${rows}</tbody>
        </table>
      `;
      $("inspectorBody").onclick = (event) => {
        const button = event.target.closest("[data-texture-index]");
        if (button) openTextureComparison(textures, Number(button.dataset.textureIndex));
      };
    } catch (err) {
      $("inspectorBody").innerHTML = `<p class="log-err">Failed to inspect textures: ${escapeHtml(err.message)}</p>`;
    }
  }

  // =========================================================================
  // Tab 2: Shadows, Visuals & Proxy
  // =========================================================================

  function setShadowsDirty(dirty) {
    state.shadowsDirty = dirty;
    const pill = $("shadowsDirtyPill");
    if (pill) pill.hidden = !dirty;
    updateApplySyncButton();
  }

  function setSettingsDirty(dirty) {
    state.settingsDirty = dirty;
    const pill = $("settingsDirtyPill");
    if (pill) pill.hidden = !dirty;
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
    const items = state.catalog;
    const totalPages = Math.max(1, Math.ceil(items.length / PAGE_SIZE));
    state.catalogPage = Math.min(state.catalogPage, totalPages);
    const start = (state.catalogPage - 1) * PAGE_SIZE;
    const slice = items.slice(start, start + PAGE_SIZE);

    $("catalogSummary").textContent = `${items.length} vehicle${items.length === 1 ? "" : "s"} • Page ${state.catalogPage} of ${totalPages}`;

    const configuredDirs = new Set((state.config?.tanks || []).map((t) => `${t.nation}:${t.vehicle_dir}`));
    const grid = $("catalogGrid");

    if (slice.length === 0) {
      grid.innerHTML = `<p class="muted">No matching vehicles found.</p>`;
    } else {
      grid.innerHTML = slice
        .map((v) => {
          const added = configuredDirs.has(`${v.nation}:${v.vehicle_dir}`);
          const styleCount = Array.isArray(v.skin_dirs) ? v.skin_dirs.length : 0;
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
              </div>
              <button
                class="btn ${added ? "btn-secondary" : "btn-primary"} btn-sm btn-add-catalog"
                data-nation="${escapeHtml(v.nation)}"
                data-dir="${escapeHtml(v.vehicle_dir)}"
                data-name="${escapeHtml(v.display_name || v.vehicle_dir)}"
                data-tier="${v.tier ?? ""}"
                ${added ? "disabled" : ""}
              >
                ${added ? "Added to 4K" : "+ Add to 4K"}
              </button>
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

  function switchCatalogView(view) {
    state.catalogView = view;
    document.querySelectorAll("[data-catalog-view]").forEach((button) => {
      const active = button.dataset.catalogView === view;
      button.classList.toggle("active", active);
      button.setAttribute("aria-selected", String(active));
    });
    $("vehiclesCatalog").hidden = view !== "vehicles";
    $("camosCatalog").hidden = view !== "camos";
    $("mapsCatalog").hidden = view !== "maps";
    if (view === "camos") {
      loadCamoCatalog();
    } else if (view === "maps") {
      syncMapSelectors();
      loadClientMapList();
      loadMapCatalog(state.activeMap);
    } else if (state.catalog.length === 0) {
      loadCatalog();
    }
  }

  function getMapState(mapKey) {
    if (!state.maps[mapKey]) {
      state.maps[mapKey] = {
        textures: [],
        chosen: new Set(),
        saved: null,
        scale: 2,
        savedScale: 2,
        saving: false,
        page: 1,
        package: null,
      };
    }
    return state.maps[mapKey];
  }

  function syncMapSelectors() {
    const maps = state.status?.maps || [];
    const sel = $("mapCatalogSelect");
    if (!sel) return;
    if (maps.length && !maps.some((m) => m.key === state.activeMap)) {
      state.activeMap = maps[0].key;
    } else if (!maps.length) {
      state.activeMap = "";
    }
    sel.replaceChildren(...maps.map((m) => new Option(`${m.name} (${m.map_id})`, m.key)));
    sel.value = state.activeMap;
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

  function mapTextureCard(tex, index, dimensions, control = "") {
    const params = new URLSearchParams({ map: tex.map, entry: tex.entry, variant: "vanilla", thumb: "1" });
    return `<article class="catalog-card camo-card">
      <button class="camo-card-preview" type="button" data-map-texture="${index}" aria-label="Inspect ${escapeHtml(tex.name)}">
        <img class="catalog-preview-image" src="/api/texture-image?${escapeHtml(params)}" alt="" loading="lazy" decoding="async">
      </button>
      <div class="catalog-card-name">${escapeHtml(tex.name)}</div>
      <div class="catalog-card-dir" title="${escapeHtml(tex.entry)}">${escapeHtml(tex.pkg)}</div>
      <div class="catalog-stats">
        <span class="pill">${escapeHtml(dimensions)}</span>
        <span class="pill">${tex.local ? "Map package" : "Shared"}</span>
        ${tex.built ? '<span class="pill">Built</span>' : ""}
      </div>
      ${control}
    </article>`;
  }

  function mapShownTextures(mapKey) {
    const map = getMapState(mapKey);
    const q = $("mapSearch").value.trim().toLowerCase();
    const builtOnly = $("mapBuiltOnly").checked;
    const selectedOnly = $("mapSelectedOnly").checked;
    const localOnly = $("mapLocalOnly").checked;
    return map.textures.filter((tex) => tex.entry.toLowerCase().includes(q)
      && (!builtOnly || tex.built)
      && (!selectedOnly || map.chosen.has(tex.entry))
      && (!localOnly || tex.local));
  }

  function renderActiveMapCatalog() {
    const mapKey = state.activeMap;
    const map = getMapState(mapKey);
    const grid = $("mapGrid");
    const summary = $("mapSummary");
    const shown = mapShownTextures(mapKey);
    const pages = Math.max(1, Math.ceil(shown.length / PAGE_SIZE));
    map.page = Math.max(1, Math.min(map.page, pages));
    const start = (map.page - 1) * PAGE_SIZE;
    const page = shown.slice(start, start + PAGE_SIZE);
    summary.textContent = `${shown.length} of ${map.textures.length} albedo textures · Page ${map.page} of ${pages}`;
    grid.innerHTML = page.map((tex, i) => {
      const idx = start + i;
      const disabledReason = textureBuildLimit(tex, map.scale);
      return mapTextureCard(tex, idx, textureTargetLabel(tex, map.scale, disabledReason),
        `<label class="toggle-row"><input type="checkbox" data-select-map="${idx}"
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
      if (event.target.checked) map.chosen.add(tex.entry);
      else map.chosen.delete(tex.entry);
      if ($("mapSelectedOnly").checked) renderActiveMapCatalog();
      else updateMapControls();
    };
    updateMapControls();
  }

  async function loadMapCatalog(mapKey = state.activeMap) {
    if (!mapKey) return;
    state.activeMap = mapKey;
    const map = getMapState(mapKey);
    $("mapSummary").textContent = "Scanning map albedo textures…";
    try {
      const data = await apiFetch(`/api/map-albedo?map=${encodeURIComponent(mapKey)}`);
      const dirty = mapSelectionChanged(mapKey);
      map.textures = data.textures;
      map.package = data.package;
      map.saved = savedTexturePaths(data);
      map.savedScale = data.scale;
      if (!dirty) {
        map.chosen = new Set(map.saved);
        map.scale = map.savedScale;
      }
      $("mapScale").value = String(map.scale);
      renderActiveMapCatalog();
    } catch (err) {
      $("mapSummary").textContent = `Map catalog error: ${err.message}`;
    }
  }

  function savedTexturePaths(data) {
    return new Set([...data.missing, ...data.textures.filter((tex) => tex.selected).map((tex) => tex.entry)]);
  }

  // Decals share a client atlas capped at 1024 px; other map textures cap at 4096 px.
  const isDecal = (tex) => String(tex.entry || "").toLowerCase().startsWith("maps/decals_pbs/");
  const sizeCap = (tex) => (isDecal(tex) ? 1024 : 4096);

  function effectiveScale(tex, scale) {
    const longest = Math.max(tex.vw, tex.vh);
    const cap = sizeCap(tex);
    if (scale === 4 && longest * 4 > cap && longest * 2 <= cap) return 2;
    return scale;
  }

  function textureBuildLimit(tex, scale) {
    if (tex.blocker) return tex.blocker;
    if (tex.supported === false) return "Unsupported layout";
    const cap = sizeCap(tex);
    return Math.max(tex.vw, tex.vh) * effectiveScale(tex, scale) > cap ? `Exceeds ${cap} px` : "";
  }

  function bindBulkTextureSelection(button, results, chosen, scale, render) {
    const eligible = results.filter((tex) => !textureBuildLimit(tex, scale));
    const allSelected = eligible.length > 0 && eligible.every((tex) => chosen.has(tex.entry));
    button.textContent = allSelected ? "Clear selected results" : "Select all results";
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
    const suffix = eff !== scale ? ` (${eff}× cap)` : "";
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
    const { saved, chosen, savedScale, scale } = getMapState(mapKey);
    return selectionChanged(saved, chosen, savedScale, scale);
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

  function renderMapSummaries() {
    const container = $("mapCardsContainer");
    if (!container) return;
    const maps = state.status?.maps || [];
    container.innerHTML = maps.map((pkg) => {
      const { text, cls, installed, conflict } = mapPackageBadge(pkg);
      const mapState = getMapState(pkg.key);
      mapState.package = pkg;
      const busy = state.jobRunning || mapState.saving;
      const buildBlocked = mapState.saving || !canQueueTarget(`map:${pkg.key}`) || !pkg.selected_count;
      const titleAttr = pkg.local_ok === false ? pkg.local_detail : (pkg.ok === false ? pkg.detail : "");
      return `
        <article class="card package-summary ${pkg.enabled === false ? "disabled-card" : ""}" data-map-key="${escapeHtml(pkg.key)}">
          <div>
            <div class="core-title-row">
              <h2 class="card-title">${escapeHtml(pkg.name)} Map Textures</h2>
              <span class="pill-badge ${cls}" data-map-badge="${escapeHtml(pkg.key)}" title="${escapeHtml(titleAttr)}" role="status">${escapeHtml(text)}</span>
            </div>
            <div class="card-meta">
              <span>${pkg.selected_count} selected · ${pkg.scale}×</span>
              <code>${escapeHtml(pkg.wotmod)}</code>
              <span>${pkg.built ? `${formatBytes(pkg.size)}${pkg.marked ? " · MIP badges" : ""}` : ""}</span>
            </div>
          </div>
          <div class="card-actions">
            <label class="toggle-row">
              <input type="checkbox" class="chk-map-enabled" data-map-enabled="${escapeHtml(pkg.key)}" ${pkg.enabled !== false ? "checked" : ""} ${mapState.saving ? "disabled" : ""} />
              <span>Enabled</span>
            </label>
            <label class="toggle-row">
              <input type="checkbox" class="chk-map-badges" data-map-badges="${escapeHtml(pkg.key)}" ${pkg.mark_badges ? "checked" : ""} ${mapState.saving ? "disabled" : ""} />
              <span>MIP Badges</span>
            </label>
            <button class="btn btn-secondary btn-sm" data-browse-map="${escapeHtml(pkg.key)}">Browse ${escapeHtml(pkg.name)}</button>
            <button class="btn btn-secondary btn-sm" data-build-map="${escapeHtml(pkg.key)}" ${buildBlocked ? "disabled" : ""}>${pkg.built && pkg.rebuild ? "Rebuild" : "Build Selected"}</button>
            <button class="btn btn-primary btn-sm" data-install-map="${escapeHtml(pkg.key)}" ${busy || !pkg.built || pkg.rebuild || conflict || installed ? "disabled" : ""}>${pkg.installed && pkg.local_differs ? "Reinstall" : "Install"}</button>
            <button class="btn btn-danger-ghost btn-sm" data-remove-map="${escapeHtml(pkg.key)}" ${busy || !(pkg.installed || pkg.desired) ? "disabled" : ""}>Remove</button>
            <button class="btn btn-danger-ghost btn-sm" data-delete-map="${escapeHtml(pkg.key)}" title="Remove map from list" ${busy || pkg.installed ? "disabled" : ""}>✕</button>
          </div>
        </article>`;
    }).join("") || '<p class="muted">No map packages configured. Click + Add Map to browse client maps.</p>';
  }

  function updateMapControls() {
    const mapKey = state.activeMap;
    const map = getMapState(mapKey);
    const { textures, chosen, scale, saving } = map;
    const bulk = $("btnBulkMap");
    bindBulkTextureSelection(bulk, mapShownTextures(mapKey), chosen, scale, renderActiveMapCatalog);
    const unavailable = unavailableTextures(textures, chosen, scale).length;
    $("mapSelection").textContent = `${chosen.size} selected${unavailable ? ` · ${unavailable} unavailable at ${scale}×` : ""}`;
    $("btnRemoveMissingMap").hidden = !unavailable;
    $("btnRemoveMissingMap").disabled = saving;
    bulk.disabled = saving || !bulk.onclick;
    $("btnSaveMap").disabled = saving || !!unavailable || !mapSelectionChanged(mapKey);
    $("btnBuildMap").disabled = saving || !canQueueTarget(`map:${mapKey}`) || !chosen.size || !!unavailable;
    const pkg = map.package || (state.status?.maps || []).find((m) => m.key === mapKey);
    const changed = mapSelectionChanged(mapKey);
    $("btnInstallMap").disabled = saving || state.jobRunning || !pkg?.built || pkg.rebuild || changed || !chosen.size;
    $("btnRemoveMap").disabled = saving || state.jobRunning || !(pkg?.installed || pkg?.desired);
    const activeMap = targetBadgeState(`map:${mapKey}`);
    const buildLabel = activeMap ? activeMap.text
      : !pkg?.built ? "Not built" : (pkg.rebuild || changed ? "Rebuild needed" : "Built");
    const installLabel = pkg?.installed ? (pkg.local_differs ? "Earlier build installed" : "Installed") : "Not installed";
    const detail = pkg?.local_exists && pkg.local_ok === false ? pkg.local_detail : (pkg?.ok === false ? pkg.detail : "");
    $("mapPackageStatus").textContent = pkg
      ? `${pkg.name} (${pkg.map_id}) · ${buildLabel} · ${installLabel}${pkg.marked ? " · MIP badges" : ""}${detail ? ` · ${detail}` : ""}`
      : "Package status unavailable";
    renderMapSummaries();
    updateApplySyncButton();
  }

  async function saveMapSelection(mapKey = state.activeMap) {
    if (!mapSelectionChanged(mapKey)) return true;
    const map = getMapState(mapKey);
    const chosen = new Set(map.chosen);
    const scale = map.scale;
    map.saving = true;
    updateMapControls();
    try {
      const data = await apiFetch("/api/map-selection", {
        method: "POST", body: JSON.stringify({ map: mapKey, textures: [...chosen], scale }),
      });
      map.saved = chosen;
      map.savedScale = data.scale;
      await refreshStatus();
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
    return selectionChanged(state.savedCamoSelection, state.camoSelection, state.savedCamoScale, state.camoScale);
  }

  function updateCamoControls() {
    const chosen = state.camoSelection;
    const unavailable = unavailableTextures(state.camoCatalog, chosen, state.camoScale);
    const bulk = $("btnBulkCamos");
    bindBulkTextureSelection(bulk, camoResults(), chosen, state.camoScale, renderCamoCatalog);
    bulk.disabled = state.camoSaving || !bulk.onclick;
    $("camoCatalogSelection").textContent = `${chosen.size} selected${unavailable.length ? ` · ${unavailable.length} unavailable` : ""}`;
    $("btnRemoveMissingCamos").hidden = !unavailable.length;
    $("btnRemoveMissingCamos").disabled = state.camoSaving;
    $("btnSaveCamos").disabled = state.camoSaving || !!unavailable.length || !camoSelectionChanged();
    $("btnBuildCatalogCamos").disabled = state.camoSaving || state.jobRunning || !chosen.size || !!unavailable.length;
    updateApplySyncButton();
  }

  async function loadCamoCatalog(rescan = false) {
    $("camoSummary").textContent = "Scanning camouflage textures…";
    try {
      const data = await apiFetch(`/api/camo-textures${rescan ? "?rescan=1" : ""}`);
      const dirty = camoSelectionChanged();
      state.camoCatalog = data.textures.map((tex, index) => ({
        ...tex, index, search: [tex.name, tex.entry, ...tex.aliases].join(" ").toLowerCase(),
      }));
      state.savedCamoSelection = savedTexturePaths(data);
      state.savedCamoScale = data.scale;
      if (!dirty) {
        state.camoSelection = new Set(state.savedCamoSelection);
        state.camoScale = data.scale;
      }
      $("camoScale").value = String(state.camoScale);
      const filter = $("camoNation");
      const nation = filter.value;
      filter.replaceChildren(new Option("All Nations", ""));
      [...new Set(state.camoCatalog.map((tex) => tex.nation))].sort().forEach((value) => filter.add(new Option(value, value)));
      filter.value = [...filter.options].some((option) => option.value === nation) ? nation : "";
      renderCamoCatalog();
    } catch (err) {
      $("camoSummary").textContent = `Camouflage catalog error: ${err.message}`;
    }
  }

  function camoResults() {
    const q = $("camoSearch").value.trim().toLowerCase();
    const nation = $("camoNation").value;
    const selectedOnly = $("camoOnlySelected").checked;
    return state.camoCatalog.filter((tex) => tex.search.includes(q)
      && (!nation || tex.nation === nation) && (!selectedOnly || state.camoSelection.has(tex.entry)));
  }

  function renderCamoCatalog() {
    const items = camoResults();
    const pages = Math.max(1, Math.ceil(items.length / CAMO_PAGE_SIZE));
    state.camoPage = Math.max(1, Math.min(state.camoPage, pages));
    const start = (state.camoPage - 1) * CAMO_PAGE_SIZE;
    const page = items.slice(start, start + CAMO_PAGE_SIZE);
    $("camoSummary").textContent = `${items.length} of ${state.camoCatalog.length} patterns · Page ${state.camoPage} of ${pages}`;
    $("camoCatalogGrid").innerHTML = page.map((tex) => {
      const params = new URLSearchParams({ entry: tex.entry, variant: "vanilla", thumb: "1" });
      const title = tex.aliases.length > 1 ? tex.aliases.join(" · ") : tex.name;
      const disabledReason = textureBuildLimit(tex, state.camoScale);
      return `
        <article class="catalog-card camo-card">
          <button class="camo-card-preview" type="button" data-compare-camo="${tex.index}" aria-label="Inspect ${escapeHtml(tex.name)}">
            <img class="catalog-preview-image" src="/api/texture-image?${escapeHtml(params)}" alt="" loading="lazy" decoding="async">
          </button>
          <div class="catalog-card-name" title="${escapeHtml(title)}">${escapeHtml(tex.name)}${tex.aliases.length > 1 ? ` <span class="muted">+${tex.aliases.length - 1}</span>` : ""}</div>
          <div class="catalog-card-dir">${escapeHtml(tex.entry.split("/").at(-1))}</div>
          <div class="catalog-stats">
            <span class="pill">${escapeHtml(tex.nation)}</span>
            <span class="pill">${textureTargetLabel(tex, state.camoScale, disabledReason)}</span>
            ${tex.built ? '<span class="pill">Built</span>' : ""}
          </div>
          <label class="toggle-row"><input type="checkbox" data-select-camo="${tex.index}"
            ${state.camoSelection.has(tex.entry) ? "checked" : disabledReason ? "disabled" : ""}>
            ${escapeHtml(disabledReason || "Upscale")}</label>
        </article>`;
    }).join("") || '<p class="muted">No matching camouflage textures.</p>';
    $("camoCatalogPagination").innerHTML = pages > 1 ? `
      <button class="btn btn-secondary btn-sm" data-camo-page="-1" ${state.camoPage === 1 ? "disabled" : ""}>Previous</button>
      <span class="muted">Page ${state.camoPage} / ${pages}</span>
      <button class="btn btn-secondary btn-sm" data-camo-page="1" ${state.camoPage === pages ? "disabled" : ""}>Next</button>` : "";
    updateCamoControls();
  }

  async function saveCamoCatalogSelection() {
    if (!camoSelectionChanged()) return true;
    state.camoSaving = true;
    updateCamoControls();
    const chosen = new Set(state.camoSelection);
    try {
      const data = await apiFetch("/api/camo-selection", {
        method: "POST",
        body: JSON.stringify({ camo_textures: [...chosen], scale: state.camoScale }),
      });
      if (state.config) Object.assign(state.config, { camo_textures: data.camo_textures, camo_scale: data.scale });
      state.savedCamoSelection = chosen;
      state.savedCamoScale = data.scale;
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
    const nextTanks = [
      ...(state.config.tanks || []),
      {
        key,
        wotmod: `${key}_4k.wotmod`,
        nation,
        vehicle_dir: vehicleDir,
        display_name: displayName,
        tier: tier ? Number(tier) : undefined,
        enabled: true,
        include_chassis: false,
        mark_badges: false,
        include_skins_chassis: [],
      },
    ];
    await saveConfigPatch({ ...state.config, tanks: nextTanks });
    renderMyTanks();
    renderCatalogPage();
    toast(`Added ${displayName} to Dashboard`, "ok");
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

        const models = new Set(state.availableModels);
        if (cfg.am_model) models.add(cfg.am_model);
        $("cfgAmModel").innerHTML = [...models]
          .map((m) => `<option value="${escapeHtml(m)}" ${m === cfg.am_model ? "selected" : ""}>${escapeHtml(m)}</option>`)
          .join("");
        const anmModels = new Set(state.availableModels);
        const curAnm = cfg.anm_model || "4x-Normal-RG0-DXT5nm";
        anmModels.add(curAnm);
        $("cfgAnmModel").innerHTML = [...anmModels]
          .map((m) => `<option value="${escapeHtml(m)}" ${m === curAnm ? "selected" : ""}>${escapeHtml(m)}</option>`)
          .join("");
      }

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
      const revision = state.configRevision;
      apiFetch("/api/config").then((data) => {
        if (state.configRevision === revision) {
          state.config = data.config;
          state.configRevision = data.revision;
        }
      }).catch(() => {});
      scheduleRefreshStatus();
      if (!$("camosCatalog").hidden && $("panel-catalog").classList.contains("active")) loadCamoCatalog();
      if (!$("mapsCatalog").hidden && $("panel-catalog").classList.contains("active")) {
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
      if (!$("camosCatalog").hidden && $("panel-catalog").classList.contains("active")) loadCamoCatalog();
      if (!$("mapsCatalog").hidden && $("panel-catalog").classList.contains("active")) {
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

  async function refreshStatus() {
    try {
      state.status = await apiFetch("/api/status");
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
    await saveConfigPatch({
      ...state.config,
      game_dir: $("cfgGameDir").value.trim(),
      profile: $("cfgProfile").value,
      gpu_id: Number($("cfgGpuId").value) || 0,
      am_model: $("cfgAmModel").value,
      anm_model: $("cfgAnmModel").value,
      e_cores_only: $("cfgECoresOnly").checked,
      use_npu: $("cfgUseNpu").checked,
      compute_mode: $("cfgComputeMode").value,
      include_camos: $("cfgIncludeCamos").checked,
    });
    setSettingsDirty(false);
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
    if (camoSelectionChanged()) {
      if (!(await saveCamoCatalogSelection())) return false;
    }
    for (const key of Object.keys(state.maps || {})) {
      if (mapSelectionChanged(key)) {
        if (!(await saveMapSelection(key))) return false;
      }
    }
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
        if (tab === "catalog") switchCatalogView(state.catalogView);
        // Remember the tab so the next launch (or a GUI restart) reopens it.
        if (!state.restoringTab) {
          apiFetch("/api/ui-state", { method: "POST", body: JSON.stringify({ tab }) }).catch(() => {});
        }
      });
    });
    document.querySelectorAll("[data-catalog-view]").forEach((button) => {
      button.addEventListener("click", () => switchCatalogView(button.dataset.catalogView));
    });
    document.addEventListener("error", (event) => {
      if (!event.target.matches?.(".vehicle-preview-image, .catalog-preview-image")) return;
      const fallback = document.createElement("span");
      fallback.className = "muted";
      fallback.textContent = "Preview unavailable";
      event.target.replaceWith(fallback);
    }, true);

    // Header & Core Actions
    $("btnApplySync").addEventListener("click", async () => {
      if (clientMissing()) {
        document.querySelector('[data-tab="settings"]').click();
        $("cfgGameDir").focus();
        return;
      }
      try {
        if (!(await flushUnsavedEdits())) return;
        await triggerAction("/api/actions/apply-core", {}, "Apply & Sync");
      } catch (err) {
        toast(`Apply & Sync failed: ${err.message}`, "err");
      }
    });
    $("btnRebuildCore").addEventListener("click", () => triggerAction("/api/actions/build", { target: "core" }, "Rebuilding Core"));
    $("btnRebuildAll").addEventListener("click", () =>
      triggerAction("/api/actions/build", { target: "all" }, "Rebuilding All")
    );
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

    // My Tanks Grid Delegation
    $("myTanksGrid").addEventListener("click", async (e) => {
      const card = e.target.closest("[data-tank-key]");
      if (!card || !state.config) return;
      const key = card.dataset.tankKey;
      const tank = (state.config.tanks || []).find((t) => t.key === key);
      if (!tank) return;

      if (e.target.closest(".btn-inspect")) {
        openInspector(tank);
      } else if (e.target.closest(".btn-build-single")) {
        triggerAction("/api/actions/build", { target: tank.key, mark: Boolean(tank.mark_badges) }, `Building ${tank.display_name || tank.key}`);
      } else if (e.target.closest(".btn-remove-tank")) {
        const label = tank.display_name || key;
        if (!window.confirm(`Remove "${label}" from configured 4K vehicles? Click Apply & Sync afterwards to clean up its .wotmod from the client.`)) {
          return;
        }
        try {
          const nextTanks = state.config.tanks.filter((t) => t.key !== key);
          await saveConfigPatch({ ...state.config, tanks: nextTanks });
          renderMyTanks();
          if (state.catalog.length > 0) renderCatalogPage();
          toast(`Removed ${label}`, "ok");
        } catch (err) {
          toast(`Remove failed: ${err.message}`, "err");
        }
      }
    });

    $("myTanksGrid").addEventListener("change", async (e) => {
      const card = e.target.closest("[data-tank-key]");
      if (!card || !state.config) return;
      const key = card.dataset.tankKey;
      const nextTanks = (state.config.tanks || []).map((t) => {
        if (t.key !== key) return t;
        if (e.target.classList.contains("chk-tank-enabled")) return { ...t, enabled: e.target.checked };
        if (e.target.classList.contains("chk-tank-chassis")) return { ...t, include_chassis: e.target.checked };
        if (e.target.classList.contains("chk-tank-badges")) return { ...t, mark_badges: e.target.checked };
        return t;
      });
      try {
        await saveConfigPatch({ ...state.config, tanks: nextTanks });
        renderMyTanks();
      } catch (err) {
        e.target.checked = !e.target.checked;
        renderMyTanks();
        toast(`Save failed: ${err.message}`, "err");
      }
    });

    // Camos Card Delegation
    $("camosCardContainer").addEventListener("click", (e) => {
      if (e.target.closest("#btnInspectCamos")) {
        state.catalogView = "camos";
        document.querySelector('[data-tab="catalog"]').click();
      } else if (e.target.closest("#btnBuildCamos")) {
        triggerAction("/api/actions/build", { target: "camos", mark: Boolean(state.config?.camo_mark_badges) }, "Building Selected Camouflages");
      }
    });

    $("camosCardContainer").addEventListener("change", async (e) => {
      if (e.target.id === "chkCamosEnabled" && state.config) {
        await saveConfigPatch({ ...state.config, include_camos: e.target.checked });
        renderMyTanks();
        renderSettingsAndGit();
      } else if (e.target.id === "chkCamosBadges" && state.config) {
        await saveConfigPatch({ ...state.config, camo_mark_badges: e.target.checked });
        renderMyTanks();
      }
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

    ["camoSearch", "camoNation", "camoOnlySelected"].forEach((id) => {
      $(id).addEventListener(id === "camoSearch" ? "input" : "change", () => {
        state.camoPage = 1;
        renderCamoCatalog();
      });
    });
    $("btnCamoRescan").addEventListener("click", () => loadCamoCatalog(true));
    $("camoScale").addEventListener("change", (event) => {
      state.camoScale = Number(event.target.value);
      renderCamoCatalog();
    });
    $("camoCatalogPagination").addEventListener("click", (event) => {
      const button = event.target.closest("[data-camo-page]");
      if (!button) return;
      state.camoPage += Number(button.dataset.camoPage);
      renderCamoCatalog();
      $("camoSummary").scrollIntoView({ block: "nearest" });
    });
    $("camoCatalogGrid").addEventListener("click", (event) => {
      const button = event.target.closest("[data-compare-camo]");
      if (button) openTextureComparison(state.camoCatalog, Number(button.dataset.compareCamo));
    });
    $("camoCatalogGrid").addEventListener("change", (event) => {
      const index = event.target.dataset.selectCamo;
      if (index === undefined) return;
      const entry = state.camoCatalog[index].entry;
      if (event.target.checked) state.camoSelection.add(entry);
      else state.camoSelection.delete(entry);
      if ($("camoOnlySelected").checked) renderCamoCatalog();
      else updateCamoControls();
    });
    $("btnRemoveMissingCamos").addEventListener("click", () => {
      for (const entry of unavailableTextures(state.camoCatalog, state.camoSelection, state.camoScale)) state.camoSelection.delete(entry);
      renderCamoCatalog();
    });
    $("btnSaveCamos").addEventListener("click", saveCamoCatalogSelection);
    $("btnBuildCatalogCamos").addEventListener("click", async () => {
      if (await saveCamoCatalogSelection()) {
        triggerAction("/api/actions/build", { target: "camos" }, "Building Selected Camouflages");
      }
    });
    const buildMap = (key) => {
      const pkg = (state.status?.maps || []).find((m) => m.key === key);
      return triggerAction("/api/actions/build",
        { target: `map:${key}`, mark: Boolean(pkg?.mark_badges) },
        `Building ${pkg?.name || key} Albedo`);
    };
    const installMap = (key) => {
      const pkg = (state.status?.maps || []).find((m) => m.key === key);
      return triggerAction("/api/actions/map-install", { map: key }, `Installing ${pkg?.name || key}`);
    };
    const removeMap = (key) => {
      const pkg = (state.status?.maps || []).find((m) => m.key === key);
      return triggerAction("/api/actions/map-remove", { map: key }, `Removing ${pkg?.name || key}`);
    };

    $("btnGoAddMap").addEventListener("click", () => {
      state.catalogView = "maps";
      document.querySelector('[data-tab="catalog"]').click();
    });

    $("mapCardsContainer").addEventListener("click", async (event) => {
      const browse = event.target.closest("[data-browse-map]");
      if (browse) {
        state.catalogView = "maps";
        state.activeMap = browse.dataset.browseMap;
        document.querySelector('[data-tab="catalog"]').click();
        return;
      }
      const buildBtn = event.target.closest("[data-build-map]");
      if (buildBtn) {
        buildMap(buildBtn.dataset.buildMap);
        return;
      }
      const installBtn = event.target.closest("[data-install-map]");
      if (installBtn) {
        installMap(installBtn.dataset.installMap);
        return;
      }
      const removeBtn = event.target.closest("[data-remove-map]");
      if (removeBtn) {
        removeMap(removeBtn.dataset.removeMap);
        return;
      }
      const delBtn = event.target.closest("[data-delete-map]");
      if (delBtn) {
        const key = delBtn.dataset.deleteMap;
        try {
          await apiFetch("/api/maps/remove", { method: "POST", body: JSON.stringify({ map: key }) });
          delete state.maps[key];
          if (state.activeMap === key) state.activeMap = "";
          await refreshStatus();
          if (!$("mapsCatalog").hidden) loadClientMapList();
          toast("Map removed from list", "ok");
        } catch (err) {
          toast(`Could not remove map: ${err.message}`, "err");
        }
      }
    });

    $("mapCardsContainer").addEventListener("change", async (event) => {
      const enabledToggle = event.target.closest(".chk-map-enabled");
      const badgesToggle = event.target.closest(".chk-map-badges");
      const toggle = enabledToggle || badgesToggle;
      if (!toggle) return;
      const isEnabled = Boolean(enabledToggle);
      const key = isEnabled ? toggle.dataset.mapEnabled : toggle.dataset.mapBadges;
      const pkg = (state.status?.maps || []).find((m) => m.key === key);
      const checked = toggle.checked;
      const field = isEnabled ? "enabled" : "mark_badges";
      if (pkg) {
        pkg[field] = checked;
        if (badgesToggle && pkg.built && pkg.marked != null) {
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
        toggle.checked = !checked;
        renderMapSummaries();
        toast(`Could not update map option: ${err.message}`, "err");
      }
    });

    $("mapCatalogSelect").addEventListener("change", (event) => loadMapCatalog(event.target.value));
    $("btnAddMap").addEventListener("click", async () => {
      const mapId = $("addMapSelect").value;
      if (!mapId) return;
      try {
        const data = await apiFetch("/api/maps/add", { method: "POST", body: JSON.stringify({ map_id: mapId }) });
        state.activeMap = data.map.key;
        await refreshStatus();
        await loadClientMapList();
        await loadMapCatalog(state.activeMap);
        toast(`Added ${data.map.name}`, "ok");
      } catch (err) {
        toast(`Could not add map: ${err.message}`, "err");
      }
    });
    $("mapSearch").addEventListener("input", () => { getMapState(state.activeMap).page = 1; renderActiveMapCatalog(); });
    $("mapBuiltOnly").addEventListener("change", () => { getMapState(state.activeMap).page = 1; renderActiveMapCatalog(); });
    $("mapSelectedOnly").addEventListener("change", () => { getMapState(state.activeMap).page = 1; renderActiveMapCatalog(); });
    $("mapLocalOnly").addEventListener("change", () => { getMapState(state.activeMap).page = 1; renderActiveMapCatalog(); });
    $("mapScale").addEventListener("change", (event) => {
      getMapState(state.activeMap).scale = Number(event.target.value);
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
    $("btnRemoveMissingMap").addEventListener("click", () => {
      const map = getMapState(state.activeMap);
      for (const entry of unavailableTextures(map.textures, map.chosen, map.scale)) map.chosen.delete(entry);
      renderActiveMapCatalog();
    });
    $("btnSaveMap").addEventListener("click", () => saveMapSelection(state.activeMap));
    $("btnBuildMap").addEventListener("click", async () => {
      if (await saveMapSelection(state.activeMap)) buildMap(state.activeMap);
    });
    $("btnInstallMap").addEventListener("click", () => installMap(state.activeMap));
    $("btnRemoveMap").addEventListener("click", () => removeMap(state.activeMap));

    $("catalogGrid").addEventListener("click", async (e) => {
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
      if (e.target.matches("input, select")) setSettingsDirty(true);
    };
    $("settingsForm").addEventListener("input", onSettingsEdit);
    $("settingsForm").addEventListener("change", onSettingsEdit);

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

    // Inspector Modal
    const inspectorDialog = $("inspectorModal");
    $("btnCloseInspector").addEventListener("click", () => inspectorDialog.close());
    inspectorDialog.addEventListener("click", (e) => {
      if (e.target === inspectorDialog) inspectorDialog.close();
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
      $("btnToggleDrawer").textContent = state.drawerCollapsed ? "Expand" : "Collapse";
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
    await Promise.all([refreshConfig(), refreshStatus(), restoreLastTab(), loadSetup()]);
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
  }

  function openSetupAssistant() {
    document.querySelector('[data-tab="settings"]').click();
    $("setupAssistant").scrollIntoView({ block: "start" });
  }

  async function restoreLastTab() {
    try {
      const { tab } = await apiFetch("/api/ui-state");
      const button = tab ? document.querySelector(`[data-tab="${CSS.escape(tab)}"]`) : null;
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
