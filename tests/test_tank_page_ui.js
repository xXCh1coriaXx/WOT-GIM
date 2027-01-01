import assert from "node:assert/strict";
import test from "node:test";
import fs from "node:fs";
import vm from "node:vm";
import path from "node:path";
import { pathToFileURL } from "node:url";

// The page's ES modules are evaluated as one scope here, so a test can replace a function (a render hook, apiFetch,
// toast) the way a bare script could: imports are read-only bindings. Imports and `export` are stripped.
const guiJs = path.join(import.meta.dirname, "..", "unified", "gui_static", "js");
const readModule = (file) => fs.readFileSync(path.join(guiJs, file + ".js"), "utf8")
  .replace(/^import\s[^;]*;\r?\n/gm, "").replace(/^(\s*)export\s+/gm, "$1");
const bundle = (files) => '"use strict";\n' + files.map(readModule).join("\n");

// The browser loads every module as a real ES module: each import must resolve and evaluate.
for (const file of fs.readdirSync(guiJs).filter((name) => name.endsWith(".js"))) {
  await import(pathToFileURL(path.join(guiJs, file)).href);
}

const files = ["state", "api", "core", "tanks", "graphics_schema", "apply", "shadows"];
const source = bundle(files) + `
  globalThis.testUI = { state, computeConfigDiff, commitSavedConfig, TANK_EDITS, renderShadows, applyShadowDeps,
    applyPreset, collectShadowsConfig, shadowChipFor, renderShadowFeatureChips, enableReflectionParts };
`;

const tankPageFiles = ["state", "api", "core", "graphics_schema", "apply", "tanks", "draft", "close", "shell", "dashboard", "vehicles", "shadows", "settings_model", "settings"];
const tankPageSource = bundle(tankPageFiles) + `
  globalThis.openTextureComparison = () => {};
  toast = () => {};
  globalThis.testTankUI = { state, commitSavedConfig, renderVehicleHeader, openVehicleSizeLabels, pickTank, addPickedTanks, outOfDateTanks, showOnlyOutdated, outdatedFilter,
    setJobRunning, getVehicleState, loadActiveVehicleTextures, invalidateVehicleTextures: (key) => invalidateVehicleTextures(key),
    setApi: (fn) => { apiFetch = fn; } };
`;

function fakeElements() {
  const elements = new Map();
  const stateObj = { focused: null };
  const make = (id) => ({ id, checked: false, disabled: false, hidden: false, open: false, value: "", textContent: "", innerHTML: "", className: "",
    options: [{ textContent: "" }],
    style: { setProperty() {} },
    focus() { stateObj.focused = id; },
    scrollIntoView() {},
    replaceChildren() {},
    contains: () => false, querySelector: () => ({ textContent: "", innerHTML: "", hidden: false, style: { setProperty() {} }, classList: { toggle() {}, add() {}, remove() {} }, setAttribute() {}, focus() {} }), querySelectorAll: () => [], setAttribute() {}, getAttribute: () => null, removeAttribute() {},
    dataset: {}, classList: { toggle() {}, contains: () => false }, closest() { return { classList: { toggle() {} }, style: { setProperty() {} } }; } });
  const get = (id) => { if (!elements.has(id)) elements.set(id, make(id)); return elements.get(id); };
  return { get, elements, stateObj };
}

function loadTankPage() {
  const { get, elements, stateObj } = fakeElements();
  const context = { document: { getElementById: get, querySelectorAll: () => [], querySelector: () => null }, window: {}, URLSearchParams, console };
  vm.runInNewContext(tankPageSource, context);
  const ui = context.testTankUI;
  const config = {
    game_dir: "C:/WoT", defaults: { tank_am_scale: 4, tank_anm_scale: 2, camo_scale: 4 },
    shadows: { dynamic_shadows: true },
    tanks: [
      { key: "t1", nation: "german", vehicle_dir: "G01_Tiger", display_name: "Tiger", enabled: true, mark_badges: true },
      { key: "t2", nation: "german", vehicle_dir: "G02_Panther", display_name: "Panther", enabled: true, mark_badges: false },
    ],
  };
  ui.commitSavedConfig(config, "rev-1");
  return { ui, get, elements, stateObj, context };
}

