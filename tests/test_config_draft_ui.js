const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const path = require("node:path");

const source = ["state", "api", "core", "draft", "dashboard", "vehicles", "shadows", "settings"].map((file) =>
  fs.readFileSync(path.join(__dirname, "..", "unified", "gui_static", "js", file + ".js"), "utf8")
).join("\n") + `
  renderAll = () => {};
  renderMyTanks = () => {};
  renderShadows = () => {};
  renderSettingsAndGit = () => {};
  renderAttachmentPackage = () => {};
  renderHeader = () => {};
  updateCamoControls = () => {};
  updateApplySyncButton = () => {};
  updateSaveConfigButton = () => {};
  refreshStatus = async () => {};
  toast = () => {};
  loadSetup = () => {};
  scheduleRefreshStorage = () => {};
  scheduleRefreshStatus = () => {};
  globalThis.testUI = {
    state,
    commitSavedConfig,
    computeConfigDiff,
    applyDiffOnto,
    flushUnsavedEdits,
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
  use_npu: true,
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

(async () => {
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

  // 2. discardUnsavedEdits resets draft and clears dirty state
  ui.state.draft.profile = "midrange";
  ui.state.draft.tanks.pop();
  assert.equal(ui.computeConfigDiff(ui.state.savedConfig, ui.state.draft).hasChanges, true);
  ui.discardUnsavedEdits();
  assert.equal(ui.computeConfigDiff(ui.state.savedConfig, ui.state.draft).hasChanges, false);
  assert.equal(ui.state.draft.profile, "enthusiast");
  assert.equal(ui.state.draft.tanks.length, 2);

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

  console.log("Config draft UI tests passed");
})().catch((err) => { console.error(err); process.exitCode = 1; });
