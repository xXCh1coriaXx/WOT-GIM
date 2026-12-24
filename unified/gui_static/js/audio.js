import { $, state, toast } from "./state.js";
import { apiFetch } from "./api.js";

// Checkpoint 4 Web Audio module:
// - Subtle mechanical interaction sounds & notifications default ON
// - Optional Garage ambience defaults OFF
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
const GARAGE_PAGES = new Set(["tanks", "vehicles", "camos", "attachments"]);
let audioPrefs = { ...DEFAULT_AUDIO_PREFS };
let ctx = null;
let lastSfxAt = 0;
let ambienceNodes = null;
let ambienceStopTimer = null;
let noiseBuffer = null;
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

export function getAudioPrefs() {
  return { ...audioPrefs };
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

export function playMechanicalClick(kind = "click") {
  const now = Date.now();
  if (!shouldPlaySfx(audioPrefs, now, lastSfxAt)) return false;
  lastSfxAt = now;
  const ac = ensureContext();
  if (!ac) return false;
  try {
    const t = ac.currentTime;
    const osc = ac.createOscillator();
    const gain = ac.createGain();
    osc.type = "triangle";
    const startFreq = kind === "toggle" ? 195 : 155;
    const endFreq = kind === "toggle" ? 92 : 68;
    osc.frequency.setValueAtTime(startFreq, t);
    osc.frequency.exponentialRampToValueAtTime(endFreq, t + 0.028);
    const vol = Math.min(0.13, audioPrefs.sfx_volume * 0.13);
    gain.gain.setValueAtTime(0.0001, t);
    gain.gain.linearRampToValueAtTime(vol, t + 0.003);
    gain.gain.exponentialRampToValueAtTime(0.0001, t + 0.036);
    osc.connect(gain);
    gain.connect(ac.destination);
    osc.start(t);
    osc.stop(t + 0.042);

    // Subtle mechanical latch transient (bandpass-filtered micro-burst).
    const src = ac.createBufferSource();
    src.buffer = getNoiseBuffer(ac);
    const bp = ac.createBiquadFilter();
    bp.type = "bandpass";
    bp.frequency.setValueAtTime(kind === "toggle" ? 1950 : 1450, t);
    bp.Q.setValueAtTime(1.8, t);
    const nGain = ac.createGain();
    nGain.gain.setValueAtTime(Math.min(0.055, audioPrefs.sfx_volume * 0.05), t);
    nGain.gain.exponentialRampToValueAtTime(0.0001, t + 0.022);
    src.connect(bp);
    bp.connect(nGain);
    nGain.connect(ac.destination);
    src.start(t);
    src.stop(t + 0.025);
    return true;
  } catch {
    return false;
  }
}

export function playNotificationChime(level = "ok") {
  if (!shouldPlayNotification(audioPrefs)) return false;
  const ac = ensureContext();
  if (!ac) return false;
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
    return true;
  } catch {
    return false;
  }
}

function teardownAmbience(nodes) {
  if (!nodes) return;
  try {
    nodes.osc.stop();
    nodes.lfo.stop();
    nodes.osc.disconnect();
    nodes.lfo.disconnect();
    nodes.filter.disconnect();
    nodes.gain.disconnect();
  } catch {
    // ignore cleanup errors
  }
}

function stopAmbience() {
  if (!ambienceNodes) return;
  const nodes = ambienceNodes;
  ambienceNodes = null;
  clearTimeout(ambienceStopTimer);
  try {
    const ac = ctx;
    if (ac && nodes.gain?.gain) {
      nodes.gain.gain.setTargetAtTime(0.0001, ac.currentTime, 0.035);
      ambienceStopTimer = setTimeout(() => teardownAmbience(nodes), 140);
      return;
    }
  } catch {
    // fall back to immediate stop
  }
  teardownAmbience(nodes);
}

export function syncAmbience() {
  const active = !audioPrefs.muted && audioPrefs.ambience && audioPrefs.ambience_volume > 0
    && GARAGE_PAGES.has(state.page || "tanks") && !document.hidden;
  if (!active) {
    stopAmbience();
    return false;
  }
  const ac = ensureContext();
  if (!ac) return false;
  clearTimeout(ambienceStopTimer);
  const targetGain = Math.min(0.06, audioPrefs.ambience_volume * 0.055);
  if (ambienceNodes) {
    try {
      ambienceNodes.gain.gain.setTargetAtTime(targetGain, ac.currentTime, 0.25);
    } catch {
      // ignore
    }
    return true;
  }
  try {
    // Subtle low-frequency hangar room tone synthesized cleanly offline.
    const osc = ac.createOscillator();
    const lfo = ac.createOscillator();
    const lfoGain = ac.createGain();
    const filter = ac.createBiquadFilter();
    const gain = ac.createGain();
    osc.type = "sawtooth";
    osc.frequency.setValueAtTime(52, ac.currentTime);
    lfo.type = "sine";
    lfo.frequency.setValueAtTime(0.11, ac.currentTime);
    lfoGain.gain.setValueAtTime(8, ac.currentTime);
    filter.type = "lowpass";
    filter.frequency.setValueAtTime(120, ac.currentTime);
    gain.gain.setValueAtTime(0.0001, ac.currentTime);
    gain.gain.setTargetAtTime(targetGain, ac.currentTime, 0.6);
    lfo.connect(lfoGain);
    lfoGain.connect(filter.frequency);
    osc.connect(filter);
    filter.connect(gain);
    gain.connect(ac.destination);
    osc.start();
    lfo.start();
    ambienceNodes = { osc, lfo, filter, gain };
    return true;
  } catch {
    return false;
  }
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