test("Tank page: back to a tank that is still loading shows that tank's textures, not the last one's", async () => {
  const { ui, get } = loadTankPage();
  const pending = [];
  ui.setApi(() => new Promise((resolve) => pending.push(resolve)));
  const open = (key) => { ui.state.activeVehicle = key; return ui.loadActiveVehicleTextures(key); };
  const textures = (...names) => ({ textures: names.map((name) => ({ entry: name, name, tex_type: "AM" })) });
  const first = open("t2");
  pending[0](textures("b1", "b2"));
  await first;
  const slow = open("t1");
  await open("t2");
  const again = open("t1");
  pending[1](textures("a1"));
  await slow;
  await again;
  assert.equal(pending.length, 2);
  assert.equal(ui.getVehicleState("t1").loading, false);
  assert.equal(get("btnVehicleRefresh").disabled, false);
  assert.equal(get("vehTexSummary").textContent, "1 of 1 textures");
});

test("Tank page: a rebuilt checkbox list keeps keyboard focus", () => {
  const { ui, get, context } = loadTankPage();
  ui.state.activeVehicle = "t1";
  ui.state.garage = { available: true, vehicles: { G01_Tiger: { skin_dirs: ["s1", "s2"] } } };
  ui.getVehicleState("t1").skinDirs = ["s1", "s2"];
  const box = get("vehSkinsToggles");
  let focused = null;
  const checkbox = (value) => ({ box, hasAttribute: (name) => name === "data-veh-skin-chassis", getAttribute: () => value,
    focus() { focused = value; } });
  box.contains = (el) => el?.box === box;
  box.querySelectorAll = () => [...box.innerHTML.matchAll(/data-veh-skin-chassis="([^"]+)"/g)].map((m) => checkbox(m[1]));
  context.document.activeElement = checkbox("s2");
  ui.renderVehicleHeader(ui.state.draft.tanks[0]);
  assert.equal(focused, "s2");
});

test("Tank page: reloading textures after a change keeps the 3D style list on screen", () => {
  const { ui } = loadTankPage();
  Object.assign(ui.getVehicleState("t1"), { loaded: true, loading: true, skinDirs: ["s1"] });
  ui.invalidateVehicleTextures("t1");
  const after = ui.getVehicleState("t1");
  assert.deepEqual([after.loaded, after.loading, [...after.skinDirs]], [false, false, ["s1"]]);
});

test("Tank page: a reply requested before a change does not count as up to date", async () => {
  const { ui } = loadTankPage();
  const pending = [];
  ui.setApi(() => new Promise((resolve) => pending.push(resolve)));
  ui.state.activeVehicle = "t1";
  const old = ui.loadActiveVehicleTextures("t1");
  ui.invalidateVehicleTextures("t1");
  pending[0]({ textures: [] });
  await old;
  const after = ui.getVehicleState("t1");
  assert.deepEqual([after.loaded, after.loading], [false, false]);
});

test("Footer: a failed job stays named after later refreshes", () => {
  const { ui, get } = loadTankPage();
  ui.state.lastOutcome = { ok: false, message: "No space left" };
  ui.setJobRunning(false);
  assert.equal(get("activityStatusText").textContent, "No space left");
  ui.state.lastOutcome = { ok: true, message: "Done" };
  ui.setJobRunning(false);
  assert.equal(get("activityStatusText").textContent, "Ready");
});

