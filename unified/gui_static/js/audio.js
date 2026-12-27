import { $, state, toast } from "./state.js";
import { apiFetch } from "./api.js";

// Web Audio module:
// - Optional background music (the game's Garage ambience) defaults OFF and plays on every page
// - Volume & master mute persisted in gui_state.json (never touches config.json)

export const DEFAULT_AUDIO_PREFS = Object.freeze({
  muted: false,
  ambience: false,
  ambience_volume: 0.2,
});

let audioPrefs = { ...DEFAULT_AUDIO_PREFS };
let ctx = null;
let ambienceSource = null;
let ambienceGain = null;
let ambienceLoading = false;
let ambienceStopTimer = null;
let ambienceStartedAt = 0;
let ambienceOffset = 0; // where the track was when it faded out
let pendingResume = null;
const RESUME_KEY = "wotgim_ambience_resume";
const RESUME_MAX_AGE_MS = 120000;
const GAME_AUDIO_RETRY_COOLDOWN_MS = 30000;
const gameBuffers = new Map();
const gameAudioRetryAfter = new Map();
let saveTimer = null;

function clamp01(v, fallback) {
  const n = Number(v);
  return Number.isFinite(n) ? Math.min(1, Math.max(0, Math.round(n * 100) / 100)) : fallback;
}

export function normalizeAudioPrefs(raw) {
  const r = raw && typeof raw === "object" ? raw : {};
  return {
    muted: Boolean(r.muted ?? DEFAULT_AUDIO_PREFS.muted),
    ambience: Boolean(r.ambience ?? DEFAULT_AUDIO_PREFS.ambience),
    ambience_volume: clamp01(r.ambience_volume, DEFAULT_AUDIO_PREFS.ambience_volume),
  };
}

function ensureContext() {
  if (typeof window === "undefined") return null;
  const AudioCtx = window.AudioContext || window.webkitAudioContext;
  if (!AudioCtx) return null;
  if (!ctx) {
    try {
      ctx = new AudioCtx();
    } catch {
      return null;
    }
  }
  if (ctx.state === "suspended") {
    ctx.resume().catch(() => {});
  }
  return ctx;
}

async function loadGameBuffer(kind) {
  if (gameBuffers.has(kind)) return gameBuffers.get(kind);
  if ((gameAudioRetryAfter.get(kind) || 0) > Date.now()) return null;
  const ac = ensureContext();
  if (!ac || typeof fetch !== "function") return null;
  const promise = fetch(`/api/game-audio?kind=${encodeURIComponent(kind)}`, { cache: "default" })
    .then((res) => (res.status === 200 ? res.arrayBuffer() : null) /* 204: not installed */)
    .then((buf) => (buf ? ac.decodeAudioData(buf) : null))
    .then((decoded) => {
      if (decoded) {
        gameAudioRetryAfter.delete(kind);
        return decoded;
      }
      gameBuffers.delete(kind);
      gameAudioRetryAfter.set(kind, Date.now() + GAME_AUDIO_RETRY_COOLDOWN_MS);
      return null;
    })
    .catch(() => {
      gameBuffers.delete(kind);
      gameAudioRetryAfter.set(kind, Date.now() + GAME_AUDIO_RETRY_COOLDOWN_MS);
      return null;
    });
  gameBuffers.set(kind, promise);
  return promise;
}

function saveAmbienceResume() {
  if (typeof sessionStorage === "undefined" || !audioPrefs.ambience || audioPrefs.muted) return;
  let offset = ambienceOffset;
  if (ambienceSource && ctx && ambienceSource.buffer && ambienceSource.buffer.duration > 0) {
    offset = (ctx.currentTime - ambienceStartedAt) % ambienceSource.buffer.duration;
  }
  if (!Number.isFinite(offset) || offset < 0) return;
  try {
    sessionStorage.setItem(RESUME_KEY, JSON.stringify({ offset, savedAt: Date.now() }));
  } catch {
    // ignore storage errors
  }
}

function loadAmbienceResume() {
  if (typeof sessionStorage === "undefined") return null;
  try {
    const raw = sessionStorage.getItem(RESUME_KEY);
    sessionStorage.removeItem(RESUME_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw);
    const offset = Number(parsed?.offset);
    const savedAt = Number(parsed?.savedAt);
    if (!Number.isFinite(offset) || offset < 0 || !Number.isFinite(savedAt)) return null;
    if (Date.now() - savedAt > RESUME_MAX_AGE_MS) return null;
    return { offset, savedAt };
  } catch {
    return null;
  }
}

// The app is in front (or reloading) and neither the game nor a replay is running or starting.
function ambienceSilenced() {
  if (state.gameRunning === true || Boolean(state.replayOpening)) return true;
  if (state.restarting) return false;
  return document.hidden || !document.hasFocus();
}

// Plays on every page; the settings and ambienceSilenced() stop it.
export function shouldPlayAmbience(prefs, silenced) {
  return Boolean(prefs && !prefs.muted && prefs.ambience && prefs.ambience_volume > 0 && !silenced);
}

