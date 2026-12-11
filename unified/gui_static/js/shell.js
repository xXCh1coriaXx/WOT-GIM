"use strict";

// The page frame: tabs and sub-pages, the Tools menu, the game status, the confirm dialog and the apply area.

// ---- Pages -----------------------------------------------------------------

// Every page and the header tab that stays selected for it.
const PAGE_TAB = { tanks: "tanks", vehicles: "tanks", camos: "tanks", attachments: "tanks", shadows: "shadows", replays: "replays", settings: "settings", inspector: "settings" };

function showPage(page, { restoring = false, focusBack = false } = {}) {
  if (!Object.hasOwn(PAGE_TAB, page)) page = "tanks";
  const top = PAGE_TAB[page];
  document.querySelectorAll("[data-tab]").forEach((btn) => {
    const active = btn.dataset.tab === top;
    btn.classList.toggle("active", active);
    btn.setAttribute("aria-selected", String(active));
    btn.tabIndex = active ? 0 : -1;
  });
  document.querySelectorAll(".tab-panel").forEach((panel) => {
    const active = panel.id === `panel-${page}`;
    panel.classList.toggle("active", active);
    panel.hidden = !active;
  });
  state.page = page;
  if (page === "vehicles") switchVehicleView(state.vehicleView);
  if (page === "camos") loadCamoCatalog();
  if (page === "replays") loadReplayLab();
  if (page === "inspector") loadInspector();
  if (page === "settings") {
    loadStorage();
    loadDiagnostics();
  }
  renderApplyArea();
  if (focusBack) document.querySelector(`#panel-${page} [data-back-to]`)?.focus();
  // Remember the page so the next launch (or a reload) reopens it.
  if (!restoring) {
    state.userSwitchedTab = true;
    apiFetch("/api/ui-state", { method: "POST", body: JSON.stringify({ tab: page }) }).catch(() => {});
  }
}

function bindTabs() {
  const tabs = [...document.querySelectorAll("[data-tab]")];
  tabs.forEach((btn) => btn.addEventListener("click", () => showPage(btn.dataset.tab)));
  document.querySelector(".tab-nav").addEventListener("keydown", (event) => {
    const index = tabs.indexOf(document.activeElement);
    if (index < 0) return;
    const target = { ArrowRight: (index + 1) % tabs.length, ArrowLeft: (index + tabs.length - 1) % tabs.length,
      Home: 0, End: tabs.length - 1 }[event.key];
    if (target === undefined) return;
    event.preventDefault();
    tabs[target].focus();
    showPage(tabs[target].dataset.tab);
  });
  document.addEventListener("click", (event) => {
    const back = event.target.closest("[data-back-to]");
    if (back) showPage(back.dataset.backTo);
    const go = event.target.closest("[data-go]");
    if (go) showPage(go.dataset.go, { focusBack: go.dataset.go === "camos" || go.dataset.go === "attachments" });
  });
}

// ---- Tools menu ------------------------------------------------------------

function bindToolsMenu() {
  const button = $("btnTools");
  const menu = $("toolsMenu");
  const items = () => [...menu.querySelectorAll("[role=menuitem]:not(:disabled)")];
  const close = ({ refocus = false } = {}) => {
    menu.hidden = true;
    button.setAttribute("aria-expanded", "false");
    if (refocus) button.focus();
  };
  const open = () => {
    menu.hidden = false;
    button.setAttribute("aria-expanded", "true");
    items()[0]?.focus();
  };
  button.addEventListener("click", () => (menu.hidden ? open() : close()));
  button.addEventListener("keydown", (event) => {
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      if (menu.hidden) open();
    }
  });
  menu.addEventListener("keydown", (event) => {
    const list = items();
    const index = list.indexOf(document.activeElement);
    if (event.key === "Escape") {
      event.preventDefault();
      close({ refocus: true });
    } else if (event.key === "ArrowDown") {
      event.preventDefault();
      list[(index + 1) % list.length]?.focus();
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      list[(index + list.length - 1) % list.length]?.focus();
    } else if (event.key === "Home") {
      event.preventDefault();
      list[0]?.focus();
    } else if (event.key === "End") {
      event.preventDefault();
      list.at(-1)?.focus();
    } else if (event.key === "Tab") {
      close();
    }
  });
  menu.addEventListener("click", (event) => {
    if (event.target.closest("[role=menuitem]")) close();
  });
  document.addEventListener("click", (event) => {
    if (!menu.hidden && !event.target.closest(".tools-menu")) close();
  });
}

