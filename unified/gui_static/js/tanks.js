"use strict";

// Names, tiers, classes and flags of tanks, and the Add tank filters. The functions here are pure: the game's
// own facts (/api/vehicle-facts) come in as an argument, and everything falls back to what config or the
// catalogue already say, so a missing fact never leaves a tank without a name.

const ROMAN_TIERS = ["", "I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X", "XI"];

const CLASS_LABELS = {
  lightTank: "Light tank", mediumTank: "Medium tank", heavyTank: "Heavy tank", "AT-SPG": "Tank destroyer", SPG: "Artillery",
};
const CLASS_ORDER = ["lightTank", "mediumTank", "heavyTank", "AT-SPG", "SPG"];

const NATION_LABELS = {
  american: "USA", usa: "USA", british: "UK", uk: "UK", german: "Germany", germany: "Germany", russian: "USSR",
  ussr: "USSR", french: "France", france: "France", chinese: "China", china: "China", japan: "Japan",
  czech: "Czechoslovakia", sweden: "Sweden", poland: "Poland", italy: "Italy",
};

function romanTier(tier) {
  const n = Number(tier);
  return Number.isInteger(n) && n >= 1 && n < ROMAN_TIERS.length ? ROMAN_TIERS[n] : "";
}

function nationLabel(nation) {
  const key = String(nation || "").toLowerCase();
  return NATION_LABELS[key] || (key ? key[0].toUpperCase() + key.slice(1) : "");
}

// Lower case, no accents and no punctuation or spaces, so "AMX 29 Bélier", "belier" and "e50 ausf m" all match.
function normalizeSearch(text) {
  return String(text ?? "").normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase().replace(/[^a-z0-9]+/g, "");
}

// The one answer to "what is this tank called, and what is it?" for a config tank or a catalogue entry.
// `facts` is the /api/vehicle-facts object (or null while it loads).
function tankInfo(entry, facts) {
  const dir = String(entry?.vehicle_dir || "");
  const fact = (facts && facts[dir.toLowerCase()]) || null;
  const tier = Number(fact?.tier) || Number(entry?.tier) || 0;
  const fallback = entry?.display_name || dir || entry?.key || "Tank";
  return {
    name: fact?.name || fallback,
    short: fact?.short || fact?.name || fallback,
    tier,
    roman: romanTier(tier),
    cls: fact?.class || "",
    classLabel: CLASS_LABELS[fact?.class] || "",
    nation: entry?.nation || "",
  };
}

// Tier high to low, then name.
function compareTanks(a, b) {
  return (b.tier - a.tier) || a.name.localeCompare(b.name, undefined, { sensitivity: "base", numeric: true });
}

// One entry of the Add tank list: the catalogue entry plus what is known about it.
function describeCatalogEntry(entry, facts) {
  const info = tankInfo(entry, facts);
  const search = normalizeSearch(`${info.name} ${info.short} ${entry.display_name || ""} ${entry.vehicle_dir || ""}`);
  return { entry, info, search };
}

// filters: {query, nations:Set, tiers:Set, classes:Set, garageDirs:Set|null, onlyGarage:boolean}
// Without a search, tanks that have no tier (test and bot vehicles) are left out, and "only my garage" applies.
// A search looks in every tank.
function filterCatalog(described, filters) {
  const needle = normalizeSearch(filters.query);
  const picked = (set, value) => !set || !set.size || set.has(value);
  return described.filter(({ entry, info, search }) => {
    if (needle) return search.includes(needle) && picked(filters.nations, entry.nation)
      && picked(filters.tiers, info.tier) && picked(filters.classes, info.cls);
    if (!info.tier) return false;
    if (filters.onlyGarage && filters.garageDirs && !filters.garageDirs.has(entry.vehicle_dir)) return false;
    return picked(filters.nations, entry.nation) && picked(filters.tiers, info.tier) && picked(filters.classes, info.cls);
  }).sort((a, b) => compareTanks(a.info, b.info));
}