test("Add tank: ticked tanks are added together and the button states the count", async () => {
  const { ui, get } = loadTankPage();
  ui.state.catalog = [];
  ui.pickTank({ nation: "german", dir: "G03_Maus", name: "Maus", tier: "10" }, true);
  ui.pickTank({ nation: "german", dir: "G04_E100", name: "E 100", tier: "10" }, true);
  assert.equal(get("btnCatalogAddPicked").textContent, "Add 2 tanks");
  ui.pickTank({ nation: "german", dir: "G04_E100" }, false);
  assert.equal(get("btnCatalogAddPicked").textContent, "Add 1 tank");
  ui.pickTank({ nation: "german", dir: "G04_E100", name: "E 100", tier: "10" }, true);
  await ui.addPickedTanks();
  assert.deepEqual([...ui.state.draft.tanks.map((t) => t.vehicle_dir)], ["G01_Tiger", "G02_Panther", "G03_Maus", "G04_E100"]);
  assert.equal(ui.state.catalogPicked.size, 0);
  assert.equal(get("catalogPickBar").hidden, true);
  // Cleared while the add is waiting: nothing more is added.
  ui.pickTank({ nation: "german", dir: "G05_A", name: "A", tier: "9" }, true);
  ui.pickTank({ nation: "german", dir: "G06_B", name: "B", tier: "9" }, true);
  const adding = ui.addPickedTanks();
  ui.state.catalogPicked.clear();
  await adding;
  assert.equal(ui.state.draft.tanks.some((t) => t.vehicle_dir === "G06_B"), false);
});

test("Garage: only built tanks that are out of date in the game are counted for the update notice", () => {
  const { ui } = loadTankPage();
  ui.state.status = { tanks: [{ key: "t1", built: true, synced: false, marked: true }, { key: "t2", built: false, synced: false }] };
  assert.deepEqual([...ui.outOfDateTanks().map((t) => t.key)], ["t1"]);
  ui.state.status = { tanks: [{ key: "t1", built: true, synced: true, marked: true }, { key: "t2", built: true, synced: true, marked: false }] };
  assert.equal(ui.outOfDateTanks().length, 0);
});

test("Garage: the Show them filter ends once nothing is out of date, so the list can't end up empty", () => {
  const { ui } = loadTankPage();
  ui.state.status = { tanks: [{ key: "t1", built: true, synced: false, marked: true }] };
  ui.showOnlyOutdated(true);
  assert.deepEqual([...ui.outdatedFilter()], ["t1"]);
  ui.state.status = { tanks: [{ key: "t1", built: true, synced: true, marked: true }] };
  assert.equal(ui.outdatedFilter(), null);
  ui.state.status = { tanks: [{ key: "t1", built: true, synced: false, marked: true }] };
  assert.equal(ui.outdatedFilter(), null, "a later change does not narrow the list again by itself");
});

function atlasRadios() {
  const scales = ["2", "3", "4"].map(value => ({ value, checked: false }));
  return {
    querySelectorAll: sel => sel === 'input[name="atlasScale"]' ? scales : [],
    querySelector: sel => sel === 'input[name="atlasScale"]:checked' ? scales.find(r => r.checked) : null,
  };
}

function load() {
  const { get, elements } = fakeElements();
  const context = { document: { getElementById: get, ...atlasRadios() }, window: {}, URLSearchParams, console };
  vm.runInNewContext(source, context);
  const ui = context.testUI;
  const config = {
    game_dir: "C:/WoT", defaults: { tank_am_scale: 4, tank_anm_scale: 2, camo_scale: 4 },
    shadows: { dynamic_shadows: true, exe_shadow_patch: true, extend_shadow_detail: true, universal_atlas: false, sharp_scenery_shadows: false, own_tank_sss: false, atlas_scale: 3 },
    tanks: [{ key: "t1", vehicle_dir: "G01_Tiger", display_name: "Tiger", enabled: true, am_scale: 2 },
      { key: "t2", vehicle_dir: "G02_Panther", display_name: "Panther", enabled: true }],
  };
  ui.commitSavedConfig(config, "rev-1");
  return { ui, get, elements };
}

const patchOf = (ui) => JSON.parse(JSON.stringify(ui.computeConfigDiff(ui.state.savedConfig, ui.state.draft).payload.tanks_patch));