// ---- Game status -----------------------------------------------------------

function renderGameStatus() {
  const status = state.status;
  if (!status) return;
  const client = status.client || {};
  const missing = client.valid === false;
  // Until the first answer from /api/game-running the suffix is left out rather than guessed.
  const known = state.gameRunning !== null;
  const text = missing ? "Game not found"
    : `World of Tanks ${client.version || ""}${known ? ` · ${state.gameRunning ? "running" : "closed"}` : ""}`.replace("  ", " ");
  $("gameStatusText").textContent = text;
  $("gameStatusDot").className = `status-dot ${missing ? "bad" : state.gameRunning ? "warn" : ""}`.trim();
  $("gameStatus").classList.toggle("bad", missing);
  const precache = status.game_log_precache;
  const precacheNote = precache?.checked && precache.enabled_zero === false
    ? " · Texture precaching is active (check game.log)" : "";
  $("gameStatus").title = (client.game_dir || "Game folder not set") + precacheNote;
}

let gamePollTimer = null;

async function pollGameRunning() {
  if (document.visibilityState === "hidden") return;
  try {
    const { running } = await apiFetch("/api/game-running");
    if (Boolean(running) !== state.gameRunning) {
      state.gameRunning = Boolean(running);
      renderGameStatus();
      renderApplyArea();
    }
  } catch {
    // The app may be restarting; the next poll tries again.
  }
}

// People leave the app open while they play, so it only keeps asking while something waits to be applied.
// Otherwise it asks once on load, when the window gets focus and after each status refresh.
function syncGamePolling(model) {
  const want = Boolean(model.pollGame) && document.visibilityState !== "hidden";
  if (want && !gamePollTimer) gamePollTimer = setInterval(pollGameRunning, 5000);
  else if (!want && gamePollTimer) {
    clearInterval(gamePollTimer);
    gamePollTimer = null;
  }
}

function startGamePolling() {
  pollGameRunning();
  window.addEventListener("focus", pollGameRunning);
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") pollGameRunning();
    syncGamePolling(currentApplyState());
  });
}

// ---- Dialogs ---------------------------------------------------------------

// Resolves true only when the user picks the action; Escape and Cancel resolve false. Focus starts on Cancel.
function confirmDialog({ title, text, action = "OK", danger = false }) {
  const dialog = $("confirmDialog");
  $("confirmTitle").textContent = title;
  $("confirmText").textContent = text;
  const ok = $("btnConfirmOk");
  ok.textContent = action;
  ok.classList.toggle("btn-danger", danger);
  ok.classList.toggle("btn-secondary", !danger);
  return new Promise((resolve) => {
    dialog.returnValue = "";
    dialog.addEventListener("close", () => resolve(dialog.returnValue === "ok"), { once: true });
    dialog.showModal();
    $("btnConfirmCancel").focus();
  });
}

function showApplyDetails() {
  const model = currentApplyState();
  $("applyDetailsBody").innerHTML = model.groups.map((group) => `
    <section class="sync-plan-group ${group.cls || ""}">
      <h4>${escapeHtml(group.label)} <span class="muted">(${group.items.length})</span></h4>
      <ul>${group.items.map((item) => `<li>${escapeHtml(item)}</li>`).join("")}</ul>
    </section>`).join("") || '<p class="muted">Nothing to do.</p>';
  $("applyDetailsDialog").showModal();
}

// Problems first, one line each.
function showVerifyResults(checks, ok) {
  if (!Array.isArray(checks) || !checks.length) return;
  const sorted = [...checks].sort((a, b) => Number(a.ok) - Number(b.ok));
  const problems = sorted.filter((c) => !c.ok).length;
  $("verifyDialogSummary").textContent = problems
    ? `${problems} of ${checks.length} checks found a problem.` : `All ${checks.length} checks passed.`;
  $("verifyResults").innerHTML = sorted.map((c) => `
    <div class="verify-item ${c.ok ? "ok" : "fail"}">
      <span aria-hidden="true">${c.ok ? "✓" : "✕"}</span>
      <span class="verify-line"><strong>${escapeHtml(c.name)}</strong>${c.detail ? `: ${escapeHtml(c.detail)}` : ""}</span>
      <span class="visually-hidden">${c.ok ? "Passed" : "Problem"}</span>
    </div>`).join("");
  $("verifyDialog").showModal();
}

// ---- Apply area ------------------------------------------------------------

let syncPlanPreview = null;

