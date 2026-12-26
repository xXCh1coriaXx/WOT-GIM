import assert from "node:assert/strict";
import test from "node:test";
import * as api from "../unified/gui_static/js/tanks.js";

const facts = {
  g73_e50_ausf_m: { name: "E 50 Ausf. M", short: "E 50 M", class: "mediumTank", tier: 10 },
  f_amx29: { name: "AMX 29 Bélier", short: "Bélier", class: "heavyTank", tier: 8 },
};
const catalog = [
  { nation: "german", vehicle_dir: "G73_E50_Ausf_M", display_name: "E50 Ausf M", tier: 10 },
  { nation: "french", vehicle_dir: "F_AMX29", display_name: "AMX 29", tier: 8 },
  { nation: "german", vehicle_dir: "G01_Pz_IV", display_name: "Pz IV", tier: 5 },
  { nation: "german", vehicle_dir: "G00_Bomber_SH", display_name: "Bomber SH", tier: 0 },
];
const describe = () => catalog.map((entry) => api.describeCatalogEntry(entry, facts));
const dirs = (list) => list.map((d) => d.entry.vehicle_dir);

test("Roman tiers, and nothing for tiers that do not exist", () => {
  assert.deepEqual([1, 4, 8, 10, 11].map(api.romanTier), ["I", "IV", "VIII", "X", "XI"]);
  assert.deepEqual([0, 12, null, undefined, "x", 2.5].map(api.romanTier), ["", "", "", "", "", ""]);
});

test("name, tier and class come from the game's facts, else from config or the catalogue", () => {
  const known = api.tankInfo({ vehicle_dir: "G73_E50_Ausf_M", display_name: "E50 Ausf M", tier: 9 }, facts);
  assert.equal(known.name, "E 50 Ausf. M");
  assert.equal(known.short, "E 50 M");
  assert.equal(known.tier, 10);
  assert.equal(known.roman, "X");
  assert.equal(known.cls, "mediumTank");
  assert.equal(known.classLabel, "Medium tank");
  const loading = api.tankInfo({ vehicle_dir: "G73_E50_Ausf_M", display_name: "E50 Ausf M", tier: 9 }, null);
  assert.deepEqual([loading.name, loading.roman, loading.cls], ["E50 Ausf M", "IX", ""]);
  const missing = api.tankInfo({ vehicle_dir: "X99_Unknown", display_name: "Unknown", nation: "german" }, facts);
  assert.deepEqual([missing.name, missing.tier, missing.roman, missing.cls, missing.nation], ["Unknown", 0, "", "", "german"]);
  assert.equal(api.tankInfo({ key: "k" }, facts).name, "k");
});

test("search ignores accents, case, spaces and punctuation", () => {
  assert.equal(api.normalizeSearch("AMX 29 Bélier"), "amx29belier");
  assert.equal(api.normalizeSearch("E 50 Ausf. M"), "e50ausfm");
  assert.equal(api.normalizeSearch(null), "");
});

test("the real name finds a tank even when display_name differs", () => {
  const find = (query, extra = {}) => dirs(api.filterCatalog(describe(), { query, ...extra }));
  assert.deepEqual(find("E 50 Ausf. M"), ["G73_E50_Ausf_M"]);
  assert.deepEqual(find("AMX 29 Bélier"), ["F_AMX29"]);
  assert.deepEqual(find("belier"), ["F_AMX29"]);
  assert.deepEqual(find("e50"), ["G73_E50_Ausf_M"]);
  assert.deepEqual(find("G73_E50"), ["G73_E50_Ausf_M"]);
  assert.deepEqual(find("nothing like it"), []);
});

test("without a search: tankless entries are hidden, sorted tier high to low then name", () => {
  const list = api.filterCatalog(describe(), { query: "" });
  assert.deepEqual(dirs(list), ["G73_E50_Ausf_M", "F_AMX29", "G01_Pz_IV"]);
  const same = [{ nation: "german", vehicle_dir: "B", display_name: "Bravo", tier: 8 }, { nation: "german", vehicle_dir: "A", display_name: "Alpha", tier: 8 }]
    .map((e) => api.describeCatalogEntry(e, null));
  assert.deepEqual(dirs(api.filterCatalog(same, { query: "" })), ["A", "B"]);
  // A search finds a tank that has no tier.
  assert.deepEqual(dirs(api.filterCatalog(describe(), { query: "bomber" })), ["G00_Bomber_SH"]);
});

