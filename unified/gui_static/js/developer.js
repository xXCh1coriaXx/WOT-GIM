import { $, escapeHtml, state, toast } from "./state.js";
import { apiFetch } from "./api.js";
import { clearInspector } from "./inspector.js";
import { renderReplayModes, resetReplayTools } from "./replays.js";
import { showPage } from "./shell.js";

// Checkpoint 4: Strictly read-only Development workspace (Developer mode only).
// Zero board mutations exist in the player app. Separates recorded ownership from live
// presence, completed task status from technical outcome, and previews from gameplay evidence.

let generation = 0;
let timer;
let latestSnapshot = null;
let lastSnapshotAt = null;
let selectedTaskId = "";
let activeView = "roadmap";
let taskFilter = "active";
let phaseFilter = "";
let taskQuery = "";

const UNFINISHED = new Set(["In progress", "Testing", "Blocked", "Paused"]);

export function summarizeBoardSnapshot(snapshot) {
  const tasks = Array.isArray(snapshot?.tasks) ? snapshot.tasks : [];
  const milestones = new Map();
  for (const t of tasks) {
    const phase = t.phase || "Unassigned";
    if (!milestones.has(phase)) milestones.set(phase, { phase, total: 0, completed: 0, active: 0, blocked: 0, testing: 0, paused: 0, planned: 0 });
    const m = milestones.get(phase);
    m.total += 1;
    const s = String(t.status || "Planned");
    if (s === "Completed") m.completed += 1;
    else if (s === "In progress") m.active += 1;
    else if (s === "Testing") m.testing += 1;
    else if (s === "Blocked") m.blocked += 1;
    else if (s === "Paused") m.paused += 1;
    else m.planned += 1;
  }
  const research = Array.isArray(snapshot?.research)
    ? snapshot.research
    : tasks.filter((t) => t.status === "Research" || /research/i.test(t.phase || "") || t.outcome || t.verdict);
  const benchmarks = Array.isArray(snapshot?.benchmarks) ? snapshot.benchmarks : [];
  const handoffs = Array.isArray(snapshot?.handoffs)
    ? snapshot.handoffs
    : tasks.filter((t) => t.note || t.handoff || UNFINISHED.has(t.status))
        .slice()
        .sort((a, b) => String(b.updated || "").localeCompare(String(a.updated || "")));
  return {
    tasks,
    milestones: [...milestones.values()].sort((a, b) => a.phase.localeCompare(b.phase)),
    activeCount: tasks.filter((t) => UNFINISHED.has(t.status)).length,
    completedCount: tasks.filter((t) => t.status === "Completed").length,
    research,
    benchmarks,
    handoffs,
  };
}

export function classifyEvidenceKind(text) {
  const s = String(text || "").toLowerCase();
  if (!s) return "none";
  if (/preview|playwright|mock|synthetic|offline|fixture|scratch|headless/.test(s) && !/live in-game|in-game capture/.test(s)) {
    return "preview";
  }
  if (/live game|in-game|gameplay|real replay/.test(s)) return "gameplay";
  return "recorded";
}

function outcomeBadge(task) {
  const raw = String(task?.outcome || task?.verdict || "").trim();
  if (!raw) return task?.status === "Completed" ? '<span class="pill-badge pill-neutral">Outcome unrecorded</span>' : "";
  const low = raw.toLowerCase();
  const cls = /fail|reject|broken|regress/.test(low) ? "pill-red"
    : /partial|mixed|inconclusive|pending/.test(low) ? "pill-amber"
    : "pill-green";
  return `<span class="pill-badge ${cls}">Outcome: ${escapeHtml(raw)}</span>`;
}

function statusBadge(status) {
  const cls = status === "Completed" ? "pill-green"
    : status === "In progress" ? "pill-blue"
    : status === "Blocked" ? "pill-red"
    : status === "Testing" || status === "Paused" ? "pill-amber"
    : "pill-neutral";
  return `<span class="pill-badge ${cls}">${escapeHtml(status || "Unknown")}</span>`;
}