function teardownAmbience() {
  if (ambienceSource) {
    if (ctx && ambienceSource.buffer) ambienceOffset = (ctx.currentTime - ambienceStartedAt) % ambienceSource.buffer.duration;
    try { ambienceSource.stop(); } catch { /* ignore */ }
    try { ambienceSource.disconnect(); } catch { /* ignore */ }
    ambienceSource = null;
  }
  if (ambienceGain) {
    try { ambienceGain.disconnect(); } catch { /* ignore */ }
    ambienceGain = null;
  }
}

function stopAmbience() {
  clearTimeout(ambienceStopTimer);
  ambienceStopTimer = null;
  if (!ambienceSource || !ambienceGain || !ctx) {
    teardownAmbience();
    return;
  }
  try {
    ambienceGain.gain.setTargetAtTime(0.0001, ctx.currentTime, 0.3);
    ambienceStopTimer = setTimeout(teardownAmbience, 1500);
  } catch {
    teardownAmbience();
  }
}

export function syncAmbience() {
  if (!shouldPlayAmbience(audioPrefs, ambienceSilenced())) {
    stopAmbience();
    return false;
  }
  const ac = ensureContext();
  if (!ac) return false;
  clearTimeout(ambienceStopTimer);
  ambienceStopTimer = null;
  const targetVol = Math.min(1, Math.max(0, audioPrefs.ambience_volume)) * 0.45;
  if (ambienceSource && ambienceGain) {
    try {
      ambienceGain.gain.setTargetAtTime(targetVol, ac.currentTime, 0.15);
    } catch {
      // ignore
    }
    return true;
  }
  if (ambienceLoading) return true;
  ambienceLoading = true;
  loadGameBuffer("ambience").then((decoded) => {
    ambienceLoading = false;
    if (!decoded) return;
    if (!shouldPlayAmbience(audioPrefs, ambienceSilenced()) || ambienceSource) return;
    try {
      const src = ac.createBufferSource();
      const gain = ac.createGain();
      src.buffer = decoded;
      src.loop = true;
      gain.gain.setValueAtTime(0.0001, ac.currentTime);
      gain.gain.setTargetAtTime(Math.min(1, Math.max(0, audioPrefs.ambience_volume)) * 0.45, ac.currentTime, 0.35);
      src.connect(gain);
      gain.connect(ac.destination);
      if (pendingResume && decoded.duration > 0) {
        const elapsed = Math.max(0, (Date.now() - pendingResume.savedAt) / 1000);
        ambienceOffset = (pendingResume.offset + elapsed) % decoded.duration;
        pendingResume = null;
      }
      src.start(0, ambienceOffset);
      ambienceStartedAt = ac.currentTime - ambienceOffset;
      ambienceSource = src;
      ambienceGain = gain;
    } catch {
      // ignore playback error
    }
  });
  return true;
}

function scheduleSave() {
  clearTimeout(saveTimer);
  saveTimer = setTimeout(async () => {
    try {
      await apiFetch("/api/ui-state", { method: "POST", body: { audio: audioPrefs } });
    } catch {
      toast("Audio settings apply for this session only.", "warn");
    }
  }, 180);
}

export function renderAudioControls() {
  const setChecked = (id, val) => { const el = $(id); if (el) el.checked = Boolean(val); };
  const setRange = (id, outId, val) => {
    const el = $(id);
    if (el) el.value = String(Math.round(val * 100));
    const out = $(outId);
    if (out) out.textContent = `${Math.round(val * 100)}%`;
  };
  setChecked("cfgAudioMuted", audioPrefs.muted);
  setChecked("cfgAudioAmbience", audioPrefs.ambience);
  setRange("cfgAudioAmbienceVol", "cfgAudioAmbienceVolVal", audioPrefs.ambience_volume);
  const disabled = audioPrefs.muted;
  for (const id of ["cfgAudioAmbience", "cfgAudioAmbienceVol"]) {
    const el = $(id);
    if (el) el.disabled = disabled;
  }
}

export function bindAudio(initialRaw) {
  audioPrefs = normalizeAudioPrefs(initialRaw);
  pendingResume = loadAmbienceResume();
  renderAudioControls();

  const update = (patch) => {
    audioPrefs = normalizeAudioPrefs({ ...audioPrefs, ...patch });
    renderAudioControls();
    syncAmbience();
    scheduleSave();
  };

  $("cfgAudioMuted")?.addEventListener("change", (e) => update({ muted: e.target.checked }));
  $("cfgAudioAmbience")?.addEventListener("change", (e) => update({ ambience: e.target.checked }));
  $("cfgAudioAmbienceVol")?.addEventListener("input", (e) => update({ ambience_volume: Number(e.target.value) / 100 }));

  // Resume background music on the first user gesture if autoplay was blocked.
  document.addEventListener("click", () => {
    if (audioPrefs.ambience) syncAmbience();
  });
  document.addEventListener("visibilitychange", () => syncAmbience());
  window.addEventListener("focus", () => syncAmbience());
  window.addEventListener("blur", () => syncAmbience());
  window.addEventListener("pagehide", saveAmbienceResume);
}