test("nation, tier and class filters combine", () => {
  const f = (extra) => dirs(api.filterCatalog(describe(), { query: "", ...extra }));
  assert.deepEqual(f({ nations: new Set(["german"]) }), ["G73_E50_Ausf_M", "G01_Pz_IV"]);
  assert.deepEqual(f({ tiers: new Set([8, 10]) }), ["G73_E50_Ausf_M", "F_AMX29"]);
  assert.deepEqual(f({ classes: new Set(["heavyTank"]) }), ["F_AMX29"]);
  assert.deepEqual(f({ nations: new Set(["german"]), tiers: new Set([5]) }), ["G01_Pz_IV"]);
  assert.deepEqual(f({ nations: new Set(), tiers: new Set() }), ["G73_E50_Ausf_M", "F_AMX29", "G01_Pz_IV"]);
});

test("only my garage applies without a search, and a search looks in all tanks", () => {
  const garageDirs = new Set(["F_AMX29"]);
  assert.deepEqual(dirs(api.filterCatalog(describe(), { query: "", onlyGarage: true, garageDirs })), ["F_AMX29"]);
  assert.deepEqual(dirs(api.filterCatalog(describe(), { query: "pz", onlyGarage: true, garageDirs })), ["G01_Pz_IV"]);
  // No garage data: the rule cannot apply.
  assert.equal(api.filterCatalog(describe(), { query: "", onlyGarage: true, garageDirs: null }).length, 3);
});

test("nation names for the buttons", () => {
  assert.deepEqual(["american", "russian", "czech", "mars"].map(api.nationLabel), ["USA", "USSR", "Czechoslovakia", "Mars"]);
});

test("attachments get a readable name, with the raw id kept for the tooltip", () => {
  const pretty = (raw) => api.prettyAttachmentName(raw);
  assert.equal(pretty("Cus_72_OTG_Projector"), "OTG projector");
  assert.equal(pretty("Cus_117_Historical_CrewStuff"), "Historical crew stuff");
  assert.equal(pretty(""), "");
  const names = new Map([[1186, "Modified Machine Gun"]]);
  assert.deepEqual(JSON.parse(JSON.stringify(api.attachmentLabel(1186, "Cus_215_LS_Machinegun", names))),
    { text: "Modified Machine Gun", tip: "Cus_215_LS_Machinegun" });
  assert.equal(api.attachmentLabel(1057, "Cus_72_OTG_Projector", names).text, "OTG projector");
});

test("camouflages with the same name are told apart by nation, then file", () => {
  const labels = api.camoLabels([
    { name: "Map Pattern", entry: "vehicles/russian/Camouflage/a1.dds" },
    { name: "Map Pattern", entry: "vehicles/german/Camouflage/b2.dds" },
    { name: "Map Pattern", entry: "vehicles/german/Camouflage/b3.dds" },
    { name: "Winter", entry: "vehicles/french/Camouflage/w.dds" },
  ]).map((l) => l.text);
  assert.deepEqual(labels, ["Map Pattern (USSR)", "Map Pattern (Germany, b2)", "Map Pattern (Germany, b3)", "Winter"]);
});

