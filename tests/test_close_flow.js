import assert from "node:assert/strict";
import test from "node:test";
import fs from "node:fs";
import vm from "node:vm";
import path from "node:path";

const source = fs.readFileSync(path.join(import.meta.dirname, "..", "unified", "gui_static", "js", "close.js"), "utf8")
  .replace(/^import\s[^;]*;\r?\n/gm, "").replace(/^(\s*)export\s+/gm, "$1");

// The dialog closes when the test calls answer(); posts records what reached the host.
function load({ jobRunning = false, unsaved = false, config = {} } = {}) {
  const posts = [];
  const handlers = {};
  const elements = new Map();
  const get = (id) => {
    if (!elements.has(id)) {
      const listeners = {};
      elements.set(id, {
        hidden: false, textContent: "", open: false, returnValue: "",
        addEventListener(type, fn) { listeners[type] = fn; },
        fire(type) { return listeners[type]?.(); },
        showModal() { this.open = true; },
      });
    }
    return elements.get(id);
  };
  const context = {
    $: get,
    state: { jobRunning, config },
    toast: () => {},
    apiFetch: async (url, options) => { posts.push([url, options?.body]); return {}; },
    hasUnsavedEdits: () => unsaved,
    document: { addEventListener: (type, fn) => { handlers[type] = fn; } },
  };
  vm.runInNewContext(source + "\nbindCloseFlow();", context);
  const answer = (value) => {
    const dialog = get("closeDialog");
    dialog.open = false;
    dialog.returnValue = value;
    dialog.fire("close");
  };
  const requestClose = (detail) => {
    let taken = false;
    const done = handlers["gim-close-request"]({ detail, preventDefault: () => { taken = true; } });
    return { taken: () => taken, done };
  };
  return { get, posts, answer, requestClose };
}

// Objects made inside the vm have another prototype.
const plain = (value) => JSON.parse(JSON.stringify(value));

test("Tools → Quit with nothing to lose leaves the host's own check on", async () => {
  const app = load();
  await app.get("btnShutdown").fire("click");
  assert.equal(app.get("closeDialog").open, false);
  assert.deepEqual(plain(app.posts), [["/api/shutdown", { confirmed: false }]]);
});

test("Tools → Quit with unsaved edits asks, and only Quit sends a confirmed quit", async () => {
  const cancelled = load({ unsaved: true });
  const first = cancelled.get("btnShutdown").fire("click");
  assert.equal(cancelled.get("btnCloseTray").hidden, true);
  cancelled.answer("");
  await first;
  assert.deepEqual(plain(cancelled.posts), []);

  const quitting = load({ jobRunning: true });
  const second = quitting.get("btnShutdown").fire("click");
  quitting.answer("quit");
  await second;
  assert.deepEqual(plain(quitting.posts), [["/api/shutdown", { confirmed: true }]]);
});

test("the window's ✕ is taken by the page and can keep the app in the tray", async () => {
  const app = load();
  const request = app.requestClose({ tray: true, job: true, dirty: false });
  assert.equal(request.taken(), true);
  assert.match(app.get("closeText").textContent, /build is still running/);
  assert.equal(app.get("btnCloseTray").hidden, false);
  app.answer("tray");
  await request.done;
  assert.deepEqual(plain(app.posts), [["/api/window/tray", null]]);
});

test("before the settings load the page leaves ✕ to the host", () => {
  const app = load({ config: null });
  assert.equal(app.requestClose({ job: true }).taken(), false);
});
