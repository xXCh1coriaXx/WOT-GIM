import { $, escapeHtml, isLite, state } from "./state.js";
import { installHealthLine, isRealFailure, patchDayLine } from "./apply.js";
import { apiFetch } from "./api.js";
import { computeConfigDiff } from "./core.js";
import { renderApplyArea, renderGameStatus } from "./shell.js";
import { renderVehicleHeader, updateCamoControls } from "./vehicles.js";
import { renderReplayModes } from "./replays.js";
import { tabDotStates } from "./settings_model.js";
import { renderSettingsSectionDots, renderSetup, updateMaintenanceButtons } from "./settings.js";

let lastReportedDirty = false;
let dirtySyncSeq = 0;

  export function renderHeader() {
    if (!state.status) return;
    renderGameStatus();
    const patchLine = patchDayLine(state.status, isLite);
    $("patchDayBanner").textContent = patchLine;
    $("patchDayBanner").hidden = !patchLine;
    const healthLine = installHealthLine(state.status);
    $("installHealthText").textContent = healthLine;
    $("installHealthBanner").hidden = !healthLine;
    setJobRunning(Boolean(state.status.job_running ?? state.jobRunning));
  }

  export function hasUnsavedEdits() {
    return computeConfigDiff(state.savedConfig, state.draft).hasChanges;
  }

  function syncDirtyUiState(dirty) {
    const next = Boolean(dirty);
    if (next === lastReportedDirty) return;
    const seq = ++dirtySyncSeq;
    apiFetch("/api/ui-state", {
      method: "POST",
      body: JSON.stringify({ dirty: next }),
    }).then(() => {
      if (seq === dirtySyncSeq) lastReportedDirty = next;
    }).catch(() => {});
  }

  // Keeps the server and the Vehicles page buttons in step with the draft.
  function updateDraftState() {
    const enableBadges = $("btnEnableVehicleMipBadges");
    const disableBadges = $("btnDisableVehicleMipBadges");
    const tanks = state.draft?.tanks || [];
    enableBadges.hidden = disableBadges.hidden = tanks.length === 0;
    enableBadges.disabled = state.savingAll || tanks.every((tank) => tank.mark_badges);
    disableBadges.disabled = state.savingAll || tanks.every((tank) => !tank.mark_badges);
    syncDirtyUiState(computeConfigDiff(state.savedConfig, state.draft).hasChanges);
  }

  // A tab gets a dot only for edits made on that tab. Settings also gets one when setup needs something.
  function renderTabDots() {
    const diff = computeConfigDiff(state.savedConfig, state.draft);
    const dots = tabDotStates(diff, state.setup);
    for (const [name, id] of [["tanks", "tabDotTanks"], ["shadows", "tabDotShadows"], ["replays", "tabDotReplays"], ["settings", "tabDotSettings"]]) {
      if ($(id)) $(id).hidden = !dots[name];
    }
    const settingsDot = $("tabDotSettings");
    if (settingsDot) {
      const failure = Boolean(state.setupError || state.status?.client?.valid === false);
      const setupWarn = (state.setup?.items || []).some((i) => i.state === "action" || i.state === "warning");
      const kind = failure ? "error" : setupWarn ? "warning" : "edit";
      settingsDot.dataset.kind = kind;
      settingsDot.textContent = kind !== "edit" ? "!" : "";
    }
    renderSettingsSectionDots();
  }

  // Everything that depends on the draft or the job state: the apply area, the tab dots and the Vehicles buttons.
  export function updateApplyArea() {
    updateDraftState();
    renderApplyArea();
    renderTabDots();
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
      if (state.activeBuild.target === target || state.activeBuild.stage === target) {
        return { status: "running", percent: state.activeBuild.percent ?? null, target };
      }
    }
    return null;
  }

  export function targetBadgeState(target) {
    const job = activeJobForTarget(target);
    if (!job) return null;
    if (job.status === "queued") return { text: "Queued", cls: "pill-amber" };
    return { text: buildingLabel(job.percent), cls: "pill-blue" };
  }

  export function canQueueTarget(target) {
    if (!state.jobRunning) return true;
    if (activeJobForTarget(target)) return false;
    if (!state.jobs.length) return false;
    return state.jobs.some((j) => j.target && (j.status === "running" || j.status === "queued"));
  }

  // The queue is part of the log: it shows only while the log is open, so the footer stays one thin line.
  export function renderActivityQueue() {
    const el = $("activityQueue");
    if (!el) return;
    const jobs = state.jobs || [];
    const runningCount = jobs.filter((j) => j.status === "running").length;
    const queuedCount = jobs.filter((j) => j.status === "queued").length;
    if (state.jobRunning && (runningCount + queuedCount > 1)) {
      $("activityStatusText").textContent = `${runningCount} running · ${queuedCount} queued`;
    }
    if (state.drawerCollapsed || !jobs.length || (!state.jobRunning && jobs.length <= 1)) {
      el.hidden = true;
      el.innerHTML = "";
      return;
    }
    el.hidden = false;
    const percent = (j) => Math.min(100, Math.max(0, Number(j.percent ?? 0)));
    const statusNames = { queued: "Queued", done: "Done", error: "Failed", cancelled: "Canceled" };
    const statusText = (j) => j.status === "running" ? `${percent(j)}%` : (statusNames[j.status] || j.status);
    const tooltip = (j) => [j.label, j.detail].filter(Boolean).join(" — ");
    // Percentages change much more often than queue membership.
    const signature = JSON.stringify(jobs.map((j) => [j.id, j.label, j.status, j.status === "running" ? null : [j.detail, j.percent]]));
    if (el.childElementCount === jobs.length && el._queue === signature) {
      jobs.forEach((j, i) => {
        if (j.status !== "running") return;
        const row = el.children[i];
        if (!row) return;
        const pct = percent(j);
        const fill = row.querySelector(".queue-fill");
        if (fill) fill.style.width = pct + "%";
        row.title = tooltip(j);
        const status = row.querySelector(".queue-status");
        if (status) status.textContent = statusText(j);
        const hidden = row.querySelector(".visually-hidden");
        if (hidden) hidden.textContent = j.detail || "";
      });
      return;
    }
    el._queue = signature;
    el.innerHTML = jobs.map((j) => {
      const pct = percent(j);
      return `
        <div class="queue-row" title="${escapeHtml(tooltip(j))}">
          <span class="queue-dot ${escapeHtml(j.status)}" aria-hidden="true"></span>
          <span class="queue-name">${escapeHtml(j.label)}</span>
          <span class="queue-status">${escapeHtml(statusText(j))}</span>
          <span class="visually-hidden">${escapeHtml(j.detail || "")}</span>
          <div class="queue-bar"><div class="queue-fill ${escapeHtml(j.status)}" style="width: ${pct}%"></div></div>
        </div>`;
    }).join("");
  }

  export function updateBuildingBadges() {
    const coreStatus = $("coreStatus");
    const activeCore = targetBadgeState("core");
    if (activeCore) {
      coreStatus.textContent = activeCore.text;
      coreStatus.className = `pill-badge ${activeCore.cls}`;
    }
    const targets = new Set((state.jobs || [])
      .filter((job) => job.status === "running" || job.status === "queued")
      .map((job) => job.target).filter(Boolean));
    if (state.jobRunning && state.activeBuild?.target) targets.add(state.activeBuild.target);
    if (state.jobRunning && state.activeBuild?.stage) targets.add(state.activeBuild.stage);
    for (const target of targets) {
      const badge = document.querySelector(`[data-tank-badge="${CSS.escape(target)}"]`);
      const activeTank = badge && targetBadgeState(target);
      if (badge && activeTank) {
        $("myTanksGrid")._cards = null;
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

  let jobTimer = null;
  let observedStart = 0;

  export function setJobRunning(running) {
    const changed = state.jobRunning !== running;
    state.jobRunning = running;
    if (changed && running) {
      observedStart = performance.now();
      state.jobElapsedMs = 0;
      jobTimer = setInterval(() => {
        state.jobElapsedMs = performance.now() - observedStart;
        if (!document.hidden) renderApplyArea();
      }, 1000);
    } else if (!running && jobTimer !== null) {
      clearInterval(jobTimer);
      jobTimer = null;
      state.jobElapsedMs = performance.now() - observedStart;
    }
    if (!running) state.activeBuild = null;
    $("btnRebuildAll").disabled = running;
    $("btnVerifyAll").disabled = running;
    $("btnInstallHealthCheck").disabled = running;
    $("btnCacheCheck").disabled = running;
    $("btnRestartGui").disabled = running || state.restarting;
    if (state.setup) renderSetup();
    $("btnRebuildCore").disabled = !canQueueTarget("core");
    $("btnRestoreStock").disabled = running;
    if (typeof renderReplayModes === "function") renderReplayModes();
    updateCamoControls();
    if (state.activeVehicle) {
      const tank = (state.config?.tanks || []).find((t) => t.key === state.activeVehicle);
      if (tank) renderVehicleHeader(tank);
    }
    updateBuildingBadges();
    renderActivityQueue();
    if (running) state.lastOutcome = null;
    if (changed) renderTabDots();
    renderApplyArea();
    updateMaintenanceButtons();
    $("sseDot").className = running ? "status-dot running" : "status-dot connected";
    if (!running) {
      $("activityStatusText").textContent = isRealFailure(state.lastOutcome) ? state.lastOutcome.message || "That didn't work" : "Ready";
    }
  }

  // =========================================================================
  function formatConflictValue(val) {
    if (val === undefined) return "Default";
    if (val === null) return "Default";
    if (typeof val === "string") return val || '""';
    return JSON.stringify(val);
  }

  export function openConfigConflictDialog(conflicts) {
    const dialog = $("configConflictDialog");
    const list = $("conflictDialogList");
    if (!dialog || !list) return Promise.resolve("keep");

    const rows = (conflicts || []).map((c) => `
      <tr>
        <td><strong>${escapeHtml(c.label || c.path || "Setting")}</strong><div><code class="muted">${escapeHtml(c.path || "")}</code></div></td>
        <td class="conflict-val-yours">${escapeHtml(formatConflictValue(c.yours))}</td>
        <td class="conflict-val-disk">${escapeHtml(formatConflictValue(c.disk))}</td>
      </tr>
    `).join("");

    list.innerHTML = `
      <table class="conflict-table">
        <thead>
          <tr><th>Setting</th><th>Your edit</th><th>Saved</th></tr>
        </thead>
        <tbody>${rows || '<tr><td colspan="3" class="muted">The settings were changed somewhere else.</td></tr>'}</tbody>
      </table>
    `;

    return new Promise((resolve) => {
      let settled = false;
      const opener = document.activeElement;
      const finish = (choice) => {
        if (settled) return;
        settled = true;
        cleanup();
        if (dialog.open) dialog.close();
        const visible = opener?.isConnected && !opener.disabled
          && (typeof opener.getClientRects === "function" ? opener.getClientRects().length > 0 : true);
        if (visible) opener.focus?.();
        else $(`tab-${state.page}`)?.focus?.();
        resolve(choice);
      };
      const onReload = () => finish("reload");
      const onKeep = () => finish("keep");
      const onOverwrite = () => finish("overwrite");
      const onCancel = (ev) => {
        ev.preventDefault();
        finish("keep");
      };
      function cleanup() {
        $("btnConflictReload")?.removeEventListener("click", onReload);
        $("btnConflictKeep")?.removeEventListener("click", onKeep);
        $("btnConflictClose")?.removeEventListener("click", onKeep);
        $("btnConflictOverwrite")?.removeEventListener("click", onOverwrite);
        dialog.removeEventListener("cancel", onCancel);
      }
      $("btnConflictReload")?.addEventListener("click", onReload);
      $("btnConflictKeep")?.addEventListener("click", onKeep);
      $("btnConflictClose")?.addEventListener("click", onKeep);
      $("btnConflictOverwrite")?.addEventListener("click", onOverwrite);
      dialog.addEventListener("cancel", onCancel);
      dialog.showModal();
      $("btnConflictKeep")?.focus?.();
    });
  }
