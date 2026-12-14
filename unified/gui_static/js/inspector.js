import { $, escapeHtml, formatBytes } from "./state.js";
import { apiFetch } from "./api.js";
import { showPage } from "./shell.js";
import { showSettingsSection } from "./settings.js";

  // Frame Inspector page: the saved F10 frames. Frames are saved from the Replays page (js/replays.js).
  export const inspector = { data: { captures: [] }, message: "" };

  export async function loadInspector() {
    try {
      inspector.data = await apiFetch("/api/inspector");
      inspector.message = "";
    } catch (err) {
      inspector.message = `Frame Inspector: ${err.message}`;
    }
    renderInspector();
  }

  function renderInspFrames(items) {
    $("inspFrames").innerHTML = items.length ? items.map((item) => `<li>
      <img src="/api/inspector/picture?name=${encodeURIComponent(item.name)}" alt="" loading="lazy">
      <strong>${new Date(item.saved * 1000).toLocaleString()}</strong>
      <span class="muted">${escapeHtml([item.replay, item.fsr ? "FSR 4.1" : "", item.mods === false ? "without mods" : "", formatBytes(item.bytes)].filter(Boolean).join(" · "))}</span>
      <div class="insp-frame-actions">
        <button type="button" class="btn btn-secondary btn-sm" data-frame="${escapeHtml(item.name)}">Show in folder</button>
      </div>
    </li>`).join("") : `<li class="muted">No saved frames yet.</li>`;
  }

  function renderInspector() {
    $("inspSetupHint").hidden = inspector.data.renderdoc !== false;
    renderInspFrames(inspector.data.captures || []);
    $("inspMessage").textContent = inspector.message;
  }

  async function showInspectorFrame(name) {
    try {
      inspector.data = await apiFetch("/api/inspector", { method: "POST", body: { action: "show", name } });
    } catch (err) {
      inspector.message = err.message;
    }
    renderInspector();
  }

  export function bindInspectorEvents() {
    $("btnRefreshInspector").addEventListener("click", loadInspector);
    $("btnInspGoReplays").addEventListener("click", () => showPage("replays"));
    $("btnInspSetup").addEventListener("click", () => {
      showPage("settings");
      showSettingsSection("advanced");
      $("btnInstallRenderdoc").scrollIntoView({ block: "center" });
    });
    $("inspFrames").addEventListener("click", (ev) => {
      const show = ev.target.closest("[data-frame]");
      if (show) showInspectorFrame(show.dataset.frame);
    });
  }
