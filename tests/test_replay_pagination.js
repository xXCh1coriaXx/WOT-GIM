import assert from "node:assert/strict";
import test from "node:test";
import fs from "node:fs";
import vm from "node:vm";

const source = fs.readFileSync(new URL("../unified/gui_static/js/replays.js", import.meta.url), "utf8");
function harness(apiFetch) {
  const code = source.slice(source.indexOf("  function loadAllReplays()"))
    .replace("export async function", "async function");
  const state = { replayLab: null, replayLoading: false, replayShown: 60 };
  const ctx = { state, apiFetch, REPLAY_PAGE: 60, toast: () => {}, renderReplayList: () => {},
    renderReplayLab: () => {}, loadF10Info: async () => {}, resumeF10Polling: () => {}, filtersChanged: () => {} };
  vm.runInNewContext(`let replayLoad=0, replayComplete=false, replayRequest=null, replayFullRequest=null;\n${code}\nglobalThis.testApi = {loadReplayLab, loadReplayPage, loadAllReplays, complete: () => replayComplete};`, ctx);
  return { ...ctx.testApi, state };
}
const rows = (start, length) => Array.from({ length }, (_, i) => ({ path: String(start + i) }));
test("initial and subsequent pages fetch only requested records; filtering fetches all once", async () => {
  const calls = [];
  const api = harness(async (url) => {
    calls.push(url);
    if (url.endsWith("limit=60")) return { total: 130, client_replays: rows(0, 60) };
    if (url.includes("offset=60")) return { total: 130, client_replays: rows(60, 60) };
    return { total: 130, client_replays: rows(0, 130) };
  });
  await api.loadReplayLab();
  assert.equal(api.state.replayLab.client_replays.length, 60);
  await api.loadReplayPage();
  assert.equal(api.state.replayLab.client_replays.length, 120);
  await Promise.all([api.loadAllReplays(), api.loadAllReplays()]);
  assert.equal(api.state.replayLab.client_replays.length, 130);
  assert.equal(api.complete(), true);
  assert.deepEqual(calls, ["/api/replay-lab?limit=60", "/api/replay-lab?limit=60&offset=60", "/api/replay-lab"]);
});
test("a forced refresh wins over a stale response", async () => {
  const pending = [];
  const api = harness(() => new Promise((resolve) => pending.push(resolve)));
  const older = api.loadReplayLab();
  const newer = api.loadReplayLab({ force: true });
  pending[1]({ total: 1, client_replays: rows(1, 1) });
  await newer;
  pending[0]({ total: 1, client_replays: rows(0, 1) });
  await older;
  assert.equal(api.state.replayLab.client_replays[0].path, "1");
});
