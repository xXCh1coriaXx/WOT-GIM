import assert from "node:assert/strict";
import test from "node:test";
import fs from "node:fs";
import vm from "node:vm";
import path from "node:path";

// The page's ES modules are evaluated as one scope here, so a test can replace a function (a render hook, apiFetch,
// toast) the way a bare script could: imports are read-only bindings. Imports and `export` are stripped.
const guiJs = path.join(import.meta.dirname, "..", "unified", "gui_static", "js");
const readModule = (file) => fs.readFileSync(path.join(guiJs, file + ".js"), "utf8")
  .replace(/^import\s[^;]*;\r?\n/gm, "").replace(/^(\s*)export\s+/gm, "$1");
const bundle = (files) => '"use strict";\n' + files.map(readModule).join("\n");

const files = ["state", "api", "core", "graphics_schema", "apply", "tanks", "draft", "shell", "dashboard", "vehicles", "shadows", "settings"];
const source = bundle(files) + `
  const realRenderApplyArea = renderApplyArea;
  for (const name of ["renderAll", "renderMyTanks", "renderApplyArea", "renderTabDots", "renderActivityQueue", "updateBuildingBadges",
    "updateCamoControls", "renderVehicleHeader", "updateMaintenanceButtons", "renderSetup", "setDrawerOpen", "renderGameStatus"]) {
    globalThis[name] = () => {};
  }
  refreshStatus = async () => {};
  scheduleRefreshStatus = () => { globalThis.statusRefreshes += 1; };
  scheduleRefreshStorage = () => {};
  toast = (message, kind) => globalThis.toasts.push([message, kind]);
  showVerifyResults = (checks) => globalThis.verifyShown.push(checks);
  confirmDialog = async (options) => { globalThis.confirms.push(options); return globalThis.confirmAnswer; };
  openConfigConflictDialog = async () => globalThis.conflictAnswer;
  globalThis.testUI = {
    state, flushUnsavedEdits, commitSavedConfig, computeConfigDiff, applyToGame, discardWithConfirm, saveForLater,
    connectSSE, setJobRunning, currentApplyState, renderApplyArea: realRenderApplyArea, setApi: (fn) => { apiFetch = fn; }, customizationAlerts, declineNewCustomization,
  };
`;

class FakeEventSource {
  constructor() { this.listeners = new Map(); FakeEventSource.latest = this; }
  addEventListener(name, fn) { this.listeners.set(name, [...(this.listeners.get(name) || []), fn]); }
  emit(name, payload = {}) { for (const fn of this.listeners.get(name) || []) fn({ data: JSON.stringify(payload) }); }
  close() {}
}

function load() {
  const elements = new Map();
  const make = (id) => ({
    id,
    classList: { contains: () => false, toggle() {} },
    hidden: false,
    textContent: "",
    innerHTML: "",
    dataset: {},
    style: {},
    setAttribute() {},
    contains: () => false,
    querySelector: selector => selector === ".apply-text" ? element(id + "-text") : null,
    disabled: false,
  });
  const element = (id) => {
    if (!elements.has(id)) elements.set(id, make(id));
    return elements.get(id);
  };
  const context = {
    document: { getElementById: element, querySelectorAll: () => [], querySelector: () => null },
    window: {}, performance, URLSearchParams, EventSource: FakeEventSource, console, setTimeout, clearTimeout,
    setInterval: () => 0, clearInterval: () => {},
    toasts: [], verifyShown: [], confirms: [], confirmAnswer: true, conflictAnswer: "keep", statusRefreshes: 0,
  };
  vm.runInNewContext(source, context);
  const ui = context.testUI;
  const config = {
    game_dir: "C:/WoT", profile: "enthusiast", defaults: { tank_am_scale: 4, tank_anm_scale: 2, camo_scale: 4 },
    shadows: {}, tanks: [{ key: "t1", display_name: "Tiger", enabled: true }],
  };
  ui.commitSavedConfig(config, "rev-1");
  return { ui, context, element };
}

const calls = (ui, handler) => {
  const log = [];
  ui.setApi(async (url, opts = {}) => {
    if (url === "/api/ui-state") return {}; // the dirty flag report is not part of what these tests check
    log.push({ url, method: opts.method, body: opts.body });
    return handler(url, opts, log);
  });
  return log;
};