function renderTaskDetail(task) {
  const el = $("devTaskDetail");
  if (!el) return;
  if (!task) {
    el.innerHTML = '<p class="muted">Select a task to inspect recorded details, checks, evidence, and dependencies.</p>';
    return;
  }
  const checks = task.checks && typeof task.checks === "object" ? Object.entries(task.checks) : [];
  const evKind = classifyEvidenceKind(task.evidence);
  const evBadge = evKind === "preview"
    ? '<span class="pill-badge pill-amber">Preview / offline evidence</span>'
    : evKind === "gameplay"
      ? '<span class="pill-badge pill-green">Recorded gameplay evidence</span>'
      : '<span class="pill-badge pill-neutral">Recorded note</span>';
  el.innerHTML = `
    <div class="dev-detail-head">
      <div>
        <span class="muted">${escapeHtml(task.id)} · Rev ${escapeHtml(task.revision ?? "—")}</span>
        <h3>${escapeHtml(task.title)}</h3>
      </div>
      <div class="dev-badges">${statusBadge(task.status)} ${outcomeBadge(task)}</div>
    </div>
    <dl class="dev-meta-grid">
      <div><dt>Milestone</dt><dd>${escapeHtml(task.phase || "—")}</dd></div>
      <div><dt>Lane</dt><dd>${escapeHtml(task.lane || "—")}</dd></div>
      <div><dt>Recorded owner</dt><dd>${escapeHtml(task.owner || "Unassigned")} <small class="muted">(not live presence)</small></dd></div>
      <div><dt>Dependencies</dt><dd>${escapeHtml(task.dependencies || "None")}</dd></div>
    </dl>
    ${task.details ? `<section><h4>Details</h4><p>${escapeHtml(task.details)}</p></section>` : ""}
    ${checks.length ? `<section><h4>Acceptance checks (${checks.filter(([, ok]) => ok).length}/${checks.length})</h4>
      <ul class="dev-checks">${checks.map(([label, ok]) => `<li class="${ok ? "is-done" : ""}">${ok ? "✓" : "○"} ${escapeHtml(label)}</li>`).join("")}</ul></section>` : ""}
    <section><h4>Evidence ${task.evidence ? evBadge : ""}</h4><p>${task.evidence ? escapeHtml(task.evidence) : '<span class="muted">No evidence recorded.</span>'}</p></section>
    ${task.note ? `<section><h4>Latest handoff note</h4><p>${escapeHtml(task.note)}</p></section>` : ""}
    <p class="muted dev-readonly-foot">Read-only view. All board changes are managed through the wot_gim MCP.</p>
  `;
}

