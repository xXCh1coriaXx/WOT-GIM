import { $, escapeHtml, isLite, state, toast } from "./state.js";
import { apiFetch } from "./api.js";
import { getGraphicsSchema } from "./graphics_schema.js";
import { setDeveloperMode } from "./developer.js";
import { showPage } from "./shell.js";
import { showSettingsSection } from "./settings.js";
import { hasPreset } from "./shadows.js";
import { renderPendingPage } from "./core.js";
import { joinNames, pendingSetupSteps, setupInstallList } from "./apply.js";

const shadowPreview = ["shadows/SteppesClose-Stock", "shadows/SteppesClose-New", "WoT G.I.M", "compareShadows"];
const previews = {
  universal_atlas: shadowPreview,
  dynamic_shadows: shadowPreview,
  screen_space_reflections: ["ssr/CliffWater-Stock", "ssr/CliffWater-New", "Better reflections", "compareSsr"],
  ssr_water_reflections: ["ssr/SereneCoast-Stock", "ssr/SereneCoast-New", "Better reflections", "compareSsr"],
  ssr_water_shader: ["ssr/CliffWater-Stock", "ssr/CliffWater-New", "Better reflections", "compareSsr"],
  fast_taa: ["taa/Cliff-Stock", "taa/Cliff-V8", "TAA V8", "compareTaa"],
  track_mud: ["mud/Field-Stock", "mud/Field-New", "3D mud and snow on tracks", "compareMud"],
  track_blur: ["blur/Side-Stock", "blur/Side-New", "Track motion blur", "compareBlur"],
  wet_tank_shading: ["wet/Lake-Stock", "wet/Lake-New", "Realistic wet tanks", "compareWet"],
  water_wakes: ["wakes/River-Off", "wakes/River-On", "New wake and foam", "compareWakes"],
};
const scenes = { water_effects: "06", terrain_visuals: "02", particle_optimization: "08",
  soft_scenery_shadows: "10", sharp_scenery_shadows: "10" };
// Real replay frames, each with its caption.
const shots = {
  ssr_surface_reflections: ["ice-stock-vs-gim", "Left: stock game. Right: WoT G.I.M"],
  own_tank_sss: ["ingame-lineup", "In game, mod on"],
};

function showFeature(row) {
  if (!row) return;
  const key = row.dataset.option;
  const media = $("featureMedia");
  document.querySelectorAll(".inspected").forEach(el => el.classList.remove("inspected"));
  row.classList.add("inspected");
  $("featureName").textContent = row.querySelector("strong").firstChild.textContent.trim();
  $("featureDescription").textContent = [".option-desc", ".option-more p"]
    .map((sel) => row.querySelector(sel)?.textContent.trim()).filter(Boolean).join(" ");
  const schema = getGraphicsSchema(state).options;
  const opt = schema.find(o => o.key === key);
  const requires = opt?.requires?.map(k => schema.find(o => o.key === k)?.label || k);
  $("featureSupport").textContent = [opt?.tier === "program" ? "Game program · Supported builds only" : "Mod package",
    requires?.length ? "Requires " + requires.join(", ") : ""].filter(Boolean).join(" · ");
  media.replaceChildren();
  if (["cpu_opt", "spread_bone_uploads", "pipeline_hash_opt"].includes(key)) return; // nothing to see
  if (shots[key]) {
    const [name, caption] = shots[key];
    media.innerHTML = `<div class="shot"><img alt="${caption}" src="/static/${name}.webp"><span>${caption}</span></div>`;
    return;
  }
  const pair = previews[key];
  if (!pair) {
    media.innerHTML = '<div class="illustration"><span>Illustration</span></div>';
    media.firstChild.style.backgroundImage = 'url("/api/game-art?kind=scene&name=' + (scenes[key] || "09") + '")';
    return;
  }
  media.innerHTML = `<div class="wipe"><img alt="Stock"><img alt="${escapeHtml(pair[2])}">
    <span>Stock</span><span>${escapeHtml(pair[2])}</span>
    <input type="range" min="0" max="100" value="50" aria-label="Comparison split"></div>
    <div class="wipe-bar"><span class="muted">Drag divider to compare</span><button type="button" class="btn btn-secondary btn-sm">Expand and zoom</button></div>`;
  const wipe = media.firstChild;
  wipe.querySelector("input").oninput = e => wipe.style.setProperty("--split", e.target.value + "%");
  media.querySelector("button").onclick = () => $(pair[3]).click();
  wipe.querySelectorAll("img").forEach((img, i) => {
    img.onerror = () => { if (wipe.isConnected) media.textContent = "Comparison unavailable"; };
    img.src = "/static/" + pair[i] + ".webp";
  });
}

