import { state, toast } from "/static/js/state.js";
import { apiFetch } from "/static/js/api.js";
import { commitSavedConfig, connectSSE, renderAll, setReloading } from "/static/js/core.js";
import { hasUnsavedEdits } from "/static/js/draft.js";
import { PAGE_TAB, replaceHistoryState, setDrawerOpen, showPage, startGamePolling } from "/static/js/shell.js";
import { renderSetup, restoreSettingsSection } from "/static/js/settings.js";
import { bindEvents } from "/static/js/events.js";
import { bindComparisonDialog } from "/static/comparison.js";

(() => {
  "use strict";

  function applyStartupTab() {
    if (state.userSwitchedTab) return false;
    const tab = state.config?.ui?.startup_tab;
    if (!tab || !Object.hasOwn(PAGE_TAB, tab)) return false;
    if (state.page !== tab) showPage(tab, { restoring: true, skipApplyRender: true });
    return true;
  }

  function restoreLastTab(uiState) {
    if (state.userSwitchedTab) return;
    const tab = uiState?.tab;
    // Older versions saved "catalog" for what is now a Garage sub-page.
    const page = tab === "catalog" ? "vehicles" : tab;
    if (page && Object.hasOwn(PAGE_TAB, page) && page !== state.page) {
      showPage(page, { restoring: true, skipApplyRender: true });
    }
  }

  async function fetchBootstrap(reloaded) {
    try {
      const data = await apiFetch(`/api/bootstrap${reloaded ? "?rescan=1" : ""}`);
      const missingUi = data.ui_state === undefined ? apiFetch("/api/ui-state").catch(() => ({})) : Promise.resolve(data.ui_state);
      const missingGame = data.game_running === undefined
        ? apiFetch("/api/game-running").then((r) => Boolean(r?.running)).catch(() => null)
        : Promise.resolve(Boolean(data.game_running));
      const missingGarage = data.garage !== undefined
        ? Promise.resolve(data.garage)
        : data.garage_summary?.available === false
          ? Promise.resolve({ available: false })
          : apiFetch("/api/garage").catch(() => null);
      const [uiState, gameRunning, garage] = await Promise.all([missingUi, missingGame, missingGarage]);
      return {
        config: data.config,
        revision: data.revision,
        availableModels: data.available_models || null,
        graphicsSchema: data.graphics_schema || null,
        status: data.status,
        uiState,
        gameRunning,
        garage,
      };
    } catch {
      // Fallback when /api/bootstrap is unavailable.
      const [cfgRes, statusRes, uiState, garage, gameRes] = await Promise.all([
        apiFetch("/api/config").catch((err) => { toast(err.message || "Couldn't load your settings.", "err"); return null; }),
        apiFetch(`/api/status?diagnostics=0${reloaded ? "&rescan=1" : ""}`).catch((err) => { toast(err.message || "Couldn't read the game's status.", "err"); return null; }),
        apiFetch("/api/ui-state").catch(() => ({})),
        apiFetch("/api/garage").catch(() => null),
        apiFetch("/api/game-running").catch(() => null),
      ]);
      return {
        config: cfgRes?.config || null,
        revision: cfgRes?.revision ?? null,
        availableModels: cfgRes?.available_models || null,
        status: statusRes,
        uiState,
        gameRunning: gameRes ? Boolean(gameRes.running) : null,
        garage,
      };
    }
  }

  async function init() {
    const bootStart = Date.now();
    const startupDetail = document.getElementById("startupDetail");
    const startupOverlay = document.getElementById("startupOverlay");
    const setBootDetail = (text) => { if (startupDetail) startupDetail.textContent = text; };

    window.addEventListener("beforeunload", (e) => {
      if (!state.restarting && hasUnsavedEdits()) {
        e.preventDefault();
        e.returnValue = "";
      }
    });
    window.addEventListener("pagehide", () => {
      if (state.eventSource) {
        state.eventSource.close();
        state.eventSource = null;
      }
    });
    bindComparisonDialog();
    bindEvents();
    setDrawerOpen(false);
    startGamePolling({ initialPoll: false });

    const reloaded = document.documentElement.classList.contains("reloading");
    setBootDetail(reloaded ? "Refreshing your mods…" : "Loading your garage…");
    const bootPromise = fetchBootstrap(reloaded);
    const factsPromise = apiFetch("/api/vehicle-facts").catch(() => null);
    const setupPromise = apiFetch("/api/setup")
      .then((data) => ({ data, error: "" }))
      .catch((err) => ({ data: null, error: err.message || "Unknown error" }));

    try {
      const [boot, facts, setupRes] = await Promise.all([bootPromise, factsPromise, setupPromise]);
      setBootDetail("Preparing interface…");
      if (boot.config) {
        commitSavedConfig(boot.config, boot.revision, boot.availableModels);
      }
      if (boot.graphicsSchema) {
        state.graphicsSchema = boot.graphicsSchema;
      }
      if (boot.status) {
        if (boot.status.config_revision == null && boot.revision != null) {
          boot.status.config_revision = boot.revision;
        }
        state.status = boot.status;
        if (state.status.job_revision < state.eventRevision) {
          state.status.job_running = state.jobRunning;
        } else if (Array.isArray(state.status.jobs)) {
          state.jobs = state.status.jobs;
        }
      }
      if (boot.gameRunning !== null && boot.gameRunning !== undefined) {
        state.gameRunning = Boolean(boot.gameRunning);
      }
      if (boot.garage) state.garage = boot.garage;
      if (facts) state.vehicleFacts = facts;
      state.setup = setupRes.data;
      state.setupError = setupRes.error;

      await restoreSettingsSection(boot.uiState || {});
      // The startup tab is for launches; a reload goes back to the tab that was open.
      if (reloaded || !applyStartupTab()) restoreLastTab(boot.uiState);
      renderSetup({ skipApply: true });
      renderAll();
      replaceHistoryState();
    } finally {
      setReloading(false);
      if (document.documentElement.classList.contains("booting")) {
        const remaining = Math.max(0, 260 - (Date.now() - bootStart));
        if (remaining > 0) {
          await new Promise((resolve) => setTimeout(resolve, remaining));
        }
        document.documentElement.classList.remove("booting");
        if (startupOverlay) startupOverlay.setAttribute("aria-hidden", "true");
      }
    }

    connectSSE();
    // Only a fully initialized, clean view may be discarded by the tray host.
    document.addEventListener("gim-can-release", (event) => {
      if (state.config && !state.savingAll && !state.applying && !state.setupRunning &&
          !state.restarting && !state.replayOpening && !document.querySelector("dialog[open]") &&
          !hasUnsavedEdits()) event.preventDefault();
    });
  }

  init();
})();
