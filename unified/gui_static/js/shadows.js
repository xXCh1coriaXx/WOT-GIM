  function renderShadows() {
    const sh = state.draft?.shadows || {};
    $("shDynamicShadows").checked = Boolean(sh.dynamic_shadows);
    $("shSoftScenery").checked = Boolean(sh.soft_scenery_shadows);
    $("shAO").checked = Boolean(sh.ambient_occlusion);
    $("shSSR").checked = Boolean(sh.screen_space_reflections);
    $("shWaterEffects").checked = Boolean(sh.water_effects);
    $("shTerrainVisuals").checked = Boolean(sh.terrain_visuals);

    $("shExePatch").checked = Boolean(sh.exe_shadow_patch);
    $("shExtendDetail").checked = Boolean(sh.extend_shadow_detail);
    $("shUniversalAtlas").checked = Boolean(sh.universal_atlas);
    $("shAtlasScale").value = String(sh.atlas_scale ?? 3);
    $("shSharpScenery").checked = Boolean(sh.sharp_scenery_shadows);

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
    if (ns.atlas_scale != null) {
      pills.push(`<span class="pill-badge pill-neutral">Detail: ${escapeHtml(ns.atlas_scale)}×</span>`);
    }
    if (pills.length === 0) {
      pills.push(`<span class="pill-badge pill-neutral">Status unavailable</span>`);
    }
    $("nativeStatusStrip").innerHTML = pills.join("");

    if (ns.expected_version) $("nativeNoteVersion").textContent = ns.expected_version;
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
    pending: ["pill-amber", "Ready to apply"],
    blocked: ["pill-red", "Can't apply"],
  };

  function shadowChipFor(key, info, draft, saved) {
    if (Boolean(draft?.[key]) !== Boolean(saved?.[key])) return { chip: SHADOW_CHIPS.pending, detail: "Apply to game to use this." };
    const chip = info && SHADOW_CHIPS[info.state];
    return chip ? { chip, detail: info.detail } : null;
  }

  function renderShadowFeatureChips() {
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
  function applyShadowDeps(fromUser) {
    const exe = $("shExePatch");
    const extend = $("shExtendDetail");
    const atlas = $("shUniversalAtlas");
    const sharp = $("shSharpScenery");
    if (fromUser && !exe.checked && extend.checked) {
      extend.checked = false;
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
  }

  function collectShadowsConfig() {
    return {
      ...(state.config?.shadows || {}),
      dynamic_shadows: $("shDynamicShadows").checked,
      soft_scenery_shadows: $("shSoftScenery").checked,
      ambient_occlusion: $("shAO").checked,
      screen_space_reflections: $("shSSR").checked,
      water_effects: $("shWaterEffects").checked,
      terrain_visuals: $("shTerrainVisuals").checked,
      exe_shadow_patch: $("shExePatch").checked,
      extend_shadow_detail: $("shExtendDetail").checked,
      universal_atlas: $("shUniversalAtlas").checked,
      atlas_scale: Number($("shAtlasScale").value) || 3,
      sharp_scenery_shadows: $("shSharpScenery").checked,
    };
  }