function bindFeatures() {
  const page = $("panel-shadows");
  const selectFirst = () => {
    showFeature(page.querySelector('.graphics-options > [role="tabpanel"]:not([hidden]) .option:not([hidden])'));
  };
  let hoverTimer = null;
  const cancelHover = () => {
    clearTimeout(hoverTimer);
    hoverTimer = null;
  };
  const keys = new Set(getGraphicsSchema(state).options.map(o => o.key));
  for (const row of page.querySelectorAll("[data-option]")) {
    if (!keys.has(row.dataset.option)) { row.hidden = true; continue; }
    const select = (event) => {
      if (!row.isConnected || row.closest("[hidden]")) return;
      // A click in a nested option bubbles here; the nested row already handled it.
      if (event && event.target.closest("[data-option]") !== row) return;
      if (!row.classList.contains("inspected")) showFeature(row);
    };
    row.addEventListener("focusin", select);
    row.addEventListener("click", select);
    row.addEventListener("pointerenter", () => {
      cancelHover();
      hoverTimer = setTimeout(() => {
        hoverTimer = null;
        select();
      }, 140);
    });
    row.addEventListener("pointerleave", cancelHover);
  }
  $("graphicsNav").addEventListener("click", () => {
    cancelHover();
    selectFirst();
  });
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

// Follows Welcome or What's new, so it shows once per version and never on top of another dialog. The primary
// button presses "Everything stable": same confirmation, draft only, and Apply still decides.
function offerEverything() {
  if (!state.draft || document.querySelector("dialog[open]")) return;
  // Graphics renders on first view; the switches must show the draft before they are read or pressed.
  renderPendingPage("shadows");
  if (hasPreset("stable")) return;
  const offer = $("enableAll");
  offer.addEventListener("close", () => {
    if (offer.returnValue === "on") $("btnPresetStable").click();
  }, { once: true });
  offer.showModal();
}

export function bindWorkspaces(ui) {
  bindFeatures();
  const mode = $("interfaceMode");
  let standard = ui.interface_mode || (ui.first_launch ? "simple" : "advanced");
  const sync = () => {
    mode.value = state.developerMode ? "developer" : standard;
    document.documentElement.dataset.mode = mode.value;
    const cfg = state.draft;
    const custom = cfg?.compute_mode && cfg.compute_mode !== "auto" || cfg?.gpu_id || cfg?.gpu_pinned || cfg?.e_cores_only
      || Object.values(cfg?.paths || {}).some(Boolean);
    $("hiddenSettings").textContent = (custom ? "Custom hardware or folder settings are active. " : "") +
      "Choose Advanced above to edit processing and folder overrides.";
  };
  sync();
  mode.addEventListener("mode-synced", sync);
  const changeMode = async value => {
    mode.disabled = true;
    try {
      if ((value === "developer") !== Boolean(state.developerMode)) await setDeveloperMode(value === "developer");
      if (value !== "developer" && !state.developerMode) {
        standard = value;
        await saveView({ interface_mode: standard });
      }
    } finally {
      sync();
      mode.disabled = false;
    }
  };
  mode.onchange = () => changeMode(mode.value);
  $("cfgDeveloperMode").addEventListener("change", () => { mode.disabled = true; });
  mode.addEventListener("mode-synced", () => { mode.disabled = false; });
  $("stab-advanced").addEventListener("click", sync);
  $("tab-settings").addEventListener("click", sync);
  const news = $("releaseNews");
  $("btnReleaseNews").onclick = () => news.showModal();
  if (!ui.first_launch) {
    if (ui.release_seen === false && !document.querySelector("dialog[open]")) {
      news.addEventListener("close", () => {
        saveView({ release_seen: true });
        offerEverything();
      }, { once: true });
      news.showModal();
    }
    return;
  }
  const welcome = $("welcome");
  // Three steps to a first result; Lite has no tanks to pick. The guide only moves between pages; it never changes or applies anything.
  const steps = [
    ["Your game", () => { showPage("settings"); showSettingsSection("game"); },
      () => {
        const { items, total_mb: mb } = setupInstallList(state.setup);
        return items.length
          ? `Check the game folder, then press Install what's missing: ${joinNames(items.map((i) => i.title), 3)}${mb ? ` (about ${mb} MB)` : ""}.`
          : "Check the game folder below.";
      }],
    ...(isLite ? [] : [["Pick tanks", () => $("btnGoAddVehicle").click(), () => (state.garage?.available
      ? "Press Add on the tanks you play most."
      : "Open World of Tanks once and your tanks appear here, or search for one.")]]),
    ["Apply", () => showPage("tanks"), () => {
      if (pendingSetupSteps(state.setup).length) return "Press Install what's missing first, then Apply to game.";
      return isLite || state.draft?.tanks?.length
        ? "Close World of Tanks, then press Apply to game."
        : "No tank added yet. Go Back to add one, or Apply the graphics on their own.";
    }],
  ];
  let step = -1;
  const finish = () => { $("setupTrack").hidden = true; };
  // Also runs after every apply-area render, so a hint never outlives what it says.
  const showHint = () => {
    const [title, , hint] = steps[step] || [];
    if (hint) $("setupStep").textContent = `${step + 1} / ${steps.length}  ${title}: ${hint()}`;
  };
  state.afterApplyRender = () => { if (!$("setupTrack").hidden) showHint(); };
  const renderStep = () => {
    if (step >= steps.length) { finish(); return; }
    steps[step][1]();
    $("setupTrack").hidden = false;
    showHint();
    $("prevSetup").hidden = step === 0;
    $("nextSetup").textContent = step === steps.length - 1 ? "Done" : "Next";
    window.scrollTo(0, 0);
  };
  const advance = () => { step += 1; renderStep(); };
  $("prevSetup").onclick = () => { if (step > 0) { step -= 1; renderStep(); } };
  $("nextSetup").onclick = advance;
  $("stopSetup").onclick = finish;
  const client = state.status?.client;
  $("detectedGame").textContent = client?.valid ? "World of Tanks EU · " + client.version : "Game not detected. Choose the EU folder in Settings → Game.";
  welcome.addEventListener("click", e => {
    const target = e.target.dataset.start;
    if (target) welcome.close(target);
  });
  welcome.addEventListener("close", async () => {
    await changeMode(standard); // Simple on a first launch; Settings has the switch.
    await saveView({ welcome_done: true, release_seen: true });
    if (welcome.returnValue === "guide") advance();
    else showPage(welcome.returnValue || "tanks");
    offerEverything();
  }, { once: true });
  welcome.showModal();
}
