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

  function updateSaveConfigButton() {
    const btn = $("btnSaveConfig");
    const discardBtn = $("btnDiscardConfig");
    const diff = computeConfigDiff(state.savedConfig, state.draft);
    const unsaved = diff.items;
    syncDirtyUiState(diff.hasChanges);
    if (discardBtn) {
      discardBtn.hidden = unsaved.length === 0;
      discardBtn.disabled = state.savingAll;
    }
    if (!btn) return;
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
    const diff = computeConfigDiff(state.savedConfig, state.draft);
    for (const item of diff.items) {
      summary.push(`Save ${item}`);
    }
    return {
      count: summary.length,
      summary,
      nativeBlocked: plan?.native_blocked_reason || "",
    };
  }

  function renderSyncPlanAndTabDots() {
    const plan = state.status?.sync_plan;
    const diff = computeConfigDiff(state.savedConfig, state.draft);
    const unsaved = diff.items.map((item) => `Save ${item}`);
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

    const tanksPending = Boolean(
      plan && ((plan.tanks_build || []).length || (plan.tanks_sync || []).length || (plan.tanks_remove || []).length)
    );
    if ($("tabDotVehicles")) $("tabDotVehicles").hidden = !(diff.dirtyTabs.vehicles || tanksPending);

    if ($("tabDotShadows")) $("tabDotShadows").hidden = !(diff.dirtyTabs.shadows || Boolean(plan?.native_apply));

    if ($("tabDotReplays")) $("tabDotReplays").hidden = !(diff.dirtyTabs.replays || Boolean(plan?.replay_studio_action));

    const setupPending = Boolean(
      state.setup?.items?.some((i) => i.state === "action" && !i.blocked && i.action !== "set-game-dir")
    );
    if ($("tabDotSettings")) $("tabDotSettings").hidden = !(diff.dirtyTabs.settings || setupPending);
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
      const problem = (
        state.status.sync_plan?.attachments_error
        || state.status.sync_plan?.camos_error
        || state.status.sync_plan?.replay_studio_error
      );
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
