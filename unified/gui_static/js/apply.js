// The one place that decides what the apply area says. It is a pure function of its inputs, so the hero on
// the Garage page and the compact bar on every other page both render the same answer (see shell.js).

export const GRAPHICS_OPTION_KEYS = [
  "dynamic_shadows", "soft_scenery_shadows", "screen_space_reflections",
  "water_effects", "terrain_visuals",
  "exe_shadow_patch", "extend_shadow_detail", "universal_atlas", "sharp_scenery_shadows",
  "particle_optimization",
];

export function countGraphicsOptions(shadows) {
  return GRAPHICS_OPTION_KEYS.filter((key) => Boolean(shadows?.[key])).length;
}

export function joinNames(names, max = 3) {
  const shown = names.slice(0, max);
  const rest = names.length - shown.length;
  if (rest > 0) shown.push(`${rest} more`);
  return shown.length > 1 ? `${shown.slice(0, -1).join(", ")} and ${shown[shown.length - 1]}` : shown[0] || "";
}

// What the user sees as one change each: a tank, the graphics pack, camouflages, attachments, Camera Studio,
// the graphics patch and a vehicle data cache refresh. The plan already includes the effect of draft edits.
export function applyUnits(plan, tankNames = {}) {
  const units = [];
  if (!plan?.valid) return units;
  const name = (key) => tankNames[key] || key;
  const add = (id, label, action) => units.push({ id, label, action });
  const tankActions = new Map();
  for (const key of plan.tanks_build || []) tankActions.set(key, "build");
  for (const key of plan.tanks_sync || []) if (!tankActions.has(key)) tankActions.set(key, "sync");
  for (const key of plan.tanks_remove || []) tankActions.set(key, "remove");
  if (plan.core_build) add("core", "Graphics pack", "build");
  else if (plan.core_sync) add("core", "Graphics pack", "sync");
  if (plan.data_cache_refresh) add("data_cache", "Vehicle data cache", "refresh");
  for (const [key, action] of tankActions) add(`tank:${key}`, name(key), action);
  if (plan.camos_build) add("camos", "Camouflages", "build");
  else if (plan.camos_sync) add("camos", "Camouflages", "sync");
  else if (plan.camos_remove) add("camos", "Camouflages", "remove");
  if (plan.attachments_action && !plan.attachments_error) add("attachments", "3D attachments", plan.attachments_action);
  if (plan.replay_studio_action && !plan.replay_studio_error) add("studio", "Camera Studio", plan.replay_studio_action);
  if ((plan.superseded_remove || []).length) add("old", "Old packages", "remove");
  if (plan.native_apply) add("patch", "Graphics patch", "apply");
  return units;
}

export function applyBlockers(plan, includeNative = true) {
  if (!plan?.valid) return [];
  return [
    ["Camouflages", plan.camos_error],
    ["3D attachments", plan.attachments_error],
    ["Camera Studio", plan.replay_studio_error],
    ["Graphics patch", includeNative && plan.native_blocked_reason],
    ...(plan.package_errors || []).map((reason) => ["Mod package", reason]),
  ].filter(([, reason]) => reason).map(([label, reason]) => `${label}: ${reason}`);
}

export const NATIVE_FEATURE_KEYS = ["exe_shadow_patch", "extend_shadow_detail", "universal_atlas"];

export function applyDetailGroups(units, plan, diff, tankNames = {}) {
  const labelsFor = (action) => units.filter((u) => u.action === action).map((u) => u.label);
  const groups = [];
  if (diff?.hasChanges) groups.push({ label: "Your edits", items: diff.items });
  groups.push(
    { label: "Will be built", items: labelsFor("build") },
    { label: "Will be copied into the game", items: labelsFor("sync") },
    { label: "Will be removed", items: labelsFor("remove") },
    { label: "Graphics patch", items: labelsFor("apply") },
    { label: "Will be refreshed", items: labelsFor("refresh") },
    { label: "Can't apply", items: applyBlockers(plan), cls: "warn" },
  );
  for (const path of plan?.cleanup_preserved || []) {
    groups[groups.length - 1].items.push(`Kept ${path}: could not confirm it is ours`);
  }
  return groups.filter((group) => group.items.length);
}

export function currentJob(jobs) {
  return jobs.find((j) => j.status === "running") || jobs.find((j) => j.status === "queued") || null;
}

export const JOB_PARTS = { core: "the graphics pack", camos: "camouflages", attachments: "3D attachments", replay_studio: "Camera Studio" };
export const JOB_PART_NAMES = { core: "Graphics pack", camos: "Camouflages", attachments: "3D attachments", replay_studio: "Camera Studio",
  cleanup: "Cleaning up", native: "Graphics patch", deploy: "Copying into the game" };

// A short name for what a job is working on. The technical stage text (texture file names) stays in the log.
export function jobPartName(job) {
  if (!job) return "";
  return JOB_PART_NAMES[job.target] || (job.label || "").replace(/^Sync /, "");
}

