import assert from "node:assert/strict";
import test from "node:test";
import fs from "node:fs";
import vm from "node:vm";
import path from "node:path";
import { DEFAULT_AUDIO_PREFS, normalizeAudioPrefs, shouldPlayAmbience } from "../unified/gui_static/js/audio.js";
import {
  classifyEvidenceKind, parseTaskTitle, summarizeBoardSnapshot, taskArea, taskBucket,
} from "../unified/gui_static/js/developer.js";

test("audio defaults: Garage ambience OFF, volume clamped", () => {
  assert.equal(DEFAULT_AUDIO_PREFS.muted, undefined);
  assert.equal(DEFAULT_AUDIO_PREFS.ambience, false);
  assert.equal(DEFAULT_AUDIO_PREFS.ambience_volume, 0.2);
  assert.deepEqual(normalizeAudioPrefs(null), DEFAULT_AUDIO_PREFS);
  assert.equal(normalizeAudioPrefs({ ambience_volume: 4 }).ambience_volume, 1);
  assert.equal(normalizeAudioPrefs({ ambience_volume: -1 }).ambience_volume, 0);
});

test("background music plays on every page and stops only when off or hidden", () => {
  const on = { ambience: true, ambience_volume: 0.2 };
  assert.equal(shouldPlayAmbience(on, false), true);
  assert.equal(shouldPlayAmbience(on, true), false);
  for (const off of [{ ambience: false }, { ambience_volume: 0 }]) {
    assert.equal(shouldPlayAmbience({ ...on, ...off }, false), false);
  }
  const src = fs.readFileSync(path.join(import.meta.dirname, "..", "unified", "gui_static", "js", "audio.js"), "utf8");
  assert.equal(/state\.page/.test(src), false, "music must not depend on the open page");
});

test("development workspace summarizes milestones and separates preview vs gameplay evidence", () => {
  const snap = {
    tasks: [
      { id: "SSR-018", title: "Receiver tracing", phase: "2.1 Research", status: "Completed", outcome: "failed", owner: "astra", evidence: "Offline Playwright preview check" },
      { id: "GUI-019", title: "CP4 polish", phase: "1.5 Garage and interface", status: "In progress", owner: "antigravity", evidence: "Live in-game capture" },
      { id: "GAR-003", title: "Ownership filter", phase: "1.5 Garage and interface", status: "Testing", note: "Awaiting audit" },
    ],
    benchmarks: [{ suite: "d3d11", task_id: "GPU-004", environment: "offline WARP" }],
  };
  const sum = summarizeBoardSnapshot(snap);
  assert.equal(sum.milestones.length, 2);
  assert.equal(sum.activeCount, 2);
  assert.equal(sum.completedCount, 1);
  assert.equal(sum.benchmarks.length, 1);
  assert.equal(classifyEvidenceKind(snap.tasks[0].evidence), "preview");
  assert.equal(classifyEvidenceKind(snap.tasks[1].evidence), "gameplay");
  assert.equal(classifyEvidenceKind(""), "none");
});

test("development workspace groups tasks by human area, strips bracket tags, and hides rejected/superseded from Right now", () => {
  assert.equal(taskArea({ id: "GAR-006", phase: "1.5 Garage and interface" }), "Garage & UI");
  assert.equal(taskArea({ id: "SSR-021", phase: "1.8 Graphics overhaul" }), "Graphics & Effects");
  assert.equal(taskArea({ id: "TEX-010", phase: "1.6 Texture overhaul" }), "Textures");
  assert.equal(taskArea({ id: "CPU-012", phase: "1.7 Performance" }), "Performance");
  assert.equal(taskArea({ id: "CAM-001", phase: "CAM Camera Studio" }), "Camera Studio");
  assert.equal(taskArea({ id: "MAINT-005", phase: "1.4 Foundation" }), "App & Tools");

  assert.deepEqual(parseTaskTitle("[REJECTED] Improve contact shadows"), { title: "Improve contact shadows", tag: "rejected" });
  assert.deepEqual(parseTaskTitle("[SUPERSEDED] TAA V7"), { title: "TAA V7", tag: "superseded" });
  assert.deepEqual(parseTaskTitle("[FAILED] SSR v3.2"), { title: "SSR v3.2", tag: "failed" });
  assert.deepEqual(parseTaskTitle("Add favorites"), { title: "Add favorites", tag: "" });

  assert.equal(taskBucket({ status: "In progress", title: "Work" }), "working");
  assert.equal(taskBucket({ status: "Blocked", title: "Wait" }), "working");
  assert.equal(taskBucket({ status: "Testing", title: "Check" }), "testing");
  assert.equal(taskBucket({ status: "Planned", title: "Soon" }), "planned");
  assert.equal(taskBucket({ status: "Paused", title: "Idea" }), "parked");
  assert.equal(taskBucket({ status: "Paused", title: "[REJECTED] Dead idea" }), "archived");
  assert.equal(taskBucket({ status: "Completed", title: "Shipped" }), "done");

  const sum = summarizeBoardSnapshot({
    tasks: [
      { id: "GAR-006", title: "Styles", status: "Completed" },
      { id: "SHD-003", title: "[REJECTED] Contact shadows", status: "Paused" },
      { id: "DEV-013", title: "TAA V8", status: "Testing" },
    ],
  });
  assert.equal(sum.counts.done, 1);
  assert.equal(sum.counts.archived, 1);
  assert.equal(sum.counts.testing, 1);
  assert.equal(sum.areas.length, 3);
});

