import assert from "node:assert/strict";
import test from "node:test";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";

const guiDir = path.join(import.meta.dirname, "..", "unified", "gui_static");
const readModule = (file) => fs.readFileSync(path.join(guiDir, "js", file + ".js"), "utf8")
  .replace(/^import\s[^;]*;\r?\n/gm, "").replace(/^(\s*)export\s+/gm, "$1");
const source = '"use strict";\n' + ["state", "graphics_schema", "shadows", "workspaces"].map(readModule).join("\n")
  + "\nglobalThis.testUI = { state, bindWorkspaces, applyPreset, presetValue, hasPreset, getGraphicsSchema };";

// Boots the startup dialogs; `preset` is what the saved settings already have on.
function boot(ui, { preset, blocked = false } = {}) {
  const elements = new Map();
  const shown = [];
  const pressed = [];
  const inputs = new Map();
  const dialogs = [];
  const element = (id) => {
    const listeners = [];
    const el = {
      id, open: false, returnValue: "", value: "", textContent: "", hidden: false, disabled: false, dataset: {},
      classList: { add() {}, remove() {}, toggle() {} },
      addEventListener(type, fn, options) { listeners.push({ type, fn, once: options?.once }); },
      querySelector: () => null, querySelectorAll: () => [], setAttribute() {},
      showModal() { this.open = true; shown.push(id); dialogs.push(this); },
      async close(value) {
        this.open = false;
        if (value !== undefined) this.returnValue = value;
        for (const listener of listeners.filter((l) => l.type === "close")) {
          if (listener.once) listeners.splice(listeners.indexOf(listener), 1);
          await listener.fn();
        }
      },
      click() { pressed.push(id); },
    };
    return el;
  };
  const get = (id) => { if (!elements.has(id)) elements.set(id, element(id)); return elements.get(id); };
  const posts = [];
  const context = {
    console,
    window: { scrollTo() {} },
    document: {
      documentElement: { dataset: {} },
      getElementById: get,
      querySelectorAll: () => [],
      querySelector: (sel) => {
        if (sel === "dialog[open]") return dialogs.find((d) => d.open) || null;
        const key = /data-option="([^"]+)"/.exec(sel)?.[1];
        if (!key) return null;
        if (!inputs.has(key)) inputs.set(key, { checked: false });
        return inputs.get(key);
      },
    },
    apiFetch: async (url, options) => { posts.push(options?.body); },
    toast() {}, setDeveloperMode: async () => {}, showPage() {}, showSettingsSection() {},
    joinNames: () => "", pendingSetupSteps: () => [], setupInstallList: () => ({ items: [], total_mb: 0 }),
  };
  vm.runInNewContext(source, context);
  const page = context.testUI;
  page.state.draft = { shadows: {} };
  if (blocked) page.state.status = { native_shadow: { version_match: false } };
  // Like the app: Graphics is not rendered until asked for, so until then every switch reads off.
  context.renderPendingPage = (name) => { if (name === "shadows" && preset) page.applyPreset(preset); };
  page.bindWorkspaces(ui);
  return { ...page, get, shown, pressed, inputs, posts };
}

const settle = () => new Promise((resolve) => setImmediate(resolve));

test("the offer follows What's new when Everything stable is not on yet", async () => {
  const page = boot({ first_launch: false, release_seen: false });
  assert.deepEqual(page.shown, ["releaseNews"], "never stacked on What's new");
  await page.get("releaseNews").close();
  assert.deepEqual(page.shown, ["releaseNews", "enableAll"]);
  assert.deepEqual(JSON.parse(JSON.stringify(page.posts)), [{ release_seen: true }]);
});

test("the offer follows Welcome on a first launch", async () => {
  const page = boot({ first_launch: true });
  assert.deepEqual(page.shown, ["welcome"]);
  await page.get("welcome").close("tanks");
  await settle();
  assert.deepEqual(page.shown, ["welcome", "enableAll"]);
});

test("no offer once What's new was seen for this version, or when the preset is already on", async () => {
  assert.deepEqual(boot({ first_launch: false, release_seen: true }).shown, []);
  const stable = boot({ first_launch: false, release_seen: false }, { preset: "stable" });
  await stable.get("releaseNews").close();
  assert.deepEqual(stable.shown, ["releaseNews"]);
  const mods = boot({ first_launch: false, release_seen: false }, { preset: "mods" });
  await mods.get("releaseNews").close();
  assert.deepEqual(mods.shown, ["releaseNews", "enableAll"], "Mods only is below Everything stable");
});

test("on an unsupported game version, Mods only already counts as everything that can be turned on", async () => {
  const page = boot({ first_launch: false, release_seen: false }, { preset: "mods", blocked: true });
  await page.get("releaseNews").close();
  assert.deepEqual(page.shown, ["releaseNews"]);
});

test("reopening What's new by hand does not bring the offer back", async () => {
  const page = boot({ first_launch: false, release_seen: false });
  await page.get("releaseNews").close();
  await page.get("enableAll").close("later");
  page.get("btnReleaseNews").onclick();
  await page.get("releaseNews").close();
  assert.deepEqual(page.shown, ["releaseNews", "enableAll", "releaseNews"]);
  assert.deepEqual(page.pressed, [], "Maybe later changes nothing");
});

test("Turn everything on presses Everything stable, which turns on exactly that preset", async () => {
  const page = boot({ first_launch: false, release_seen: false });
  await page.get("releaseNews").close();
  await page.get("enableAll").close("on");
  assert.deepEqual(page.pressed, ["btnPresetStable"]);
  page.applyPreset("stable"); // what that button does after its confirmation (events.js)
  assert.equal(page.hasPreset("stable"), true);
  const bools = page.getGraphicsSchema(page.state).options.filter((o) => o.type === "bool" && o.tier !== "diagnostic");
  for (const opt of bools) assert.equal(page.inputs.get(opt.key).checked, page.presetValue(opt, "stable"), opt.key);

  assert.match(readModule("events"), /\["btnPresetStable", "stable"\]/);

  const html = fs.readFileSync(path.join(guiDir, "index.html"), "utf8");
  const dialog = html.slice(html.indexOf('id="enableAll"'), html.indexOf("</dialog>", html.indexOf('id="enableAll"')));
  assert.match(dialog, /value="on"[^>]*autofocus>Turn everything on</);
  assert.match(dialog, /value="later"[^>]*>Maybe later</);
  assert.match(dialog, /Graphics, Experimental/);
});
