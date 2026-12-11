  function renderSettingsAndGit() {
    const cfg = state.draft || state.config;
    if (cfg) {
      $("cfgGameDir").value = cfg.game_dir || "";
      $("cfgProfile").value = cfg.profile || "enthusiast";
      $("cfgGpuId").value = cfg.gpu_id ?? 0;
      $("cfgECoresOnly").checked = cfg.e_cores_only !== false;
      $("cfgUseNpu").checked = cfg.use_npu !== false;
      $("cfgComputeMode").value = cfg.compute_mode || "gpu+npu";
      $("cfgIncludeCamos").checked = cfg.include_camos !== false;

      const defs = defaultScalesFor(cfg);
      if ($("cfgDefTankAm")) $("cfgDefTankAm").value = String(defs.tank_am_scale);
      if ($("cfgDefTankAnm")) $("cfgDefTankAnm").value = String(defs.tank_anm_scale);
      if ($("cfgDefCamoScale")) $("cfgDefCamoScale").value = String(defs.camo_scale);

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
        startupSel.value = ["tanks", "vehicles", "shadows", "replays"].includes(ui.startup_tab) ? ui.startup_tab : "tanks";
      }
      if ($("cfgMinimizeToTray")) $("cfgMinimizeToTray").checked = Boolean(ui.minimize_to_tray);
      if ($("cfgRememberWindow")) $("cfgRememberWindow").checked = ui.remember_window !== false;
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

    renderDiagnostics();
  }

  function renderDiagnostics() {
    const compute = state.diagnostics?.compute;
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

    const git = state.diagnostics?.git || {};
    $("gitInfoGrid").innerHTML = `
      <dl class="git-grid" style="display:contents">
        <dt>Branch</dt><dd>${escapeHtml(git.branch || "—")}</dd>
        <dt>Tag</dt><dd>${escapeHtml(git.tag || "—")}</dd>
        <dt>Commit</dt><dd>${escapeHtml(git.commit || "—")}</dd>
        <dt>Working Tree</dt><dd>${git.dirty == null ? "—" : (git.dirty ? "Dirty" : "Clean")}</dd>
      </dl>
    `;
  }

  async function loadDiagnostics() {
    try {
      state.diagnostics = await apiFetch("/api/diagnostics");
      renderDiagnostics();
    } catch (err) {
      $("computeStatusBadges").textContent = `Could not check hardware: ${err.message}`;
    }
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
    const p = state.savedConfig?.paths || state.storage?.config_paths || {};
    return {
      storage_root: String(p.storage_root || "").trim(),
      custom_folders: Boolean(p.custom_folders),
      cache_dir: String(p.cache_dir || "").trim(),
      out_dir: String(p.out_dir || "").trim(),
      ov_cache_dir: String(p.ov_cache_dir || "").trim(),
    };
  }

  function storagePathsChanged() {
    return storagePathsDiffers(savedStoragePaths(), collectStoragePaths());
  }

  function syncSettingsFormToDraft() {
    if (!state.draft) return;
    const prevDefs = defaultScalesFor(state.draft);
    state.draft.game_dir = $("cfgGameDir").value.trim();
    state.draft.profile = $("cfgProfile").value;
    const gpuVal = parseInt($("cfgGpuId").value, 10);
    state.draft.gpu_id = Number.isFinite(gpuVal) ? Math.max(0, gpuVal) : 0;
    state.draft.e_cores_only = $("cfgECoresOnly").checked;
    state.draft.use_npu = $("cfgUseNpu").checked;
    state.draft.compute_mode = $("cfgComputeMode").value;
    state.draft.include_camos = $("cfgIncludeCamos").checked;
    state.draft.defaults = {
      tank_am_scale: Number($("cfgDefTankAm")?.value) || 4,
      tank_anm_scale: Number($("cfgDefTankAnm")?.value) || 2,
      camo_scale: Number($("cfgDefCamoScale")?.value) || 4,
    };
    state.draft.ui = {
      ...(state.draft.ui || {}),
      startup_tab: $("cfgStartupTab")?.value || "tanks",
      minimize_to_tray: Boolean($("cfgMinimizeToTray")?.checked),
      remember_window: $("cfgRememberWindow") ? $("cfgRememberWindow").checked : true,
    };
    if (storagePathsChanged() || state.draft.paths) {
      state.draft.paths = collectStoragePaths();
    }
    if (state.camoScaleOverride == null) {
      state.camoScale = state.draft.defaults.camo_scale;
    }
    if (prevDefs.tank_am_scale !== state.draft.defaults.tank_am_scale
        || prevDefs.tank_anm_scale !== state.draft.defaults.tank_anm_scale) {
      for (const t of state.draft.tanks || []) {
        if (t.am_scale == null || t.anm_scale == null) {
          delete state.vehicleTextures[t.key];
        }
      }
    }
    updateStorageMigrationBanner();
    renderMyTanks();
    applyShadowDeps(false);
    updateCamoControls();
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
    hint.textContent = `Target: ${targetDesc}. When checked, existing cached textures, built .wotmod packages, and OpenVINO caches will be moved when you save or apply.`;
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

    if (!state.draft?.paths && st.config_paths) {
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
      if ($("panel-settings")?.classList.contains("active")) loadStorage();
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
        syncSettingsFormToDraft();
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
    if (!(await confirmDialog({
      title: "Remove old package files?",
      text: `${totalFiles} WOT G.I.M package file(s) in ${groups.length} older game version folder(s) will be deleted. Other mods are not touched.`,
      action: "Remove", danger: true,
    }))) return;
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
    if (!(await confirmDialog({
      title: "Delete unused cache files?",
      text: `${unusedCount} cached texture file(s) (${formatBytes(unusedBytes)}) will be deleted from disk. Caches your tanks, camouflages and attachments use are kept.`,
      action: "Delete", danger: true,
    }))) return;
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
