import assert from "node:assert/strict";
import test from "node:test";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";

const guiDir = path.join(import.meta.dirname, "..", "unified", "gui_static");
const guiJs = path.join(guiDir, "js");
const readGui = (rel) => fs.readFileSync(path.join(guiDir, rel), "utf8");
const readModule = (file) => fs.readFileSync(path.join(guiJs, `${file}.js`), "utf8")
  .replace(/^import\s[^;]*;\r?\n/gm, "").replace(/^(\s*)export\s+/gm, "$1");
const bundle = (files) => '"use strict";\n' + files.map(readModule).join("\n");

test("index.html keeps developer tools hidden and logging in Diagnostics", () => {
  const html = readGui("index.html");
  assert.match(html, /id="settingsDeveloperSlot"[^>]*data-dev-slot="settings"/);
  assert.match(html, /id="replayToolsArea"[^>]*data-dev-slot="replays"/);
  assert.match(html, /id="btnReplayOpenInspector"[^>]*data-go="inspector"/);
  assert.match(html, /id="diagExportTitle"[^]*id="developerLogging" hidden/);
  assert.match(html, /id="replayToolsArea"[^>]*hidden/);
  assert.match(html, /id="cfgDeveloperMode"[^>]*disabled/);
  assert.match(html, /data-option="diagnostic_logs"[\s\S]*?id="shDiagnosticLogs"/);
  assert.match(html, /id="btnExportDiagnostics"/);
  assert.match(html, /id="btnVerifyAll"/);
});

test("renderShadows consumes schema limits dynamically, tags Diagnostics tier, and never mutates state.draft", () => {
  const elements = new Map();
  const make = (id = "", extra = {}) => {
    const classes = new Set();
    const el = {
      id, value: "", min: "", max: "", step: "", type: "", checked: false, disabled: false, hidden: false,
      textContent: "", innerHTML: "", dataset: {}, attrs: {}, children: [],
      classList: {
        toggle(n, on) { const v = on === undefined ? !classes.has(n) : Boolean(on); if (v) classes.add(n); else classes.delete(n); return v; },
        contains: (n) => classes.has(n),
      },
      setAttribute(k, v) { this.attrs[k] = String(v); },
      getAttribute(k) { return this.attrs[k]; },
      closest() { return null; },
      querySelector() { return null; },
      querySelectorAll() { return []; },
      appendChild(c) { this.children.push(c); return c; },
      ...extra,
    };
    return el;
  };
  const get = (id) => { if (!elements.has(id)) elements.set(id, make(id)); return elements.get(id); };

  const sharpnessWrap = make("sharpnessSub");
  const sharpness = make("shTaaSharpness", { type: "range", closest: (sel) => (sel.includes(".option-sub") ? sharpnessWrap : null) });
  elements.set("shTaaSharpness", sharpness);
  elements.set("shTaaSharpnessValue", make("shTaaSharpnessValue"));
  const atlasFieldset = make("shAtlasScale");
  atlasFieldset.closest = (sel) => (sel.includes(".atlas-scale-wrap") ? atlasFieldset : null);
  elements.set("shAtlasScale", atlasFieldset);

  const radios = [2, 3, 4].map((v) => make("", { value: String(v), checked: false }));
  const diagStrong = { html: "", insertAdjacentHTML(_pos, h) { this.html += h; } };
  const diagOpt = make("optDiag", {
    dataset: { option: "diagnostic_logs" },
    querySelector: (sel) => (sel === ".tier-badge" ? (diagStrong.html ? {} : null) : sel === ".option-text strong" ? diagStrong : null),
  });

  const document = {
    getElementById: get,
    createElement: () => make(),
    querySelector: () => null,
    querySelectorAll: (sel) => {
      if (sel === 'input[name="atlasScale"]') return radios;
      if (sel === ".option[data-option]") return [diagOpt];
      return [];
    },
  };

  const src = bundle(["state", "graphics_schema", "shadows"]) + `
    globalThis.testUI = { state, renderShadows, renderTierBadges };
  `;
  const ctx = { document, console };
  vm.runInNewContext(src, ctx);
  const { state, renderShadows, renderTierBadges } = ctx.testUI;

  // Legacy / inconsistent / out-of-range draft
  state.draft = {
    shadows: {
      universal_atlas: false,
      atlas_scale: 99,
      fast_taa: true,
      taa_sharpness: 42,
      diagnostic_logs: false,
      legacy_removed_key: "keep-untouched",
    },
  };
  state.savedConfig = JSON.parse(JSON.stringify(state.draft));
  state.status = { native_shadow: { version_match: true } };
  const before = JSON.stringify(state.draft);

  renderShadows();
  assert.equal(JSON.stringify(state.draft), before, "renderShadows must never mutate state.draft");
  assert.equal(sharpness.min, "0");
  assert.equal(sharpness.max, "10");
  assert.equal(sharpness.step, "1");
  assert.equal(sharpness.value, "10");
  assert.equal(get("shTaaSharpnessValue").textContent, "10");
  assert.equal(sharpness.disabled, true);
  assert.equal(sharpnessWrap.classList.contains("is-disabled"), true);
  assert.equal(atlasFieldset.disabled, true);
  assert.equal(atlasFieldset.classList.contains("is-disabled"), true);
  assert.equal(radios.find((r) => r.checked)?.value, "4");

  renderTierBadges();
  renderTierBadges(); // idempotent
  assert.match(diagStrong.html, /Diagnostics/);
  assert.equal((diagStrong.html.match(/Diagnostics/g) || []).length, 1);
});