test("Apply to game saves first, then starts apply-core with an empty body", async () => {
  const { ui } = load();
  ui.state.draft.tanks[0].enabled = false;
  const log = calls(ui, (url) => (url === "/api/config"
    ? { config: JSON.parse(JSON.stringify(ui.state.draft)), revision: "rev-2" } : { ok: true }));
  await ui.applyToGame();
  assert.deepEqual(log.map((c) => [c.method, c.url]), [["PATCH", "/api/config"], ["POST", "/api/actions/apply-core"]]);
  assert.equal(log[1].body, "{}");
  assert.equal(ui.state.applying, false);
});

test("a failed save keeps the draft and never starts the apply", async () => {
  const { ui, context } = load();
  ui.state.draft.tanks[0].enabled = false;
  const log = calls(ui, () => { const err = new Error("Disk error"); err.status = 500; throw err; });
  await ui.applyToGame();
  assert.deepEqual(log.map((c) => c.url), ["/api/config"]);
  assert.equal(ui.state.draft.tanks[0].enabled, false);
  assert.equal(ui.computeConfigDiff(ui.state.savedConfig, ui.state.draft).hasChanges, true);
  assert.deepEqual([...context.toasts.at(-1)], ["Disk error", "err"]);
  assert.equal(ui.state.applying, false);
});

test("a save conflict answered with Keep editing keeps the draft and applies nothing", async () => {
  const { ui, context } = load();
  ui.state.draft.profile = "midrange";
  context.conflictAnswer = "keep";
  const log = calls(ui, () => {
    const err = new Error("Conflict");
    err.status = 409;
    err.data = { code: "config_conflict", conflicts: [], server_config: JSON.parse(JSON.stringify(ui.state.savedConfig)), server_revision: "rev-9" };
    throw err;
  });
  await ui.applyToGame();
  assert.equal(log.some((c) => c.url === "/api/actions/apply-core"), false);
  assert.equal(ui.state.draft.profile, "midrange");
});

test("Discard asks first and keeps the draft when the answer is no", async () => {
  const { ui, context } = load();
  ui.state.draft.profile = "midrange";
  ui.state.draft.tanks[0].enabled = false;
  context.confirmAnswer = false;
  await ui.discardWithConfirm();
  assert.equal(context.confirms.length, 1);
  assert.match(context.confirms[0].text, /2 unsaved changes/);
  assert.equal(context.confirms[0].danger, true);
  assert.equal(ui.state.draft.profile, "midrange");
  context.confirmAnswer = true;
  await ui.discardWithConfirm();
  assert.equal(ui.state.draft.profile, "enthusiast");
  assert.equal(ui.state.draft.tanks[0].enabled, true);
  context.confirms.length = 0;
  await ui.discardWithConfirm(); // nothing to discard: no question
  assert.equal(context.confirms.length, 0);
});

test("Save for later saves without applying", async () => {
  const { ui } = load();
  ui.state.draft.profile = "midrange";
  const log = calls(ui, () => ({ config: JSON.parse(JSON.stringify(ui.state.draft)), revision: "rev-2" }));
  await ui.saveForLater();
  assert.deepEqual(log.map((c) => c.url), ["/api/config"]);
  assert.equal(ui.computeConfigDiff(ui.state.savedConfig, ui.state.draft).hasChanges, false);
});

test("the server's last outcome survives a reload, and the next run clears it", () => {
  const { ui } = load();
  ui.connectSSE();
  const es = FakeEventSource.latest;
  es.emit("state", { jobs: [], running: false, revision: 4, last_outcome: { ok: false, message: "Disk is full", revision: 4 } });
  assert.equal(ui.state.lastOutcome.message, "Disk is full");
  es.emit("state", { jobs: [{ id: 1, status: "running", label: "Tiger", target: "t1", percent: 1 }], running: true, revision: 5, last_outcome: null });
  assert.equal(ui.state.lastOutcome, null);
  ui.state.lastOutcome = { ok: false, message: "old" };
  ui.setJobRunning(true);
  assert.equal(ui.state.lastOutcome, null);
});

test("the just-applied message is retired for a run this page did not watch, and stays retired", () => {
  const applied = { ok: true, action: "apply", revision: 4 };
  const reopened = load().ui;
  reopened.connectSSE();
  FakeEventSource.latest.emit("state", { jobs: [], running: false, revision: 4, last_outcome: applied });
  assert.equal(reopened.state.lastOutcome.played, true);

  const { ui } = load();
  ui.connectSSE();
  const es = FakeEventSource.latest;
  es.emit("state", { jobs: [], running: true, revision: 3, last_outcome: null });
  es.emit("state", { jobs: [], running: false, revision: 4, last_outcome: applied }); // finished during a reconnect
  assert.ok(!ui.state.lastOutcome.played);
  ui.state.lastOutcome.played = true;
  es.emit("state", { jobs: [], running: false, revision: 4, last_outcome: applied });
  assert.equal(ui.state.lastOutcome.played, true);
});

