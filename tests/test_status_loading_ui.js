const assert = require("node:assert/strict");
const test = require("node:test");
const fs = require("node:fs");
const vm = require("node:vm");
const path = require("node:path");

const files = ["state", "api", "core", "draft", "dashboard", "vehicles", "shadows", "settings"];
const source = files.map((file) =>
  fs.readFileSync(path.join(__dirname, "..", "unified", "gui_static", "js", file + ".js"), "utf8")
).join("\n") + `
  globalThis.testUI = { state, renderCoreSummary, tankStatusInfo, renderHeader };
`;

function load() {
  const elements = new Map();
  const element = (id) => {
    if (!elements.has(id)) {
      elements.set(id, { id, textContent: "", className: "", innerHTML: "", hidden: false, disabled: false,
        classList: { contains: () => false }, style: {} });
    }
    return elements.get(id);
  };
  const context = { document: { getElementById: element, querySelectorAll: () => [], querySelector: () => null }, window: {}, URLSearchParams, console };
  vm.runInNewContext(source, context);
  return { ui: context.testUI, element };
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

test("Header sync pill uses plain wording", () => {
  const cases = [
    [{ sync_state: "synced", client: { valid: true } }, "Up to date", "pill-green"],
    [{ sync_state: "outdated", client: { valid: true } }, "Changes to apply", "pill-amber"],
    [{ sync_state: "missing", client: { valid: true } }, "Not installed", "pill-red"],
    [{ sync_state: "synced", client: { valid: false } }, "Game not found", "pill-red"],
  ];
  for (const [status, text, cls] of cases) {
    const { ui, element } = load();
    ui.state.status = status;
    ui.renderHeader();
    assert.equal(element("pillSync").textContent, text);
    assert.match(element("pillSync").className, new RegExp(cls));
  }
});
