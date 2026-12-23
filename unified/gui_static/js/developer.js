import { $, state, toast } from "./state.js";
import { apiFetch } from "./api.js";
import { clearInspector } from "./inspector.js";
import { renderReplayModes, resetReplayTools } from "./replays.js";
import { showPage } from "./shell.js";

let disconnect;
let generation = 0;
let timer;

function detachEngineering() {
  clearTimeout(timer);
  disconnect?.();
  disconnect = null;
  state.engineering = state.replayFsr = false;
  if (state.replayLab) delete state.replayLab.fsr_replay;
  renderReplayModes();
}

async function checkEngineering(epoch) {
  let retry = true;
  try {
    const { connected, configured } = await apiFetch("/api/engineering");
    // Only the launching environment can select a connector. Without one, no polling.
    retry = configured !== false;
    if (epoch !== generation) return;
    if (!connected) return detachEngineering();
    if (!disconnect) {
      const extension = await import("/api/engineering/ui.js?mount=" + Date.now());
      if (epoch !== generation) return;
      const style = document.createElement("link");
      style.rel = "stylesheet";
      style.href = "/api/engineering/ui.css";
      document.head.append(style);
      const unmount = extension.mount();
      disconnect = () => { unmount(); style.remove(); };
      state.engineering = true;
      renderReplayModes();
    }
  } catch {
    if (epoch === generation) detachEngineering();
  } finally {
    if (retry && epoch === generation) timer = setTimeout(() => checkEngineering(epoch), 5000);
  }
}

export function syncDeveloperMode() {
  const enabled = state.savedConfig?.ui?.developer_mode === true;
  const toggle = $("cfgDeveloperMode");
  toggle.checked = enabled;
  toggle.disabled = !state.savedConfig || state.modeSaving;
  $("gitCard").hidden = !enabled || state.setup?.installed !== false;
  if (enabled === state.developerMode) return;
  state.developerMode = enabled;
  generation++;
  $("replayToolsArea").hidden = $("developerLogging").hidden = !enabled;
  resetReplayTools();
  if (enabled) {
    state.replayLab = null;
    checkEngineering(generation);
  } else {
    detachEngineering();
    clearInspector();
    if (state.page === "inspector") showPage("replays");
  }
}

export function bindDeveloperMode() {
  $("cfgDeveloperMode").addEventListener("change", async (event) => {
    const enabled = event.target.checked;
    state.modeSaving = true;
    event.target.disabled = true;
    try {
      const result = await apiFetch("/api/developer-mode", { method: "POST", body: { enabled } });
      // Keep the existing conflict base if another writer changed unrelated fields.
      if (state.configRevision === result.previous) state.configRevision = result.revision;
      for (const cfg of [state.savedConfig, state.draft]) {
        cfg.ui ??= {};
        if (result.enabled === true) cfg.ui.developer_mode = true;
        else delete cfg.ui.developer_mode;
      }
    } catch (error) {
      toast(error.message, "err");
    } finally {
      state.modeSaving = false;
      syncDeveloperMode();
    }
  });
}
