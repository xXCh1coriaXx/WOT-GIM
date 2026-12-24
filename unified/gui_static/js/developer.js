import { $, escapeHtml, state, toast } from "./state.js";
import { apiFetch } from "./api.js";
import { clearInspector } from "./inspector.js";
import { renderReplayModes, resetReplayTools } from "./replays.js";
import { showPage } from "./shell.js";

let generation = 0;
let timer;

function detachEngineering() {
  clearTimeout(timer);
  state.engineering = state.replayFsr = false;
  if (state.replayLab) delete state.replayLab.fsr_replay;
  renderReplayModes();
  $("monitorTasks").replaceChildren();
  $("monitorStatus").textContent = "Development monitor offline. No connected workspace.";
}

// Read-only board view. Never load the private editor in the player shell.
async function checkEngineering(epoch) {
  let retry = true;
  try {
    const { connected, configured } = await apiFetch("/api/engineering");
    if (epoch !== generation) return;
    retry = configured !== false;
    if (!connected) return detachEngineering();
    if (!state.engineering) {
      state.engineering = true;
      renderReplayModes();
    }
    if (state.page !== "development" || document.hidden) return;
    const snapshot = await apiFetch("/api/engineering", {
      method: "POST", body: { name: "snapshot", arguments: { seq: -1 } },
    });
    if (epoch !== generation) return;
    const rows = snapshot.tasks.filter(task => ["In progress", "Testing", "Blocked", "Paused"].includes(task.status));
    $("monitorStatus").textContent = "Read only · " + rows.length + " active or unfinished tasks";
    $("monitorTasks").innerHTML = rows.map(t =>
      `<p><b>${escapeHtml(t.id)}</b> · ${escapeHtml(t.title)} · ${escapeHtml(t.status)}</p>`).join("");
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
  $("tab-development").hidden = !enabled;
  $("replayToolsArea").hidden = $("developerLogging").hidden = !enabled;
  resetReplayTools();
  if (enabled) {
    $("monitorStatus").textContent = "Checking workspace…";
    state.replayLab = null;
    checkEngineering(generation);
  } else {
    detachEngineering();
    clearInspector();
    if (state.page === "development") showPage("tanks");
    if (state.page === "inspector") showPage("replays");
  }
}

export function bindDeveloperMode() {
  $("cfgDeveloperMode").addEventListener("change", event => setDeveloperMode(event.target.checked));
}

export async function setDeveloperMode(enabled) {
    state.modeSaving = true;
    $("cfgDeveloperMode").disabled = true;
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
    $("interfaceMode")?.dispatchEvent(new Event("mode-synced"));
}
