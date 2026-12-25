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

const source = bundle(["state", "api", "core", "graphics_schema", "apply", "tanks", "draft", "shell", "dashboard", "vehicles", "shadows", "settings"]) + `
  renderAll = () => {};
  renderMyTanks = () => {};
  renderCatalogPage = () => {};
  renderShadows = () => {};
  renderSettingsAndGit = () => {};
  renderAttachmentPackage = () => {};
  renderHeader = () => {};
  updateCamoControls = () => {};
  updateApplyArea = () => {};
  refreshStatus = async () => {};
  toast = () => {};
  loadSetup = () => {};
  scheduleRefreshStorage = () => {};
  scheduleRefreshStatus = () => {};
  globalThis.testUI = {
    addVehicleToConfig,
    state,
    commitSavedConfig,
    computeConfigDiff,
    applyDiffOnto,
    syncCamoDraftFromSelection,
    flushUnsavedEdits,
    flushBeforeReload,
    discardUnsavedEdits,
    connectSSE,
    setApi: (fn) => { apiFetch = fn; },
    setConflictHandler: (fn) => { openConfigConflictDialog = fn; },
  };
`;

class FakeEventSource {
  constructor() {
    this.listeners = new Map();
    FakeEventSource.latest = this;
  }
  addEventListener(name, fn) {
    if (!this.listeners.has(name)) this.listeners.set(name, []);
    this.listeners.get(name).push(fn);
  }
  emit(name, payload = {}) {
    for (const fn of this.listeners.get(name) || []) {
      fn({ data: JSON.stringify(payload) });
    }
  }
  close() {}
}

const context = {
  document: {
    getElementById: () => ({
      classList: { contains: () => false },
      hidden: true,
      textContent: "",
    }),
  },
  window: { confirm: () => true },
  URLSearchParams,
  EventSource: FakeEventSource,
  console,
};
vm.runInNewContext(source, context);
const ui = context.testUI;

const baseConfig = () => ({
  game_dir: "C:/Games/WoT",
  profile: "enthusiast",
  gpu_id: 0,
  e_cores_only: true,
  upscale_mode: "ai",
  compute_mode: "auto",
  include_camos: true,
  camo_mark_badges: false,
  defaults: { tank_am_scale: 4, tank_anm_scale: 2, camo_scale: 4 },
  shadows: { atlas_scale: 3, dynamic_shadows: true, water_effects: true },
  tanks: [
    { key: "t1", nation: "british", vehicle_dir: "GB01", enabled: true, am_scale: 2, include_skins_chassis: ["S1"] },
    { key: "t2", nation: "ussr", vehicle_dir: "R01", enabled: true },
  ],
  camo_textures: ["camo/a.dds"],
  attachment_ids: [10],
});

