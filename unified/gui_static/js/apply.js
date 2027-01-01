import { DEFAULT_GRAPHICS_SCHEMA, graphicsOptionKeys, programOptionKeys, shadowInt } from "./graphics_schema.js";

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

const KNOWN_ENABLE_PENDING = "Apply to game to use this";
const KNOWN_REMOVE_PENDING = "Goes away at the next apply";

function formatOptionValue(opt, value) {
  const num = shadowInt(opt, value);
  return opt.key === "atlas_scale" ? `${num}×` : `${num}`;
}

function pendingOptionLabels(status, diff, shadows, schema = DEFAULT_GRAPHICS_SCHEMA, group = null) {
  const options = schema?.options?.length ? schema.options : DEFAULT_GRAPHICS_SCHEMA.options;
  const shadowPatch = diff?.payload?.patch?.shadows || {};
  const features = status?.shadow_features || {};
  const enabling = [];
  const disabling = [];
  const updating = [];

  for (const opt of options) {
    if (group && opt.group !== group) continue;
    const hasDraft = Object.hasOwn(shadowPatch, opt.key);
    const feat = features[opt.key];
    const isActionablePending = feat?.state === "pending"
      && (feat.detail === KNOWN_ENABLE_PENDING || feat.detail === KNOWN_REMOVE_PENDING);
    if (!hasDraft && !isActionablePending) continue;

    if (opt.type === "int") {
      if (hasDraft) updating.push(`${opt.label} ${formatOptionValue(opt, shadows?.[opt.key])}`);
      continue;
    }

    // Toggling an actionable saved-pending option in draft reverts it toward what is already installed.
    if (hasDraft && isActionablePending) continue;

    const want = shadows
      ? Boolean(shadows[opt.key])
      : feat?.detail === KNOWN_ENABLE_PENDING;
    if (want) enabling.push(opt.label);
    else disabling.push(opt.label);
  }

  return { enabling, disabling, updating, all: [...enabling, ...updating, ...disabling] };
}

function joinWithCpu(shadowNames) {
  if (shadowNames.length < 3) return joinNames([...shadowNames, "CPU optimizer"], 3);
  return `${shadowNames.slice(0, 2).join(", ")}, CPU optimizer and ${shadowNames.length - 2} more`;
}

function expandDiffItems(diff, shadows, schema = DEFAULT_GRAPHICS_SCHEMA) {
  const items = diff?.items || [];
  if (!items.includes("Graphics options")) return items;
  const shadowPatch = diff?.payload?.patch?.shadows || {};
  const options = schema?.options?.length ? schema.options : DEFAULT_GRAPHICS_SCHEMA.options;
  const expanded = [];
  for (const opt of options) {
    if (!Object.hasOwn(shadowPatch, opt.key)) continue;
    expanded.push(opt.type === "int" ? `${opt.label} ${formatOptionValue(opt, shadows?.[opt.key])}` : opt.label);
  }
  if (!expanded.length) return items;
  return items.flatMap((item) => (item === "Graphics options" ? expanded : [item]));
}

function capFirst(text) {
  return text ? text.charAt(0).toUpperCase() + text.slice(1) : "";
}

function describeShadowOptions(shadowOpts, { installing = false, removing = false } = {}) {
  const pos = [...shadowOpts.enabling, ...shadowOpts.updating];
  const neg = shadowOpts.disabling;
  if (!pos.length && !neg.length) return null;
  const parts = [];
  const detailParts = [];
  if (pos.length) {
    const names = joinNames(pos, 3);
    parts.push(`${installing ? "installs" : "updates"} ${names}`);
    detailParts.push(`${installing ? "Install" : "Update"} ${names}`);
  }
  if (neg.length) {
    const names = joinNames(neg, 3);
    parts.push(`${removing && !pos.length ? "removes" : "turns off"} ${names}`);
    detailParts.push(`${removing && !pos.length ? "Remove" : "Turn off"} ${names}`);
  }
  return {
    label: joinNames([...pos, ...neg], 3),
    verb: parts.join(" and "),
    detail: detailParts.join(" and "),
    onlyRemoving: !pos.length && neg.length > 0 && removing,
  };
}