const loadSyncPlanPreview = W.debounce(async (preview, payload, base) => {
  if (syncPlanPreview !== preview) return;
  try {
    const { plan } = await apiFetch("/api/sync-plan", { method: "POST", body: { ...payload, base } });
    preview.plan = plan;
  } catch (err) {
    preview.error = err.message;
  }
  if (syncPlanPreview === preview) renderApplyArea();
});

function retrySyncPlanPreview() {
  syncPlanPreview = null;
  renderApplyArea();
}

// The plan for what the user sees: the server's own while nothing is edited, else a preview that includes the draft.
function currentSyncPlan(diff) {
  const status = state.status;
  if (!status || !state.draft) return { plan: null, error: "" };
  if (!diff.hasChanges && status.config_revision === state.configRevision) {
    syncPlanPreview = null;
    return { plan: status.sync_plan, error: "" };
  }
  const key = JSON.stringify(diff.payload);
  if (syncPlanPreview?.key !== key || syncPlanPreview.status !== status) {
    syncPlanPreview = { key, status };
    loadSyncPlanPreview(syncPlanPreview, diff.payload, state.savedConfig);
  }
  return { plan: syncPlanPreview.plan ?? null, error: syncPlanPreview.error ?? "" };
}

function currentApplyState() {
  const diff = computeConfigDiff(state.savedConfig, state.draft);
  const { plan, error } = currentSyncPlan(diff);
  const tankNames = Object.fromEntries((state.draft?.tanks || []).map((t) => [t.key, tankInfo(t, state.vehicleFacts).name]));
  return computeApplyState({
    status: state.status, plan, planError: error, diff, jobs: state.jobs, jobRunning: state.jobRunning,
    gameRunning: state.gameRunning, lastOutcome: state.lastOutcome, setup: state.setup,
    saving: state.savingAll, tankNames, shadows: state.draft?.shadows,
  });
}

function applyAreaHtml(model, { compact }) {
  const primary = model.buttons.find((b) => b.role === "primary");
  const rest = model.buttons.filter((b) => b !== primary);
  const button = (b, cls) =>
    `<button type="button" class="btn ${cls}" data-apply-action="${b.id}"${b.disabled ? " disabled" : ""}>${escapeHtml(b.label)}</button>`;
  const notes = [...model.notes];
  const tq = state.status?.preferences?.texture_quality;
  if (!compact && tq != null && Number(tq) !== 0) {
    notes.push("Texture Quality isn't on Maximum in the game's graphics settings, so sharper textures won't show.");
  }
  return `
    <div class="apply-copy">
      <h2 class="apply-title">${escapeHtml(model.title)}</h2>
      <p class="apply-text" aria-live="off">${escapeHtml(model.text)}</p>
      <ul class="apply-notes">${notes.map((n) => `<li>${escapeHtml(n)}</li>`).join("")}</ul>
      <div class="apply-progress"${model.progress ? "" : " hidden"}>
        <div class="progress-bar"><div class="progress-fill${model.progress?.percent == null ? " indeterminate" : ""}" style="width: ${model.progress?.percent ?? 100}%"></div></div>
        <span class="progress-label">${escapeHtml(model.progress?.label || "")}</span>
      </div>
    </div>
    <div class="apply-actions">
      ${primary ? button(primary, "btn-go apply-main") : ""}
      <div class="apply-links">${rest.map((b) => button(b, "btn-ghost btn-sm")).join("")}</div>
    </div>`;
}

function renderApplyInto(el, model, options) {
  const signature = JSON.stringify([model.kind, model.title, model.buttons, model.notes,
    model.kind === "working" ? "" : model.text, state.status?.preferences?.texture_quality]);
  if (el._applySignature === signature) {
    // Only the progress changed: update in place so a focused button keeps its focus.
    el.querySelector(".apply-text").textContent = model.text;
    const fill = el.querySelector(".progress-fill");
    if (fill && model.progress) {
      fill.style.width = `${model.progress.percent ?? 100}%`;
      fill.classList.toggle("indeterminate", model.progress.percent == null);
      el.querySelector(".progress-label").textContent = model.progress.label;
    }
    return;
  }
  const focused = el.contains(document.activeElement) ? document.activeElement.dataset.applyAction : null;
  el._applySignature = signature;
  el.dataset.kind = model.kind;
  el.dataset.tone = model.tone;
  el.innerHTML = applyAreaHtml(model, options);
  if (focused) el.querySelector(`[data-apply-action="${focused}"]`)?.focus();
}

