import { $, state, toast } from "./state.js";
import { apiFetch } from "./api.js";
import { getGraphicsSchema, programOptionKeys, shadowInt } from "./graphics_schema.js";
import { setDeveloperMode } from "./developer.js";
import { showPage } from "./shell.js";
import { showSettingsSection } from "./settings.js";

const previews = {
  screen_space_reflections: ["ssr/CliffWater-Stock", "ssr/CliffWater-New", "SSR v3.5 + water", "compareSsr"],
  ssr_surface_reflections: ["ssr/GlacierIce-Stock", "ssr/GlacierIce-New", "SSR v3.5 + water", "compareSsr"],
  ssr_water_reflections: ["ssr/BayouRiver-Stock", "ssr/BayouRiver-New", "SSR v3.5 + water", "compareSsr"],
  ssr_water_shader: ["ssr/CliffWater-Stock", "ssr/CliffWater-New", "SSR v3.5 + water", "compareSsr"],
  fast_taa: ["taa/Glacier-Stock", "taa/Glacier-V7", "TAA V7", "compareTaa"],
};
const scenes = { water_effects: "06", terrain_visuals: "02", particle_optimization: "08",
  foliage_cull: "07", soft_scenery_shadows: "10", sharp_scenery_shadows: "10" };

function showFeature(row) {
  if (!row) return;
  const key = row.dataset.option;
  const media = $("featureMedia");
  document.querySelectorAll(".inspected").forEach(el => el.classList.remove("inspected"));
  row.classList.add("inspected");
  $("featureName").textContent = row.querySelector("strong").firstChild.textContent.trim();
  $("featureDescription").textContent = row.querySelector(".option-desc")?.textContent.trim() || "";
  const schema = getGraphicsSchema(state).options;
  const opt = schema.find(o => o.key === key);
  const requires = opt?.requires?.map(k => schema.find(o => o.key === k)?.label || k);
  $("featureSupport").textContent = [opt?.tier === "program" ? "Game program · Supported builds only" : "Mod package",
    requires?.length ? "Requires " + requires.join(", ") : ""].filter(Boolean).join(" · ");
  media.replaceChildren();
  if (key === "cpu_opt") return;
  const pair = previews[key];
  if (!pair) {
    media.innerHTML = '<div class="illustration"></div><small>Illustration · Comparison coming soon</small>';
    media.firstChild.style.backgroundImage = 'url("/api/game-art?kind=scene&name=' + (scenes[key] || "09") + '")';
    return;
  }
  media.innerHTML = `<div class="wipe"><img alt="Stock"><img alt="${pair[2]}">
    <span>Stock</span><span>${pair[2]}</span>
    <input type="range" min="0" max="100" value="50" aria-label="Comparison split"></div>
    <button class="btn btn-sm">Expand and zoom</button>`;
  const wipe = media.firstChild;
  wipe.querySelector("input").oninput = e => wipe.style.setProperty("--split", e.target.value + "%");
  media.querySelector("button").onclick = () => $(pair[3]).click();
  wipe.querySelectorAll("img").forEach((img, i) => {
    img.onerror = () => { if (wipe.isConnected) media.textContent = "Comparison unavailable"; };
    img.src = "/static/" + pair[i] + ".webp";
  });
}

function syncStandardPreset() {
  const btn = $("btnStandardPreset");
  const hint = $("standardPresetHint");
  if (!btn) return;
  const sh = state.draft?.shadows || {};
  const active = programOptionKeys().some((key) => Boolean(sh[key]));
  btn.disabled = !active;
  if (hint) {
    hint.textContent = active
      ? "Turns off all Game program options in your draft."
      : "No Game program options are enabled in your draft.";
  }
}

function bindFeatures() {
  const page = $("panel-shadows");
  const selectFirst = () => {
    showFeature(page.querySelector('.graphics-options > [role="tabpanel"]:not([hidden]) .option:not([hidden])'));
    syncStandardPreset();
  };
  const keys = new Set(getGraphicsSchema(state).options.map(o => o.key));
  for (const row of page.querySelectorAll("[data-option]")) {
    if (!keys.has(row.dataset.option)) { row.hidden = true; continue; }
    let hoverTimer = null;
    const select = () => { if (!row.classList.contains("inspected")) showFeature(row); };
    row.addEventListener("focusin", select);
    row.addEventListener("click", select);
    row.addEventListener("pointerenter", () => {
      clearTimeout(hoverTimer);
      hoverTimer = setTimeout(select, 140);
    });
    row.addEventListener("pointerleave", () => clearTimeout(hoverTimer));
  }
  page.addEventListener("change", syncStandardPreset);
  $("graphicsNav").addEventListener("click", selectFirst);
  selectFirst();
  const dialog = $("textureComparison");
  const expand = $("expandComparison");
  const size = full => {
    dialog.classList.toggle("expanded", full);
    expand.textContent = full ? "Exit fullscreen" : "Fullscreen";
    expand.setAttribute("aria-pressed", String(full));
  };
  expand.onclick = () => size(!dialog.classList.contains("expanded"));
  dialog.addEventListener("close", () => size(false));
}