test("quality: Sharp and Sharpest write am_scale, Default removes it and never writes the resolved number", () => {
  const { ui } = load();
  const tank = ui.state.draft.tanks[1];
  ui.TANK_EDITS.quality(tank, "4");
  assert.deepEqual(patchOf(ui), { t2: { am_scale: 4 } });
  ui.TANK_EDITS.quality(tank, "2");
  assert.deepEqual(patchOf(ui), { t2: { am_scale: 2 } });
  ui.TANK_EDITS.quality(tank, "");
  assert.deepEqual(patchOf(ui), {});
  assert.equal(Object.hasOwn(tank, "am_scale"), false);
  const sharp = ui.state.draft.tanks[0];
  ui.TANK_EDITS.quality(sharp, "");
  assert.deepEqual(patchOf(ui), { t1: { am_scale: null } });
});

test("surface detail, tracks and wheels, size labels and use in game each change one draft key", () => {
  const { ui } = load();
  const tank = ui.state.draft.tanks[1];
  ui.TANK_EDITS.surface(tank, "4");
  ui.TANK_EDITS.chassis(tank, true);
  ui.TANK_EDITS.labels(tank, true);
  ui.TANK_EDITS.enabled(tank, false);
  assert.deepEqual(patchOf(ui), { t2: { anm_scale: 4, include_chassis: true, mark_badges: true, enabled: false } });
  ui.TANK_EDITS.surface(tank, "");
  assert.equal(Object.hasOwn(tank, "anm_scale"), false);
});

test("3D style chassis are added and removed as a sorted list", () => {
  const { ui } = load();
  const tank = ui.state.draft.tanks[1];
  ui.TANK_EDITS.skinChassis(tank, "b_skin", true);
  ui.TANK_EDITS.skinChassis(tank, "a_skin", true);
  assert.deepEqual([...tank.include_skins_chassis], ["a_skin", "b_skin"]);
  ui.TANK_EDITS.skinChassis(tank, "a_skin", false);
  assert.deepEqual([...tank.include_skins_chassis], ["b_skin"]);
});

test("removing a tank from the draft shows as a removal, and edit names use the game's tank names", () => {
  const { ui } = load();
  ui.state.vehicleFacts = { g01_tiger: { name: "Tiger I", short: "Tiger", class: "heavyTank", tier: 7 } };
  ui.state.draft.tanks = ui.state.draft.tanks.filter((t) => t.key !== "t1");
  ui.TANK_EDITS.enabled(ui.state.draft.tanks[0], false);
  const diff = ui.computeConfigDiff(ui.state.savedConfig, ui.state.draft);
  assert.deepEqual([...diff.payload.tanks_remove], ["t1"]);
  assert.deepEqual([...diff.items], ["Panther", "Remove Tiger I"]);
});

const apply = (ui, get, changes) => {
  ui.renderShadows();
  for (const [id, checked] of Object.entries(changes)) get(id).checked = checked;
  ui.applyShadowDeps(true);
  return ui.collectShadowsConfig();
};

test("Graphics shows both builds and distinguishes unknown from stale", () => {
  const { ui, get } = load();
  const ns = { proxy_state: "outdated", proxy_build: "0123456789ab:5645578b1a27", proxy_app_build: "abcdef012345-dirty:5645578b1a27" };
  ui.state.status = { native_shadow: ns };
  ui.renderShadows();
  const strip = () => get("nativeStatusStrip").innerHTML;
  assert.ok(strip().includes(ns.proxy_build) && strip().includes(ns.proxy_app_build));
  assert.doesNotMatch(strip(), /Rebuild/);
  ns.proxy_build_stale = true;
  ui.renderShadows();
  assert.match(strip(), /Rebuild before Apply/);
  Object.assign(ns, { proxy_build: null, proxy_app_build: null, proxy_build_stale: false });
  ui.renderShadows();
  assert.match(strip(), /Installed DLL: Unknown build/);
  assert.match(strip(), /App DLL: Unknown build/);
  ns.proxy_state = "absent";
  ui.renderShadows();
  assert.match(strip(), /Installed DLL: Not installed/);
});

