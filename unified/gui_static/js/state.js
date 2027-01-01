export const $ = (id) => document.getElementById(id);

// The Lite edition has no garage and no texture upscaling. The server marks its page; CSS hides .full-only parts.
export const isLite = globalThis.document?.documentElement?.dataset?.edition === "lite";

export const PAGE_SIZE = 60;
export const MAX_LOG_LINES = 300;

export const state = {
  status: null,
  config: null,
  savedConfig: null,
  draft: null,
  configRevision: null,
  storage: null,
  diagnostics: null,
  staleVersions: null,
  unusedCache: null,
  availableModels: [],
  vehicleFacts: null,
  catalog: [],
  catalogLoaded: false,
  catalogPage: 1,
  catalogFilters: { nations: new Set(), tiers: new Set(), classes: new Set() },
  catalogGarageOnly: true,
  afterApplyRender: null, // the setup guide refreshes its hint here
  catalogPicked: new Map(), // Add tank: ticked tanks, kept across filters until added or cleared
  garage: null,
  accounts: null,
  accountsLoaded: false,
  automation: null,
  vehicleView: "mine",
  catalogReturnTo: "tanks",
  activeVehicle: "",
  vehicleTextures: {},
  camoCatalog: [],
  camoCatalogLoaded: false,
  camoCatalogError: "",
  camoSelection: new Set(),
  savedCamoSelection: null,
  camoScale: 4,
  savedCamoScale: 4,
  camoScaleOverride: null,
  savedCamoScaleOverride: null,
  savingAll: false,
  jobRunning: false,
  jobElapsedMs: undefined,
  jobs: [],
  activeBuild: null,
  drawerCollapsed: true,
  userSwitchedTab: false,
  page: "tanks",
  gameRunning: null, // unknown until /api/game-running has answered
  lastOutcome: null,
  verifiedCoreRepair: null,
  applying: false,
  setupRunning: false,
  restarting: false,
  eventSource: null,
  eventRevision: -1,
  replayLab: null,
  replayLoading: false,
  replayShown: 60,
  replayFilters: { tank: "", wins: false, ace: false, mine: false, sort: "newest" },
  replayOpening: "",
  favoriteVehicles: new Set(),
  declinedCustom: new Set(), // "att:<id>" and camo entries the player chose to leave at game quality
  recentPlayed: null,
  recentPlayedLoading: false,
  recentPlayedError: "",
  setup: null,
  setupError: "",
  setupNote: "",
  firstStart: false, // this session started with no game folder, missing parts or no tanks
  firstApplyShown: false,
  settingsSection: "game",
};


export function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

export function formatBytes(bytes) {
  if (bytes == null || Number.isNaN(Number(bytes))) return "—";
  const num = Number(bytes);
  if (num === 0) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB"];
  const i = Math.min(units.length - 1, Math.floor(Math.log(num) / Math.log(1024)));
  return `${(num / Math.pow(1024, i)).toFixed(i === 0 ? 0 : 1)} ${units[i]}`;
}

export function toast(message, kind = "ok") {
  const container = $("toastContainer");
  if (!container) return;
  const text = String(message ?? "");
  const key = `${kind}:${text}`;
  const existing = [...container.children].find((node) => node.dataset?.toastKey === key);
  if (existing) {
    const count = (Number(existing.dataset.toastCount) || 1) + 1;
    existing.dataset.toastCount = String(count);
    existing.textContent = `${text} (×${count})`;
    clearTimeout(existing._toastTimer);
    existing._toastTimer = setTimeout(() => existing.remove(), 4000);
    return;
  }
  const el = document.createElement("div");
  el.className = `toast ${kind}`;
  el.dataset.toastKey = key;
  el.dataset.toastCount = "1";
  el.textContent = text;
  container.appendChild(el);
  el._toastTimer = setTimeout(() => el.remove(), 4000);
}

export function debounce(fn, delayMs = 150) {
  let timer = null;
  return (...args) => {
    if (timer) clearTimeout(timer);
    timer = setTimeout(() => {
      timer = null;
      fn(...args);
    }, delayMs);
  };
}
