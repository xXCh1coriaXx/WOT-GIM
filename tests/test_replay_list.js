const assert = require("node:assert/strict");
const test = require("node:test");
const fs = require("node:fs");
const vm = require("node:vm");
const path = require("node:path");

const read = (file) => fs.readFileSync(path.join(__dirname, "..", "unified", "gui_static", "js", file), "utf8");
const context = {};
vm.runInNewContext(`${read("tanks.js")}\n${read("replay_list.js")}`, context);
const api = context;
const plain = (value) => JSON.parse(JSON.stringify(value));

const facts = { g73_e50_ausf_m: { name: "E 50 Ausf. M", short: "E 50 M", class: "mediumTank", tier: 10 } };
const replay = (extra) => ({ path: "p", filename: "f.wotreplay", map_display_name: "Ruinberg", map_name: "08_ruinberg",
  vehicle_dir: "G73_E50_Ausf_M", vehicle_display_name: "E50", vehicle_tier: 10, battle_type_name: "Random Battle",
  replay_version: "2.4.2.0", date_time: "11.12.2026 10:30:00", result: null, ...extra });
const result = (outcome, damage, kills, mastery) => ({ outcome, damage, kills, mastery });

test("a replay's own time is local; else the file's time; else none", () => {
  const d = api.replayDate(replay({}));
  assert.deepEqual([d.getFullYear(), d.getMonth(), d.getDate(), d.getHours(), d.getMinutes()], [2026, 11, 11, 10, 30]);
  const fromFile = api.replayDate(replay({ date_time: "", mtime: 1796950611 }));
  assert.equal(fromFile.getTime(), 1796950611000);
  assert.equal(api.replayDate(replay({ date_time: "", mtime: undefined })), null);
  assert.equal(api.replayDate(replay({ date_time: "garbage" })), null);
});

test("day labels: Today, Yesterday, a weekday date, and the year when it is not this year", () => {
  const now = new Date(2026, 11, 11, 15, 0);
  assert.equal(api.dayLabel(new Date(2026, 11, 11, 0, 0), now), "Today");
  assert.equal(api.dayLabel(new Date(2026, 11, 10, 23, 59), now), "Yesterday");
  assert.equal(api.dayLabel(new Date(2026, 11, 7, 12, 0), now), "Monday 7 December");
  assert.equal(api.dayLabel(new Date(2025, 11, 7, 12, 0), now), "Sunday 7 December 2025");
});

test("the midnight boundary: 23:59 and 00:00 are different days, even just after midnight 'now'", () => {
  const now = new Date(2026, 11, 11, 0, 1);
  const groups = api.groupByDay([replay({ date_time: "11.12.2026 00:00:00" }), replay({ date_time: "10.12.2026 23:59:59" })], now);
  assert.deepEqual(plain(groups.map((g) => [g.label, g.items.length])), [["Today", 1], ["Yesterday", 1]]);
});

test("grouping keeps the order, and a replay with no date goes into its own last group", () => {
  const now = new Date(2026, 11, 11, 12, 0);
  const list = [replay({ date_time: "11.12.2026 09:00:00" }), replay({ date_time: "11.12.2026 08:00:00" }),
    replay({ date_time: "", mtime: undefined }), replay({ date_time: "09.12.2026 08:00:00" })];
  const groups = api.groupByDay(list, now);
  assert.deepEqual(plain(groups.map((g) => [g.label, g.items.length])),
    [["Today", 2], ["Date unknown", 1], ["Wednesday 9 December", 1]]);
});

test("results: words, thousands, mastery text, and nothing when there is no result", () => {
  assert.equal(api.resultInfo(replay({})), null);
  assert.equal(api.resultInfo(replay({ result: { outcome: "odd" } })), null);
  const r = plain(api.resultInfo(replay({ result: result("win", 3421, 4, 4) })));
  assert.deepEqual(r, { outcome: "win", outcomeText: "Victory", damage: 3421, kills: 4, mastery: "Ace Tanker" });
  assert.equal(api.formatThousands(1234567), "1,234,567");
  assert.equal(api.formatThousands(87), "87");
  assert.deepEqual([1, 2, 3, 0].map((m) => api.resultInfo(replay({ result: result("loss", 1, 0, m) })).mastery),
    ["3rd class", "2nd class", "1st class", ""]);
  assert.equal(api.resultInfo(replay({ result: result("draw", 0, 0, 0) })).outcomeText, "Draw");
});