test("Graphics: rendering the saved options never changes the draft", () => {
  const { ui, get } = load();
  const before = JSON.stringify(ui.state.draft);
  ui.state.status = { native_shadow: { version_match: true } };
  ui.renderShadows();
  assert.equal(JSON.stringify(ui.state.draft), before);
  ui.renderShadows();
  assert.equal(JSON.stringify(ui.state.draft), before);
  assert.equal(get("shExePatch").checked, true);
  assert.equal(get("shSharpScenery").checked, false);
  assert.equal(get("shOwnTankSSS").checked, false);
});

test("Graphics: SSR remains independent when tank shadows change", () => {
  const { ui, get } = load();
  Object.assign(ui.state.draft.shadows, { universal_atlas: true, screen_space_reflections: false });
  ui.renderShadows();
  assert.equal(get("shSSR").checked, false);
  get("shDynamicShadows").checked = false;
  get("shSSR").checked = true;
  ui.applyShadowDeps(true);
  const next = ui.collectShadowsConfig();
  assert.equal(next.dynamic_shadows, false);
  assert.equal(next.screen_space_reflections, true);
});

test("Graphics: Longer shadow distance off also turns Sharper shadows far away off, with the reason shown", () => {
  const { ui, get } = load();
  ui.renderShadows();
  assert.equal(get("shExtendDetail").checked, true);
  const cfg = apply(ui, get, { shExePatch: false });
  assert.equal(cfg.exe_shadow_patch, false);
  assert.equal(cfg.extend_shadow_detail, false);
  assert.equal(get("shExtendDetail").disabled, true);
  assert.match(get("shExtendDetailHint").textContent, /Longer shadow distance/);
});

test("Graphics: an older host cannot silently discard sniper focus changes", () => {
  const { ui, get } = load();
  ui.state.graphicsSchema = { options: [{ key: "universal_atlas", type: "bool", dom_id: "shUniversalAtlas" }] };
  ui.state.draft.shadows.universal_atlas = true;
  get("shSniperShadowFocus").checked = true;
  ui.renderShadows();
  assert.equal(get("shSniperShadowFocus").disabled, true);
  assert.equal(get("shSniperShadowFocus").checked, false);
  assert.match(get("shSniperShadowFocusHint").textContent, /Restart WOT/);
});

test("Graphics: changing only sniper focus creates a pending graphics edit", () => {
  const { ui, get } = load();
  ui.state.draft.shadows.universal_atlas = true;
  ui.renderShadows();
  ui.commitSavedConfig({ ...ui.state.savedConfig, shadows: ui.collectShadowsConfig() }, "rev-2");
  ui.state.draft.shadows = apply(ui, get, { shSniperShadowFocus: true });
  const diff = ui.computeConfigDiff(ui.state.savedConfig, ui.state.draft);
  assert.equal(diff.dirtyTabs.shadows, true);
  assert.equal(JSON.stringify(diff.payload.patch.shadows), '{"sniper_shadow_focus":true}');
});

test("Graphics: High-resolution shadows gate the scale, Sharper building shadows and Crisp own-tank shadows; render only greys them out", () => {
  const { ui, get } = load();
  ui.renderShadows();
  assert.equal(get("shAtlasScale").disabled, true);
  assert.equal(get("shSharpScenery").disabled, true);
  assert.equal(get("shOwnTankSSS").disabled, true);
  assert.match(get("shSharpHint").textContent, /High-resolution shadows/);
  assert.match(get("shOwnTankSSSHint").textContent, /High-resolution shadows/);
  ui.state.draft.shadows.sharp_scenery_shadows = true; // inconsistent saved value: shown, not rewritten
  ui.state.draft.shadows.own_tank_sss = true;
  ui.renderShadows();
  assert.equal(get("shSharpScenery").checked, true);
  assert.equal(get("shOwnTankSSS").checked, true);
  assert.equal(ui.state.draft.shadows.sharp_scenery_shadows, true);
  assert.equal(ui.state.draft.shadows.own_tank_sss, true);
  const cfg = apply(ui, get, { shUniversalAtlas: true });
  assert.equal(get("shAtlasScale").disabled, false);
  assert.equal(get("shSharpScenery").disabled, false);
  assert.equal(get("shOwnTankSSS").disabled, false);
  assert.equal(cfg.universal_atlas, true);
});

