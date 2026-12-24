// Leaving the app: the window's ✕ and Tools → Quit. The host asks the page first and keeps its native
// prompts as the fallback, so every path that skips the dialog must leave "confirmed" off.
import { $, state, toast } from "./state.js";
import { apiFetch } from "./api.js";
import { hasUnsavedEdits } from "./draft.js";

// Resolves "quit", "tray" or "" (cancelled). Cancel is focused; Escape also cancels.
export function askClose({ tray = false, job = false, dirty = false } = {}) {
  const dialog = $("closeDialog");
  if (dialog.open) return Promise.resolve("");
  $("closeText").textContent = [
    job ? "A build is still running. Quitting cancels it." : "",
    dirty ? "Changes you haven't saved will be lost." : "",
    tray && job ? "Keep in tray lets the build finish in the background." : "",
  ].filter(Boolean).join(" ");
  $("btnCloseTray").hidden = !tray;
  dialog.returnValue = "";
  dialog.showModal();
  return new Promise((resolve) => dialog.addEventListener("close", () => resolve(dialog.returnValue), { once: true }));
}

// confirmed: the user said Quit in our dialog. Without it the host still checks for itself and may prompt.
async function quitApp(confirmed) {
  try {
    await apiFetch("/api/shutdown", { method: "POST", body: { confirmed } });
    toast("The app is stopping. You can close this tab.", "warn");
  } catch (err) {
    toast(`Couldn't stop the app: ${err.message}`, "err");
  }
}

export function bindCloseFlow() {
  $("btnShutdown").addEventListener("click", async () => {
    const unsaved = hasUnsavedEdits();
    const needsAnswer = state.jobRunning || unsaved;
    if (needsAnswer && await askClose({ job: state.jobRunning, dirty: unsaved }) !== "quit") return;
    await quitApp(needsAnswer);
  });
  // Taking the event tells the host that the page will answer.
  document.addEventListener("gim-close-request", async (event) => {
    if (!state.config) return;
    event.preventDefault();
    const choice = await askClose(event.detail);
    if (choice === "quit") await quitApp(true);
    else if (choice === "tray") await apiFetch("/api/window/tray", { method: "POST" }).catch((err) => toast(err.message, "err"));
  });
}
