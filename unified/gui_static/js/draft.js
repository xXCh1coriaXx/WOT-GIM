  function renderHeader() {
    if (!state.status) return;
    renderGameStatus();
    setJobRunning(Boolean(state.status.job_running ?? state.jobRunning));
  }

  function hasUnsavedEdits() {
    return computeConfigDiff(state.savedConfig, state.draft).hasChanges;
  }

  function isTankDirty(key) {
    const diff = computeConfigDiff(state.savedConfig, state.draft);
    return Boolean(diff.payload.tanks_patch[key] || diff.payload.tanks_add.some((t) => t.key === key));
  }

  function syncDirtyUiState(dirty) {
    const next = Boolean(dirty);
    if (next === lastReportedDirty) return;
    lastReportedDirty = next;
    apiFetch("/api/ui-state", {
      method: "POST",
      body: JSON.stringify({ dirty: next }),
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

  function renderTabDots() {
    const plan = state.status?.sync_plan;
    const diff = computeConfigDiff(state.savedConfig, state.draft);

    const tanksPending = Boolean(
      plan && ((plan.tanks_build || []).length || (plan.tanks_sync || []).length || (plan.tanks_remove || []).length)
    );
    if ($("tabDotTanks")) $("tabDotTanks").hidden = !(diff.dirtyTabs.vehicles || tanksPending);

    if ($("tabDotShadows")) $("tabDotShadows").hidden = !(diff.dirtyTabs.shadows || Boolean(plan?.native_apply));

    if ($("tabDotReplays")) $("tabDotReplays").hidden = !(diff.dirtyTabs.replays || Boolean(plan?.replay_studio_action));

    const setupPending = Boolean(
      state.setup?.items?.some((i) => i.state === "action" && !i.blocked && i.action !== "set-game-dir")
    );
    if ($("tabDotSettings")) $("tabDotSettings").hidden = !(diff.dirtyTabs.settings || setupPending);
  }

  // Everything that depends on the draft or the job state: the apply area, the tab dots and the Vehicles buttons.
  function updateApplyArea() {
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

  // The queue is part of the log: it shows only while the log is open, so the footer stays one thin line.
  function renderActivityQueue() {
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
  }

  function updateBuildingBadges() {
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
    const changed = state.jobRunning !== running;
    state.jobRunning = running;
    if (!running) state.activeBuild = null;
    $("btnRebuildAll").disabled = running;
    $("btnVerifyAll").disabled = running;
    $("btnRestartGui").disabled = running || state.restarting;
    if (state.setup) renderSetup();
    $("btnRebuildCore").disabled = !canQueueTarget("core");
    $("btnRestoreStock").disabled = running;
    updateCamoControls();
    if (state.activeVehicle) {
      const tank = (state.config?.tanks || []).find((t) => t.key === state.activeVehicle);
      if (tank) renderVehicleHeader(tank);
    }
    if ($("btnBuildCamos")) {
      $("btnBuildCamos").disabled = !canQueueTarget("camos") || !(state.status?.camos?.selected_count);
    }
    document.querySelectorAll("[data-tank-key]").forEach((card) => {
      const btn = card.querySelector(".btn-build-single");
      if (btn) btn.disabled = !canQueueTarget(card.dataset.tankKey);
    });
    updateBuildingBadges();
    renderActivityQueue();
    if (running) state.lastOutcome = null;
    if (changed) renderTabDots();
    renderApplyArea();
    updateMaintenanceButtons();
    $("sseDot").className = running ? "status-dot running" : "status-dot connected";
    if (!running) {
      $("activityStatusText").textContent = "Ready";
    }
  }

  function vehiclePreview(vehicle) {
    return `<div class="vehicle-preview"><img class="vehicle-preview-image" alt="" loading="lazy" decoding="async" src="/api/vehicle-icon?vehicle=${encodeURIComponent(vehicle)}"></div>`;
  }

  // =========================================================================
  function formatConflictValue(val) {
    if (val === undefined) return "Default (unset)";
    if (val === null) return "None / Default";
    if (typeof val === "string") return val || '""';
    return JSON.stringify(val);
  }

  function openConfigConflictDialog(conflicts) {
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
          <tr><th>Setting</th><th>Your Draft</th><th>On Disk</th></tr>
        </thead>
        <tbody>${rows || '<tr><td colspan="3" class="muted">Configuration changed externally.</td></tr>'}</tbody>
      </table>
    `;

    return new Promise((resolve) => {
      let settled = false;
      const finish = (choice) => {
        if (settled) return;
        settled = true;
        cleanup();
        if (dialog.open) dialog.close();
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
    });
  }