test("config draft UI flows", { timeout: 10_000 }, async () => {
  // 1. computeConfigDiff across all sections + auto-clean on revert
  ui.commitSavedConfig(baseConfig(), "rev-1");
  assert.equal(ui.computeConfigDiff(ui.state.savedConfig, ui.state.draft).hasChanges, false);
  assert.equal(ui.computeConfigDiff(ui.state.savedConfig, ui.state.draft).dirtyTabs.replays, false);

  // Omitted replay_cam_enabled defaults to true and does not trigger dirty when set to true
  ui.state.draft.replay_cam_enabled = true;
  assert.equal(ui.computeConfigDiff(ui.state.savedConfig, ui.state.draft).hasChanges, false);
  ui.state.draft.replay_cam_enabled = false;
  let replayDiff = ui.computeConfigDiff(ui.state.savedConfig, ui.state.draft);
  assert.equal(replayDiff.hasChanges, true);
  assert.equal(replayDiff.dirtyTabs.replays, true);
  assert.equal(replayDiff.dirtyTabs.settings, false);
  assert.equal(replayDiff.payload.patch.replay_cam_enabled, false);
  delete ui.state.draft.replay_cam_enabled;
  assert.equal(ui.computeConfigDiff(ui.state.savedConfig, ui.state.draft).hasChanges, false);

  ui.state.draft.shadows.atlas_scale = 4;
  ui.state.draft.defaults.tank_am_scale = 2;
  ui.state.draft.tanks[0].am_scale = null;
  ui.state.draft.camo_textures = ["camo/a.dds", "camo/b.dds"];
  ui.state.draft.attachment_ids = [10, 20];

  let diff = ui.computeConfigDiff(ui.state.savedConfig, ui.state.draft);
  assert.equal(diff.hasChanges, true);
  assert.equal(diff.dirtyTabs.shadows, true);
  assert.equal(diff.dirtyTabs.settings, true);
  assert.equal(diff.dirtyTabs.vehicles, true);
  assert.equal(diff.payload.tanks_patch.t1.am_scale, null);

  // Revert back to original values -> auto-clean
  ui.state.draft.shadows.atlas_scale = 3;
  ui.state.draft.defaults.tank_am_scale = 4;
  ui.state.draft.tanks[0].am_scale = 2;
  ui.state.draft.camo_textures = ["camo/a.dds"];
  ui.state.draft.attachment_ids = [10];
  assert.equal(ui.computeConfigDiff(ui.state.savedConfig, ui.state.draft).hasChanges, false);

  // 2. discardUnsavedEdits resets draft and clears dirty state & lastOutcome
  ui.state.draft.profile = "midrange";
  ui.state.draft.tanks.pop();
  ui.state.lastOutcome = { ok: false, message: "Old error" };
  assert.equal(ui.computeConfigDiff(ui.state.savedConfig, ui.state.draft).hasChanges, true);
  ui.discardUnsavedEdits();
  assert.equal(ui.computeConfigDiff(ui.state.savedConfig, ui.state.draft).hasChanges, false);
  assert.equal(ui.state.draft.profile, "enthusiast");
  assert.equal(ui.state.draft.tanks.length, 2);
  assert.equal(ui.state.lastOutcome, null);

  // 2b. Camo draft dirty-state bug: toggling off and back on returns to clean state when saved camo_textures is undefined
  const defaultCamoCfg = baseConfig();
  delete defaultCamoCfg.camo_textures;
  ui.commitSavedConfig(defaultCamoCfg, "rev-1b");
  ui.state.camoCatalog = [{ entry: "camo/b.dds" }, { entry: "camo/a.dds" }];
  ui.state.camoCatalogLoaded = true;
  ui.state.savedCamoSelection = new Set(["camo/b.dds", "camo/a.dds"]);
  ui.state.camoSelection = new Set(["camo/b.dds"]);
  ui.syncCamoDraftFromSelection();
  assert.deepEqual([...ui.state.draft.camo_textures], ["camo/b.dds"]);
  assert.equal(ui.computeConfigDiff(ui.state.savedConfig, ui.state.draft).hasChanges, true);
  ui.state.camoSelection.add("camo/a.dds");
  ui.syncCamoDraftFromSelection();
  assert.equal(Object.hasOwn(ui.state.draft, "camo_textures"), false);
  assert.equal(ui.computeConfigDiff(ui.state.savedConfig, ui.state.draft).hasChanges, false);

  // Order-insensitive comparison when saved camo_textures is an explicit unsorted array
  ui.commitSavedConfig({ ...baseConfig(), camo_textures: ["camo/b.dds", "camo/a.dds"] }, "rev-1c");
  ui.state.draft.camo_textures = ["camo/a.dds", "camo/b.dds"];
  assert.equal(ui.computeConfigDiff(ui.state.savedConfig, ui.state.draft).hasChanges, false);
  ui.commitSavedConfig(baseConfig(), "rev-1");

  // 3. Single-request atomic flushUnsavedEdits() sends ONE PATCH for multi-tab edits
  ui.state.draft.shadows.atlas_scale = 2;
  ui.state.draft.profile = "midrange";
  ui.state.draft.tanks[0].enabled = false;
  ui.state.draft.camo_scale = 2;
  const requests = [];
  ui.setApi(async (url, opts) => {
    requests.push({ url, method: opts.method, body: opts.body });
    const next = JSON.parse(JSON.stringify(ui.state.draft));
    return { config: next, revision: "rev-2", merged: false };
  });
  assert.equal(await ui.flushUnsavedEdits(), true);
  assert.equal(requests.length, 1);
  assert.equal(requests[0].url, "/api/config");
  assert.equal(requests[0].method, "PATCH");
  assert.equal(requests[0].body.base_revision, "rev-1");
  assert.equal(requests[0].body.patch.profile, "midrange");
  assert.equal(requests[0].body.patch.shadows.atlas_scale, 2);
  assert.equal(requests[0].body.patch.camo_scale, 2);
  assert.equal(requests[0].body.tanks_patch.t1.enabled, false);
  assert.equal(ui.state.configRevision, "rev-2");
  assert.equal(ui.computeConfigDiff(ui.state.savedConfig, ui.state.draft).hasChanges, false);

  // 4. SSE job_done rebase preserves dirty draft fields while updating savedConfig & configRevision
  ui.state.draft.shadows.atlas_scale = 4; // dirty edit in progress
  ui.connectSSE();
  const diskUpdated = JSON.parse(JSON.stringify(ui.state.savedConfig));
  diskUpdated.gpu_id = 3; // updated by background job
  let resolvePoll;
  ui.setApi((url) => {
    assert.equal(url, "/api/config");
    return new Promise((resolve) => { resolvePoll = resolve; });
  });
  FakeEventSource.latest.emit("job_done", { target: "storage:migrate", ok: true });
  ui.state.draft.gpu_id = 1; // Edit after the poll is sent and before the response.
  resolvePoll({ config: diskUpdated, revision: "rev-3" });
  await new Promise((r) => setTimeout(r, 20));
  assert.equal(ui.state.configRevision, "rev-3");
  assert.equal(ui.state.savedConfig.gpu_id, 3);
  assert.equal(ui.state.draft.gpu_id, 1);
  assert.equal(ui.state.draft.shadows.atlas_scale, 4);

  // 5. 409 config_conflict handling: keep, reload, overwrite
  const serverCfg = JSON.parse(JSON.stringify(diskUpdated));
  serverCfg.shadows.atlas_scale = 2;
  serverCfg.e_cores_only = false;

  const makeConflictErr = () => {
    const err = new Error("Conflict");
    err.status = 409;
    err.data = {
      code: "config_conflict",
      conflicts: [{ path: "shadows.atlas_scale", yours: 4, disk: 2 }],
      server_config: JSON.parse(JSON.stringify(serverCfg)),
      server_revision: "rev-4",
    };
    return err;
  };

  // 5a. Keep Editing: updates savedConfig/revision, rebases untouched fields, preserves user's conflicting draft field
  ui.setApi(async () => { throw makeConflictErr(); });
  ui.setConflictHandler(async () => "keep");
  assert.equal(await ui.flushUnsavedEdits(), false);
  assert.equal(ui.state.configRevision, "rev-4");
  assert.equal(ui.state.draft.e_cores_only, false);
  assert.equal(ui.state.draft.shadows.atlas_scale, 4);

  // 5b. Reload from Disk: discards conflicting draft edit and adopts server_config
  ui.setConflictHandler(async () => "reload");
  assert.equal(await ui.flushUnsavedEdits(), false);
  assert.equal(ui.state.draft.shadows.atlas_scale, 2);
  assert.equal(ui.computeConfigDiff(ui.state.savedConfig, ui.state.draft).hasChanges, false);

  // 5c. Overwrite Disk: retries with force: true and commits
  ui.state.draft.shadows.atlas_scale = 3;
  let attempt = 0;
  ui.setApi(async (_url, opts) => {
    attempt += 1;
    const body = opts.body;
    if (attempt === 1) throw makeConflictErr();
    assert.equal(body.force, true);
    assert.equal(body.base_revision, "rev-4");
    const saved = JSON.parse(JSON.stringify(serverCfg));
    saved.shadows.atlas_scale = 3;
    return { config: saved, revision: "rev-5", merged: false };
  });
  ui.setConflictHandler(async () => "overwrite");
  assert.equal(await ui.flushUnsavedEdits(), true);
  assert.equal(ui.state.configRevision, "rev-5");
  assert.equal(ui.state.draft.shadows.atlas_scale, 3);
  assert.equal(ui.computeConfigDiff(ui.state.savedConfig, ui.state.draft).hasChanges, false);

  // Later edits, including an undo of a submitted field, stay in the draft.
  ui.state.draft.tanks[0].mark_badges = true;
  let finishSave;
  ui.setApi((_url, { body }) => {
    assert.equal(body.tanks_patch.t1.mark_badges, true);
    return new Promise((resolve) => { finishSave = resolve; });
  });
  const saving = ui.flushUnsavedEdits();
  const submitted = JSON.parse(JSON.stringify(ui.state.draft));
  ui.state.draft.tanks[0].mark_badges = false;
  ui.state.draft.tanks[0].include_chassis = true;
  submitted.gpu_id = 5; // Merged from disk by the server.
  finishSave({ config: submitted, revision: "rev-6" });
  assert.equal(await saving, true);
  assert.equal(ui.state.configRevision, "rev-6");
  assert.equal(ui.state.savedConfig.tanks[0].mark_badges, true);
  assert.equal(ui.state.draft.gpu_id, 5);
  assert.equal(ui.state.draft.tanks[0].mark_badges, false);
  assert.equal(ui.state.draft.tanks[0].include_chassis, true);
  assert.equal(ui.computeConfigDiff(ui.state.savedConfig, ui.state.draft).hasChanges, true);

  // 6. Overwrite after another writer removed an edited vehicle restores the whole vehicle.
  ui.commitSavedConfig(baseConfig(), "rev-10");
  ui.state.draft.tanks[0].am_scale = 8;
  const removedServer = baseConfig();
  removedServer.tanks = removedServer.tanks.filter((t) => t.key !== "t1");
  removedServer.tanks.push({ key: "t3", nation: "ussr", vehicle_dir: "R03", enabled: true }); // unrelated concurrent add
  const sent = [];
  ui.setApi(async (_url, { body }) => {
    sent.push(JSON.parse(JSON.stringify(body)));
    if (sent.length === 1) {
      const err = new Error("Conflict");
      err.status = 409;
      err.data = { code: "config_conflict", conflicts: [{ path: "tanks.t1" }], server_config: removedServer, server_revision: "rev-11" };
      throw err;
    }
    const saved = JSON.parse(JSON.stringify(removedServer));
    saved.tanks.push(...body.tanks_add);
    return { config: saved, revision: "rev-12" };
  });
  ui.setConflictHandler(async () => "overwrite");
  assert.equal(await ui.flushUnsavedEdits(), true);
  assert.equal(sent[1].force, true);
  assert.equal(sent[1].tanks_patch.t1, undefined);
  assert.equal(sent[1].tanks_add.length, 1);
  assert.equal(sent[1].tanks_add[0].key, "t1");
  assert.equal(sent[1].tanks_add[0].am_scale, 8);
  assert.deepEqual(sent[1].tanks_remove, []);
  assert.ok(ui.state.draft.tanks.some((t) => t.key === "t3"), "concurrent add survives");
  assert.equal(ui.computeConfigDiff(ui.state.savedConfig, ui.state.draft).hasChanges, false);

  // 6b. Keep editing after the same conflict keeps the local edit and sends nothing more.
  ui.commitSavedConfig(baseConfig(), "rev-20");
  ui.state.draft.tanks[0].am_scale = 8;
  let calls = 0;
  ui.setApi(async () => {
    calls += 1;
    const err = new Error("Conflict");
    err.status = 409;
    err.data = { code: "config_conflict", conflicts: [{ path: "tanks.t1" }], server_config: removedServer, server_revision: "rev-21" };
    throw err;
  });
  ui.setConflictHandler(async () => "keep");
  assert.equal(await ui.flushUnsavedEdits(), false);
  assert.equal(calls, 1);
  assert.equal(ui.state.draft.tanks.find((t) => t.key === "t1").am_scale, 8);
  assert.equal(ui.state.configRevision, "rev-21");

  // 6c. A second conflict on the forced retry reports instead of looping the dialog.
  ui.commitSavedConfig(baseConfig(), "rev-30");
  ui.state.draft.profile = "midrange";
  let dialogs = 0;
  calls = 0;
  ui.setApi(async () => {
    calls += 1;
    const err = new Error("Conflict");
    err.status = 409;
    err.data = { code: "config_conflict", conflicts: [], server_config: baseConfig(), server_revision: `rev-3${calls}` };
    throw err;
  });
  ui.setConflictHandler(async () => { dialogs += 1; return "overwrite"; });
  assert.equal(await ui.flushUnsavedEdits(), false);
  assert.equal(dialogs, 1);
  assert.equal(calls, 2);
  assert.equal(ui.state.configRevision, "rev-30");
  assert.equal(ui.state.draft.profile, "midrange");

  // 7. Reload: an edit made while the save is in flight is saved before reloading, never dropped.
  ui.commitSavedConfig(baseConfig(), "rev-40");
  ui.state.draft.profile = "midrange";
  const reloadSaves = [];
  const finishers = [];
  ui.setApi((_url, { body }) => {
    reloadSaves.push(body);
    return new Promise((resolve) => {
      finishers.push(() => {
        const cfg = baseConfig();
        Object.assign(cfg, JSON.parse(JSON.stringify(ui.state.savedConfig)));
        if (body.patch.profile !== undefined) cfg.profile = body.patch.profile;
        if (body.patch.gpu_id !== undefined) cfg.gpu_id = body.patch.gpu_id;
        resolve({ config: cfg, revision: `rev-4${reloadSaves.length}` });
      });
    });
  });
  const ready = ui.flushBeforeReload();
  ui.state.draft.gpu_id = 7; // edit during the pending save
  finishers[0]();
  await new Promise((r) => setTimeout(r, 10));
  assert.equal(reloadSaves.length, 2, "the newer edit gets its own save");
  assert.equal(reloadSaves[1].patch.gpu_id, 7);
  finishers[1]();
  assert.equal(await ready, true);
  assert.equal(ui.computeConfigDiff(ui.state.savedConfig, ui.state.draft).hasChanges, false);

  // 7b. If edits keep arriving, it gives up (false) with the draft intact rather than looping.
  ui.commitSavedConfig(baseConfig(), "rev-50");
  ui.state.draft.profile = "midrange";
  let n = 0;
  ui.setApi(async () => {
    n += 1;
    ui.state.draft.gpu_id = 10 + n; // a new edit lands during every save
    const cfg = JSON.parse(JSON.stringify(ui.state.savedConfig));
    cfg.profile = "midrange";
    cfg.gpu_id = n === 1 ? cfg.gpu_id : 10 + n - 1;
    return { config: cfg, revision: `rev-5${n}` };
  });
  assert.equal(await ui.flushBeforeReload(3), false);
  assert.equal(n, 3);
  assert.equal(ui.computeConfigDiff(ui.state.savedConfig, ui.state.draft).hasChanges, true);

  ui.commitSavedConfig(baseConfig(), "extras");
  const camos = (...names) => names.map(entry => ({ entry, vw: 512, vh: 512 }));
  const gear = (...ids) => ids.map(id => ({ id, textures: [{ entry: id + ".dds" }] }));
  ui.state.garage = { available: true, vehicles: {
    GB01: { camos: camos("shared"), attachments: gear(21) },
    GB03: { camos: camos("new", "shared", "blocked", "missing"),
      attachments: [...gear(21, 22, 22), { id: 23, textures: [] }],
      skin_dirs: ["equipped"] },
    GB04: { camos: camos("new", "other"), attachments: gear(22, 24) },
  }};
  ui.state.catalog = [{ vehicle_dir: "GB03", nation: "british", skin_dirs: ["Equipped", "Unused"] }];
  ui.state.camoCatalogLoaded = true;
  ui.state.camoCatalog = [...camos("camo/a.dds", "new", "shared", "other"), { entry: "blocked", supported: false }];
  await ui.addVehicleToConfig("british", "GB03", "Three", 8);
  assert.deepEqual([...ui.state.draft.attachment_ids], [10, 22]);
  assert.deepEqual([...ui.state.draft.camo_textures], ["camo/a.dds", "new"]);
  assert.deepEqual([...ui.state.draft.tanks.at(-1).include_skins_chassis], ["Equipped"]);
  assert.equal(ui.state.savedConfig.tanks.length, 2);
  assert.deepEqual([...ui.state.savedConfig.attachment_ids], [10]);
  ui.state.camoSelection.delete("new");
  ui.syncCamoDraftFromSelection();
  ui.state.draft.attachment_ids = [10];
  await ui.addVehicleToConfig("british", "GB04", "Four", 8);
  assert.deepEqual([...ui.state.draft.attachment_ids], [10, 24]);
  assert.deepEqual([...ui.state.draft.camo_textures], ["camo/a.dds", "other"]);
  ui.commitSavedConfig({ ...baseConfig(), include_camos: false }, "off");
  await ui.addVehicleToConfig("british", "GB03", "Three", 8);
  assert.deepEqual([...ui.state.draft.camo_textures], ["camo/a.dds"]);
  assert.deepEqual([...ui.state.draft.attachment_ids], [10, 22]);
  ui.commitSavedConfig(defaultCamoCfg, "presets");
  ui.state.savedCamoSelection = new Set(["preset"]);
  ui.state.camoSelection.clear();
  ui.syncCamoDraftFromSelection();
  assert.deepEqual([...ui.computeConfigDiff(ui.state.savedConfig, ui.state.draft).payload.patch.camo_textures], []);
  console.log("Config draft UI tests passed");
});
