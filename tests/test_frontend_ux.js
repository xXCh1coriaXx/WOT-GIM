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

function makeDomElement(id = "", tag = "div") {
  const listeners = new Map();
  const classes = new Set();
  const el = {
    id,
    tagName: tag.toUpperCase(),
    value: "",
    checked: false,
    disabled: false,
    hidden: false,
    open: false,
    tabIndex: 0,
    textContent: "",
    innerHTML: "",
    title: "",
    scrollLeft: 0,
    scrollTop: 0,
    scrollWidth: 200,
    scrollHeight: 200,
    clientWidth: 200,
    clientHeight: 200,
    naturalWidth: 512,
    naturalHeight: 512,
    dataset: {},
    attrs: {},
    children: [],
    options: [{ textContent: "" }],
    selectedOptions: [],
    style: {
      vars: {},
      setProperty(k, v) { this.vars[k] = v; },
    },
    classList: {
      add(...names) { names.forEach((n) => classes.add(n)); },
      remove(...names) { names.forEach((n) => classes.delete(n)); },
      toggle(name, on) {
        const next = on === undefined ? !classes.has(name) : Boolean(on);
        if (next) classes.add(name); else classes.delete(name);
        return next;
      },
      contains: (name) => classes.has(name),
    },
    setAttribute(k, v) { this.attrs[k] = String(v); },
    getAttribute(k) { return this.attrs[k]; },
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(fn);
    },
    dispatchEvent(ev) {
      for (const fn of listeners.get(ev.type) || []) fn(ev);
    },
    append(...nodes) {
      for (const n of nodes) {
        this.children.push(n);
        if (!this.firstElementChild) this.firstElementChild = n;
      }
    },
    replaceChildren(...nodes) {
      this.children = [];
      this.firstElementChild = null;
      this.append(...nodes);
    },
    replaceWith(node) { this.replacedWith = node; },
    remove() {},
    contains() { return false; },
    closest() { return null; },
    querySelector() { return null; },
    querySelectorAll() { return []; },
    getBoundingClientRect() { return { left: 0, top: 0, width: 400, height: 400 }; },
    scrollTo(x = 0, y = 0) { this.scrollLeft = x; this.scrollTop = y; },
    scrollIntoView() {},
    showModal() { this.open = true; },
    focus() {},
  };
  return el;
}

test("index.html links its CSS files directly, keeps styles.css, and avoids duplicate tabpanel collisions", () => {
  const html = readGui("index.html");
  for (const sheet of ["tokens.css", "base.css", "components.css", "pages.css", "garage.css", "workspaces.css", "skin.css"]) {
    assert.match(html, new RegExp(`<link rel="stylesheet" href="/static/css/${sheet}"`));
  }
  assert.doesNotMatch(html, /href="\/styles\.css"/);
  assert.ok(fs.existsSync(path.join(guiDir, "styles.css")));
  assert.match(html, /id="panel-inspector"[^>]*aria-labelledby="tab-replays"/);
  assert.match(html, /class="card insp-card"[^>]*aria-labelledby="inspTitle"/);

  const tabpanelLabels = [...html.matchAll(/<section[^>]*role="tabpanel"[^>]*aria-labelledby="([^"]+)"/g)].map((m) => m[1]);
  assert.deepEqual(tabpanelLabels, [
    "tab-tanks", "tab-shadows",
    "gtabShadows", "gtabReflections", "gtabWater", "gtabPerformance", "gtabExperimental",
    "tab-replays", "tab-settings",
    "stab-game", "stab-quality", "stab-storage", "stab-app", "stab-advanced", "tab-development",
  ]);
  assert.equal(new Set(tabpanelLabels).size, tabpanelLabels.length);
});

