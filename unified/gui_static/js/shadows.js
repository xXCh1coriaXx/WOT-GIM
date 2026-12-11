  function renderShadows() {
    const sh = state.draft?.shadows || {};
    $("shDynamicShadows").checked = Boolean(sh.dynamic_shadows);
    $("shSoftScenery").checked = Boolean(sh.soft_scenery_shadows);
    $("shWaterEffects").checked = Boolean(sh.water_effects);
    $("shTerrainVisuals").checked = Boolean(sh.terrain_visuals);
    $("shGroundRelief").checked = Boolean(sh.ground_relief);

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
      pills.push(`<span class="pill-badge ${exeCls}">EXE: ${escapeHtml(ns.exe_state)}</span>`);
    }
    const proxyStates = {
      current: ["pill-green", "Current"],
      outdated: ["pill-amber", "Outdated"],
      unrecognized: ["pill-red", "Unrecognized"],
      absent: ["pill-neutral", "Not installed"],
    };
    if (proxyStates[ns.proxy_state]) {
      const [cls, text] = proxyStates[ns.proxy_state];
      pills.push(`<span class="pill-badge ${cls}">D3D11 Proxy: ${text}</span>`);
    } else if (ns.proxy_installed != null) {
      pills.push(`<span class="pill-badge ${ns.proxy_installed ? "pill-green" : "pill-neutral"}">D3D11 Proxy: ${ns.proxy_installed ? "Installed" : "Not Installed"}</span>`);
    }
    if (ns.atlas_scale != null) {
      pills.push(`<span class="pill-badge pill-blue">Atlas: ${escapeHtml(ns.atlas_scale)}×</span>`);
    }
    if (pills.length === 0) {
      pills.push(`<span class="pill-badge pill-neutral">Native status unavailable</span>`);
    }
    $("nativeStatusStrip").innerHTML = pills.join("");

    const warnEl = $("nativeVersionWarn");
    if (warnEl) {
      if (ns.version_match === false) {
        const expected = ns.expected_version ? ` (${ns.expected_version})` : "";
        warnEl.textContent = `Installed WoT version does not match TankPort's verified native EXE version${expected}. VFS Core sync still works.`;
        warnEl.hidden = false;
      } else {
        warnEl.textContent = "";
        warnEl.hidden = true;
      }
    }

    applyShadowDeps(false);
    renderShadowFeatureChips();
  }

  const SHADOW_CHIPS = {
    applied: ["pill-green", "Applied"],
    pending: ["pill-amber", "Pending apply"],
    blocked: ["pill-red", "Blocked"],
    inactive: ["pill-neutral", "Inactive"],
  };

  function renderShadowFeatureChips() {
    const features = state.status?.shadow_features;
    document.querySelectorAll("#panel-shadows [data-sh-state]").forEach((el) => {
      const info = features?.[el.dataset.shState];
      const chip = info && SHADOW_CHIPS[info.state];
      el.innerHTML = chip
        ? `<span class="pill-badge ${chip[0]}"${info.detail ? ` title="${escapeHtml(info.detail)}"` : ""}>${chip[1]}</span>`
        : "";
    });
  }

  // Keeps dependent controls consistent. Only a user edit changes values; a render
  // shows the saved config as-is (greyed out with a hint if it is inconsistent).
  function applyShadowDeps(fromUser) {
    const exe = $("shExePatch");
    const extend = $("shExtendDetail");
    const atlas = $("shUniversalAtlas");
    if (fromUser && !exe.checked && extend.checked) {
      extend.checked = false;
    }
    const setOff = (el, off, wrapSel) => {
      el.disabled = off;
      el.closest(wrapSel)?.classList.toggle("is-disabled", off);
    };
    setOff(extend, !exe.checked, ".toggle-card");
    setOff($("shAtlasScale"), !atlas.checked, ".atlas-scale-wrap");
    setOff($("shSharpScenery"), !atlas.checked, ".toggle-row");

    const showHint = (id, text) => {
      const el = $(id);
      el.textContent = text || "";
      el.hidden = !text;
    };
    showHint("shExtendDetailHint", !exe.checked ? "Needs EXE Shadow Patch" : "");
  }

  function collectShadowsConfig() {
    return {
      ...(state.config?.shadows || {}),
      dynamic_shadows: $("shDynamicShadows").checked,
      soft_scenery_shadows: $("shSoftScenery").checked,
      water_effects: $("shWaterEffects").checked,
      terrain_visuals: $("shTerrainVisuals").checked,
      ground_relief: $("shGroundRelief").checked,
      exe_shadow_patch: $("shExePatch").checked,
      extend_shadow_detail: $("shExtendDetail").checked,
      universal_atlas: $("shUniversalAtlas").checked,
      atlas_scale: Number($("shAtlasScale").value) || 3,
      sharp_scenery_shadows: $("shSharpScenery").checked,
    };
  }