function renderDevelopmentWorkspace() {
  const root = $("monitorTasks");
  if (!root || !latestSnapshot) return;
  const summary = summarizeBoardSnapshot(latestSnapshot);

  document.querySelectorAll("[data-dev-view]").forEach((btn) => {
    const active = btn.dataset.devView === activeView;
    btn.classList.toggle("active", active);
    btn.setAttribute("aria-selected", String(active));
    btn.tabIndex = active ? 0 : -1;
  });

  $("monitorStatus").textContent = `Read-only · ${summary.tasks.length} tasks · ${summary.activeCount} active/unfinished · ${summary.completedCount} completed`;
  if ($("devSnapshotTime")) {
    $("devSnapshotTime").textContent = lastSnapshotAt
      ? `Updated ${lastSnapshotAt.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" })}`
      : "";
  }

  const activeEl = document.activeElement;
  const focusedPhase = activeEl?.dataset?.devPhase || null;
  const focusedTask = activeEl?.dataset?.devTask || null;
  const milestonesEl = $("devMilestones");
  if (milestonesEl) {
    milestonesEl.hidden = activeView !== "roadmap";
    if (!milestonesEl.hidden) {
      if (phaseFilter && !summary.milestones.some((m) => m.phase === phaseFilter)) phaseFilter = "";
      milestonesEl.innerHTML = summary.milestones.map((m) => {
        const pct = m.total ? Math.round((m.completed / m.total) * 100) : 0;
        const selected = phaseFilter === m.phase;
        return `<button type="button" class="dev-milestone-card ${selected ? "is-selected" : ""}" data-dev-phase="${escapeHtml(m.phase)}" aria-pressed="${selected}">
          <div class="dev-milestone-top"><strong>${escapeHtml(m.phase)}</strong><span>${m.completed}/${m.total}</span></div>
          <div class="progress-bar"><div class="progress-fill" style="width:${pct}%"></div></div>
          <small class="muted">${m.active} active · ${m.testing} testing · ${m.blocked} blocked · ${m.paused} paused</small>
        </button>`;
      }).join("") || '<p class="muted">No milestones recorded.</p>';
      if (focusedPhase) {
        milestonesEl.querySelector(`[data-dev-phase="${CSS.escape(focusedPhase)}"]`)?.focus({ preventScroll: true });
      }
    }
  }

  const filterBar = $("devTaskControls");
  if (filterBar) filterBar.hidden = activeView !== "roadmap";

  if (activeView === "roadmap") {
    const needle = taskQuery.trim().toLowerCase();
    const filtered = summary.tasks.filter((t) => {
      if (phaseFilter && (t.phase || "Unassigned") !== phaseFilter) return false;
      if (taskFilter === "active" && !UNFINISHED.has(t.status)) return false;
      if (taskFilter === "testing" && t.status !== "Testing") return false;
      if (taskFilter === "blocked" && t.status !== "Blocked") return false;
      if (taskFilter === "paused" && t.status !== "Paused") return false;
      if (taskFilter === "completed" && t.status !== "Completed") return false;
      if (needle && !`${t.id} ${t.title} ${t.owner || ""} ${t.phase || ""}`.toLowerCase().includes(needle)) return false;
      return true;
    });
    if (!filtered.some((t) => t.id === selectedTaskId)) selectedTaskId = filtered[0]?.id || "";
    const selected = filtered.find((t) => t.id === selectedTaskId) || null;
    const scrolled = root.querySelector(".dev-task-list")?.scrollTop || 0; // the 5 s refresh rebuilds the list
    root.innerHTML = `<div class="dev-split">
      <div class="dev-task-list">${filtered.map((t) => `
        <button type="button" class="dev-task-row ${t.id === selectedTaskId ? "is-selected" : ""}" data-dev-task="${escapeHtml(t.id)}" aria-pressed="${t.id === selectedTaskId}">
          <div class="dev-task-row-top"><strong>${escapeHtml(t.id)}</strong>${statusBadge(t.status)}</div>
          <div class="dev-task-title">${escapeHtml(t.title)}</div>
          <small class="muted">${escapeHtml(t.owner || "Unassigned")} (recorded) · ${escapeHtml(t.phase || "—")}</small>
        </button>`).join("") || '<p class="muted">No tasks match the current filter.</p>'}</div>
      <aside class="dev-task-detail card" id="devTaskDetail" aria-label="Task details"></aside>
    </div>`;
    const list = root.querySelector(".dev-task-list");
    if (list) list.scrollTop = scrolled;
    renderTaskDetail(selected);
    if (focusedTask) {
      root.querySelector(`[data-dev-task="${CSS.escape(focusedTask)}"]`)?.focus({ preventScroll: true });
    }
  } else if (activeView === "research") {
    root.innerHTML = `<div class="dev-list">${summary.research.map((r) => `
      <article class="card dev-entry-card">
        <div class="dev-task-row-top"><strong>${escapeHtml(r.id || r.name || "Research")}</strong><div class="dev-badges">${statusBadge(r.status)}${outcomeBadge(r)}</div></div>
        <h4>${escapeHtml(r.title || r.name || "")}</h4>
        ${r.summary || r.evidence || r.note ? `<p>${escapeHtml(r.summary || r.evidence || r.note)}</p>` : ""}
      </article>`).join("") || '<p class="muted">No research records reported by the connector.</p>'}</div>`;
  } else if (activeView === "benchmarks") {
    root.innerHTML = `<div class="dev-list">${summary.benchmarks.map((b) => {
      const envKind = classifyEvidenceKind(b.environment || b.suite || b.note || b.conditions);
      const badge = envKind === "gameplay" ? '<span class="pill-badge pill-green">Gameplay</span>' : '<span class="pill-badge pill-amber">Offline / benchmark</span>';
      const metrics = b.metrics && typeof b.metrics === "object"
        ? Object.entries(b.metrics).map(([k, v]) => `<tr><th scope="row">${escapeHtml(k)}</th><td>${escapeHtml(typeof v === "object" ? JSON.stringify(v) : v)}</td></tr>`).join("")
        : "";
      return `<article class="card dev-entry-card">
        <div class="dev-task-row-top"><strong>${escapeHtml(b.suite || b.id || "Benchmark")}</strong>${badge}</div>
        <p class="muted">Task: ${escapeHtml(b.task_id || b.id || "—")} · Commit: ${escapeHtml(b.git_sha || b.commit || "—")} · Conditions: ${escapeHtml(b.conditions || b.environment || "Not recorded")}</p>
        ${metrics ? `<table class="check-table"><tbody>${metrics}</tbody></table>` : ""}
      </article>`;
    }).join("") || '<p class="muted">No recorded benchmark runs returned by the connector.</p>'}</div>`;
  } else {
    root.innerHTML = `<div class="dev-list">${summary.handoffs.slice(0, 40).map((h) => `
      <article class="card dev-entry-card">
        <div class="dev-task-row-top"><strong>${escapeHtml(h.id || "Activity")}</strong>${statusBadge(h.status)}</div>
        <p>${escapeHtml(h.note || h.handoff || h.title || "")}</p>
        <small class="muted">Recorded owner: ${escapeHtml(h.owner || "—")} · Updated: ${escapeHtml(h.updated || "—")}</small>
      </article>`).join("") || '<p class="muted">No recent activity or handoffs recorded.</p>'}</div>`;
  }
}