test("mode and version notes show only when they differ", () => {
  assert.equal(api.modeNote(replay({})), "");
  assert.equal(api.modeNote(replay({ battle_type_name: "Training Room" })), "Training Room");
  assert.equal(api.versionNote(replay({ replay_version: "2.4.2.0" }), "2.4.2.1"), "");
  assert.match(api.versionNote(replay({ replay_version: "2.4.1.0" }), "2.4.2.1"), /Recorded in 2\.4\.1\. Your game is 2\.4\.2/);
  assert.equal(api.versionNote(replay({ replay_version: "" }), "2.4.2.1"), "");
  assert.equal(api.versionNote(replay({}), ""), "");
});

test("search matches the real tank name, map, mode, date and file name, ignoring accents and punctuation", () => {
  const list = [replay({ filename: "20261211_1030_g73_e50.wotreplay" }),
    replay({ vehicle_dir: "F147_AMX29_Belier", vehicle_display_name: "AMX29 Belier", map_display_name: "Safe Haven", battle_type_name: "Training Room" })];
  const find = (query) => api.filterReplays(list, { query }, facts).length;
  assert.equal(find("E 50 Ausf. M"), 1);
  assert.equal(find("ruinberg"), 2);
  assert.equal(find("safe haven"), 1);
  assert.equal(find("training"), 1);
  assert.equal(find("20261211"), 1);
  assert.equal(find("11.12.2026"), 2);
  assert.equal(find("nothing"), 0);
});

test("filters: tank, wins, Ace Tanker, only my tanks, and they combine", () => {
  const list = [replay({ result: result("win", 4000, 5, 4) }), replay({ vehicle_dir: "Other", result: result("win", 100, 0, 1) }),
    replay({ result: result("loss", 900, 1, 2) }), replay({ vehicle_dir: "Other" })];
  const count = (f) => api.filterReplays(list, { query: "", ...f }, facts).length;
  assert.equal(count({}), 4);
  assert.equal(count({ tank: "Other" }), 2);
  assert.equal(count({ wins: true }), 2);
  assert.equal(count({ ace: true }), 1);
  assert.equal(count({ mine: new Set(["G73_E50_Ausf_M"]) }), 2);
  assert.equal(count({ wins: true, mine: new Set(["G73_E50_Ausf_M"]) }), 1);
});

test("sorting: newest, most damage, most kills; no result or date goes last", () => {
  const a = replay({ date_time: "01.12.2026 10:00:00", result: result("win", 500, 9, 0), filename: "a" });
  const b = replay({ date_time: "03.12.2026 10:00:00", result: result("loss", 2000, 1, 0), filename: "b" });
  const c = replay({ date_time: "02.12.2026 10:00:00", filename: "c" });
  const d = replay({ date_time: "", mtime: undefined, filename: "d" });
  const names = (sort) => api.sortReplays([a, b, c, d], sort).map((r) => r.filename).join("");
  assert.equal(names("newest"), "bcad");
  assert.equal(names("damage"), "bacd");
  assert.equal(names("kills"), "abcd");
});

test("the tank list holds only tanks that occur, with counts, and unusable filters are reported", () => {
  const list = [replay({}), replay({}), replay({ vehicle_dir: "F147_AMX29_Belier", vehicle_display_name: "AMX 29 Bélier" })];
  assert.deepEqual(plain(api.replayTankOptions(list, facts)), [
    { dir: "F147_AMX29_Belier", name: "AMX 29 Bélier", count: 1 }, { dir: "G73_E50_Ausf_M", name: "E 50 Ausf. M", count: 2 }]);
  assert.deepEqual(plain(api.usableReplayFilters(list, new Set())), { wins: false, ace: false, mine: false, results: false });
  const withResults = [replay({ result: result("win", 1, 1, 4) })];
  assert.deepEqual(plain(api.usableReplayFilters(withResults, new Set(["G73_E50_Ausf_M"]))), { wins: true, ace: true, mine: true, results: true });
});

test("the row's spoken name has tank, map, result and time", () => {
  const label = api.replayRowLabel(replay({ result: result("win", 3421, 4, 4), date_time: "01.01.2020 10:30:00" }), facts);
  assert.match(label, /^E 50 Ausf\. M, Ruinberg, Victory, 3,421 damage, 4 kills, Ace Tanker, .*10:30$/);
  assert.match(api.replayRowLabel(replay({}), facts), /^E 50 Ausf\. M, Ruinberg, /);
});
