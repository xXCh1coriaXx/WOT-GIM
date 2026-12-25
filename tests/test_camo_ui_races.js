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

const source = bundle(["state", "api", "core", "tanks", "vehicles"]) + `
  updateCamoControls = () => {};
  renderCamoCatalog = () => {};
  renderVehicleHeader = () => {};
  refreshStatus = async () => {};
  toast = () => {};
  globalThis.testUI = { state, commitSavedConfig, loadCamoCatalog,
    setApi: (fn) => { apiFetch = fn; }, invalidate: () => { camoGeneration += 1; } };
`;
const context = { window: {}, document: { getElementById: () => ({ textContent: "" }) }, URLSearchParams, console };
vm.runInNewContext(source, context);
const ui = context.testUI;
const deferred = () => { let resolve; const promise = new Promise((r) => { resolve = r; }); return { promise, resolve }; };
const snapshot = (selected, missing = [], scale = 4) => ({
  textures: selected.map((entry) => ({ entry, selected: true })), missing, scale, scale_override: null,
});

test("camo UI: hydration and request races", { timeout: 10_000 }, async () => {
  ui.commitSavedConfig({ tanks: [], defaults: { camo_scale: 2 } }, "rev-1");
  ui.state.camoScale = 2; // The default changed before the catalog was loaded.
  ui.setApi(async () => snapshot(["equipped"], ["missing"], 2));
  assert.equal(await ui.loadCamoCatalog(), true);
  assert.deepEqual([...ui.state.camoSelection].sort(), ["equipped", "missing"]);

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
});
