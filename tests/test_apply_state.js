import assert from "node:assert/strict";
import test from "node:test";
import * as apply from "../unified/gui_static/js/apply.js";

const plain = (fn) => (...args) => JSON.parse(JSON.stringify(fn(...args)));
const { countGraphicsOptions } = apply;
const computeApplyState = plain(apply.computeApplyState);
const applyUnits = plain(apply.applyUnits);

const emptyPlan = () => ({
  valid: true, total_actions: 0, core_build: false, core_sync: false, tanks_build: [], tanks_sync: [],
  tanks_remove: [], camos_build: false, camos_sync: false, camos_remove: false, camos_error: "",
  attachments_action: "", attachments_error: "", replay_studio_action: "", replay_studio_error: "",
  native_apply: false, native_blocked_reason: "", superseded_remove: [], cleanup_preserved: [],
});
const noDiff = { hasChanges: false, items: [], payload: { patch: {} } };
const tank = (key, extra = {}) => ({ key, enabled: true, ...extra });
const okStatus = (tanks = [tank("a"), tank("b")]) => ({ client: { valid: true }, tanks });
const names = { a: "Tiger", b: "E 50", c: "Leopard" };
const run = (over) => computeApplyState({ status: okStatus(), plan: emptyPlan(), diff: noDiff, jobs: [], tankNames: names,
  shadows: { dynamic_shadows: true, water_effects: true }, ...over });
const ids = (state) => state.buttons.map((b) => b.id);
const main = (state) => state.buttons.find((b) => b.role === "primary");

test("graphics-only installs show package conflicts before onboarding or save-only", () => {
  const plan = { ...emptyPlan(), package_errors: ["Graphics package belongs to another mod"] };
  const status = okStatus([]);
  assert.equal(run({ status, plan }).kind, "blocked");
  const edited = run({ status, plan, diff: { hasChanges: true, items: ["Quality"], payload: {} } });
  assert.equal(edited.kind, "blocked");
  assert.deepEqual(ids(edited), ["details", "save", "discard"]);
});