test("developer.js contains zero board mutation operations and wires roving tab keys", () => {
  const src = fs.readFileSync(path.join(import.meta.dirname, "..", "unified", "gui_static", "js", "developer.js"), "utf8");
  for (const op of ['"create"', '"claim"', '"update"', '"check"', '"handoff"', '"complete"', '"reopen"', '"link_benchmark"']) {
    assert.equal(src.includes(op), false, `Forbidden board mutation op found in developer.js: ${op}`);
  }
  assert.match(src, /name:\s*"snapshot"/);
  assert.match(src, /devSubNav.*addEventListener\("keydown"/);
  for (const key of ["ArrowRight", "ArrowLeft", "Home", "End"]) {
    assert.equal(src.includes(key), true, `Missing ${key} navigation in developer.js`);
  }
});

test("CP4 polish: welcome asks nothing up front, setupTrack has three steps and Back, drawer advertises Activity & log, review drops DOM visibility wording", () => {
  const html = fs.readFileSync(path.join(import.meta.dirname, "..", "unified", "gui_static", "index.html"), "utf8");
  const welcome = html.slice(html.indexOf('<dialog id="welcome"'), html.indexOf("</dialog>", html.indexOf('<dialog id="welcome"')));
  assert.equal(welcome.includes("<select"), false, "a first-time player is not asked to choose a mode");
  const guide = fs.readFileSync(path.join(import.meta.dirname, "..", "unified", "gui_static", "js", "workspaces.js"), "utf8");
  for (const title of ["Your game", "Pick tanks", "Apply"]) assert.ok(guide.includes(`["${title}",`), title);
  assert.equal(/apply-core|triggerAction/.test(guide), false, "the guide never applies");
  assert.equal(html.includes('id="prevSetup"'), true);
  assert.equal(html.includes('id="devSnapshotTime"'), true);
  assert.match(html, /id="btnToggleDrawer"[^>]*>Activity &amp; log<\/button>/);

  const modulesSrc = fs.readFileSync(path.join(import.meta.dirname, "..", "unified", "gui_static", "js", "modules.js"), "utf8");
  assert.equal(modulesSrc.includes("outside this view"), false);

  const developerSrc = fs.readFileSync(path.join(import.meta.dirname, "..", "unified", "gui_static", "js", "developer.js"), "utf8");
  assert.match(developerSrc, /milestonesEl\.hidden\s*=\s*activeView\s*!==\s*"roadmap"/);
  assert.equal(developerSrc.includes("data-dev-phase"), true);
});

test("GAR-007: Garage customization notice and card tag markup exist", () => {
  const html = fs.readFileSync(path.join(import.meta.dirname, "..", "unified", "gui_static", "index.html"), "utf8");
  assert.equal(html.includes('id="customizationNotice"'), true);
  assert.equal(html.includes('id="btnEnableNewCustom"'), true);
  assert.equal(html.includes('id="btnReviewNewCustom"'), true);
  const dash = fs.readFileSync(path.join(import.meta.dirname, "..", "unified", "gui_static", "js", "dashboard.js"), "utf8");
  assert.equal(dash.includes("customizationAlerts"), true);
  assert.equal(dash.includes("tank-custom-tag"), true);
});

// Evaluate page modules as one scope, imports and `export` stripped, so private functions can be called.
const bundle = (files, tail) => '"use strict";\n' + files.map((file) => fs.readFileSync(path.join(import.meta.dirname, "..", "unified", "gui_static", "js", file + ".js"), "utf8")
  .replace(/^import\s[^;]*;\r?\n/gm, "").replace(/^(\s*)export\s+/gm, "$1")).join("\n") + tail;

test("the task list keeps its scroll position across a refresh", () => {
  let list = { scrollTop: 0 };
  const elements = new Map();
  const get = (id) => {
    if (!elements.has(id)) elements.set(id, { textContent: "", innerHTML: "", hidden: false, querySelector: () => null });
    return elements.get(id);
  };
  Object.defineProperty(get("monitorTasks"), "innerHTML", { set() { list = { scrollTop: 0 }; }, get: () => "" });
  get("monitorTasks").querySelector = (selector) => (selector === ".dev-task-list" ? list : null);
  const context = { document: { getElementById: get, querySelectorAll: () => [] }, console };
  vm.runInNewContext(bundle(["state", "developer"], `
    globalThis.render = () => { latestSnapshot = { tasks: [{ id: "A-1", title: "t", status: "Testing" }] }; renderDevelopmentWorkspace(); };`), context);
  context.render();
  list.scrollTop = 120;
  context.render();
  assert.equal(list.scrollTop, 120);
});

test("a saved mute still means no music", () => {
  assert.equal(normalizeAudioPrefs({ muted: true, ambience: true }).ambience, false);
});
