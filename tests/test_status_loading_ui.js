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
  globalThis.renderApplyArea = () => {};
  globalThis.testUI = { state, renderCoreSummary, tankStatusInfo, renderGameStatus, syncGamePolling, pollGameRunning,
    renderActivityQueue, renderMyTanks, setApi: (fn) => { apiFetch = fn; } };
`;

function load() {
  const elements = new Map();
  const element = (id) => {
    if (!elements.has(id)) {
      elements.set(id, { id, textContent: "", className: "", innerHTML: "", hidden: false, disabled: false,
        classList: { contains: () => false, toggle() {} }, style: {} });
    }
    return elements.get(id);
  };
  const context = { document: { getElementById: element, querySelectorAll: () => [], querySelector: () => null }, window: {}, URLSearchParams, console,
    timers: { started: 0, cleared: 0 }, setInterval() { context.timers.started += 1; return 1; },
    clearInterval() { context.timers.cleared += 1; } };
  vm.runInNewContext(source, context);
  return { ui: context.testUI, element, context };
}

test("Dashboard shows a neutral Checking before the first status", () => {
  const { ui, element } = load();
  assert.equal(ui.state.status, null);
  ui.renderCoreSummary();
  assert.equal(element("coreStatus").textContent, "Checking…");
  assert.match(element("coreStatus").className, /pill-neutral/);
  const info = ui.tankStatusInfo({ key: "t1" });
  assert.equal(info.pillText, "Checking…");
  assert.equal(info.pillClass, "pill-neutral");
});

test("Dashboard shows real states once status has arrived", () => {
  const { ui, element } = load();
  ui.state.status = { core: { built: false }, tanks: [] };
  ui.renderCoreSummary();
  assert.equal(element("coreStatus").textContent, "Not built yet");
  assert.match(element("coreStatus").className, /pill-amber/);
  const info = ui.tankStatusInfo({ key: "t1" });
  assert.equal(info.pillText, "Not built yet");
});

test("Header shows the game version and whether the game runs, or Game not found", () => {
  const cases = [
    [{ client: { valid: true, version: "2.4.2.1", game_dir: "C:/WoT" } }, false, "World of Tanks 2.4.2.1 · closed"],
    [{ client: { valid: true, version: "2.4.2.1", game_dir: "C:/WoT" } }, true, "World of Tanks 2.4.2.1 · running"],
    [{ client: { valid: false, game_dir: "C:/nope" } }, false, "Game not found"],
  ];
  for (const [status, running, text] of cases) {
    const { ui, element } = load();
    ui.state.status = status;
    ui.state.gameRunning = running;
    ui.renderGameStatus();
    assert.equal(element("gameStatusText").textContent, text);
    assert.equal(element("gameStatus").title, status.client.game_dir);
  }
});

test("Header leaves out closed/running until the game state is known", () => {
  const { ui, element } = load();
  ui.state.status = { client: { valid: true, version: "2.4.2.1", game_dir: "C:/WoT" } };
  assert.equal(ui.state.gameRunning, null);
  ui.renderGameStatus();
  assert.equal(element("gameStatusText").textContent, "World of Tanks 2.4.2.1");
});

test("The game is polled only while changes wait; an idle app starts no timer", () => {
  const { ui, context } = load();
  ui.syncGamePolling({ pollGame: false });
  assert.equal(context.timers.started, 0);
  ui.syncGamePolling({ pollGame: true });
  ui.syncGamePolling({ pollGame: true });
  assert.equal(context.timers.started, 1);
  ui.syncGamePolling({ pollGame: false });
  assert.equal(context.timers.cleared, 1);
  ui.syncGamePolling({ pollGame: false });
  assert.equal(context.timers.cleared, 1);
});

test("Concurrent game checks share one request and recover after failure", async () => {
  const { ui, context } = load();
  let calls = 0;
  let reject;
  ui.setApi(() => {
    calls++;
    return new Promise((_, fail) => { reject = fail; });
  });
  const pending = Array.from({ length: 100 }, () => ui.pollGameRunning());
  assert.equal(calls, 1);
  reject(new Error("timeout"));
  await Promise.all(pending);
  context.document.visibilityState = "hidden";
  await ui.pollGameRunning();
  assert.equal(calls, 1);
  context.document.visibilityState = "visible";
  ui.setApi(async () => { calls++; return { running: true }; });
  await ui.pollGameRunning();
  assert.equal(calls, 2);
  assert.equal(ui.state.gameRunning, true);
});

test("An answer from /api/game-running sets the state, once", async () => {
  const { ui } = load();
  let asked = 0;
  ui.setApi(async (url) => { asked += 1; assert.equal(url, "/api/game-running"); return { running: true }; });
  ui.state.status = { client: { valid: true, version: "1", game_dir: "" } };
  await ui.pollGameRunning();
  assert.equal(ui.state.gameRunning, true);
  assert.equal(asked, 1);
});

test("The queue under the footer shows only while the log is open", () => {
  const { ui, element } = load();
  ui.state.jobs = [{ id: 1, label: "Core", status: "running", percent: 5 }, { id: 2, label: "Tiger", status: "queued", percent: 0 }];
  ui.state.jobRunning = true;
  ui.state.drawerCollapsed = true;
  ui.renderActivityQueue();
  assert.equal(element("activityQueue").hidden, true);
  assert.equal(element("activityQueue").innerHTML, "");
  ui.state.drawerCollapsed = false;
  ui.renderActivityQueue();
  assert.equal(element("activityQueue").hidden, false);
  assert.match(element("activityQueue").innerHTML, /Tiger/);
});

test("Queue rows say a short status and keep the detail in the tooltip", () => {
  const { ui, element } = load();
  ui.state.drawerCollapsed = false;
  ui.state.jobs = [{ id: 1, label: "Core", status: "done", percent: 100, detail: "Installed OK (12 files)" },
    { id: 2, label: "Tiger", status: "running", percent: 71, detail: "Sharpening hull" }, { id: 3, label: "Maus", status: "queued", percent: 0 }];
  ui.renderActivityQueue();
  const html = element("activityQueue").innerHTML;
  assert.deepEqual([...html.matchAll(/class="queue-status[^"]*"[^>]*>([^<]*)</g)].map((m) => m[1]), ["Done", "71%", "Queued"]);
  assert.match(html, /title="[^"]*Installed OK \(12 files\)/);
});

test("Repeated notices become one with a count, and stay unread while any is", async () => {
  const accounts = fs.readFileSync(path.join(guiJs, "accounts.js"), "utf8");
  const body = accounts.match(/export (function groupNotices[\s\S]*?\r?\n\})/)[1];
  const groupNotices = vm.runInNewContext(`(${body})`);
  const notice = (title, read) => ({ title, message: "m", read });
  const groups = groupNotices([notice("A", true), notice("A", false), notice("B", true), notice("A", true)]);
  assert.equal(groups.map((g) => `${g.title}${g.count}${g.read}`).join(), "A2false,B1true,A1true");
});

test("Garage limits the initial grid and searches and sorts beyond the first batch", () => {
  const { ui, element } = load();
  const tanks = Array.from({length: 100}, (_, i) => ({key: "v" + i, display_name: "Tank " + i, tier: 5}));
  ui.state.config = {tanks, shadows: {}};
  ui.state.status = {tanks: [{key: "v99", built: true, synced: true, size: 800}]};
  const cards = () => element("myTanksGrid").innerHTML;
  ui.renderMyTanks();
  assert.equal((cards().match(/data-tank-key=/g) || []).length, 60);
  assert.equal(element("garageMore").hidden, false);
  element("garageSort").value = "size";
  ui.renderMyTanks();
  assert.ok(cards().indexOf("v99") < cards().indexOf("v0"));
  element("garageSearch").value = "tank-99";
  ui.renderMyTanks();
  assert.match(cards(), /Tank 99/);
  assert.equal(element("garageMore").hidden, true);
  element("garagePending").checked = true;
  ui.renderMyTanks();
  assert.match(cards(), /No tanks match/);
});

test("Garage: tank cards are buttons sorted by tier then name, with a spoken name and the game's own names", () => {
  const { ui, element } = load();
  const tank = (key, dir, name, extra = {}) => ({ key, vehicle_dir: dir, display_name: name, nation: "german", enabled: true, ...extra });
  ui.state.config = { tanks: [tank("a", "G01_A", "Alpha", { tier: 5 }), tank("e", "G73_E50", "E50", { enabled: false }),
    tank("z", "G02_Z", "Zulu", { tier: 5 })], shadows: {}, attachment_ids: [1, 2] };
  ui.state.vehicleFacts = { g73_e50: { name: "E 50 Ausf. M", short: "E 50 M", class: "mediumTank", tier: 10 } };
  ui.state.status = { tanks: [{ key: "e", built: true, synced: true, size: 1048576 }, { key: "a" }, { key: "z" }] };
  ui.renderMyTanks();
  const html = element("myTanksGrid").innerHTML;
  const names = [...html.matchAll(/class="tank-card-name">([^<]+)</g)].map((m) => m[1]);
  assert.deepEqual(names, ["E 50 Ausf. M", "Alpha", "Zulu"]);
  assert.equal((html.match(/<button type="button" class="tank-card/g) || []).length, 3);
  assert.match(html, /aria-label="E 50 Ausf\. M, tier X, medium tank, Turned off, 1\.0 MB\. Open tank page"/);
  assert.match(html, /tank-card is-off/);
  assert.equal((html.match(/class="tank-flag"[^>]*kind=flag&amp;name=german/g) || []).length, 3);
  assert.match(html, /class="tank-tier">X</);
  assert.equal(element("garageSummary").textContent, "3 tanks · 1.0 MB");
  assert.equal(element("tileAttachmentsText").textContent, "2 sharper");
});

test("Garage: before the game's facts arrive the cards use config names", () => {
  const { ui, element } = load();
  ui.state.config = { tanks: [{ key: "a", vehicle_dir: "G01_A", display_name: "Alpha", nation: "german", tier: 8 }], shadows: {} };
  ui.renderMyTanks();
  assert.match(element("myTanksGrid").innerHTML, /class="tank-card-name">Alpha</);
  assert.match(element("myTanksGrid").innerHTML, /class="tank-tier">VIII</);
});

test("Garage controls reflect live inheritance and keep a staged update visible in filters", () => {
  const { ui, element } = load();
  const tank = { key: "t", vehicle_dir: "test", nation: "usa", enabled: true };
  ui.state.savedConfig = { tanks: [{ ...tank }] };
  ui.state.config = ui.state.draft = { tanks: [tank], defaults: { tank_am_scale: 2 } };
  ui.state.vehicleFacts = { test: { name: "Test", tier: 8, class: "mediumTank" } };
  ui.state.status = { tanks: [{ key: "t", built: true, synced: true }] };
  const cards = () => element("myTanksGrid").innerHTML;
  ui.renderMyTanks();
  assert.match(cards(), /data-upscale="t"[^>]+checked/);
  assert.match(cards(), /Default 2×/);
  element("garageClass").value = "Medium tank";
  element("garageNation").value = "USA";
  element("garageTier").value = "VIII";
  element("garagePending").checked = true;
  tank.am_scale = 4;
  ui.renderMyTanks();
  assert.match(cards(), /Custom 4×/);
  assert.match(cards(), /Unsaved/);
  delete tank.am_scale;
  ui.renderMyTanks();
  assert.match(cards(), /No tanks match/);
});

test("Build queue keeps a failed job's reason readable without a mouse", () => {
  const { ui, element } = load();
  ui.state.drawerCollapsed = false;
  ui.state.jobRunning = true;
  ui.state.jobs = [{ id: 1, label: "Tiger", status: "error", detail: "Disk <full>" }, { id: 2, label: "E50", status: "queued" }];
  ui.renderActivityQueue();
  assert.match(element("activityQueue").innerHTML, /class="visually-hidden">Disk &lt;full&gt;</);

  // Progress updates the existing row in place.
  ui.state.jobs = [{ id: 1, label: "Tiger", status: "running", percent: 5, detail: "Reading" }, { id: 2, label: "E50", status: "queued" }];
  ui.renderActivityQueue();
  const parts = { ".queue-fill": { style: {} }, ".queue-status": {}, ".visually-hidden": {} };
  Object.assign(element("activityQueue"), { childElementCount: 2, children: [{ querySelector: (sel) => parts[sel] }, {}] });
  Object.assign(ui.state.jobs[0], { percent: 40, detail: "Upscaling" });
  ui.renderActivityQueue();
  assert.equal(parts[".queue-status"].textContent, "40%");
  assert.equal(parts[".visually-hidden"].textContent, "Upscaling");
});