export function describeNativeChange(status, diff, shadows, schema = DEFAULT_GRAPHICS_SCHEMA) {
  const neutral = { label: "Game program changes", action: "apply", verb: "applies game program changes", detail: "Game program changes" };
  const shadowOpts = pendingOptionLabels(status, diff, shadows, schema, "native_shadow");
  const shadowDesc = describeShadowOptions(shadowOpts);
  const ns = status?.native_shadow;
  const reliable = Boolean(
    ns && ns.exe_state && !["MISSING", "UNKNOWN", "MISMATCH"].includes(ns.exe_state)
    && ns.proxy_state != null && ns.cpu_opt_state != null && shadows
  );
  if (!reliable) {
    if (!shadowDesc) return neutral;
    const cpuOpts = pendingOptionLabels(status, diff, shadows, schema, "native_cpu");
    if (cpuOpts.all.length) {
      const cpuPart = cpuOpts.disabling.length && !cpuOpts.enabling.length && !shadows?.cpu_opt ? "turns off CPU optimizer" : "updates CPU optimizer";
      return {
        label: joinWithCpu(shadowOpts.all),
        action: "apply",
        verb: `${shadowDesc.verb} and ${cpuPart}`,
        detail: `${shadowDesc.detail} and ${capFirst(cpuPart)}`,
      };
    }
    return { label: shadowDesc.label, action: "apply", verb: shadowDesc.verb, detail: shadowDesc.detail };
  }

  const exePatched = ["PATCHED", "SHADOWS_ONLY", "CASTER_ONLY", "VISUALS_ONLY"].includes(ns.exe_state);
  const proxyInstalled = ns.proxy_state === "current" || ns.proxy_state === "outdated";
  const shadowInstalled = exePatched || proxyInstalled;
  const cpuInstalled = ns.cpu_opt_state === "current" || ns.cpu_opt_state === "outdated";

  const shadowPatch = diff?.payload?.patch?.shadows || {};
  const diagEdited = Object.hasOwn(shadowPatch, "diagnostic_logs");
  const shadowEdited = SHADOW_NATIVE_EDIT_KEYS.some((k) => Object.hasOwn(shadowPatch, k)) || diagEdited;
  const cpuEdited = Object.hasOwn(shadowPatch, "cpu_opt");
  const cpuIniEdited = diagEdited || Object.hasOwn(shadowPatch, "pipeline_hash_opt");
  const wantShadow = SHADOW_NATIVE_KEYS.some((k) => Boolean(shadows[k]));
  const wantCpu = Boolean(shadows.cpu_opt);

  const shadowChanging = shadowEdited
    ? (wantShadow || shadowInstalled)
    : ((ns.exe_matches === false || ns.proxy_matches === false) && (wantShadow || shadowInstalled));
  const cpuChanging = cpuEdited
    ? (wantCpu !== cpuInstalled || (cpuIniEdited && (wantCpu || cpuInstalled)) || (ns.cpu_opt_matches === false && wantCpu && cpuInstalled))
    : cpuIniEdited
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
    const specific = describeShadowOptions(shadowOpts, { installing: shadowInstalling, removing: shadowRemoving });
    if (specific) {
      if (specific.onlyRemoving) return { label: specific.label, action: "remove", detail: specific.label };
      return { label: specific.label, action: "apply", verb: specific.verb, detail: specific.detail };
    }
    if (shadowRemoving) return { label: "Shadow program patch", action: "remove", detail: "Shadow program patch" };
    if (shadowInstalling) return { label: "Shadow program patch", action: "apply", verb: "installs the shadow program patch", detail: "Install shadow program patch" };
    return { label: "Shadow program patch", action: "apply", verb: "updates the shadow program patch", detail: "Update shadow program patch" };
  }
  if (shadowChanging && cpuChanging) {
    const specific = describeShadowOptions(shadowOpts, { installing: shadowInstalling, removing: shadowRemoving });
    if (shadowRemoving && cpuRemoving) {
      const shadowLabel = specific ? specific.label : "Shadow program patch";
      return { label: `${shadowLabel} and CPU optimizer`, action: "remove", detail: `${shadowLabel} and CPU optimizer` };
    }
    if (specific) {
      const cpuVerb = cpuRemoving
        ? "removes CPU optimizer"
        : cpuInstalling ? "installs the CPU optimizer" : "updates the CPU optimizer";
      const cpuDetail = cpuRemoving
        ? "Remove CPU optimizer"
        : cpuInstalling ? "Install CPU optimizer" : "Update CPU optimizer";
      return {
        label: joinWithCpu(shadowOpts.all),
        action: "apply",
        verb: `${specific.verb} and ${cpuVerb}`,
        detail: `${specific.detail} and ${cpuDetail}`,
      };
    }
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
  const schema = context?.schema || DEFAULT_GRAPHICS_SCHEMA;
  const vfsOpts = (plan.core_build || plan.core_sync)
    ? pendingOptionLabels(context?.status, context?.diff, context?.shadows, schema, "vfs")
    : null;
  const coreLabel = vfsOpts?.all.length ? `Graphics pack (${joinNames(vfsOpts.all, 3)})` : "Graphics pack";
  if (plan.core_build) add("core", coreLabel, "build");
  else if (plan.core_sync) add("core", coreLabel, "sync");
  if (plan.data_cache_refresh) add("data_cache", "Vehicle data cache", "refresh");
  for (const [key, action] of tankActions) add(`tank:${key}`, name(key), action);
  if (plan.camos_build) add("camos", "Camouflages", "build");
  else if (plan.camos_sync) add("camos", "Camouflages", "sync");
  else if (plan.camos_remove) add("camos", "Camouflages", "remove");
  if (plan.attachments_action && !plan.attachments_error) add("attachments", "3D attachments", plan.attachments_action);
  if (plan.replay_studio_action && !plan.replay_studio_error) add("studio", "Camera Studio", plan.replay_studio_action);
  const oldCount = (plan.superseded_remove || []).length;
  if (oldCount) add("old", oldCount === 1 ? "1 old package" : `${oldCount} old packages`, "remove");
  if (plan.native_apply) {
    const native = describeNativeChange(context?.status, context?.diff, context?.shadows, schema);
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
export function patchDayLine(status, lite = false) {
  const patch = status?.client_patch;
  const paused = (patch?.paused || []).length;
  if (!patch || patch.match !== false || !paused) return "";
  const what = paused === 1 ? "1 graphics option is" : `${paused} graphics options are`;
  return `Game version ${status.client?.version || "unknown"} isn't supported yet: ${what} paused until WOT G.I.M is updated. `
    + `${lite ? "" : "Tank textures and "}Camera Studio still work${lite ? "s" : ""}.`;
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

// Everything "Install what's missing" will install, including steps that wait for another one.
export function setupInstallList(setup) {
  const items = (setup?.items || []).filter((i) => i.state === "action" && i.action && i.action !== "set-game-dir");
  const total = items.reduce((sum, i) => sum + (i.download_mb || 0), 0);
  return {
    items, total_mb: total,
    total: total ? `Downloads about ${total} MB in total, into the WOT G.I.M folder. Nothing in the game changes until you apply.` : "",
    lines: items.map((i) => `${i.title}${i.detail ? `: ${i.detail}` : ""}`),
  };
}

// Targets that write to the game: an apply or rebuild has a "deploy" step once its plan arrives. Checks, setup,
// storage moves and a prepared build have none.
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
//         saving, tankNames, shadows, lite}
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

  const seconds = Math.floor(input.elapsedMs / 1000);
  const duration = Number.isFinite(seconds) && seconds >= 0
    ? `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}` : "";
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
      ...out, kind: "working", tone: "busy", title: jobTitle(job, jobs.length),
      text: duration ? `${text} · ${duration} elapsed` : text,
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

  const schema = input.graphicsSchema || DEFAULT_GRAPHICS_SCHEMA;
  const units = applyUnits(plan, tankNames, { status, diff, shadows: input.shadows, schema });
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
    const saveItems = expandDiffItems(diff, input.shadows, schema);
    const n = saveItems.length || diff.items.length;
    return {
      ...out, kind: "save-only", tone: "warn", title: n === 1 ? "1 setting changed" : `${n} settings changed`,
      text: saveItems.length ? `${joinNames(saveItems, 3)}. Nothing to change in the game.` : "Nothing to change in the game.",
      count: n,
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
  const noTanks = !input.lite && !(status.tanks || []).length && planReady && !diff.hasChanges
    && !(pending && isRealFailure(lastOutcome) && !setupFailure)
    && !(units.length === 1 && units[0].id === "data_cache")
    && !units.some((u) => u.id.startsWith("tank:"));
  if (noTanks) {
    const pendingSetup = pendingSetupSteps(setup);
    if (pendingSetup.length) {
      const setupMsg = input.setupNote || (setupFailure ? lastOutcome.message : "");
      const install = setupInstallList(setup);
      const count = install.items.length;
      return {
        ...out, kind: "setup", tone: "warn", title: "Get this PC ready",
        text: [count === 1 ? "1 thing to install first." : `${count} things to install first.`, install.total].filter(Boolean).join(" "),
        installs: install.lines,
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

  // A reinstall that kept its data has textures to build but not the tools for them, and the build would fail late.
  // Edits can switch the tools off (Fast quality) or only touch graphics, so applying stays possible.
  const wantsTextures = (status.tanks || []).some((t) => t.enabled !== false)
    || Boolean(status.camos?.enabled) || Boolean(status.attachments?.selected_count);
  if (pending && wantsTextures && pendingSetupSteps(setup).length) {
    const install = setupInstallList(setup);
    const setupMsg = input.setupNote || (setupFailure ? lastOutcome.message : "");
    return {
      ...out, kind: "missing-tools", tone: "warn", title: "Get this PC ready",
      text: [`Sharper textures need ${joinNames(install.items.map((i) => i.title), 3)}. Install first, then apply.`, install.total].filter(Boolean).join(" "),
      installs: install.lines,
      notes: setupMsg ? [...out.notes, setupMsg] : out.notes, pollGame: true,
      buttons: [
        button("setup", "Install what's missing", "primary", Boolean(input.setupRunning)),
        ...(setupFailure ? [button("showLog", "Show log")] : []),
        button("apply", "Apply anyway", "link", Boolean(gameRunning) || !planReady || Boolean(input.saving)),
        ...details, ...dirtyButtons,
      ],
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
    let text = verbs.length ? `${verbs.map(capFirst).join(" · ")}.` : "Saves your settings.";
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
    text: applied ? (duration ? `Finished in ${duration}. Start World of Tanks to see your changes.` : "Start World of Tanks to see them.")
      : `${input.lite ? "" : `${enabled} ${enabled === 1 ? "tank" : "tanks"} · `}${graphics} graphics ${graphics === 1 ? "option" : "options"} on`,
    notes: firstApplyNote ? [...out.notes, firstApplyNote] : out.notes, firstApply, applied,
  };
}
