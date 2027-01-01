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

const files = ["state", "api", "core", "graphics_schema", "apply", "tanks", "draft", "shell", "dashboard", "vehicles", "shadows", "settings_model", "settings"];
const source = bundle(files) + `
  const realRenderAttachmentPackage = renderAttachmentPackage;
  for (const name of ["syncDeveloperMode", "renderAll", "renderMyTanks", "renderApplyArea", "renderActivityQueue", "updateBuildingBadges", "updateCamoControls",
    "renderVehicleHeader", "applyShadowDeps", "renderAttachmentPackage", "setDrawerOpen", "renderGameStatus", "renderDiagnostics"]) {
    globalThis[name] = () => {};
  }
  toast = (message, kind) => globalThis.toasts.push([message, kind]);
  confirmDialog = async (options) => { globalThis.confirms.push(options); return globalThis.confirmAnswer; };
  globalThis.testUI = {
    state, commitSavedConfig, computeConfigDiff, computeApplyState, setApi: (fn) => { apiFetch = fn; },
    setLoadSetup: (fn) => { loadSetup = fn; }, setTrigger: (fn) => { triggerAction = fn; },
    showSettingsSection, syncSettingsFormToDraft, renderSettingsAndGit, renderSettingsSectionDots, renderTabDots, renderSetup,
    nextSettingsSection, setupSummary, setupAllLabel, tabDotStates, settingsSectionDots, effectiveComputeMode, computeModeSummary,
    shortCardName, videoMemoryInfo, hardwareRecommendation, storageRows, storageFree, runSetupSteps, resolveDoneWaiters, trackFirstStart,
    cleanStaleVersions, pruneUnusedCache, moveStorage, loadStorage, bindSettings, setRadio, radioValue, SETTINGS_SECTIONS,
    scanTankCache, clearTankCache, exportDiagnostics, tankCacheRows, soldVehicleCacheSummary,
    applyPreset, presetValue, renderTierBadges, renderShadowFeatureChips, GAME_PROGRAM_OPTIONS,
    FEATURE_COSTS, formatFeatureCost,
    renderAttachmentPackage: realRenderAttachmentPackage,
  };
`;

// A small stand-in for the page: just the parts the Settings code touches.
function fakePage() {
  const elements = new Map();
  const lists = { "[data-settings-section]": [], ".settings-section": [] };
  const classList = (el) => ({
    toggle(name, on) { const set = new Set(String(el.className).split(" ").filter(Boolean)); (on ?? !set.has(name)) ? set.add(name) : set.delete(name); el.className = [...set].join(" "); },
    contains: (name) => String(el.className).split(" ").includes(name),
  });
  const make = (id = "") => {
    const el = { id, value: "", checked: false, disabled: false, hidden: false, textContent: "", innerHTML: "", className: "", title: "",
      dataset: {}, style: {}, attrs: {}, tabIndex: 0, children: [], focused: false,
      setAttribute(name, value) { this.attrs[name] = value; }, append(...nodes) { this.children.push(...nodes); },
      replaceChildren(...nodes) { this.children = nodes; }, focus() { this.focused = true; }, addEventListener() {}, scrollIntoView() {} };
    el.classList = classList(el);
    return el;
  };
  const get = (id) => { if (!elements.has(id)) elements.set(id, make(id)); return elements.get(id); };
  const radioGroup = (id, values) => {
    const group = get(id);
    group.radios = values.map((value) => ({ type: "radio", value: String(value), checked: false }));
    group.querySelectorAll = () => group.radios;
    group.querySelector = () => group.radios.find((r) => r.checked) || null;
    return group;
  };
  for (const [id, values] of Object.entries({ cfgUpscaleMode: ["ai", "light", "fast"], cfgProfile: ["enthusiast", "midrange", "stock"], cfgDefTankAm: [2, 4], cfgDefTankAnm: [1, 2, 4], cfgDefCamoScale: [2, 4], cfgDefAttachmentScale: [2, 4] })) radioGroup(id, values);
  const mode = get("cfgComputeMode");
  mode.options = ["auto", "gpu", "cpu"].map((value) => ({ value }));
  mode.append = (option) => mode.options.push(option);
  for (const name of ["game", "quality", "storage", "app", "advanced"]) {
    const tab = make(`stab-${name}`);
    tab.dataset.settingsSection = name;
    const panel = make(`spanel-${name}`);
    lists["[data-settings-section]"].push(tab);
    lists[".settings-section"].push(panel);
    elements.set(tab.id, tab);
    elements.set(panel.id, panel);
  }
  const document = {
    getElementById: get,
    createElement: () => make(),
    querySelectorAll: (selector) => lists[selector] || [],
    querySelector: () => null,
  };
  return { document, get };
}

function load({ config } = {}) {
  const page = fakePage();
  const context = { document: page.document, window: {}, URLSearchParams, console, setTimeout, clearTimeout, toasts: [], confirms: [], confirmAnswer: true };
  vm.runInNewContext(source, context);
  const ui = context.testUI;
  ui.commitSavedConfig(config || {
    game_dir: "C:/WoT", profile: "enthusiast", gpu_id: 0, e_cores_only: true, upscale_mode: "ai", compute_mode: "auto", include_camos: true,
    defaults: { tank_am_scale: 4, tank_anm_scale: 2, camo_scale: 4 }, ui: { startup_tab: "tanks", minimize_to_tray: false, remember_window: true },
    shadows: {}, tanks: [{ key: "t1", display_name: "Tiger", enabled: true }],
  }, "rev-1");
  return { ui, page, context };
}

const patch = (ui) => JSON.parse(JSON.stringify(ui.computeConfigDiff(ui.state.savedConfig, ui.state.draft).payload.patch));

// ---- Sections -------------------------------------------------------------------------------------

