import { DEFAULT_GRAPHICS_SCHEMA, graphicsOptionKeys, programOptionKeys } from "./graphics_schema.js";

// The one place that decides what the apply area says. It is a pure function of its inputs, so the hero on
// the Garage page and the compact bar on every other page both render the same answer (see shell.js).

export const GRAPHICS_OPTION_KEYS = graphicsOptionKeys();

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
// the native game program changes and a vehicle data cache refresh. The plan already includes the effect of draft edits.
const SHADOW_NATIVE_KEYS = ["exe_shadow_patch", "extend_shadow_detail", "universal_atlas"];
const SHADOW_NATIVE_EDIT_KEYS = DEFAULT_GRAPHICS_SCHEMA.options.filter((o) => o.group === "native_shadow").map((o) => o.key);

export function describeNativeChange(status, diff, shadows) {
  const neutral = { label: "Game program changes", action: "apply", verb: "applies game program changes", detail: "Game program changes" };
  const ns = status?.native_shadow;
  const reliable = Boolean(
    ns && ns.exe_state && !["MISSING", "UNKNOWN", "MISMATCH"].includes(ns.exe_state)
    && ns.proxy_state != null && ns.cpu_opt_state != null && shadows
  );
  if (!reliable) return neutral;

  const exePatched = ["PATCHED", "SHADOWS_ONLY", "CASTER_ONLY", "VISUALS_ONLY"].includes(ns.exe_state);
  const proxyInstalled = ns.proxy_state === "current" || ns.proxy_state === "outdated";
  const shadowInstalled = exePatched || proxyInstalled;
  const cpuInstalled = ns.cpu_opt_state === "current" || ns.cpu_opt_state === "outdated";

  const shadowPatch = diff?.payload?.patch?.shadows || {};
  const diagEdited = Object.hasOwn(shadowPatch, "diagnostic_logs");
  const shadowEdited = SHADOW_NATIVE_EDIT_KEYS.some((k) => Object.hasOwn(shadowPatch, k)) || diagEdited;
  const cpuEdited = Object.hasOwn(shadowPatch, "cpu_opt");
  const wantShadow = SHADOW_NATIVE_KEYS.some((k) => Boolean(shadows[k]));
  const wantCpu = Boolean(shadows.cpu_opt);

  const shadowChanging = shadowEdited
    ? (wantShadow || shadowInstalled)
    : ((ns.exe_matches === false || ns.proxy_matches === false) && (wantShadow || shadowInstalled));
  const cpuChanging = cpuEdited
    ? (wantCpu !== cpuInstalled || (diagEdited && (wantCpu || cpuInstalled)) || (ns.cpu_opt_matches === false && wantCpu && cpuInstalled))
    : diagEdited
      ? (wantCpu || cpuInstalled)
      : (ns.cpu_opt_matches === false && (wantCpu || cpuInstalled));
  const shadowRemoving = shadowChanging && !wantShadow && shadowInstalled;
  const shadowInstalling = shadowChanging && wantShadow && !shadowInstalled;
  const cpuRemoving = cpuChanging && !wantCpu && cpuInstalled;
  const cpuInstalling = cpuChanging && wantCpu && !cpuInstalled;

  if (cpuChanging && !shadowChanging) {
    if (cpuRemoving) return { label: "CPU optimizer", action: "remove", detail: "CPU optimizer" };
    if (cpuInstalling) return { label: "CPU optimizer", action: "apply", verb: "installs the CPU optimizer", detail: "Install CPU optimizer" };
    return { label: "CPU optimizer", action: "apply", verb: "updates the CPU optimizer", detail: "Update CPU optimizer" };
  }
  if (shadowChanging && !cpuChanging) {
    if (shadowRemoving) return { label: "Shadow program patch", action: "remove", detail: "Shadow program patch" };
    if (shadowInstalling) return { label: "Shadow program patch", action: "apply", verb: "installs the shadow program patch", detail: "Install shadow program patch" };
    return { label: "Shadow program patch", action: "apply", verb: "updates the shadow program patch", detail: "Update shadow program patch" };
  }
  if (shadowRemoving && cpuRemoving) {
    return { label: "Game program changes", action: "remove", detail: "Shadow program patch and CPU optimizer" };
  }
  return neutral;
}