test("one finished step of a longer run refreshes the tank status", () => {
  const { ui, context } = load();
  ui.connectSSE();
  const es = FakeEventSource.latest;
  const jobs = (first) => [{ id: 1, status: first, label: "Tiger" }, { id: 2, status: "queued", label: "E50" }];
  es.emit("queue", { jobs: jobs("running"), revision: 5 });
  assert.equal(context.statusRefreshes, 0);
  es.emit("queue", { jobs: jobs("done"), revision: 6 });
  assert.equal(context.statusRefreshes, 1);
  es.emit("queue", { jobs: jobs("done"), revision: 7 });
  assert.equal(context.statusRefreshes, 1);
});

test("the done event records failure, cancel and success; verify results open the dialog", () => {
  const { ui, context } = load();
  ui.connectSSE();
  const es = FakeEventSource.latest;
  es.emit("done", { ok: false, message: "Disk is full", revision: 6 });
  assert.equal(ui.state.lastOutcome.message, "Disk is full");
  assert.deepEqual([...context.toasts.at(-1)], ["Disk is full", "err"]);
  es.emit("done", { ok: false, cancelled: true, message: "Build cancelled", revision: 7 });
  assert.deepEqual([...context.toasts.at(-1)], ["Build cancelled", "warn"]);
  es.emit("done", { ok: true, message: "2 tasks completed", revision: 8 });
  assert.equal(ui.state.lastOutcome.ok, true);
  es.emit("done", { ok: false, message: "Verification found issues", checks: [{ name: "x", ok: false }], revision: 9 });
  assert.equal(context.verifyShown.length, 1);
});

test("currentApplyState resolves removed tank .wotmod names using saved/status tank names", () => {
  const { ui } = load();
  ui.state.status = {
    client: { valid: true },
    config_revision: ui.state.configRevision,
    tanks: [{ key: "t1", display_name: "Tiger", wotmod: "wotgim_tank_t1.wotmod", enabled: false }],
    sync_plan: { valid: true, tanks_remove: ["wotgim_tank_t1.wotmod"] },
  };
  ui.state.draft.tanks[0].enabled = false;
  ui.state.savedConfig.tanks[0].enabled = false;
  const s = ui.currentApplyState();
  assert.equal(s.text, "Removes Tiger.");
});

