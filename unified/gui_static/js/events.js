import { $, PAGE_SIZE, debounce, isLite, state, toast } from "./state.js";
import { apiFetch, getSession } from "./api.js";
import {
  clearPendingLog, defaultScales, flushBeforeReload, flushUnsavedEdits, loadCamoCatalog, setReloading,
  syncCamoDraftFromSelection, triggerAction,
} from "./core.js";
import { TANK_EDITS, tankInfo } from "./tanks.js";
import { hasUnsavedEdits, renderActivityQueue, updateApplyArea } from "./draft.js";
import { bindCloseFlow } from "./close.js";
import { bindShell, confirmDialog, setDrawerOpen, showPage } from "./shell.js";
import { copyText } from "./context_menu.js";
import { bindGarageFilters, isGarageSelecting, renderGarageTiles, renderMyTanks, runGarageBulkAction, setGarageSelectMode, toggleFavoriteVehicle, toggleGarageSelection } from "./dashboard.js";
import {
  addPickedTanks, addVehicleToConfig, pickTank, getVehicleState, loadActiveVehicleTextures, loadCatalog, openVehicleSizeLabels,
  invalidateVehicleTextures, renderActiveVehicleTextures, renderCamoCatalog, renderCatalogPage, renderCurrentAttachmentSelections,
  renderVehicleHeader, selectedAttachments, sortedConfigTanks, switchActiveTank, switchVehicleView,
  unavailableTextures, updateCamoControls,
} from "./vehicles.js";
import {
  applyPreset, applyShadowDeps, collectShadowsConfig, versionBlocksNative, enableReflectionParts, renderShadowFeatureChips, renderTierBadges, resetShadowOption,
} from "./shadows.js";
import { bindReplayEvents } from "./replays.js";
import { bindInspectorEvents } from "./inspector.js";
import { bindSettings, renderSettingsAndGit } from "./settings.js";
import { openTextureComparison } from "../comparison.js";

  export function bindEvents() {
    bindGarageFilters();
    bindShell();
    document.addEventListener("error", (event) => {
      // A missing flag, class, map or tank picture just leaves that spot empty.
      if (event.target.matches?.(".tank-art, .slot-art, .tank-class-icon, .filter-art, .tank-flag, .replay-map-bg, #vehCompareThumb, .insp-thumb")) {
        event.target.hidden = true;
        return;
      }
      if (!event.target.matches?.(".vehicle-preview-image, .catalog-preview-image")) return;
      // One retry: the app may just be busy or restarting.
      const image = event.target;
      if (!image.dataset.retried) {
        image.dataset.retried = "1";
        setTimeout(() => {
          if (!image.isConnected) return;
          image.src = image.src;
        }, 5000);
        return;
      }
      const previewBtn = event.target.closest("button.camo-card-preview");
      if (previewBtn) {
        previewBtn.disabled = true;
        previewBtn.title = "Preview unavailable";
      }
      const fallback = document.createElement("span");
      fallback.className = "muted";
      fallback.textContent = "Preview unavailable";
      event.target.replaceWith(fallback);
    }, true);
    // Image loads don't bubble either. The slot's loading ring stops here.
    document.addEventListener("load", (event) => {
      if (event.target.matches?.(".catalog-preview-image, .attachment-thumb")) event.target.parentElement.classList.add("is-loaded");
    }, true);

    bindInspectorEvents();

    // Tools menu and core actions
    $("btnRebuildCore").addEventListener("click", () => triggerAction("/api/actions/build", { target: "core" }, "Rebuilding Core"));
    $("btnRebuildAll").addEventListener("click", async () => {
      try {
        if (!(await flushUnsavedEdits())) return;
        if (state.jobRunning) {
          toast("Your files are being moved. Wait for that to finish first.", "warn");
          return;
        }
        triggerAction("/api/actions/build", { target: "all" }, "Rebuilding All");
      } catch (err) {
        toast(`Couldn't rebuild everything: ${err.message}`, "err");
      }
    });
    $("btnVerifyAll").addEventListener("click", () => triggerAction("/api/actions/verify", {}, "Verifying"));
    $("btnInstallHealthCheck").addEventListener("click", () => triggerAction("/api/actions/verify", {}, "Verifying"));
    $("btnCacheCheck").addEventListener("click", async () => {
      const ok = await confirmDialog({
        title: "Check the texture cache?",
        text: "Reads every upscaled texture. Damaged or unfinished ones are moved to cache_quarantine, not deleted, and the next Apply remakes them.",
        action: "Check",
      });
      if (ok) triggerAction("/api/actions/cache-check", {}, "Checking the texture cache");
    });
    // The new server issues a new session token; reload once it answers with one.
    // beforeunload is off while reloading, so a dirty draft must never reach reload().
    function reloadPage() {
      if (hasUnsavedEdits()) throw new Error("you changed something while it was reloading; save it and try again");
      window.location.reload();
    }

    async function reloadWhenRestarted(oldToken) {
      const deadline = Date.now() + 90000;
      while (Date.now() < deadline) {
        await new Promise((resolve) => setTimeout(resolve, 750));
        try {
          const res = await fetch("/api/session", { cache: "no-store" });
          if (res.ok && (await res.json()).token !== oldToken) {
            reloadPage();
            return;
          }
        } catch (err) {
          if (hasUnsavedEdits()) throw err;
          // Old server gone, new one not listening yet.
        }
      }
      throw new Error("the app did not come back; start it again yourself");
    }

    $("btnRestartGui").addEventListener("click", async () => {
      if (state.jobRunning) {
        toast("Wait for the running job to finish, or cancel it, before reloading.", "warn");
        return;
      }
      state.restarting = true;
      $("btnRestartGui").disabled = true;
      try {
        if (!(await flushBeforeReload())) throw new Error("your changes couldn't be saved");
        if (state.jobRunning) throw new Error("your files are still being moved");
        setReloading(true, "Loading the new code");
        const oldToken = await getSession();
        const result = await apiFetch("/api/restart", { method: "POST" });
        if (result.reloaded) {
          reloadPage();
          return;
        }
        setReloading(true, "Restarting the app");
        await reloadWhenRestarted(oldToken);
      } catch (err) {
        setReloading(false);
        state.restarting = false;
        $("btnRestartGui").disabled = state.jobRunning;
        toast(`Couldn't reload the app: ${err.message}`, "err");
      }
    });
    bindCloseFlow();

    const deleteConfiguredTank = (key) => {
      if (!state.draft) return;
      const tank = (state.draft.tanks || []).find((t) => t.key === key);
      if (!tank) return;
      const label = tankInfo(tank, state.vehicleFacts).name;
      confirmDialog({
        title: `Remove ${label}?`,
        text: "It leaves your Garage when you apply. Discard your changes to bring it back.",
        action: "Remove tank", danger: true,
      }).then((ok) => {
        if (ok) removeConfiguredTank(key, label);
      });
    };

    const removeConfiguredTank = (key, label) => {
      if (!state.draft) return;
      state.draft.tanks = state.draft.tanks.filter((t) => t.key !== key);
      delete state.vehicleTextures[key];
      if (state.activeVehicle === key) state.activeVehicle = "";
      renderMyTanks();
      if (state.catalog.length > 0) renderCatalogPage();
      loadActiveVehicleTextures(state.activeVehicle);
      updateApplyArea();
      toast(`Removed ${label}. Apply to game to finish.`, "ok");
    };

    const mutateDraftTank = (key, updater, { refreshTextures = false } = {}) => {
      if (!state.draft) return;
      const tank = (state.draft.tanks || []).find((t) => t.key === key);
      if (!tank) return;
      updater(tank);
      renderMyTanks();
      updateApplyArea();
      if (refreshTextures) {
        invalidateVehicleTextures(key);
        if ($("panel-vehicles")?.classList.contains("active") && state.vehicleView === "mine" && state.activeVehicle === key) {
          loadActiveVehicleTextures(key, { force: true });
        }
      }
    };

    const buildVehicle = async (key) => {
      if (!key) return;
      try {
        if (!(await flushUnsavedEdits())) return;
        if (state.jobRunning) {
          toast("Wait for the running job to finish first.", "warn");
          return;
        }
        const tank = state.savedConfig?.tanks?.find((entry) => entry.key === key);
        if (!tank) {
          toast("Save this tank before rebuilding it.", "warn");
          return;
        }
        await triggerAction("/api/actions/build", { target: key, mark: Boolean(tank.mark_badges) }, `Rebuilding ${tankInfo(tank, state.vehicleFacts).name}`);
      } catch (err) {
        toast(`Couldn't build: ${err.message}`, "err");
      }
    };

    $("btnGoAddVehicle").addEventListener("click", () => {
      state.catalogReturnTo = "tanks";
      state.vehicleView = "catalog";
      showPage("vehicles");
    });
    $("btnOpenAddVehicles").addEventListener("click", () => {
      state.catalogReturnTo = "mine";
      switchVehicleView("catalog");
    });
    $("btnEmptyAddVehicle").addEventListener("click", () => {
      state.catalogReturnTo = "tanks";
      switchVehicleView("catalog");
    });

    $("myTanksGrid").addEventListener("change", ({ target }) => {
      if (target.dataset.upscale) mutateDraftTank(target.dataset.upscale, t => TANK_EDITS.enabled(t, target.checked));
    });
    $("qualityChoices").addEventListener("click", (event) => {
      const choice = event.target.closest("[data-scale]");
      if (!choice) return;
      const dialog = $("qualityDialog");
      dialog.close();
      mutateDraftTank(dialog.dataset.key, t => TANK_EDITS.quality(t, choice.dataset.scale), { refreshTextures: true });
    });
    $("myTanksGrid").addEventListener("click", (e) => {
      const favBtn = e.target.closest("[data-favorite]");
      if (favBtn) {
        toggleFavoriteVehicle(favBtn.dataset.favorite);
        return;
      }
      const gear = e.target.closest("[data-quality]");
      if (gear) {
        const tank = state.draft?.tanks?.find(t => t.key === gear.dataset.quality);
        if (!tank) return;
        const dialog = $("qualityDialog");
        dialog.dataset.key = tank.key;
        $("qualityTitle").textContent = tankInfo(tank, state.vehicleFacts).name;
        $("qualityChoices").innerHTML = ["", "2", "4"].map(scale =>
          `<button class="btn" data-scale="${scale}" aria-pressed="${scale === String(tank.am_scale ?? "")}">${scale ? "Custom " + scale : "Default " + defaultScales().tank_am_scale}×</button>`
        ).join("");
        dialog.showModal();
        $("qualityChoices").querySelector('[aria-pressed="true"]')?.focus();
        return;
      }
      if (e.target.closest("[data-add-slot]")) return $("btnGoAddVehicle").click();
      const card = e.target.closest("[data-tank-key]");
      if (!card || !state.draft) return;
      if (isGarageSelecting()) {
        toggleGarageSelection(card.dataset.tankKey);
        return;
      }
      state.catalogReturnTo = "tanks";
      state.activeVehicle = card.dataset.tankKey;
      state.vehicleView = "mine";
      showPage("vehicles", { focusBack: true });
    });
    $("garageBadgeReminder").addEventListener("click", async (e) => {
      const btn = e.target.closest("[data-open-size-labels]");
      if (!btn || !state.draft) return;
      const target = btn.dataset.sizeLabelsTarget;
      if (target === "camos") {
        showPage("camos");
        await loadCamoCatalog();
        $("camoOptBadges")?.scrollIntoView?.({ block: "nearest" });
        $("camoOptBadges")?.focus?.();
        return;
      }
      state.activeVehicle = btn.dataset.openSizeLabels;
      state.vehicleView = "mine";
      showPage("vehicles");
      await loadActiveVehicleTextures(state.activeVehicle);
      openVehicleSizeLabels(target);
    });

    // Tank page
    $("vehSwitcher").addEventListener("change", (e) => switchActiveTank(e.target.value));
    $("vehicleRail").addEventListener("click", (e) => {
      const button = e.target.closest("[data-vehicle-key]");
      if (button) switchActiveTank(button.dataset.vehicleKey);
    });
    const stepTank = (delta) => {
      const keys = sortedConfigTanks().map(({ t }) => t.key);
      if (keys.length < 2) return;
      switchActiveTank(keys[(keys.indexOf(state.activeVehicle) + delta + keys.length) % keys.length]);
    };
    $("btnPrevTank").addEventListener("click", () => stepTank(-1));
    $("btnNextTank").addEventListener("click", () => stepTank(1));
    $("btnVehCompare").addEventListener("click", () => {
      const vehState = getVehicleState(state.activeVehicle);
      openTextureComparison(vehState.textures, Number($("btnVehCompare").dataset.index) || 0);
    });

    $("vehCategoryBar").addEventListener("click", (e) => {
      const pill = e.target.closest("[data-veh-cat]");
      if (!pill || !state.activeVehicle) return;
      getVehicleState(state.activeVehicle).category = pill.dataset.vehCat;
      renderActiveVehicleTextures();
    });
    $("vehCategoryBar").addEventListener("keydown", (e) => {
      const bar = $("vehCategoryBar");
      const pills = [...bar.querySelectorAll('[role="tab"][data-veh-cat]')];
      const idx = pills.indexOf(document.activeElement);
      if (idx < 0 || !state.activeVehicle) return;
      const target = {
        ArrowRight: (idx + 1) % pills.length,
        ArrowLeft: (idx + pills.length - 1) % pills.length,
        Home: 0,
        End: pills.length - 1,
      }[e.key];
      if (target === undefined) return;
      e.preventDefault();
      const cat = pills[target].dataset.vehCat;
      getVehicleState(state.activeVehicle).category = cat;
      renderActiveVehicleTextures();
      bar.querySelectorAll('[role="tab"][data-veh-cat]')[target]?.focus();
    });

    // Default means no value of its own: the draft loses am_scale instead of getting a number.
    const onVehicleScaleChange = () => {
      const key = state.activeVehicle;
      if (!key || !state.draft) return;
      const amVal = document.querySelector('input[name="vehQuality"]:checked')?.value || "";
      const anmVal = $("vehAnmScale")?.value || "";
      mutateDraftTank(key, (t) => {
        TANK_EDITS.quality(t, amVal);
        TANK_EDITS.surface(t, anmVal);
      }, { refreshTextures: true });
    };
    $("vehQuality").addEventListener("change", onVehicleScaleChange);
    $("vehAnmScale").addEventListener("change", onVehicleScaleChange);
    $("vehFavoriteBtn")?.addEventListener("click", () => {
      const tank = (state.draft?.tanks || state.config?.tanks)?.find((t) => t.key === state.activeVehicle);
      if (tank) toggleFavoriteVehicle(tank.vehicle_dir);
    });
    $("vehOptEnabled").addEventListener("change", (e) => {
      if (!state.activeVehicle) return;
      mutateDraftTank(state.activeVehicle, (t) => TANK_EDITS.enabled(t, e.target.checked));
    });
    $("vehOptChassis").addEventListener("change", (e) => {
      if (!state.activeVehicle) return;
      mutateDraftTank(state.activeVehicle, (t) => TANK_EDITS.chassis(t, e.target.checked), { refreshTextures: true });
    });
    $("vehOptBadges").addEventListener("change", (e) => {
      if (!state.activeVehicle) return;
      mutateDraftTank(state.activeVehicle, (t) => TANK_EDITS.labels(t, e.target.checked));
    });
    const setAllVehicleMipBadges = (enabled) => {
      if (state.savingAll) return;
      const changed = (state.draft?.tanks || []).filter((tank) => Boolean(tank.mark_badges) !== enabled);
      if (!changed.length) return;
      const activeBtn = enabled ? $("btnEnableVehicleMipBadges") : $("btnDisableVehicleMipBadges");
      if (document.activeElement === activeBtn) {
        ($("vehOptBadges") || $("vehAdvanced")?.querySelector?.("summary"))?.focus?.();
      }
      for (const tank of changed) tank.mark_badges = enabled;
      renderMyTanks();
      updateApplyArea();
      const vehicleLabel = changed.length === 1 ? "tank" : "tanks";
      toast(`Size labels ${enabled ? "on" : "off"} for ${changed.length} ${vehicleLabel}. Apply to game to update the game.`, "ok");
    };
    $("btnEnableVehicleMipBadges").addEventListener("click", () => setAllVehicleMipBadges(true));
    $("btnDisableVehicleMipBadges").addEventListener("click", () => setAllVehicleMipBadges(false));
    $("vehSkinsToggles").addEventListener("change", (e) => {
      const skin = e.target.dataset.vehSkinChassis;
      if (!skin || !state.activeVehicle || !state.draft) return;
      mutateDraftTank(state.activeVehicle, (t) => TANK_EDITS.skinChassis(t, skin, e.target.checked), { refreshTextures: true });
    });

    $("btnBuildVehicle").addEventListener("click", () => buildVehicle(state.activeVehicle));
    $("btnVehicleRefresh").addEventListener("click", () => {
      if (state.activeVehicle) loadActiveVehicleTextures(state.activeVehicle, { force: true });
    });
    $("btnDeleteVehicle").addEventListener("click", () => {
      if (state.activeVehicle) deleteConfiguredTank(state.activeVehicle);
    });
    document.addEventListener("gim:remove-tank", (e) => {
      const key = e.detail?.key;
      if (key) deleteConfiguredTank(key);
    });
    document.addEventListener("gim:rebuild-tank", (e) => {
      const key = e.detail?.key;
      if (key) buildVehicle(key);
    });
    document.addEventListener("gim:remove-tanks-bulk", async (e) => {
      const keys = Array.isArray(e.detail?.keys) ? e.detail.keys : [];
      if (!keys.length || !state.draft) return;
      const ok = await confirmDialog({
        title: `Remove ${keys.length} ${keys.length === 1 ? "tank" : "tanks"}?`,
        text: "They leave your Garage when you apply. Discard your changes to bring them back.",
        action: `Remove ${keys.length} ${keys.length === 1 ? "tank" : "tanks"}`,
        danger: true,
      });
      if (!ok) return;
      const drop = new Set(keys);
      state.draft.tanks = (state.draft.tanks || []).filter((t) => !drop.has(t.key));
      if (drop.has(state.activeVehicle)) state.activeVehicle = state.draft.tanks[0]?.key || "";
      setGarageSelectMode(false);
      renderMyTanks({ force: true });
      updateApplyArea();
      toast(`Removed ${keys.length} ${keys.length === 1 ? "tank" : "tanks"} from draft.`, "ok");
    });
    ["vehTexSearch", "vehTexType", "vehTexBuiltOnly", "vehTexCachedOnly"].forEach((id) => {
      const fn = id === "vehTexSearch" ? debounce(() => renderActiveVehicleTextures(), 150) : () => renderActiveVehicleTextures();
      $(id).addEventListener(id === "vehTexSearch" ? "input" : "change", fn);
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
      if (e.target.matches("input, select") && state.draft) {
        if (e.target.id === "shSSR" && e.target.checked) enableReflectionParts();
        applyShadowDeps(true);
        state.draft.shadows = collectShadowsConfig();
        renderShadowFeatureChips();
        renderGarageTiles(state.draft);
        updateApplyArea();
      }
    };
    $("panel-shadows").addEventListener("change", onShadowsEdit);
    $("panel-shadows").addEventListener("click", (event) => {
      const btn = event.target.closest?.("[data-reset-option]");
      if (!btn || !state.draft) return;
      const target = resetShadowOption(btn.dataset.resetOption);
      if (target) onShadowsEdit({ target });
    });
    $("shDiagnosticLogs").addEventListener("change", (event) => {
      if (!state.developerMode || !state.draft) return;
      state.draft.shadows = { ...state.draft.shadows, diagnostic_logs: event.target.checked };
      updateApplyArea();
    });
    for (const id of ["shTaaSharpness", "shTrackBlurStrength"]) {
      $(id)?.addEventListener("input", (e) => { $(`${id}Value`).textContent = e.target.value; });
    }
    renderTierBadges();
    for (const [id, preset] of [["btnPresetDefault", "default"], ["btnPresetMods", "mods"], ["btnPresetStable", "stable"]]) {
      $(id).addEventListener("click", async () => {
        if (!state.draft) return;
        const blocked = preset === "stable" && versionBlocksNative();
        if (blocked) toast("This game version doesn't support Game program options yet, so only mod packages are turned on.", "warn");
        if (preset === "stable" && !blocked && !(await confirmDialog({
          title: "Turn on everything stable?",
          text: "This includes Game program options. They go beyond what Wargaming allows for mods and are used at your own risk. Nothing in the game changes until you Apply.",
          action: "Turn on",
        }))) return;
        applyPreset(preset);
        onShadowsEdit({ target: $("shExePatch") });
      });
    }
    $("btnRestoreStock").addEventListener("click", async () => {
      const ok = await confirmDialog({
        title: "Remove everything from the game?",
        text: `This removes all WOT G.I.M packages and puts the original game files back. Your settings${isLite ? "" : " and finished upscales"} stay on this PC.`,
        action: "Remove everything", danger: true,
      });
      if (ok) triggerAction("/api/actions/stock", {}, "Removing everything");
    });

    // Add tank: the whole list is loaded once; every filter only re-renders it.
    const showFirstResults = () => {
      state.catalogPage = 1;
      renderCatalogPage();
    };
    $("catalogSearch").addEventListener("input", debounce(showFirstResults, 120));
    $("catalogGarageOnly").addEventListener("change", (e) => {
      state.catalogGarageOnly = e.target.checked;
      showFirstResults();
    });
    $("addTankFilters").addEventListener("click", (e) => {
      const button = e.target.closest("[data-filter]");
      if (!button) return;
      const set = state.catalogFilters[button.dataset.filter];
      const value = button.dataset.filter === "tiers" ? Number(button.dataset.value) : button.dataset.value;
      if (set.has(value)) set.delete(value); else set.add(value);
      showFirstResults();
    });
    $("btnCatalogClear").addEventListener("click", () => {
      Object.values(state.catalogFilters).forEach((set) => set.clear());
      showFirstResults();
    });
    $("btnCatalogRescan").addEventListener("click", () => loadCatalog(true));
    $("catalogPager")?.addEventListener("click", (e) => {
      const btn = e.target.closest("[data-catalog-page]");
      if (!btn || btn.disabled) return;
      const next = Number(btn.dataset.catalogPage);
      if (!Number.isFinite(next) || next < 1 || next === state.catalogPage) return;
      state.catalogPage = next;
      renderCatalogPage();
      $("vehiclesCatalog")?.scrollIntoView?.({ block: "start", behavior: "instant" });
    });
    $("catalogAddedGrid")?.addEventListener("click", (e) => {
      const openBtn = e.target.closest("[data-open-added-tank]");
      if (!openBtn) return;
      state.activeVehicle = openBtn.dataset.openAddedTank;
      switchVehicleView("mine");
    });
    const updateAttachmentSelection = (event) => {
      const id = Number(event.target.dataset.attachmentId);
      if (!Number.isInteger(id) || id <= 0 || !state.draft) return;
      const selected = new Set(selectedAttachments());
      if (event.target.checked) selected.add(id); else selected.delete(id);
      state.draft.attachment_ids = [...selected].sort((a, b) => a - b);
      renderCurrentAttachmentSelections();
      updateApplyArea();
    };
    $("vehGarageAttachmentsList").addEventListener("change", updateAttachmentSelection);
    $("attachmentPackageItems").addEventListener("change", updateAttachmentSelection);
    for (const id of ["vehGarageAttachmentsList", "attachmentPackageItems"]) {
      // Image errors don't bubble, so listen in the capture phase. An attachment without a game picture shows none.
      $(id).addEventListener("error", (event) => {
        if (event.target.classList?.contains("attachment-thumb")) event.target.hidden = true;
      }, true);
    }
    $("vehGarageCamosList").addEventListener("change", (event) => {
      const entry = event.target.dataset.vehicleCamo;
      if (!entry || state.savedCamoSelection === null) return;
      if (event.target.checked) state.camoSelection.add(entry); else state.camoSelection.delete(entry);
      syncCamoDraftFromSelection();
      renderCamoCatalog();
      renderMyTanks();
    });
    $("camoScale").addEventListener("change", (event) => {
      state.camoScaleOverride = event.target.value ? Number(event.target.value) : null;
      state.camoScale = state.camoScaleOverride ?? defaultScales().camo_scale;
      syncCamoDraftFromSelection();
      renderCamoCatalog();
      const tank = (state.draft?.tanks || []).find((t) => t.key === state.activeVehicle);
      if (tank) renderVehicleHeader(tank);
    });
    $("camoCatalogGrid").addEventListener("change", (event) => {
      const entry = event.target.dataset.camoRemove;
      if (entry && !event.target.checked) {
        state.camoSelection.delete(entry);
        syncCamoDraftFromSelection();
        renderCamoCatalog();
        renderMyTanks();
      }
    });
    $("btnRemoveMissingCamos").addEventListener("click", () => {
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
            toast("Your files are being moved. Wait for that to finish first.", "warn");
            return;
          }
          triggerAction("/api/actions/build", { target: "camos" }, "Building Selected Camouflages");
        }
      } catch (err) {
        toast(`Couldn't build: ${err.message}`, "err");
      }
    });
    $("catalogGrid").addEventListener("change", (e) => {
      const box = e.target.closest?.(".tank-pick");
      if (!box) return;
      box.closest(".tank-card-add")?.classList.toggle("is-picked", box.checked);
      pickTank(box.dataset, box.checked);
    });
    $("btnCatalogSelectAll")?.addEventListener("click", () => {
      const boxes = [...($("catalogGrid")?.querySelectorAll(".tank-pick") || [])];
      if (!boxes.length) return;
      const anyUnchecked = boxes.some((box) => !box.checked);
      for (const box of boxes) {
        if (box.checked === anyUnchecked) continue;
        box.checked = anyUnchecked;
        box.closest(".tank-card-add")?.classList.toggle("is-picked", anyUnchecked);
        pickTank(box.dataset, anyUnchecked);
      }
    });
    $("btnCatalogAddPicked").addEventListener("click", async (e) => {
      const button = e.currentTarget;
      button.disabled = true;
      try {
        await addPickedTanks();
      } finally {
        button.disabled = false;
      }
    });
    $("btnCatalogUnpick").addEventListener("click", () => {
      state.catalogPicked.clear();
      renderCatalogPage();
      $("catalogSearch").focus?.({ preventScroll: true });
    });
    $("catalogGrid").addEventListener("click", async (e) => {
      const openBtn = e.target.closest("[data-open-added-tank]");
      if (openBtn) {
        state.activeVehicle = openBtn.dataset.openAddedTank;
        switchVehicleView("mine");
        return;
      }
      const btn = e.target.closest(".btn-add-catalog");
      if (!btn) {
        if (e.target.closest("button, input, a")) return;
        const card = e.target.closest(".tank-card-add:not(.is-added)");
        const box = card?.querySelector(".tank-pick");
        if (box) {
          box.checked = !box.checked;
          card.classList.toggle("is-picked", box.checked);
          pickTank(box.dataset, box.checked);
        }
        return;
      }
      btn.disabled = true;
      try {
        await addVehicleToConfig(btn.dataset.nation, btn.dataset.dir, btn.dataset.name, btn.dataset.tier);
      } finally {
        btn.disabled = false;
      }
      if (state.vehicleView === "catalog" && state.page === "vehicles") {
        $("catalogAddedGrid")?.querySelector(`[data-open-added-tank="${state.activeVehicle}"]`)?.focus();
      }
    });

    bindSettings();

    bindReplayEvents();

    // Activity footer
    $("btnCopyLog")?.addEventListener("click", () => {
      copyText($("logTail")?.textContent || "", "Copied activity log");
    });
    $("btnClearLog").addEventListener("click", () => {
      clearPendingLog();
      $("logTail").innerHTML = "";
      if (!state.jobRunning) {
        state.jobs = [];
        renderActivityQueue();
      }
    });
    $("btnToggleDrawer").addEventListener("click", () => setDrawerOpen(state.drawerCollapsed));

    // Garage Select mode & Bulk menu (keyboard + click accessible)
    $("btnGarageSelect")?.addEventListener("click", () => setGarageSelectMode(!isGarageSelecting()));
    const bulkBtn = $("btnGarageBulk");
    const bulkMenu = $("garageBulkMenu");
    if (bulkBtn && bulkMenu) {
      const bulkItems = () => [...bulkMenu.querySelectorAll("[role=menuitem]:not(:disabled):not([hidden])")];
      const closeBulk = ({ refocus = false } = {}) => {
        bulkMenu.hidden = true;
        bulkBtn.setAttribute("aria-expanded", "false");
        if (refocus) bulkBtn.focus();
      };
      const openBulk = () => {
        bulkMenu.hidden = false;
        bulkBtn.setAttribute("aria-expanded", "true");
        bulkItems()[0]?.focus();
      };
      bulkBtn.addEventListener("click", () => (bulkMenu.hidden ? openBulk() : closeBulk()));
      bulkBtn.addEventListener("keydown", (e) => {
        if (e.key === "ArrowDown" || e.key === "ArrowUp") {
          e.preventDefault();
          if (bulkMenu.hidden) openBulk();
        }
      });
      bulkMenu.addEventListener("keydown", (e) => {
        const list = bulkItems();
        const idx = list.indexOf(document.activeElement);
        if (e.key === "Escape") { e.preventDefault(); closeBulk({ refocus: true }); }
        else if (e.key === "ArrowDown") { e.preventDefault(); list[(idx + 1) % list.length]?.focus(); }
        else if (e.key === "ArrowUp") { e.preventDefault(); list[(idx + list.length - 1) % list.length]?.focus(); }
        else if (e.key === "Home") { e.preventDefault(); list[0]?.focus(); }
        else if (e.key === "End") { e.preventDefault(); list.at(-1)?.focus(); }
        else if (e.key === "Tab") closeBulk();
      });
      bulkMenu.addEventListener("click", (e) => {
        const item = e.target.closest("[data-bulk-action]");
        if (!item) return;
        closeBulk();
        runGarageBulkAction(item.dataset.bulkAction);
      });
      document.addEventListener("click", (e) => {
        if (!bulkMenu.hidden && !e.target.closest("#garageBulkWrap")) closeBulk();
      });
    }

    // Graphics quick filter (live .nav-count match badges + single active tab sync)
    const graphicsSearch = $("graphicsSearch");
    const graphicsSearchClear = $("btnGraphicsSearchClear");
    if (graphicsSearch) {
      const optionsRoot = graphicsSearch.closest(".graphics-options");
      let emptyEl = $("graphicsSearchEmpty");
      if (!emptyEl && optionsRoot) {
        emptyEl = document.createElement("p");
        emptyEl.id = "graphicsSearchEmpty";
        emptyEl.className = "card muted graphics-search-empty";
        emptyEl.setAttribute("role", "status");
        emptyEl.hidden = true;
        optionsRoot.appendChild(emptyEl);
      }
      const applyGraphicsFilter = () => {
        const q = graphicsSearch.value.trim().toLowerCase();
        const navTabs = [...document.querySelectorAll('#graphicsNav button[role="tab"]')];
        const panels = navTabs.map((t) => $(t.getAttribute("aria-controls"))).filter(Boolean);
        if (graphicsSearchClear) graphicsSearchClear.hidden = !q;
        if (!q) {
          document.querySelectorAll("#panel-shadows .option.is-filtered-out, #panel-shadows .option-group.is-filtered-out")
            .forEach((el) => el.classList.remove("is-filtered-out"));
          navTabs.forEach((tab) => {
            tab.classList.remove("is-search-empty", "has-search-hits");
          });
          const activeTab = navTabs.find((t) => t.getAttribute("aria-selected") === "true") || navTabs[0];
          const activeId = activeTab?.getAttribute("aria-controls");
          panels.forEach((p) => { p.hidden = p.id !== activeId; });
          renderShadowFeatureChips();
          if (emptyEl) emptyEl.hidden = true;
          return;
        }
        let totalHits = 0;
        let firstHitTab = null;
        const hitsByTab = new Map();
        navTabs.forEach((tab) => {
          const panel = $(tab.getAttribute("aria-controls"));
          if (!panel) return;
          let panelHits = 0;
          let panelTotal = 0;
          const groups = panel.classList.contains("option-group")
            ? [panel]
            : [...panel.querySelectorAll(".option-group")];
          groups.forEach((group) => {
            let groupHits = 0;
            group.querySelectorAll(".option[data-option]").forEach((opt) => {
              panelTotal++;
              const hay = `${opt.dataset.option || ""} ${opt.textContent || ""}`.toLowerCase();
              const match = hay.includes(q);
              opt.classList.toggle("is-filtered-out", !match);
              if (match) groupHits++;
            });
            group.classList.toggle("is-filtered-out", groupHits === 0);
            panelHits += groupHits;
          });
          hitsByTab.set(tab, panelHits);
          tab.classList.toggle("is-search-empty", panelHits === 0);
          tab.classList.toggle("has-search-hits", panelHits > 0);
          const badge = tab.querySelector(".nav-count");
          if (badge && panelTotal > 0) {
            badge.hidden = false;
            badge.textContent = String(panelHits);
          }
          if (panelHits > 0 && !firstHitTab) firstHitTab = tab;
          totalHits += panelHits;
        });
        const currentTab = navTabs.find((t) => t.getAttribute("aria-selected") === "true") || navTabs[0];
        const targetTab = (hitsByTab.get(currentTab) || 0) > 0 ? currentTab : firstHitTab;
        if (targetTab) {
          navTabs.forEach((t) => {
            const on = t === targetTab;
            t.setAttribute("aria-selected", String(on));
            t.tabIndex = on ? 0 : -1;
          });
          const targetId = targetTab.getAttribute("aria-controls");
          panels.forEach((p) => { p.hidden = p.id !== targetId; });
        } else {
          panels.forEach((p) => { p.hidden = true; });
        }
        if (emptyEl) {
          emptyEl.hidden = totalHits > 0;
          if (totalHits === 0) emptyEl.textContent = `No graphics options match “${graphicsSearch.value.trim()}”.`;
        }
      };
      graphicsSearch.addEventListener("input", applyGraphicsFilter);
      graphicsSearch.addEventListener("keydown", (e) => {
        if (e.key === "Escape" && graphicsSearch.value) {
          e.preventDefault();
          graphicsSearch.value = "";
          applyGraphicsFilter();
        }
      });
      graphicsSearchClear?.addEventListener("click", () => {
        graphicsSearch.value = "";
        applyGraphicsFilter();
        graphicsSearch.focus();
      });
      $("graphicsNav")?.addEventListener("click", (e) => {
        const tab = e.target.closest?.('button[role="tab"]');
        if (!tab || !graphicsSearch.value.trim() || !emptyEl) return;
        const empty = tab.classList.contains("is-search-empty");
        emptyEl.hidden = !empty;
        if (empty) {
          const name = tab.childNodes[0]?.textContent?.trim() || "this section";
          emptyEl.textContent = `No options in ${name} match “${graphicsSearch.value.trim()}”.`;
        }
      });
      $("panel-shadows")?.addEventListener("change", () => {
        if (graphicsSearch.value.trim()) applyGraphicsFilter();
      });
    }

    // Global keyboard shortcuts (ignored while typing in form controls or when a modal is open)
    document.addEventListener("keydown", (event) => {
      if (document.querySelector("dialog[open]")) return;
      const target = event.target;
      const typing = target instanceof Element && Boolean(
        target.closest("input:not([type='checkbox']):not([type='radio']), textarea, select, [contenteditable]")
      );
      const focusActiveSearch = () => {
        const searchIds = {
          tanks: "garageSearch",
          shadows: "graphicsSearch",
          replays: "replaySearchInput",
          development: "devTaskSearch",
          vehicles: state.vehicleView === "catalog" ? "catalogSearch" : "vehTexSearch",
        };
        const input = $(searchIds[state.page]);
        if (input && !input.hidden && !input.closest("[hidden]")) {
          input.focus();
          input.select?.();
          return true;
        }
        return false;
      };
      if ((event.ctrlKey || event.metaKey) && !event.altKey && event.key.toLowerCase() === "k") {
        event.preventDefault();
        focusActiveSearch();
        return;
      }
      if ((event.ctrlKey || event.metaKey) && !event.altKey && event.key.toLowerCase() === "l") {
        event.preventDefault();
        setDrawerOpen(state.drawerCollapsed);
        return;
      }
      if (typing) return;
      if (event.key === "Escape" && state.page === "tanks" && isGarageSelecting()
          && $("contextMenu")?.hidden !== false && $("garageBulkMenu")?.hidden !== false && $("toolsMenu")?.hidden !== false) {
        event.preventDefault();
        setGarageSelectMode(false);
        return;
      }
      if (event.key === "/" && !event.ctrlKey && !event.metaKey && !event.altKey) {
        if (focusActiveSearch()) event.preventDefault();
        return;
      }
      if (event.altKey && !event.ctrlKey && !event.metaKey && ["1", "2", "3", "4", "5"].includes(event.key)) {
        const tabs = ["tanks", "shadows", "replays", "settings", "development"];
        const targetPage = tabs[Number(event.key) - 1];
        if (targetPage === "development" && !state.developerMode) return;
        event.preventDefault();
        showPage(targetPage);
      }
    });
  }
