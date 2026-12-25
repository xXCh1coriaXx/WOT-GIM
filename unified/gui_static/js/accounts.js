import { playNotificationChime } from "./audio.js";
import { $, escapeHtml, state, toast } from "./state.js";
import { apiFetch } from "./api.js";
import { commitSavedConfig, computeConfigDiff, renderAll } from "./core.js";
import { showPage } from "./shell.js";
import { loadCatalog, switchVehicleView } from "./vehicles.js";

// Checkpoint 3 UI module: EU account inventory switching, one-time discovery prompt,
// post-baseline vehicle observation banner, automation mode controls, and Activity centre.

const MODE_LABELS = { manual: "Manual apply", prepare: "Prepares builds", auto: "Auto install" };
let accountsSeq = 0;
let automationSeq = 0;

export function activeAccountRecord() {
  const accounts = state.accounts?.accounts || [];
  return accounts.find((a) => a.active) || accounts.find((a) => a.account_id === state.accounts?.active_account_id) || null;
}

export function automationPrefs(cfg = state.draft || state.config) {
  const raw = cfg?.automation || {};
  return {
    mode: ["manual", "prepare", "auto"].includes(raw.mode) ? raw.mode : "manual",
    new_vehicle_policy: ["ask", "enable", "skip"].includes(raw.new_vehicle_policy) ? raw.new_vehicle_policy : "ask",
    notifications: raw.notifications !== false,
  };
}

function formatAge(ts) {
  const n = Number(ts);
  if (!Number.isFinite(n) || n <= 0) return "";
  try {
    return new Date(n * 1000).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
  } catch {
    return "";
  }
}

function applyConfigUpdatePreservingDraft(res) {
  if (!res?.config) return;
  const pending = computeConfigDiff(state.savedConfig, state.draft);
  commitSavedConfig(res.config, res.revision, null, pending);
  renderAll();
}

export async function syncAccounts({ notify = false } = {}) {
  const btn = $("btnSyncAccounts");
  if (btn) btn.disabled = true;
  const seq = ++accountsSeq;
  try {
    const res = await apiFetch("/api/accounts/sync", { method: "POST", body: {} });
    if (seq !== accountsSeq) return;
    state.accounts = res.accounts;
    state.accountsLoaded = true;
    applyConfigUpdatePreservingDraft(res);
    if (res.automation_job?.id) await loadAutomation();
    renderAccountsUI();
    if (notify) {
      const id = res.accounts?.identity;
      if (res.accounts?.snapshot_status === "corrupt") {
        toast("Garage snapshot is unreadable. Previous account data was kept.", "warn");
      } else if (id?.reliable) {
        const added = (res.newly_seen || []).length;
        toast(added ? `Synced EU Garage · ${added} newly seen.` : "Synced EU Garage.", "ok");
      } else if (id?.reason) {
        toast(id.reason, "warn");
      } else {
        toast("No EU Garage snapshot found yet.", "warn");
      }
    }
  } catch (err) {
    if (seq === accountsSeq) {
      state.accountsLoaded = true;
      renderAccountsUI();
      if (notify) toast(`Could not sync Garage: ${err.message}`, "err");
    }
  } finally {
    if (btn) btn.disabled = false;
  }
}

export async function selectAccount(accountId) {
  if (!accountId) return;
  const seq = ++accountsSeq;
  try {
    const res = await apiFetch("/api/accounts/select", { method: "POST", body: { account_id: accountId } });
    if (seq !== accountsSeq) return;
    state.accounts = res.accounts;
    state.accountsLoaded = true;
    renderAccountsUI();
    // Switching accounts updates ownership views ONLY; never touches config or triggers a rebuild.
    renderAll();
  } catch (err) {
    if (seq === accountsSeq) toast(`Could not switch account: ${err.message}`, "err");
  }
}

export async function loadAutomation() {
  const seq = ++automationSeq;
  try {
    const automation = await apiFetch("/api/automation");
    if (seq !== automationSeq) return;
    state.automation = automation;
  } catch {
    if (seq !== automationSeq) return;
    state.automation = null;
  }
  renderActivityCentre();
  renderAutomationSettings();
}

