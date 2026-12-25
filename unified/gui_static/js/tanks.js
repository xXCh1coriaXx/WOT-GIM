// Names, tiers, classes and flags of tanks, and the Add tank filters. The functions here are pure: the game's
// own facts (/api/vehicle-facts) come in as an argument, and everything falls back to what config or the
// catalogue already say, so a missing fact never leaves a tank without a name.

export const ROMAN_TIERS = ["", "I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X", "XI"];

export const CLASS_LABELS = {
  lightTank: "Light tank", mediumTank: "Medium tank", heavyTank: "Heavy tank", "AT-SPG": "Tank destroyer", SPG: "Artillery",
};
export const CLASS_ORDER = ["lightTank", "mediumTank", "heavyTank", "AT-SPG", "SPG"];

export const NATION_LABELS = {
  american: "USA", usa: "USA", british: "UK", uk: "UK", german: "Germany", germany: "Germany", russian: "USSR",
  ussr: "USSR", french: "France", france: "France", chinese: "China", china: "China", japan: "Japan",
  czech: "Czechoslovakia", sweden: "Sweden", poland: "Poland", italy: "Italy",
};

export function romanTier(tier) {
  const n = Number(tier);
  return Number.isInteger(n) && n >= 1 && n < ROMAN_TIERS.length ? ROMAN_TIERS[n] : "";
}

export function nationLabel(nation) {
  const key = String(nation || "").toLowerCase();
  return NATION_LABELS[key] || (key ? key[0].toUpperCase() + key.slice(1) : "");
}

// Lower case, no accents and no punctuation or spaces, so "AMX 29 Bélier", "belier" and "e50 ausf m" all match.
export function normalizeSearch(text) {
  return String(text ?? "").normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase().replace(/[^a-z0-9]+/g, "");
}

