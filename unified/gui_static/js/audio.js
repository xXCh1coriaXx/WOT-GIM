import { $, toast } from "./state.js";
import { apiFetch } from "./api.js";

// Checkpoint 4 Web Audio module:
// - Subtle mechanical interaction sounds & notifications default ON
// - Optional background music (the game's Garage ambience) defaults OFF and plays on every page
// - Independent volumes & master mute persisted in gui_state.json (never touches config.json)
// - Quiet on scrolling, typing, and hover; rate-limited to avoid noisy repetition.

export const DEFAULT_AUDIO_PREFS = Object.freeze({
  muted: false,
  sfx: true,
  notifications: true,
  ambience: false,
  sfx_volume: 0.35,
  notification_volume: 0.45,
  ambience_volume: 0.2,
});

const SFX_COOLDOWN_MS = 65;
let audioPrefs = { ...DEFAULT_AUDIO_PREFS };
let ctx = null;
let lastSfxAt = 0;
let ambienceSource = null;
let ambienceGain = null;
let ambienceLoading = false;
let ambienceStopTimer = null;
let noiseBuffer = null;
const GAME_AUDIO_RETRY_COOLDOWN_MS = 30000;
const gameBuffers = new Map();
const decodedGameBuffers = new Map();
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
    sfx: r.sfx !== false,
    notifications: r.notifications !== false,
    ambience: Boolean(r.ambience ?? DEFAULT_AUDIO_PREFS.ambience),
    sfx_volume: clamp01(r.sfx_volume, DEFAULT_AUDIO_PREFS.sfx_volume),
    notification_volume: clamp01(r.notification_volume, DEFAULT_AUDIO_PREFS.notification_volume),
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

export function shouldPlaySfx(prefs = audioPrefs, now = Date.now(), last = lastSfxAt) {
  if (!prefs || prefs.muted || !prefs.sfx || prefs.sfx_volume <= 0) return false;
  return now - last >= SFX_COOLDOWN_MS;
}

export function shouldPlayNotification(prefs = audioPrefs) {
  return Boolean(prefs && !prefs.muted && prefs.notifications && prefs.notification_volume > 0);
}

function getNoiseBuffer(ac) {
  if (noiseBuffer && noiseBuffer.sampleRate === ac.sampleRate) return noiseBuffer;
  const len = Math.max(1, Math.floor(ac.sampleRate * 0.025));
  const buf = ac.createBuffer(1, len, ac.sampleRate);
  const data = buf.getChannelData(0);
  for (let i = 0; i < len; i += 1) {
    data[i] = (Math.random() * 2 - 1) * Math.exp(-i / (len * 0.28));
  }
  noiseBuffer = buf;
  return buf;
}

