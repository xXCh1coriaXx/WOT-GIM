import { normalizeSearch, tankInfo } from "./tanks.js";

// The Replays list: dates, filters, sorting and grouping by day. Pure functions (they need tanks.js for names),
// so the page code only draws what these return.

export const WEEKDAYS = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];
export const MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
  "November", "December"];
export const MASTERY_TEXT = { 1: "3rd class", 2: "2nd class", 3: "1st class", 4: "Ace Tanker" };
export const OUTCOME_TEXT = { win: "Victory", loss: "Defeat", draw: "Draw" };

// The replay's own time ("11.12.2026 00:52:58", local time), else the file's modified time. null when neither is known.
export function replayDate(replay) {
  const m = /^(\d{2})\.(\d{2})\.(\d{4})\s+(\d{2}):(\d{2})(?::(\d{2}))?/.exec(String(replay?.date_time || "").trim());
  if (m) {
    const date = new Date(Number(m[3]), Number(m[2]) - 1, Number(m[1]), Number(m[4]), Number(m[5]), Number(m[6] || 0));
    if (!Number.isNaN(date.getTime())) return date;
  }
  const mtime = Number(replay?.mtime);
  return mtime > 0 ? new Date(mtime * 1000) : null;
}

export const pad2 = (n) => String(n).padStart(2, "0");

export function dayKey(date) {
  return `${date.getFullYear()}-${pad2(date.getMonth() + 1)}-${pad2(date.getDate())}`;
}

export function timeText(date) {
  return date ? `${pad2(date.getHours())}:${pad2(date.getMinutes())}` : "";
}

// "Today", "Yesterday", "Monday 7 December" (with the year when it is not this year). Local dates.
export function dayLabel(date, now) {
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  const day = new Date(date.getFullYear(), date.getMonth(), date.getDate());
  const days = Math.round((today - day) / 86400000);
  if (days === 0) return "Today";
  if (days === 1) return "Yesterday";
  const text = `${WEEKDAYS[day.getDay()]} ${day.getDate()} ${MONTHS[day.getMonth()]}`;
  return day.getFullYear() === today.getFullYear() ? text : `${text} ${day.getFullYear()}`;
}

export function replayTank(replay, facts) {
  return tankInfo({
    vehicle_dir: replay.vehicle_dir, display_name: replay.vehicle_display_name, tier: replay.vehicle_tier,
    nation: replay.vehicle_nation,
  }, facts);
}

export function replaySearchText(replay, facts) {
  return normalizeSearch([
    replayTank(replay, facts).name, replay.vehicle_display_name, replay.vehicle_dir, replay.map_display_name, replay.map_name,
    replay.battle_type_name, replay.filename, replay.date_time,
  ].filter(Boolean).join(" "));
}

// What the result column says. null when the battle has no result (not recorded to the end).
export function resultInfo(replay) {
  const result = replay?.result;
  if (!result || !OUTCOME_TEXT[result.outcome]) return null;
  const damage = Number(result.damage);
  const kills = Number(result.kills);
  return {
    outcome: result.outcome,
    outcomeText: OUTCOME_TEXT[result.outcome],
    damage: Number.isFinite(damage) ? damage : null,
    kills: Number.isFinite(kills) ? kills : null,
    mastery: MASTERY_TEXT[result.mastery] || "",
  };
}

export function formatThousands(n) {
  return String(Math.round(n)).replace(/\B(?=(\d{3})+(?!\d))/g, ",");
}

// The last number of a version changes with small updates that still play the replay.
export function shortVersion(version) {
  return String(version || "").split(".").slice(0, 3).join(".");
}

// A note only when the replay was recorded in another game version than the installed one.
export function versionNote(replay, gameVersion) {
  const recorded = shortVersion(replay.replay_version);
  const game = shortVersion(gameVersion);
  if (!recorded || !game || recorded === game) return "";
  return `Recorded in ${recorded}. Your game is ${game}, so it may not play correctly.`;
}

// Only when it isn't a random battle.
export function modeNote(replay) {
  const name = replay.battle_type_name || "";
  return name && name !== "Random Battle" ? name : "";
}

// filters: {query, tank (vehicle_dir or ""), wins, ace, mine (Set of vehicle_dir or null for off)}
export function filterReplays(replays, filters, facts) {
  const needle = normalizeSearch(filters.query);
  return replays.filter((r) => {
    if (filters.tank && r.vehicle_dir !== filters.tank) return false;
    if (filters.wins && resultInfo(r)?.outcome !== "win") return false;
    if (filters.ace && r.result?.mastery !== 4) return false;
    if (filters.mine && !filters.mine.has(r.vehicle_dir)) return false;
    return !needle || replaySearchText(r, facts).includes(needle);
  });
}

// "newest" | "damage" | "kills". Replays without a date or result go last. Equal ones stay newest first.
export function sortReplays(replays, sort) {
  const time = (r) => replayDate(r)?.getTime() ?? -Infinity;
  const value = { damage: (r) => resultInfo(r)?.damage ?? -1, kills: (r) => resultInfo(r)?.kills ?? -1 }[sort];
  return [...replays].sort((a, b) => {
    if (value) {
      const diff = value(b) - value(a);
      if (diff) return diff;
    }
    return time(b) - time(a);
  });
}

