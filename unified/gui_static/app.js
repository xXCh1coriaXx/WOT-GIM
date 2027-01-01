import { bindAudio, syncAmbience } from "/static/js/audio.js";
import { bindAccountsAndAutomation, loadAutomation, renderAccountsUI, renderAutomationSettings, syncAccounts } from "/static/js/accounts.js";
import { bindWorkspaces } from "/static/js/workspaces.js";
import { isLite, state, toast } from "/static/js/state.js";
import { apiFetch } from "/static/js/api.js";
import { commitSavedConfig, connectSSE, renderAll, setReloading } from "/static/js/core.js";
import { hasUnsavedEdits } from "/static/js/draft.js";
import { PAGE_TAB, replaceHistoryState, setDrawerOpen, showPage, startGamePolling } from "/static/js/shell.js";
import { renderSetup, restoreSettingsSection } from "/static/js/settings.js";
import { bindDeveloperMode, syncDeveloperMode } from "/static/js/developer.js";
import { bindEvents } from "/static/js/events.js";
import { bindContextMenu } from "/static/js/context_menu.js";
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

  async function fetchBootstrap(reloaded, onStep = () => {}) {
    onStep("bootstrap", "active");
    try {
      const data = await apiFetch(`/api/bootstrap${reloaded ? "?rescan=1" : ""}`);
      onStep("bootstrap", "done");
      const missingUi = data.ui_state === undefined ? apiFetch("/api/ui-state").catch(() => ({})) : Promise.resolve(data.ui_state);
      const missingGame = data.game_running === undefined
        ? apiFetch("/api/game-running").then((r) => Boolean(r?.running)).catch(() => null)
        : Promise.resolve(Boolean(data.game_running));
      let garage = null;
      let garagePromise = null;
      if (data.garage !== undefined) {
        onStep("garage", data.garage ? "done" : "warn");
        garage = data.garage;
      } else if (data.garage_summary?.available === false) {
        onStep("garage", "done");
        garage = { available: false };
      } else {
        onStep("garage", "active");
        // Load garage snapshot in the background so a slow snapshot never blocks first paint.
        garagePromise = apiFetch("/api/garage")
          .then((g) => { onStep("garage", g ? "done" : "warn"); return g; })
          .catch(() => { onStep("garage", "warn"); return null; });
      }
      const [uiState, gameRunning] = await Promise.all([missingUi, missingGame]);
      return {
        config: data.config,
        revision: data.revision,
        availableModels: data.available_models || null,
        graphicsSchema: data.graphics_schema || null,
        status: data.status,
        uiState,
        gameRunning,
        garage,
        garagePromise,
      };
    } catch {
      onStep("bootstrap", "warn");
      onStep("garage", "active");
      // Fallback when /api/bootstrap is unavailable; keep /api/garage non-blocking.
      const garagePromise = apiFetch("/api/garage")
        .then((g) => { onStep("garage", g ? "done" : "warn"); return g; })
        .catch(() => { onStep("garage", "warn"); return null; });
      const [cfgRes, statusRes, uiState, gameRes] = await Promise.all([
        apiFetch("/api/config").catch((err) => { toast(err.message || "Couldn't load your settings.", "err"); return null; }),
        apiFetch(`/api/status?diagnostics=0${reloaded ? "&rescan=1" : ""}`).catch((err) => { toast(err.message || "Couldn't read the game's status.", "err"); return null; }),
        apiFetch("/api/ui-state").catch(() => ({})),
        apiFetch("/api/game-running").catch(() => null),
      ]);
      if (cfgRes && statusRes) onStep("bootstrap", "done");
      return {
        config: cfgRes?.config || null,
        revision: cfgRes?.revision ?? null,
        availableModels: cfgRes?.available_models || null,
        status: statusRes,
        uiState,
        gameRunning: gameRes ? Boolean(gameRes.running) : null,
        garage: null,
        garagePromise,
      };
    }
  }

  // Shown under the loading bar, like the old client's battle tips. Keep each one true.
  const LOADING_TIPS = [
    "Nothing changes in the game until you press Apply.",
    "With Camera Studio on, press F4 in a replay to open it.",
    ...(isLite ? [] : ["Star favorite tanks in the Garage to find them fast."]),
    "Tools → Check installation looks over your packages and game files.",
    "The app can stay in the tray when you close its window. See Settings.",
  ];

  async function init() {
    const bootStart = Date.now();
    const startupDetail = document.getElementById("startupDetail");
    const startupOverlay = document.getElementById("startupOverlay");
    const reloadDetail = document.getElementById("reloadDetail");
    const reloaded = document.documentElement.classList.contains("reloading");
    const setBootDetail = (text) => {
      if (startupDetail) startupDetail.textContent = text;
      if (reloaded && reloadDetail) reloadDetail.textContent = text;
    };
    const stepOrder = ["bootstrap", "garage", "facts", "render"];
    const stepLabels = {
      bootstrap: reloaded ? "Refreshing settings & game status…" : "Loading settings & game status…",
      garage: "Loading garage & 3D attachments…",
      facts: "Loading vehicle catalog…",
      render: "Preparing interface…",
    };
    const stepState = { bootstrap: "active", garage: "pending", facts: "active", render: "pending" };
    const updateProgress = () => {
      if (!startupOverlay) return;
      const doneCount = stepOrder.filter((k) => stepState[k] === "done" || stepState[k] === "warn").length;
      const pct = stepState.render === "done" ? 100 : Math.min(92, 12 + doneCount * 22);
      startupOverlay.style.setProperty("--boot-progress", `${pct}%`);
    };
    const setBootStep = (key, status) => {
      stepState[key] = status;
      updateProgress();
      const nextActive = stepOrder.find((k) => k !== "garage" && stepState[k] === "active")
        || stepOrder.find((k) => stepState[k] === "active");
      setBootDetail(nextActive ? stepLabels[nextActive] : "Ready");
    };
    const tip = document.getElementById("startupTip");
    if (tip) tip.textContent = `Tip: ${LOADING_TIPS[Math.floor(Math.random() * LOADING_TIPS.length)]}`;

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
    if (isLite) {
      // Graphics is the first tab: a saved Garage page means it here, and stays saved for the full app.
      document.getElementById("tab-tanks").hidden = true;
      for (const option of document.getElementById("cfgStartupTab").options) {
        if (option.value !== "replays") option.textContent = "Graphics";
      }
      showPage("shadows", { restoring: true, skipApplyRender: true });
    }
    bindAccountsAndAutomation();
    document.addEventListener("wotgim-draft-changed", () => {
      import("/static/js/draft.js").then((m) => m.updateApplyArea());
    });
    bindDeveloperMode();
    setDrawerOpen(false);
    startGamePolling({ initialPoll: false });

    updateProgress();
    setBootDetail(stepLabels.bootstrap);
    const bootPromise = fetchBootstrap(reloaded, setBootStep);
    const factsPromise = apiFetch("/api/vehicle-facts")
      .then((data) => { setBootStep("facts", data ? "done" : "warn"); return data; })
      .catch(() => { setBootStep("facts", "warn"); return null; });
    // Run PC/runtime check in the background so it never blocks the loading screen.
    apiFetch("/api/setup")
      .then((data) => {
        state.setup = data;
        state.setupError = "";
        if (state.config) renderSetup();
      })
      .catch((err) => {
        state.setupError = err.message || "Unknown error";
        if (state.config) renderSetup();
      });

    try {
      const [boot, facts] = await Promise.all([bootPromise, factsPromise]);
      setBootStep("render", "active");
      if (boot.config) {
        commitSavedConfig(boot.config, boot.revision, boot.availableModels);
        syncDeveloperMode();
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
      if (boot.garage) {
        state.garage = boot.garage;
      } else if (boot.garagePromise) {
        const prevGarage = state.garage;
        boot.garagePromise.then((g) => {
          // Ignore stale boot response if a newer garage snapshot already loaded.
          if (!g || state.garage !== prevGarage) return;
          state.garage = g;
          if (state.config) renderAll();
        });
      }
      if (facts) state.vehicleFacts = facts;

      bindAudio(boot.uiState?.audio);
      state.favoriteVehicles = new Set(
        Array.isArray(boot.uiState?.favorite_vehicles)
          ? boot.uiState.favorite_vehicles.map((v) => String(v || "").trim()).filter(Boolean)
          : []
      );
      state.declinedCustom = new Set(boot.uiState?.declined_customization || []);
      await restoreSettingsSection(boot.uiState || {});
      // A reload always lands on the first tab; normal launches follow startup_tab or last tab.
      if (reloaded) {
        if (state.page !== "tanks") showPage("tanks", { restoring: true, skipApplyRender: true });
      } else if (!applyStartupTab()) {
        restoreLastTab(boot.uiState);
      }
      syncAmbience();
      renderSetup({ skipApply: true });
      renderAll();
      renderAccountsUI();
      renderAutomationSettings();
      bindWorkspaces(boot.uiState || {});
      bindContextMenu();
      replaceHistoryState();
      setBootStep("render", "done");
      // Defer background network refreshes until after first paint.
      const defer = typeof requestAnimationFrame === "function" ? requestAnimationFrame : (fn) => setTimeout(fn, 0);
      defer(() => {
        if (isLite) return; // no garage to sync, no background upscaling
        syncAccounts();
        loadAutomation();
      });
    } finally {
      setReloading(false);
      if (document.documentElement.classList.contains("booting")) {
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