const DISCOVERY_BUTTON_IDS = [
  "btnDiscoveryReview",
  "btnDiscoveryEnable",
  "btnDiscoverySkip",
  "btnNewVehReview",
  "btnNewVehEnable",
  "btnNewVehSkip",
];
let discoveryBusy = false;

export async function acknowledgeDiscovery(choice, vehicleDirs = null) {
  if (discoveryBusy) return;
  const acc = activeAccountRecord();
  const prompt = state.accounts?.discovery_prompt;
  const accountId = prompt?.account_id || acc?.account_id || "";
  if (!accountId) return;
  discoveryBusy = true;
  for (const id of DISCOVERY_BUTTON_IDS) {
    const btn = $(id);
    if (btn) btn.disabled = true;
  }
  const seq = ++accountsSeq;
  try {
    const body = { account_id: accountId, choice };
    if (Array.isArray(vehicleDirs)) body.vehicle_dirs = vehicleDirs;
    const res = await apiFetch("/api/accounts/discovery", { method: "POST", body });
    if (seq !== accountsSeq) return;
    state.accounts = res.accounts;
    state.accountsLoaded = true;
    applyConfigUpdatePreservingDraft(res);
    if (res.automation_job?.id) await loadAutomation();
    renderAccountsUI();
    if (choice === "enable") {
      const n = (res.added_tank_keys || []).length;
      const mode = automationPrefs(state.savedConfig).mode;
      if (n > 0) {
        toast(
          mode === "manual"
            ? `Added ${n} ${n === 1 ? "vehicle" : "vehicles"}. Apply to game when ready.`
            : `Added ${n} ${n === 1 ? "vehicle" : "vehicles"}. Background processing updated.`,
          "ok",
        );
      } else {
        toast("No new eligible vehicles to add. Existing choices were kept.", "ok");
      }
    } else if (choice === "skip") {
      toast(vehicleDirs ? "Skipped and kept excluded." : "Baseline saved. You won't be asked again for this account.", "ok");
    } else if (choice === "review") {
      state.catalogReturnTo = "tanks";
      state.catalogGarageOnly = true;
      state.vehicleView = "catalog";
      showPage("vehicles");
      if (!state.catalogLoaded) await loadCatalog();
      else switchVehicleView("catalog");
    }
  } catch (err) {
    if (seq !== accountsSeq) return;
    toast(`Could not update discovery choice: ${err.message}`, "err");
  } finally {
    discoveryBusy = false;
    for (const id of DISCOVERY_BUTTON_IDS) {
      const btn = $(id);
      if (btn) btn.disabled = false;
    }
  }
}

