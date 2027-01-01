import { syncAmbience } from "./audio.js";
import { reviewControls } from "./modules.js";
import { $, debounce, escapeHtml, isLite, state, toast } from "./state.js";
import { apiFetch } from "./api.js";
import { computeConfigDiff, discardUnsavedEdits, flushPendingLog, flushUnsavedEdits, loadCamoCatalog, refreshStatus, renderPendingPage, triggerAction } from "./core.js";
import { computeApplyState, pendingSetupSteps } from "./apply.js";
import { tankInfo } from "./tanks.js";
import { renderActivityQueue, setJobRunning, updateBuildingBadges } from "./draft.js";
import { renderMyTanks } from "./dashboard.js";
import { renderAttachmentPackage, renderCamoCatalog, switchVehicleView } from "./vehicles.js";
import { loadReplayLab, pauseF10Polling } from "./replays.js";
import { loadInspector } from "./inspector.js";
import { exportDiagnostics, loadDiagnostics, loadSetup, loadStorage, showSettingsSection } from "./settings.js";
import { EXPERIMENTAL_OPTIONS } from "./shadows.js";
import { getGraphicsSchema, shadowInt } from "./graphics_schema.js";

// The page frame: tabs and sub-pages, the Tools menu, the game status, the confirm dialog and the apply area.

// ---- Pages -----------------------------------------------------------------

// Every page and the header tab that stays selected for it.
export const PAGE_TAB = { tanks: "tanks", vehicles: "tanks", camos: "tanks", attachments: "tanks", shadows: "shadows", replays: "replays", settings: "settings", inspector: "replays", development: "development" };

// The page to show for a request: a page this edition or mode doesn't have falls back to the first tab.
export function availablePage(page, { lite = isLite, developer = Boolean(state.developerMode) } = {}) {
  if (page === "inspector" && !developer) page = "replays";
  if (!Object.hasOwn(PAGE_TAB, page) || (page === "development" && !developer)) page = "tanks";
  return lite && PAGE_TAB[page] === "tanks" ? "shadows" : page;
}

function historyPayload() {
  return {
    page: state.page,
    vehicleView: state.vehicleView,
    catalogReturnTo: state.catalogReturnTo,
    activeVehicle: state.activeVehicle,
    settingsSection: state.settingsSection,
  };
}

export function replaceHistoryState() {
  window.history?.replaceState?.(historyPayload(), "");
}

export function pushHistoryState() {
  if (!window.history?.pushState) return;
  const next = historyPayload();
  const cur = window.history.state;
  if (cur && cur.page === next.page && cur.vehicleView === next.vehicleView && cur.activeVehicle === next.activeVehicle) {
    return;
  }
  window.history.pushState(next, "");
}

let garageScrollY = 0;
let uiStateTabTimer = null;
let pendingUiStateTab = null;
let cachedTabBtns = null;
let cachedTabPanels = null;

if (typeof window !== "undefined" && typeof window.addEventListener === "function") {
  window.addEventListener("pagehide", () => {
    if (!pendingUiStateTab) return;
    clearTimeout(uiStateTabTimer);
    uiStateTabTimer = null;
    const tab = pendingUiStateTab;
    pendingUiStateTab = null;
    if (navigator?.sendBeacon) {
      navigator.sendBeacon("/api/ui-state", new Blob([JSON.stringify({ tab })], { type: "application/json" }));
    } else {
      apiFetch("/api/ui-state", { method: "POST", body: JSON.stringify({ tab }) }).catch(() => {});
    }
  });
}