test("the side list moves with the arrow keys, Home and End, and wraps", () => {
  const { ui } = load();
  assert.deepEqual([...ui.SETTINGS_SECTIONS], ["game", "quality", "storage", "app", "advanced"]);
  assert.equal(ui.nextSettingsSection("game", "ArrowDown"), "quality");
  assert.equal(ui.nextSettingsSection("advanced", "ArrowDown"), "game");
  assert.equal(ui.nextSettingsSection("game", "ArrowUp"), "advanced");
  assert.equal(ui.nextSettingsSection("storage", "ArrowRight"), "app");
  assert.equal(ui.nextSettingsSection("storage", "ArrowLeft"), "quality");
  assert.equal(ui.nextSettingsSection("app", "Home"), "game");
  assert.equal(ui.nextSettingsSection("game", "End"), "advanced");
  assert.equal(ui.nextSettingsSection("game", "a"), null);
});

test("showing a section shows one panel, updates the tabs and remembers it", () => {
  const { ui, page } = load();
  const saved = [];
  ui.setApi(async (url, opts = {}) => { saved.push([url, opts.body]); return {}; });
  ui.showSettingsSection("storage");
  const tab = (name) => page.get(`stab-${name}`);
  const panel = (name) => page.get(`spanel-${name}`);
  assert.equal(ui.state.settingsSection, "storage");
  assert.equal(tab("storage").attrs["aria-selected"], "true");
  assert.equal(tab("storage").tabIndex, 0);
  assert.equal(tab("game").attrs["aria-selected"], "false");
  assert.equal(tab("game").tabIndex, -1);
  assert.deepEqual(["game", "quality", "storage", "app", "advanced"].map((n) => panel(n).hidden), [true, true, false, true, true]);
  assert.deepEqual(saved, [["/api/ui-state", JSON.stringify({ settings_section: "storage" })]]);
  ui.showSettingsSection("nonsense", { restoring: true });
  assert.equal(ui.state.settingsSection, "game");
  assert.equal(saved.length, 1);
});

// ---- Old controls still change the draft the same way ---------------------------------------------

test("every old control still writes the same draft key", () => {
  const { ui, page } = load();
  const get = page.get;
  const edit = (apply) => { apply(); ui.syncSettingsFormToDraft(); return patch(ui); };

  ui.renderSettingsAndGit();
  assert.deepEqual(patch(ui), {});

  assert.deepEqual(edit(() => { get("cfgGameDir").value = "D:/Games/WoT  "; }), { game_dir: "D:/Games/WoT" });
  get("cfgGameDir").value = "C:/WoT";
  assert.deepEqual(edit(() => { page.get("cfgProfile").radios[1].checked = true; page.get("cfgProfile").radios[0].checked = false; }), { profile: "midrange" });
  assert.deepEqual(edit(() => { get("cfgGpuId").value = "-3"; get("cfgProfile").radios[1].checked = false; get("cfgProfile").radios[0].checked = true; }), {});
  assert.deepEqual(edit(() => { get("cfgGpuId").value = "2"; }), { gpu_id: 2 });
  assert.deepEqual(edit(() => { get("cfgECoresOnly").checked = false; }), { gpu_id: 2, e_cores_only: false });
  assert.deepEqual(edit(() => { get("cfgComputeMode").value = "gpu"; }),
    { gpu_id: 2, e_cores_only: false, compute_mode: "gpu" });
  assert.deepEqual(edit(() => { get("cfgIncludeCamos").checked = false; }),
    { gpu_id: 2, e_cores_only: false, compute_mode: "gpu", include_camos: false });
});

test("default detail, app options and folders write the same sections as before", () => {
  const { ui, page } = load();
  const get = page.get;
  ui.renderSettingsAndGit();
  const check = (apply, expected) => { apply(); ui.syncSettingsFormToDraft(); assert.deepEqual(patch(ui), expected); };
  const pick = (id, value) => { for (const r of get(id).radios) r.checked = r.value === String(value); };

  check(() => pick("cfgDefTankAm", 2), { defaults: { tank_am_scale: 2 } });
  check(() => pick("cfgDefTankAnm", 1), { defaults: { tank_am_scale: 2, tank_anm_scale: 1 } });
  check(() => pick("cfgDefCamoScale", 2), { defaults: { tank_am_scale: 2, tank_anm_scale: 1, camo_scale: 2 } });
  check(() => pick("cfgDefAttachmentScale", 4), { defaults: { tank_am_scale: 2, tank_anm_scale: 1, camo_scale: 2, attachment_scale: 4 } });
  pick("cfgDefTankAm", 4); pick("cfgDefTankAnm", 2); pick("cfgDefCamoScale", 4); pick("cfgDefAttachmentScale", 2);
  check(() => { get("cfgStartupTab").value = "replays"; get("cfgMinimizeToTray").checked = true; get("cfgRememberWindow").checked = false; },
    { ui: { startup_tab: "replays", minimize_to_tray: true, remember_window: false } });
  check(() => { get("cfgStorageRoot").value = "E:/WoT-GIM"; get("cfgCustomFolders").checked = true; get("cfgOutDir").value = "F:/packages"; },
    { ui: { startup_tab: "replays", minimize_to_tray: true, remember_window: false },
      paths: { storage_root: "E:/WoT-GIM", custom_folders: true, cache_dir: "", out_dir: "F:/packages" } });
});

test("showing the settings never changes the draft, even for a mode the list does not offer", () => {
  const { ui, page } = load({ config: {
    game_dir: "C:/WoT", profile: "midrange", gpu_id: 1, e_cores_only: false, upscale_mode: "light", compute_mode: "cpu", include_camos: false,
    defaults: { tank_am_scale: 2, tank_anm_scale: 1, camo_scale: 2 }, ui: { startup_tab: "replays", minimize_to_tray: true, remember_window: false },
    shadows: {}, tanks: [],
  } });
  const before = JSON.stringify(ui.state.draft);
  ui.renderSettingsAndGit();
  ui.renderSettingsAndGit();
  assert.equal(JSON.stringify(ui.state.draft), before);
  assert.equal(page.get("cfgComputeMode").value, "cpu");
  ui.syncSettingsFormToDraft();
  assert.equal(ui.state.draft.compute_mode, "cpu");
  assert.deepEqual(patch(ui), {});
});

