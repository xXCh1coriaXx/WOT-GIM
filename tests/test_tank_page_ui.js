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

const files = ["state", "api", "core", "tanks", "shadows"];
const source = bundle(files) + `
  globalThis.testUI = { state, computeConfigDiff, commitSavedConfig, TANK_EDITS, renderShadows, applyShadowDeps,
    collectShadowsConfig, shadowChipFor, renderShadowFeatureChips };
`;

function fakeElements() {
  const elements = new Map();
  const make = (id) => ({ id, checked: false, disabled: false, hidden: false, value: "", textContent: "", innerHTML: "", className: "",
    dataset: {}, classList: { toggle() {}, contains: () => false }, closest() { return { classList: { toggle() {} } }; } });
  const get = (id) => { if (!elements.has(id)) elements.set(id, make(id)); return elements.get(id); };
  return { get, elements };
}

function load() {
  const { get, elements } = fakeElements();
  const context = { document: { getElementById: get, querySelectorAll: () => [], querySelector: () => null }, window: {}, URLSearchParams, console };
  vm.runInNewContext(source, context);
  const ui = context.testUI;
  const config = {
    game_dir: "C:/WoT", defaults: { tank_am_scale: 4, tank_anm_scale: 2, camo_scale: 4 },
    shadows: { dynamic_shadows: true, exe_shadow_patch: true, extend_shadow_detail: true, universal_atlas: false, sharp_scenery_shadows: false, atlas_scale: 3 },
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
});

test("Graphics: SSR remains independent when tank shadows change", () => {
  const { ui, get } = load();
  Object.assign(ui.state.draft.shadows, { screen_space_reflections: false });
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

test("Graphics: High-resolution shadows gate the scale and Sharper building shadows; render only greys them out", () => {
  const { ui, get } = load();
  ui.renderShadows();
  assert.equal(get("shAtlasScale").disabled, true);
  assert.equal(get("shSharpScenery").disabled, true);
  assert.match(get("shSharpHint").textContent, /High-resolution shadows/);
  ui.state.draft.shadows.sharp_scenery_shadows = true; // inconsistent saved value: shown, not rewritten
  ui.renderShadows();
  assert.equal(get("shSharpScenery").checked, true);
  assert.equal(ui.state.draft.shadows.sharp_scenery_shadows, true);
  const cfg = apply(ui, get, { shUniversalAtlas: true });
  assert.equal(get("shAtlasScale").disabled, false);
  assert.equal(get("shSharpScenery").disabled, false);
  assert.equal(cfg.universal_atlas, true);
});

test("Graphics: on another game version the program options can be turned off but not on, and say why", () => {
  const { ui, get } = load();
  ui.state.status = { client: { version: "2.5.0.0" }, native_shadow: { version_match: false, expected_version: "2.4.2.1" } };
  ui.renderShadows();
  assert.equal(get("shExePatch").disabled, false); // on: can be turned off
  assert.equal(get("shUniversalAtlas").disabled, true); // off: cannot be turned on
  assert.match(get("shAtlasHint").textContent, /2\.4\.2\.1/);
  assert.equal(get("nativeVersionWarn").hidden, false);
  assert.equal(get("shSharpScenery").disabled, true);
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
