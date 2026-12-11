const assert = require("node:assert/strict");
const test = require("node:test");
const fs = require("node:fs");
const vm = require("node:vm");
const path = require("node:path");

const files = ["state", "api", "core", "apply", "draft", "shell", "dashboard", "vehicles", "shadows", "settings"];
const source = files.map((file) =>
  fs.readFileSync(path.join(__dirname, "..", "unified", "gui_static", "js", file + ".js"), "utf8")
).join("\n") + `
  globalThis.renderApplyArea = () => {};
  globalThis.testUI = { state, renderCoreSummary, tankStatusInfo, renderGameStatus, syncGamePolling, pollGameRunning,
    renderActivityQueue, setApi: (fn) => { apiFetch = fn; } };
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
  assert.equal(element("coreSyncPill").textContent, "Checking…");
  assert.match(element("coreSyncPill").className, /pill-neutral/);
  assert.equal(element("coreSizePill").textContent, "Checking…");
  const info = ui.tankStatusInfo({ key: "t1" });
  assert.equal(info.pillText, "Checking…");
  assert.equal(info.pillClass, "pill-neutral");
});

test("Dashboard shows real states once status has arrived", () => {
  const { ui, element } = load();
  ui.state.status = { core: { built: false }, tanks: [] };
  ui.renderCoreSummary();
  assert.equal(element("coreSyncPill").textContent, "Missing");
  assert.match(element("coreSyncPill").className, /pill-red/);
  const info = ui.tankStatusInfo({ key: "t1" });
  assert.equal(info.pillText, "Missing");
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