// ---- Compute mode and NPU ---------------------------------------------------------------------------

test("quality edits stay in draft and compute modes match the worker", () => {
  const { ui, page } = load();
  ui.renderSettingsAndGit();
  page.get("cfgUpscaleMode").radios.forEach((radio) => { radio.checked = radio.value === "fast"; });
  ui.syncSettingsFormToDraft();
  assert.deepEqual(patch(ui), { upscale_mode: "fast" });
  assert.equal(ui.state.savedConfig.upscale_mode, "ai");
  for (const [mode, expected] of [["gpu", "gpu"], ["cpu", "cpu"], ["npu", "cpu"], ["gpu+npu", "auto"]]) {
    assert.equal(ui.effectiveComputeMode(mode), expected);
  }
  assert.match(ui.computeModeSummary("auto", true).text, /graphics card.*CPU/);
  assert.match(ui.computeModeSummary("gpu").text, /requires/);
  assert.match(ui.computeModeSummary("cpu").text, /only the CPU/);
});

const item = (id, state, extra = {}) => ({ id, title: id, state, detail: `${id} detail`, ...extra });

test("setup summary: all fine, something missing, a check that failed, still loading", () => {
  const { ui } = load();
  const ready = ui.setupSummary({ items: [item("gpu", "ok"), item("renderdoc", "optional", { action: "renderdoc" }), item("vram", "info")] });
  assert.deepEqual([ready.kind, ready.title, ready.rows.length, ready.canInstall, ready.total], ["ready", "This PC is ready", 0, false, 3]);

  const missing = ui.setupSummary({ items: [item("gpu", "ok"), item("tools", "action", { action: "tools" }), item("webview2", "warning")] });
  assert.equal(missing.kind, "attention");
  assert.equal(missing.title, "2 things need attention");
  assert.deepEqual(missing.rows.map((r) => r.id), ["tools", "webview2"]);
  assert.equal(missing.canInstall, true);
  assert.equal(ui.setupSummary({ items: [item("tools", "action", { action: "tools" }), item("ok", "ok")] }).title, "1 thing needs attention");

  const blocked = ui.setupSummary({ items: [item("models", "action", { action: "models", blocked: "Install DirectML first." })] });
  assert.equal(blocked.canInstall, false);

  const failed = ui.setupSummary({ items: [item("gpu", "ok")] }, "HTTP 500");
  assert.deepEqual([failed.kind, failed.title, failed.text, failed.tone], ["failed", "Couldn't check this PC", "HTTP 500", "red"]);
  assert.equal(ui.setupSummary(null).kind, "loading");
  assert.equal(ui.setupAllLabel(10), "Show all 10 checks");
});

test("the setup check draws only the rows that need attention, and every check in the table", () => {
  const { ui, page } = load();
  ui.state.setup = { items: [item("gpu", "ok"), item("tools", "action", { action: "tools", action_label: "Download tools" }), item("disk", "ok")],
    version: "1.0.0", installed: true, data_dir: "D:/data", gpus: [], streaming_profile: "stock" };
  ui.renderSetup();
  assert.equal(page.get("setupBadge").textContent, "1 thing needs attention");
  assert.equal(page.get("setupItems").children.length, 1);
  assert.equal(page.get("setupTable").children.length, 3);
  assert.equal(page.get("setupAllSummary").textContent, "Show all 3 checks");
  assert.equal(page.get("btnSetupInstall").hidden, false);
  assert.equal(page.get("gitCard").hidden, true);
  ui.state.setup = { ...ui.state.setup, items: [item("gpu", "ok")], installed: false };
  ui.renderSetup();
  assert.equal(page.get("setupBadge").textContent, "This PC is ready");
  assert.equal(page.get("setupItems").children.length, 0);
  assert.equal(page.get("btnSetupInstall").hidden, true);
  assert.equal(page.get("gitCard").hidden, true);
  ui.state.developerMode = true;
  ui.renderSetup();
  assert.equal(page.get("gitCard").hidden, false);
  ui.state.setupError = "Network down";
  ui.renderSetup();
  assert.equal(page.get("setupBadge").textContent, "Couldn't check this PC");
  assert.equal(page.get("setupNote").textContent, "Network down");
});

// ---- Dots ---------------------------------------------------------------------------------------------

test("a tab gets a dot only for edits made on that tab; Settings also when setup needs something", () => {
  const { ui } = load();
  const clean = { items: [item("gpu", "ok")] };
  const needs = { items: [item("tools", "action", { action: "tools" })] };
  const dots = (diff, setup) => JSON.parse(JSON.stringify(ui.tabDotStates(diff, setup)));
  const none = { hasChanges: false, dirtyTabs: {} };
  assert.deepEqual(dots(none, clean), { tanks: false, shadows: false, replays: false, settings: false });
  assert.deepEqual(dots({ dirtyTabs: { shadows: true } }, clean), { tanks: false, shadows: true, replays: false, settings: false });
  assert.deepEqual(dots({ dirtyTabs: { vehicles: true } }, clean), { tanks: true, shadows: false, replays: false, settings: false });
  assert.deepEqual(dots({ dirtyTabs: { settings: true } }, clean), { tanks: false, shadows: false, replays: false, settings: true });
  assert.deepEqual(dots(none, needs), { tanks: false, shadows: false, replays: false, settings: true });
  assert.deepEqual(dots(none, null), { tanks: false, shadows: false, replays: false, settings: false });
});

test("one real edit puts a dot on one header tab even while the server plan has work for every tab", () => {
  const { ui, page } = load();
  ui.state.status = { sync_plan: { tanks_build: ["t1"], native_apply: true, replay_studio_action: "build" } };
  ui.state.draft.shadows = { dynamic_shadows: true };
  ui.renderTabDots();
  assert.deepEqual(["tabDotTanks", "tabDotShadows", "tabDotReplays", "tabDotSettings"].map((id) => page.get(id).hidden), [true, false, true, true]);
});