function nativeBlockerLabel(shadows) {
  if (!shadows) return "Game program changes";
  const wantShadow = SHADOW_NATIVE_KEYS.some((k) => Boolean(shadows[k]));
  const wantCpu = Boolean(shadows.cpu_opt);
  if (wantCpu && !wantShadow) return "CPU optimizer";
  if (wantShadow && !wantCpu) return "Shadow program patch";
  return "Game program changes";
}

export function applyUnits(plan, tankNames = {}, context = null) {
  const units = [];
  if (!plan?.valid) return units;
  const name = (key) => tankNames[key] || key;
  const add = (id, label, action, extra = {}) => units.push({ id, label, action, ...extra });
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
  if (plan.native_apply) {
    const native = describeNativeChange(context?.status, context?.diff, context?.shadows);
    add("patch", native.label, native.action, { verb: native.verb, detail: native.detail });
  }
  return units;
}

export function applyBlockers(plan, includeNative = true, shadows = null) {
  if (!plan?.valid) return [];
  return [
    ["Camouflages", plan.camos_error],
    ["3D attachments", plan.attachments_error],
    ["Camera Studio", plan.replay_studio_error],
    [nativeBlockerLabel(shadows), includeNative && plan.native_blocked_reason],
    ...(plan.package_errors || []).map((reason) => ["Mod package", reason]),
  ].filter(([, reason]) => reason).map(([label, reason]) => `${label}: ${reason}`);
}

export const NATIVE_FEATURE_KEYS = programOptionKeys();