test("Graphics: on another game version the program options can be turned off but not on, and say why", () => {
  const { ui, get } = load();
  ui.state.status = { client: { version: "2.5.0.0" }, native_shadow: { version_match: false, expected_version: "2.4.2.1" } };
  ui.renderShadows();
  assert.equal(get("shExePatch").disabled, false); // on: can be turned off
  assert.equal(get("shUniversalAtlas").disabled, true); // off: cannot be turned on
  assert.match(get("shAtlasHint").textContent, /app update/);
  assert.equal(get("nativeVersionWarn").hidden, false);
  assert.equal(get("shSharpScenery").disabled, true);
  assert.equal(get("shOwnTankSSS").disabled, true);
});

test("Graphics: an option that is off shows no status; on, waiting or blocked does", () => {
  const { ui } = load();
  const saved = { dynamic_shadows: true, water_effects: false };
  const chip = (key, info, draft = saved) => { const r = ui.shadowChipFor(key, info, draft, saved); return r && r.chip[1]; };
  assert.equal(chip("water_effects", { state: "off", detail: "x" }), null);
  assert.equal(chip("dynamic_shadows", { state: "applied" }), "In game");
  assert.equal(chip("dynamic_shadows", { state: "pending" }), "Ready to apply");
  assert.equal(chip("dynamic_shadows", { state: "blocked" }), "Can't apply");
  assert.equal(chip("water_effects", { state: "off" }, { ...saved, water_effects: true }), "Ready to apply");
  assert.equal(chip("water_effects", undefined), null);
});

test("Graphics: Particle optimization V3 is off for old profiles, independent and saved", () => {
  const { ui, get } = load();
  ui.renderShadows();
  assert.equal(get("shParticles").checked, false);
  get("shParticles").checked = true;
  get("shDynamicShadows").checked = false;
  get("shSSR").checked = false;
  ui.applyShadowDeps(true);
  const next = ui.collectShadowsConfig();
  assert.equal(next.particle_optimization, true);
  assert.equal(next.dynamic_shadows, false);
  assert.equal(next.screen_space_reflections, false);
  ui.state.draft.shadows = next;
  assert.equal(JSON.parse(JSON.stringify(ui.computeConfigDiff(ui.state.savedConfig, ui.state.draft).payload)).patch.shadows.particle_optimization, true);
  const duplicate = ui.shadowChipFor("particle_optimization", { state: "conflict", detail: "Also replaced by x" },
    { particle_optimization: true }, { particle_optimization: true });
  assert.equal(duplicate.chip[1], "Duplicate mod");
});

test("Graphics: Better reflections requires High-resolution shadows", () => {
  const { ui, get } = load();
  ui.renderShadows();
  assert.equal(get("shSSR").disabled, true);
  assert.match(get("shSSRHint").textContent, /High-resolution shadows/);
  for (const [ssr, atlas] of [[true, true], [false, true], [true, false], [false, false]]) {
    get("shUniversalAtlas").checked = atlas;
    get("shSSR").checked = ssr;
    ui.applyShadowDeps(true);
    ui.renderShadowFeatureChips();
    assert.equal(get("shSSR").disabled, !atlas);
    const next = ui.collectShadowsConfig();
    assert.equal(next.screen_space_reflections, ssr && atlas);
    assert.equal(next.ssr_v2, undefined);
    assert.equal(next.ssr_v3, undefined);
  }
});

