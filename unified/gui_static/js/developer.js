import { $, escapeHtml, state, toast } from "./state.js";
import { apiFetch } from "./api.js";
import { copyText } from "./context_menu.js";
import { clearInspector } from "./inspector.js";
import { renderReplayModes, resetReplayTools } from "./replays.js";
import { showPage } from "./shell.js";

// Strictly read-only Development workspace (Developer mode only).
// Organizes tasks by plain-English area and current state instead of 1.x milestone numbers.

let generation = 0;
let timer;
let latestSnapshot = null;
let lastSnapshotAt = null;
let selectedTaskId = "";
let activeView = "roadmap";
let taskFilter = "now";
let phaseFilter = "";
let taskQuery = "";

const UNFINISHED = new Set(["In progress", "Testing", "Blocked", "Paused"]);

export const AREA_ORDER = [
  "Garage & UI",
  "Graphics & Effects",
  "Textures",
  "Performance",
  "Camera Studio",
  "App & Tools",
];

const PREFIX_AREA = [
  [/^(GAR|GUI)-/i, "Garage & UI"],
  [/^(SHD|GFX|SSR|WTR|ENV)-/i, "Graphics & Effects"],
  [/^TEX-/i, "Textures"],
  [/^(CPU|GPU|PERF)-/i, "Performance"],
  [/^CAM-/i, "Camera Studio"],
  [/^(REL|DEV|QA|MAINT|AUD|MCP|OVH)-/i, "App & Tools"],
];

export function taskArea(task) {
  const id = String(task?.id || "");
  for (const [re, area] of PREFIX_AREA) {
    if (re.test(id)) return area;
  }
  const p = String(task?.phase || "").toLowerCase();
  if (/garage|interface|ui/.test(p)) return "Garage & UI";
  if (/texture/.test(p)) return "Textures";
  if (/perf|cpu|gpu/.test(p)) return "Performance";
  if (/camera|replay/.test(p)) return "Camera Studio";
  if (/graphic|world|environment|shadow|ssr|water/.test(p)) return "Graphics & Effects";
  return "App & Tools";
}

export function parseTaskTitle(rawTitle) {
  const raw = String(rawTitle || "").trim();
  const m = /^\[(SUPERSEDED|FAILED|REJECTED)\]\s*(.*)$/i.exec(raw);
  if (!m) return { title: raw, tag: "" };
  return { title: m[2].trim() || raw, tag: m[1].toLowerCase() };
}

export function taskBucket(task) {
  const s = String(task?.status || "Planned");
  const { tag } = parseTaskTitle(task?.title);
  if (s === "In progress" || s === "Blocked") return "working";
  if (s === "Testing") return "testing";
  if (s === "Completed") return "done";
  if (s === "Paused") return tag ? "archived" : "parked";
  return "planned";
}

function humanOutcome(raw) {
  const s = String(raw || "").trim();
  if (!s) return "";
  return s.replace(/_/g, " ").replace(/^\w/, (c) => c.toUpperCase());
}

