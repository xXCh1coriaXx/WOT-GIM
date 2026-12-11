"use strict";

// The Replays list: dates, filters, sorting and grouping by day. Pure functions (they need tanks.js for names),
// so the page code only draws what these return.

const WEEKDAYS = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];
const MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
  "November", "December"];
const MASTERY_TEXT = { 1: "3rd class", 2: "2nd class", 3: "1st class", 4: "Ace Tanker" };
const OUTCOME_TEXT = { win: "Victory", loss: "Defeat", draw: "Draw" };

// The replay's own time ("11.12.2026 00:52:58", local time), else the file's modified time. null when neither is known.
function replayDate(replay) {
  const m = /^(\d{2})\.(\d{2})\.(\d{4})\s+(\d{2}):(\d{2})(?::(\d{2}))?/.exec(String(replay?.date_time || "").trim());
  if (m) {
    const date = new Date(Number(m[3]), Number(m[2]) - 1, Number(m[1]), Number(m[4]), Number(m[5]), Number(m[6] || 0));
    if (!Number.isNaN(date.getTime())) return date;
  }
  const mtime = Number(replay?.mtime);
  return mtime > 0 ? new Date(mtime * 1000) : null;
}

const pad2 = (n) => String(n).padStart(2, "0");

function dayKey(date) {
  return `${date.getFullYear()}-${pad2(date.getMonth() + 1)}-${pad2(date.getDate())}`;
}

function timeText(date) {
  return date ? `${pad2(date.getHours())}:${pad2(date.getMinutes())}` : "";
}

// "Today", "Yesterday", "Monday 7 December" (with the year when it is not this year). Local dates.
function dayLabel(date, now) {
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  const day = new Date(date.getFullYear(), date.getMonth(), date.getDate());
  const days = Math.round((today - day) / 86400000);
  if (days === 0) return "Today";
  if (days === 1) return "Yesterday";
  const text = `${WEEKDAYS[day.getDay()]} ${day.getDate()} ${MONTHS[day.getMonth()]}`;
  return day.getFullYear() === today.getFullYear() ? text : `${text} ${day.getFullYear()}`;
}

function replayTank(replay, facts) {
  return tankInfo({
    vehicle_dir: replay.vehicle_dir, display_name: replay.vehicle_display_name, tier: replay.vehicle_tier,
    nation: replay.vehicle_nation,
  }, facts);
}

function replaySearchText(replay, facts) {
  return normalizeSearch([
    replayTank(replay, facts).name, replay.vehicle_display_name, replay.vehicle_dir, replay.map_display_name, replay.map_name,
    replay.battle_type_name, replay.filename, replay.date_time,
  ].filter(Boolean).join(" "));
}

// What the result column says. null when the battle has no result (not recorded to the end).
function resultInfo(replay) {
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

function formatThousands(n) {
  return String(Math.round(n)).replace(/\B(?=(\d{3})+(?!\d))/g, ",");
}

// The last number of a version changes with small updates that still play the replay.
function shortVersion(version) {
  return String(version || "").split(".").slice(0, 3).join(".");
}

// A note only when the replay was recorded in another game version than the installed one.
function versionNote(replay, gameVersion) {
  const recorded = shortVersion(replay.replay_version);
  const game = shortVersion(gameVersion);
  if (!recorded || !game || recorded === game) return "";
  return `Recorded in ${recorded}. Your game is ${game}, so it may not play correctly.`;
}

// Only when it isn't a random battle.
function modeNote(replay) {
  const name = replay.battle_type_name || "";
  return name && name !== "Random Battle" ? name : "";
}

// filters: {query, tank (vehicle_dir or ""), wins, ace, mine (Set of vehicle_dir or null for off)}
function filterReplays(replays, filters, facts) {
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
function sortReplays(replays, sort) {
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
function groupByDay(replays, now) {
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

// The tanks that occur in the replays, with counts, by name. Only these make the tank list.
function replayTankOptions(replays, facts) {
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
function usableReplayFilters(replays, myTanks) {
  return {
    wins: replays.some((r) => resultInfo(r)?.outcome === "win"),
    ace: replays.some((r) => r.result?.mastery === 4),
    mine: Boolean(myTanks?.size) && replays.some((r) => myTanks.has(r.vehicle_dir)),
    results: replays.some((r) => resultInfo(r)),
  };
}

function replayRowLabel(replay, facts) {
  const date = replayDate(replay);
  const result = resultInfo(replay);
  const stats = result ? [result.outcomeText, result.damage != null ? `${formatThousands(result.damage)} damage` : "",
    result.kills != null ? `${result.kills} ${result.kills === 1 ? "kill" : "kills"}` : "", result.mastery].filter(Boolean).join(", ") : "";
  return [replayTank(replay, facts).name, replay.map_display_name || replay.map_name || "", stats,
    date ? `${dayLabel(date, new Date())} ${timeText(date)}` : ""].filter(Boolean).join(", ");
}