// Groups an already sorted list into days, in order. Replays with no date at all form the last group.
export function groupByDay(replays, now) {
  const groups = [];
  const byKey = new Map();
  for (const replay of replays) {
    const date = replayDate(replay);
    const key = date ? dayKey(date) : "unknown";
    if (!byKey.has(key)) {
      const group = { key, label: date ? dayLabel(date, now) : "Date unknown", items: [] };
      byKey.set(key, group);
      groups.push(group);
    }
    byKey.get(key).items.push(replay);
  }
  return groups;
}

// Latest replay timestamp (ms) per lower-cased vehicle_dir, for Garage "Recently played" filtering/sorting.
export function latestPlayedByVehicle(replays) {
  const latest = new Map();
  for (const r of replays || []) {
    const dir = String(r?.vehicle_dir || "").trim().toLowerCase();
    if (!dir) continue;
    const ms = replayDate(r)?.getTime() ?? 0;
    if (ms > 0 && ms > (latest.get(dir) || 0)) latest.set(dir, ms);
  }
  return latest;
}

// The tanks that occur in the replays, with counts, by name. Only these make the tank list.
export function replayTankOptions(replays, facts) {
  const counts = new Map();
  for (const r of replays) {
    if (!r.vehicle_dir) continue;
    const entry = counts.get(r.vehicle_dir) || { dir: r.vehicle_dir, name: replayTank(r, facts).name, count: 0 };
    entry.count += 1;
    counts.set(r.vehicle_dir, entry);
  }
  return [...counts.values()].sort((a, b) => a.name.localeCompare(b.name, undefined, { sensitivity: "base", numeric: true }));
}

// Which filters can give any result at all. A filter nobody can use is left out of the toolbar.
export function usableReplayFilters(replays, myTanks) {
  return {
    wins: replays.some((r) => resultInfo(r)?.outcome === "win"),
    ace: replays.some((r) => r.result?.mastery === 4),
    mine: Boolean(myTanks?.size) && replays.some((r) => myTanks.has(r.vehicle_dir)),
    results: replays.some((r) => resultInfo(r)),
  };
}

export function replayRowLabel(replay, facts) {
  const date = replayDate(replay);
  const result = resultInfo(replay);
  const stats = result ? [result.outcomeText, result.damage != null ? `${formatThousands(result.damage)} damage` : "",
    result.kills != null ? `${result.kills} ${result.kills === 1 ? "kill" : "kills"}` : "", result.mastery].filter(Boolean).join(", ") : "";
  return [replayTank(replay, facts).name, replay.map_display_name || replay.map_name || "", stats,
    date ? `${dayLabel(date, new Date())} ${timeText(date)}` : ""].filter(Boolean).join(", ");
}

// The replay mode row: F10 frame capture, the FSR 4.1 test (only with the lab) and whether either loads the
// player's mods. Pure, so the rules are testable. Both modes can be on together when the lab has its capture
// build (fsr.capture); otherwise F10 wins, as only that proxy can load RenderDoc.
export function replayModeView({ fsr, renderdoc, f10 = false, fsrOn = false, mods = true, jobRunning = false,
  gameRunning = false } = {}) {
  const fsrShown = Boolean(fsr?.installed);
  const fsrUsable = fsrShown && Boolean(fsr.available);
  const together = fsrUsable && Boolean(fsr.capture);
  const f10Usable = renderdoc !== false;
  const f10On = f10Usable && f10;
  const view = {
    fsrHidden: !fsrShown, fsrDisabled: !fsrUsable, fsrOn: fsrUsable && fsrOn && (!f10On || together),
    f10Disabled: !f10Usable, f10On, modsHidden: true, mods, note: "",
  };
  view.modsHidden = !(view.fsrOn || view.f10On);
  const withMods = mods ? "with your mods" : "without mods";
  const pressF10 = "Pause, click inside the game and press F10.";
  if (gameRunning) view.note = "Close World of Tanks first.";
  else if (view.fsrOn && jobRunning) view.note = "Wait for the current task to finish.";
  else if (view.fsrOn) {
    view.note = `Select a battle and play it with FSR 4.1 ${withMods}, in the lab's own copy of the game. `
      + (view.f10On ? pressF10 : "2.4.2 replays only.");
  } else if (view.f10On) view.note = `Use Play replay to launch ${withMods}. ${pressF10}`;
  else if (fsrShown && !fsrUsable) view.note = fsr.reason || "The FSR 4.1 lab didn't pass its checks.";
  else if (!f10Usable) view.note = "Saving frames needs RenderDoc. Choose Download RenderDoc here, then turn on F10 again.";
  else if (fsrShown && !together) {
    view.note = `One at a time: FSR replays can't save F10 frames. ${fsr.capture_reason || ""}`.trim();
  } else view.note = fsrShown ? "Test tools. Turn both on to save F10 frames in an FSR replay." : "";
  return view;
}
