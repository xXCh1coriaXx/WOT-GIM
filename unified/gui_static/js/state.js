"use strict";

const W = (window.WotGim = window.WotGim || {});
const $ = (id) => document.getElementById(id);

const PAGE_SIZE = 60;
const MAX_LOG_LINES = 300;
const SETUP_STATE = {
  ok: ["OK", "pill-green"],
  action: ["Recommended", "pill-amber"],
  optional: ["Optional", "pill-neutral"],
  warning: ["Attention", "pill-red"],
  info: ["Info", "pill-neutral"],
};

const state = (W.state = {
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
  catalogShown: PAGE_SIZE,
  catalogFilters: { nations: new Set(), tiers: new Set(), classes: new Set() },
  catalogGarageOnly: true,
  garage: null,
  vehicleView: "mine",
  activeVehicle: "",
  vehicleTextures: {},
  attachmentSaving: false,
  camoCatalog: [],
  camoCatalogLoaded: false,
  camoSelection: new Set(),
  savedCamoSelection: null,
  camoScale: 4,
  savedCamoScale: 4,
  camoScaleOverride: null,
  savedCamoScaleOverride: null,
  camoSaving: false,
  savingAll: false,
  jobRunning: false,
  jobs: [],
  activeBuild: null,
  drawerCollapsed: true,
  userSwitchedTab: false,
  page: "tanks",
  gameRunning: null, // unknown until /api/game-running has answered
  lastOutcome: null,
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
  setup: null,
  setupError: "",
  setupNote: "",
  firstStart: false, // this session started with no game folder, missing parts or no tanks
  firstApplyShown: false,
  settingsSection: "game",
});

let refreshStatusTimer = null;
let refreshStorageTimer = null;
let saveInFlight = null;
let lastReportedDirty = false;
let camoLoadPromise = null;
let camoLoadGeneration = 0;
let camoGeneration = 0;

function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function formatBytes(bytes) {
  if (bytes == null || Number.isNaN(Number(bytes))) return "—";
  const num = Number(bytes);
  if (num === 0) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB"];
  const i = Math.min(units.length - 1, Math.floor(Math.log(num) / Math.log(1024)));
  return `${(num / Math.pow(1024, i)).toFixed(i === 0 ? 0 : 1)} ${units[i]}`;
}

function toast(message, kind = "ok") {
  const el = document.createElement("div");
  el.className = `toast ${kind}`;
  el.textContent = message;
  const container = $("toastContainer");
  if (container) container.appendChild(el);
  setTimeout(() => el.remove(), 4000);
}

function debounce(fn, delayMs = 150) {
  let timer = null;
  return (...args) => {
    if (timer) clearTimeout(timer);
    timer = setTimeout(() => {
      timer = null;
      fn(...args);
    }, delayMs);
  };
}

W.debounce = debounce;