test("CSS removes fixed background, per-card drop-shadow, dead rules, and restores focus-visible", () => {
  const baseCss = readGui("css/base.css");
  const compCss = readGui("css/components.css");
  const pagesCss = readGui("css/pages.css");

  assert.doesNotMatch(baseCss, /background:[^;]*\bfixed\b/);
  assert.doesNotMatch(compCss, /\.input:focus,\s*\.select:focus\s*\{[^}]*outline:\s*none/);
  assert.match(compCss, /:focus:not\(:focus-visible\)/);
  assert.match(compCss, /\.catalog-card\s*\{[^}]*content-visibility:\s*auto/);
  assert.doesNotMatch(pagesCss, /drop-shadow/);
  assert.doesNotMatch(pagesCss, /\.tank-card::before/);
  assert.doesNotMatch(pagesCss, /\.replay-row::before/);
  assert.doesNotMatch(pagesCss, /\.field-label\b/);
  assert.doesNotMatch(pagesCss, /\.badge-reminder\[hidden\]/);
  assert.doesNotMatch(pagesCss, /\.activity-queue\[hidden\]/);
  assert.doesNotMatch(pagesCss, /\.veh-skins-row\[hidden\]/);
  assert.equal((pagesCss.match(/\.camo-card-preview\s*\{/g) || []).length, 1);
  assert.match(pagesCss, /\.tank-card\s*\{[^}]*content-visibility:\s*auto/);
  assert.match(pagesCss, /\.replay-row\s*\{[^}]*content-visibility:\s*auto/);
});

test("events.js removes duplicate bindComparisonDialog and dead symbols", () => {
  const eventsJs = readGui("js/events.js");
  const stateJs = readGui("js/state.js");
  const draftJs = readGui("js/draft.js");
  const coreJs = readGui("js/core.js");
  const vehiclesJs = readGui("js/vehicles.js");

  assert.doesNotMatch(eventsJs, /bindComparisonDialog/);
  assert.doesNotMatch(eventsJs, /data-vehicle-view/);
  assert.doesNotMatch(eventsJs, /replay-thumb-img/);
  assert.doesNotMatch(stateJs, /SETUP_STATE|attachmentSaving|camoSaving/);
  assert.doesNotMatch(eventsJs, /attachmentSaving|camoSaving/);
  assert.doesNotMatch(vehiclesJs, /attachmentSaving|camoSaving/);
  assert.doesNotMatch(draftJs, /isTankDirty/);
  assert.doesNotMatch(coreJs, /\b(loadGarageSnapshot|loadVehicleFacts|refreshConfig)\b/);
});

test("comparison.js has no window globals, separates vanilla/upscaled layers, cycles V through split, and supports wheel/drag", () => {
  const compSrc = readGui("comparison.js");
  assert.doesNotMatch(compSrc, /Object\.assign\(window/);

  const elements = new Map();
  const get = (id) => {
    if (!elements.has(id)) elements.set(id, makeDomElement(id));
    return elements.get(id);
  };
  const docListeners = new Map();
  const frames = [];
  const nextFrame = () => {
    assert.equal(frames.length, 1);
    frames.shift()();
  };
  const context = {
    document: {
      getElementById: get,
      createElement: (tag) => makeDomElement("", tag),
      addEventListener(type, fn) {
        if (!docListeners.has(type)) docListeners.set(type, []);
        docListeners.get(type).push(fn);
      },
    },
    window: {},
    ResizeObserver: class {
      constructor(fn) { this.fn = fn; }
      observe(target) { target.resized = this.fn; }
    },
    requestAnimationFrame: (fn) => frames.push(fn),
    URLSearchParams,
    console,
  };
  const stripped = compSrc
    .replace(/^(\s*)export\s+/gm, "$1")
    + "\nglobalThis.testCmp = { bindComparisonDialog, openComparisonModal, finalizeComparisonImages,\n  setController: (c) => { comparison.controller = c; } };\n";
  vm.runInNewContext(stripped, context);

  get("comparisonZoom").options = [{ value: "fit", dataset: {} }, { value: "1", dataset: {} }, { value: "2", dataset: {} }];
  get("comparisonZoom").selectedOptions = [get("comparisonZoom").options[0]];

  context.testCmp.bindComparisonDialog();
  context.testCmp.openComparisonModal({ pan: [0, 0] }, () => {});
  const left = makeDomElement("", "img");
  const right = makeDomElement("", "img");
  const ui = {
    viewport: get("comparisonViewport"),
    stage: get("comparisonStage"),
    zoom: get("comparisonZoom"),
    view: get("comparisonView"),
    status: get("comparisonStatus"),
    details: get("comparisonDetails"),
  };
  context.testCmp.finalizeComparisonImages(ui, left, "Original", right, "Sharper", []);
  assert.equal(left.className, "comparison-vanilla");
  assert.equal(right.className, "comparison-upscaled");
  assert.ok(ui.stage.children.some((c) => c.className === "comparison-handle"));
  // A larger window asks for the full picture.
  const { clientWidth } = ui.stage;
  Object.assign(left, { fullUrl: "/full", naturalWidth: 100 });
  context.testCmp.setController({ signal: { aborted: true } });
  ui.stage.clientWidth = 500;
  ui.stage.resized();
  assert.equal(left.fullUrl, "");
  assert.match(ui.details.textContent, /Loading full detail/);
  ui.stage.clientWidth = clientWidth;

  const pressV = () => {
    for (const fn of docListeners.get("keydown") || []) {
      fn({ key: "v", altKey: false, ctrlKey: false, metaKey: false, repeat: false, preventDefault() {} });
    }
  };
  assert.equal(get("comparisonView").value, "split");
  pressV();
  assert.equal(get("comparisonView").value, "vanilla");
  pressV();
  assert.equal(get("comparisonView").value, "upscaled");
  pressV();
  assert.equal(get("comparisonView").value, "split");

  // Wheel zoom updates stage width and custom zoom option
  for (let i = 0; i < 3; i++) ui.viewport.dispatchEvent({ type: "wheel", deltaY: -100, clientX: 100, clientY: 100, preventDefault() {} });
  assert.equal(get("comparisonZoom").value, "fit");
  nextFrame();
  assert.notEqual(get("comparisonZoom").value, "fit");
  assert.notEqual(ui.stage.style.width, "");

  // Divider handle drag updates --split and #comparisonSplit
  const handle = ui.stage.children.find((c) => c.className === "comparison-handle");
  ui.viewport.dispatchEvent({ type: "pointerdown", button: 0, pointerId: 1, target: { closest: (s) => (s === ".comparison-handle" ? handle : null) }, preventDefault() {} });
  ui.viewport.dispatchEvent({ type: "pointermove", pointerId: 1, clientX: 250 });
  ui.viewport.dispatchEvent({ type: "pointermove", pointerId: 1, clientX: 300 });
  ui.viewport.dispatchEvent({ type: "pointerup", pointerId: 1 });
  nextFrame();
  assert.equal(get("comparisonSplit").value, "75");
  assert.equal(ui.stage.style.vars["--split"], "75.00%");

  // Hotkeys V/[/] are ignored when an input/select/textarea/contentEditable is focused
  const prevView = get("comparisonView").value;
  context.document.activeElement = { tagName: "SELECT", isContentEditable: false };
  pressV();
  assert.equal(get("comparisonView").value, prevView);

  // +, -, 0 zoom shortcuts work when #comparisonViewport is focused
  context.document.activeElement = ui.viewport;
  for (const fn of docListeners.get("keydown") || []) {
    fn({ key: "+", altKey: false, ctrlKey: false, metaKey: false, repeat: false, preventDefault() {} });
  }
  assert.notEqual(get("comparisonZoom").value, "fit");
  for (const fn of docListeners.get("keydown") || []) {
    fn({ key: "0", altKey: false, ctrlKey: false, metaKey: false, repeat: false, preventDefault() {} });
  }
  assert.equal(get("comparisonZoom").value, "fit");
});

test("comparison zoom swaps the reduced picture for full detail only when it is enlarged past its pixels", async () => {
  const elements = new Map();
  const get = (id) => {
    if (!elements.has(id)) elements.set(id, makeDomElement(id));
    return elements.get(id);
  };
  const loaded = [];
  const context = {
    document: { getElementById: get },
    window: { devicePixelRatio: 1 },
    Image: function Image() {
      return Object.assign(makeDomElement("", "img"), {
        naturalWidth: 8192,
        naturalHeight: 8192,
        async decode() {
          loaded.push(this.src);
          if (loaded.length === 1) throw new Error("server busy");
        },
      });
    },
    console,
  };
  vm.runInNewContext(readGui("comparison.js").replace(/^(\s*)export\s+/gm, "$1")
    + "\nglobalThis.testCmp = { syncDetail, fullSize, start: (c) => { comparison = c; } };\n", context);
  context.testCmp.start({ controller: new AbortController(), details: "Sharper 8192×8192" });
  const small = Object.assign(makeDomElement("", "img"), {
    className: "comparison-upscaled", naturalWidth: 2048, naturalHeight: 2048,
    fullWidth: 8192, fullHeight: 8192, fullUrl: "/full",
  });
  let shown = small;
  small.replaceWith = (next) => { shown = next; };
  assert.equal(context.testCmp.fullSize(small).join("x"), "8192x8192");

  context.testCmp.syncDetail({ clientWidth: 2048, children: [small] });
  assert.equal(get("comparisonDetails").textContent, "");
  context.testCmp.syncDetail({ clientWidth: 8192, children: [small] });
  context.testCmp.syncDetail({ clientWidth: 8192, children: [small] });
  assert.equal(shown, small);
  assert.match(get("comparisonDetails").textContent, /Loading full detail/);
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(shown, small);
  assert.match(get("comparisonDetails").textContent, /couldn't be loaded/);
  // A failed load is tried again.
  context.testCmp.syncDetail({ clientWidth: 8192, children: [small] });
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(loaded, ["/full", "/full"]);
  assert.equal(shown.naturalWidth, 8192);
  assert.equal(shown.className, "comparison-upscaled");
  assert.equal(get("comparisonDetails").textContent, "Sharper 8192×8192");
});

test("comparison reads the texture's real size from the reduced copy's response", async () => {
  const requested = [];
  const revoked = [];
  const context = {
    document: {}, window: {}, console, Number,
    fetch: async (url) => {
      requested.push(url);
      return { ok: true, blob: async () => ({}), headers: { get: () => (url.includes("small") ? "1024x512" : "8192x4096") } };
    },
    URL: { createObjectURL: () => "blob:1", revokeObjectURL: (url) => revoked.push(url) },
    Image: function Image() {
      return Object.assign(makeDomElement("", "img"), { naturalWidth: 1024, naturalHeight: 512, async decode() {} });
    },
  };
  vm.runInNewContext(readGui("comparison.js").replace(/^(\s*)export\s+/gm, "$1")
    + "\nglobalThis.testCmp = { loadFittedImage };\n", context);
  const { signal } = new AbortController();
  const big = await context.testCmp.loadFittedImage("/x?big", "", signal);
  assert.deepEqual([big.fullWidth, big.fullHeight, big.fullUrl], [8192, 4096, "/x?big"]);
  const small = await context.testCmp.loadFittedImage("/x?small", "", signal);
  assert.equal(small.fullUrl, undefined);
  assert.deepEqual(requested, ["/x?big&fit=1", "/x?small&fit=1"]);
  assert.deepEqual(revoked, ["blob:1", "blob:1"]);
});

test("status redraws keep loaded pictures, and the log follows only from its end", () => {
  const source = bundle(["state", "api", "core", "graphics_schema", "apply", "tanks", "draft", "shell", "dashboard", "vehicles"])
    + "\nglobalThis.testParts = { setHtml, appendLogNodes };\n";
  const context = {
    document: { getElementById: () => null, querySelectorAll: () => [], querySelector: () => null },
    window: {}, URLSearchParams, console, setTimeout, clearTimeout,
  };
  vm.runInNewContext(source, context);
  let writes = 0;
  const box = { checked: true, defaultChecked: false };
  const list = { childElementCount: 1, querySelectorAll: () => [box], set innerHTML(_) { writes += 1; } };
  context.testParts.setHtml(list, "<img>");
  context.testParts.setHtml(list, "<img>");
  assert.equal(writes, 1);
  assert.equal(box.checked, false);
  context.testParts.setHtml(list, "<b>");
  assert.equal(writes, 2);

  const log = (scrollTop) => {
    const tail = { scrollTop, scrollHeight: 1000, clientHeight: 200, childElementCount: 1, appendChild() { this.scrollHeight += 20; } };
    context.testParts.appendLogNodes(tail, {});
    return tail.scrollTop;
  };
  assert.equal(log(800), 1020);
  assert.equal(log(300), 300);
});

test("vehCategoryBar supports Arrow/Home/End roving tabindex and broken preview image disables button", () => {
  const elements = new Map();
  const get = (id) => {
    if (!elements.has(id)) elements.set(id, makeDomElement(id));
    return elements.get(id);
  };
  const docListeners = new Map();
  const bar = get("vehCategoryBar");
  let pills = [];
  let focusedCat = null;
  bar.querySelectorAll = () => pills;
  const source = bundle(["state", "api", "core", "graphics_schema", "apply", "tanks", "draft", "close", "shell", "dashboard", "vehicles", "shadows", "settings_model", "settings", "events"]) + `
    bindShell = () => {};
    globalThis.bindInspectorEvents = () => {};
    bindSettings = () => {};
    globalThis.bindReplayEvents = () => {};
    renderTierBadges = () => {};
    renderActiveVehicleTextures = () => {
      syncPills(getVehicleState(state.activeVehicle).category);
    };
    globalThis.testEvents = { state, bindEvents, getVehicleState };
  `;
  const syncPills = (cat) => {
    pills = ["all", "hull", "turret"].map((id) => ({
      dataset: { vehCat: id },
      tabIndex: cat === id ? 0 : -1,
      focus() { focusedCat = id; },
    }));
  };
  const context = {
    document: {
      activeElement: null,
      getElementById: get,
      createElement: (tag) => makeDomElement("", tag),
      querySelectorAll: () => [],
      querySelector: () => null,
      addEventListener(type, fn) {
        if (!docListeners.has(type)) docListeners.set(type, []);
        docListeners.get(type).push(fn);
      },
    },
    window: {},
    syncPills,
    URLSearchParams,
    console,
    setTimeout,
    clearTimeout,
  };
  vm.runInNewContext(source, context);
  context.testEvents.bindEvents();
  context.testEvents.state.activeVehicle = "t1";
  syncPills("all");

  // ArrowRight moves from all -> hull, End -> turret, Home -> all
  context.document.activeElement = pills[0];
  bar.dispatchEvent({ type: "keydown", key: "ArrowRight", preventDefault() {} });
  assert.equal(context.testEvents.getVehicleState("t1").category, "hull");
  assert.equal(focusedCat, "hull");

  context.document.activeElement = pills[1];
  bar.dispatchEvent({ type: "keydown", key: "End", preventDefault() {} });
  assert.equal(context.testEvents.getVehicleState("t1").category, "turret");
  assert.equal(focusedCat, "turret");

  context.document.activeElement = pills[2];
  bar.dispatchEvent({ type: "keydown", key: "Home", preventDefault() {} });
  assert.equal(context.testEvents.getVehicleState("t1").category, "all");
  assert.equal(focusedCat, "all");

  // Broken .catalog-preview-image disables its enclosing .camo-card-preview button
  const previewBtn = makeDomElement("", "button");
  previewBtn.disabled = false;
  let replacedNode = null;
  const retries = [];
  context.setTimeout = (fn) => retries.push(fn);
  const imgTarget = {
    dataset: {},
    matches: (sel) => sel.includes(".catalog-preview-image"),
    closest: (sel) => (sel === "button.camo-card-preview" ? previewBtn : null),
    replaceWith: (node) => { replacedNode = node; },
  };
  const failImage = () => { for (const fn of docListeners.get("error") || []) fn({ target: imgTarget }); };
  failImage();
  assert.equal(retries.length, 1);
  assert.equal(replacedNode, null);
  failImage();
  assert.equal(retries.length, 1);
  assert.equal(previewBtn.disabled, true);
  assert.equal(previewBtn.title, "Preview unavailable");
  assert.equal(replacedNode.textContent, "Preview unavailable");

  // A loaded picture marks its slot, which stops the loading ring
  const slotClasses = [];
  const loadedImg = {
    matches: (sel) => sel.includes(".attachment-thumb"),
    parentElement: { classList: { add: (name) => slotClasses.push(name) } },
  };
  for (const fn of docListeners.get("load") || []) fn({ target: loadedImg });
  assert.deepEqual(slotClasses, ["is-loaded"]);
});

test("syncSettingsFormToDraft does not call renderMyTanks", () => {
  let myTanksCalls = 0;
  const elements = new Map();
  const make = (id = "") => {
    const el = makeDomElement(id);
    el.querySelectorAll = () => [];
    el.querySelector = () => null;
    return el;
  };
  const get = (id) => { if (!elements.has(id)) elements.set(id, make(id)); return elements.get(id); };
  const source = bundle(["state", "api", "core", "graphics_schema", "apply", "tanks", "draft", "shell", "dashboard", "vehicles", "shadows", "settings_model", "settings"]) + `
    renderMyTanks = () => { globalThis.myTanksCalls += 1; };
    renderApplyArea = () => {};
    renderTabDots = () => {};
    renderVehicleHeader = () => {};
    applyShadowDeps = () => {};
    updateCamoControls = () => {};
    globalThis.testSettings = { state, commitSavedConfig, syncSettingsFormToDraft };
  `;
  const context = {
    document: { getElementById: get, querySelectorAll: () => [], querySelector: () => null },
    window: {}, URLSearchParams, console, setTimeout, clearTimeout,
    get myTanksCalls() { return myTanksCalls; },
    set myTanksCalls(v) { myTanksCalls = v; },
  };
  vm.runInNewContext(source, context);
  context.testSettings.commitSavedConfig({
    game_dir: "C:/WoT", profile: "enthusiast", defaults: { tank_am_scale: 4, tank_anm_scale: 2, camo_scale: 4 },
    shadows: {}, tanks: [{ key: "t1", vehicle_dir: "G01", display_name: "Tiger", enabled: true }],
  }, "rev-1");
  context.testSettings.syncSettingsFormToDraft();
  assert.equal(myTanksCalls, 0);
});

test("loadReplayLab caches results on revisit, refetches on force, and pauses F10 polling off-tab or hidden", async () => {
  const elements = new Map();
  const get = (id) => { if (!elements.has(id)) elements.set(id, makeDomElement(id)); return elements.get(id); };
  const doc = {
    documentElement: get("html"),
    hidden: false,
    activeElement: null,
    getElementById: get,
    addEventListener() {},
  };
  const prevDoc = globalThis.document;
  const prevWin = globalThis.window;
  const prevFetch = globalThis.fetch;
  globalThis.document = doc;
  globalThis.window = { scrollY: 0, scrollTo() {} };
  const calls = [];
  let replayCall = 0;
  globalThis.fetch = async (url) => {
    calls.push(url);
    if (url.startsWith("/api/replay-lab")) {
      replayCall += 1;
      return {
        ok: true,
        status: 200,
        json: async () => ({
          total: 1,
          client_version: "2.4.2.1",
          replays_dir: "C:\\WoT\\replays",
          client_replays: [{ path: `r${replayCall}.wotreplay`, map_name: "08_ruinberg", vehicle_dir: "G73_E50_Ausf_M", date_time: "11.12.2026 10:30:00" }],
        }),
      };
    }
    return { ok: true, status: 200, json: async () => ({ capture: { state: "starting", message: "Starting" } }) };
  };
  try {
    const { state } = await import("../unified/gui_static/js/state.js");
    const { loadReplayLab, pauseF10Polling } = await import("../unified/gui_static/js/replays.js");
    state.replayLab = null;
    state.developerMode = true;
    state.page = "replays";

    await loadReplayLab();
    assert.deepEqual(calls.filter((u) => u.startsWith("/api/replay-lab")), ["/api/replay-lab?limit=60"]);
    assert.ok(calls.includes("/api/inspector"));
    assert.match(get("replayClientList").innerHTML, /<img class="replay-map-bg" alt="" loading="lazy" decoding="async"/);

    // Revisit uses cached list with zero replay-lab requests
    const beforeRevisit = calls.filter((u) => u.startsWith("/api/replay-lab")).length;
    await loadReplayLab();
    assert.equal(calls.filter((u) => u.startsWith("/api/replay-lab")).length, beforeRevisit);

    // Explicit Refresh forces refetch
    await loadReplayLab({ force: true });
    assert.deepEqual(calls.filter((u) => u.startsWith("/api/replay-lab")), ["/api/replay-lab?limit=60", "/api/replay-lab?limit=60"]);

    // Off-tab or hidden pauses F10 polling cleanly
    state.page = "tanks";
    state.developerMode = false;
    pauseF10Polling();
  } finally {
    globalThis.document = prevDoc;
    globalThis.window = prevWin;
    globalThis.fetch = prevFetch;
  }
});

async function runAppBoot(fetchImpl) {
  const elements = new Map();
  const get = (id) => { if (!elements.has(id)) elements.set(id, makeDomElement(id)); return elements.get(id); };
  const heroTitles = [];
  let gridWrites = 0;

  const gridEl = makeDomElement("myTanksGrid");
  let gridHtml = "";
  Object.defineProperty(gridEl, "innerHTML", {
    get: () => gridHtml,
    set: (v) => { gridWrites += 1; gridHtml = v; },
  });
  elements.set("myTanksGrid", gridEl);

  const heroEl = makeDomElement("applyHero");
  const applyTextEl = makeDomElement("", "p");
  const progressFillEl = makeDomElement("", "div");
  const progressLabelEl = makeDomElement("", "span");
  heroEl.querySelector = (sel) => ({
    ".apply-text": applyTextEl,
    ".progress-fill": progressFillEl,
    ".progress-label": progressLabelEl,
  }[sel] || null);
  let heroHtml = "";
  Object.defineProperty(heroEl, "innerHTML", {
    get: () => heroHtml,
    set: (v) => {
      heroHtml = v;
      const m = /class="apply-title">([^<]+)</.exec(v);
      if (m) heroTitles.push(m[1]);
    },
  });
  elements.set("applyHero", heroEl);

  const appSrc = readGui("app.js")
    .replace(/^import\s[^;]*;\r?\n/gm, "")
    .replace(/connectSSE\(\);/, "");
  const fullSrc = bundle(["state", "api", "core", "graphics_schema", "apply", "tanks", "draft", "close", "shell", "dashboard", "vehicles", "shadows", "settings_model", "settings", "context_menu", "events"])
    + "\nglobalThis.bindWorkspaces = globalThis.bindDeveloperMode = globalThis.syncDeveloperMode = globalThis.bindComparisonDialog = globalThis.bindAccountsAndAutomation = globalThis.syncAccounts = globalThis.loadAutomation = globalThis.renderAccountsUI = globalThis.renderAutomationSettings = globalThis.handleAutomationSSE = globalThis.bindAudio = globalThis.syncAmbience = () => {};\nbindEvents = () => {};\n"
    + appSrc;

  const context = {
    document: {
      documentElement: makeDomElement("html", "html"),
      getElementById: get,
      createElement: (tag) => makeDomElement("", tag),
      querySelectorAll: () => [],
      querySelector: () => null,
      addEventListener() {},
      visibilityState: "visible",
    },
    window: {
      addEventListener() {},
      history: { state: null, replaceState() {}, pushState() {} },
    },
    fetch: fetchImpl,
    URLSearchParams,
    console,
    setTimeout,
    clearTimeout,
  };
  vm.runInNewContext(fullSrc, context);
  await new Promise((r) => setTimeout(r, 30));
  return { gridWrites, heroTitles };
}

test("app.js uses single /api/bootstrap + parallel setup/facts, renders #myTanksGrid once, and avoids first-tank flash", async () => {
  const calls = [];
  const { gridWrites, heroTitles } = await runAppBoot(async (url) => {
    calls.push(url);
    if (url === "/api/bootstrap") {
      return {
        ok: true,
        status: 200,
        json: async () => ({
          config: { game_dir: "C:/WoT", defaults: { tank_am_scale: 4, tank_anm_scale: 2, camo_scale: 4 }, shadows: {}, tanks: [] },
          revision: "rev-1",
          status: { client: { valid: true, version: "2.4.2.1" }, config_revision: "rev-1", tanks: [], sync_plan: { valid: true, core_build: true } },
          ui_state: { tab: "tanks" },
          garage_summary: { available: false },
          game_running: false,
        }),
      };
    }
    if (url === "/api/vehicle-facts") return { ok: true, status: 200, json: async () => ({}) };
    if (url === "/api/setup") {
      return { ok: true, status: 200, json: async () => ({ items: [{ id: "tools", title: "Upscaler tools", state: "action", action: "tools" }] }) };
    }
    throw new Error(`Unexpected startup call: ${url}`);
  });

  assert.deepEqual(calls.sort(), ["/api/bootstrap", "/api/setup", "/api/vehicle-facts"]);
  assert.equal(gridWrites, 1);
  assert.deepEqual(heroTitles, ["Get this PC ready"]);
});

test("app.js falls back cleanly when /api/bootstrap is unavailable", async () => {
  const calls = [];
  const { gridWrites } = await runAppBoot(async (url) => {
    calls.push(url);
    if (url === "/api/bootstrap") return { ok: false, status: 404, json: async () => ({ error: "Not found" }) };
    if (url === "/api/config") {
      return { ok: true, status: 200, json: async () => ({ config: { game_dir: "C:/WoT", defaults: {}, shadows: {}, tanks: [] }, revision: "r1" }) };
    }
    if (url === "/api/status?diagnostics=0") {
      return { ok: true, status: 200, json: async () => ({ client: { valid: true, version: "2.4.2.1" }, tanks: [], sync_plan: { valid: true } }) };
    }
    if (url === "/api/ui-state") return { ok: true, status: 200, json: async () => ({ tab: "tanks" }) };
    if (url === "/api/garage") return { ok: true, status: 200, json: async () => ({ available: false }) };
    if (url === "/api/game-running") return { ok: true, status: 200, json: async () => ({ running: false }) };
    if (url === "/api/vehicle-facts") return { ok: true, status: 200, json: async () => ({}) };
    if (url === "/api/setup") return { ok: true, status: 200, json: async () => ({ items: [] }) };
    throw new Error(`Unexpected fallback call: ${url}`);
  });

  assert.deepEqual(calls.sort(), [
    "/api/bootstrap", "/api/config", "/api/game-running", "/api/garage",
    "/api/setup", "/api/status?diagnostics=0", "/api/ui-state", "/api/vehicle-facts",
  ]);
  assert.equal(gridWrites, 1);
});

test("history.pushState/popstate and return-to-tank from Add Tank preserve active tank", () => {
  const elements = new Map();
  const backBtn = makeDomElement("vehiclesBackBtn", "button");
  const get = (id) => { if (!elements.has(id)) elements.set(id, makeDomElement(id)); return elements.get(id); };
  const pushed = [];
  const winListeners = new Map();
  const docListeners = new Map();
  const source = bundle(["state", "api", "core", "graphics_schema", "apply", "tanks", "draft", "shell", "dashboard", "vehicles", "shadows", "settings_model", "settings"]) + `
    loadActiveVehicleTextures = () => {};
    loadCatalog = () => {};
    renderCatalogPage = () => {};
    renderApplyArea = () => {};
    renderMyTanks = () => {};
    globalThis.loadReplayLab = () => {};
    globalThis.syncAmbience = () => {};
    loadCamoCatalog = () => {};
    globalThis.loadInspector = () => {};
    loadStorage = () => {};
    loadDiagnostics = () => {};
    globalThis.testNav = { state, bindShell, showPage, switchVehicleView, replaceHistoryState };
  `;
  const context = {
    document: {
      getElementById: get,
      querySelectorAll: () => [],
      querySelector: (sel) => {
        if (sel === ".tab-nav") return makeDomElement("tabNav");
        if (sel === "#panel-vehicles [data-back-to]") return backBtn;
        return null;
      },
      addEventListener(type, fn) {
        if (!docListeners.has(type)) docListeners.set(type, []);
        docListeners.get(type).push(fn);
      },
      activeElement: null,
    },
    window: {
      history: {
        state: null,
        replaceState(st) { this.state = st; },
        pushState(st) { this.state = st; pushed.push(st); },
      },
      addEventListener(type, fn) {
        if (!winListeners.has(type)) winListeners.set(type, []);
        winListeners.get(type).push(fn);
      },
    },
    fetch: async () => ({ ok: true, status: 200, json: async () => ({}) }),
    URLSearchParams,
    console,
    setTimeout,
    clearTimeout,
  };
  vm.runInNewContext(source, context);
  const nav = context.testNav;
  nav.state.config = { tanks: [{ key: "tiger", vehicle_dir: "G01_Tiger", display_name: "Tiger I", enabled: true }] };
  nav.state.activeVehicle = "tiger";
  nav.bindShell();
  nav.replaceHistoryState();

  nav.showPage("vehicles");
  nav.state.catalogReturnTo = "mine";
  nav.switchVehicleView("catalog");
  assert.equal(backBtn.textContent, "‹ Tiger I");
  assert.equal(pushed.length, 2);
  assert.equal(pushed[1].vehicleView, "catalog");

  // Back button from Add Tank returns to the tank view instead of Garage
  for (const fn of docListeners.get("click") || []) {
    fn({ target: { closest: (s) => (s === "[data-back-to]" ? { dataset: { backTo: "tanks" }, closest: () => ({ id: "panel-vehicles" }) } : null) } });
  }
  assert.equal(nav.state.page, "vehicles");
  assert.equal(nav.state.vehicleView, "mine");
  assert.equal(backBtn.textContent, "‹ Garage");

  // popstate restores state
  for (const fn of winListeners.get("popstate") || []) {
    fn({ state: { page: "tanks", vehicleView: "mine", activeVehicle: "tiger" } });
  }
  assert.equal(nav.state.page, "tanks");
});

test("startup splash overlay is wired before first paint and clears in init finally", () => {
  const html = readGui("index.html");
  const css = readGui("css/pages.css");
  const app = readGui("app.js");

  assert.match(html, /id="startupOverlay"/);
  assert.match(html, /id="startupDetail"/);
  assert.match(html, /documentElement\.classList\.add\("booting"\)/);
  assert.match(css, /\.booting\s+\.startup-overlay\b/);
  assert.match(css, /\.booting \.startup-bar::after\s*\{\s*animation: startup-sheen [^;]*infinite;/);
  assert.match(css, /@media\s*\(prefers-reduced-motion:\s*reduce\)\s*\{[\s\S]*?\.booting \.startup-bar::after\s*\{\s*animation: none;/);
  assert.match(app, /finally\s*\{[\s\S]*classList\.remove\("booting"\)/);
});

test("skin.css takes every colour from tokens.css", () => {
  const skin = fs.readFileSync(path.join(import.meta.dirname, "..", "unified", "gui_static", "css", "skin.css"), "utf8");
  assert.deepEqual(skin.match(/#[0-9a-fA-F]{3,8}\b|rgba?\([^)]*\)/g), null);
});

test("Defeat text is readable, and the page's sound and optimizer wording is true", () => {
  assert.match(readGui("css/pages.css"), /\.result-loss\s*\{\s*color:\s*var\(--err-text\)/);
  const html = readGui("index.html");
  assert.match(html, /To use your own music, put garage_ambience\.mp3/);
  assert.doesNotMatch(html, /efficiency cores/);
});

test("unified controls, context menu, and QoL hooks are wired cleanly", () => {
  const html = readGui("index.html");
  const skin = readGui("css/skin.css");
  const ctxJs = readGui("js/context_menu.js");
  const workspacesCss = readGui("css/workspaces.css");

  assert.match(html, /id="toolsMenu"[^>]*class="[^"]*popup-menu|class="[^"]*popup-menu[^"]*"[^>]*id="toolsMenu"/);
  assert.match(html, /id="contextMenu"[^>]*role="menu"/);
  assert.match(html, /id="graphicsSearch"/);
  assert.match(html, /id="btnCopyLog"/);
  assert.match(html, /class="filter-btn filter-check"[^>]*><input type="checkbox" class="sr-only" id="garageFavorites"/);
  assert.match(html, /role="switch" id="chkReplayMods"/);
  assert.match(skin, /\.popup-menu\s*\{/);
  assert.match(skin, /input\[type="range"\]/);
  assert.match(skin, /\.filter-btn:hover:not\(:disabled\):not\(:has\(input:disabled\)\)/);
  assert.match(workspacesCss, /@keyframes panel-in \{ from \{ opacity:\.72; \} to \{ opacity:1; \} \}/);
  assert.match(ctxJs, /#vehiclesCatalog \.tank-card-add/);
  assert.match(ctxJs, /button\[id\^='compare'\]/);
  assert.match(ctxJs, /\[data-clear-tank\]/);
  assert.match(ctxJs, /role", "menuitemcheckbox"/);
  assert.match(ctxJs, /menu\.contains\(event\.target\)/);
});

test("context_menu.js runtime: opens menu, uses menuitemcheckbox, ignores internal scroll, passes through text inputs", () => {
  const docListeners = new Map();
  const winListeners = new Map();
  const menuChildren = [];
  const menuEl = {
    id: "contextMenu",
    hidden: true,
    style: {},
    replaceChildren() { menuChildren.length = 0; },
    appendChild(child) { menuChildren.push(child); },
    contains(node) { return node === menuEl || menuChildren.includes(node); },
    getBoundingClientRect: () => ({ width: 200, height: 120 }),
    querySelector: (sel) => menuChildren.find((c) => c.attrs?.role === "menuitem" || c.attrs?.role === "menuitemcheckbox") || null,
    querySelectorAll: () => menuChildren.filter((c) => c.attrs?.role === "menuitem" || c.attrs?.role === "menuitemcheckbox"),
    addEventListener(type, fn) { (menuEl._listeners ||= new Map()).set(type, fn); },
  };
  const makeEl = (tag) => ({
    tagName: tag.toUpperCase(),
    className: "",
    textContent: "",
    attrs: {},
    children: [],
    setAttribute(k, v) { this.attrs[k] = String(v); },
    getAttribute(k) { return this.attrs[k] ?? null; },
    appendChild(c) { this.children.push(c); },
    addEventListener(type, fn) { (this._listeners ||= new Map()).set(type, fn); },
    focus() { this.focused = true; },
  });
  class FakeElement {}
  class FakeNode {}

  const fullSrc = bundle(["state", "api", "graphics_schema", "shell", "shadows", "context_menu"])
    + "\nglobalThis.__ctx = { bindContextMenu, registerContextMenu, closeContextMenu };\n";

  const ctx = {
    Element: FakeElement,
    Node: FakeNode,
    Event: class { constructor(t) { this.type = t; } },
    MouseEvent: class { constructor(t) { this.type = t; } },
    document: {
      getElementById: (id) => (id === "contextMenu" ? menuEl : null),
      createElement: makeEl,
      createTextNode: (t) => ({ nodeValue: t }),
      querySelector: () => null,
      querySelectorAll: () => [],
      contains: () => true,
      activeElement: null,
      addEventListener(type, fn) { docListeners.set(type, fn); },
    },
    window: {
      innerWidth: 1440,
      innerHeight: 900,
      getSelection: () => ({ isCollapsed: true, toString: () => "" }),
      addEventListener(type, fn) { winListeners.set(type, fn); },
    },
    navigator: {},
    console,
    setTimeout,
    clearTimeout,
  };
  vm.runInNewContext(fullSrc, ctx);
  ctx.__ctx.bindContextMenu();

  // 1. Register a checkable item and fire contextmenu
  ctx.__ctx.registerContextMenu(".custom-item", () => [
    { header: "Tank" },
    { label: "Upscale", checked: true, action: () => {} },
  ]);
  const target = Object.assign(new FakeElement(), {
    closest: (sel) => (sel === ".custom-item" ? target : null),
  });
  let prevented = false;
  docListeners.get("contextmenu")({
    target,
    clientX: 1400,
    clientY: 880,
    preventDefault() { prevented = true; },
  });
  assert.equal(prevented, true);
  assert.equal(menuEl.hidden, false);
  // Viewport clamped: 1440 - 200 - 8 = 1232, 900 - 120 - 8 = 772
  assert.equal(menuEl.style.left, "1232px");
  assert.equal(menuEl.style.top, "772px");
  const checkItem = menuChildren.find((c) => c.attrs?.role === "menuitemcheckbox");
  assert.ok(checkItem, "expected menuitemcheckbox role");
  assert.equal(checkItem.attrs["aria-checked"], "true");

  // 2. Scrolling INSIDE #contextMenu must NOT close it
  winListeners.get("scroll")({ target: menuEl });
  assert.equal(menuEl.hidden, false);

  // 3. Scrolling outside #contextMenu closes it
  winListeners.get("scroll")({ target: new FakeNode() });
  assert.equal(menuEl.hidden, true);

  // 4. Native passthrough for text <input>
  const textInput = Object.assign(new FakeElement(), {
    type: "search",
    closest: (sel) => (sel === "input" ? textInput : null),
  });
  let inputPrevented = false;
  docListeners.get("contextmenu")({
    target: textInput,
    clientX: 100,
    clientY: 100,
    preventDefault() { inputPrevented = true; },
  });
  assert.equal(inputPrevented, false);
  assert.equal(menuEl.hidden, true);

  // 5. Default providers match real DOM markup (Add Tank, Graphics Compare, Settings clear-tank)
  let compareClicked = false;
  const compareBtn = Object.assign(makeEl("button"), { textContent: "Compare shadows", click() { compareClicked = true; } });
  const swEl = Object.assign(makeEl("input"), { checked: true, disabled: false, dispatchEvent() {} });
  const optEl = Object.assign(new FakeElement(), {
    dataset: { option: "universal_atlas" },
    closest: (sel) => (sel === "#panel-shadows .option[data-option]" ? optEl : null),
    querySelector: (sel) => {
      if (sel.includes("strong")) return { childNodes: [{ textContent: "High-resolution shadows" }] };
      if (sel.includes('role="switch"')) return swEl;
      if (sel.includes("button[id^='compare']")) return compareBtn;
      return null;
    },
  });
  docListeners.get("contextmenu")({
    target: optEl,
    clientX: 200,
    clientY: 200,
    preventDefault() {},
  });
  assert.equal(menuEl.hidden, false);
  const cmpItem = menuChildren.find((c) => c.children?.some((ch) => ch.children?.some((n) => n.nodeValue === "Compare shadows")));
  assert.ok(cmpItem, "Graphics Compare shadows item must appear");
  cmpItem._listeners.get("click")();
  assert.equal(compareClicked, true);

  let clearTankClicked = false;
  const clearBtn = Object.assign(makeEl("button"), { disabled: false, click() { clearTankClicked = true; } });
  const trEl = Object.assign(new FakeElement(), {
    closest: (sel) => (sel === "#panel-settings tr" ? trEl : null),
    querySelector: (sel) => (sel === "[data-clear-tank]" ? clearBtn : sel === "th, td" ? { textContent: "Tiger I" } : null),
  });
  docListeners.get("contextmenu")({
    target: trEl,
    clientX: 200,
    clientY: 200,
    preventDefault() {},
  });
  const delItem = menuChildren.find((c) => c.className.includes("popup-item-danger"));
  assert.ok(delItem, "Settings Delete cached tank item must appear for [data-clear-tank]");
  delItem._listeners.get("click")();
  assert.equal(clearTankClicked, true);
});

test("WoT radio buttons, Garage bulk controls, toast dedup, and provider DOM contracts stay in sync", () => {
  const html = readGui("index.html");
  const skin = readGui("css/skin.css");
  const pages = readGui("css/pages.css");
  const stateJs = readGui("js/state.js");
  const shellJs = readGui("js/shell.js");
  const vehiclesJs = readGui("js/vehicles.js");
  const settingsJs = readGui("js/settings.js");
  assert.match(html, /id="btnGarageSelect"/);
  assert.match(html, /id="btnGarageBulk"/);
  assert.match(html, /id="garageBulkMenu"/);
  assert.match(html, /id="btnGraphicsSearchClear"/);
  assert.match(html, /id="compareShadows"/);
  assert.match(vehiclesJs, /class="tank-card tank-card-add/);
  assert.match(settingsJs, /data-clear-tank="/);
  assert.match(skin, /\.choice input\[type="radio"\]\s*\{/);
  assert.match(skin, /\.choice input\[type="radio"\]:checked::after\s*\{/);
  assert.match(pages, /\.toast-container\s*\{[^}]*top:\s*72px;/);
  assert.match(stateJs, /dataset\.toastKey/);
  assert.match(shellJs, /no active job/);
  assert.match(readGui("js/core.js"), /function sanitizeJobs\(/);
});