// Kinds that need the user's attention on pages other than the Garage.
const APPLY_BAR_KINDS = new Set(["changes", "save-only", "bad-folder", "game-running", "working", "failed"]);

function renderApplyArea() {
  const hero = $("applyHero");
  const bar = $("applyBar");
  if (!hero || !bar) return;
  const model = currentApplyState();
  syncGamePolling(model);
  renderApplyInto(hero, model, { compact: false });
  const showBar = state.page !== "tanks" && APPLY_BAR_KINDS.has(model.kind);
  bar.hidden = !showBar;
  if (showBar) renderApplyInto(bar, model, { compact: true });
}

async function applyToGame() {
  if (state.applying) return;
  state.applying = true;
  try {
    // Saving first keeps the draft safe: if it can't be saved, nothing is applied and the edits stay.
    if (!(await flushUnsavedEdits())) return;
    if (state.jobRunning) {
      toast("Wait for the running job to finish first.", "warn");
      return;
    }
    // No apply_native: the graphics patch follows the Graphics settings, as the old Dashboard button did.
    await triggerAction("/api/actions/apply-core", {}, "Applying");
  } catch (err) {
    toast(`Could not apply: ${err.message}`, "err");
  } finally {
    state.applying = false;
  }
}

async function discardWithConfirm() {
  const diff = computeConfigDiff(state.savedConfig, state.draft);
  if (!diff.hasChanges) return;
  const count = diff.items.length;
  const ok = await confirmDialog({
    title: "Discard your changes?",
    text: `${count === 1 ? "1 unsaved change" : `${count} unsaved changes`} will be lost.`,
    action: "Discard", danger: true,
  });
  if (ok) discardUnsavedEdits();
}

async function saveForLater() {
  if (state.savingAll) return;
  if (await flushUnsavedEdits()) toast("Saved. Apply to game when you're ready.", "ok");
}

function setDrawerOpen(open) {
  state.drawerCollapsed = !open;
  $("activityDrawer").classList.toggle("collapsed", !open);
  $("btnToggleDrawer").textContent = open ? "Hide log" : "Show log";
  $("btnToggleDrawer").setAttribute("aria-expanded", String(open));
  $("btnClearLog").hidden = !open;
  $("logTail").setAttribute("aria-live", open ? "polite" : "off");
  renderActivityQueue();
}

function openLogDrawer() {
  setDrawerOpen(true);
  $("logTail").scrollIntoView({ block: "nearest" });
}

const APPLY_ACTIONS = {
  apply: applyToGame,
  save: saveForLater,
  discard: discardWithConfirm,
  details: showApplyDetails,
  retryPlan: retrySyncPlanPreview,
  showLog: openLogDrawer,
  cancel: () => apiFetch("/api/actions/cancel", { method: "POST" }).catch((err) => toast(`Could not cancel: ${err.message}`, "err")),
  chooseFolder: () => {
    showPage("settings");
    $("cfgGameDir").focus();
  },
  addTank: () => {
    state.vehicleView = "catalog";
    showPage("vehicles");
  },
  setup: () => runSetupSteps(),
};

function bindApplyArea() {
  for (const id of ["applyHero", "applyBar"]) {
    $(id).addEventListener("click", (event) => {
      const button = event.target.closest("[data-apply-action]");
      if (button && !button.disabled) APPLY_ACTIONS[button.dataset.applyAction]?.();
    });
  }
}

// The first-start button: runs the recommended setup steps one after another and stops at the first failure.
const doneWaiters = [];
const waitForJobDone = () => new Promise((resolve) => doneWaiters.push(resolve));
function resolveDoneWaiters(outcome) {
  doneWaiters.splice(0).forEach((resolve) => resolve(outcome));
}

async function runSetupSteps() {
  if (state.setupRunning || state.jobRunning) return;
  state.setupRunning = true;
  try {
    for (let step = 0; step < 10; step += 1) {
      await loadSetup();
      const next = (state.setup?.items || []).find((i) => i.state === "action" && !i.blocked && i.action !== "set-game-dir");
      if (!next) return;
      const finished = waitForJobDone();
      if (!(await triggerAction("/api/setup/run", { action: next.action }, next.action_label || "Setup"))) return;
      const outcome = await finished;
      if (!outcome || outcome.ok === false) return;
    }
  } finally {
    state.setupRunning = false;
    loadSetup();
  }
}

function bindShell() {
  bindTabs();
  bindToolsMenu();
  bindApplyArea();
  $("btnOpenInspector").addEventListener("click", () => showPage("inspector", { focusBack: true }));
}