export function renderAccountsUI() {
  const bar = $("accountBar");
  const data = state.accounts;
  if (bar) {
    const accounts = data?.accounts || [];
    const active = activeAccountRecord();
    const id = data?.identity || {};
    const status = data?.snapshot_status || "missing";
    const select = $("accountSelect");
    if (select) {
      const sig = JSON.stringify(accounts.map((a) => [a.account_id, a.name, a.vehicle_count, a.active]));
      if (select._sig !== sig) {
        select._sig = sig;
        select.innerHTML = accounts.length
          ? accounts.map((a) => `<option value="${escapeHtml(a.account_id)}">${escapeHtml(a.name)} (EU · ${a.vehicle_count})</option>`).join("")
          : '<option value="">No EU account synced yet</option>';
      }
      select.value = active?.account_id || "";
      select.disabled = accounts.length < 2;
      // An empty picker only repeats what the badge beside it says.
      if (select.parentElement) select.parentElement.hidden = !accounts.length;
    }

    const badge = $("accountIdentityBadge");
    const note = $("accountIdentityNote");
    if (badge && note) {
      if (!data && !state.accountsLoaded) {
        badge.className = "pill-badge pill-neutral";
        badge.textContent = "Checking EU account…";
        note.textContent = "Reading saved Garage snapshot…";
      } else if (status === "corrupt") {
        badge.className = "pill-badge pill-red";
        badge.textContent = "Snapshot invalid";
        note.textContent = "The latest Garage snapshot could not be read. Saved account ownership was kept.";
      } else if (id.status === "unsupported_region") {
        badge.className = "pill-badge pill-red";
        badge.textContent = "Unsupported region";
        note.textContent = id.reason || "Only World of Tanks EU accounts are supported.";
      } else if (active && data?.ownership_state === "known") {
        badge.className = data.snapshot_stale ? "pill-badge pill-amber" : "pill-badge pill-green";
        badge.textContent = data.snapshot_stale ? "EU · Stale snapshot" : "EU · Verified";
        const synced = formatAge(active.snapshot_updated_at || active.last_synced_at);
        note.textContent = `${active.vehicle_count} vehicles tracked${synced ? ` · Snapshot ${synced}` : ""}${data.snapshot_stale && data.snapshot_stale_reason ? ` · ${data.snapshot_stale_reason}` : ""}`;
      } else if (status === "ok" && !id.reliable) {
        badge.className = "pill-badge pill-amber";
        badge.textContent = "Account not recognised";
        note.textContent = "You can still add tanks by hand. Automatic upscaling starts after a Garage sync that names your account.";
      } else {
        badge.className = "pill-badge pill-neutral";
        badge.textContent = "Garage not synced";
        note.textContent = "Open your Garage in World of Tanks once to see which tanks you own. No tank is hidden meanwhile.";
      }
    }
    bar.hidden = false;
  }

  // One-time per-account baseline discovery prompt
  const promptEl = $("discoveryPrompt");
  const prompt = data?.discovery_prompt || null;
  if (promptEl) {
    promptEl.hidden = !prompt;
    if (prompt) {
      $("discoveryTitle").textContent = `Garage snapshot ready for ${prompt.account_name}`;
      const parts = [
        `${prompt.known_count} already in WOT G.I.M.`,
        `${prompt.new_count} previously unseen in this snapshot`,
      ];
      if (prompt.excluded_count > 0) parts.push(`${prompt.excluded_count} manually kept off`);
      $("discoverySummary").textContent = `${parts.join(" · ")}. Existing choices and exclusions stay unchanged. This does not assume purchases.`;
      const list = $("discoveryPreviewList");
      const sample = (prompt.new_vehicles || []).slice(0, 6).map((v) => v.display_name);
      const more = Math.max(0, (prompt.new_vehicles || []).length - sample.length);
      list.textContent = sample.length
        ? `Unseen vehicles: ${sample.join(", ")}${more ? ` and ${more} more` : ""}.`
        : "Every vehicle in this snapshot is already configured or excluded.";
      $("btnDiscoveryEnable").disabled = prompt.new_count === 0;
    }
  }

  // Subsequent newly seen observations (when global policy is Ask)
  const obsEl = $("newVehiclesNotice");
  const obs = data?.new_observations || [];
  if (obsEl) {
    obsEl.hidden = Boolean(prompt) || obs.length === 0;
    if (!obsEl.hidden) {
      const names = obs.slice(0, 5).map((v) => v.display_name);
      const more = Math.max(0, obs.length - names.length);
      $("newVehiclesText").textContent = `${obs.length} newly seen in Garage snapshot: ${names.join(", ")}${more ? ` and ${more} more` : ""}.`;
    }
  }

  // Keep Garage ownership filter disabled/labelled honestly when ownership is unknown
  const ownSel = $("garageOwnership");
  if (ownSel) {
    const known = data?.ownership_state === "known";
    const prev = ownSel.value;
    const html = known
      ? `<option value="">All ownership</option><option value="owned">Owned on active EU account</option><option value="not_owned">Not in active snapshot</option>`
      : `<option value="">Ownership unknown</option>`;
    if (ownSel._html !== html) {
      ownSel._html = html;
      ownSel.innerHTML = html;
      ownSel.value = known && ["", "owned", "not_owned"].includes(prev) ? prev : "";
    }
    ownSel.disabled = !known;
    ownSel.hidden = !known;
  }

  renderAutomationSettings();
}