test("Graphics: the parts of Better reflections need it, start with both reflection parts and switch separately", () => {
  const { ui, get } = load();
  const parts = ["shSsrSurfaces", "shSsrWater", "shWaterSurface"];
  const checked = () => parts.map((id) => get(id).checked);
  ui.renderShadows();
  for (const id of parts) {
    assert.equal(get(id).disabled, true);
    assert.match(get(`${id}Hint`).textContent, /Better reflections/);
  }
  get("shUniversalAtlas").checked = true;
  get("shSSR").checked = true;
  ui.enableReflectionParts();
  ui.applyShadowDeps(true);
  assert.deepEqual(checked(), [true, true, false]);
  get("shSsrSurfaces").checked = false;
  get("shWaterSurface").checked = true;
  ui.applyShadowDeps(true);
  get("shWaterWakes").checked = true;
  ui.applyShadowDeps(true);
  let next = ui.collectShadowsConfig();
  assert.equal(next.water_wakes, true);
  get("shWaterSurface").checked = false;
  ui.applyShadowDeps(true);
  assert.equal(ui.collectShadowsConfig().water_wakes, false, "the new wake needs the water option");
  assert.match(get("shWaterWakesHint").textContent, /Enhanced water surface/);
  get("shWaterSurface").checked = get("shWaterWakes").checked = true;
  ui.applyShadowDeps(true);
  next = ui.collectShadowsConfig();
  assert.deepEqual([next.ssr_surface_reflections, next.ssr_water_reflections, next.ssr_water_shader], [false, true, true]);
  get("shUniversalAtlas").checked = false;
  ui.applyShadowDeps(true);
  next = ui.collectShadowsConfig();
  assert.deepEqual([next.screen_space_reflections, next.ssr_surface_reflections, next.ssr_water_reflections, next.ssr_water_shader, next.water_wakes], [false, false, false, false, false]);
});

test("Graphics: CPU & frame-time optimizer toggles and is gated by version", () => {
  const { ui, get } = load();
  ui.state.draft.shadows.cpu_opt = true;
  ui.state.status = { native_shadow: { version_match: true } };
  ui.renderShadows();
  assert.equal(get("shCpuOpt").checked, true);
  assert.equal(get("shCpuOpt").disabled, false);
  get("shCpuOpt").checked = false;
  ui.applyShadowDeps(true);
  assert.equal(ui.collectShadowsConfig().cpu_opt, false);
  ui.state.draft.shadows.cpu_opt = false;
  ui.state.status = { client: { version: "2.5.0.0" }, native_shadow: { version_match: false, expected_version: "2.4.2.1" } };
  ui.renderShadows();
  assert.equal(get("shCpuOpt").disabled, true);
  assert.match(get("shCpuOptHint").textContent, /app update/);
});

test("Graphics: turning High-resolution shadows off also clears Sharper building shadows and Crisp own-tank shadows while keeping atlas scale", () => {
  for (const scale of ["2", "3", "4"]) {
    const { ui, get } = load();
    ui.state.status = { native_shadow: { version_match: true } };
    ui.state.draft.shadows.atlas_scale = Number(scale);
    ui.renderShadows();
    ui.commitSavedConfig({ ...ui.state.savedConfig, shadows: ui.collectShadowsConfig() }, "rev-1");
    let next = apply(ui, get, { shUniversalAtlas: true, shSharpScenery: true, shSniperShadowFocus: true, shOwnTankSSS: true });
    assert.equal(next.universal_atlas, true);
    assert.equal(next.sharp_scenery_shadows, true);
    assert.equal(next.sniper_shadow_focus, true);
    assert.equal(next.own_tank_sss, true);
    assert.equal(next.atlas_scale, Number(scale));

    get("shUniversalAtlas").checked = false;
    ui.applyShadowDeps(true);
    next = ui.collectShadowsConfig();
    assert.equal(get("shSharpScenery").checked, false);
    assert.equal(get("shSharpScenery").disabled, true);
    assert.equal(get("shOwnTankSSS").checked, false);
    assert.equal(get("shOwnTankSSS").disabled, true);
    assert.equal(next.universal_atlas, false);
    assert.equal(next.sharp_scenery_shadows, false);
    assert.equal(next.sniper_shadow_focus, false);
    assert.equal(next.own_tank_sss, false);
    assert.equal(next.atlas_scale, Number(scale));

    ui.state.draft.shadows = next;
    assert.equal(ui.computeConfigDiff(ui.state.savedConfig, ui.state.draft).hasChanges, false);
    ui.renderShadows();
    assert.equal(get("shSharpScenery").checked, false);
    assert.equal(get("shOwnTankSSS").checked, false);
  }
});