test("refreshing the vehicle data cache can be the only pending change", () => {
  const plan = { ...emptyPlan(), data_cache_refresh: true, total_actions: 1 };
  const s = run({ status: okStatus([]), plan });
  assert.equal(s.kind, "changes");
  assert.equal(s.count, 1);
  assert.equal(main(s).label, "Apply to game");
  assert.match(s.text, /refreshes the game's vehicle data cache/i);
  assert.deepEqual(s.groups, [{ label: "Will be refreshed", items: ["Vehicle data cache"] }]);
  assert.equal(main(run({ status: okStatus([]), plan, gameRunning: true })).disabled, true);
});

test("Lite never asks for a tank or upscaling tools", () => {
  const status = okStatus([]);
  const setup = { items: [{ id: "tools", title: "texconv", state: "action", action: "tools" }] };
  const s = run({ status, setup, lite: true });
  assert.equal(s.kind, "up-to-date");
  assert.equal(s.text, "2 graphics options on");
  assert.equal(run({ status, setup, lite: true, plan: { ...emptyPlan(), core_build: true } }).kind, "changes");
  const patch = { client: { version: "9" }, client_patch: { match: false, paused: ["water_effects"] } };
  assert.match(apply.patchDayLine(patch, true), /updated\. Camera Studio still works\.$/);
});

test("loading: no status yet", () => {
  const s = computeApplyState({ status: null });
  assert.equal(s.kind, "loading");
  assert.equal(s.title, "Checking your game…");
  assert.deepEqual(s.buttons, []);
});

test("without a plan it never claims the game is up to date", () => {
  for (const status of [okStatus(), okStatus([])]) {
    assert.equal(run({ status, plan: null }).kind, "loading");
    const broken = run({ status, plan: null, planError: "No connection" });
    assert.equal(broken.kind, "plan-error");
    assert.equal(broken.text, "No connection");
    assert.deepEqual(ids(broken), ["retryPlan"]);
  }
});

test("no client", () => {
  const s = run({ status: { client: { valid: false }, tanks: [] } });
  assert.equal(s.kind, "no-client");
  assert.equal(s.title, "World of Tanks not found");
  assert.equal(s.text, "Choose the game folder to start.");
  assert.equal(main(s).label, "Choose folder");
});

test("no client, but a new game folder is being edited: it counts as a change", () => {
  const diff = { hasChanges: true, items: ["Game folder"], payload: { patch: { game_dir: "C:/WoT" } } };
  const s = run({ status: { client: { valid: false }, tanks: [] }, plan: null, diff });
  assert.equal(s.kind, "changes");
});

test("no tanks yet and nothing pending: pick your first tank", () => {
  const s = run({ status: okStatus([]) });
  assert.equal(s.kind, "first-tank");
  assert.equal(s.title, "Pick your first tank");
  assert.equal(s.text, "It gets sharper textures in the game.");
  assert.equal(main(s).label, "Add tank");
});

test("first start: missing tools come before the first tank", () => {
  const setup = { items: [{ state: "action", title: "DirectML", action: "install-directml" },
    { state: "action", title: "Game folder", action: "set-game-dir" }, { state: "ok", title: "Python" }] };
  const s = run({ status: okStatus([]), setup });
  assert.equal(s.kind, "setup");
  assert.equal(main(s).id, "setup");
  assert.deepEqual([...s.installs], ["DirectML"]);
  assert.equal(run({ status: okStatus([tank("a")]), setup }).kind, "up-to-date");
});

test("the setup prompt lists everything it installs, with sizes, including steps that wait", () => {
  const setup = { items: [
    { state: "action", title: "AI upscaling", action: "directml", detail: "Runs the AI (54 MB download).", download_mb: 54 },
    { state: "action", title: "AI models", action: "models", blocked: "Install DirectML first.", detail: "The files (145 MB download).", download_mb: 145 },
    { state: "optional", title: "RenderDoc", action: "renderdoc", download_mb: 97 }] };
  for (const s of [run({ status: okStatus([]), setup }), run({ plan: { ...emptyPlan(), core_build: true }, setup })]) {
    assert.deepEqual([...s.installs], ["AI upscaling: Runs the AI (54 MB download).", "AI models: The files (145 MB download)."]);
    assert.match(s.text, /about 199 MB in total/);
  }
  assert.match(run({ status: okStatus([]), setup }).text, /^2 things to install first\./);
});

test("missing tools come before Apply when tanks are already set up", () => {
  const setup = { items: [{ state: "action", title: "AI upscaling", action: "directml" },
    { state: "action", title: "AI models", action: "models", blocked: "Install DirectML first." },
    { state: "optional", title: "RenderDoc", action: "renderdoc" }] };
  const plan = { ...emptyPlan(), core_build: true };
  const s = run({ plan, setup });
  assert.deepEqual([s.kind, main(s).id], ["missing-tools", "setup"]);
  assert.match(s.text, /AI upscaling and AI models\. Install first/);
  assert.equal(s.buttons.find((b) => b.id === "apply").role, "link");

  const failedApply = run({ plan, setup, lastOutcome: { ok: false, action: "apply", message: "Some steps failed." } });
  assert.equal(failedApply.kind, "missing-tools");
  const failedSetup = run({ plan, setup, lastOutcome: { ok: false, action: "setup", message: "Download failed" } });
  assert.ok(failedSetup.notes.includes("Download failed"));
  assert.ok(ids(failedSetup).includes("showLog"));
  assert.equal(run({ plan, setup, gameRunning: true }).buttons.find((b) => b.id === "apply").disabled, true);

  assert.equal(run({ plan, setup: { items: [{ state: "ok", title: "AI models" }] } }).kind, "changes");
  assert.equal(run({ plan, setup, status: okStatus([tank("a", { enabled: false })]) }).kind, "changes");
});

test("nothing to do: quiet, with short counts and no button", () => {
  const s = run({});
  assert.equal(s.kind, "up-to-date");
  assert.equal(s.title, "Your game is up to date");
  assert.equal(s.text, "2 tanks · 2 graphics options on");
  assert.deepEqual(s.buttons, []);
  assert.equal(run({ status: okStatus([tank("a")]), shadows: { dynamic_shadows: true } }).text, "1 tank · 1 graphics option on");
  assert.equal(run({ status: okStatus([tank("a"), tank("b", { enabled: false })]), shadows: {} }).text, "1 tank · 0 graphics options on");
});

test("changes ready: singular, plural, button and summary", () => {
  const one = run({ plan: { ...emptyPlan(), tanks_build: ["a"] } });
  assert.equal(one.kind, "changes");
  assert.equal(one.title, "1 change ready");
  assert.equal(one.text, "Builds Tiger.");
  assert.equal(main(one).label, "Apply to game");
  assert.equal(main(one).disabled, false);
  assert.deepEqual(ids(one), ["apply", "details"]);
  const three = run({ plan: { ...emptyPlan(), tanks_build: ["a"], tanks_sync: ["b"], core_build: true } });
  assert.equal(three.title, "3 changes ready");
  assert.equal(three.text, "Builds Graphics pack and Tiger · Copies E 50 into the game.");
});

test("unsaved edits add Save for later and Discard", () => {
  const diff = { hasChanges: true, items: ["Vehicle Tiger"], payload: { patch: {} } };
  const s = run({ diff, plan: { ...emptyPlan(), tanks_build: ["a"] } });
  assert.deepEqual(ids(s), ["apply", "details", "save", "discard"]);
  assert.match(s.text, /Saves your settings too\./);
  assert.equal(run({ plan: { ...emptyPlan(), tanks_build: ["a"] } }).buttons.some((b) => b.id === "save"), false);
});

test("game running with changes: disabled button, kept changes, polling", () => {
  const s = run({ gameRunning: true, plan: { ...emptyPlan(), core_build: true } });
  assert.equal(s.kind, "game-running");
  assert.equal(s.title, "Close World of Tanks to apply");
  assert.equal(s.text, "Your changes are kept.");
  assert.equal(main(s).disabled, true);
  assert.equal(s.pollGame, true);
  assert.equal(run({ gameRunning: true }).kind, "up-to-date");
});

test("job running: title, stage, percent, Cancel", () => {
  const single = run({ jobs: [{ id: 1, label: "Tiger", target: "a", status: "running", percent: 40, detail: "Upscaling" }] });
  assert.equal(single.kind, "working");
  assert.equal(single.title, "Building Tiger…");
  assert.equal(single.text, "40% done");
  assert.deepEqual(single.progress, { percent: 40, label: "40%" });
  assert.deepEqual(ids(single), ["cancel"]);
  const batch = run({ jobs: [
    { id: 1, label: "Graphics pack", target: "core", status: "done", percent: 100, detail: "" },
    { id: 2, label: "Tiger", target: "a", status: "running", percent: null, detail: "" },
    { id: 3, label: "Sync E 50", target: "b", status: "queued", percent: 0, detail: "" },
  ] });
  assert.equal(batch.title, "Applying…");
  assert.equal(batch.text, "Step 2 of 3 · Tiger");
  assert.equal(batch.progress.percent, null);
  assert.equal(run({ jobs: [{ id: 1, label: "Graphics pack", target: "core", status: "running", percent: 5, detail: "" }] }).title,
    "Building the graphics pack…");
  assert.equal(run({ jobs: [{ id: 1, label: "Verify Unified", target: null, status: "running", percent: 5, detail: "" }] }).title,
    "Verify Unified…");
  assert.equal(run({ jobRunning: true }).kind, "working");
});

test("job running: a tank's texture counter, never file names", () => {
  const job = { id: 1, label: "Tiger", target: "a", status: "running", percent: 25, tank: "tiger", current: 12, total: 48,
    detail: "tiger: hull_AM.dds (4096x4096)" };
  assert.equal(run({ jobs: [job] }).text, "25% done · 12 of 48 textures");
  const batch = run({ jobs: [{ ...job, status: "done" }, { ...job, id: 2, current: 60 }] });
  assert.equal(batch.text, "Step 2 of 2 · Tiger · 48 of 48 textures");
  assert.equal(apply.textureCounter({ ...job, tank: null }), "", "upscale or core steps have no tank");
  assert.equal(apply.textureCounter({ ...job, total: 0 }), "");
});

test("patch day: one line only when the game changed and options are paused", () => {
  const status = (patch) => ({ client: { version: "2.4.3.0" }, client_patch: patch });
  assert.equal(apply.patchDayLine(status({ match: true, verified_version: "2.4.2.1", paused: [] })), "");
  assert.equal(apply.patchDayLine(status({ match: false, verified_version: "2.4.2.1", paused: [] })), "");
  assert.equal(apply.patchDayLine({ client: {} }), "");
  assert.equal(apply.patchDayLine(status({ match: false, verified_version: "2.4.2.1", paused: ["water_effects"] })),
    "Game version 2.4.3.0 isn't supported yet: 1 graphics option is paused until WOT G.I.M is updated. "
    + "Tank textures and Camera Studio still work.");
  assert.match(apply.patchDayLine(status({ match: false, paused: ["dynamic_shadows", "exe_shadow_patch"] })),
    /: 2 graphics options are paused/);
});

test("install health: first problem plus a count, nothing when healthy", () => {
  assert.equal(apply.installHealthLine({}), "");
  assert.equal(apply.installHealthLine({ install_health: { problems: [] } }), "");
  assert.equal(apply.installHealthLine({ install_health: { problems: ["a.wotmod is missing from the game"] } }),
    "a.wotmod is missing from the game.");
  assert.equal(apply.installHealthLine({ install_health: { problems: ["One", "Two", "Three"] } }), "One (+2 more).");
});

test("the install step reads as Applying", () => {
  assert.equal(apply.jobTitle({ label: "Install into the game", target: "deploy" }, 1), "Applying…");
});

test("job running wins over a running game and pending changes", () => {
  const s = run({ gameRunning: true, plan: { ...emptyPlan(), core_build: true }, jobRunning: true });
  assert.equal(s.kind, "working");
});

test("last run failed: from the server outcome, with Try again and Show log", () => {
  const failed = { ok: false, message: "Disk is full" };
  const s = run({ lastOutcome: failed, plan: { ...emptyPlan(), tanks_build: ["a"] } });
  assert.equal(s.kind, "failed");
  assert.equal(s.title, "That didn't work");
  assert.equal(s.text, "Disk is full");
  assert.deepEqual(ids(s).slice(0, 2), ["apply", "showLog"]);
  assert.equal(main(s).label, "Try again");
  assert.equal(run({ lastOutcome: failed, gameRunning: true, plan: { ...emptyPlan(), tanks_build: ["a"] } }).buttons[0].disabled, true);
});

test("a cancelled run, a successful run and a verify report are not failures", () => {
  const plan = { ...emptyPlan(), tanks_build: ["a"] };
  for (const outcome of [{ ok: false, cancelled: true, message: "Build cancelled" }, { ok: true, message: "done" },
    { ok: false, message: "Verification found issues", checks: [{ ok: false }] }, null]) {
    assert.equal(run({ lastOutcome: outcome, plan }).kind, "changes");
  }
});

test("an old failure disappears when nothing is pending, and a new edit takes over", () => {
  const failed = { ok: false, message: "Disk is full" };
  assert.equal(run({ lastOutcome: failed }).kind, "up-to-date");
  const diff = { hasChanges: true, items: ["Vehicle Tiger"], payload: { patch: {} } };
  assert.equal(run({ lastOutcome: failed, diff, plan: { ...emptyPlan(), tanks_build: ["a"] } }).kind, "changes");
});

test("change counting: one per tank, core, camouflages, attachments, studio and patch", () => {
  const plan = { ...emptyPlan(), core_build: true, tanks_build: ["a", "b"], tanks_sync: ["a", "c"], camos_sync: true,
    attachments_action: "build", replay_studio_action: "sync", native_apply: true, superseded_remove: ["old.wotmod"] };
  const units = applyUnits(plan, names);
  assert.deepEqual(units.map((u) => u.id), ["core", "tank:a", "tank:b", "tank:c", "camos", "attachments", "studio", "old", "patch"]);
  assert.equal(run({ plan }).title, "9 changes ready");
  assert.equal(run({ plan: { ...plan, core_build: false, core_sync: true } }).count, 9);
});

test("a draft edit and the rebuild it causes count once", () => {
  const diff = { hasChanges: true, items: ["Vehicle Tiger", "Shadow & proxy settings"], payload: { patch: {} } };
  const s = run({ diff, plan: { ...emptyPlan(), tanks_build: ["a"] } });
  assert.equal(s.count, 1);
  assert.equal(s.title, "1 change ready");
});

test("an edit that rebuilds nothing counts its own items (as settings); a loading preview waits", () => {
  const diff = { hasChanges: true, items: ["GPU device", "NPU"], payload: { patch: {} } };
  assert.equal(run({ diff }).title, "2 settings changed");
  const waiting = run({ diff, plan: null });
  assert.equal(waiting.kind, "changes");
  assert.equal(waiting.text, "Working out what will change…");
  assert.equal(main(waiting).disabled, true);
  const broken = run({ diff, plan: null, planError: "Preview failed" });
  assert.equal(broken.text, "Preview failed");
  assert.ok(ids(broken).includes("retryPlan"));
});

test("blocked parts are listed as notes and details, not counted", () => {
  const plan = { ...emptyPlan(), camos_error: "Texture missing", native_blocked_reason: "Wrong game version", tanks_build: ["a"] };
  const s = run({ plan });
  assert.equal(s.count, 1);
  assert.deepEqual(s.notes, ["Camouflages: Texture missing", "Game program changes: Wrong game version"]);
  assert.equal(s.groups.at(-1).label, "Can't apply");
});

test("package errors with nothing to run are a warning, not 'up to date'", () => {
  const cases = [
    ["camos_error", "Camouflages: Texture missing", "openCamos"],
    ["attachments_error", "3D attachments: Bad part", "openAttachments"],
    ["replay_studio_error", "Camera Studio: Build failed", "openReplays"],
  ];
  for (const [key, note, navId] of cases) {
    const s = run({ plan: { ...emptyPlan(), [key]: note.split(": ")[1] } });
    assert.equal(s.kind, "blocked");
    assert.equal(s.tone, "warn");
    assert.equal(s.text, note);
    assert.deepEqual(ids(s), [navId, "details"]);
    assert.equal(s.groups.at(-1).label, "Can't apply");
  }
  const two = run({ plan: { ...emptyPlan(), camos_error: "a", attachments_error: "b" } });
  assert.equal(two.text, "Camouflages: a (and 1 more)");
  assert.deepEqual(ids(two), ["details"]);
});

test("a blocked graphics patch warns only when a native feature is switched on", () => {
  const plan = { ...emptyPlan(), native_blocked_reason: "Client version mismatch" };
  const wanted = run({ plan, shadows: { exe_shadow_patch: true } });
  assert.equal(wanted.kind, "blocked");
  assert.equal(wanted.text, "Shadow program patch: Client version mismatch");
  assert.deepEqual(ids(wanted), ["openGraphics", "details"]);
  const cpuWanted = run({ plan, shadows: { cpu_opt: true } });
  assert.equal(cpuWanted.kind, "blocked");
  assert.equal(cpuWanted.text, "CPU optimizer: Client version mismatch");
  assert.deepEqual(ids(cpuWanted), ["openGraphics", "details"]);
  assert.equal(run({ plan, shadows: { dynamic_shadows: true } }).kind, "up-to-date");
});

test("a foreign package in the way of ours is a warning with its reason", () => {
  const reason = "Another mod already uses the name zzz_wotgim_core.wotmod in mods";
  const s = run({ plan: { ...emptyPlan(), package_errors: [reason] } });
  assert.equal(s.kind, "blocked");
  assert.equal(s.text, `Mod package: ${reason}`);
  const partial = run({ plan: { ...emptyPlan(), package_errors: [reason], tanks_build: ["a"] } });
  assert.equal(partial.kind, "changes");
  assert.deepEqual(partial.notes, [`Mod package: ${reason}`]);
});

test("errors next to runnable work still offer Apply, with the warning shown", () => {
  const s = run({ plan: { ...emptyPlan(), camos_error: "Texture missing", tanks_build: ["a"] } });
  assert.equal(s.kind, "changes");
  assert.equal(main(s).id, "apply");
  assert.deepEqual(s.notes, ["Camouflages: Texture missing"]);
});

test("graphics options are counted from the settings", () => {
  assert.equal(countGraphicsOptions({ dynamic_shadows: true, exe_shadow_patch: true, ground_relief: true, atlas_scale: 3 }), 2);
  assert.equal(countGraphicsOptions(undefined), 0);
});

test("the progress line names the part and never a texture file", () => {
  const job = (extra) => ({ id: 2, label: "x", target: null, status: "running", percent: 10,
    detail: "Upscaling tiger_hull_AM.dds", ...extra });
  const text = (target, label, done = "Done") => run({ jobs: [
    { id: 1, label: "Graphics pack", target: "core", status: "done", percent: 100, detail: done },
    job({ target, label }), { id: 3, label: "Sync b", target: "b", status: "queued", percent: 0, detail: "" }] }).text;
  assert.equal(text("attachments", "3D Attachments"), "Step 2 of 3 · 3D attachments");
  assert.equal(text("camos", "Camouflages"), "Step 2 of 3 · Camouflages");
  assert.equal(text("core", "Graphics pack"), "Step 2 of 3 · Graphics pack");
  assert.equal(text("a", "Sync Tiger"), "Step 2 of 3 · Tiger");
  assert.doesNotMatch(text("a", "Tiger"), /\.dds/);
  const single = run({ jobs: [job({ target: "a", label: "Tiger" })] });
  assert.doesNotMatch(single.text, /\.dds/);
});

test("polling the game is asked for only while changes wait or a run failed", () => {
  const core = { ...emptyPlan(), core_build: true };
  assert.equal(run({ plan: core }).pollGame, true);
  assert.equal(run({ plan: core, gameRunning: true }).pollGame, true);
  assert.equal(run({ lastOutcome: { ok: false, message: "x" }, plan: core }).pollGame, true);
  assert.equal(run({}).pollGame, false);
  assert.equal(run({ jobRunning: true }).pollGame, false);
  assert.equal(run({ status: okStatus([]) }).pollGame, false);
});

test("an unknown game state (null) is treated as not running", () => {
  const s = run({ gameRunning: null, plan: { ...emptyPlan(), core_build: true } });
  assert.equal(s.kind, "changes");
});

test("a draft with a game folder that has no game says so, instead of waiting for ever", () => {
  const diff = { hasChanges: true, items: ["Game folder"], payload: { patch: { game_dir: "C:/nope" } } };
  const s = run({ status: { client: { valid: false }, tanks: [] }, plan: { ...emptyPlan(), valid: false }, diff });
  assert.equal(s.kind, "bad-folder");
  assert.equal(s.text, "World of Tanks isn't in that folder.");
  assert.deepEqual(ids(s), ["chooseFolder", "discard"]);
  assert.equal(main(s).label, "Choose folder");
  // Still waiting for the plan: no verdict yet.
  assert.equal(run({ status: { client: { valid: false }, tanks: [] }, plan: null, diff }).kind, "changes");
});

test("first-Apply reminder adapts to applied textures, soft building shadows and SSR, and stays silent on unconfirmed state", () => {
  const done = { ok: true, message: "Done" };
  const syncedTank = tank("a", { synced: true });
  const features = (soft, ssr) => ({
    soft_scenery_shadows: { state: soft },
    screen_space_reflections: { state: ssr },
  });

  // Texture-only (tank, camos, or attachments)
  const texOnly = run({ status: okStatus([syncedTank]), lastOutcome: done, firstStart: true, shadows: {} });
  assert.equal(texOnly.firstApply, true);
  assert.deepEqual(texOnly.notes, ["In WoT, set Texture Quality to Maximum."]);
  const camosOnly = run({
    status: { ...okStatus([tank("a", { enabled: false })]), camos: { enabled: true, synced: true } },
    lastOutcome: done, firstStart: true,
  });
  assert.deepEqual(camosOnly.notes, ["In WoT, set Texture Quality to Maximum."]);
  const attachOnly = run({
    status: { ...okStatus([tank("a", { enabled: false })]), attachments: { installed: true, error: "" } },
    lastOutcome: done, firstStart: true,
  });
  assert.deepEqual(attachOnly.notes, ["In WoT, set Texture Quality to Maximum."]);

  // Graphics-only (0 tanks after "Apply without a tank" -> first-tank state)
  const gfxBoth = run({
    status: { ...okStatus([]), shadow_features: features("applied", "applied") },
    lastOutcome: done, firstStart: true, shadows: {},
  });
  assert.equal(gfxBoth.kind, "first-tank");
  assert.equal(gfxBoth.firstApply, true);
  assert.deepEqual(gfxBoth.notes, ["In WoT, set Shadow Quality to Maximum and keep SSR on."]);

  const gfxShadow = run({
    status: { ...okStatus([tank("a", { enabled: false })]), shadow_features: features("applied", "off") },
    lastOutcome: done, firstStart: true,
  });
  assert.deepEqual(gfxShadow.notes, ["In WoT, set Shadow Quality to Maximum."]);

  const gfxSharpShadow = run({
    status: {
      ...okStatus([tank("a", { enabled: false })]),
      shadow_features: { ...features("off", "off"), sharp_scenery_shadows: { state: "applied" } },
    },
    lastOutcome: done, firstStart: true,
  });
  assert.deepEqual(gfxSharpShadow.notes, ["In WoT, set Shadow Quality to Maximum."]);

  const gfxSsr = run({
    status: { ...okStatus([tank("a", { enabled: false })]), shadow_features: features("off", "applied") },
    lastOutcome: done, firstStart: true,
  });
  assert.deepEqual(gfxSsr.notes, ["In WoT, keep SSR on."]);

  // Mixed textures + soft building shadows + SSR
  const mixed = run({
    status: { ...okStatus([syncedTank]), shadow_features: features("applied", "applied") },
    lastOutcome: done, firstStart: true,
  });
  assert.deepEqual(mixed.notes, ["In WoT, set Texture Quality and Shadow Quality to Maximum and keep SSR on."]);

  // Neither (e.g. only water/CPU opt) -> no misleading advice
  const neither = run({
    status: { ...okStatus([tank("a", { synced: false })]), shadow_features: features("pending", "paused") },
    lastOutcome: done, firstStart: true,
    shadows: { soft_scenery_shadows: true, screen_space_reflections: true },
  });
  assert.deepEqual(neither.notes, []);

  // Pending edit, missing shadow_features, or failed build never triggers advice
  const pendingEdit = run({
    status: { ...okStatus([syncedTank]), shadow_features: features("applied", "applied") },
    diff: { hasChanges: true, items: ["Quality"], payload: {} },
    lastOutcome: done, firstStart: true,
  });
  assert.equal(pendingEdit.firstApply, false);
  const failed = run({
    status: { ...okStatus([syncedTank]), shadow_features: features("applied", "applied") },
    plan: { ...emptyPlan(), tanks_build: ["a"] },
    lastOutcome: { ok: false, message: "Build failed" }, firstStart: true,
  });
  assert.equal(failed.kind, "failed");
  assert.equal(failed.notes.some((n) => n.startsWith("In WoT")), false);
  const noFeatures = run({
    status: okStatus([tank("a", { enabled: false })]),
    lastOutcome: done, firstStart: true,
    shadows: { soft_scenery_shadows: true, screen_space_reflections: true },
  });
  assert.deepEqual(noFeatures.notes, []);
});

test("a finished apply says where the result is; a failure gives a next step", () => {
  const status = okStatus([tank("a", { synced: true })]);
  const ok = run({ status, lastOutcome: { ok: true, action: "apply" }, shadows: {} });
  assert.deepEqual([ok.kind, ok.title, ok.text], ["up-to-date", "Your changes are in the game", "Start World of Tanks to see them."]);
  assert.deepEqual([...ok.notes], ["In WoT, set Texture Quality to Maximum."]);
  assert.equal(run({ status, lastOutcome: { ok: true, action: "apply", played: true } }).title, "Your game is up to date");
  // Not after another kind of job, and not while the game is already running.
  for (const input of [{ lastOutcome: { ok: true, action: "setup" } }, { lastOutcome: { ok: true, action: "apply" }, gameRunning: true }]) {
    assert.equal(run({ status, ...input }).title, "Your game is up to date");
  }
  const failed = run({ status, plan: { ...emptyPlan(), tanks_build: ["a"] }, lastOutcome: { ok: false, message: "Disk full", code: "io_error" } });
  assert.equal(failed.kind, "failed");
  assert.match(failed.notes.at(-1), /free disk space/);
  assert.ok(failed.buttons.some((b) => b.id === "exportDiag"));
  const unknown = run({ status, plan: { ...emptyPlan(), tanks_build: ["a"] }, lastOutcome: { ok: false, message: "x" } });
  assert.match(unknown.notes.at(-1), /^Try again\./);
});

test("elapsed time follows observed work and confirmed success only", () => {
  assert.match(run({ jobRunning: true, elapsedMs: 65001 }).text, /1:05 elapsed/);
  const lastOutcome = { ok: true, action: "apply" };
  assert.match(run({ lastOutcome, elapsedMs: 65001 }).text, /Finished in 1:05/);
  assert.doesNotMatch(run({ lastOutcome: { ...lastOutcome, played: true }, elapsedMs: 65001 }).text, /1:05/);
});

test("the working note asks to keep the game closed only for jobs that write to it", () => {
  const note = (...targets) => run({ status: okStatus(), jobRunning: true,
    jobs: targets.map((target) => ({ status: "running", target, label: "x" })) }).notes[0];
  for (const targets of [["apply"], ["stock"], ["auto_delta"], ["maus", "deploy"]]) assert.match(note(...targets), /Keep World of Tanks closed/);
  for (const targets of [["verify"], ["cache-check"], ["storage:migrate"], ["setup:tools"], ["prepare_delta"], ["maus", "t34"]]) {
    assert.equal(note(...targets), "You can keep using the app.", targets.join());
  }
});

test("native apply wording distinguishes CPU optimizer, shadow patch, removals and ambiguous plans", () => {
  const nsBase = { exe_state: "STOCK", proxy_state: "absent", cpu_opt_state: "absent",
    exe_matches: true, proxy_matches: true, cpu_opt_matches: true };

  // CPU optimizer install, update, removal
  const cpuInstall = run({
    status: { ...okStatus(), native_shadow: { ...nsBase, cpu_opt_matches: false } },
    plan: { ...emptyPlan(), native_apply: true },
    shadows: { cpu_opt: true },
  });
  assert.equal(cpuInstall.text, "Installs the CPU optimizer.");
  assert.deepEqual(cpuInstall.groups, [{ label: "Game program changes", items: ["Install CPU optimizer"] }]);

  const cpuUpdate = run({
    status: { ...okStatus(), native_shadow: { ...nsBase, cpu_opt_state: "outdated", cpu_opt_matches: false } },
    plan: { ...emptyPlan(), native_apply: true },
    shadows: { cpu_opt: true },
  });
  assert.equal(cpuUpdate.text, "Updates the CPU optimizer.");
  assert.deepEqual(cpuUpdate.groups, [{ label: "Game program changes", items: ["Update CPU optimizer"] }]);

  // Faster render-state lookup is a setting of the optimizer
  for (const on of [true, false]) {
    const draft = {
      plan: { ...emptyPlan(), native_apply: true },
      diff: { hasChanges: true, items: ["Graphics options"], payload: { patch: { shadows: { pipeline_hash_opt: on } } } },
      shadows: { cpu_opt: true, pipeline_hash_opt: on },
    };
    const installed = { ...nsBase, cpu_opt_state: "current" };
    assert.equal(run({ ...draft, status: { ...okStatus(), native_shadow: installed } }).text, "Updates the CPU optimizer. Saves your settings too.");
    // Without a readable game EXE the draft alone names the change; the optimizer itself stays on.
    draft.diff.payload.patch.shadows.fast_taa = true;
    draft.shadows = { ...draft.shadows, universal_atlas: true, fast_taa: true };
    const unknown = run({ ...draft, status: { ...okStatus(), native_shadow: { ...installed, exe_state: "UNKNOWN" } } });
    assert.match(unknown.text, /updates CPU optimizer/);
  }

  const cpuRemove = run({
    status: { ...okStatus(), native_shadow: { ...nsBase, cpu_opt_state: "current", cpu_opt_matches: false } },
    plan: { ...emptyPlan(), native_apply: true },
    shadows: { cpu_opt: false },
  });
  assert.equal(cpuRemove.text, "Removes CPU optimizer.");
  assert.deepEqual(cpuRemove.groups, [{ label: "Will be removed", items: ["CPU optimizer"] }]);

  // Shadow patch install, update, removal (even when cpu_opt was saved on and turned off in draft)
  const shadowInstall = run({
    status: { ...okStatus(), native_shadow: { ...nsBase, exe_matches: false, cpu_opt_matches: false } },
    plan: { ...emptyPlan(), native_apply: true },
    diff: { hasChanges: true, items: ["Graphics options"], payload: { patch: { shadows: { exe_shadow_patch: true, cpu_opt: false } } } },
    shadows: { exe_shadow_patch: true, cpu_opt: false },
  });
  assert.equal(shadowInstall.text, "Installs Longer shadow distance. Saves your settings too.");

  const shadowRemove = run({
    status: { ...okStatus(), native_shadow: { ...nsBase, exe_state: "SHADOWS_ONLY", exe_matches: false } },
    plan: { ...emptyPlan(), native_apply: true },
    shadows: { exe_shadow_patch: false, cpu_opt: false },
  });
  assert.equal(shadowRemove.text, "Removes Shadow program patch.");
  assert.deepEqual(shadowRemove.groups, [{ label: "Will be removed", items: ["Shadow program patch"] }]);

  // Ambiguous / missing native_shadow falls back to neutral wording
  const ambiguous = run({
    status: okStatus(),
    plan: { ...emptyPlan(), native_apply: true },
    shadows: { cpu_opt: true },
  });
  assert.equal(ambiguous.text, "Applies game program changes.");
  assert.deepEqual(ambiguous.groups, [{ label: "Game program changes", items: ["Game program changes"] }]);

  // Job part name for native
  assert.equal(apply.jobPartName({ target: "native", label: "Graphics patch" }), "Game program");

  // diagnostic_logs change on CPU-opt-only profile describes CPU optimizer, not generic game program changes
  const diagCpuOnly = run({
    status: { ...okStatus(), native_shadow: { ...nsBase, cpu_opt_state: "current" } },
    plan: { ...emptyPlan(), native_apply: true },
    diff: { hasChanges: true, items: ["Graphics options"], payload: { patch: { shadows: { diagnostic_logs: false } } } },
    shadows: { cpu_opt: true, diagnostic_logs: false },
  });
  assert.equal(diagCpuOnly.text, "Updates the CPU optimizer. Saves your settings too.");
  assert.deepEqual(diagCpuOnly.groups, [
    { label: "Your edits", items: ["Graphics options"] },
    { label: "Game program changes", items: ["Update CPU optimizer"] },
  ]);
});

test("failed setup, rebuild, and stock outcomes never misroute Try again to applyToGame", () => {
  // Failed setup keeps the setup CTA with failure message visible
  const setup = { items: [{ state: "action", title: "DirectML", action: "directml" }] };
  const setupFail = run({
    status: okStatus([]),
    plan: { ...emptyPlan(), core_build: true },
    setup,
    lastOutcome: { ok: false, action: "setup", message: "DirectML download failed" },
  });
  assert.equal(setupFail.kind, "setup");
  assert.equal(main(setupFail).id, "setup");
  assert.equal(ids(setupFail).includes("apply"), false);
  assert.ok(setupFail.notes.includes("DirectML download failed"));

  // Failed manual rebuild surfaces its error even when pending === false, and does not route to apply
  const rebuildClean = run({
    lastOutcome: { ok: false, action: "rebuild", target: "core", message: "Core build failed" },
  });
  assert.equal(rebuildClean.kind, "failed");
  assert.equal(rebuildClean.text, "Core build failed");
  assert.equal(main(rebuildClean).id, "rebuild");
  assert.equal(ids(rebuildClean).includes("apply"), false);

  const rebuildNoTarget = run({
    plan: { ...emptyPlan(), tanks_build: ["a"] },
    lastOutcome: { ok: false, action: "rebuild", message: "Build failed" },
  });
  assert.equal(rebuildNoTarget.kind, "failed");
  assert.equal(ids(rebuildNoTarget).includes("apply"), false);
  assert.equal(main(rebuildNoTarget).id, "showLog");

  // Failed stock never offers apply as Try again
  const stockClean = run({
    lastOutcome: { ok: false, action: "stock", message: "File locked" },
  });
  assert.equal(stockClean.kind, "failed");
  assert.equal(ids(stockClean).includes("apply"), false);
  assert.equal(main(stockClean).id, "showLog");

  const stockPending = run({
    plan: { ...emptyPlan(), core_build: true },
    lastOutcome: { ok: false, action: "stock", message: "File locked" },
  });
  assert.equal(stockPending.kind, "failed");
  assert.equal(ids(stockPending).includes("apply"), false);
});

test("settings that touch nothing in the game: Save, not Apply to game", () => {
  const one = { hasChanges: true, items: ["Compute mode"], payload: { patch: { compute_mode: "cpu" } } };
  const s = run({ diff: one });
  assert.equal(s.kind, "save-only");
  assert.equal(s.title, "1 setting changed");
  assert.equal(s.text, "Compute mode. Nothing to change in the game.");
  assert.deepEqual(ids(s), ["save", "discard"]);
  assert.equal(main(s).label, "Save");
  const two = { ...one, items: ["Compute mode", "NPU"] };
  assert.equal(run({ diff: two }).title, "2 settings changed");
  assert.equal(run({ diff: two, saving: true }).buttons[0].label, "Saving…");
  // A running game does not matter when nothing goes to the game.
  assert.equal(run({ diff: one, gameRunning: true }).kind, "save-only");
  // A pending rebuild keeps the normal Apply flow.
  assert.equal(run({ diff: one, plan: { ...emptyPlan(), core_build: true } }).kind, "changes");
});

test("apply summary names exact pending graphics options, combined native+CPU changes, int values, and save-only graphics edits", () => {
  const nsBase = { exe_state: "PATCHED", proxy_state: "current", cpu_opt_state: "absent",
    exe_matches: true, proxy_matches: true, cpu_opt_matches: true };

  // Saved pending VFS + native options name exact features without a draft diff
  const savedPending = run({
    status: {
      ...okStatus(),
      native_shadow: { ...nsBase, proxy_matches: false },
      shadow_features: {
        water_effects: { state: "pending", detail: "Apply to game to use this" },
        screen_space_reflections: { state: "pending", detail: "Apply to game to use this" },
        own_tank_sss: { state: "pending", detail: "Apply to game to use this" },
      },
    },
    plan: { ...emptyPlan(), core_build: true, tanks_build: ["a"], native_apply: true },
    shadows: { water_effects: true, screen_space_reflections: true, own_tank_sss: true },
  });
  assert.equal(
    savedPending.text,
    "Builds Graphics pack (Water trails for every tank) and Tiger · Updates Better reflections and Crisp own-tank shadows."
  );

  // Combined native_shadow + cpu_opt change stays specific instead of generic fallback
  const bothNative = run({
    status: { ...okStatus(), native_shadow: { ...nsBase, proxy_matches: false, cpu_opt_matches: false } },
    plan: { ...emptyPlan(), native_apply: true },
    diff: { hasChanges: true, items: ["Graphics options"], payload: { patch: { shadows: { fast_taa: true, cpu_opt: true } } } },
    shadows: { fast_taa: true, cpu_opt: true },
  });
  assert.equal(bothNative.text, "Updates TAA V8 and installs the CPU optimizer. Saves your settings too.");

  // Int option edit includes its target value
  const intEdit = run({
    status: { ...okStatus(), native_shadow: { ...nsBase, proxy_matches: false } },
    plan: { ...emptyPlan(), native_apply: true },
    diff: { hasChanges: true, items: ["Graphics options"], payload: { patch: { shadows: { atlas_scale: 4 } } } },
    shadows: { universal_atlas: true, atlas_scale: 4 },
  });
  assert.equal(intEdit.text, "Updates Shadow detail 4×. Saves your settings too.");

  // Turning off one native option while shadow patch stays installed reads as "turns off"
  const subsetOff = run({
    status: { ...okStatus(), native_shadow: { ...nsBase, proxy_matches: false } },
    plan: { ...emptyPlan(), native_apply: true },
    diff: { hasChanges: true, items: ["Graphics options"], payload: { patch: { shadows: { sharp_scenery_shadows: false } } } },
    shadows: { universal_atlas: true, sharp_scenery_shadows: false },
  });
  assert.equal(subsetOff.text, "Turns off Extended scenery detail. Saves your settings too.");

  // Reverting a saved-pending option in draft omits it from the summary
  const reverted = run({
    status: {
      ...okStatus(),
      native_shadow: { ...nsBase, proxy_matches: false },
      shadow_features: {
        fast_taa: { state: "pending", detail: "Apply to game to use this" },
        own_tank_sss: { state: "pending", detail: "Apply to game to use this" },
      },
    },
    plan: { ...emptyPlan(), native_apply: true },
    diff: { hasChanges: true, items: ["Graphics options"], payload: { patch: { shadows: { fast_taa: false } } } },
    shadows: { universal_atlas: true, fast_taa: false, own_tank_sss: true },
  });
  assert.equal(reverted.text, "Updates Crisp own-tank shadows. Saves your settings too.");

  // Save-only diagnostic_logs edit expands "Graphics options"
  const diagSaveOnly = run({
    diff: { hasChanges: true, items: ["Graphics options"], payload: { patch: { shadows: { diagnostic_logs: false } } } },
    shadows: { diagnostic_logs: false },
  });
  assert.equal(diagSaveOnly.kind, "save-only");
  assert.equal(diagSaveOnly.text, "Diagnostic logs. Nothing to change in the game.");

  // Unknown/missing-exe pending details are ignored (not misclassified as enabling or reverting)
  const unverifiedPending = run({
    status: {
      ...okStatus(),
      shadow_features: {
        fast_taa: { state: "pending", detail: "WorldOfTanks.exe wasn't found" },
        own_tank_sss: { state: "pending", detail: "Couldn't check the game" },
      },
    },
    plan: { ...emptyPlan(), native_apply: true },
    shadows: null,
  });
  assert.equal(unverifiedPending.text, "Applies game program changes.");

  const draftOverUnverified = run({
    status: {
      ...okStatus(),
      native_shadow: { ...nsBase, proxy_matches: false },
      shadow_features: {
        fast_taa: { state: "pending", detail: "Couldn't check the game" },
      },
    },
    plan: { ...emptyPlan(), native_apply: true },
    diff: { hasChanges: true, items: ["Graphics options"], payload: { patch: { shadows: { fast_taa: false } } } },
    shadows: { universal_atlas: true, fast_taa: false },
  });
  assert.equal(draftOverUnverified.text, "Turns off TAA V8. Saves your settings too.");

  // 3+ native options plus CPU optimizer keeps "CPU optimizer" visible in unit label
  const manyPlusCpu = applyUnits(
    { ...emptyPlan(), native_apply: true },
    names,
    {
      status: { ...okStatus(), native_shadow: { ...nsBase, proxy_matches: false, cpu_opt_matches: false } },
      diff: {
        hasChanges: true,
        items: ["Graphics options"],
        payload: { patch: { shadows: { fast_taa: true, own_tank_sss: true, sharp_scenery_shadows: true, cpu_opt: true } } },
      },
      shadows: { universal_atlas: true, fast_taa: true, own_tank_sss: true, sharp_scenery_shadows: true, cpu_opt: true },
    },
  );
  assert.equal(manyPlusCpu[0].label, "Extended scenery detail, Crisp own-tank shadows, CPU optimizer and 1 more");
});