export function renderAutomationSettings() {
  const modePill = $("activityModeBadge");
  const prefs = automationPrefs();
  if (modePill) modePill.textContent = MODE_LABELS[prefs.mode] || MODE_LABELS.manual;
  const group = $("cfgAutomationMode");
  if (group) {
    for (const input of group.querySelectorAll("input[type=radio]")) {
      input.checked = input.value === prefs.mode;
    }
  }
  const policyEl = $("cfgNewVehiclePolicy");
  if (policyEl) policyEl.value = prefs.new_vehicle_policy;
  const notifEl = $("cfgAutoNotifications");
  if (notifEl) notifEl.checked = prefs.notifications;
  const statusEl = $("automationBaselineNote");
  if (statusEl) {
    const auto = state.automation;
    const notes = [];
    if (prefs.mode === "auto") {
      if (auto && !auto.has_applied_baseline) {
        notes.push("Automatic install needs one manual Apply first to record a safe baseline.");
      } else {
        notes.push("Automatic install only applies eligible new vehicles from your last applied settings.");
      }
      if (auto?.game_running) notes.push("World of Tanks is running — close it, then retry paused jobs.");
      if (auto && auto.client_compatible === false) notes.push("Game version is not compatible — auto install is paused.");
    } else if (prefs.mode === "prepare") {
      notes.push("Builds eligible vehicles in the background without installing them. Click Apply when ready.");
    } else {
      notes.push("Default mode. Nothing builds or installs until you click Apply to game.");
    }
    if (auto?.identity && !auto.identity.reliable) {
      notes.push("Reliable EU account identity is required before automation runs.");
    }
    statusEl.textContent = notes.join(" ");
  }
}

// The same notice several times in a row is one row with a count.
export function groupNotices(notices) {
  const groups = [];
  for (const n of notices) {
    const last = groups[groups.length - 1];
    if (last && last.title === n.title && last.message === n.message) {
      last.count += 1;
      last.read = last.read && n.read;
    } else {
      groups.push({ ...n, count: 1 });
    }
  }
  return groups;
}

export function renderActivityCentre() {
  const auto = state.automation;
  const modePill = $("activityModeBadge");
  if (modePill) modePill.textContent = MODE_LABELS[automationPrefs().mode] || MODE_LABELS.manual;

  const jobs = auto?.jobs || [];
  const notifs = auto?.notifications_list || [];
  const unread = Number(auto?.unread_notifications || 0);
  const countEl = $("activityNotifBadge");
  if (countEl) {
    const attn = jobs.filter((j) => j.status === "paused" || j.status === "failed").length;
    const attention = attn + unread;
    countEl.hidden = attention === 0;
    countEl.textContent = `${attention} ${attention === 1 ? "alert" : "alerts"}`;
    countEl.title = `${attn} job(s) needing attention · ${unread} unread notification(s)`;
  }

  const list = $("activityJobsList");
  if (list) {
    $("activityJobsCol").hidden = !jobs.length;
    if (!jobs.length) {
      list.innerHTML = "";
    } else {
      list.innerHTML = jobs.slice(0, 12).map((j) => {
        const cls = j.status === "done" || j.status === "ready_to_apply" ? "pill-green"
          : j.status === "running" ? "pill-blue"
          : j.status === "failed" ? "pill-red"
          : "pill-amber";
        const label = j.status === "ready_to_apply" ? "Ready for Apply"
          : j.status === "paused" ? "Paused"
          : j.status === "done" ? "Installed"
          : j.status === "failed" ? "Failed"
          : "Running";
        const canRetry = j.status === "paused" || j.status === "failed";
        const canDismiss = j.status !== "running";
        return `<div class="auto-job-row">
          <div class="auto-job-meta">
            <strong>${escapeHtml((j.labels || j.target_tanks || []).join(", ") || "Background job")}</strong>
            <span class="pill-badge ${cls}">${escapeHtml(label)}</span>
            <span class="muted">${escapeHtml(j.mode === "auto" ? "Auto install" : "Prepare")}</span>
          </div>
          ${j.reason ? `<p class="muted auto-job-reason">${escapeHtml(j.reason)}</p>` : ""}
          <div class="action-row">
            ${canRetry ? `<button type="button" class="btn btn-secondary btn-xs" data-auto-retry="${escapeHtml(j.id)}">Retry</button>` : ""}
            ${canDismiss ? `<button type="button" class="btn btn-ghost btn-xs" data-auto-dismiss="${escapeHtml(j.id)}">Dismiss</button>` : ""}
          </div>
        </div>`;
      }).join("");
    }
  }

  const notifList = $("activityNotifsList");
  if (notifList) {
    notifList.innerHTML = notifs.length
      ? groupNotices(notifs).slice(0, 8).map((n) => `<div class="auto-notif-row ${n.read ? "is-read" : ""}"><strong>${escapeHtml(n.title)}${n.count > 1 ? ` <span class="notif-count">×${n.count}</span>` : ""}</strong><span>${escapeHtml(n.message)}</span></div>`).join("")
      : '<p class="muted">No notifications yet.</p>';
  }
}

