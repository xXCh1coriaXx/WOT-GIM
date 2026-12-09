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
  staleVersions: null,
  unusedCache: null,
  availableModels: [],
  catalog: [],
  catalogPage: 1,
  garage: null,
  vehicleView: "mine",
  activeVehicle: "",
  vehicleTextures: {},
  attachmentSaving: false,
  camoCatalog: [],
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
  drawerCollapsed: false,
  userSwitchedTab: false,
  restoringTab: false,
  restarting: false,
  eventSource: null,
  eventRevision: -1,
  replayLab: null,
  activeSceneId: "",
  replayNewSceneDraft: null,
  abCaptureA: null,
  abCaptureB: null,
  lastPopulatedSceneKey: null,
  setup: null,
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

// Bounded thumbnail concurrency queue for texture galleries
const MAX_THUMB_CONCURRENCY = 6;
let activeThumbs = 0;
const thumbQueue = [];

function pumpThumbQueue() {
  while (activeThumbs < MAX_THUMB_CONCURRENCY && thumbQueue.length > 0) {
    const { img, src } = thumbQueue.shift();
    if (!img.isConnected) continue;
    activeThumbs += 1;
    const done = () => {
      activeThumbs = Math.max(0, activeThumbs - 1);
      img.removeEventListener("load", done);
      img.removeEventListener("error", done);
      pumpThumbQueue();
    };
    img.addEventListener("load", done, { once: true });
    img.addEventListener("error", done, { once: true });
    img.src = src;
  }
}

function queueThumb(img, src) {
  if (!img || !src) return;
  img.loading = "lazy";
  img.decoding = "async";
  if (activeThumbs < MAX_THUMB_CONCURRENCY) {
    activeThumbs += 1;
    const done = () => {
      activeThumbs = Math.max(0, activeThumbs - 1);
      img.removeEventListener("load", done);
      img.removeEventListener("error", done);
      pumpThumbQueue();
    };
    img.addEventListener("load", done, { once: true });
    img.addEventListener("error", done, { once: true });
    img.src = src;
  } else {
    thumbQueue.push({ img, src });
  }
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

W.queueThumb = queueThumb;
W.debounce = debounce;