test("Graphics: turning High-resolution shadows off on an unsupported game version clears Sharper building shadows and Crisp own-tank shadows too", () => {
  const { ui, get } = load();
  ui.state.draft.shadows.universal_atlas = true;
  ui.state.draft.shadows.sharp_scenery_shadows = true;
  ui.state.draft.shadows.own_tank_sss = true;
  ui.state.status = { client: { version: "2.5.0.0" }, native_shadow: { version_match: false, expected_version: "2.4.2.1" } };
  ui.renderShadows();
  assert.equal(get("shUniversalAtlas").disabled, false);
  get("shUniversalAtlas").checked = false;
  ui.applyShadowDeps(true);
  const next = ui.collectShadowsConfig();
  assert.equal(next.universal_atlas, false);
  assert.equal(next.sharp_scenery_shadows, false);
  assert.equal(next.own_tank_sss, false);
});

test("Graphics: the Mods only preset clears Game program options without touching .wotmod effects or atlas scale", () => {
  const { ui } = load();
  const inputs = new Map([
    ["exe_shadow_patch", { checked: true }],
    ["extend_shadow_detail", { checked: true }],
    ["universal_atlas", { checked: true }],
    ["sharp_scenery_shadows", { checked: true }],
    ["own_tank_sss", { checked: true }],
    ["cpu_opt", { checked: true }],
  ]);
  const radios = atlasRadios();
  const origQuery = ui.applyPreset;
  assert.equal(typeof origQuery, "function");
  const { get } = load();
  const ctx = {
    document: {
      getElementById: get,
      querySelectorAll: radios.querySelectorAll,
      querySelector: (sel) => {
        for (const [key, inp] of inputs) if (sel.includes(`"${key}"`)) return inp;
        return radios.querySelector(sel);
      },
    },
    window: {}, URLSearchParams, console,
  };
  vm.runInNewContext(source, ctx);
  ctx.testUI.commitSavedConfig({
    game_dir: "C:/WoT",
    defaults: { tank_am_scale: 4, tank_anm_scale: 2, camo_scale: 4 },
    shadows: { dynamic_shadows: true, exe_shadow_patch: true, extend_shadow_detail: true, universal_atlas: true, sharp_scenery_shadows: true, own_tank_sss: true, cpu_opt: true, atlas_scale: 4 },
    tanks: [],
  }, "rev-1");
  ctx.testUI.renderShadows();
  ctx.testUI.applyPreset("mods");
  for (const inp of inputs.values()) assert.equal(inp.checked, false);
  assert.equal(ctx.testUI.collectShadowsConfig().atlas_scale, 4);
  assert.equal(get("shDynamicShadows").checked, true);
});

test("Tank page: openVehicleSizeLabels expands Advanced and focuses single or bulk control, and header distinguishes installed vs pending", () => {
  const { ui, get, stateObj } = loadTankPage();
  ui.state.status = { tanks: [{ key: "t1", built: true, synced: false, marked: true }, { key: "t2", built: true, synced: true, marked: false }] };
  ui.renderVehicleHeader(ui.state.draft.tanks[0]);
  assert.match(get("vehHeaderFacts").textContent, /Size labels in game/);

  ui.state.draft.tanks[0].mark_badges = false;
  ui.renderVehicleHeader(ui.state.draft.tanks[0]);
  assert.match(get("vehHeaderFacts").textContent, /Size labels in game \(Apply to remove\)/);

  ui.state.draft.tanks[1].mark_badges = true;
  ui.renderVehicleHeader(ui.state.draft.tanks[1]);
  assert.match(get("vehHeaderFacts").textContent, /Size labels pending/);

  ui.openVehicleSizeLabels("single");
  assert.equal(get("vehAdvanced").open, true);
  assert.equal(stateObj.focused, "vehOptBadges");

  get("btnDisableVehicleMipBadges").hidden = false;
  get("btnDisableVehicleMipBadges").disabled = false;
  ui.openVehicleSizeLabels("bulk");
  assert.equal(stateObj.focused, "btnDisableVehicleMipBadges");
});
