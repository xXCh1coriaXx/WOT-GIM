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
        if (tab === "replays") loadReplayLab();
        if (tab === "performance") loadPerformance();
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

    bindPerformanceEvents();

    // Header & Core Actions
    $("btnDiscardConfig")?.addEventListener("click", discardUnsavedEdits);
    $("btnSaveConfig").addEventListener("click", async () => {
      if (state.savingAll) return;
      try {
        await flushUnsavedEdits();
      } catch (err) {
        toast(`Could not save configuration: ${err.message}`, "err");
      }
    });
    $("btnDashboardApplySync")?.addEventListener("click", () => $("btnApplySync").click());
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
      try {
        if (!(await flushUnsavedEdits())) return;
        if (state.jobRunning) {
          toast("Storage migration is in progress; wait for it to finish before rebuilding.", "warn");
          return;
        }
        triggerAction("/api/actions/build", { target: "all" }, "Rebuilding All");
      } catch (err) {
        toast(`Rebuild All failed: ${err.message}`, "err");
      }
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
        setReloading(true, "Loading the new code");
        const oldToken = await getSession();
        const result = await apiFetch("/api/restart", { method: "POST" });
        if (result.reloaded) {
          window.location.reload();
          return;
        }
        setReloading(true, "Restarting the app");
        await reloadWhenRestarted(oldToken);
      } catch (err) {
        setReloading(false);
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

    const deleteConfiguredTank = (key) => {
      if (!state.draft) return;
      const tank = (state.draft.tanks || []).find((t) => t.key === key);
      if (!tank) return;
      const label = tank.display_name || key;
      if (!window.confirm(`Remove "${label}" from configured 4K vehicles? Click Save Config to commit (or Discard to undo).`)) {
        return;
      }
      state.draft.tanks = state.draft.tanks.filter((t) => t.key !== key);
      delete state.vehicleTextures[key];
      if (state.activeVehicle === key) state.activeVehicle = "";
      renderMyTanks();
      if (state.catalog.length > 0) renderCatalogPage();
      loadActiveVehicleTextures(state.activeVehicle);
      updateApplySyncButton();
      toast(`Removed ${label} (click Save Config to commit)`, "ok");
    };

    const mutateDraftTank = (key, updater, { refreshTextures = false } = {}) => {
      if (!state.draft) return;
      const tank = (state.draft.tanks || []).find((t) => t.key === key);
      if (!tank) return;
      updater(tank);
      renderMyTanks();
      updateApplySyncButton();
      if (refreshTextures) {
        delete state.vehicleTextures[key];
        if ($("panel-vehicles")?.classList.contains("active") && state.vehicleView === "mine" && state.activeVehicle === key) {
          loadActiveVehicleTextures(key, { force: true });
        }
      }
    };

    $("btnGoAddVehicle").addEventListener("click", () => {
      state.vehicleView = "catalog";
      document.querySelector('[data-tab="vehicles"]').click();
    });
    $("btnOpenAddVehicles").addEventListener("click", () => switchVehicleView("catalog"));
    $("btnEmptyAddVehicle").addEventListener("click", () => switchVehicleView("catalog"));

    // My Tanks Grid Delegation (Dashboard)
    $("myTanksGrid").addEventListener("click", async (e) => {
      const card = e.target.closest("[data-tank-key]");
      if (!card || !state.draft) return;
      const key = card.dataset.tankKey;
      const tank = (state.draft.tanks || []).find((t) => t.key === key);
      if (!tank) return;

      if (e.target.closest("[data-manage-tank]")) {
        state.activeVehicle = key;
        state.vehicleView = "mine";
        document.querySelector('[data-tab="vehicles"]').click();
      } else if (e.target.closest(".btn-build-single")) {
        try {
          if (!(await flushUnsavedEdits())) return;
          if (state.jobRunning) {
            toast("Storage migration is in progress; wait for it to finish.", "warn");
            return;
          }
          const currentTank = (state.draft?.tanks || []).find((t) => t.key === key);
          if (currentTank) {
            triggerAction("/api/actions/build", { target: currentTank.key, mark: Boolean(currentTank.mark_badges) }, `Building ${currentTank.display_name || currentTank.key}`);
          }
        } catch (err) {
          toast(`Build failed: ${err.message}`, "err");
        }
      }
    });

    $("myTanksGrid").addEventListener("change", (e) => {
      const card = e.target.closest("[data-tank-key]");
      if (!card || !state.draft) return;
      const key = card.dataset.tankKey;
      if (e.target.classList.contains("chk-tank-enabled")) {
        mutateDraftTank(key, (t) => { t.enabled = e.target.checked; });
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
      if (!key || !state.draft) return;
      const amVal = $("vehAmScale")?.value || "";
      const anmVal = $("vehAnmScale")?.value || "";
      mutateDraftTank(key, (t) => {
        if (amVal) t.am_scale = Number(amVal);
        else delete t.am_scale;
        if (anmVal) t.anm_scale = Number(anmVal);
        else delete t.anm_scale;
      }, { refreshTextures: true });
    };
    $("vehAmScale").addEventListener("change", onVehicleScaleChange);
    $("vehAnmScale").addEventListener("change", onVehicleScaleChange);
    $("vehOptEnabled").addEventListener("change", (e) => {
      if (!state.activeVehicle) return;
      mutateDraftTank(state.activeVehicle, (t) => { t.enabled = e.target.checked; });
    });
    $("vehOptChassis").addEventListener("change", (e) => {
      if (!state.activeVehicle) return;
      mutateDraftTank(state.activeVehicle, (t) => { t.include_chassis = e.target.checked; }, { refreshTextures: true });
    });
    $("vehOptBadges").addEventListener("change", (e) => {
      if (!state.activeVehicle) return;
      mutateDraftTank(state.activeVehicle, (t) => { t.mark_badges = e.target.checked; });
    });
    $("vehSkinsToggles").addEventListener("change", (e) => {
      const skin = e.target.dataset.vehSkinChassis;
      if (!skin || !state.activeVehicle || !state.draft) return;
      mutateDraftTank(state.activeVehicle, (t) => {
        const next = new Set(t.include_skins_chassis || []);
        if (e.target.checked) next.add(skin);
        else next.delete(skin);
        t.include_skins_chassis = [...next].sort();
      }, { refreshTextures: true });
    });

    $("btnBuildVehicle").addEventListener("click", async () => {
      try {
        if (!(await flushUnsavedEdits())) return;
        if (state.jobRunning) {
          toast("Storage migration is in progress; wait for it to finish.", "warn");
          return;
        }
        const tank = (state.draft?.tanks || []).find((t) => t.key === state.activeVehicle);
        if (tank) triggerAction("/api/actions/build", { target: tank.key, mark: Boolean(tank.mark_badges) }, `Building ${tank.display_name || tank.key}`);
      } catch (err) {
        toast(`Build failed: ${err.message}`, "err");
      }
    });
    $("btnVehicleRefresh").addEventListener("click", () => {
      if (state.activeVehicle) loadActiveVehicleTextures(state.activeVehicle, { force: true });
    });
    $("btnDeleteVehicle").addEventListener("click", () => {
      if (state.activeVehicle) deleteConfiguredTank(state.activeVehicle);
    });
    ["vehTexSearch", "vehTexType", "vehTexBuiltOnly", "vehTexCachedOnly"].forEach((id) => {
      const fn = id === "vehTexSearch" ? W.debounce(() => W.renderActiveVehicleTextures(), 150) : () => W.renderActiveVehicleTextures();
      $(id).addEventListener(id === "vehTexSearch" ? "input" : "change", fn);
    });

    // Camos Card Delegation (Dashboard)
    $("camosCardContainer").addEventListener("click", async (e) => {
      if (e.target.closest("#btnInspectCamos")) {
        $("camoManager").hidden = !$("camoManager").hidden;
        if (!$("camoManager").hidden) { loadCamoCatalog(); $("camoManager").scrollIntoView({ block: "start" }); }
      } else if (e.target.closest("#btnBuildCamos")) {
        try {
          if (await flushUnsavedEdits()) {
            if (state.jobRunning) {
              toast("Storage migration is in progress; wait for it to finish.", "warn");
              return;
            }
            triggerAction("/api/actions/build", { target: "camos", mark: Boolean(state.draft?.camo_mark_badges) }, "Building Selected Camouflages");
          }
        } catch (err) {
          toast(`Build failed: ${err.message}`, "err");
        }
      }
    });

    $("camosCardContainer").addEventListener("change", (e) => {
      if (e.target.id === "chkCamosEnabled" && state.draft) {
        state.draft.include_camos = e.target.checked;
        renderMyTanks();
        renderSettingsAndGit();
        updateCamoControls();
      }
    });

    $("camoOptEnabled").addEventListener("change", (e) => {
      if (!state.draft) return;
      state.draft.include_camos = e.target.checked;
      renderMyTanks();
      renderSettingsAndGit();
      updateCamoControls();
    });
    $("camoOptBadges").addEventListener("change", (e) => {
      if (!state.draft) return;
      state.draft.camo_mark_badges = e.target.checked;
      renderMyTanks();
      updateCamoControls();
    });

    // Shadows, Visuals & Proxy
    const onShadowsEdit = (e) => {
      if (e.target.id === "chkApplyNative") return;
      if (e.target.matches("input, select") && state.draft) {
        applyShadowDeps(true);
        state.draft.shadows = collectShadowsConfig();
        renderCoreSummary();
        updateApplySyncButton();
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
      if (!state.draft) return;
      try {
        if (!(await flushUnsavedEdits())) return;
        if (state.jobRunning) {
          toast("Storage migration is in progress; wait for it to finish.", "warn");
          return;
        }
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
      if (!Number.isInteger(id) || id <= 0 || !state.draft || state.attachmentSaving) return;
      const selected = new Set(selectedAttachments());
      if (event.target.checked) selected.add(id); else selected.delete(id);
      state.draft.attachment_ids = [...selected].sort((a, b) => a - b);
      renderCurrentAttachmentSelections();
      updateApplySyncButton();
    };
    $("vehGarageAttachmentsList").addEventListener("change", updateAttachmentSelection);
    $("attachmentPackageItems").addEventListener("change", updateAttachmentSelection);
    $("vehGarageCamosList").addEventListener("change", (event) => {
      const entry = event.target.dataset.vehicleCamo;
      if (!entry || state.savedCamoSelection === null || state.camoSaving) return;
      if (event.target.checked) state.camoSelection.add(entry); else state.camoSelection.delete(entry);
      syncCamoDraftFromSelection();
      renderCamoCatalog();
      renderMyTanks();
    });
    $("camoScale").addEventListener("change", (event) => {
      if (state.camoSaving) return;
      state.camoScaleOverride = event.target.value ? Number(event.target.value) : null;
      state.camoScale = state.camoScaleOverride ?? defaultScales().camo_scale;
      syncCamoDraftFromSelection();
      renderCamoCatalog();
      const tank = (state.draft?.tanks || []).find((t) => t.key === state.activeVehicle);
      if (tank) renderVehicleHeader(tank);
    });
    $("camoCatalogGrid").addEventListener("change", (event) => {
      const entry = event.target.dataset.camoRemove;
      if (entry && !event.target.checked && !state.camoSaving) {
        state.camoSelection.delete(entry);
        syncCamoDraftFromSelection();
        renderCamoCatalog();
        renderMyTanks();
      }
    });
    $("btnRemoveMissingCamos").addEventListener("click", () => {
      if (state.camoSaving) return;
      for (const entry of unavailableTextures(state.camoCatalog, state.camoSelection, state.camoScale)) state.camoSelection.delete(entry);
      syncCamoDraftFromSelection();
      renderCamoCatalog();
      renderMyTanks();
    });
    $("btnCamoRescan").addEventListener("click", () => loadCamoCatalog(true));
    $("btnBuildCatalogCamos").addEventListener("click", async () => {
      try {
        if (await flushUnsavedEdits()) {
          if (state.jobRunning) {
            toast("Storage migration is in progress; wait for it to finish.", "warn");
            return;
          }
          triggerAction("/api/actions/build", { target: "camos" }, "Building Selected Camouflages");
        }
      } catch (err) {
        toast(`Build failed: ${err.message}`, "err");
      }
    });
    $("catalogGrid").addEventListener("click", (e) => {
      const manageBtn = e.target.closest("[data-manage-added-tank]");
      if (manageBtn) {
        state.activeVehicle = manageBtn.dataset.manageAddedTank;
        switchVehicleView("mine");
        return;
      }
      const btn = e.target.closest(".btn-add-catalog");
      if (!btn) return;
      addVehicleToConfig(btn.dataset.nation, btn.dataset.dir, btn.dataset.name, btn.dataset.tier);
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
        if (e.target.id === "cfgCustomFolders" && $("customFoldersGroup")) {
          $("customFoldersGroup").hidden = !e.target.checked;
        }
        syncSettingsFormToDraft();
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
      $("detectedGameDirs").hidden = true;
      syncSettingsFormToDraft();
    });

    $("btnBrowseStorageRoot")?.addEventListener("click", () => browseIntoInput("cfgStorageRoot", "Select Storage Root Folder", state.storage?.paths?.storage_root));
    $("btnOpenStorageRoot")?.addEventListener("click", () => openFolderPath($("cfgStorageRoot")?.value.trim() || state.storage?.paths?.storage_root || state.storage?.usage?.storage_root?.path));
    $("btnResetStoragePaths")?.addEventListener("click", () => {
      if ($("cfgStorageRoot")) $("cfgStorageRoot").value = "";
      if ($("cfgCustomFolders")) $("cfgCustomFolders").checked = false;
      if ($("customFoldersGroup")) $("customFoldersGroup").hidden = true;
      if ($("cfgCacheDir")) $("cfgCacheDir").value = "";
      if ($("cfgOutDir")) $("cfgOutDir").value = "";
      if ($("cfgOvCacheDir")) $("cfgOvCacheDir").value = "";
      syncSettingsFormToDraft();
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
      if (!state.draft) return;
      try {
        if (await flushUnsavedEdits()) {
          $("settingsSaveMsg").textContent = "Saved";
          setTimeout(() => ($("settingsSaveMsg").textContent = ""), 2500);
        }
      } catch (err) {
        toast(`Failed to save settings: ${err.message}`, "err");
      }
    });

    bindComparisonDialog();

    // Replay Lab
    const launchReplayWithToast = async (payload, message) => {
      try {
        await apiFetch("/api/replay-lab/launch", {
          method: "POST",
          body: JSON.stringify(payload),
        });
        toast(message, "ok");
      } catch (err) {
        toast(`Launch failed: ${err.message}`, "err");
      }
    };

    const collectScenePayload = () => {
      const existing = state.activeSceneId
        ? (state.replayLab?.scenes || []).find((s) => s.id === state.activeSceneId)
        : null;
      const num = (id, fallback = 0) => {
        const v = Number($(id)?.value);
        return Number.isFinite(v) ? v : fallback;
      };
      return {
        ...(existing ? { id: existing.id, map_name: existing.map_name || "", map_display_name: existing.map_display_name || "", vehicle: existing.vehicle || "" } : {}),
        name: ($("sceneName")?.value || "").trim() || "Untitled Scene",
        replay_path: ($("sceneReplayPath")?.value || "").trim(),
        time_sec: Math.max(0, num("sceneTimeSec", 0)),
        camera: {
          pos: [num("sceneCamX", 0), num("sceneCamY", 0), num("sceneCamZ", 0)],
          ypr: [num("sceneCamYaw", 0), num("sceneCamPitch", 0), num("sceneCamRoll", 0)],
          fov: num("sceneCamFov", 1.0472),
        },
        hud_visible: !$("sceneHideHud")?.checked,
        notes: ($("sceneNotes")?.value || "").trim(),
      };
    };

    const isSceneModified = (payload, saved) => {
      if (!saved) return true;
      if ((payload.name || "") !== ((saved.name || "").trim() || "Untitled Scene")) return true;
      if ((payload.replay_path || "") !== (saved.replay_path || "")) return true;
      if (Number(payload.time_sec ?? 0) !== Number(saved.time_sec ?? 0)) return true;
      if (Boolean(payload.hud_visible) !== (saved.hud_visible !== false)) return true;
      if ((payload.notes || "") !== (saved.notes || "")) return true;
      const pCam = payload.camera || {};
      const sCam = saved.camera || {};
      if (Number(pCam.fov ?? 1.0472) !== Number(sCam.fov ?? 1.0472)) return true;
      for (let i = 0; i < 3; i += 1) {
        if (Number(pCam.pos?.[i] ?? 0) !== Number(sCam.pos?.[i] ?? 0)) return true;
        if (Number(pCam.ypr?.[i] ?? 0) !== Number(sCam.ypr?.[i] ?? 0)) return true;
      }
      return false;
    };

    const browseReplayFile = async () => {
      const gameDir = (state.config?.game_dir || "").trim();
      return apiFetch("/api/replay-lab/browse-replay", {
        method: "POST",
        body: JSON.stringify({ initial_dir: gameDir ? `${gameDir}\\replays` : "" }),
      });
    };

    $("chkReplayCamEnabled")?.addEventListener("change", (e) => {
      if (!state.draft) return;
      state.draft.replay_cam_enabled = e.target.checked;
      updateApplySyncButton();
      renderReplayCamStatus();
    });

    $("btnRefreshReplayLab")?.addEventListener("click", () => loadReplayLab(true));

    $("btnNewReplayScene")?.addEventListener("click", () => {
      state.activeSceneId = "";
      state.replayNewSceneDraft = {
        id: "",
        name: "New Scene",
        replay_path: $("replayClientPicker")?.value || "",
        time_sec: 0,
        camera: { pos: [0, 50, 0], ypr: [0, 0, 0], fov: 1.0472 },
        hud_visible: true,
        notes: "",
      };
      renderReplayLab(true);
      $("sceneName")?.focus();
    });

    $("btnOpenReplayCapture")?.addEventListener("click", async () => {
      try {
        const res = await browseReplayFile();
        if (!res.cancelled && res.path) {
          await launchReplayWithToast(
            { mode: "capture", replay_path: res.path },
            "WoT launched for capture (F3 Free Cam · Ctrl+F8 Save Scene · Ctrl+F9 Screenshot)",
          );
        }
      } catch (err) {
        toast(`Browse failed: ${err.message}`, "err");
      }
    });

    $("btnOpenClientReplay")?.addEventListener("click", async () => {
      const replayPath = $("replayClientPicker")?.value;
      if (!replayPath) return;
      await launchReplayWithToast(
        { mode: "capture", replay_path: replayPath },
        "WoT launched for capture (F3 Free Cam · Ctrl+F8 Save Scene · Ctrl+F9 Screenshot)",
      );
    });

    $("replayScenesStrip")?.addEventListener("click", (e) => {
      const chip = e.target.closest("[data-select-scene]");
      if (!chip) return;
      state.activeSceneId = chip.dataset.selectScene;
      state.replayNewSceneDraft = null;
      renderReplayLab(true);
    });

    $("sceneTimeSec")?.addEventListener("input", (e) => {
      if ($("sceneTimeFormatted")) {
        $("sceneTimeFormatted").textContent = formatReplayTime(e.target.value);
      }
    });

    for (const id of ["sceneCamYaw", "sceneCamPitch", "sceneCamRoll", "sceneCamFov"]) {
      $(id)?.addEventListener("input", updateSceneAnglesDegrees);
    }

    $("btnSceneLevelRoll")?.addEventListener("click", () => {
      if ($("sceneCamRoll")) $("sceneCamRoll").value = "0";
      updateSceneAnglesDegrees();
    });

    $("btnSceneResetFov")?.addEventListener("click", () => {
      if ($("sceneCamFov")) $("sceneCamFov").value = "1.0472";
      updateSceneAnglesDegrees();
    });

    $("btnBrowseSceneReplay")?.addEventListener("click", async () => {
      try {
        const res = await browseReplayFile();
        if (!res.cancelled && res.path) {
          if ($("sceneReplayPath")) $("sceneReplayPath").value = res.path;
          const nameInput = $("sceneName");
          if (nameInput && (!nameInput.value.trim() || nameInput.value.trim() === "New Scene")) {
            const meta = res.metadata || {};
            if (meta.map_display_name || meta.vehicle) {
              nameInput.value = [meta.map_display_name || "Replay", meta.vehicle].filter(Boolean).join(" — ");
            }
          }
        }
      } catch (err) {
        toast(`Browse failed: ${err.message}`, "err");
      }
    });

    $("btnSaveScene")?.addEventListener("click", async () => {
      try {
        const body = collectScenePayload();
        const res = await apiFetch("/api/replay-lab/scenes", {
          method: "POST",
          body: JSON.stringify(body),
        });
        if (state.replayLab) state.replayLab.scenes = res.scenes || [];
        state.activeSceneId = res.scene?.id || "";
        state.replayNewSceneDraft = null;
        renderReplayLab(true);
        toast("Scene saved", "ok");
      } catch (err) {
        toast(`Save scene failed: ${err.message}`, "err");
      }
    });

    $("btnDeleteScene")?.addEventListener("click", async () => {
      if (!state.activeSceneId) {
        state.replayNewSceneDraft = null;
        renderReplayLab(true);
        return;
      }
      const scene = (state.replayLab?.scenes || []).find((s) => s.id === state.activeSceneId);
      if (!window.confirm(`Delete scene "${scene?.name || state.activeSceneId}"?`)) return;
      try {
        const res = await apiFetch("/api/replay-lab/scenes/delete", {
          method: "POST",
          body: JSON.stringify({ id: state.activeSceneId }),
        });
        const scenes = res.scenes || [];
        if (state.replayLab) state.replayLab.scenes = scenes;
        state.activeSceneId = scenes[0]?.id || "";
        renderReplayLab(true);
        toast("Scene deleted", "ok");
      } catch (err) {
        toast(`Delete scene failed: ${err.message}`, "err");
      }
    });

    $("btnLaunchScene")?.addEventListener("click", async () => {
      if (!state.activeSceneId) {
        toast("Save the scene before launching", "warn");
        return;
      }
      const activeScene = (state.replayLab?.scenes || []).find((s) => s.id === state.activeSceneId) || null;
      const payload = collectScenePayload();
      if (isSceneModified(payload, activeScene)) {
        try {
          const savedRes = await apiFetch("/api/replay-lab/scenes", {
            method: "POST",
            body: JSON.stringify(payload),
          });
          if (state.replayLab) state.replayLab.scenes = savedRes.scenes || [];
          state.activeSceneId = savedRes.scene?.id || state.activeSceneId;
          renderReplayLab(true);
        } catch (err) {
          toast(`Save scene failed: ${err.message}`, "err");
          return;
        }
      }
      await launchReplayWithToast(
        {
          mode: "scene",
          scene_id: state.activeSceneId,
          hide_hud: Boolean($("sceneHideHud")?.checked),
          auto_screenshot: Boolean($("chkLaunchAutoShot")?.checked),
          label: ($("txtLaunchLabel")?.value || "").trim(),
          auto_close: Boolean($("chkLaunchAutoClose")?.checked),
        },
        "Launched WoT Replay Scene",
      );
    });

    $("replayCapturesGrid")?.addEventListener("click", async (e) => {
      const captures = state.replayLab?.captures || [];
      const setABtn = e.target.closest("[data-capture-set-a]");
      if (setABtn) {
        state.abCaptureA = captures[Number(setABtn.dataset.captureSetA)] || null;
        renderReplayCaptures();
        return;
      }
      const setBBtn = e.target.closest("[data-capture-set-b]");
      if (setBBtn) {
        state.abCaptureB = captures[Number(setBBtn.dataset.captureSetB)] || null;
        renderReplayCaptures();
        return;
      }
      const delBtn = e.target.closest("[data-capture-delete]");
      if (delBtn) {
        const cap = captures[Number(delBtn.dataset.captureDelete)];
        if (!cap || !window.confirm(`Delete capture "${formatCaptureLabel(cap)}"?`)) return;
        try {
          await apiFetch("/api/replay-lab/captures/delete", {
            method: "POST",
            body: JSON.stringify({ scene_id: cap.scene_id, file: cap.filename }),
          });
          if (captureKey(state.abCaptureA) === captureKey(cap)) state.abCaptureA = null;
          if (captureKey(state.abCaptureB) === captureKey(cap)) state.abCaptureB = null;
          await loadReplayLab();
          toast("Capture deleted", "ok");
        } catch (err) {
          toast(`Delete capture failed: ${err.message}`, "err");
        }
      }
    });

    $("btnCompareCaptures")?.addEventListener("click", () => {
      if (!state.abCaptureA || !state.abCaptureB) return;
      openImagePairComparison({
        title: "Replay Lab — A vs B Comparison",
        leftUrl: captureImageUrl(state.abCaptureA),
        leftLabel: `A: ${formatCaptureLabel(state.abCaptureA)}`,
        rightUrl: captureImageUrl(state.abCaptureB),
        rightLabel: `B: ${formatCaptureLabel(state.abCaptureB)}`,
      });
    });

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