// "12 of 48 textures" while a tank's textures are made. Counts only: the file names stay in the log.
export function textureCounter(job) {
  const total = Number(job?.total) || 0;
  return job?.tank && total > 0 ? `${Math.min(Number(job.current) || 0, total)} of ${total} textures` : "";
}

// Patch day: the game changed, so options made for the verified version wait for an app update.
export function patchDayLine(status) {
  const patch = status?.client_patch;
  const paused = (patch?.paused || []).length;
  if (!patch || patch.match !== false || !paused) return "";
  const what = paused === 1 ? "1 graphics option is" : `${paused} graphics options are`;
  return `Game version ${status.client?.version || "unknown"} isn't supported yet: ${what} paused until WOT G.I.M is updated. `
    + "Tank textures and Camera Studio still work.";
}

export function jobTitle(job, total) {
  if (!job) return "Working…";
  if (total > 1) return "Applying…";
  const label = job.label || "";
  if (/^(Sync |Cleanup|Graphics patch|Blocked)/.test(label) || job.target === "data_cache") return "Applying…";
  if (JOB_PARTS[job.target]) return `Building ${JOB_PARTS[job.target]}…`;
  if (job.target && !job.target.includes(":") && !["cleanup", "native", "deploy"].includes(job.target)) {
    return `Building ${label}…`;
  }
  return `${label || "Working"}…`;
}

// The setup steps the first-start button can run: needed, not blocked by another step, and not "choose the game folder".
export function pendingSetupSteps(setup) {
  return (setup?.items || []).filter((i) => i.state === "action" && i.action && !i.blocked && i.action !== "set-game-dir");
}

export function isRealFailure(outcome) {
  return Boolean(outcome) && outcome.ok === false && !outcome.cancelled && !outcome.checks;
}

export const FIRST_APPLY_LINE = "Start the game and set Texture Quality to Maximum.";