test("section dots: edits in that section, setup problems on Game, disk space on Storage", () => {
  const { ui } = load();
  const dots = (patchObj, setup, status) => JSON.parse(JSON.stringify(ui.settingsSectionDots({ payload: { patch: patchObj } }, setup, status)));
  const off = { game: false, quality: false, storage: false, app: false, advanced: false };
  assert.deepEqual(dots({}, null, null), off);
  assert.deepEqual(dots({ game_dir: "x" }, null, null), { ...off, game: true });
  assert.deepEqual(dots({ profile: "stock", defaults: { camo_scale: 2 } }, null, null), { ...off, quality: true });
  assert.deepEqual(dots({ ui: { startup_tab: "shadows" } }, null, null), { ...off, app: true });
  assert.deepEqual(dots({ compute_mode: "cpu", paths: {} }, null, null), { ...off, advanced: true });
  assert.deepEqual(dots({}, { items: [item("disk", "warning")] }, null), { ...off, storage: true });
  assert.deepEqual(dots({}, { items: [item("tools", "action")] }, null), { ...off, game: true });
  assert.deepEqual(dots({}, null, { client: { valid: false } }), { ...off, game: true });
});

// ---- Quality and Storage -----------------------------------------------------------------------------

test("the detected card is named by size and marks the choice that fits", () => {
  const { ui, page } = load();
  const GIB = 1 << 30;
  assert.equal(ui.shortCardName("AMD Radeon RX 9070 XT"), "RX 9070 XT");
  assert.equal(ui.shortCardName("NVIDIA GeForce RTX 4070"), "RTX 4070");
  const info = ui.videoMemoryInfo({ gpus: [{ name: "Intel(R) UHD Graphics", vram_bytes: GIB / 2 }, { name: "AMD Radeon RX 9070 XT", vram_bytes: 15.9 * GIB }], streaming_profile: "enthusiast" });
  assert.equal(info.text, "Your card: RX 9070 XT, 16 GB");
  assert.equal(ui.videoMemoryInfo({ gpus: [] }), null);
  ui.state.setup = { items: [], gpus: [{ name: "AMD Radeon RX 9070 XT", vram_bytes: 16 * GIB }], streaming_profile: "enthusiast" };
  ui.renderSetup();
  assert.equal(page.get("cfgProfileCard").textContent, "Your card: RX 9070 XT, 16 GB");
  assert.deepEqual(["Enthusiast", "Midrange", "Stock"].map((n) => page.get(`cfgProfileTag${n}`).hidden), [false, true, true]);
});

test("Advanced folder details survive a late lightweight settings request", async () => {
  const { ui, page } = load();
  let release;
  const urls = [];
  ui.setApi((url) => {
    urls.push(url);
    if (url.includes("usage=0")) return new Promise((resolve) => { release = resolve; });
    return Promise.resolve({ usage: { cache_dir: { path: "E:/Cache", exists: false } } });
  });
  const earlier = ui.loadStorage();
  ui.state.settingsSection = "advanced";
  page.get("foldersFold").open = true;
  await ui.loadStorage();
  release({ paths: {} });
  await earlier;
  assert.deepEqual(urls, ["/api/storage?usage=0", "/api/storage"]);
  assert.match(page.get("cfgCacheDirMeta").textContent, /E:\/Cache/);
});

test("storage: sizes, shares and free space once", () => {
  const { ui } = load();
  const usage = {
    cache_dir: { path: "D:/c", exists: true, used_bytes: 600, free_bytes: 1000, drive: "D:" },
    out_dir: { path: "D:/o", exists: true, used_bytes: 400, free_bytes: 1000, drive: "D:" },
  };
  const { rows, total } = ui.storageRows(usage);
  assert.equal(total, 1000);
  assert.deepEqual(JSON.parse(JSON.stringify(rows.map((r) => [r.label, r.bytes, r.share]))), [["Finished upscales", 600, 60], ["Built packages", 400, 40]]);
  assert.deepEqual({ ...ui.storageFree(usage) }, { bytes: 1000, drive: "D:" });
  assert.equal(ui.storageFree({}), null);
});

// ---- Destructive and long actions ask first, with exact words -----------------------------------------

test("removing old packages and deleting finished upscales say what they do, and do nothing when declined", async () => {
  const { ui, context } = load();
  const calls = [];
  ui.setApi(async (url, opts = {}) => { calls.push([opts.method || "GET", url]); return { removed: [], errors: [], removed_count: 0, removed_bytes: 0 }; });
  ui.state.staleVersions = { groups: [{ version: "2.4.1.0", dir: "x", files: ["a.wotmod", "b.wotmod"], other_files: [] }] };
  context.confirmAnswer = false;
  await ui.cleanStaleVersions();
  assert.equal(calls.length, 0);
  const stale = context.confirms[0];
  assert.equal(stale.title, "Remove old packages?");
  assert.equal(stale.danger, true);
  assert.match(stale.text, /deletes 2 WOT G\.I\.M packages from the mods folder of older game versions \(2\.4\.1\.0\)/);
  assert.match(stale.text, /Other mods stay/);
  assert.match(stale.text, /World of Tanks must be closed/);

  ui.state.unusedCache = { unused_count: 3, unused_bytes: 3 * 1048576 };
  await ui.pruneUnusedCache();
  assert.equal(calls.length, 0);
  const prune = context.confirms[1];
  assert.equal(prune.title, "Delete finished upscales?");
  assert.match(prune.text, /deletes 3 finished upscales \(3\.0 MB\)/);
  assert.match(prune.text, /have to be made again, which can take hours/);
  assert.equal(prune.danger, true);
});

