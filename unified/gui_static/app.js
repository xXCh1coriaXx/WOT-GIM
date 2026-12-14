import { state } from "/static/js/state.js";
import { apiFetch } from "/static/js/api.js";
import { connectSSE, loadGarageSnapshot, loadVehicleFacts, refreshConfig, refreshStatus, setReloading } from "/static/js/core.js";
import { hasUnsavedEdits } from "/static/js/draft.js";
import { PAGE_TAB, setDrawerOpen, showPage, startGamePolling } from "/static/js/shell.js";
import { loadSetup, restoreSettingsSection } from "/static/js/settings.js";
import { bindEvents } from "/static/js/events.js";
import { bindComparisonDialog } from "/static/comparison.js";

(() => {
  "use strict";

  function applyStartupTab() {
    if (state.userSwitchedTab) return false;
    const tab = state.config?.ui?.startup_tab;
    if (!tab || !Object.hasOwn(PAGE_TAB, tab)) return false;
    if (state.page !== tab) showPage(tab, { restoring: true });
    return true;
  }

  async function restoreLastTab() {
    if (state.userSwitchedTab) return;
    try {
      const { tab } = await apiFetch("/api/ui-state");
      if (state.userSwitchedTab) return;
      // Older versions saved "catalog" for what is now a Garage sub-page.
      const page = tab === "catalog" ? "vehicles" : tab;
      if (page && Object.hasOwn(PAGE_TAB, page) && page !== state.page) showPage(page, { restoring: true });
    } catch {
      // Not critical
    }
  }

  async function init() {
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
    startGamePolling();

    // Keep a deliberate Reload's catalog refresh ahead of tab and garage reads.
    const reloaded = document.documentElement.classList.contains("reloading");
    const statusReady = refreshStatus({ rescan: reloaded });
    try {
      await refreshConfig();
      if (reloaded) await statusReady;
      // The startup tab is for launches; a reload goes back to the tab that was open.
      if (reloaded || !applyStartupTab()) await restoreLastTab();
    } finally {
      setReloading(false);
    }

    restoreSettingsSection();
    loadGarageSnapshot();
    loadVehicleFacts();
    await statusReady;
    connectSSE();
    const defer = window.requestIdleCallback || ((fn) => setTimeout(fn, 0));
    defer(() => {
      loadSetup();
    });
  }

  init();
})();