export function handleAutomationSSE(evName, payload) {
  if (evName === "notification" && payload?.title) {
    playNotificationChime(payload.level || "ok");
    toast(`${payload.title}: ${payload.message || ""}`, payload.level === "err" ? "err" : payload.level === "warn" ? "warn" : "ok");
    loadAutomation();
  } else if (evName === "automation") {
    loadAutomation();
  }
}

export function bindAccountsAndAutomation() {
  $("accountSelect")?.addEventListener("change", (e) => selectAccount(e.target.value));
  $("btnSyncAccounts")?.addEventListener("click", () => syncAccounts({ notify: true }));
  $("btnDiscoveryReview")?.addEventListener("click", () => acknowledgeDiscovery("review"));
  $("btnDiscoveryEnable")?.addEventListener("click", () => acknowledgeDiscovery("enable"));
  $("btnDiscoverySkip")?.addEventListener("click", () => acknowledgeDiscovery("skip"));

  $("btnNewVehReview")?.addEventListener("click", async () => {
    state.catalogReturnTo = "tanks";
    state.catalogGarageOnly = true;
    state.vehicleView = "catalog";
    showPage("vehicles");
    if (!state.catalogLoaded) await loadCatalog();
    else switchVehicleView("catalog");
  });
  $("btnNewVehEnable")?.addEventListener("click", () => {
    const dirs = (state.accounts?.new_observations || []).map((v) => v.vehicle_dir);
    acknowledgeDiscovery("enable", dirs);
  });
  $("btnNewVehSkip")?.addEventListener("click", () => {
    const dirs = (state.accounts?.new_observations || []).map((v) => v.vehicle_dir);
    acknowledgeDiscovery("skip", dirs);
  });

  $("activityJobsList")?.addEventListener("click", async (e) => {
    const retry = e.target.closest("[data-auto-retry]");
    if (retry) {
      retry.disabled = true;
      try {
        await apiFetch("/api/automation/retry", { method: "POST", body: { id: retry.dataset.autoRetry } });
        await loadAutomation();
      } catch (err) {
        toast(`Could not retry job: ${err.message}`, "err");
      } finally {
        retry.disabled = false;
      }
      return;
    }
    const dismiss = e.target.closest("[data-auto-dismiss]");
    if (dismiss) {
      try {
        await apiFetch("/api/automation/dismiss", { method: "POST", body: { id: dismiss.dataset.autoDismiss } });
        await loadAutomation();
      } catch (err) {
        toast(`Could not dismiss job: ${err.message}`, "err");
      }
    }
  });

  $("btnMarkNotifsRead")?.addEventListener("click", async () => {
    try {
      await apiFetch("/api/automation/notifications/read", { method: "POST", body: {} });
      await loadAutomation();
    } catch (err) {
      toast(`Couldn't mark notifications as read: ${err.message}`, "err");
    }
  });

  // Automation settings controls edit state.draft (never autosave!)
  const updateAutoDraft = () => {
    if (!state.draft) return;
    const modeRadio = $("cfgAutomationMode")?.querySelector('input[type="radio"]:checked');
    const next = {
      mode: modeRadio?.value || "manual",
      new_vehicle_policy: $("cfgNewVehiclePolicy")?.value || "ask",
      notifications: Boolean($("cfgAutoNotifications")?.checked),
    };
    const isDefault = next.mode === "manual" && next.new_vehicle_policy === "ask" && next.notifications === true;
    if (isDefault && !state.savedConfig?.automation) delete state.draft.automation;
    else state.draft.automation = next;
    renderAutomationSettings();
    document.dispatchEvent(new Event("wotgim-draft-changed"));
  };
  $("cfgAutomationMode")?.addEventListener("change", updateAutoDraft);
  $("cfgNewVehiclePolicy")?.addEventListener("change", updateAutoDraft);
  $("cfgAutoNotifications")?.addEventListener("change", updateAutoDraft);
}
