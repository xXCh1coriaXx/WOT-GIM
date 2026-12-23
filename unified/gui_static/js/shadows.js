import { $, escapeHtml, state } from "./state.js";
import { getGraphicsSchema, programOptionKeys, shadowInt } from "./graphics_schema.js";

  export function renderShadows() {
    const sh = state.draft?.shadows || {};
    const schema = getGraphicsSchema(state);

    for (const opt of schema.options) {
      if (opt.key === "atlas_scale") {
        for (const radio of document.querySelectorAll('input[name="atlasScale"]')) {
          radio.checked = Number(radio.value) === shadowInt(opt, sh.atlas_scale);
        }
      } else if (opt.type === "bool" && opt.dom_id && $(opt.dom_id)) {
        $(opt.dom_id).checked = opt.default === true ? sh[opt.key] !== false && Boolean(sh[opt.key] ?? true) : Boolean(sh[opt.key]);
      } else if (opt.type === "int" && opt.dom_id && $(opt.dom_id)?.type === "range") {
        const range = $(opt.dom_id);
        if (Array.isArray(opt.allowed_values) && opt.allowed_values.length) {
          range.min = String(opt.allowed_values[0]);
          range.max = String(opt.allowed_values[opt.allowed_values.length - 1]);
          range.step = "1";
        }
        range.value = String(shadowInt(opt, sh[opt.key]));
        const shown = $(`${opt.dom_id}Value`);
        if (shown) shown.textContent = range.value;
      }
    }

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
      const [cls, text] = ns.proxy_state === "current" && ns.proxy_build_stale
        ? ["pill-neutral", "Matches app DLL"]
        : proxyStates[ns.proxy_state];
      pills.push(`<span class="pill-badge ${cls}">Shadow proxy: ${text}</span>`);
    } else if (ns.proxy_installed != null) {
      pills.push(`<span class="pill-badge ${ns.proxy_installed ? "pill-green" : "pill-neutral"}">Shadow proxy: ${ns.proxy_installed ? "Installed" : "Not installed"}</span>`);
    }
    if (ns.proxy_state) {
      const installed = ns.proxy_state === "absent" ? "Not installed" : ns.proxy_build || "Unknown build";
      pills.push(`<span class="pill-badge pill-neutral">Installed DLL: ${escapeHtml(installed)}</span>`);
      pills.push(`<span class="pill-badge pill-neutral">App DLL: ${escapeHtml(ns.proxy_app_build || "Unknown build")}</span>`);
      if (ns.proxy_app_build === null) {
        pills.push('<span class="pill-badge pill-amber">Rebuild the app DLL to verify its source.</span>');
      } else if (ns.proxy_build_stale) {
        pills.push('<span class="pill-badge pill-amber">App DLL differs from source. Rebuild before Apply.</span>');
      }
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
  export const GAME_PROGRAM_OPTIONS = programOptionKeys();
  const TIERS = {
    program: ["Game program", "Changes WorldOfTanks.exe or adds a native proxy DLL"],
    mod: ["Mod package", "Only a .wotmod package in the mods folder"],
    diagnostic: ["Diagnostics", "Writes short diagnostic log files in the game folder"],
  };

  // Options that are still experimental (single UI source of truth for badges and pending-changes summary).
  export const EXPERIMENTAL_OPTIONS = new Set([
    "own_tank_sss",
    "sharp_scenery_shadows",
    "ssr_v3",
    "particle_optimization",
    "fast_taa",
    "foliage_cull",
  ]);

  // Once, at start: neutral tier badges (plus amber Experimental badge) after each option's name.
  export function renderTierBadges() {
    const schema = getGraphicsSchema(state);
    const tierByKey = new Map(schema.options.map((o) => [o.key, o.tier]));
    document.querySelectorAll("#panel-shadows .option[data-option]").forEach((option) => {
      if (option.dataset.tierBadged) return;
      option.dataset.tierBadged = "1";
      const key = option.dataset.option;
      const tierKey = tierByKey.get(key) || (GAME_PROGRAM_OPTIONS.includes(key) ? "program" : "mod");
      const [label, title] = TIERS[tierKey] || TIERS.mod;
      const exp = EXPERIMENTAL_OPTIONS.has(key)
        ? ` <span class="pill-badge pill-amber tier-badge" title="Still being tested. Off by default.">Experimental</span>`
        : "";
      option.querySelector(".option-text strong")?.insertAdjacentHTML("beforeend",
        ` <span class="pill-badge pill-neutral tier-badge" title="${title}">${label}</span>${exp}`);
    });
  }

  // "Standard (.wotmod only)": switches the Game program options off in the draft; Apply does the rest.
  export function applyStandardPreset() {
    for (const key of programOptionKeys(getGraphicsSchema(state))) {
      const input = document.querySelector(`#panel-shadows .option[data-option="${key}"] input[type="checkbox"]`);
      if (input) input.checked = false;
    }
  }

  export function renderShadowFeatureChips() {
    const ssrMode = $("shSSRMode");
    const atlas = $("shUniversalAtlas")?.checked;
    const ssrOn = $("shSSR")?.checked;
    const v3On = $("shSSRV3")?.checked;
    if (ssrMode) {
      ssrMode.textContent = !ssrOn
        ? "Stock WoT reflections selected."
        : !atlas
          ? "Extended SSR selected. Turn on High-resolution shadows to use SSR v2.7."
          : v3On
            ? "Experimental SSR v3.1 selected via High-resolution shadows."
            : "SSR v2.7 selected via High-resolution shadows.";
    }
    const tier = document.querySelector('[data-option="screen_space_reflections"] .tier-badge');
    if (tier) [tier.textContent, tier.title] = TIERS[atlas ? "program" : "mod"];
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
      let key = el.dataset.shState;
      // The reflections switch also drives SSR v3.1 in the proxy: show that part's state until it is applied.
      if (key === "screen_space_reflections" && state.draft?.shadows?.ssr_v2 && features?.ssr_v2
          && features?.[key]?.state === "applied") key = "ssr_v2";
      const found = shadowChipFor(key, features?.[key], state.draft?.shadows, state.savedConfig?.shadows);
      el.innerHTML = found
        ? `<span class="pill-badge ${found.chip[0]}"${found.detail ? ` title="${escapeHtml(found.detail)}"` : ""}>${found.chip[1]}</span>`
        : "";
    });
  }

  // Keeps dependent controls consistent. Only a user edit changes values; a render
  // shows the saved config as-is (greyed out with a reason if it is inconsistent).
  export function applyShadowDeps(fromUser) {
    const schema = getGraphicsSchema(state);
    const byKey = new Map(schema.options.map((o) => [o.key, o]));
    const elFor = (key) => {
      const id = byKey.get(key)?.dom_id;
      return id ? $(id) : null;
    };

    for (const opt of schema.options) {
      if (!fromUser || opt.type !== "bool" || !opt.requires?.length) continue;
      const el = elFor(opt.key);
      if (el && el.checked && opt.requires.some((req) => !elFor(req)?.checked)) {
        el.checked = false;
      }
    }

    // On a game version we can't patch an option can still be turned off, but not on.
    const versionBlocked = versionBlocksNative();
    const version = state.status?.native_shadow?.expected_version || "the verified one";
    const setOff = (el, off) => {
      if (!el) return;
      el.disabled = off;
      el.closest(".option")?.classList.toggle("is-disabled", off);
    };
    const showHint = (id, text) => {
      const el = id ? $(id) : null;
      if (!el) return;
      el.textContent = text || "";
      el.hidden = !text;
    };

    // A running host may serve newer UI files than its compiled schema.
    // Never let the switch count an edit the host cannot collect or save.
    if (!byKey.has("sniper_shadow_focus")) {
      const sniper = $("shSniperShadowFocus");
      if (sniper) sniper.checked = false;
      setOff(sniper, true);
      showHint("shSniperShadowFocusHint", "Restart WOT G.I.M. with the latest build to use this setting.");
    }

    const ssrWrap = $("shSSRV3Wrap");
    const ssrChecked = Boolean($("shSSR")?.checked);
    if (ssrWrap) ssrWrap.hidden = !ssrChecked;
    const v3El = $("shSSRV3");
    if (fromUser && !ssrChecked && v3El && v3El.checked) v3El.checked = false;
    if (!byKey.has("ssr_v3")) {
      if (v3El) v3El.checked = false;
      setOff(v3El, true);
      showHint("shSSRV3Hint", "Restart WOT G.I.M. with the latest build to use this setting.");
    }

    for (const opt of schema.options) {
      if (opt.tier !== "program") continue;
      const el = elFor(opt.key);
      if (!el) continue;
      const missingReq = (opt.requires || []).some((req) => !elFor(req)?.checked);
      if (opt.type === "int") {
        el.disabled = missingReq;
        el.closest?.(".option-sub, .atlas-scale-wrap")?.classList?.toggle("is-disabled", missingReq);
        continue;
      }
      setOff(el, missingReq || (versionBlocked && !el.checked));
      if (opt.hint_id) {
        const vHint = versionBlocked && !el.checked ? `Works only with game version ${version}.` : "";
        showHint(opt.hint_id, missingReq ? (opt.dependency_hint || "") : vHint);
      }
    }
  }

  export function collectShadowsConfig() {
    const out = { ...(state.config?.shadows || {}) };
    const schema = getGraphicsSchema(state);

    for (const opt of schema.options) {
      if (opt.key === "atlas_scale") {
        out.atlas_scale = Number(document.querySelector('input[name="atlasScale"]:checked')?.value) || opt.default || 3;
      } else if (opt.type === "bool" && opt.dom_id && $(opt.dom_id)) {
        out[opt.key] = $(opt.dom_id).checked;
      } else if (opt.type === "int" && opt.dom_id && $(opt.dom_id)?.type === "range") {
        const value = Number($(opt.dom_id).value);
        out[opt.key] = (opt.allowed_values || []).includes(value) ? value : opt.default;
      }
    }
    // SSR v2.7 runs in the proxy when High-resolution shadows is on, else Extended SSR; SSR v3.1 requires SSR v2.7.
    out.ssr_v2 = Boolean(out.screen_space_reflections && out.universal_atlas);
    out.ssr_v3 = Boolean(out.ssr_v3 && out.ssr_v2);
    return out;
  }
