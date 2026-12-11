const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const path = require("node:path");

const source = ["state", "api", "core", "vehicles"].map((file) =>
  fs.readFileSync(path.join(__dirname, "..", "unified", "gui_static", "js", file + ".js"), "utf8")
).join("\n") + `
  updateCamoControls = () => {};
  renderCamoCatalog = () => {};
  renderVehicleHeader = () => {};
  refreshStatus = async () => {};
  toast = () => {};
  globalThis.testUI = { state, commitSavedConfig, loadCamoCatalog, saveCamoCatalogSelection,
    setApi: (fn) => { apiFetch = fn; }, invalidate: () => { camoGeneration += 1; } };
`;
const context = { window: {}, document: { getElementById: () => ({ textContent: "" }) }, URLSearchParams, console };
vm.runInNewContext(source, context);
const ui = context.testUI;
const deferred = () => { let resolve; const promise = new Promise((r) => { resolve = r; }); return { promise, resolve }; };
const snapshot = (selected, missing = [], scale = 4) => ({
  textures: selected.map((entry) => ({ entry, selected: true })), missing, scale, scale_override: null,
});

(async () => {
  ui.commitSavedConfig({ tanks: [], defaults: { camo_scale: 2 } }, "rev-1");
  ui.state.camoScale = 2; // The default changed before the catalog was loaded.
  ui.setApi(async () => snapshot(["equipped"], ["missing"], 2));
  assert.equal(await ui.loadCamoCatalog(), true);
  assert.deepEqual([...ui.state.camoSelection].sort(), ["equipped", "missing"]);

  const oldGet = deferred();
  const save = deferred();
  ui.setApi((url) => url.startsWith("/api/camo-textures") ? oldGet.promise : save.promise);
  const loading = ui.loadCamoCatalog(true);
  ui.state.camoSelection.add("new");
  const saving = ui.saveCamoCatalogSelection();
  save.resolve({ camo_textures: ["equipped", "missing", "new"], scale: 2, scale_override: null });
  assert.equal(await saving, true);
  oldGet.resolve(snapshot(["equipped"], ["missing"], 2));
  assert.equal(await loading, false);
  assert.deepEqual([...ui.state.camoSelection].sort(), ["equipped", "missing", "new"]);
  assert.deepEqual([...ui.state.savedCamoSelection].sort(), ["equipped", "missing", "new"]);

  const first = deferred();
  let requests = 0;
  ui.setApi(() => ++requests === 1 ? first.promise : Promise.resolve(snapshot(["new-client"], [], 2)));
  const oldClient = ui.loadCamoCatalog(true);
  ui.invalidate();
  const newClient = ui.loadCamoCatalog(true);
  first.resolve(snapshot(["old-client"], [], 2));
  assert.equal(await oldClient, false);
  assert.equal(await newClient, true);
  assert.equal(requests, 2);
  assert.deepEqual([...ui.state.camoSelection], ["new-client"]);
  console.log("Camo UI hydration and request races passed");
})().catch((err) => { console.error(err); process.exitCode = 1; });