test("openConfigConflictDialog focuses Keep editing by default and restores opener focus on close", async () => {
  const listeners = new Map();
  const makeBtn = (id) => {
    const fns = [];
    return {
      id, focused: false, isConnected: true,
      focus() { this.focused = true; },
      addEventListener(type, fn) { if (type === "click") fns.push(fn); },
      removeEventListener(type, fn) { const i = fns.indexOf(fn); if (i >= 0) fns.splice(i, 1); },
      click() { [...fns].forEach((fn) => fn()); },
    };
  };
  const opener = makeBtn("openerBtn");
  const keepBtn = makeBtn("btnConflictKeep");
  const dialog = {
    open: false,
    showModal() { this.open = true; },
    close() { this.open = false; },
    addEventListener(type, fn) { listeners.set(type, fn); },
    removeEventListener(type) { listeners.delete(type); },
  };
  const map = new Map([
    ["configConflictDialog", dialog],
    ["conflictDialogList", { innerHTML: "" }],
    ["btnConflictKeep", keepBtn],
    ["btnConflictReload", makeBtn("btnConflictReload")],
    ["btnConflictClose", makeBtn("btnConflictClose")],
    ["btnConflictOverwrite", makeBtn("btnConflictOverwrite")],
  ]);
  const document = {
    activeElement: opener,
    getElementById: (id) => map.get(id) || null,
  };
  const src = bundle(["state", "draft"]) + `globalThis.openConfigConflictDialog = openConfigConflictDialog;`;
  const ctx = { document, console };
  vm.runInNewContext(src, ctx);

  const pending = ctx.openConfigConflictDialog([{ path: "shadows.taa_sharpness", yours: 5, disk: 2 }]);
  assert.equal(dialog.open, true);
  assert.equal(keepBtn.focused, true);
  opener.focused = false;
  keepBtn.click();
  assert.equal(await pending, "keep");
  assert.equal(dialog.open, false);
  assert.equal(opener.focused, true);
});

test("failed save with unrelated pending changes across tabs preserves every pending edit", async () => {
  const src = bundle(["state", "api", "core", "graphics_schema", "apply", "tanks", "draft", "shell", "dashboard", "vehicles", "shadows", "settings"]) + `
    for (const name of ["renderAll", "renderMyTanks", "renderApplyArea", "renderTabDots", "renderActivityQueue", "updateBuildingBadges",
      "updateCamoControls", "renderVehicleHeader", "updateMaintenanceButtons", "renderSetup", "setDrawerOpen", "renderGameStatus"]) {
      globalThis[name] = () => {};
    }
    toast = (m, k) => globalThis.toasts.push([m, k]);
    refreshStatus = async () => {};
    scheduleRefreshStatus = () => {};
    globalThis.testUI = { state, commitSavedConfig, computeConfigDiff, flushUnsavedEdits, setApi: (fn) => { apiFetch = fn; } };
  `;
  const ctx = {
    document: { getElementById: () => ({ classList: { contains: () => false }, hidden: true, textContent: "" }) },
    window: {}, URLSearchParams, console, setTimeout, clearTimeout, toasts: [],
  };
  vm.runInNewContext(src, ctx);
  const { state, commitSavedConfig, computeConfigDiff, flushUnsavedEdits, setApi } = ctx.testUI;
  commitSavedConfig({
    game_dir: "C:/WoT", profile: "enthusiast", replay_cam_enabled: true,
    defaults: { tank_am_scale: 4, tank_anm_scale: 2, camo_scale: 4 },
    shadows: { dynamic_shadows: true, taa_sharpness: 0, diagnostic_logs: true },
    tanks: [{ key: "t1", display_name: "Tiger", enabled: true }],
  }, "rev-1");

  // Pending edits across Graphics, Replays, Settings, and Garage
  state.draft.shadows.diagnostic_logs = false;
  state.draft.replay_cam_enabled = false;
  state.draft.profile = "midrange";
  state.draft.tanks[0].enabled = false;

  setApi(async () => {
    const err = new Error("Save failed: disk full");
    err.status = 500;
    throw err;
  });

  const ok = await flushUnsavedEdits();
  assert.equal(ok, false);
  assert.equal(state.draft.shadows.diagnostic_logs, false);
  assert.equal(state.draft.replay_cam_enabled, false);
  assert.equal(state.draft.profile, "midrange");
  assert.equal(state.draft.tanks[0].enabled, false);
  const diff = computeConfigDiff(state.savedConfig, state.draft);
  assert.equal(diff.hasChanges, true);
  assert.deepEqual({ ...diff.dirtyTabs }, { vehicles: true, shadows: true, replays: true, settings: true });
});