function detachEngineering() {
  clearTimeout(timer);
  latestSnapshot = null;
  lastSnapshotAt = null;
  selectedTaskId = "";
  phaseFilter = "";
  if ($("devSnapshotTime")) $("devSnapshotTime").textContent = "";
  state.engineering = state.replayFsr = false;
  if (state.replayLab) delete state.replayLab.fsr_replay;
  renderReplayModes();
  $("monitorTasks")?.replaceChildren();
  $("devMilestones")?.replaceChildren();
  if ($("monitorStatus")) $("monitorStatus").textContent = "Development monitor offline. No connected workspace.";
}

// Read-only board view. Never sends mutating requests or loads private editors.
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
    latestSnapshot = snapshot;
    lastSnapshotAt = new Date();
    renderDevelopmentWorkspace();
  } catch {
    if (epoch === generation) detachEngineering();
  } finally {
    clearTimeout(timer);
    timer = null;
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
  $("cfgDeveloperMode").addEventListener("change", (event) => setDeveloperMode(event.target.checked));
  $("devSubNav")?.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-dev-view]");
    if (!btn) return;
    activeView = btn.dataset.devView;
    renderDevelopmentWorkspace();
  });
  $("devSubNav")?.addEventListener("keydown", (e) => {
    const tabs = [...($("devSubNav")?.querySelectorAll("[data-dev-view]") || [])];
    const index = tabs.indexOf(document.activeElement);
    if (index < 0 || !tabs.length) return;
    const next = {
      ArrowRight: (index + 1) % tabs.length,
      ArrowDown: (index + 1) % tabs.length,
      ArrowLeft: (index + tabs.length - 1) % tabs.length,
      ArrowUp: (index + tabs.length - 1) % tabs.length,
      Home: 0,
      End: tabs.length - 1,
    }[e.key];
    if (next === undefined) return;
    e.preventDefault();
    activeView = tabs[next].dataset.devView;
    renderDevelopmentWorkspace();
    tabs[next].focus();
  });
  $("devMilestones")?.addEventListener("click", (e) => {
    const card = e.target.closest("[data-dev-phase]");
    if (!card) return;
    const phase = card.dataset.devPhase;
    phaseFilter = phaseFilter === phase ? "" : phase;
    renderDevelopmentWorkspace();
  });
  $("devTaskFilter")?.addEventListener("change", (e) => {
    taskFilter = e.target.value;
    renderDevelopmentWorkspace();
  });
  $("devTaskSearch")?.addEventListener("input", (e) => {
    taskQuery = e.target.value;
    renderDevelopmentWorkspace();
  });
  $("monitorTasks")?.addEventListener("click", (e) => {
    const row = e.target.closest("[data-dev-task]");
    if (!row) return;
    selectedTaskId = row.dataset.devTask;
    renderDevelopmentWorkspace();
  });
  $("btnDevRefresh")?.addEventListener("click", () => {
    clearTimeout(timer);
    timer = null;
    if (state.developerMode) checkEngineering(generation);
  });
}

export async function setDeveloperMode(enabled) {
  state.modeSaving = true;
  $("cfgDeveloperMode").disabled = true;
  try {
    const result = await apiFetch("/api/developer-mode", { method: "POST", body: { enabled } });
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