test("per-tank upscales: biggest first, shown names, shared files kept", () => {
  const { ui } = load();
  const rows = JSON.parse(JSON.stringify(ui.tankCacheRows([
    { key: "a", name: "server A", files: 2, bytes: 10, shared_files: 1 },
    { key: "b", name: "server B", files: 5, bytes: 500, shared_files: 0 },
  ], (key) => (key === "b" ? "Tiger" : ""))));
  assert.deepEqual(rows, [
    { key: "b", name: "Tiger", files: 5, bytes: 500, shared: 0 },
    { key: "a", name: "server A", files: 2, bytes: 10, shared: 1 },
  ]);
});

test("soldVehicleCacheSummary detects not-in-garage exclusive caches and respects unknown/stale states", () => {
  const { ui } = load();
  const rows = [
    { key: "owned", name: "Owned", files: 4, bytes: 400, shared: 1 },
    { key: "sold", name: "Sold", files: 3, bytes: 300, shared: 0 },
    { key: "sold_empty", name: "Empty", files: 0, bytes: 0, shared: 0 },
  ];
  const cfgTanks = [
    { key: "owned", vehicle_dir: "G01_Owned" },
    { key: "sold", vehicle_dir: "G02_Sold" },
    { key: "sold_empty", vehicle_dir: "G03_Empty" },
  ];
  assert.equal(ui.soldVehicleCacheSummary(rows, cfgTanks, null).status, "unknown");
  assert.equal(ui.soldVehicleCacheSummary(rows, cfgTanks, { ownership_state: "unknown" }).status, "unknown");
  const ready = JSON.parse(JSON.stringify(ui.soldVehicleCacheSummary(rows, cfgTanks, {
    ownership_state: "known",
    snapshot_stale: true,
    active_owned_dirs: ["g01_owned"],
  })));
  assert.equal(ready.status, "ready");
  assert.equal(ready.stale, true);
  assert.deepEqual(ready.soldKeys, ["sold", "sold_empty"]);
  assert.deepEqual(ready.recoverable.map((r) => r.key), ["sold"]);
  assert.equal(ready.totalBytes, 300);
  assert.equal(ready.totalFiles, 3);
});

test("deleting one tank's upscales asks first, names the tank and size, and does nothing when declined", async () => {
  const { ui, page, context } = load();
  const calls = [];
  ui.setApi(async (url, opts = {}) => {
    calls.push([opts.method || "GET", url, opts.body]);
    if (url === "/api/storage/tanks") return { cache_dir: "C:/cache", tanks: [{ key: "t1", name: "x", files: 3, bytes: 3 * 1048576, shared_files: 1 }], warnings: [] };
    if (url === "/api/storage/tanks/clear") return { ok: true, tank: "t1", deleted_files: 3, deleted_bytes: 3 * 1048576, errors: [] };
    return {};
  });
  await ui.scanTankCache();
  assert.match(page.get("tankCacheList").innerHTML, /<th scope="row">Tiger<\/th>/);
  assert.match(page.get("tankCacheList").innerHTML, /data-clear-tank="t1"/);
  assert.doesNotMatch(page.get("tankCacheList").innerHTML, / disabled>/);
  assert.equal(page.get("tankCacheTable").hidden, false);
  const button = { dataset: { clearTank: "t1", tankName: "Tiger", tankBytes: String(3 * 1048576) } };
  context.confirmAnswer = false;
  calls.length = 0;
  await ui.clearTankCache(button);
  assert.equal(calls.length, 0);
  const asked = context.confirms.at(-1);
  assert.equal(asked.title, "Delete the finished upscales of Tiger?");
  assert.match(asked.text, /deletes 3\.0 MB of finished upscales that only Tiger uses/);
  assert.match(asked.text, /can take hours/);
  assert.equal(asked.danger, true);
  context.confirmAnswer = true;
  await ui.clearTankCache(button);
  assert.deepEqual(calls[0], ["POST", "/api/storage/tanks/clear", JSON.stringify({ tank: "t1" })]);
  assert.ok(calls.some(([, url]) => url === "/api/storage/tanks"), "the list is checked again");
  assert.deepEqual([...context.toasts.at(-1)], ["Deleted 3 finished upscales (3.0 MB).", "ok"]);
  ui.state.jobRunning = true;
  calls.length = 0;
  await ui.clearTankCache(button);
  assert.equal(calls.length, 0, "nothing is deleted while a job runs");
});

test("FEATURE_COSTS reports sourced measurements with scope and keeps unmeasured options explicit", () => {
  const { ui } = load();
  const ssr = ui.formatFeatureCost("screen_space_reflections");
  assert.equal(ssr.measured, true);
  assert.ok(ssr.parts.some((p) => p.includes("22%")));
  assert.match(ssr.scope, /RX 9070 XT/);
  const taa = ui.formatFeatureCost("fast_taa");
  assert.equal(taa.measured, true);
  assert.ok(taa.parts.some((p) => p.includes("70 MB")));
  assert.ok(taa.parts.some((p) => p.includes("11.5%")));
  const unmeasured = ui.formatFeatureCost("water_effects");
  assert.equal(unmeasured.measured, false);
  assert.deepEqual([...unmeasured.parts], ["Cost not measured"]);
  assert.equal(ui.FEATURE_COSTS.water_effects, undefined);
});

