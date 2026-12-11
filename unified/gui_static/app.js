import { openTextureComparison, bindComparisonDialog } from "/static/comparison.js";

(() => {
  "use strict";

  Object.assign(window, { openTextureComparison, bindComparisonDialog });

  function applyStartupTab() {
    if (state.userSwitchedTab) return false;
    const tab = state.config?.ui?.startup_tab;
    if (!tab) return false;
    const button = document.querySelector(`[data-tab="${CSS.escape(tab)}"]`);
    if (!button) return false;
    if (!button.classList.contains("active")) {
      state.restoringTab = true;
      try { button.click(); } finally { state.restoringTab = false; }
    }
    return true;
  }

  async function restoreLastTab() {
    if (state.userSwitchedTab) return;
    try {
      const { tab } = await apiFetch("/api/ui-state");
      if (state.userSwitchedTab) return;
      const mapped = tab === "catalog" || tab === "camos" ? "vehicles" : tab;
      const button = mapped ? document.querySelector(`[data-tab="${CSS.escape(mapped)}"]`) : null;
      if (!button || button.classList.contains("active")) return;
      state.restoringTab = true;
      try { button.click(); } finally { state.restoringTab = false; }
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

    loadGarageSnapshot();
    await statusReady;
    connectSSE();
    const defer = window.requestIdleCallback || ((fn) => setTimeout(fn, 0));
    defer(() => {
      loadSetup();
    });
  }

  init();
})();