test("Texture Quality warning is hidden for graphics-only installs and shown when textures are active", () => {
  const { ui, element } = load();
  ui.commitSavedConfig({
    game_dir: "C:/WoT", profile: "enthusiast", include_camos: false, attachment_ids: [],
    defaults: { tank_am_scale: 4, tank_anm_scale: 2, camo_scale: 4 },
    shadows: { dynamic_shadows: true }, tanks: [],
  }, "rev-1");
  ui.state.status = {
    client: { valid: true },
    config_revision: "rev-1",
    tanks: [],
    camos: { enabled: false, selected_count: 0 },
    attachments: { installed: false },
    preferences: { texture_quality: 2 },
    sync_plan: { valid: true },
  };
  ui.renderApplyArea();
  const visibleApply = () => element(element("applyBar").hidden ? "applyHero" : "applyBar").innerHTML;
  assert.doesNotMatch(visibleApply(), /Texture Quality isn't on Maximum/);

  // Adding an attachment shows the warning
  ui.state.draft.attachment_ids = [10];
  ui.renderApplyArea();
  assert.match(visibleApply(), /Texture Quality isn't on Maximum/);

  // Removing attachment and enabling camos with selected textures shows the warning
  ui.state.draft.attachment_ids = [];
  ui.state.draft.include_camos = true;
  ui.state.draft.camo_textures = ["camo/a.dds"];
  ui.renderApplyArea();
  assert.match(visibleApply(), /Texture Quality isn't on Maximum/);

  // Clearing camos and adding an enabled tank shows the warning
  ui.state.draft.include_camos = false;
  ui.state.draft.camo_textures = [];
  ui.state.draft.tanks = [{ key: "t1", display_name: "Tiger", enabled: true }];
  ui.renderApplyArea();
  assert.match(visibleApply(), /Texture Quality isn't on Maximum/);
});

test("Verify keeps a stale pack actionable through refresh and game exit until repaired", () => {
  const { ui, element } = load();
  ui.state.page = "shadows";
  ui.state.status = {
    client: { valid: true }, config_revision: ui.state.configRevision,
    tanks: ui.state.savedConfig.tanks, sync_plan: { valid: true, core_build: false },
  };
  ui.connectSSE();
  const es = FakeEventSource.latest;
  const checks = [{ name: "Graphics pack", ok: false, repair: "core_build" }];
  ui.state.gameRunning = true;
  es.emit("done", { ok: false, checks, revision: 1 });
  element("verifyDialog").open = true;
  ui.renderApplyArea();
  assert.equal(element("verifyApply").disabled, true);
  assert.match(element("graphicsChanges").innerHTML, /Graphics pack.*Rebuild/);
  ui.state.status = { ...ui.state.status };
  ui.state.gameRunning = false;
  ui.renderApplyArea();
  assert.equal(element("verifyApply").disabled, false);
  assert.equal(ui.currentApplyState().kind, "changes");
  assert.equal(ui.state.status.sync_plan.core_build, false);
  es.emit("done", { action: "apply", ok: false, revision: 2 });
  assert.equal(ui.currentApplyState().units[0].id, "core");
  es.emit("done", { action: "apply", ok: true, revision: 3 });
  assert.equal(ui.currentApplyState().kind, "up-to-date");
  es.emit("done", { ok: false, checks, revision: 4 });
  es.emit("done", { ok: true, checks: [{ name: "Graphics pack", ok: true }], revision: 5 });
  ui.renderApplyArea();
  assert.equal(element("verifyRepair").hidden, true);
});

test("verified repair reaches the worker despite a zero-action fast plan", async () => {
  const { ui } = load();
  const log = calls(ui, () => ({ ok: true }));
  ui.connectSSE();
  FakeEventSource.latest.emit("done", { ok: false, revision: 1,
    checks: [{ name: "Graphics pack", ok: false, repair: "core_build" }] });
  await ui.applyToGame();
  assert.equal(log[0].url, "/api/actions/apply-core");
  assert.equal(JSON.parse(log[0].body).force, true);
});

test("cancelling removal exits before save or Apply and names the affected tank", async () => {
  const { ui, context } = load();
  ui.state.status = { client: { valid: true }, config_revision: "rev-1", tanks: [{ key: "t1" }],
    sync_plan: { valid: true, tanks_remove: ["t1"] } };
  context.confirmAnswer = false;
  const log = calls(ui, () => ({}));
  await ui.applyToGame();
  assert.equal(context.confirms[0].danger, true);
  assert.match(context.confirms[0].text, /Tiger/);
  assert.deepEqual(log, []);
  assert.equal(ui.state.applying, false);
});

test("Keep original saves the listed items; only later finds are announced again", async () => {
  const { ui, context } = load();
  const att = (id) => ({ id, textures: ["a.dds"] });
  const veh = { attachments: [att(1), att(2)], camos: [{ entry: "camo/a.dds" }] };
  ui.state.draft.tanks[0].vehicle_dir = "It1";
  ui.state.garage = { available: true, vehicles: { It1: veh } };
  const alerts = () => JSON.parse(JSON.stringify(ui.customizationAlerts(ui.state.draft).list.map((x) => [x.attIds, x.camoEntries])));
  assert.deepEqual(alerts(), [[[1, 2], ["camo/a.dds"]]]);

  ui.setApi(async () => { throw new Error("Disk is full"); });
  await ui.declineNewCustomization();
  assert.equal(alerts().length, 1, "a failed save keeps the notice");
  assert.equal(context.toasts.at(-1)[1], "err");

  let sent;
  ui.setApi(async (url, options) => { sent = [url, JSON.parse(options.body)]; return { ok: true }; });
  await ui.declineNewCustomization();
  assert.deepEqual(sent, ["/api/ui-state", { declined_customization: ["att:1", "att:2", "camo/a.dds"] }]);
  assert.deepEqual(alerts(), []);
  assert.deepEqual([...(ui.state.draft.attachment_ids || [])], [], "nothing is added to the config");

  ui.state.draft.tanks[0].nation = "italy";
  veh.attachments.push({ id: 4, textures: [{ entry: "vehicles/italy/It1/_skin/Style/a_AM.dds" }] });
  assert.deepEqual(alerts(), [], "the tank's own 3D style is already in its package");
  veh.attachments.push(att(3));
  assert.deepEqual(alerts(), [[[3], []]]);
});