export function summarizeBoardSnapshot(snapshot) {
  const tasks = Array.isArray(snapshot?.tasks) ? snapshot.tasks : [];
  const milestones = new Map();
  const areas = new Map(AREA_ORDER.map((area) => [
    area,
    { area, total: 0, working: 0, testing: 0, planned: 0, parked: 0, done: 0, archived: 0 },
  ]));
  const counts = { working: 0, testing: 0, planned: 0, parked: 0, done: 0, archived: 0 };

  for (const t of tasks) {
    const phase = t.phase || "Unassigned";
    if (!milestones.has(phase)) {
      milestones.set(phase, { phase, total: 0, completed: 0, active: 0, blocked: 0, testing: 0, paused: 0, planned: 0 });
    }
    const m = milestones.get(phase);
    m.total += 1;
    const s = String(t.status || "Planned");
    if (s === "Completed") m.completed += 1;
    else if (s === "In progress") m.active += 1;
    else if (s === "Testing") m.testing += 1;
    else if (s === "Blocked") m.blocked += 1;
    else if (s === "Paused") m.paused += 1;
    else m.planned += 1;

    const bucket = taskBucket(t);
    counts[bucket] += 1;
    const area = taskArea(t);
    const a = areas.get(area);
    a.total += 1;
    a[bucket] += 1;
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
    areas: [...areas.values()].filter((a) => a.total > 0),
    counts,
    activeCount: tasks.filter((t) => UNFINISHED.has(t.status)).length,
    completedCount: counts.done,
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
  if (!raw) return "";
  const low = raw.toLowerCase();
  const cls = /fail|reject|broken|regress/.test(low) ? "pill-red"
    : /partial|mixed|inconclusive|pending/.test(low) ? "pill-amber"
    : "pill-green";
  return `<span class="pill-badge ${cls}">${escapeHtml(humanOutcome(raw))}</span>`;
}

function statusBadge(task) {
  const status = typeof task === "string" ? task : task?.status;
  const tag = typeof task === "object" ? parseTaskTitle(task?.title).tag : "";
  if (tag === "rejected") return '<span class="pill-badge pill-red">Rejected</span>';
  if (tag === "failed") return '<span class="pill-badge pill-red">Failed</span>';
  if (tag === "superseded") return '<span class="pill-badge pill-neutral">Superseded</span>';
  if (status === "Completed") return '<span class="pill-badge pill-green">Done</span>';
  if (status === "In progress") return '<span class="pill-badge pill-blue">Working</span>';
  if (status === "Blocked") return '<span class="pill-badge pill-red">Blocked</span>';
  if (status === "Testing") return '<span class="pill-badge pill-amber">Needs test</span>';
  if (status === "Paused") return '<span class="pill-badge pill-neutral">Parked</span>';
  if (status === "Research") return '<span class="pill-badge pill-blue">Experiment</span>';
  return '<span class="pill-badge pill-neutral">Next up</span>';
}

function checkStats(task) {
  const entries = task?.checks && typeof task.checks === "object" ? Object.entries(task.checks) : [];
  if (!entries.length) return { entries, done: 0, total: 0 };
  return { entries, done: entries.filter(([, ok]) => ok).length, total: entries.length };
}

function renderTaskDetail(task) {
  const el = $("devTaskDetail");
  if (!el) return;
  if (!task) {
    el.innerHTML = '<p class="muted">Pick a task on the left to see its checklist, notes, and test results.</p>';
    return;
  }
  const { title } = parseTaskTitle(task.title);
  const { entries: checks, done, total } = checkStats(task);
  const evKind = classifyEvidenceKind(task.evidence);
  const evBadge = evKind === "preview"
    ? '<span class="pill-badge pill-amber">Preview / offline only</span>'
    : evKind === "gameplay"
      ? '<span class="pill-badge pill-green">Live game</span>'
      : "";
  const updated = task.updated ? String(task.updated).slice(0, 10) : "";

  const prevTechOpen = el.dataset?.taskId === task.id && Boolean(el.querySelector?.(".dev-tech-details")?.open);
  if (el.dataset) el.dataset.taskId = task.id;
  el.innerHTML = `
    <div class="dev-detail-head">
      <div>
        <span class="dev-detail-kicker">${escapeHtml(taskArea(task))} · <span class="mono">${escapeHtml(task.id)}</span></span>
        <h3>${escapeHtml(title)}</h3>
      </div>
      <div class="dev-badges"><button type="button" class="btn btn-ghost btn-xs" data-copy-task-id="${escapeHtml(task.id)}" title="Copy task ID">Copy ID</button> ${statusBadge(task)} ${outcomeBadge(task)}</div>
    </div>
    <dl class="dev-meta-grid">
      <div><dt>Area</dt><dd>${escapeHtml(taskArea(task))}</dd></div>
      <div><dt>Worked on by</dt><dd>${escapeHtml(task.owner || "Unassigned")}</dd></div>
      <div><dt>Depends on</dt><dd>${escapeHtml(task.dependencies || "Nothing")}</dd></div>
      ${updated ? `<div><dt>Last updated</dt><dd>${escapeHtml(updated)}</dd></div>` : ""}
    </dl>
    ${task.details ? `<section><h4>About</h4><p>${escapeHtml(task.details)}</p></section>` : ""}
    ${total ? `<section>
      <h4>Checklist (${done}/${total})</h4>
      <div class="progress-bar dev-check-bar"><div class="progress-fill" style="width:${Math.round((done / total) * 100)}%"></div></div>
      <ul class="dev-checks">${checks.map(([label, ok]) => `<li class="${ok ? "is-done" : ""}">${ok ? "✓" : "○"} ${escapeHtml(label)}</li>`).join("")}</ul>
    </section>` : ""}
    ${task.note ? `<section><h4>Latest note</h4><p>${escapeHtml(task.note)}</p></section>` : ""}
    ${task.evidence ? `<section><h4>Proof / result ${evBadge}</h4><p class="dev-evidence-text">${escapeHtml(task.evidence)}</p></section>` : ""}
    <details class="dev-tech-details"${prevTechOpen ? " open" : ""}>
      <summary>Technical details</summary>
      <dl class="dev-meta-grid">
        <div><dt>ID</dt><dd class="mono">${escapeHtml(task.id)}</dd></div>
        <div><dt>Revision</dt><dd>${escapeHtml(task.revision ?? "—")}</dd></div>
        <div><dt>Lane</dt><dd>${escapeHtml(task.lane || "—")}</dd></div>
        <div><dt>Board group</dt><dd>${escapeHtml(task.phase || "—")}</dd></div>
      </dl>
    </details>
  `;
}

function taskRowHtml(t) {
  const { title } = parseTaskTitle(t.title);
  const { done, total } = checkStats(t);
  const selected = t.id === selectedTaskId;
  const metaParts = [taskArea(t), t.id];
  if (total) metaParts.push(`${done}/${total} checks`);
  if (t.owner) metaParts.push(t.owner);
  return `<button type="button" class="dev-task-row ${selected ? "is-selected" : ""}" data-dev-task="${escapeHtml(t.id)}" aria-pressed="${selected}">
    <div class="dev-task-row-top">
      <span class="dev-task-title">${escapeHtml(title)}</span>
      ${statusBadge(t)}
    </div>
    <small class="dev-task-meta muted">${escapeHtml(metaParts.join(" · "))}</small>
  </button>`;
}

const GROUP_SECTIONS = [
  ["working", "Working on"],
  ["testing", "Needs testing"],
  ["planned", "Next up"],
  ["parked", "Parked ideas"],
  ["done", "Done"],
  ["archived", "Rejected & old"],
];

function renderDevelopmentWorkspace() {
  const root = $("monitorTasks");
  if (!root || !latestSnapshot) return;
  const summary = summarizeBoardSnapshot(latestSnapshot);
  const c = summary.counts;

  document.querySelectorAll("[data-dev-view]").forEach((btn) => {
    const active = btn.dataset.devView === activeView;
    btn.classList.toggle("active", active);
    btn.setAttribute("aria-selected", String(active));
    btn.tabIndex = active ? 0 : -1;
  });

  const parts = [];
  if (c.working) parts.push(`${c.working} working`);
  if (c.testing) parts.push(`${c.testing} to test`);
  if (c.planned) parts.push(`${c.planned} next up`);
  parts.push(`${c.done} done`);
  $("monitorStatus").textContent = parts.join(" · ");
  if ($("devSnapshotTime")) {
    $("devSnapshotTime").textContent = lastSnapshotAt
      ? `Updated ${lastSnapshotAt.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}`
      : "";
  }

  const activeEl = document.activeElement;
  const focusedArea = activeEl?.dataset?.devPhase || null;
  const focusedTask = activeEl?.dataset?.devTask || null;
  const milestonesEl = $("devMilestones");
  if (milestonesEl) {
    milestonesEl.hidden = activeView !== "roadmap";
    if (!milestonesEl.hidden) {
      if (phaseFilter && !summary.areas.some((a) => a.area === phaseFilter)) phaseFilter = "";
      milestonesEl.innerHTML = summary.areas.map((a) => {
        const liveTotal = a.done + a.working + a.testing + a.planned;
        const pct = liveTotal ? Math.round((a.done / liveTotal) * 100) : 0;
        const selected = phaseFilter === a.area;
        const sub = [];
        if (a.working) sub.push(`${a.working} working`);
        if (a.testing) sub.push(`${a.testing} test`);
        if (a.planned) sub.push(`${a.planned} next`);
        if (!sub.length && a.parked) sub.push(`${a.parked} parked`);
        if (!sub.length) sub.push("Up to date");
        return `<button type="button" class="dev-milestone-card ${selected ? "is-selected" : ""}" data-dev-phase="${escapeHtml(a.area)}" aria-pressed="${selected}">
          <div class="dev-milestone-top"><strong>${escapeHtml(a.area)}</strong><span>${a.done} done</span></div>
          <div class="progress-bar"><div class="progress-fill" style="width:${pct}%"></div></div>
          <small class="muted">${escapeHtml(sub.join(" · "))}</small>
        </button>`;
      }).join("") || '<p class="muted">No tasks loaded.</p>';
      if (focusedArea) {
        milestonesEl.querySelector(`[data-dev-phase="${CSS.escape(focusedArea)}"]`)?.focus({ preventScroll: true });
      }
    }
  }

  const filterBar = $("devTaskControls");
  if (filterBar) filterBar.hidden = activeView !== "roadmap";

  if (activeView === "roadmap") {
    const needle = taskQuery.trim().toLowerCase();
    const filtered = summary.tasks.filter((t) => {
      if (phaseFilter && taskArea(t) !== phaseFilter) return false;
      const b = taskBucket(t);
      if (taskFilter === "now" && b !== "working" && b !== "testing" && b !== "planned") return false;
      if (taskFilter === "working" && b !== "working") return false;
      if (taskFilter === "testing" && b !== "testing") return false;
      if (taskFilter === "planned" && b !== "planned") return false;
      if (taskFilter === "parked" && b !== "parked") return false;
      if (taskFilter === "completed" && b !== "done") return false;
      if (taskFilter === "archived" && b !== "archived") return false;
      if (needle && !`${t.id} ${t.title} ${t.owner || ""} ${taskArea(t)} ${t.note || ""}`.toLowerCase().includes(needle)) return false;
      return true;
    });

    if (!filtered.some((t) => t.id === selectedTaskId)) selectedTaskId = filtered[0]?.id || "";
    const selected = filtered.find((t) => t.id === selectedTaskId) || null;
    const scrolled = root.querySelector(".dev-task-list")?.scrollTop || 0;

    let listHtml = "";
    if (!filtered.length) {
      listHtml = `<p class="muted">Nothing here right now.${phaseFilter ? ` Try clearing the ${escapeHtml(phaseFilter)} filter.` : ""}</p>`;
    } else if (taskFilter === "now" || taskFilter === "all") {
      const grouped = new Map(GROUP_SECTIONS.map(([k]) => [k, []]));
      for (const t of filtered) grouped.get(taskBucket(t)).push(t);
      listHtml = GROUP_SECTIONS.map(([key, label]) => {
        const items = grouped.get(key);
        if (!items.length) return "";
        return `<div class="dev-group-head"><span>${escapeHtml(label)}</span><span class="muted">${items.length}</span></div>${items.map(taskRowHtml).join("")}`;
      }).join("");
    } else {
      listHtml = filtered.map(taskRowHtml).join("");
    }

    root.innerHTML = `<div class="dev-split">
      <div class="dev-task-list">
        ${phaseFilter ? `<div class="dev-area-clear"><span class="muted">Showing <strong>${escapeHtml(phaseFilter)}</strong></span><button type="button" class="link-button" data-dev-clear-area="1">Show all areas</button></div>` : ""}
        ${listHtml}
      </div>
      <aside class="dev-task-detail card" id="devTaskDetail" aria-label="Task details"></aside>
    </div>`;
    const list = root.querySelector(".dev-task-list");
    if (list) list.scrollTop = scrolled;
    renderTaskDetail(selected);
    if (focusedTask) {
      root.querySelector(`[data-dev-task="${CSS.escape(focusedTask)}"]`)?.focus({ preventScroll: true });
    }
  } else if (activeView === "research") {
    const items = summary.research.filter((r) => {
      const tag = parseTaskTitle(r.title).tag;
      return tag !== "superseded" && tag !== "rejected";
    });
    root.innerHTML = `<div class="dev-list">${items.map((r) => `
      <article class="card dev-entry-card">
        <div class="dev-task-row-top"><strong>${escapeHtml(r.id || r.name || "Experiment")}</strong><div class="dev-badges">${statusBadge(r)}${outcomeBadge(r)}</div></div>
        <h4>${escapeHtml(parseTaskTitle(r.title || r.name || "").title)}</h4>
        ${r.summary || r.evidence || r.note ? `<p>${escapeHtml(r.summary || r.evidence || r.note)}</p>` : ""}
      </article>`).join("") || '<p class="muted">No active experiments.</p>'}</div>`;
  } else if (activeView === "benchmarks") {
    root.innerHTML = `<div class="dev-list">${summary.benchmarks.map((b) => {
      const envKind = classifyEvidenceKind(b.environment || b.suite || b.note || b.conditions);
      const badge = envKind === "gameplay" ? '<span class="pill-badge pill-green">Live game</span>' : '<span class="pill-badge pill-amber">Offline / saved frames</span>';
      const metrics = b.metrics && typeof b.metrics === "object"
        ? Object.entries(b.metrics).map(([k, v]) => `<tr><th scope="row">${escapeHtml(k)}</th><td>${escapeHtml(typeof v === "object" ? JSON.stringify(v) : v)}</td></tr>`).join("")
        : "";
      return `<article class="card dev-entry-card">
        <div class="dev-task-row-top"><strong>${escapeHtml(b.suite || b.id || "Benchmark")}</strong>${badge}</div>
        <p class="muted">Task ${escapeHtml(b.task_id || b.id || "—")} · ${escapeHtml(b.conditions || b.environment || "Saved frames")}</p>
        ${metrics ? `<table class="check-table"><tbody>${metrics}</tbody></table>` : ""}
      </article>`;
    }).join("") || '<p class="muted">No benchmark runs recorded.</p>'}</div>`;
  } else {
    const updates = summary.handoffs.filter((h) => !parseTaskTitle(h.title).tag).slice(0, 40);
    root.innerHTML = `<div class="dev-list">${updates.map((h) => `
      <article class="card dev-entry-card">
        <div class="dev-task-row-top"><strong>${escapeHtml(parseTaskTitle(h.title).title || h.id || "Update")}</strong>${statusBadge(h)}</div>
        <p>${escapeHtml(h.note || h.handoff || "")}</p>
        <small class="muted">${escapeHtml(h.id || "")}${h.owner ? ` · ${escapeHtml(h.owner)}` : ""}${h.updated ? ` · ${escapeHtml(String(h.updated).slice(0, 10))}` : ""}</small>
      </article>`).join("") || '<p class="muted">No recent updates.</p>'}</div>`;
  }
}

function detachEngineering() {
  clearTimeout(timer);
  latestSnapshot = null;
  lastSnapshotAt = null;
  selectedTaskId = "";
  phaseFilter = "";
  if ($("devSnapshotTime")) $("devSnapshotTime").textContent = "";
  state.engineering = false;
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
  $("devTaskDetail")?.addEventListener("click", (e) => {
    const copyBtn = e.target.closest("[data-copy-task-id]");
    if (copyBtn) copyText(copyBtn.dataset.copyTaskId, `Copied ${copyBtn.dataset.copyTaskId}`);
  });
  $("monitorTasks")?.addEventListener("click", (e) => {
    if (e.target.closest("[data-dev-clear-area]")) {
      phaseFilter = "";
      renderDevelopmentWorkspace();
      ($("devMilestones")?.querySelector("[data-dev-phase]") || $("devTaskSearch"))?.focus({ preventScroll: true });
      return;
    }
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