// input: {status, plan, planError, diff, jobs, jobRunning, gameRunning, lastOutcome, setup, setupNote, firstStart,
//         saving, tankNames, shadows}
export function computeApplyState(input) {
  const { status, plan = null, planError = "", gameRunning = false, lastOutcome = null, setup = null } = input;
  const diff = input.diff || { hasChanges: false, items: [], payload: {} };
  const jobs = input.jobs || [];
  const tankNames = input.tankNames || {};
  const out = {
    kind: "", tone: "neutral", title: "", text: "", notes: [], count: 0, units: [], groups: [],
    progress: null, buttons: [], pollGame: false, firstApply: false,
  };
  const button = (id, label, role = "secondary", disabled = false) => ({ id, label, role, disabled });

  if (!status) {
    return { ...out, kind: "loading", title: "Checking your game…" };
  }

  const active = jobs.filter((j) => j.status === "running" || j.status === "queued");
  if (input.jobRunning || active.length) {
    const job = currentJob(jobs);
    const done = jobs.filter((j) => j.status === "done").length;
    const percent = job?.percent != null ? Math.min(100, Math.max(0, Math.round(job.percent))) : null;
    const counter = textureCounter(job);
    const text = jobs.length > 1
      ? `Step ${Math.min(done + 1, jobs.length)} of ${jobs.length} · ${jobPartName(job) || "Starting…"}${counter ? ` · ${counter}` : ""}`
      : percent != null ? `${percent}% done${counter ? ` · ${counter}` : ""}` : "Starting…";
    return {
      ...out, kind: "working", tone: "busy", title: jobTitle(job, jobs.length), text,
      progress: { percent, label: percent != null ? `${percent}%` : "" },
      buttons: [button("cancel", "Cancel")],
    };
  }

  const client = status.client || {};
  const folderEdited = Object.hasOwn(diff.payload?.patch || {}, "game_dir");
  const dirtyButtons = diff.hasChanges
    ? [button("save", "Save for later", "link"), button("discard", "Discard", "link")]
    : [];
  if (client.valid === false && !folderEdited) {
    return {
      ...out, kind: "no-client", tone: "bad", title: "World of Tanks not found",
      text: "Choose the game folder to start.",
      buttons: [button("chooseFolder", "Choose folder", "primary"), ...dirtyButtons],
    };
  }

  const units = applyUnits(plan, tankNames);
  out.units = units;
  out.notes = applyBlockers(plan);
  out.groups = applyDetailGroups(units, plan, diff, tankNames);
  const planReady = Boolean(plan?.valid);
  const pending = units.length > 0 || diff.hasChanges;
  const count = units.length || (diff.hasChanges ? diff.items.length : 0);
  out.count = count;
  const details = pending && planReady ? [button("details", "See details", "link")] : [];

  if (plan && plan.valid === false && pending) {
    return {
      ...out, kind: "bad-folder", tone: "bad", title: "Check the game folder", text: "World of Tanks isn't in that folder.",
      buttons: [button("chooseFolder", "Choose folder", "primary"), button("discard", "Discard", "link")],
    };
  }
  if (!units.length && out.notes.length) {
    const blockers = applyBlockers(plan, NATIVE_FEATURE_KEYS.some((key) => input.shadows?.[key]));
    if (blockers.length) {
      return {
        ...out, kind: "blocked", tone: "warn", title: "Some changes can't be applied",
        text: blockers.length === 1 ? blockers[0] : `${blockers[0]} (and ${blockers.length - 1} more)`,
        buttons: [button("details", "See details", "link"), ...dirtyButtons],
      };
    }
  }
  if (planReady && !units.length && diff.hasChanges) {
    const n = diff.items.length;
    return {
      ...out, kind: "save-only", tone: "warn", title: n === 1 ? "1 setting changed" : `${n} settings changed`,
      text: "Nothing to change in the game.", count: n,
      buttons: [button("save", input.saving ? "Saving…" : "Save", "primary", Boolean(input.saving)), button("discard", "Discard", "link")],
    };
  }

  // A new PC has unbuilt packages from the start. Those are no changes the user made, so before "changes ready"
  // come the missing parts and the first tank.
  const noTanks = !(status.tanks || []).length && planReady && !diff.hasChanges && !(pending && isRealFailure(lastOutcome))
    && !(units.length === 1 && units[0].id === "data_cache")
    && !units.some((u) => u.id.startsWith("tank:"));
  if (noTanks) {
    const pendingSetup = pendingSetupSteps(setup);
    if (pendingSetup.length) {
      return {
        ...out, kind: "setup", tone: "warn", title: "Get this PC ready",
        text: pendingSetup.length === 1 ? `1 thing to install first: ${pendingSetup[0].title}.`
          : `${pendingSetup.length} things to install first.`,
        notes: input.setupNote ? [...out.notes, input.setupNote] : out.notes,
        buttons: [button("setup", "Install what's missing", "primary", Boolean(input.setupRunning))],
      };
    }
    return {
      ...out, kind: "first-tank", tone: "neutral", title: "Pick your first tank",
      text: "It gets sharper textures in the game.", pollGame: units.length > 0,
      buttons: [button("addTank", "Add tank", "primary"),
        ...(units.length ? [button("apply", "Apply without a tank", "link", Boolean(gameRunning)), ...details] : [])],
    };
  }

  // A new edit supersedes the old failure: the user is already doing something else.
  if (pending && !diff.hasChanges && isRealFailure(lastOutcome)) {
    return {
      ...out, kind: "failed", tone: "bad", title: "That didn't work",
      text: lastOutcome.message || "The last run did not finish.",
      pollGame: true,
      buttons: [button("apply", "Try again", "primary", Boolean(gameRunning)),
        button("showLog", "Show log"), ...details],
    };
  }

  if (pending) {
    const verbs = [];
    const named = (action) => units.filter((u) => u.action === action).map((u) => u.label);
    if (named("build").length) verbs.push(`builds ${joinNames(named("build"))}`);
    if (named("sync").length) verbs.push(`copies ${joinNames(named("sync"))} into the game`);
    if (named("remove").length) verbs.push(`removes ${joinNames(named("remove"))}`);
    if (named("apply").length) verbs.push("updates the graphics patch");
    if (named("refresh").length) verbs.push("refreshes the game's vehicle data cache");
    let text = verbs.length ? `${verbs.join(", ")}.`.replace(/^./, (c) => c.toUpperCase()) : "Saves your settings.";
    if (verbs.length && diff.hasChanges) text += " Saves your settings too.";
    if (!planReady) text = planError || "Working out what will change…";
    const title = count === 1 ? "1 change ready" : `${count} changes ready`;
    const waiting = !planReady;
    if (gameRunning) {
      return {
        ...out, kind: "game-running", tone: "warn", title: "Close World of Tanks to apply",
        text: "Your changes are kept.", pollGame: true,
        buttons: [button("apply", "Apply to game", "primary", true), ...details, ...dirtyButtons],
      };
    }
    return {
      ...out, kind: "changes", tone: "warn", title, text, pollGame: true,
      buttons: [
        button("apply", input.saving ? "Saving…" : "Apply to game", "primary", waiting || Boolean(input.saving)),
        ...(planError ? [button("retryPlan", "Try again")] : []),
        ...details, ...dirtyButtons,
      ],
    };
  }

  // Right after a save the new plan is still on its way: don't say "up to date" before it is here.
  if (!plan) {
    return planError
      ? { ...out, kind: "plan-error", tone: "bad", title: "Couldn't check for changes", text: planError,
          buttons: [button("retryPlan", "Try again", "primary")] }
      : { ...out, kind: "loading", title: "Checking your game…" };
  }

  const tanks = status.tanks || [];
  const enabled = tanks.filter((t) => t.enabled !== false).length;
  const graphics = countGraphicsOptions(input.shadows);
  // After the first apply of a first start, one line says what to do next.
  const firstApply = Boolean(input.firstStart) && lastOutcome?.ok === true && !lastOutcome.checks;
  return {
    ...out, kind: "up-to-date", tone: "ok", title: "Your game is up to date",
    text: `${enabled} ${enabled === 1 ? "tank" : "tanks"} · ${graphics} graphics ${graphics === 1 ? "option" : "options"} on`,
    notes: firstApply ? [...out.notes, FIRST_APPLY_LINE] : out.notes, firstApply,
  };
}