export function showPage(page, { restoring = false, focusBack = false, fromHistory = false, skipApplyRender = false } = {}) {
  page = availablePage(page);
  const prevPage = state.page;
  if (prevPage === "tanks") {
    garageScrollY = (page === "vehicles" || page === "camos" || page === "attachments") ? (window.scrollY || 0) : 0;
  } else if (page !== "tanks" && page !== "vehicles" && page !== "camos" && page !== "attachments") {
    garageScrollY = 0;
  }
  const top = PAGE_TAB[page];
  if (!cachedTabBtns || !cachedTabBtns.length) cachedTabBtns = [...document.querySelectorAll("[data-tab]")];
  if (!cachedTabPanels || !cachedTabPanels.length) cachedTabPanels = [...document.querySelectorAll(".tab-panel")];
  for (const btn of cachedTabBtns) {
    const active = btn.dataset.tab === top;
    btn.classList.toggle("active", active);
    btn.setAttribute("aria-selected", String(active));
    btn.tabIndex = active ? 0 : -1;
  }
  for (const panel of cachedTabPanels) {
    const active = panel.id === `panel-${page}`;
    panel.classList.toggle("active", active);
    panel.hidden = !active;
  }
  state.page = page;
  if (page !== "replays" && typeof pauseF10Polling === "function") pauseF10Polling();
  syncAmbience();
  const renderedPending = renderPendingPage(page);
  if (page === "tanks" && !renderedPending && !restoring && !skipApplyRender && state.config && typeof renderMyTanks === "function") {
    const mutatedSubpage = prevPage === "vehicles" || prevPage === "camos" || prevPage === "attachments";
    renderMyTanks({ force: mutatedSubpage });
  }
  if (page === "tanks" && (prevPage === "vehicles" || prevPage === "camos" || prevPage === "attachments") && garageScrollY > 0) {
    const y = garageScrollY;
    requestAnimationFrame(() => window.scrollTo({ top: y, behavior: "instant" }));
  }
  if (page === "vehicles") switchVehicleView(state.vehicleView, { fromHistory: true });
  if (page === "camos") {
    if (state.camoCatalogLoaded) renderCamoCatalog();
    else loadCamoCatalog();
  }
  if (page === "attachments" && !renderedPending) renderAttachmentPackage();
  if (page === "replays") loadReplayLab();
  if (page === "inspector") loadInspector();
  if (page === "settings") {
    loadStorage();
    loadDiagnostics();
  }
  if (!skipApplyRender) renderApplyArea();
  if (focusBack) document.querySelector(`#panel-${page} [data-back-to]`)?.focus();
  if (!restoring && !fromHistory) pushHistoryState();
  // Remember the page so the next launch (or a reload) reopens it (debounced to avoid spamming POSTs on rapid tab flips).
  if (!restoring && page !== "development") {
    state.userSwitchedTab = true;
    pendingUiStateTab = page;
    clearTimeout(uiStateTabTimer);
    uiStateTabTimer = setTimeout(() => {
      const tab = pendingUiStateTab;
      pendingUiStateTab = null;
      uiStateTabTimer = null;
      if (tab) apiFetch("/api/ui-state", { method: "POST", body: JSON.stringify({ tab }) }).catch(() => {});
    }, 120);
  }
}

function bindTabKeys(nav, allTabs) {
  nav.addEventListener("keydown", (event) => {
    const tabs = allTabs.filter(tab => !tab.hidden);
    const index = tabs.indexOf(document.activeElement);
    if (index < 0) return;
    const target = { ArrowDown: (index + 1) % tabs.length, ArrowUp: (index + tabs.length - 1) % tabs.length, ArrowRight: (index + 1) % tabs.length, ArrowLeft: (index + tabs.length - 1) % tabs.length,
      Home: 0, End: tabs.length - 1 }[event.key];
    if (target === undefined) return;
    event.preventDefault();
    tabs[target].focus();
    tabs[target].click();
  });
}

const graphicsHints = {
  gpanelShadows: "Turning off High-resolution shadows also turns off Adaptive sniper shadows, Crisp own-tank shadows, Extended scenery detail, 3D mud and snow on tracks and Track motion blur.",
  gpanelReflections: "Better reflections need High-resolution shadows.",
  gpanelWater: "Water trails and ground blending can be enabled separately.",
  gpanelPerformance: "The optimizer uses a native DLL. Review the game version and compatibility warning first.",
  gpanelExperimental: "Remove any standalone particle mod before enabling Particle optimization V3.",
};