test("the Garage reminds about size labels left on enabled tanks only and links to single/bulk controls", () => {
  const tanks = [
    { key: "e50", vehicle_dir: "G73_E50_Ausf_M", enabled: true, mark_badges: true },
    { key: "amx", vehicle_dir: "F_AMX29", enabled: true, mark_badges: false },
    { key: "pz", vehicle_dir: "G01_Pz_IV", enabled: false, mark_badges: true },
  ];
  assert.deepEqual(api.sizeLabelReminderInfo([], facts, []), { text: "", action: null });
  assert.deepEqual(api.sizeLabelReminderInfo([tanks[2]], facts, [{ key: "pz", marked: true }]), { text: "", action: null });

  const one = api.sizeLabelReminderInfo(tanks, facts, []);
  assert.equal(one.text, "Size labels are still on for E 50 M.");
  assert.deepEqual(one.action, { key: "e50", target: "single", label: "Open Size labels" });

  const pendingRemoval = api.sizeLabelReminderInfo(
    [{ ...tanks[0], mark_badges: false }],
    facts,
    [{ key: "e50", marked: true }],
  );
  assert.equal(pendingRemoval.text, "Size labels are still in the game for E 50 M. Apply to game to remove them.");
  assert.equal(pendingRemoval.action, null);

  const many5 = ["A", "B", "C", "D", "E"].map((d) => ({ key: d, vehicle_dir: d, mark_badges: true }));
  assert.match(api.sizeLabelReminderInfo(many5, {}, []).text, /still on for A, B, C and 2 more\./);

  const many = api.sizeLabelReminderInfo(
    [{ ...tanks[0], mark_badges: true }, { ...tanks[1], mark_badges: true }],
    facts,
    [],
  );
  assert.equal(many.text, "Size labels are still on for E 50 M, Bélier.");
  assert.deepEqual(many.action, { key: "e50", target: "bulk", label: "Review Size labels" });

  // Camouflage size labels
  assert.deepEqual(
    api.sizeLabelReminderInfo([], facts, [], { enabled: true, mark_badges: true, marked: false }),
    { text: "Size labels are still on for Camouflages.", action: { key: "", target: "camos", label: "Open Camouflages" } },
  );
  assert.deepEqual(
    api.sizeLabelReminderInfo([], facts, [], { enabled: true, mark_badges: false, marked: true }),
    { text: "Size labels are still in the game for Camouflages. Apply to game to remove them.", action: null },
  );
  assert.deepEqual(
    api.sizeLabelReminderInfo([], facts, [], { enabled: false, mark_badges: true, marked: true }),
    { text: "", action: null },
  );
  assert.deepEqual(
    api.sizeLabelReminderInfo([tanks[0]], facts, [], { enabled: true, mark_badges: true, marked: false }),
    { text: "Size labels are still on for E 50 M, Camouflages.", action: { key: "e50", target: "bulk", label: "Review Size labels" } },
  );
});

test("equippedStyleSummary returns only verified style names and tracks unverified legacy entries", () => {
  assert.deepEqual(api.equippedStyleSummary(null), { styles: [], unverifiedCount: 0 });
  assert.deepEqual(
    api.equippedStyleSummary({
      styles: [
        { id: 1227, name: "Bag of Bones", name_verified: true, is_3d: false, models_set: "" },
        { id: 1227, name: "Bag of Bones", name_verified: true, is_3d: false, models_set: "" },
        { id: 1400, name: "Iron Guard", name_verified: true, is_3d: true, models_set: "G73_3Dst" },
        { id: 9999, name: "Small Repair Kit", name_verified: false, is_3d: false, models_set: "" },
        { id: 1368, name: "1368", is_3d: false, models_set: "" },
      ],
    }),
    {
      styles: [
        { name: "Bag of Bones", is3d: false, modelsSet: "" },
        { name: "Iron Guard", is3d: true, modelsSet: "G73_3Dst" },
      ],
      unverifiedCount: 1,
    },
  );
});

test("isRecentlyPlayed checks the 30-day window and rejects invalid timestamps", () => {
  const now = Date.UTC(2026, 11, 25);
  assert.equal(api.RECENT_PLAYED_DAYS, 30);
  assert.equal(api.isRecentlyPlayed(now - 5 * 86400000, now), true);
  assert.equal(api.isRecentlyPlayed(now - 30 * 86400000, now), true);
  assert.equal(api.isRecentlyPlayed(now - 31 * 86400000, now), false);
  assert.equal(api.isRecentlyPlayed(0, now), false);
  assert.equal(api.isRecentlyPlayed(null, now), false);
});