// The one answer to "what is this tank called, and what is it?" for a config tank or a catalogue entry.
// `facts` is the /api/vehicle-facts object (or null while it loads).
export function tankInfo(entry, facts) {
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

// Size labels are for checking textures; an enabled tank or camouflage package that keeps them shows them in battle too.
export function sizeLabelReminderInfo(tanks, facts, statusTanks = null, camos = null) {
  const statusList = Array.isArray(statusTanks) ? statusTanks : Object.values(statusTanks || {});
  const statusByKey = new Map(statusList.map((item) => [item.key, item]));
  const enabled = (tanks || [])
    .filter((t) => t.enabled !== false)
    .map((t) => ({ t, info: tankInfo(t, facts) }))
    .sort((a, b) => compareTanks(a.info, b.info));

  const active = enabled.filter(({ t }) => Boolean(t.mark_badges));
  const removing = enabled.filter(({ t }) => !t.mark_badges && Boolean(statusByKey.get(t.key)?.marked));
  const camoEnabled = Boolean(camos && camos.enabled !== false);
  const camoActive = Boolean(camoEnabled && camos.mark_badges);
  const camoRemoving = Boolean(camoEnabled && !camos.mark_badges && camos.marked);

  const activeNames = [...active.map(({ info }) => info.short), ...(camoActive ? ["Camouflages"] : [])];
  const removingNames = [...removing.map(({ info }) => info.short), ...(camoRemoving ? ["Camouflages"] : [])];
  const shortList = (names) => (names.length > 3 ? `${names.slice(0, 3).join(", ")} and ${names.length - 3} more` : names.join(", "));
  const pendingNote = removingNames.length ? ` Pending removal for ${shortList(removingNames)} on Apply.` : "";

  if (activeNames.length === 1) {
    if (active.length === 1) {
      return {
        text: `Size labels are still on for ${active[0].info.short}.${pendingNote}`,
        action: { key: active[0].t.key, target: "single", label: "Open Size labels" },
      };
    }
    return {
      text: `Size labels are still on for Camouflages.${pendingNote}`,
      action: { key: "", target: "camos", label: "Open Camouflages" },
    };
  }
  if (activeNames.length > 1) {
    return {
      text: `Size labels are still on for ${shortList(activeNames)}.${pendingNote}`,
      action: { key: active[0].t.key, target: "bulk", label: "Review Size labels" },
    };
  }
  if (removingNames.length) {
    return {
      text: `Size labels are still in the game for ${shortList(removingNames)}. Apply to game to remove them.`,
      action: null,
    };
  }
  return { text: "", action: null };
}

// Tier high to low, then name.
const tankNames = new Intl.Collator(undefined, { sensitivity: "base", numeric: true });

export function compareTanks(a, b) {
  return (b.tier - a.tier) || tankNames.compare(a.name, b.name);
}

// One entry of the Add tank list: the catalogue entry plus what is known about it.
export function describeCatalogEntry(entry, facts) {
  const info = tankInfo(entry, facts);
  const search = normalizeSearch(`${info.name} ${info.short} ${entry.display_name || ""} ${entry.vehicle_dir || ""}`);
  return { entry, info, search };
}

// filters: {query, nations:Set, tiers:Set, classes:Set, garageDirs:Set|null, onlyGarage:boolean}
// Without a search, tanks that have no tier (test and bot vehicles) are left out, and "only my garage" applies.
// A search looks in every tank.
export function filterCatalog(described, filters) {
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

// "Cus_72_OTG_Projector" -> "OTG projector". Used only when the game's own name for an attachment is not known.
export function prettyAttachmentName(raw) {
  const words = String(raw ?? "").replace(/^Cus_\d+_/i, "").replace(/([a-z])([A-Z])/g, "$1_$2").split(/[_\s]+/).filter(Boolean);
  if (!words.length) return String(raw ?? "");
  const text = words.map((w) => (w === w.toUpperCase() ? w : w.toLowerCase())).join(" ");
  return text[0].toUpperCase() + text.slice(1);
}

// The name of an attachment: the garage's own name when the garage data knows it, else a readable one.
// `garageNames` maps id -> name.
export function attachmentLabel(id, rawName, garageNames) {
  const known = garageNames?.get?.(id);
  return { text: known || prettyAttachmentName(rawName || `Attachment ${id}`), tip: rawName || String(id) };
}

// Camouflages share names ("Map Pattern"). Within one list, repeated names get their nation, and then the file name.
// items: [{name, entry}] with entry like vehicles/russian/Camouflage/sh_st1.dds. Returns [{text, tip}] in the same order.
export function camoLabels(items) {
  const parts = items.map((item) => {
    const path = String(item.entry || "").split("/");
    return { nation: nationLabel(path[1] || ""), stem: (path.at(-1) || "").replace(/\.dds$/i, "") };
  });
  const count = (key) => {
    const seen = new Map();
    items.forEach((item, i) => seen.set(key(item, i), (seen.get(key(item, i)) || 0) + 1));
    return (item, i) => seen.get(key(item, i));
  };
  const byName = count((item) => item.name);
  const byNameNation = count((item, i) => `${item.name}|${parts[i].nation}`);
  return items.map((item, i) => {
    let text = item.name || parts[i].stem;
    if (byName(item, i) > 1) {
      text += ` (${parts[i].nation || "?"}${byNameNation(item, i) > 1 ? `, ${parts[i].stem}` : ""})`;
    }
    return { text, tip: `${parts[i].stem}${parts[i].nation ? ` · ${parts[i].nation}` : ""}` };
  });
}

export const RECENT_PLAYED_DAYS = 30;

export function isRecentlyPlayed(timestampMs, nowMs = Date.now(), days = RECENT_PLAYED_DAYS) {
  const ts = Number(timestampMs);
  if (!Number.isFinite(ts) || ts <= 0) return false;
  return nowMs - ts <= days * 86400000;
}

// Verified equipped style names from /api/garage (legacy snapshots without catalog match stay unverified).
export function equippedStyleSummary(garageVeh) {
  const styles = [];
  const seen = new Set();
  let unverifiedCount = 0;
  for (const st of garageVeh?.styles || []) {
    if (!st || typeof st !== "object") continue;
    const rawName = String(st.name || "").trim();
    const modelsSet = String(st.models_set || "").trim();
    const is3d = Boolean(st.is_3d || modelsSet);
    if (st.name_verified === true && rawName) {
      const key = `${rawName.toLowerCase()}|${is3d ? 1 : 0}`;
      if (!seen.has(key)) {
        seen.add(key);
        styles.push({ name: rawName, is3d, modelsSet });
      }
    } else if (st.name_verified === false || !rawName) {
      unverifiedCount += 1;
    } else if (rawName && !/^\d+$/.test(rawName)) {
      // Backwards-compatible fallback for tests/fixtures that omit name_verified.
      const key = `${rawName.toLowerCase()}|${is3d ? 1 : 0}`;
      if (!seen.has(key)) {
        seen.add(key);
        styles.push({ name: rawName, is3d, modelsSet });
      }
    }
  }
  return { styles, unverifiedCount };
}

// What the tank page controls do to a draft tank. "Default" is the absence of a value, so choosing it deletes the
// key: the resolved number is never written back.
export const TANK_EDITS = {
  quality: (tank, value) => { if (value) tank.am_scale = Number(value); else delete tank.am_scale; },
  surface: (tank, value) => { if (value) tank.anm_scale = Number(value); else delete tank.anm_scale; },
  enabled: (tank, on) => { tank.enabled = on; },
  chassis: (tank, on) => { tank.include_chassis = on; },
  labels: (tank, on) => { tank.mark_badges = on; },
  skinChassis: (tank, skin, on) => {
    const next = new Set(tank.include_skins_chassis || []);
    if (on) next.add(skin); else next.delete(skin);
    tank.include_skins_chassis = [...next].sort();
  },
};