export function applyDetailGroups(units, plan, diff, tankNames = {}, shadows = null) {
  const labelsFor = (action) => units.filter((u) => u.action === action).map((u) => u.detail || u.label);
  const groups = [];
  if (diff?.hasChanges) groups.push({ label: "Your edits", items: diff.items });
  groups.push(
    { label: "Will be built", items: labelsFor("build") },
    { label: "Will be copied into the game", items: labelsFor("sync") },
    { label: "Will be removed", items: labelsFor("remove") },
    { label: "Game program changes", items: labelsFor("apply") },
    { label: "Will be refreshed", items: labelsFor("refresh") },
    { label: "Can't apply", items: applyBlockers(plan, true, shadows), cls: "warn" },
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
  cleanup: "Cleaning up", native: "Game program", deploy: "Copying into the game" };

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

// Install health: an interrupted install, a game update since the last Apply, missing or changed packages.
// Returns the banner text, or "" when there is nothing to report.
export function installHealthLine(status) {
  const problems = status?.install_health?.problems || [];
  if (!problems.length) return "";
  const more = problems.length > 1 ? ` (+${problems.length - 1} more)` : "";
  return `${problems[0]}${more}.`;
}

export function jobTitle(job, total) {
  if (!job) return "Working…";
  if (total > 1) return "Applying…";
  const label = job.label || "";
  if (/^(Sync |Cleanup|Graphics patch|Game program|Blocked|Install into the game)/.test(label) || job.target === "data_cache") return "Applying…";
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

// One plain next step per failure code (unified/core/errors.py and unified/worker.py).
const NEXT_STEPS = {
  game_running: "Close World of Tanks, then try again.",
  busy: "Wait for the other job to finish, then try again.",
  client_invalid: "Check the game folder in Settings → Game.",
  client_version_mismatch: "Check the game folder in Settings → Game. After a game update, this app may need an update too.",
  io_error: "A file couldn't be read or written. Check free disk space, close other programs using the game folder, then try again.",
  package_error: "A mod file couldn't be written or checked. Try again.",
};

export function nextStepFor(code) {
  return `${NEXT_STEPS[code] || "Try again."} If it keeps failing, export diagnostics and include them in your report.`;
}

// Targets that write to the game: an apply or rebuild has a "deploy" step once its plan arrives. Checks, setup,
// storage moves, a prepared build and the FSR replay (which runs the game itself) have none.
const GAME_WRITING_JOBS = /^(apply|auto_delta|deploy|stock)$/;

export function isRealFailure(outcome) {
  return Boolean(outcome) && outcome.ok === false && !outcome.cancelled && !outcome.checks;
}

function isTankApplied(tank) {
  if (!tank || tank.enabled === false) return false;
  if (tank.synced !== undefined) return Boolean(tank.synced);
  if (tank.installed !== undefined) return Boolean(tank.installed);
  if (tank.built !== undefined) return Boolean(tank.built);
  return true;
}

export function firstApplyReminder(status) {
  if (!status) return "";
  const hasTextures = (status.tanks || []).some(isTankApplied)
    || Boolean(status.camos?.enabled && status.camos?.synced)
    || Boolean(status.attachments?.installed && !status.attachments?.error && status.attachments?.action !== "remove");
  const features = status.shadow_features || {};
  const hasMaxShadows = features.soft_scenery_shadows?.state === "applied"
    || features.sharp_scenery_shadows?.state === "applied";
  const hasSSR = features.screen_space_reflections?.state === "applied";

  const maxSettings = [];
  if (hasTextures) maxSettings.push("Texture Quality");
  if (hasMaxShadows) maxSettings.push("Shadow Quality");
  const parts = [];
  if (maxSettings.length) parts.push(`set ${maxSettings.join(" and ")} to Maximum`);
  if (hasSSR) parts.push("keep SSR on");
  return parts.length ? `In WoT, ${parts.join(" and ")}.` : "";
}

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
      notes: [jobs.some((j) => GAME_WRITING_JOBS.test(j.target || ""))
        ? "You can keep using the app. Keep World of Tanks closed until this finishes." : "You can keep using the app."],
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

  const units = applyUnits(plan, tankNames, { status, diff, shadows: input.shadows });
  out.units = units;
  out.notes = applyBlockers(plan, true, input.shadows);
  out.groups = applyDetailGroups(units, plan, diff, tankNames, input.shadows);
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
    const includeNative = NATIVE_FEATURE_KEYS.some((key) => input.shadows?.[key]);
    const blockers = applyBlockers(plan, includeNative, input.shadows);
    if (blockers.length) {
      const navCandidates = (plan.package_errors || []).length ? [] : [
        includeNative && plan.native_blocked_reason ? button("openGraphics", "Open Graphics") : null,
        plan.camos_error ? button("openCamos", "Open Camouflages") : null,
        plan.attachments_error ? button("openAttachments", "Open 3D attachments") : null,
        plan.replay_studio_error ? button("openReplays", "Open Replays") : null,
      ].filter(Boolean);
      const navButtons = navCandidates.length === 1 ? navCandidates : [];
      return {
        ...out, kind: "blocked", tone: "warn", title: "Some changes can't be applied",
        text: blockers.length === 1 ? blockers[0] : `${blockers[0]} (and ${blockers.length - 1} more)`,
        buttons: [...navButtons, button("details", "See details", "link"), ...dirtyButtons],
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

  const firstApply = !pending && Boolean(input.firstStart) && lastOutcome?.ok === true && !lastOutcome.checks;
  // A finished Apply or rebuild says where the result is and what to do with it.
  // "played": the game was seen running, or the window was put away, since it finished.
  const applied = !pending && !gameRunning && lastOutcome?.ok === true && !lastOutcome.checks && !lastOutcome.played
    && ["apply", "rebuild"].includes(lastOutcome.action);
  const firstApplyNote = firstApply || applied ? firstApplyReminder(status) : "";

  const outcomeAction = lastOutcome?.action;
  const setupFailure = isRealFailure(lastOutcome) && outcomeAction === "setup";

  // A new PC has unbuilt packages from the start. Those are no changes the user made, so before "changes ready"
  // come the missing parts and the first tank.
  const noTanks = !(status.tanks || []).length && planReady && !diff.hasChanges
    && !(pending && isRealFailure(lastOutcome) && !setupFailure)
    && !(units.length === 1 && units[0].id === "data_cache")
    && !units.some((u) => u.id.startsWith("tank:"));
  if (noTanks) {
    const pendingSetup = pendingSetupSteps(setup);
    if (pendingSetup.length) {
      const setupMsg = input.setupNote || (setupFailure ? lastOutcome.message : "");
      return {
        ...out, kind: "setup", tone: "warn", title: "Get this PC ready",
        text: pendingSetup.length === 1 ? `1 thing to install first: ${pendingSetup[0].title}.`
          : `${pendingSetup.length} things to install first.`,
        notes: setupMsg ? [...out.notes, setupMsg] : out.notes,
        buttons: [
          button("setup", "Install what's missing", "primary", Boolean(input.setupRunning)),
          ...(setupFailure ? [button("showLog", "Show log")] : []),
        ],
      };
    }
    return {
      ...out, kind: "first-tank", tone: "neutral", title: "Pick your first tank",
      text: "It gets sharper textures in the game.", pollGame: units.length > 0, applied,
      notes: [...out.notes, ...(applied ? ["Your changes are in the game."] : []), ...(firstApplyNote ? [firstApplyNote] : [])],
      firstApply,
      buttons: [button("addTank", "Add tank", "primary"),
        ...(units.length ? [button("apply", "Apply without a tank", "link", Boolean(gameRunning)), ...details] : [])],
    };
  }

  // A new edit supersedes the old failure: the user is already doing something else.
  if (!diff.hasChanges && isRealFailure(lastOutcome) && (pending || outcomeAction === "rebuild" || outcomeAction === "stock")) {
    let retryBtn = null;
    if (!outcomeAction || outcomeAction === "apply") {
      retryBtn = button("apply", "Try again", "primary", Boolean(gameRunning));
    } else if (outcomeAction === "rebuild" && lastOutcome.target) {
      retryBtn = button("rebuild", "Try again", "primary");
    } else if (outcomeAction === "setup" && pendingSetupSteps(setup).length) {
      retryBtn = button("setup", "Install what's missing", "primary", Boolean(input.setupRunning));
    }
    return {
      ...out, kind: "failed", tone: "bad", title: "That didn't work",
      text: lastOutcome.message || "The last run did not finish.",
      pollGame: pending,
      notes: [...out.notes, nextStepFor(lastOutcome.code)],
      buttons: [
        ...(retryBtn ? [retryBtn] : []),
        button("showLog", "Show log", retryBtn ? "secondary" : "primary"),
        button("exportDiag", "Export diagnostics", "link"),
        ...details,
      ],
    };
  }

  if (pending) {
    const verbs = [];
    const named = (action) => units.filter((u) => u.action === action).map((u) => u.label);
    if (named("build").length) verbs.push(`builds ${joinNames(named("build"))}`);
    if (named("sync").length) verbs.push(`copies ${joinNames(named("sync"))} into the game`);
    if (named("remove").length) verbs.push(`removes ${joinNames(named("remove"))}`);
    for (const u of units) {
      if (u.action === "apply") verbs.push(u.verb || "applies game program changes");
    }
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
  return {
    ...out, kind: "up-to-date", tone: "ok", title: applied ? "Your changes are in the game" : "Your game is up to date",
    text: applied ? "Start World of Tanks to see them."
      : `${enabled} ${enabled === 1 ? "tank" : "tanks"} · ${graphics} graphics ${graphics === 1 ? "option" : "options"} on`,
    notes: firstApplyNote ? [...out.notes, firstApplyNote] : out.notes, firstApply, applied,
  };
}
