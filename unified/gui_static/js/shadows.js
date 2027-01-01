import { $, escapeHtml, state } from "./state.js";
import { getGraphicsSchema, programOptionKeys, shadowInt } from "./graphics_schema.js";
import { patchDayLine } from "./apply.js";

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
      // The patch-day strip above already says so when it is showing.
      warnEl.hidden = Boolean(patchDayLine(state.status));
    } else {
      warnEl.textContent = "";
      warnEl.hidden = true;
    }

    applyShadowDeps(false);
    renderShadowFeatureChips();
  }

  export function versionBlocksNative() {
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
    "track_mud",
    "track_blur",
    "sharp_scenery_shadows",
    "particle_optimization",
    "wet_tank_shading",
    "water_wakes",
    "fast_taa",
    "ssr_water_shader",
    "spread_bone_uploads",
    "pipeline_hash_opt",
  ]);

  // Measured VRAM / GPU costs from recorded benchmarks & product docs only. Never invent numbers for unmeasured options.
  export const FEATURE_COSTS = {
    dynamic_shadows: {
      gpu: "−18% to −36% shadow pass",
      scope: "Saved frames",
      detail: "Median shadow-resolve savings on saved frames (RX 9070 XT): dyn7 −17.85%, dyn18 −30.6%, vol1 −36.45%. Live FPS and VRAM delta not measured.",
    },
    sharp_scenery_shadows: {
      vram: "~340 MB VRAM",
      scope: "Documented estimate",
      detail: "Uses about 340 MB more video memory for extended scenery shadow detail. Isolated GPU timing not measured.",
    },
    screen_space_reflections: {
      gpu: "−22% GPU time",
      scope: "Saved frames · RX 9070 XT · 1440p",
      detail: "Holdout: 0.185 ms vs 0.238 ms stock (0.78×, 0 slower frames); a later holdout ratio was 0.791×. Saved frames only; live-game check open.",
    },
    ssr_surface_reflections: {
      gpu: "−24% ice/glossy",
      scope: "Saved frames · RX 9070 XT · 1440p",
      detail: "Holdout ratio 0.765× on ice and glossy surfaces (with Better reflections). Saved frames only.",
    },
    ssr_water_reflections: {
      gpu: "−21% water (with SSR)",
      scope: "Saved frames · RX 9070 XT · 1440p",
      detail: "Holdout ratio 0.786× when combined with Better reflections. On its own it costs slightly more GPU time than stock water reflections.",
    },
    wet_tank_shading: {
      gpu: "+0.3 to 0.7 ms GPU (wet tank)",
      scope: "Four saved frames · RX 9070 XT · 1440p",
      detail: "One wet tank adds up to 0.29 ms at the usual camera distance (0.76 and 0.80 ms in stock) and 0.34 or 0.69 ms when it fills the screen (0.91 and 1.36 ms in stock), most while streams bend. Without the streams, as on tanks farther away, the same frames add 0.09 to 0.21 ms, and a dry tank 0.02 to 0.05 ms; a far tank covers less of the screen and costs less. Several wet tanks close by cost more. Live FPS and CPU cost not measured.",
    },
    water_wakes: {
      gpu: "+0.08 ms GPU (wake in view)",
      scope: "Two saved frames · RX 9070 XT · 1440p",
      detail: "Drawing the water took 0.44 and 0.51 ms instead of 0.36 and 0.43 ms with a moving tank's wake close to the camera. Live FPS not measured.",
    },
    track_mud: {
      gpu: "+0.02 to 0.09 ms GPU",
      scope: "Four saved frames · RX 9070 XT · 1440p",
      detail: "Fully covered tracks, measured with an offline prototype: 17, 24, 58 and 85 µs, the last with about ten tanks in view. Live FPS and CPU cost not measured.",
    },
    track_blur: {
      gpu: "+0.15 to 0.3 ms GPU",
      scope: "One replay · RX 9070 XT · 1440p",
      detail: "At strength 5: 0.15 ms from the usual distance and 0.29 ms close up, plus 0.02 to 0.03 ms of CPU time. FPS not compared, as the display limited it.",
    },
    fast_taa: {
      vram: "~70 MB VRAM (1440p)",
      gpu: "−11.5% GPU time",
      scope: "Saved frames · 1440p",
      detail: "TAA V8 across 7 interleaved scenes: 175.4 µs vs 198.3 µs stock. About 70 MB VRAM at 2560×1440. Saved frames only; live check open.",
    },
    cpu_opt: {
      status: "No fixed VRAM/GPU cost",
      scope: "CPU pacing · live check open",
      detail: "Targets CPU frame-time spikes; live-game delta vs stock is not measured (Redshire replay V18 recorded 164.37 FPS mean, 121.34 1% / 91.44 0.1% lows).",
    },
    diagnostic_logs: {
      status: "No measurable FPS effect",
      scope: "Documented",
      detail: "Writes short log files (about 30 lines per session).",
    },
  };

  export function formatFeatureCost(key) {
    const entry = FEATURE_COSTS[key];
    if (!entry) return { measured: false, parts: ["Cost not measured"], scope: "", title: "No verified VRAM or GPU timing measurement recorded yet." };
    const parts = [entry.vram, entry.gpu, entry.status].filter(Boolean);
    return {
      measured: Boolean(entry.vram || entry.gpu),
      parts,
      scope: entry.scope || "",
      title: entry.detail || "",
    };
  }

  // Once, at start: neutral tier badges (plus amber Experimental badge) after each option's name, and measured cost line.
  export function renderTierBadges() {
    const schema = getGraphicsSchema(state);
    const tierByKey = new Map(schema.options.map((o) => [o.key, o.tier]));
    document.querySelectorAll(".option[data-option]").forEach((option) => {
      if (option.dataset.tierBadged) return;
      option.dataset.tierBadged = "1";
      const key = option.dataset.option;
      const tierKey = tierByKey.get(key) || (GAME_PROGRAM_OPTIONS.includes(key) ? "program" : "mod");
      const [label, title] = TIERS[tierKey] || TIERS.mod;
      const exp = EXPERIMENTAL_OPTIONS.has(key)
        ? ` <span class="pill-badge pill-amber tier-badge" title="Still being tested. Off by default.">Experimental</span>`
        : "";
      // A part listed under its parent needs no "Needs …" tag.
      const needs = option.closest?.(".option-parts") ? [] : schema.options.find((o) => o.key === key)?.requires || [];
      const need = needs.map((req) => ` <span class="pill-badge pill-neutral tier-badge option-dep">Needs ${escapeHtml(schema.options.find((o) => o.key === req)?.label || req)}</span>`).join("");
      option.querySelector(".option-text strong")?.insertAdjacentHTML("beforeend",
        ` <span class="pill-badge pill-neutral tier-badge" title="${title}">${label}</span>${exp}${need}`);

      const cost = formatFeatureCost(key);
      const textEl = option.querySelector(".option-text");
      if (textEl && typeof textEl.insertAdjacentHTML === "function") {
        const chips = cost.parts.map((part) => `<span class="option-cost-chip${cost.measured ? " is-measured" : ""}">${escapeHtml(part)}</span>`).join("");
        const scope = cost.scope ? ` <span class="option-cost-scope">${escapeHtml(cost.scope)}</span>` : "";
        textEl.insertAdjacentHTML("beforeend", `<span class="option-cost-line" title="${escapeHtml(cost.title)}">${chips}${scope}</span>`);
      }
    });
  }

  // What a preset sets: "default" everything off, "mods" the .wotmod options, "stable" those plus the Game
  // program options. Experimental options are never turned on by a preset.
  export function presetValue(opt, name) {
    if (name === "default" || EXPERIMENTAL_OPTIONS.has(opt.key)) return false;
    return name === "stable" || opt.tier === "mod";
  }

  const presetInput = (opt) => document.querySelector(`#panel-shadows .option[data-option="${opt.key}"] input[type="checkbox"]`);

  // True when the preset has nothing left to turn on. Game program options don't count on a blocked game version.
  export function hasPreset(name) {
    const blocked = versionBlocksNative();
    return getGraphicsSchema(state).options.every((opt) => opt.type !== "bool" || opt.tier === "diagnostic"
      || !presetValue(opt, name) || (blocked && opt.tier === "program") || (presetInput(opt)?.checked ?? true));
  }

  // Draft only; Apply does the rest.
  export function applyPreset(name) {
    const blocked = versionBlocksNative();
    for (const opt of getGraphicsSchema(state).options) {
      if (opt.type !== "bool" || opt.tier === "diagnostic") continue;
      const input = presetInput(opt);
      if (!input) continue;
      const on = presetValue(opt, name);
      if (on && blocked && opt.tier === "program" && !input.checked) continue;
      input.checked = on;
    }
  }

  export function resetShadowOption(key) {
    const opt = getGraphicsSchema(state).options.find((o) => o.key === key);
    if (!opt) return null;
    if (opt.key === "atlas_scale") {
      const target = document.querySelector(`input[name="atlasScale"][value="${shadowInt(opt, opt.default)}"]`);
      if (target) target.checked = true;
      return target;
    }
    const el = opt.dom_id ? $(opt.dom_id) : null;
    if (!el) return null;
    if (opt.type === "bool") {
      const want = Boolean(opt.default);
      if (want && versionBlocksNative() && opt.tier === "program" && !el.checked) return null;
      el.checked = want;
      return el;
    }
    if (opt.type === "int" && el.type === "range") {
      el.value = String(shadowInt(opt, opt.default));
      const shown = $(`${opt.dom_id}Value`);
      if (shown) shown.textContent = el.value;
      return el;
    }
    return null;
  }

  export function renderShadowFeatureChips() {
    const schema = getGraphicsSchema(state);
    const byKey = new Map(schema.options.map((o) => [o.key, o]));
    for (const group of document.querySelectorAll("#panel-shadows .option-group")) {
      const heading = group.querySelector("h2");
      const switches = group.querySelectorAll('.option input[role="switch"]');
      if (!heading || !switches.length) continue;
      const count = heading.querySelector("small") || heading.appendChild(document.createElement("small"));
      count.className = "muted";
      count.textContent = " " + [...switches].filter((input) => input.checked).length + " of " + switches.length + " on";
    }
    for (const btn of document.querySelectorAll('#graphicsNav button[role="tab"]')) {
      const panel = $(btn.getAttribute("aria-controls"));
      const switches = panel ? panel.querySelectorAll('input[type="checkbox"][role="switch"]') : [];
      const total = switches.length;
      let badge = btn.querySelector(".nav-count");
      if (!badge) {
        badge = document.createElement("span");
        badge.className = "nav-count";
        badge.setAttribute("aria-hidden", "true");
        btn.appendChild(badge);
      }
      if (total === 0) {
        badge.hidden = true;
      } else {
        const on = [...switches].filter((input) => input.checked).length;
        badge.hidden = false;
        badge.textContent = `${on}/${total}`;
      }
    }
    const features = state.status?.shadow_features;
    const draftSh = state.draft?.shadows || {};
    document.querySelectorAll("#panel-shadows [data-sh-state]").forEach((el) => {
      const key = el.dataset.shState;
      const found = shadowChipFor(key, features?.[key], draftSh, state.savedConfig?.shadows);
      const opt = byKey.get(key);
      let isModified = false;
      if (opt && opt.default !== undefined && opt.tier !== "diagnostic") {
        if (opt.type === "bool") {
          const cur = opt.default === true ? draftSh[key] !== false && Boolean(draftSh[key] ?? true) : Boolean(draftSh[key]);
          isModified = cur !== Boolean(opt.default);
        } else if (opt.type === "int") {
          isModified = shadowInt(opt, draftSh[key]) !== shadowInt(opt, opt.default);
        }
      }
      const chip = found
        ? `<span class="pill-badge ${found.chip[0]}"${found.detail ? ` title="${escapeHtml(found.detail)}"` : ""}>${found.chip[1]}</span>`
        : "";
      const resetBtn = isModified && !(opt?.tier === "program" && opt?.default === true && versionBlocksNative())
        ? `<button type="button" class="btn btn-ghost btn-xs option-reset" data-reset-option="${escapeHtml(key)}" title="Reset to default">Reset</button>`
        : "";
      el.innerHTML = `${chip}${resetBtn}`;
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

    for (const opt of schema.options) {
      if (opt.tier !== "program") continue;
      const el = elFor(opt.key);
      if (!el) continue;
      const missingReq = (opt.requires || []).some((req) => !elFor(req)?.checked);
      const depEl = el.closest?.(".option")?.querySelector?.(".option-dep");
      if (depEl) depEl.classList.toggle("is-satisfied", !missingReq);
      if (opt.type === "int") {
        el.disabled = missingReq;
        el.closest?.(".option-sub, .atlas-scale-wrap")?.classList?.toggle("is-disabled", missingReq);
        continue;
      }
      setOff(el, missingReq || (versionBlocked && !el.checked));
      if (opt.hint_id) {
        const vHint = versionBlocked && !el.checked ? "Needs an app update for this game version." : "";
        showHint(opt.hint_id, missingReq ? (opt.dependency_hint || "") : vHint);
      }
    }
  }

  // Better reflections does nothing without its parts, so switching it on starts with the two reflection parts.
  export function enableReflectionParts() {
    const parts = ["shSsrSurfaces", "shSsrWater", "shWaterSurface"].map((id) => $(id));
    if (parts.some((el) => el?.checked)) return;
    if (parts[0]) parts[0].checked = true;
    if (parts[1]) parts[1].checked = true;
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
    return out;
  }