export function showGraphicsSection(panelId, { focus = false } = {}) {
  const graphics = [...document.querySelectorAll("#graphicsNav button")];
  const selected = graphics.find((btn) => btn.getAttribute("aria-controls") === panelId) || graphics[0];
  if (!selected) return;
  for (const btn of graphics) {
    const active = btn === selected;
    const panel = btn.getAttribute("aria-controls");
    btn.setAttribute("aria-selected", String(active));
    btn.tabIndex = active ? 0 : -1;
    if ($(panel)) $(panel).hidden = !active;
    if (active && $("graphicsHint")) $("graphicsHint").textContent = graphicsHints[panel] || "";
  }
  if (focus) selected.focus?.();
}

function bindTabs() {
  const tabs = [...document.querySelectorAll("[data-tab]")];
  tabs.forEach((btn) => btn.addEventListener("click", () => showPage(btn.dataset.tab)));
  bindTabKeys(document.querySelector(".tab-nav"), tabs);
  const graphics = [...document.querySelectorAll("#graphicsNav button")];
  graphics.forEach((btn) => btn.addEventListener("click", () => showGraphicsSection(btn.getAttribute("aria-controls"))));
  if (graphics[0]) showGraphicsSection(graphics[0].getAttribute("aria-controls"));
  bindTabKeys($("graphicsNav"), graphics);
  document.addEventListener("click", (event) => {
    const back = event.target.closest("[data-back-to]");
    if (back) {
      if (back.closest("#panel-vehicles") && state.vehicleView === "catalog" && state.catalogReturnTo === "mine"
          && (state.config?.tanks || []).some((t) => t.key === state.activeVehicle)) {
        switchVehicleView("mine");
      } else {
        const origin = state.page;
        const target = back.dataset.backTo;
        showPage(target);
        const opener = origin === "inspector"
          ? $("btnReplayOpenInspector")
          : document.querySelector(`#panel-tanks [data-go="${origin}"]`);
        (opener?.getClientRects?.().length ? opener : $(`tab-${state.page}`))?.focus?.();
      }
    }
    const go = event.target.closest("[data-go]");
    if (go) {
      const page = go.dataset.go;
      const focusBack = PAGE_TAB[page] !== page;
      showPage(page, { focusBack });
      if (!focusBack) $(`tab-${page}`)?.focus?.();
    }
  });
  window.addEventListener?.("popstate", (event) => {
    const st = event.state;
    if (!st?.page || !Object.hasOwn(PAGE_TAB, st.page)) return;
    if (st.activeVehicle !== undefined) state.activeVehicle = st.activeVehicle;
    if (st.vehicleView) state.vehicleView = st.vehicleView;
    if (st.catalogReturnTo) state.catalogReturnTo = st.catalogReturnTo;
    if (st.settingsSection) showSettingsSection(st.settingsSection, { restoring: true });
    showPage(st.page, { restoring: false, fromHistory: true });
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

export function renderGameStatus() {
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
let gamePollRequest = null;

export async function pollGameRunning() {
  if (document.visibilityState === "hidden") return;
  if (gamePollRequest) return gamePollRequest;
  gamePollRequest = checkGameRunning();
  try {
    await gamePollRequest;
  } finally {
    gamePollRequest = null;
  }
}

async function checkGameRunning() {
  try {
    const { running } = await apiFetch("/api/game-running");
    if (Boolean(running) !== state.gameRunning) {
      state.gameRunning = Boolean(running);
      if (state.gameRunning) markOutcomePlayed();
      syncAmbience();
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

// Once the player has left for the game, "Start World of Tanks to see them" has done its job.
export function markOutcomePlayed() {
  if (!state.lastOutcome?.ok || state.lastOutcome.played) return;
  state.lastOutcome.played = true;
  renderApplyArea();
}

export function startGamePolling({ initialPoll = true } = {}) {
  if (initialPoll) pollGameRunning();
  window.addEventListener("focus", pollGameRunning);
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") {
      if (!state.drawerCollapsed) flushPendingLog();
      if (state.jobRunning) {
        updateBuildingBadges();
        renderActivityQueue();
        renderApplyArea();
      }
      pollGameRunning();
    } else {
      markOutcomePlayed();
    }
    syncGamePolling(currentApplyState());
  });
}

// ---- Dialogs ---------------------------------------------------------------

// Resolves true only when the user picks the action; Escape and Cancel resolve false. Focus starts on Cancel.
export function confirmDialog({ title, text, action = "OK", danger = false }) {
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

// The dialogs' own "Apply to game" must not skip the missing tools step.
const dialogApplyButton = (model) =>
  model.kind === "missing-tools" ? undefined : model.buttons.find((button) => button.id === "apply");

function renderReview(model) {
  const controls = reviewControls();
  const groups = [...model.groups];
  if (controls.length) groups.unshift({ label: "Changed controls", items: controls });
  const renderItems = (group) => {
    if (group.items.length <= 8 || group.label === "Changed controls" || group.label === "Your edits" || group.cls === "warn") {
      return `<ul>${group.items.map((item) => `<li>${escapeHtml(item)}</li>`).join("")}</ul>`;
    }
    const head = group.items.slice(0, 4).map((item) => `<li>${escapeHtml(item)}</li>`).join("");
    const rest = group.items.slice(4).map((item) => `<li>${escapeHtml(item)}</li>`).join("");
    return `<ul>${head}</ul><details class="sync-plan-fold"><summary>Show remaining ${group.items.length - 4} items</summary><ul>${rest}</ul></details>`;
  };
  $("applyDetailsBody").innerHTML = groups.map((group) => `
    <section class="sync-plan-group ${group.cls || ""}">
      <h4>${escapeHtml(group.label)} <span class="muted">(${group.items.length})</span></h4>
      ${renderItems(group)}
    </section>`).join("") || '<p class="muted">Nothing to do.</p>';
  const apply = dialogApplyButton(model);
  $("btnReviewApply").hidden = !apply;
  $("btnReviewApply").disabled = Boolean(apply?.disabled);
}

function showApplyDetails() {
  renderReview(currentApplyState());
  $("applyDetailsDialog").showModal();
}

// Problems first, one line each.
export function showVerifyResults(checks) {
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

const loadSyncPlanPreview = debounce(async (preview, payload, base) => {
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

function needsVerifiedCoreRepair() {
  return Boolean(state.verifiedCoreRepair && state.verifiedCoreRepair === state.draft?.game_dir);
}

function currentApplyState() {
  // Job progress only needs the live queue, never a full diff or a new plan.
  if (state.jobRunning) return computeApplyState({ status: state.status, jobs: state.jobs, jobRunning: true, elapsedMs: state.jobElapsedMs });
  const diff = computeConfigDiff(state.savedConfig, state.draft);
  let { plan, error } = currentSyncPlan(diff);
  if (needsVerifiedCoreRepair() && plan?.valid && !plan.package_errors?.length) {
    plan = { ...plan, core_build: true, core_sync: false };
  }
  const tankNames = {};
  const addTankName = (entry, wotmod = entry?.wotmod) => {
    if (!entry) return;
    const label = tankInfo(entry, state.vehicleFacts).name;
    if (entry.key) tankNames[entry.key] = label;
    if (wotmod) tankNames[wotmod] = label;
  };
  for (const t of state.status?.tanks || []) addTankName(t, t.wotmod);
  for (const t of state.savedConfig?.tanks || []) addTankName(t);
  for (const t of state.draft?.tanks || []) addTankName(t);
  const model = computeApplyState({
    status: state.status, plan, planError: error, diff, jobs: state.jobs, jobRunning: state.jobRunning,
    elapsedMs: state.jobElapsedMs, gameRunning: state.gameRunning, lastOutcome: state.lastOutcome, setup: state.setup, setupNote: state.setupNote,
    setupRunning: state.setupRunning, firstStart: state.firstStart,
    saving: state.savingAll, tankNames, shadows: state.draft?.shadows,
    graphicsSchema: state.graphicsSchema, lite: isLite,
  });
  if (diff.hasChanges && !model.groups.length) model.groups.push({ label: "Your edits", items: diff.items });
  if (model.groups.length && !model.buttons.some(b => b.id === "details")) {
    model.buttons.push({ id: "details", label: "Review changes", role: "link" });
  }
  if (diff.hasChanges) {
    const names = { vehicles: "Garage", shadows: "Graphics", replays: "Replays", settings: "Settings" };
    const areas = Object.keys(names).filter(k => diff.dirtyTabs[k]).map(k => names[k]);
    model.notes.push("Unsaved · " + areas.join(" / ") + " · Apply includes all pending changes.");
  }
  return model;
}

const PAGE_NAV_ACTIONS = {
  openGraphics: "shadows",
  openCamos: "camos",
  openAttachments: "attachments",
  openReplays: "replays",
};

function hasActiveTextures() {
  if (isLite) return false;
  if ((state.draft?.tanks || []).some((t) => t.enabled !== false)) return true;
  if ((state.status?.tanks || []).some((t) => t.enabled !== false && (t.synced || t.installed || t.built))) return true;
  const camosEnabled = state.draft ? state.draft.include_camos !== false : Boolean(state.status?.camos?.enabled);
  if (camosEnabled) {
    if (Array.isArray(state.draft?.camo_textures)) {
      if (state.draft.camo_textures.length > 0) return true;
    } else if (state.camoCatalogLoaded) {
      if (state.camoSelection.size > 0) return true;
    } else if (state.status?.camos?.enabled && ((state.status.camos.selected_count ?? 0) > 0 || state.status.camos.built || state.status.camos.synced)) {
      return true;
    }
  }
  if ((state.draft?.attachment_ids || []).length > 0) return true;
  return Boolean(state.status?.attachments?.installed && state.status?.attachments?.action !== "remove");
}

function applyAreaHtml(model, { compact }) {
  const buttons = compact
    ? model.buttons.filter((b) => PAGE_NAV_ACTIONS[b.id] !== state.page)
    : model.buttons;
  const primary = buttons.find((b) => b.role === "primary");
  const stop = buttons.find((b) => b.id === "cancel");
  const rest = buttons.filter((b) => b !== primary && b !== stop);
  const button = (b, cls) =>
    `<button type="button" class="btn ${cls}" data-apply-action="${b.id}"${b.disabled ? " disabled" : ""}>${escapeHtml(b.id === "details" ? "Review changes" : b.label)}</button>`;
  const notes = [...model.notes];
  const tq = state.status?.preferences?.texture_quality;
  if (model.kind !== "working" && !model.firstApply && !model.applied && tq != null && Number(tq) !== 0 && hasActiveTextures()) {
    notes.push("Texture Quality isn't on Maximum in the game's graphics settings, so sharper textures won't show.");
  }
  return `
    <div class="apply-copy">
      <h2 class="apply-title">${escapeHtml(model.title)}</h2>
      <p class="apply-text" aria-live="off">${escapeHtml(model.text)}</p>
      ${model.installs?.length ? `<ul class="apply-installs" aria-label="What gets installed">${model.installs.map((n) => `<li>${escapeHtml(n)}</li>`).join("")}</ul>` : ""}
      <ul class="apply-notes">${notes.map((n) => `<li>${escapeHtml(n)}</li>`).join("")}</ul>
      <div class="apply-progress"${model.progress ? "" : " hidden"}>
        <div class="progress-bar"><div class="progress-fill${model.progress?.percent == null ? " indeterminate" : ""}" style="width: ${model.progress?.percent ?? 100}%"></div></div>
        <span class="progress-label">${escapeHtml(model.progress?.label || "")}</span>
      </div>
    </div>
    <div class="apply-actions">
      ${primary ? button(primary, "btn-go apply-main") : ""}
      ${stop ? button(stop, "btn-stop apply-main") : ""}
      <div class="apply-links">${rest.map((b) => button(b, "btn-ghost btn-sm")).join("")}</div>
    </div>`;
}

function renderApplyInto(el, model, options) {
  const signature = JSON.stringify([model.kind, model.title, model.buttons, model.notes, model.installs,
    model.kind === "working" ? "" : model.text, state.status?.preferences?.texture_quality, hasActiveTextures()]);
  if (el._applySignature === signature) {
    // Only the progress changed: update in place so a focused button keeps its focus.
    const textEl = el.querySelector(".apply-text");
    if (textEl) textEl.textContent = model.text;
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

// Kinds that need the user's attention on pages other than the Garage. Lite has no Garage, so there the bar shows the rest too.
const APPLY_BAR_KINDS = new Set(["changes", "save-only", "bad-folder", "game-running", "working", "failed", "blocked"]);

// A session that begins with no game folder, missing parts or no tanks is a first start. Once the line that follows
// its first apply has been shown and goes away again, it is over.
function trackFirstStart(model) {
  if (["no-client", "setup", "first-tank"].includes(model.kind)) state.firstStart = true;
  if (model.firstApply) state.firstApplyShown = true;
  else if (state.firstApplyShown) {
    state.firstStart = false;
    state.firstApplyShown = false;
  }
}

function renderGraphicsChanges(model) {
  const saved = state.savedConfig?.shadows;
  const draft = state.draft?.shadows;
  const rows = [];
  if (model.units?.some((unit) => unit.id === "core" && unit.action === "build")) {
    rows.push(["Graphics pack", "Rebuild"]);
  }
  if (saved && draft) {
    const byKey = new Map(getGraphicsSchema(state).options.map((o) => [o.key, o]));
    const boolVal = (obj, opt, key) => (opt?.default === true ? obj[key] !== false && Boolean(obj[key] ?? true) : Boolean(obj[key]));
    for (const option of document.querySelectorAll("[data-option]")) {
      const key = option.dataset.option;
      const opt = byKey.get(key);
      const before = boolVal(saved, opt, key);
      const after = boolVal(draft, opt, key);
      if (before === after) continue;
      const label = option.querySelector("strong").firstChild.textContent.trim();
      // Experimental options stay marked in the last summary before Apply.
      const tag = EXPERIMENTAL_OPTIONS.has(key) ? " (experimental)" : "";
      rows.push([label + tag, after ? "Off → On" : "On → Off"]);
    }
    for (const opt of getGraphicsSchema(state).options.filter((o) => o.type === "int")) {
      const [before, after] = [saved, draft].map((shadows) => shadowInt(opt, shadows[opt.key]));
      const unit = opt.key === "atlas_scale" ? "×" : "";
      if (before !== after) rows.push([opt.label, before + unit + " → " + after + unit]);
    }
  }
  const summary = $("graphicsChanges");
  const html = rows.map(([label, change]) =>
    `<p><strong>${escapeHtml(label)}</strong><span>${escapeHtml(change)}</span></p>`).join("");
  const fallbackText = model.kind === "up-to-date"
    ? "No pending changes"
    : model.kind === "changes"
      ? "Saved changes are ready to apply in the bar below."
      : model.text || model.title;
  const message = html || `<p class="muted">${escapeHtml(fallbackText)}</p>`;
  if (summary._signature !== message) {
    summary.innerHTML = message;
    summary._signature = message;
  }
}

export function renderApplyArea() {
  const hero = $("applyHero");
  const bar = $("applyBar");
  if (!hero || !bar) return;
  const model = currentApplyState();
  if ($("applyDetailsDialog")?.open) renderReview(model);
  if (state.page === "shadows") renderGraphicsChanges(model);
  if ($("verifyDialog")?.open) {
    const repair = model.units.some((unit) => unit.id === "core");
    $("verifyRepair").hidden = !repair;
    const apply = dialogApplyButton(model);
    $("verifyApply").disabled = !apply || apply.disabled || state.gameRunning !== false;
    $("verifyRepairNote").textContent = state.gameRunning
      ? "Close World of Tanks to apply."
      : "Apply updates the graphics pack and all other pending changes.";
  }
  trackFirstStart(model);
  syncGamePolling(model);
  // Away from the Garage there is no hero, so anything that can be applied needs the bar.
  const showBar = APPLY_BAR_KINDS.has(model.kind)
    || (isLite && (model.applied || !["loading", "up-to-date"].includes(model.kind)))
    || model.buttons.some(b => b.id === "save" || (b.id === "apply" && state.page !== "tanks"));
  hero.hidden = showBar;
  if (state.page === "tanks" && !showBar) renderApplyInto(hero, model, { compact: false });
  bar.hidden = !showBar;
  if (showBar) renderApplyInto(bar, model, { compact: true });
  state.afterApplyRender?.();
}

async function applyToGame() {
  if (state.applying) return;
  state.applying = true;
  try {
    const removals = currentApplyState().units.filter(unit => unit.action === "remove");
    if (removals.length && !(await confirmDialog({
      title: "Remove installed items?",
      text: "Apply will remove " + removals.map(unit => unit.detail || unit.label).join(", ")
        + " from the game and apply all other pending changes.",
      action: "Remove and apply", danger: true,
    }))) return;
    // Saving first keeps the draft safe: if it can't be saved, nothing is applied and the edits stay.
    if (!(await flushUnsavedEdits())) return;
    if (state.jobRunning) {
      toast("Wait for the running job to finish first.", "warn");
      return;
    }
    // No apply_native: the graphics patch follows the Graphics settings, as the old Dashboard button did.
    // Skip only the host's already_synced shortcut. The worker plans and
    // validates the actual work, including ownership and game-running checks.
    const options = needsVerifiedCoreRepair() ? { force: true } : {};
    await triggerAction("/api/actions/apply-core", options, "Applying");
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

export function setDrawerOpen(open) {
  state.drawerCollapsed = !open;
  $("activityDrawer").classList.toggle("collapsed", !open);
  if (open) flushPendingLog(); // after it is visible, so the log can scroll to its end
  $("btnToggleDrawer").textContent = open ? "Hide" : "Activity & log";
  $("btnToggleDrawer").setAttribute("aria-expanded", String(open));
  $("logTail").setAttribute("aria-live", open ? "polite" : "off");
  renderActivityQueue();
}

function openLogDrawer() {
  setDrawerOpen(true);
  $("logTail").scrollIntoView({ block: "nearest" });
}

const APPLY_ACTIONS = {
  apply: applyToGame,
  rebuild: () => {
    const target = state.lastOutcome?.target;
    if (!target) return;
    const body = state.lastOutcome?.mark != null ? { target, mark: Boolean(state.lastOutcome.mark) } : { target };
    triggerAction("/api/actions/build", body, `Rebuilding ${target}`);
  },
  save: saveForLater,
  discard: discardWithConfirm,
  details: showApplyDetails,
  retryPlan: retrySyncPlanPreview,
  showLog: openLogDrawer,
  exportDiag: () => {
    showPage("settings");
    showSettingsSection("advanced");
    exportDiagnostics();
  },
  cancel: () => apiFetch("/api/actions/cancel", { method: "POST" }).catch((err) => {
    const msg = String(err?.message || "");
    if (/no active job/i.test(msg) || err?.status === 409) {
      state.jobs = [];
      state.applying = false;
      setJobRunning(false);
      renderActivityQueue();
      renderApplyArea();
      refreshStatus().catch(() => {});
      toast("No active job — refreshed status.", "ok");
      return;
    }
    toast(`Could not cancel: ${msg || "unknown error"}`, "err");
  }),
  chooseFolder: () => {
    showPage("settings");
    showSettingsSection("game");
    $("cfgGameDir").focus();
  },
  addTank: () => {
    state.catalogReturnTo = "tanks";
    state.vehicleView = "catalog";
    showPage("vehicles");
  },
  openGraphics: () => {
    showPage("shadows");
    const target = $("btnPresetMods");
    target?.scrollIntoView?.({ block: "nearest" });
    target?.focus?.();
  },
  openCamos: () => showPage("camos", { focusBack: true }),
  openAttachments: () => showPage("attachments", { focusBack: true }),
  openReplays: () => {
    showPage("replays");
    $("chkReplayCamEnabled")?.focus?.();
  },
  setup: () => runSetupSteps(),
};

function bindApplyArea() {
  $("activityNotifBadge")?.addEventListener("click", () => setDrawerOpen(true));
  $("btnReviewApply").addEventListener("click", () => {
    $("applyDetailsDialog").close();
    applyToGame();
  });
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape" || event.defaultPrevented || state.drawerCollapsed
        || !$("toolsMenu").hidden || document.querySelector("dialog[open]")) return;
    setDrawerOpen(false);
    $("btnToggleDrawer").focus();
  });
  $("verifyApply").addEventListener("click", () => {
    if (state.gameRunning !== false || state.jobRunning) return;
    $("verifyDialog").close();
    applyToGame();
  });
  for (const id of ["applyHero", "applyBar"]) {
    $(id).addEventListener("click", (event) => {
      const button = event.target.closest("[data-apply-action]");
      if (button && !button.disabled) APPLY_ACTIONS[button.dataset.applyAction]?.();
    });
  }
}

// The first-start button: runs the recommended setup steps one after another.
// It stops at the first failure, and it never starts the same step twice: a step that still shows as needed after it
// finished stops the loop with a message instead of repeating.
const doneWaiters = [];
const waitForJobDone = () => new Promise((resolve) => doneWaiters.push(resolve));
export function resolveDoneWaiters(outcome) {
  doneWaiters.splice(0).forEach((resolve) => resolve(outcome));
}

const MAX_SETUP_STEPS = 6;

// Returns why it stopped ("done" when nothing is left), and leaves a message in state.setupNote when the user needs to know.
export async function runSetupSteps() {
  if (state.setupRunning || state.jobRunning) return "busy";
  state.setupRunning = true;
  state.setupNote = "";
  const ran = new Set();
  const stop = (reason, note = "") => {
    state.setupNote = note;
    if (note) toast(note, "warn");
    return reason;
  };
  try {
    for (let step = 0; step < MAX_SETUP_STEPS; step += 1) {
      await loadSetup();
      if (state.setupError) return stop("check-failed", "Couldn't check this PC, so setup stopped.");
      const next = pendingSetupSteps(state.setup)[0];
      if (!next) {
        const stuck = (state.setup?.items || []).find((i) => i.state === "action" && i.blocked);
        return stuck ? stop("blocked", `${stuck.title} can't be installed yet. ${stuck.blocked}`) : "done";
      }
      if (ran.has(next.action)) {
        return stop("stuck", `${next.title} finished, but it still shows as missing. Restart the app, then check again.`);
      }
      ran.add(next.action);
      const finished = waitForJobDone();
      if (!(await triggerAction("/api/setup/run", { action: next.action }, next.action_label || "Setup"))) {
        doneWaiters.splice(0);
        return stop("not-started");
      }
      const outcome = await finished;
      if (!outcome || outcome.ok === false) {
        return stop("failed", outcome?.cancelled ? "Setup was canceled."
          : `${next.title} didn't finish. The log has the details.`);
      }
    }
    return stop("too-many", "Setup stopped after too many steps. Check this PC again.");
  } finally {
    state.setupRunning = false;
    loadSetup();
  }
}

export function bindShell() {
  bindTabs();
  bindToolsMenu();
  bindApplyArea();
}