async function loadGameBuffer(kind) {
  if (decodedGameBuffers.has(kind)) return decodedGameBuffers.get(kind);
  if (gameBuffers.has(kind)) return gameBuffers.get(kind);
  if ((gameAudioRetryAfter.get(kind) || 0) > Date.now()) return null;
  const ac = ensureContext();
  if (!ac || typeof fetch !== "function") return null;
  const promise = fetch(`/api/game-audio?kind=${encodeURIComponent(kind)}`, { cache: "default" })
    .then((res) => (res.status === 200 ? res.arrayBuffer() : null) /* 204: not installed */)
    .then((buf) => (buf ? ac.decodeAudioData(buf) : null))
    .then((decoded) => {
      if (decoded) {
        decodedGameBuffers.set(kind, decoded);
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

function playDecodedBuffer(ac, decoded, volume) {
  try {
    const src = ac.createBufferSource();
    const gain = ac.createGain();
    src.buffer = decoded;
    gain.gain.setValueAtTime(Math.min(1, Math.max(0, volume)), ac.currentTime);
    src.connect(gain);
    gain.connect(ac.destination);
    src.start();
    return true;
  } catch {
    return false;
  }
}

function playGameBuffer(kind, volume) {
  const ac = ensureContext();
  if (!ac) return false;
  const ready = decodedGameBuffers.get(kind);
  if (ready) return playDecodedBuffer(ac, ready, volume);
  loadGameBuffer(kind).then((decoded) => {
    if (!decoded) return;
    playDecodedBuffer(ac, decoded, volume);
  });
  return true;
}

export function playMechanicalClick(kind = "click") {
  const now = Date.now();
  if (!shouldPlaySfx(audioPrefs, now, lastSfxAt)) return false;
  lastSfxAt = now;
  const ac = ensureContext();
  if (!ac) return false;
  const mapped = kind === "toggle" ? "toggle" : "click";
  const ready = decodedGameBuffers.get(mapped);
  if (ready) {
    return playDecodedBuffer(ac, ready, audioPrefs.sfx_volume);
  }
  // Warm up game audio in the background for subsequent clicks without doubling this one.
  loadGameBuffer(mapped);
  try {
    const t = ac.currentTime;
    const src = ac.createBufferSource();
    src.buffer = getNoiseBuffer(ac);
    const bp = ac.createBiquadFilter();
    bp.type = "bandpass";
    bp.frequency.setValueAtTime(kind === "toggle" ? 1600 : 1200, t);
    bp.Q.setValueAtTime(2.2, t);
    const nGain = ac.createGain();
    nGain.gain.setValueAtTime(Math.min(0.035, audioPrefs.sfx_volume * 0.035), t);
    nGain.gain.exponentialRampToValueAtTime(0.0001, t + 0.018);
    src.connect(bp);
    bp.connect(nGain);
    nGain.connect(ac.destination);
    src.start(t);
    src.stop(t + 0.02);
    return true;
  } catch {
    return false;
  }
}

export function playNotificationChime(level = "ok") {
  if (!shouldPlayNotification(audioPrefs)) return false;
  const ac = ensureContext();
  if (!ac) return false;
  loadGameBuffer("notify").then((decoded) => {
    if (decoded) playGameBuffer("notify", audioPrefs.notification_volume);
    else playSynthChime(ac, level);
  });
  return true;
}

// The built-in two-note chime, for when there is no sound file.
function playSynthChime(ac, level) {
  try {
    const t = ac.currentTime;
    const freqs = level === "err" ? [320, 240] : level === "warn" ? [420, 350] : [440, 587.33];
    const peak = Math.min(0.18, audioPrefs.notification_volume * 0.16);
    freqs.forEach((f, idx) => {
      const osc = ac.createOscillator();
      const gain = ac.createGain();
      osc.type = "sine";
      const start = t + idx * 0.085;
      osc.frequency.setValueAtTime(f, start);
      gain.gain.setValueAtTime(0.0001, start);
      gain.gain.linearRampToValueAtTime(peak, start + 0.015);
      gain.gain.exponentialRampToValueAtTime(0.0001, start + 0.22);
      osc.connect(gain);
      gain.connect(ac.destination);
      osc.start(start);
      osc.stop(start + 0.25);
    });
  } catch {
    // ignore playback error
  }
}

// Plays on every page; only the settings and a hidden window (minimised, tray) stop it.
export function shouldPlayAmbience(prefs, hidden) {
  return Boolean(prefs && !prefs.muted && prefs.ambience && prefs.ambience_volume > 0 && !hidden);
}

function teardownAmbience() {
  if (ambienceSource) {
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
    ambienceGain.gain.setTargetAtTime(0.0001, ctx.currentTime, 0.06);
    ambienceStopTimer = setTimeout(teardownAmbience, 240);
  } catch {
    teardownAmbience();
  }
}

export function syncAmbience() {
  if (!shouldPlayAmbience(audioPrefs, document.hidden)) {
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
    if (!shouldPlayAmbience(audioPrefs, document.hidden) || ambienceSource) return;
    try {
      const src = ac.createBufferSource();
      const gain = ac.createGain();
      src.buffer = decoded;
      src.loop = true;
      gain.gain.setValueAtTime(0.0001, ac.currentTime);
      gain.gain.setTargetAtTime(Math.min(1, Math.max(0, audioPrefs.ambience_volume)) * 0.45, ac.currentTime, 0.35);
      src.connect(gain);
      gain.connect(ac.destination);
      src.start();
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
  setChecked("cfgAudioSfx", audioPrefs.sfx);
  setChecked("cfgAudioNotifs", audioPrefs.notifications);
  setChecked("cfgAudioAmbience", audioPrefs.ambience);
  setRange("cfgAudioSfxVol", "cfgAudioSfxVolVal", audioPrefs.sfx_volume);
  setRange("cfgAudioNotifVol", "cfgAudioNotifVolVal", audioPrefs.notification_volume);
  setRange("cfgAudioAmbienceVol", "cfgAudioAmbienceVolVal", audioPrefs.ambience_volume);
  const disabled = audioPrefs.muted;
  for (const id of ["cfgAudioSfx", "cfgAudioNotifs", "cfgAudioAmbience", "cfgAudioSfxVol", "cfgAudioNotifVol", "cfgAudioAmbienceVol"]) {
    const el = $(id);
    if (el) el.disabled = disabled;
  }
}

export function bindAudio(initialRaw) {
  audioPrefs = normalizeAudioPrefs(initialRaw);
  renderAudioControls();

  const update = (patch, preview = null) => {
    audioPrefs = normalizeAudioPrefs({ ...audioPrefs, ...patch });
    renderAudioControls();
    syncAmbience();
    scheduleSave();
    if (preview === "sfx") playMechanicalClick("toggle");
    else if (preview === "notif") playNotificationChime("ok");
  };

  $("cfgAudioMuted")?.addEventListener("change", (e) => update({ muted: e.target.checked }));
  $("cfgAudioSfx")?.addEventListener("change", (e) => update({ sfx: e.target.checked }, e.target.checked ? "sfx" : null));
  $("cfgAudioNotifs")?.addEventListener("change", (e) => update({ notifications: e.target.checked }, e.target.checked ? "notif" : null));
  $("cfgAudioAmbience")?.addEventListener("change", (e) => update({ ambience: e.target.checked }));
  $("cfgAudioSfxVol")?.addEventListener("input", (e) => update({ sfx_volume: Number(e.target.value) / 100 }));
  $("cfgAudioNotifVol")?.addEventListener("input", (e) => update({ notification_volume: Number(e.target.value) / 100 }));
  $("cfgAudioAmbienceVol")?.addEventListener("input", (e) => update({ ambience_volume: Number(e.target.value) / 100 }));
  $("btnTestSfx")?.addEventListener("click", () => playMechanicalClick("toggle"));
  $("btnTestNotif")?.addEventListener("click", () => playNotificationChime("ok"));

  // Deliberate interaction sounds only — strictly quiet on scroll, hover, and typing.
  document.addEventListener("click", (event) => {
    const target = event.target?.closest?.("button, [role='tab'], [role='menuitem'], summary");
    if (!target || target.disabled || target.id === "btnTestSfx" || target.id === "btnTestNotif") return;
    playMechanicalClick("click");
    if (audioPrefs.ambience) syncAmbience();
  });
  document.addEventListener("change", (event) => {
    const el = event.target;
    if (!el || el.matches?.("input[type='text'], input[type='search'], textarea, input[type='range']")) return;
    if (el.matches?.("input[type='checkbox'], input[type='radio'], select")) {
      playMechanicalClick("toggle");
    }
  });
  document.addEventListener("visibilitychange", () => syncAmbience());
}
