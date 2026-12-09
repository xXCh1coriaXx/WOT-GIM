import { openTextureComparison, openImagePairComparison, bindComparisonDialog } from "/static/comparison.js";

(() => {
  "use strict";

  Object.assign(window, { openTextureComparison, openImagePairComparison, bindComparisonDialog });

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
    connectSSE();

    try {
      const bootstrapped = await bootstrapFromServer();
      if (bootstrapped) {
        renderAll();
      } else {
        await Promise.all([refreshConfig(), refreshStatus({ rescan: true })]);
      }
      // The startup tab is for launches; a reload goes back to the tab that was open.
      const reloaded = document.documentElement.classList.contains("reloading");
      const startupApplied = !reloaded && applyStartupTab();
      await Promise.all([
        loadGarageSnapshot(),
        startupApplied ? Promise.resolve() : restoreLastTab(),
      ]);
    } finally {
      setReloading(false);
    }

    const defer = window.requestIdleCallback || ((fn) => setTimeout(fn, 0));
    defer(() => {
      loadSetup();
    });
  }

  init();
})();