test("hardwareRecommendation produces draft-only suggestions from VRAM, DirectML, and hybrid CPU", () => {
  const GIB = 1024 ** 3;
  const { ui } = load();
  assert.equal(ui.hardwareRecommendation(null, null, {}).ready, false);

  const high = JSON.parse(JSON.stringify(ui.hardwareRecommendation(
    { gpus: [{ name: "AMD Radeon RX 9070 XT", vram_bytes: 16 * GIB }], streaming_profile: "enthusiast" },
    { compute: { directml: { ready: true }, hybrid: true, e_cores: [12, 13, 14, 15] } },
    { profile: "midrange", upscale_mode: "fast", e_cores_only: false, defaults: { tank_am_scale: 2, tank_anm_scale: 1, camo_scale: 2, attachment_scale: 2 } },
  )));
  assert.equal(high.ready, true);
  assert.equal(high.patch.profile, "enthusiast");
  assert.equal(high.patch.upscale_mode, "ai");
  assert.equal(high.patch.e_cores_only, true);
  assert.deepEqual(high.patch.defaults, { tank_am_scale: 4, tank_anm_scale: 2, camo_scale: 4 });
  assert.equal(high.patch.shadows, undefined);

  const low = JSON.parse(JSON.stringify(ui.hardwareRecommendation(
    { gpus: [{ name: "GTX 1060", vram_bytes: 6 * GIB }], streaming_profile: "stock" },
    { compute: { directml: { ready: false }, hybrid: false, total_cores: 6 } },
    { profile: "enthusiast", upscale_mode: "ai", defaults: { tank_am_scale: 4, tank_anm_scale: 2, camo_scale: 4, attachment_scale: 2 } },
  )));
  assert.equal(low.patch.profile, "stock");
  assert.equal(low.patch.upscale_mode, "fast");
  assert.deepEqual(low.patch.defaults, { tank_am_scale: 2, tank_anm_scale: 1, camo_scale: 2 });

  const noDml = ui.hardwareRecommendation(
    { gpus: [{ name: "RTX 3080", vram_bytes: 10 * GIB }], streaming_profile: "midrange" },
    null,
    { profile: "midrange", upscale_mode: "ai", defaults: { tank_am_scale: 4, tank_anm_scale: 2, camo_scale: 2, attachment_scale: 2 } },
  );
  assert.equal(noDml.changesCount, 0);
  assert.equal(noDml.patch.upscale_mode, undefined);
});