async function saveView(body) {
  try { await apiFetch("/api/ui-state", { method: "POST", body }); }
  catch { toast("Could not save this interface preference.", "warn"); }
}

export function bindWorkspaces(ui) {
  bindFeatures();
  const mode = $("interfaceMode");
  let standard = ui.interface_mode || (ui.first_launch ? "simple" : "advanced");
  let syncGuideForMode = () => {};
  const sync = () => {
    mode.value = state.developerMode ? "developer" : standard;
    document.documentElement.dataset.mode = mode.value;
    const cfg = state.draft;
    const custom = cfg?.compute_mode && cfg.compute_mode !== "auto" || cfg?.gpu_id || cfg?.e_cores_only
      || Object.values(cfg?.paths || {}).some(Boolean);
    $("hiddenSettings").textContent = (custom ? "Custom hardware or folder settings are active. " : "") +
      "Choose Advanced above to edit processing and folder overrides.";
    syncGuideForMode();
  };
  sync();
  mode.addEventListener("mode-synced", sync);
  const changeMode = async value => {
    mode.disabled = true;
    if ((value === "developer") !== Boolean(state.developerMode)) await setDeveloperMode(value === "developer");
    if (value !== "developer" && !state.developerMode) {
      standard = value;
      await saveView({ interface_mode: standard });
    }
    sync();
    mode.disabled = false;
  };
  mode.onchange = () => changeMode(mode.value);
  $("cfgDeveloperMode").addEventListener("change", () => { mode.disabled = true; });
  mode.addEventListener("mode-synced", () => { mode.disabled = false; });
  $("stab-advanced").addEventListener("click", sync);
  $("tab-settings").addEventListener("click", sync);
  if (!ui.first_launch) return;
  const welcome = $("welcome");
  const allSteps = [
    ["game", "Check the EU game folder and version."],
    ["advanced", "Review hardware and processing options."],
    ["graphics", "Choose effects and compare captures."],
    ["quality", "Choose texture detail and memory use."],
    ["storage", "Check storage space and cache location."],
    ["app", "Choose your palette and startup preferences."],
  ];
  let step = -1;
  let currentStepId = "";
  const activeSteps = () => (standard === "simple" && !state.developerMode
    ? allSteps.filter(([id]) => id !== "advanced")
    : allSteps);
  const finish = () => { $("setupTrack").hidden = true; };
  const renderStep = ({ navigate = true } = {}) => {
    const steps = activeSteps();
    if (step >= steps.length) { finish(); if (navigate) showPage("tanks"); return; }
    if (step < 0) step = 0;
    const [section, hint] = steps[step];
    currentStepId = section;
    $("setupTrack").hidden = false;
    $("setupStep").textContent = (step + 1) + " / " + steps.length + "   " + hint;
    if ($("prevSetup")) $("prevSetup").hidden = step === 0;
    $("nextSetup").textContent = step === steps.length - 1 ? "Go to Garage" : "Next";
    if (navigate) {
      showPage(section === "graphics" ? "shadows" : "settings");
      if (section !== "graphics") showSettingsSection(section);
      window.scrollTo(0, 0);
    }
  };
  syncGuideForMode = () => {
    const track = $("setupTrack");
    if (!track || track.hidden || step < 0) return;
    const steps = activeSteps();
    const kept = currentStepId ? steps.findIndex(([id]) => id === currentStepId) : -1;
    if (kept >= 0) {
      step = kept;
      renderStep({ navigate: false });
    } else {
      step = Math.min(step, steps.length - 1);
      renderStep({ navigate: true });
    }
  };
  const advance = () => { step += 1; renderStep(); };
  if ($("prevSetup")) $("prevSetup").onclick = () => { if (step > 0) { step -= 1; renderStep(); } };
  $("nextSetup").onclick = advance;
  $("stopSetup").onclick = finish;
  const client = state.status?.client;
  $("detectedGame").textContent = client?.valid ? "World of Tanks EU · " + client.version : "Game not detected. Choose the EU folder in Settings → Game.";
  welcome.addEventListener("click", e => {
    const target = e.target.dataset.start;
    if (target) welcome.close(target);
  });
  welcome.addEventListener("close", async () => {
    await changeMode($("welcomeMode").value);
    await saveView({ welcome_done: true });
    if (welcome.returnValue === "guide") advance();
    else showPage(welcome.returnValue || "tanks");
  }, { once: true });
  welcome.showModal();
}
