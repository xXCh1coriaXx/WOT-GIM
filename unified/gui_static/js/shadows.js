import { $, escapeHtml, state } from "./state.js";

  export function renderShadows() {
    const sh = state.draft?.shadows || {};
    $("shDynamicShadows").checked = Boolean(sh.dynamic_shadows);
    $("shSoftScenery").checked = Boolean(sh.soft_scenery_shadows);
    $("shSSR").checked = Boolean(sh.screen_space_reflections);
    $("shWaterEffects").checked = Boolean(sh.water_effects);
    $("shTerrainVisuals").checked = Boolean(sh.terrain_visuals);

    $("shExePatch").checked = Boolean(sh.exe_shadow_patch);
    $("shExtendDetail").checked = Boolean(sh.extend_shadow_detail);
    $("shUniversalAtlas").checked = Boolean(sh.universal_atlas);
    for (const radio of document.querySelectorAll('input[name="atlasScale"]')) {
      radio.checked = Number(radio.value) === (sh.atlas_scale ?? 3);
    }
    $("shSharpScenery").checked = Boolean(sh.sharp_scenery_shadows);
    $("shOwnTankSSS").checked = Boolean(sh.own_tank_sss);
    $("shParticles").checked = Boolean(sh.particle_optimization);
    $("shCpuOpt").checked = Boolean(sh.cpu_opt);
    $("shDiagnosticLogs").checked = sh.diagnostic_logs !== false;

    const ns = state.status?.native_shadow || {};
    const pills = [];
    if (ns.exe_state != null) {
      const exeCls = ns.exe_matches && ns.exe_state !== "STOCK"
        ? "pill-green"
        : ns.exe_state === "STOCK"
          ? "pill-neutral"
          : ns.exe_state === "MISSING"
            ? "pill-red"
            : "pill-amber";
      pills.push(`<span class="pill-badge ${exeCls}">Game program: ${escapeHtml(ns.exe_state)}</span>`);
    }
    const proxyStates = {
      current: ["pill-green", "Current"],
      outdated: ["pill-amber", "Outdated"],
      unrecognized: ["pill-red", "Unrecognized"],
      absent: ["pill-neutral", "Not installed"],
    };
    if (proxyStates[ns.proxy_state]) {
      const [cls, text] = proxyStates[ns.proxy_state];
      pills.push(`<span class="pill-badge ${cls}">Shadow proxy: ${text}</span>`);
    } else if (ns.proxy_installed != null) {
      pills.push(`<span class="pill-badge ${ns.proxy_installed ? "pill-green" : "pill-neutral"}">Shadow proxy: ${ns.proxy_installed ? "Installed" : "Not installed"}</span>`);
    }
    if (proxyStates[ns.cpu_opt_state]) {
      const [cls, text] = proxyStates[ns.cpu_opt_state];
      pills.push(`<span class="pill-badge ${cls}">CPU optimizer: ${text}</span>`);
    } else if (ns.cpu_opt_installed != null) {
      pills.push(`<span class="pill-badge ${ns.cpu_opt_installed ? "pill-green" : "pill-neutral"}">CPU optimizer: ${ns.cpu_opt_installed ? "Installed" : "Not installed"}</span>`);
    }
    if (ns.atlas_scale != null) {
      pills.push(`<span class="pill-badge pill-neutral">Detail: ${escapeHtml(ns.atlas_scale)}×</span>`);
    }
    if (pills.length === 0) {
      pills.push(`<span class="pill-badge pill-neutral">Status unavailable</span>`);
    }
    $("nativeStatusStrip").innerHTML = pills.join("");

    if (ns.expected_version) {
      $("nativeNoteVersion").textContent = ns.expected_version;
      $("cpuOptNoteVersion").textContent = ns.expected_version;
    }
    const warnEl = $("nativeVersionWarn");
    if (versionBlocksNative()) {
      warnEl.textContent = `Your game is version ${state.status?.client?.version || "unknown"}, so these options can't be turned on.`;
      warnEl.hidden = false;
    } else {
      warnEl.textContent = "";
      warnEl.hidden = true;
    }

    applyShadowDeps(false);
    renderShadowFeatureChips();
  }

  function versionBlocksNative() {
    return state.status?.native_shadow?.version_match === false;
  }

  // Status on the right of an option: only when it is on, or when something waits to be applied. An option that
  // is off and settled shows nothing. A change that isn't saved yet counts as waiting.
  const SHADOW_CHIPS = {
    applied: ["pill-green", "In game"],
    paused: ["pill-amber", "Paused"],
    pending: ["pill-amber", "Ready to apply"],
    blocked: ["pill-red", "Can't apply"],
    conflict: ["pill-red", "Duplicate mod"],
  };

  function shadowChipFor(key, info, draft, saved) {
    if (Boolean(draft?.[key]) !== Boolean(saved?.[key])) return { chip: SHADOW_CHIPS.pending, detail: "Apply to game to use this." };
    const chip = info && SHADOW_CHIPS[info.state];
    return chip ? { chip, detail: info.detail } : null;
  }

  // Options that change WorldOfTanks.exe or add native proxy DLLs. Everything else is only a .wotmod package.
  export const GAME_PROGRAM_OPTIONS = ["exe_shadow_patch", "extend_shadow_detail", "universal_atlas", "sharp_scenery_shadows", "own_tank_sss", "cpu_opt"];
  const TIERS = {
    program: ["Game program", "Changes WorldOfTanks.exe or adds a native proxy DLL"],
    mod: ["Mod package", "Only a .wotmod package in the mods folder"],
  };

  // Once, at start: a neutral badge after each option's name says which kind it is.
  export function renderTierBadges() {
    document.querySelectorAll("#panel-shadows .option[data-option]").forEach((option) => {
      const [label, title] = TIERS[GAME_PROGRAM_OPTIONS.includes(option.dataset.option) ? "program" : "mod"];
      option.querySelector(".option-text strong")?.insertAdjacentHTML("beforeend",
        ` <span class="pill-badge pill-neutral tier-badge" title="${title}">${label}</span>`);
    });
  }

  // "Standard (.wotmod only)": switches the Game program options off in the draft; Apply does the rest.
  export function applyStandardPreset() {
    for (const key of GAME_PROGRAM_OPTIONS) {
      const input = document.querySelector(`#panel-shadows .option[data-option="${key}"] input[type="checkbox"]`);
      if (input) input.checked = false;
    }
  }

  export function renderShadowFeatureChips() {
    for (const group of document.querySelectorAll("#panel-shadows .option-group")) {
      const heading = group.querySelector("h2");
      const switches = group.querySelectorAll('.option input[role="switch"]');
      if (!heading || !switches.length) continue;
      const count = heading.querySelector("small") || heading.appendChild(document.createElement("small"));
      count.className = "muted";
      count.textContent = " " + [...switches].filter((input) => input.checked).length + " of " + switches.length + " on";
    }
    const features = state.status?.shadow_features;
    document.querySelectorAll("#panel-shadows [data-sh-state]").forEach((el) => {
      const key = el.dataset.shState;
      const found = shadowChipFor(key, features?.[key], state.draft?.shadows, state.savedConfig?.shadows);
      el.innerHTML = found
        ? `<span class="pill-badge ${found.chip[0]}"${found.detail ? ` title="${escapeHtml(found.detail)}"` : ""}>${found.chip[1]}</span>`
        : "";
    });
  }

  // Keeps dependent controls consistent. Only a user edit changes values; a render
  // shows the saved config as-is (greyed out with a reason if it is inconsistent).
  export function applyShadowDeps(fromUser) {
    const exe = $("shExePatch");
    const extend = $("shExtendDetail");
    const atlas = $("shUniversalAtlas");
    const sharp = $("shSharpScenery");
    const ownTankSss = $("shOwnTankSSS");
    const cpuOpt = $("shCpuOpt");
    if (fromUser && !exe.checked && extend.checked) {
      extend.checked = false;
    }
    if (fromUser && !atlas.checked && sharp.checked) {
      sharp.checked = false;
    }
    if (fromUser && !atlas.checked && ownTankSss.checked) {
      ownTankSss.checked = false;
    }
    // On a game version we can't patch an option can still be turned off, but not on.
    const versionBlocked = versionBlocksNative();
    const setOff = (el, off) => {
      el.disabled = off;
      el.closest(".option")?.classList.toggle("is-disabled", off);
    };
    setOff(exe, versionBlocked && !exe.checked);
    setOff(extend, !exe.checked || (versionBlocked && !extend.checked));
    setOff(atlas, versionBlocked && !atlas.checked);
    setOff(sharp, !atlas.checked || (versionBlocked && !sharp.checked));
    setOff(ownTankSss, !atlas.checked || (versionBlocked && !ownTankSss.checked));
    setOff(cpuOpt, versionBlocked && !cpuOpt.checked);
    $("shAtlasScale").disabled = !atlas.checked;

    const showHint = (id, text) => {
      const el = $(id);
      el.textContent = text || "";
      el.hidden = !text;
    };
    const version = state.status?.native_shadow?.expected_version || "the verified one";
    const versionHint = (el) => (versionBlocked && !el.checked ? `Works only with game version ${version}.` : "");
    showHint("shExePatchHint", versionHint(exe));
    showHint("shExtendDetailHint", !exe.checked ? "Turn on Longer shadow distance first." : versionHint(extend));
    showHint("shAtlasHint", versionHint(atlas));
    showHint("shSharpHint", !atlas.checked ? "Turn on High-resolution shadows first." : versionHint(sharp));
    showHint("shOwnTankSSSHint", !atlas.checked ? "Turn on High-resolution shadows first." : versionHint(ownTankSss));
    showHint("shCpuOptHint", versionHint(cpuOpt));
  }

  export function collectShadowsConfig() {
    return {
      ...(state.config?.shadows || {}),
      dynamic_shadows: $("shDynamicShadows").checked,
      soft_scenery_shadows: $("shSoftScenery").checked,
      screen_space_reflections: $("shSSR").checked,
      water_effects: $("shWaterEffects").checked,
      terrain_visuals: $("shTerrainVisuals").checked,
      exe_shadow_patch: $("shExePatch").checked,
      extend_shadow_detail: $("shExtendDetail").checked,
      universal_atlas: $("shUniversalAtlas").checked,
      atlas_scale: Number(document.querySelector('input[name="atlasScale"]:checked')?.value) || 3,
      sharp_scenery_shadows: $("shSharpScenery").checked,
      own_tank_sss: $("shOwnTankSSS").checked,
      particle_optimization: $("shParticles").checked,
      cpu_opt: $("shCpuOpt").checked,
      diagnostic_logs: $("shDiagnosticLogs").checked,
    };
  }