test("export diagnostics saves one zip and says where, and what was missing", async () => {
  const { ui, page } = load();
  const calls = [];
  ui.setApi(async (url, opts = {}) => {
    calls.push([opts.method || "GET", url]);
    return { ok: true, path: "D:\\data\\diagnostics\\wotgim-diagnostics-1.zip", files: ["config.json", "verify.txt"], missing: ["studio.log"] };
  });
  await ui.exportDiagnostics();
  assert.deepEqual(calls, [["POST", "/api/diagnostics/export"]]);
  assert.equal(page.get("diagExportResult").textContent, "Saved D:\\data\\diagnostics\\wotgim-diagnostics-1.zip. Not found: studio.log.");
  assert.equal(page.get("btnOpenDiagnostics").hidden, false);
  assert.equal(page.get("btnExportDiagnostics").disabled, false);
});
test("Graphics: badges say which options change the game program; presets turn on only what they say; paused shows amber", () => {
  const { ui, page } = load();
  const keys = ["dynamic_shadows", "water_effects", "screen_space_reflections", "ssr_surface_reflections", "ssr_water_reflections", "ssr_water_shader", "water_wakes", "exe_shadow_patch", "extend_shadow_detail", "universal_atlas", "sharp_scenery_shadows", "sniper_shadow_focus", "own_tank_sss", "track_mud", "track_blur", "fast_taa", "spread_bone_uploads", "cpu_opt", "pipeline_hash_opt"];
  const options = keys.map((key) => {
    const strong = { html: "", insertAdjacentHTML(_where, html) { this.html += html; } };
    const input = { checked: true };
    return { key, strong, input, dataset: { option: key }, querySelector: (sel) => (sel.includes("strong") ? strong : input) };
  });
  const chips = keys.map((key) => ({ dataset: { shState: key }, innerHTML: "" }));
  page.document.querySelectorAll = (sel) => (sel.includes("[data-sh-state]") ? chips : sel.includes(".option[data-option]") ? options : []);
  page.document.querySelector = (sel) => options.find((o) => sel.includes(`"${o.key}"`))?.input || null;
  ui.renderTierBadges();
  const badge = (key) => options.find((o) => o.key === key).strong.html;
  assert.match(badge("dynamic_shadows"), />Mod package</);
  assert.match(badge("water_effects"), />Mod package</);
  for (const key of ui.GAME_PROGRAM_OPTIONS) assert.match(badge(key), />Game program</);
  const experimental = ["own_tank_sss", "track_mud", "track_blur", "sharp_scenery_shadows", "fast_taa", "ssr_water_shader", "water_wakes", "spread_bone_uploads", "pipeline_hash_opt"];
  const on = () => options.filter((o) => o.input.checked).map((o) => o.key);
  ui.applyPreset("mods");
  assert.deepEqual(on(), ["dynamic_shadows", "water_effects"], "Mods only: .wotmod options and nothing else");
  ui.applyPreset("stable");
  assert.deepEqual(on(), keys.filter((k) => !experimental.includes(k)));
  ui.applyPreset("default");
  assert.deepEqual(on(), []);
  assert.match(badge("screen_space_reflections"), />Needs High-resolution shadows</);
  assert.match(badge("water_wakes"), />Needs Enhanced water surface, waves &amp; foam</);
  ui.state.status = { shadow_features: { water_effects: { state: "paused", detail: "Paused until WOT G.I.M supports this game version" } } };
  ui.renderShadowFeatureChips();
  assert.match(chips.find((c) => c.dataset.shState === "water_effects").innerHTML, /pill-amber"[^>]*>Paused</);
});
test("Graphics: 3D track mud, with its Compare button, track motion blur, the new wake and the two processor switches are offered once, on the Experimental tab", () => {
  const html = fs.readFileSync(path.join(import.meta.dirname, "../unified/gui_static/index.html"), "utf8");
  const panels = html.split(/(?=<section\b[^>]*\brole="tabpanel")/);
  const holding = (text) => panels.filter((panel) => panel.includes(text)).map((panel) => panel.match(/ id="([\w-]+)"/)[1]);
  for (const text of ['data-option="track_mud"', 'id="shTrackMud"', 'id="compareMud"', 'data-sh-state="track_mud"',
    'data-option="track_blur"', 'id="shTrackBlur"', 'id="shTrackBlurStrength"', 'data-sh-state="track_blur"',
    'data-option="water_wakes"', 'id="shWaterWakes"', 'id="compareWakes"', 'data-sh-state="water_wakes"',
      'data-option="spread_bone_uploads"', 'id="shSpreadBones"', 'data-sh-state="spread_bone_uploads"',
      'data-option="pipeline_hash_opt"', 'id="shPipelineHash"', 'data-sh-state="pipeline_hash_opt"']) {
    assert.equal(html.split(text).length, 2, text);
    assert.deepEqual(holding(text), ["gpanelExperimental"], text);
  }
});
test("moving storage asks first, says it deletes the old copies, and changes nothing when declined", async () => {
  const { ui, context, page } = load();
  const calls = [];
  ui.setApi(async (url, opts = {}) => {
    calls.push([opts.method || "GET", url]);
    return url === "/api/browse-folder" ? { path: "E:/Mods", cancelled: false } : { ok: true };
  });
  page.get("cfgStorageRoot").value = "";
  context.confirmAnswer = false;
  await ui.moveStorage();
  assert.deepEqual(calls, [["POST", "/api/browse-folder"]]);
  const ask = context.confirms[0];
  assert.match(ask.text, /copied to E:\/Mods, then the old copies are deleted/);
  assert.match(ask.text, /enough free space/);
  assert.match(ask.text, /link keeps its original files/);
  context.confirmAnswer = true;
  calls.length = 0;
  await ui.moveStorage();
  assert.deepEqual(calls, [["POST", "/api/browse-folder"], ["POST", "/api/storage/migrate"]]);
  ui.state.jobRunning = true;
  calls.length = 0;
  await ui.moveStorage();
  assert.equal(calls.length, 0);
});

// ---- First start ---------------------------------------------------------------------------------------

const okStatus = (tanks = []) => ({ client: { valid: true, version: "2.4.2.1" }, tanks });
const plan = (extra = {}) => ({ valid: true, ...extra });

test("first start: no folder, then missing parts, then no tanks, then the first apply, then one line", () => {
  const { ui } = load();
  const run = (input) => JSON.parse(JSON.stringify(ui.computeApplyState({ jobs: [], ...input })));
  const needs = { items: [item("tools", "action", { action: "tools", title: "Upscaler tools" })] };

  let s = run({ status: { client: { valid: false }, tanks: [] } });
  assert.deepEqual([s.kind, s.title, s.buttons[0].id], ["no-client", "World of Tanks not found", "chooseFolder"]);

  s = run({ status: okStatus(), plan: plan({ core_build: true }), setup: needs });
  assert.deepEqual([s.kind, s.buttons[0].id, s.buttons[0].label], ["setup", "setup", "Install what's missing"]);
  assert.equal(s.text, "1 thing to install first.");
  assert.deepEqual([...s.installs], ["Upscaler tools: tools detail"]);
  s = run({ status: okStatus(), plan: plan({ core_build: true }), setup: needs, setupRunning: true });
  assert.equal(s.buttons[0].disabled, true);
  s = run({ status: okStatus(), plan: plan({ core_build: true }), setup: needs, setupNote: "Upscaler tools finished, but it still shows as missing. Restart the app, then check again." });
  assert.match(s.notes[0], /still shows as missing/);

  s = run({ status: okStatus(), plan: plan({ core_build: true }), setup: { items: [item("tools", "ok")] } });
  assert.deepEqual([s.kind, s.title, s.buttons[0].id], ["first-tank", "Pick your first tank", "addTank"]);
  assert.deepEqual(s.buttons.slice(1).map((b) => b.label), ["Apply without a tank", "See details"]);

  const diff = { hasChanges: true, items: ["Add Tiger"], payload: { patch: {} } };
  s = run({ status: okStatus(), plan: plan({ tanks_build: ["t1"] }), diff, tankNames: { t1: "Tiger" } });
  assert.deepEqual([s.kind, s.title, s.buttons[0].id], ["changes", "1 change ready", "apply"]);

  const tank = { key: "t1", enabled: true };
  s = run({ status: okStatus([tank]), plan: plan(), lastOutcome: { ok: true, message: "done" }, firstStart: true, shadows: {} });
  assert.equal(s.kind, "up-to-date");
  assert.deepEqual([...s.notes], ["In WoT, set Texture Quality to Maximum."]);
  assert.equal(s.firstApply, true);

  s = run({ status: okStatus([tank]), plan: plan(), lastOutcome: { ok: true }, firstStart: false, shadows: {} });
  assert.deepEqual([...s.notes], []);
  s = run({ status: okStatus([tank]), plan: plan(), lastOutcome: { ok: false, message: "no" }, firstStart: true, shadows: {} });
  assert.deepEqual([...s.notes], []);
  s = run({ status: okStatus([tank]), plan: plan(), lastOutcome: { ok: true, checks: [] }, firstStart: true, shadows: {} });
  assert.deepEqual([...s.notes], []);
});

test("a session that starts on the first-start path shows the line once, then it is over", () => {
  const { ui } = load();
  ui.trackFirstStart({ kind: "first-tank", firstApply: false });
  assert.equal(ui.state.firstStart, true);
  ui.trackFirstStart({ kind: "changes", firstApply: false });
  assert.equal(ui.state.firstStart, true);
  ui.trackFirstStart({ kind: "up-to-date", firstApply: true });
  assert.equal(ui.state.firstApplyShown, true);
  ui.trackFirstStart({ kind: "changes", firstApply: false });
  assert.equal(ui.state.firstStart, false);
  assert.equal(ui.state.firstApplyShown, false);
});

// ---- runSetupSteps -------------------------------------------------------------------------------------

// Fake setup list: each step is "action" until it has been run (unless it is listed as stuck).
function setupRun({ steps, stuck = [], failOn = null, outcomeFor = null }) {
  const { ui, context } = load();
  const done = new Set();
  const started = [];
  ui.setLoadSetup(async () => {
    ui.state.setupError = "";
    ui.state.setup = { items: steps.map((s) => item(s.action, done.has(s.action) && !stuck.includes(s.action) ? "ok" : "action", { action: s.action, title: s.title || s.action, blocked: s.blocked })) };
  });
  ui.setTrigger(async (url, body) => {
    started.push(body.action);
    done.add(body.action);
    const outcome = outcomeFor ? outcomeFor(body.action) : { ok: body.action !== failOn, message: "x" };
    Promise.resolve().then(() => ui.resolveDoneWaiters(outcome));
    return true;
  });
  return { ui, context, started };
}

test("setup runs the steps one after another and ends when nothing is missing", async () => {
  const { ui, started } = setupRun({ steps: [{ action: "directml" }, { action: "tools" }, { action: "models" }] });
  assert.equal(await ui.runSetupSteps(), "done");
  assert.deepEqual(started, ["directml", "tools", "models"]);
  assert.equal(ui.state.setupRunning, false);
  assert.equal(ui.state.setupNote, "");
});

test("setup stops at the first failure and starts nothing after it", async () => {
  const { ui, context, started } = setupRun({ steps: [{ action: "directml" }, { action: "tools" }, { action: "models" }], failOn: "tools" });
  assert.equal(await ui.runSetupSteps(), "failed");
  assert.deepEqual(started, ["directml", "tools"]);
  assert.match(ui.state.setupNote, /tools didn't finish\. The log has the details\./);
  assert.equal(context.toasts.at(-1)[1], "warn");
  assert.equal(ui.state.setupRunning, false);
});

test("a cancelled step stops with a plain message", async () => {
  const { ui, started } = setupRun({ steps: [{ action: "tools" }, { action: "models" }], outcomeFor: () => ({ ok: false, cancelled: true }) });
  assert.equal(await ui.runSetupSteps(), "failed");
  assert.deepEqual(started, ["tools"]);
  assert.equal(ui.state.setupNote, "Setup was canceled.");
});

test("a step that still shows as needed after it finished stops the loop instead of repeating", async () => {
  const { ui, started } = setupRun({ steps: [{ action: "directml", title: "Faster upscaling (DirectML)" }, { action: "tools" }], stuck: ["directml"] });
  assert.equal(await ui.runSetupSteps(), "stuck");
  assert.deepEqual(started, ["directml"]);
  assert.equal(ui.state.setupNote, "Faster upscaling (DirectML) finished, but it still shows as missing. Restart the app, then check again.");
  assert.equal(ui.state.setupRunning, false);
});

test("setup that cannot start, cannot check, or has only blocked steps stops and says so", async () => {
  const blocked = setupRun({ steps: [{ action: "models", title: "AI models", blocked: "Install DirectML first." }] });
  assert.equal(await blocked.ui.runSetupSteps(), "blocked");
  assert.deepEqual(blocked.started, []);
  assert.equal(blocked.ui.state.setupNote, "AI models can't be installed yet. Install DirectML first.");

  const refused = setupRun({ steps: [{ action: "tools" }, { action: "models" }] });
  refused.ui.setTrigger(async () => false);
  assert.equal(await refused.ui.runSetupSteps(), "not-started");

  const broken = setupRun({ steps: [{ action: "tools" }] });
  broken.ui.setLoadSetup(async () => { broken.ui.state.setupError = "HTTP 500"; });
  assert.equal(await broken.ui.runSetupSteps(), "check-failed");
  assert.equal(broken.ui.state.setupNote, "Couldn't check this PC, so setup stopped.");
});

test("setup does not start while a job or another setup run is going", async () => {
  const { ui, started } = setupRun({ steps: [{ action: "tools" }] });
  ui.state.jobRunning = true;
  assert.equal(await ui.runSetupSteps(), "busy");
  ui.state.jobRunning = false;
  ui.state.setupRunning = true;
  assert.equal(await ui.runSetupSteps(), "busy");
  assert.deepEqual(started, []);
});

test("3D attachments show the same size, format and status pills as tank textures, and Unsaved follows the detail", () => {
  const { ui, page } = load({ config: { game_dir: "C:/WoT", attachment_ids: [5, 6], defaults: { attachment_scale: 2 }, tanks: [], shadows: {} } });
  ui.state.garage = { vehicles: { X1: { attachments: [{ id: 5, name: "Lamp", textures: [
    { entry: "a/lamp_AM_hd.dds", width: 512, height: 512, format: "DXT5" },
    { entry: "a/lamp_ANM_hd.dds", width: 2048, height: 2048, format: "DXT5" }] }] } } };
  ui.state.status = { attachments: { built: true, installed: true, items: [{ id: 5, name: "Cus_5_Lamp" }, { id: 6, name: "Cus_6_Unequipped",
    textures: [{ entry: "b/crate_AM.dds", width: 256, height: 128, format: "DXT1" }] }] } };
  ui.renderAttachmentPackage();
  const items = page.get("attachmentPackageItems").innerHTML;
  assert.match(items, /2 textures/);
  assert.match(items, /2048×2048 → 4096×4096/);  // the largest texture
  assert.match(items, /AM · DXT5, ANM · DXT5/);
  assert.match(items, /pill-green">Built/);
  assert.equal(page.get("attachmentPackageBadge").textContent, "In game");
  assert.equal(page.get("attachmentHeaderMeta").textContent, "2 selected · 2×");
  assert.match(items, /256×128 → 512×256/);  // not on any garage tank: sizes come from the status items

  ui.state.draft.defaults = { ...ui.state.draft.defaults, attachment_scale: 4 };
  ui.renderAttachmentPackage();
  const after = page.get("attachmentPackageItems").innerHTML;
  assert.match(after, /2048×2048 → 4096×4096 \(2× cap\)/);  // 4x would pass 4096 px
  assert.match(after, /<span class="pill">Unsaved/);
  assert.equal(page.get("attachmentPackageBadge").textContent, "Unsaved");
  assert.equal(page.get("attachmentHeaderMeta").textContent, "2 selected · 4×");
});