test("renderGraphicsChanges respects schema default:true bools when omitted from saved config (S1)", () => {
  const summary = { innerHTML: "", _signature: "" };
  const diagOpt = {
    dataset: { option: "diagnostic_logs" },
    querySelector: () => ({ firstChild: { textContent: "Diagnostic logs" } }),
  };
  const document = {
    getElementById: (id) => (id === "graphicsChanges" ? summary : null),
    querySelectorAll: (sel) => (sel === "[data-option]" ? [diagOpt] : []),
  };
  const src = bundle(["state", "graphics_schema", "shadows", "shell"]) + `
    globalThis.testUI = { state, renderGraphicsChanges };
  `;
  const ctx = { document, window: {}, console };
  vm.runInNewContext(src, ctx);
  const { state, renderGraphicsChanges } = ctx.testUI;

  // Legacy saved config omits diagnostic_logs (schema default is true)
  state.savedConfig = { shadows: {} };
  state.draft = { shadows: { diagnostic_logs: false } };
  renderGraphicsChanges({ kind: "changes", units: [] });
  assert.match(summary.innerHTML, /Diagnostic logs.*On → Off/);

  // Toggling back on (explicit true) matches omitted default true -> no false diff
  state.draft = { shadows: { diagnostic_logs: true } };
  renderGraphicsChanges({ kind: "up-to-date", units: [] });
  assert.match(summary.innerHTML, /No pending changes/);
});

test("conflict dialog falls back to active tab when opener becomes hidden on close (S3)", async () => {
  const makeBtn = (id, rects = [{ width: 10 }]) => {
    const fns = [];
    return {
      id, focused: false, isConnected: true, disabled: false,
      getClientRects: () => rects,
      focus() { this.focused = true; },
      addEventListener(type, fn) { if (type === "click") fns.push(fn); },
      removeEventListener(type, fn) { const i = fns.indexOf(fn); if (i >= 0) fns.splice(i, 1); },
      click() { [...fns].forEach((fn) => fn()); },
    };
  };
  const hiddenOpener = makeBtn("hiddenSaveBtn", []);
  const tabSettings = makeBtn("tab-settings");
  const reloadBtn = makeBtn("btnConflictReload");
  const dialog = { open: false, showModal() { this.open = true; }, close() { this.open = false; }, addEventListener() {}, removeEventListener() {} };
  const map = new Map([
    ["configConflictDialog", dialog],
    ["conflictDialogList", { innerHTML: "" }],
    ["btnConflictKeep", makeBtn("btnConflictKeep")],
    ["btnConflictReload", reloadBtn],
    ["btnConflictClose", makeBtn("btnConflictClose")],
    ["btnConflictOverwrite", makeBtn("btnConflictOverwrite")],
    ["tab-settings", tabSettings],
  ]);
  const document = { activeElement: hiddenOpener, getElementById: (id) => map.get(id) || null };
  const src = bundle(["state", "draft"]) + `state.page = "settings"; globalThis.openConfigConflictDialog = openConfigConflictDialog;`;
  const ctx = { document, console };
  vm.runInNewContext(src, ctx);

  const pending = ctx.openConfigConflictDialog([{ path: "profile", yours: "midrange", disk: "enthusiast" }]);
  reloadBtn.click();
  assert.equal(await pending, "reload");
  assert.equal(hiddenOpener.focused, false);
  assert.equal(tabSettings.focused, true);
});
