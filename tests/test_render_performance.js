import assert from "node:assert/strict";
import test from "node:test";
import fs from "node:fs";
import vm from "node:vm";

const source = fs.readFileSync(new URL("../unified/gui_static/js/core.js", import.meta.url), "utf8");
test("status refresh renders the active page and defers the others until navigation", () => {
  const code = source.slice(source.indexOf("const pendingPageRenders ="))
    .replaceAll("export function", "function");
  const calls = [];
  const context = { state: { page: "tanks" }, renderHeader: () => calls.push("header"),
    renderMyTanks: () => calls.push("tanks"), renderShadows: () => calls.push("shadows"),
    renderSettingsAndGit: () => calls.push("settings"), renderAttachmentPackage: () => calls.push("attachments"),
    renderReplayCamStatus: () => calls.push("replays"), updateApplyArea: () => calls.push("apply"),
    renderAccountsUI: () => {}, renderAutomationSettings: () => {} };
  vm.runInNewContext(code + ";globalThis.run = { renderAll, renderPendingPage };", context);
  context.run.renderAll();
  assert.deepEqual(calls, ["header", "tanks", "apply"]);
  assert.equal(context.run.renderPendingPage("settings"), true);
  assert.equal(context.run.renderPendingPage("settings"), false);
  assert.deepEqual(calls, ["header", "tanks", "apply", "settings"]);
  context.run.renderAll();
  assert.equal(context.run.renderPendingPage("settings"), true);
});
test("progress updates coalesce within a 100 ms interval", () => {
  const code = source.slice(source.indexOf("let progressTimer ="), source.indexOf("export function connectSSE()"));
  let callback, delay, scheduled = 0, renders = 0;
  const context = { state: {jobRunning:true, jobs:[]}, document:{hidden:false}, $:()=>null, setTimeout: (fn, ms) => { callback = fn; delay = ms; return ++scheduled; },
    renderActivityQueue: () => renders++, updateBuildingBadges: () => renders++, renderApplyArea: () => renders++ };
  vm.runInNewContext(code + ";globalThis.schedule = scheduleProgressRender;", context);
  context.schedule(); context.schedule();
  assert.equal(scheduled, 1); assert.equal(delay, 100);
  callback(); assert.equal(renders, 3);
  context.document.hidden = true;
  context.schedule();
  assert.equal(scheduled, 1);
  context.document.hidden = false;
  context.schedule();
  assert.equal(scheduled, 2);
  context.state.jobRunning = false;
  callback();
  assert.equal(renders, 3);
});
