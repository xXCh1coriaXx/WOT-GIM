(() => {
  "use strict";

  const PAGE_SIZE = 60;
  const MAX_LOG_LINES = 300;
  let comparison;

  const state = {
    status: null,
    config: null,
    availableModels: [],
    catalog: [],
    catalogPage: 1,
    jobRunning: false,
    drawerCollapsed: false,
    eventSource: null,
  };

  const $ = (id) => document.getElementById(id);

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function formatBytes(bytes) {
    if (bytes == null || Number.isNaN(Number(bytes))) return "—";
    const num = Number(bytes);
    if (num === 0) return "0 B";
    const units = ["B", "KB", "MB", "GB"];
    const i = Math.min(units.length - 1, Math.floor(Math.log(num) / Math.log(1024)));
    return `${(num / Math.pow(1024, i)).toFixed(i === 0 ? 0 : 1)} ${units[i]}`;
  }

  function toast(message, kind = "ok") {
    const el = document.createElement("div");
    el.className = `toast ${kind}`;
    el.textContent = message;
    $("toastContainer").appendChild(el);
    setTimeout(() => el.remove(), 4000);
  }

  async function apiFetch(url, options = {}) {
    const res = await fetch(url, {
      headers: { "Content-Type": "application/json", ...(options.headers || {}) },
      ...options,
    });
    const text = await res.text();
    let data = {};
    try {
      data = text ? JSON.parse(text) : {};
    } catch {
      data = { error: text };
    }
    if (!res.ok) {
      const err = new Error(data.error || data.message || `HTTP ${res.status}`);
      err.status = res.status;
      throw err;
    }
    return data;
  }

  // =========================================================================
  // Header & Status Strip
  // =========================================================================

  function renderHeader() {
    const s = state.status;
    if (!s) return;

    const client = s.client || {};
    const gameDir = client.game_dir ?? s.game_dir ?? "";
    const version = client.version ?? s.version;
    const valid = client.valid ?? client.game_dir_valid ?? s.game_dir_valid;
    const tq = s.preferences?.texture_quality ?? client.texture_quality ?? s.texture_quality;

    $("headerGamePath").textContent = gameDir || "Client path not configured";

    const verEl = $("pillVersion");
    verEl.textContent = version ? `WoT v${version}` : "WoT v?";
    verEl.className = `pill-badge ${valid === false ? "pill-red" : "pill-neutral"}`;

    const syncEl = $("pillSync");
    const syncRaw = (s.sync_state || s.sync_status || s.sync_health || "").toLowerCase();
    if (syncRaw === "synced" || syncRaw === "ok") {
      syncEl.textContent = "Synced";
      syncEl.className = "pill-badge pill-green";
    } else if (syncRaw === "outdated" || syncRaw === "patch_update_needed" || syncRaw === "stale") {
      syncEl.textContent = "Outdated";
      syncEl.className = "pill-badge pill-amber";
    } else {
      syncEl.textContent = s.sync_label || "Missing";
      syncEl.className = "pill-badge pill-red";
    }

    const tqEl = $("pillTexQuality");
    if (tq === 0 || tq === "0") {
      tqEl.textContent = "TEXTURE_QUALITY: 0 (Max)";
      tqEl.className = "pill-badge pill-green";
    } else if (tq != null) {
      tqEl.textContent = `TEXTURE_QUALITY: ${tq}`;
      tqEl.className = "pill-badge pill-amber";
    } else {
      tqEl.textContent = "TEXTURE_QUALITY: —";
      tqEl.className = "pill-badge pill-neutral";
    }

    const git = s.git || {};
    const gitEl = $("pillGit");
    if (git.branch || git.tag || git.commit) {
      const ref = git.tag || git.branch || "HEAD";
      const sha = git.commit ? ` @ ${git.commit}` : "";
      const dirty = git.dirty ? " *" : "";
      gitEl.textContent = `${ref}${sha}${dirty}`;
      gitEl.className = `pill-badge ${git.dirty ? "pill-amber" : "pill-blue"}`;
    } else {
      gitEl.textContent = "git: —";
      gitEl.className = "pill-badge pill-neutral";
    }

    setJobRunning(Boolean(s.job_running ?? state.jobRunning));
  }

  function setJobRunning(running) {
    state.jobRunning = running;
    $("btnPatchSync").disabled = running;
    $("btnRebuildCore").disabled = running;
    $("btnBuildAll").disabled = running;
    $("btnVerifyAll").disabled = running;
    $("btnSaveApplyCore").disabled = running;
    $("btnRestoreStock").disabled = running;
    $("btnCancelJob").hidden = !running;
    $("progressWrap").hidden = !running;
    $("sseDot").className = running ? "status-dot running" : "status-dot connected";
    if (!running) {
      $("activityStatusText").textContent = "Idle";
    }
  }

  // =========================================================================
  // Tab 1: My 4K Tanks & Unified Core Summary
  // =========================================================================

  function renderCoreSummary() {
    const cfg = state.config || {};
    const sh = cfg.shadows || {};
    const core = state.status?.core_wotmod || state.status?.core || {};
    const exists = core.built ?? core.exists ?? core.installed ?? false;
    const synced = core.synced ?? exists;

    $("coreSizePill").textContent = exists ? formatBytes(core.size) : "Not built";
    const syncPill = $("coreSyncPill");
    if (exists && synced) {
      syncPill.textContent = "Synced";
      syncPill.className = "pill-badge pill-green";
    } else if (exists) {
      syncPill.textContent = "Outdated";
      syncPill.className = "pill-badge pill-amber";
    } else {
      syncPill.textContent = "Missing";
      syncPill.className = "pill-badge pill-red";
    }

    const features = [
      { label: `VRAM: ${cfg.profile || "enthusiast"}`, on: (cfg.profile || "enthusiast") !== "stock" },
      { label: "Dynamic & Tree Shadows", on: Boolean(sh.dynamic_shadows) },
      { label: "Contact Shadows", on: Boolean(sh.contact_shadows) },
      { label: "Shallow Water", on: Boolean(sh.water_effects) },
      { label: "Terrain2 & No-Split", on: Boolean(sh.terrain_visuals) },
      { label: "CPU/I/O Tuning", on: Boolean(sh.cpu_io_tuning) },
      { label: "Frame Pacing", on: Boolean(sh.frame_pacing) },
    ];

    $("coreFeaturesList").innerHTML = features
      .map((f) => `<span class="feature-chip ${f.on ? "on" : ""}">${f.on ? "✓ " : ""}${escapeHtml(f.label)}</span>`)
      .join("");
  }

  function renderMyTanks() {
    renderCoreSummary();
    const cfg = state.config;
    const rawTanks = state.status?.tanks;
    const statusTanks = Array.isArray(rawTanks)
      ? Object.fromEntries(rawTanks.map((item) => [item.key, item]))
      : (rawTanks || {});
    const grid = $("myTanksGrid");
    if (!cfg) {
      grid.innerHTML = `<p class="muted">Loading configuration...</p>`;
      return;
    }

    const tanks = cfg.tanks || [];
    $("tabCountTanks").textContent = String(tanks.length);

    if (tanks.length === 0) {
      grid.innerHTML = `<div class="card"><p class="muted">No 4K tanks configured yet. Use "Browse All Client Tanks" to add vehicles.</p></div>`;
    } else {
      grid.innerHTML = tanks
        .map((t) => {
          const st = statusTanks[t.key] || {};
          const exists = st.built ?? st.exists ?? st.installed ?? false;
          const synced = st.synced ?? exists;
          let pillClass = "pill-red";
          let pillText = "Missing";
          if (exists && synced) {
            pillClass = "pill-green";
            pillText = "Synced";
          } else if (exists) {
            pillClass = "pill-amber";
            pillText = "Outdated";
          }
          const tierLabel = t.tier ? `Tier ${t.tier}` : "";
          return `
            <article class="card ${t.enabled === false ? "disabled-card" : ""}" data-tank-key="${escapeHtml(t.key)}">
              <div class="card-top">
                <div>
                  <h3 class="card-title">${escapeHtml(t.display_name || t.vehicle_dir || t.key)}</h3>
                  <div class="card-meta">
                    <span>${escapeHtml(t.nation || "—")}</span>
                    ${tierLabel ? `<span>• ${escapeHtml(tierLabel)}</span>` : ""}
                    <span>• ${escapeHtml(t.vehicle_dir || "")}</span>
                  </div>
                </div>
                <span class="pill-badge ${pillClass}">${pillText}</span>
              </div>

              <div class="card-file">
                <span>${escapeHtml(t.wotmod || `${t.key}_4k.wotmod`)}</span>
                <span>${exists ? formatBytes(st.size) : "Not built"}</span>
              </div>

              <div class="card-toggles">
                <label class="toggle-row">
                  <input type="checkbox" class="chk-tank-enabled" ${t.enabled !== false ? "checked" : ""} />
                  <span>Enabled</span>
                </label>
                <label class="toggle-row">
                  <input type="checkbox" class="chk-tank-chassis" ${t.include_chassis ? "checked" : ""} />
                  <span>Include Chassis</span>
                </label>
              </div>

              <div class="card-actions">
                <button class="btn btn-secondary btn-sm btn-inspect">Inspect / Preview</button>
                <button class="btn btn-primary btn-sm btn-build-single">Build Single</button>
                <button class="btn btn-danger-ghost btn-sm btn-remove-tank">Remove</button>
              </div>
            </article>
          `;
        })
        .join("");
    }

    const camosSt = state.status?.camos || {};
    const camosExists = camosSt.built;
    const selectedCamos = camosSt.selected_count;
    const camosLabel = camosSt.selected_count === 0 ? "None selected"
      : camosExists && !camosSt.selection_matches ? "Selection changed"
      : camosSt.synced ? "Synced" : camosExists ? "Built" : "Missing";
    $("camosCardContainer").innerHTML = `
      <article class="card ${cfg.include_camos === false ? "disabled-card" : ""}">
        <div class="card-top">
          <div>
            <h3 class="card-title">4K Camouflages &amp; 3D Style Patterns</h3>
            <div class="card-meta">${selectedCamos == null ? "Shared camouflage masks &amp; patterns" : `${selectedCamos} selected`}</div>
          </div>
          <span class="pill-badge ${camosSt.synced ? "pill-green" : "pill-neutral"}">${camosLabel}</span>
        </div>
        <div class="card-file">
          <span>camos_4k.wotmod</span>
          <span>${camosExists ? formatBytes(camosSt.size) : "Not built"}</span>
        </div>
        <div class="card-toggles">
          <label class="toggle-row">
            <input type="checkbox" id="chkCamosEnabled" ${cfg.include_camos !== false ? "checked" : ""} />
            <span>Include Camos in Build</span>
          </label>
        </div>
        <div class="card-actions">
          <button class="btn btn-secondary btn-sm" id="btnInspectCamos">Inspect / Select</button>
          <button class="btn btn-primary btn-sm" id="btnBuildCamos" ${camosSt.selected_count === 0 ? "disabled" : ""}>Build Selected</button>
        </div>
      </article>
    `;
  }

  async function saveConfigPatch(nextConfig) {
    const res = await apiFetch("/api/config", {
      method: "POST",
      body: JSON.stringify(nextConfig),
    });
    state.config = res.config || res;
    if (res.available_models) state.availableModels = res.available_models;
    await refreshStatus();
  }

  // =========================================================================
  // Texture Inspector Modal
  // =========================================================================

  async function loadTextureImage(url, alt, signal) {
    signal.throwIfAborted();
    const image = new Image();
    image.alt = alt;
    image.draggable = false;
    const cancel = () => image.removeAttribute("src");
    signal.addEventListener("abort", cancel, { once: true });
    image.src = url;
    try {
      await image.decode();
      return image;
    } finally {
      signal.removeEventListener("abort", cancel);
    }
  }

  function updateComparisonZoom() {
    const stage = $("comparisonStage");
    const image = stage.firstElementChild;
    if (!image) return;
    const zoom = $("comparisonZoom").value;
    const ratio = image.naturalWidth / image.naturalHeight;
    stage.dataset.zoom = zoom;
    stage.style.aspectRatio = ratio;
    stage.style.width = zoom === "fit"
      ? `min(100%, ${image.naturalWidth}px, ${58 * ratio}vh)`
      : `${image.naturalWidth * Number(zoom)}px`;
  }

  function updateComparisonView() {
    const stage = $("comparisonStage");
    const view = $("comparisonView");
    stage.dataset.view = view.disabled ? "" : view.value;
    $("comparisonSplit").disabled = stage.dataset.view !== "split";
  }

  function openTextureComparison(textures, index) {
    const dialog = $("textureComparison");
    comparison = { textures, index, pan: [0, 0] };
    $("comparisonSplit").value = 50;
    const stage = $("comparisonStage");
    stage.hidden = true;
    stage.style.setProperty("--split", "50%");
    $("comparisonZoom").value = "fit";
    $("comparisonView").value = "split";
    dialog.showModal();
    renderTextureComparison();
  }

  function navigateComparison(offset) {
    const index = comparison.index + offset;
    if (index < 0 || index >= comparison.textures.length) return;
    comparison.index = index;
    renderTextureComparison();
  }

  async function renderTextureComparison() {
    const { textures, index } = comparison;
    const tex = textures[index];
    comparison.controller?.abort();
    comparison.controller = new AbortController();
    const { signal } = comparison.controller;
    const viewport = $("comparisonViewport");
    const stage = $("comparisonStage");
    const zoom = $("comparisonZoom");
    const view = $("comparisonView");
    const status = $("comparisonStatus");
    const details = $("comparisonDetails");
    if (!stage.hidden) comparison.pan = [viewport.scrollLeft, viewport.scrollTop];
    $("comparisonPrevious").disabled = index === 0;
    $("comparisonNext").disabled = index === textures.length - 1;
    $("comparisonPosition").textContent = `${index + 1} / ${textures.length}`;
    $("comparisonTitle").textContent = tex.name;
    details.textContent = "";
    status.textContent = "Loading full-resolution textures…";
    status.hidden = false;
    stage.hidden = true;
    stage.replaceChildren();
    zoom.disabled = true;
    view.disabled = true;
    updateComparisonView();

    const imageUrl = (variant) => `/api/texture-image?${new URLSearchParams({ entry: tex.entry, variant, pkg: tex.pkg })}`;
    const loadUpscaled = async () => {
      if (tex.built) {
        try {
          const image = await loadTextureImage(imageUrl("built"), "Built upscaled texture", signal);
          return { image, source: "local build" };
        } catch (err) {
          if (signal.aborted || !tex.cache_file) throw err;
        }
      }
      if (!tex.cache_file) return null;
      const url = `/api/preview?${new URLSearchParams({ file: tex.cache_file, full: "1" })}`;
      const image = await loadTextureImage(url, "Cached upscaled texture", signal);
      return { image, source: "upscaling cache" };
    };
    const [vanilla, upscaled] = await Promise.allSettled([
      loadTextureImage(imageUrl("vanilla"), "Vanilla texture", signal),
      loadUpscaled(),
    ]);
    if (signal.aborted || !$("textureComparison").open) return;
    const original = vanilla.value;
    const result = upscaled.value;
    const dimensions = (image) => `${image.naturalWidth}×${image.naturalHeight}`;
    const labels = [];
    const messages = [];
    if (result) {
      stage.append(result.image);
      labels.push(`Upscaled ${dimensions(result.image)} · ${result.source}`);
    } else {
      messages.push(upscaled.status === "rejected"
        ? "The upscaled image could not be loaded."
        : "No upscaled image is available. Include this texture in a build to compare it.");
    }
    if (original) {
      original.className = "comparison-vanilla";
      stage.append(original);
      labels.unshift(`Vanilla ${dimensions(original)} · ${tex.pkg}`);
    } else {
      messages.push("The vanilla image could not be loaded.");
    }
    details.textContent = labels.join("  |  ");
    status.textContent = messages.join(" ");
    status.hidden = messages.length === 0;
    view.disabled = !original || !result;
    zoom.disabled = !original && !result;
    stage.hidden = zoom.disabled;
    updateComparisonView();
    updateComparisonZoom();
    viewport.scrollTo(...comparison.pan);
  }

  async function openInspector(tank = null) {
    const modal = $("inspectorModal");
    const isCamo = tank === null;
    $("inspectorTitle").textContent = isCamo ? "4K Camouflages & 3D Style Patterns" : `${tank.display_name || tank.vehicle_dir} — Textures`;
    $("inspectorSubtitle").textContent = isCamo
      ? "Choose the textures to include in the camouflage mod."
      : `${tank.nation} / ${tank.vehicle_dir} (Chassis: ${tank.include_chassis ? "Included" : "Excluded"})`;
    $("inspectorBody").innerHTML = `<p class="muted">Inspecting DDS headers from client .pkg archives...</p>`;
    modal.hidden = false;

    try {
      const endpoint = isCamo ? "/api/camo-textures" : `/api/tank-textures?${new URLSearchParams({
        nation: tank.nation,
        vehicle_dir: tank.vehicle_dir,
        include_chassis: tank.include_chassis ? "1" : "0",
      })}`;
      const data = await apiFetch(endpoint);
      const textures = data.textures || [];
      if (textures.length === 0) {
        $("inspectorBody").innerHTML = `<p class="muted">No HD textures found for this vehicle.</p>`;
        return;
      }

      const rows = textures
        .map((tex, index) => {
          const thumb = tex.cache_file
            ? `<img class="tex-thumb" src="/api/preview?file=${encodeURIComponent(tex.cache_file)}" alt="" loading="lazy" />`
            : "";
          const action = tex.built || tex.cache_file ? "Compare" : "View vanilla";
          return `
            <tr>
              ${isCamo ? `<td><input type="checkbox" data-camo-index="${index}" aria-label="Include ${escapeHtml(tex.name)} in build" ${tex.selected ? "checked" : ""}></td>` : ""}
              <td><button class="btn btn-secondary btn-sm" data-texture-index="${index}" aria-label="${action}: ${escapeHtml(tex.name)}">${thumb}${action}</button></td>
              <td><code>${escapeHtml(tex.rel_base || tex.name)}</code><br><span class="muted">${escapeHtml(tex.pkg || "")}</span></td>
              <td>${tex.vw}×${tex.vh} → <strong>${tex.tw}×${tex.th}</strong></td>
              <td><code>${escapeHtml(tex.fourcc || "")}</code> (${escapeHtml(tex.tex_type || "")})</td>
              <td><span class="pill-badge ${tex.cache_file ? "pill-green" : "pill-neutral"}">${tex.cache_file ? "Cached" : "Pending"}</span></td>
            </tr>
          `;
        })
        .join("");

      $("inspectorBody").innerHTML = `
        ${isCamo ? `<div class="camo-selection">
          <label class="toggle-row"><input type="checkbox" id="camoSelectAll"> Select all</label>
          <span class="muted camo-selection-status" id="camoSelectionStatus" role="status"></span>
          <button class="btn btn-primary btn-sm" id="btnSaveCamos" type="button">Save Selection</button>
        </div>` : ""}
        <table class="tex-table">
          <thead>
            <tr>
              ${isCamo ? "<th>Upscale</th>" : ""}
              <th>Preview</th>
              <th>Texture / Package</th>
              <th>Resolution (Vanilla → 4K)</th>
              <th>Format</th>
              <th>Cache</th>
            </tr>
          </thead>
          <tbody>${rows}</tbody>
        </table>
      `;
      $("inspectorBody").onclick = (event) => {
        const button = event.target.closest("[data-texture-index]");
        if (button) openTextureComparison(textures, Number(button.dataset.textureIndex));
      };
      if (isCamo) bindCamoSelection(textures);
    } catch (err) {
      $("inspectorBody").innerHTML = `<p class="log-err">Failed to inspect textures: ${escapeHtml(err.message)}</p>`;
    }
  }

  function bindCamoSelection(textures) {
    const boxes = [...$("inspectorBody").querySelectorAll("[data-camo-index]")];
    const all = $("camoSelectAll");
    const save = $("btnSaveCamos");
    const feedback = $("camoSelectionStatus");
    let saved = boxes.map((box) => box.checked);
    const update = () => {
      const count = boxes.filter((box) => box.checked).length;
      all.checked = count === boxes.length;
      all.indeterminate = count > 0 && !all.checked;
      save.disabled = boxes.every((box, index) => box.checked === saved[index]);
      feedback.textContent = `${count} of ${boxes.length} selected`;
    };
    for (const box of boxes) box.addEventListener("change", update);
    all.addEventListener("change", () => {
      for (const box of boxes) box.checked = all.checked;
      update();
    });
    save.addEventListener("click", async () => {
      save.disabled = true;
      all.disabled = true;
      for (const box of boxes) box.disabled = true;
      const selection = boxes.map((box) => box.checked);
      const camo_textures = textures.filter((_, index) => selection[index]).map((tex) => tex.entry);
      try {
        await saveConfigPatch({ ...state.config, camo_textures });
        saved = selection;
        toast("Camouflage selection saved");
      } catch (err) {
        toast(`Could not save camouflage selection: ${err.message}`, "err");
      } finally {
        all.disabled = false;
        for (const box of boxes) box.disabled = false;
        update();
      }
    });
    update();
  }

  // =========================================================================
  // Tab 2: Shadows, Visuals & Proxy
  // =========================================================================

  function renderShadows() {
    const sh = state.config?.shadows || {};
    $("shDynamicShadows").checked = Boolean(sh.dynamic_shadows);
    $("shContactShadows").checked = Boolean(sh.contact_shadows);
    $("shWaterEffects").checked = Boolean(sh.water_effects);
    $("shTerrainVisuals").checked = Boolean(sh.terrain_visuals);
    $("shCpuIoTuning").checked = Boolean(sh.cpu_io_tuning);
    $("shFramePacing").checked = Boolean(sh.frame_pacing);

    $("shProfile").value = sh.profile || "universal";
    $("shMaxFrameLatency").value = sh.max_frame_latency ?? 1;
    $("shExePatch").checked = Boolean(sh.exe_shadow_patch);
    $("shExtendDetail").checked = Boolean(sh.extend_shadow_detail);
    $("shGodrays").checked = Boolean(sh.volumetric_godrays);
    $("shAsmStatic").checked = Boolean(sh.asm_static_shadows);
    $("shUniversalAtlas").checked = Boolean(sh.universal_atlas);
    $("shAtlasScale").value = String(sh.atlas_scale ?? 2);

    const ns = state.status?.native_shadow || {};
    const pills = [];
    if (ns.profile != null) {
      pills.push(`<span class="pill-badge pill-blue">Profile: ${escapeHtml(ns.profile)}</span>`);
    }
    if (ns.exe_patched != null) {
      pills.push(`<span class="pill-badge ${ns.exe_patched ? "pill-green" : "pill-neutral"}">EXE: ${ns.exe_patched ? "Patched" : "Stock"}</span>`);
    }
    if (ns.proxy_installed != null) {
      pills.push(`<span class="pill-badge ${ns.proxy_installed ? "pill-green" : "pill-neutral"}">D3D11 Proxy: ${ns.proxy_installed ? "Installed" : "Not Installed"}</span>`);
    }
    if (ns.stock_backup != null) {
      pills.push(`<span class="pill-badge ${ns.stock_backup ? "pill-green" : "pill-amber"}">Backup: ${ns.stock_backup ? "Present" : "None"}</span>`);
    }
    if (pills.length === 0) {
      pills.push(`<span class="pill-badge pill-neutral">Native status unavailable</span>`);
    }
    $("nativeStatusStrip").innerHTML = pills.join("");
  }

  function collectShadowsConfig() {
    return {
      ...(state.config?.shadows || {}),
      dynamic_shadows: $("shDynamicShadows").checked,
      contact_shadows: $("shContactShadows").checked,
      water_effects: $("shWaterEffects").checked,
      terrain_visuals: $("shTerrainVisuals").checked,
      cpu_io_tuning: $("shCpuIoTuning").checked,
      frame_pacing: $("shFramePacing").checked,
      profile: $("shProfile").value,
      max_frame_latency: Math.max(1, Number($("shMaxFrameLatency").value) || 1),
      exe_shadow_patch: $("shExePatch").checked,
      extend_shadow_detail: $("shExtendDetail").checked,
      volumetric_godrays: $("shGodrays").checked,
      asm_static_shadows: $("shAsmStatic").checked,
      universal_atlas: $("shUniversalAtlas").checked,
      atlas_scale: Number($("shAtlasScale").value) || 2,
    };
  }

  // =========================================================================
  // Tab 3: Browse All Client Tanks
  // =========================================================================

  async function loadCatalog(rescan = false) {
    const q = $("catalogSearch").value.trim();
    const nation = $("catalogNation").value;
    const tier = $("catalogTier").value;
    const qs = new URLSearchParams();
    if (q) qs.set("q", q);
    if (nation) qs.set("nation", nation);
    if (tier) qs.set("tier", tier);
    if (rescan) qs.set("rescan", "1");

    $("catalogSummary").textContent = "Loading catalog...";
    try {
      const data = await apiFetch(`/api/catalog?${qs.toString()}`);
      state.catalog = data.vehicles || data.catalog || (Array.isArray(data) ? data : []);
      state.catalogPage = 1;

      if ($("catalogNation").options.length <= 1 && state.catalog.length > 0) {
        const nations = [...new Set(state.catalog.map((v) => v.nation).filter(Boolean))].sort();
        nations.forEach((n) => {
          const opt = document.createElement("option");
          opt.value = n;
          opt.textContent = n;
          $("catalogNation").appendChild(opt);
        });
      }
      if (!q && !nation && !tier) {
        $("tabCountCatalog").textContent = String(state.catalog.length);
      }
      renderCatalogPage();
    } catch (err) {
      $("catalogSummary").textContent = `Catalog error: ${err.message}`;
    }
  }

  function renderCatalogPage() {
    const items = state.catalog;
    const totalPages = Math.max(1, Math.ceil(items.length / PAGE_SIZE));
    state.catalogPage = Math.min(state.catalogPage, totalPages);
    const start = (state.catalogPage - 1) * PAGE_SIZE;
    const slice = items.slice(start, start + PAGE_SIZE);

    $("catalogSummary").textContent = `${items.length} vehicle${items.length === 1 ? "" : "s"} • Page ${state.catalogPage} of ${totalPages}`;

    const configuredDirs = new Set((state.config?.tanks || []).map((t) => `${t.nation}:${t.vehicle_dir}`));
    const grid = $("catalogGrid");

    if (slice.length === 0) {
      grid.innerHTML = `<p class="muted">No matching vehicles found.</p>`;
    } else {
      grid.innerHTML = slice
        .map((v) => {
          const added = configuredDirs.has(`${v.nation}:${v.vehicle_dir}`);
          const styleCount = Array.isArray(v.skin_dirs) ? v.skin_dirs.length : 0;
          return `
            <article class="catalog-card">
              <div class="catalog-card-head">
                <div>
                  <div class="catalog-card-name">${escapeHtml(v.display_name || v.vehicle_dir)}</div>
                  <div class="catalog-card-dir">${escapeHtml(v.vehicle_dir)}</div>
                </div>
                <span class="pill">T${v.tier ?? "?"}</span>
              </div>
              <div class="catalog-stats">
                <span class="pill">${escapeHtml(v.nation)}</span>
                <span class="pill">${v.hd_texture_count ?? 0} HD tex</span>
                ${styleCount > 0 ? `<span class="pill">${styleCount} 3D style${styleCount > 1 ? "s" : ""}</span>` : ""}
              </div>
              <button
                class="btn ${added ? "btn-secondary" : "btn-primary"} btn-sm btn-add-catalog"
                data-nation="${escapeHtml(v.nation)}"
                data-dir="${escapeHtml(v.vehicle_dir)}"
                data-name="${escapeHtml(v.display_name || v.vehicle_dir)}"
                data-tier="${v.tier ?? ""}"
                ${added ? "disabled" : ""}
              >
                ${added ? "Added to 4K" : "+ Add to 4K"}
              </button>
            </article>
          `;
        })
        .join("");
    }

    $("catalogPagination").innerHTML =
      totalPages > 1
        ? `
        <button class="btn btn-secondary btn-sm" id="btnPrevPage" ${state.catalogPage <= 1 ? "disabled" : ""}>Previous</button>
        <span class="muted">Page ${state.catalogPage} / ${totalPages}</span>
        <button class="btn btn-secondary btn-sm" id="btnNextPage" ${state.catalogPage >= totalPages ? "disabled" : ""}>Next</button>
      `
        : "";
  }

  async function addVehicleToConfig(nation, vehicleDir, displayName, tier) {
    if (!state.config) return;
    const keyBase = vehicleDir.replace(/^[A-Z][A-Za-z]*\d+_/, "").toLowerCase().replace(/[^a-z0-9]+/g, "_");
    const key = keyBase || vehicleDir.toLowerCase();
    const nextTanks = [
      ...(state.config.tanks || []),
      {
        key,
        wotmod: `${key}_4k.wotmod`,
        nation,
        vehicle_dir: vehicleDir,
        display_name: displayName,
        tier: tier ? Number(tier) : undefined,
        enabled: true,
        include_chassis: false,
        include_skins_chassis: [],
      },
    ];
    await saveConfigPatch({ ...state.config, tanks: nextTanks });
    renderMyTanks();
    renderCatalogPage();
    toast(`Added ${displayName} to My 4K Tanks`, "ok");
  }

  // =========================================================================
  // Tab 4: Settings & Git
  // =========================================================================

  function renderSettingsAndGit() {
    const cfg = state.config;
    if (cfg) {
      $("cfgGameDir").value = cfg.game_dir || "";
      const client = state.status?.client || {};
      const valid = client.valid ?? client.game_dir_valid ?? state.status?.game_dir_valid;
      const version = client.version ?? state.status?.version;
      const hint = $("cfgGameDirStatus");
      if (valid === true) {
        hint.textContent = `Valid WoT client detected (v${version || "?"})`;
        hint.className = "field-hint ok";
      } else if (valid === false) {
        hint.textContent = "Invalid or missing WoT client directory";
        hint.className = "field-hint err";
      } else {
        hint.textContent = "Save to validate client path";
        hint.className = "field-hint";
      }

      $("cfgProfile").value = cfg.profile || "enthusiast";
      $("cfgGpuId").value = cfg.gpu_id ?? 0;
      $("cfgECoresOnly").checked = cfg.e_cores_only !== false;
      $("cfgUseNpu").checked = cfg.use_npu !== false;
      $("cfgComputeMode").value = cfg.compute_mode || "gpu+npu";
      $("cfgIncludeCamos").checked = cfg.include_camos !== false;
      $("cfgMarkBadges").checked = Boolean(cfg.mark_badges);

      const models = state.availableModels.length > 0
        ? state.availableModels
        : [cfg.am_model, cfg.anm_model].filter(Boolean);

      const populateModelSelect = (el, selected) => {
        const opts = new Set(models);
        if (selected) opts.add(selected);
        el.innerHTML = [...opts]
          .map((m) => `<option value="${escapeHtml(m)}" ${m === selected ? "selected" : ""}>${escapeHtml(m)}</option>`)
          .join("");
      };

      populateModelSelect($("cfgAmModel"), cfg.am_model);
      populateModelSelect($("cfgAnmModel"), cfg.anm_model);
    }

    const compute = state.status?.compute;
    const badgesEl = $("computeStatusBadges");
    if (badgesEl) {
      if (compute) {
        const cpuLabel = compute.hybrid
          ? `${(compute.e_cores || []).length} E-cores (${(compute.p_cores || []).length} P-cores free)`
          : `${compute.total_cores ?? "?"} CPU cores`;
        const cpuCls = compute.hybrid ? "pill-blue" : "pill-neutral";
        const npuCls = compute.npu_available ? "pill-green" : "pill-neutral";
        const gpuCls = compute.igpu_available ? "pill-green" : "pill-neutral";
        badgesEl.innerHTML = [
          `<span class="pill-badge ${cpuCls}">${escapeHtml(cpuLabel)}</span>`,
          `<span class="pill-badge ${npuCls}">Intel AI Boost NPU: ${compute.npu_available ? "Ready" : "Unavailable"}</span>`,
          `<span class="pill-badge ${gpuCls}">OpenVINO GPU: ${compute.igpu_available ? "Ready" : "Unavailable"}</span>`,
        ].join("");
      } else {
        badgesEl.innerHTML = `<span class="pill-badge pill-neutral">Detecting hardware...</span>`;
      }
    }

    const git = state.status?.git || {};
    $("gitInfoGrid").innerHTML = `
      <dl class="git-grid" style="display:contents">
        <dt>Branch</dt><dd>${escapeHtml(git.branch || "—")}</dd>
        <dt>Tag</dt><dd>${escapeHtml(git.tag || "—")}</dd>
        <dt>Commit</dt><dd>${escapeHtml(git.commit || "—")}</dd>
        <dt>Working Tree</dt><dd>${git.dirty == null ? "—" : (git.dirty ? "Dirty (uncommitted changes)" : "Clean")}</dd>
      </dl>
    `;
  }

  // =========================================================================
  // SSE & Live Activity Drawer
  // =========================================================================

  function appendLog(line, level = "info") {
    const tail = $("logTail");
    const div = document.createElement("div");
    let cls = "log-info";
    if (level === "ok" || /\[OK\]|SUCCESS|PASS/i.test(line)) cls = "log-ok";
    else if (level === "warn" || /\[WARN\]|WARNING/i.test(line)) cls = "log-warn";
    else if (level === "err" || level === "error" || /\[ERR\]|ERROR|FAIL/i.test(line)) cls = "log-err";
    div.className = `log-line ${cls}`;
    div.textContent = line;
    tail.appendChild(div);
    while (tail.childElementCount > MAX_LOG_LINES) {
      tail.firstElementChild.remove();
    }
    tail.scrollTop = tail.scrollHeight;
  }

  function renderVerifyResults(checks) {
    const box = $("verifyResults");
    if (!Array.isArray(checks) || checks.length === 0) {
      box.hidden = true;
      box.innerHTML = "";
      return;
    }
    box.hidden = false;
    box.innerHTML = checks
      .map(
        (c) => `
        <div class="verify-item ${c.ok ? "ok" : "fail"}">
          <span>${c.ok ? "✓" : "✕"}</span>
          <div>
            <strong>${escapeHtml(c.name)}</strong>
            <div class="muted">${escapeHtml(c.detail || "")}</div>
          </div>
        </div>
      `
      )
      .join("");
  }

  function connectSSE() {
    if (state.eventSource) state.eventSource.close();
    const es = new EventSource("/api/events");
    state.eventSource = es;

    es.onopen = () => {
      $("sseDot").className = state.jobRunning ? "status-dot running" : "status-dot connected";
    };

    es.onerror = () => {
      $("sseDot").className = "status-dot";
    };

    es.addEventListener("log", (ev) => {
      try {
        const d = JSON.parse(ev.data);
        appendLog(d.line ?? d.message ?? ev.data, d.level);
      } catch {
        appendLog(ev.data);
      }
    });

    es.addEventListener("progress", (ev) => {
      try {
        const d = JSON.parse(ev.data);
        setJobRunning(true);
        const pct = d.total > 0 ? Math.round((d.current / d.total) * 100) : (d.percent ?? 0);
        $("progressFill").style.width = `${Math.min(100, Math.max(0, pct))}%`;
        $("progressLabel").textContent = d.label ? `${pct}% — ${d.label}` : `${pct}%`;
        $("activityStatusText").textContent = d.stage || d.label || "Running...";
      } catch {
        // ignore malformed progress
      }
    });

    es.addEventListener("verify_result", (ev) => {
      try {
        const d = JSON.parse(ev.data);
        renderVerifyResults(d.checks || []);
      } catch {
        // ignore
      }
    });

    es.addEventListener("done", (ev) => {
      setJobRunning(false);
      try {
        const d = JSON.parse(ev.data);
        if (d.checks) renderVerifyResults(d.checks);
        const ok = d.ok !== false;
        toast(d.message || (ok ? "Task completed" : "Task finished with errors"), ok ? "ok" : "err");
      } catch {
        toast("Task completed", "ok");
      }
      refreshStatus();
    });
  }

  // =========================================================================
  // Data Loading & Actions
  // =========================================================================

  async function refreshStatus() {
    try {
      state.status = await apiFetch("/api/status");
      renderHeader();
      renderMyTanks();
      renderShadows();
      renderSettingsAndGit();
    } catch (err) {
      toast(`Status error: ${err.message}`, "err");
    }
  }

  async function refreshConfig() {
    try {
      const data = await apiFetch("/api/config");
      state.config = data.config || data;
      state.availableModels = data.available_models || [];
      renderMyTanks();
      renderShadows();
      renderSettingsAndGit();
    } catch (err) {
      toast(`Config error: ${err.message}`, "err");
    }
  }

  async function triggerAction(url, body = null, label = "Job") {
    try {
      setJobRunning(true);
      $("activityStatusText").textContent = `${label}...`;
      if (url.includes("verify")) renderVerifyResults([]);
      await apiFetch(url, {
        method: "POST",
        body: body ? JSON.stringify(body) : undefined,
      });
    } catch (err) {
      setJobRunning(false);
      toast(err.status === 409 ? "Another job is already running" : `${label} failed: ${err.message}`, "warn");
    }
  }

  // =========================================================================
  // Event Wiring
  // =========================================================================

  function bindEvents() {
    // Tabs
    document.querySelectorAll(".tab-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const tab = btn.dataset.tab;
        document.querySelectorAll(".tab-btn").forEach((b) => {
          b.classList.toggle("active", b === btn);
          b.setAttribute("aria-selected", String(b === btn));
        });
        document.querySelectorAll(".tab-panel").forEach((p) => {
          p.classList.toggle("active", p.id === `panel-${tab}`);
        });
        if (tab === "catalog" && state.catalog.length === 0) {
          loadCatalog(false);
        }
      });
    });

    // Header Actions
    $("btnPatchSync").addEventListener("click", () => triggerAction("/api/actions/patch-sync", {}, "Patch Sync"));
    $("btnRebuildCore").addEventListener("click", () => triggerAction("/api/actions/apply-core", {}, "Rebuilding Core"));
    $("btnBuildAll").addEventListener("click", () =>
      triggerAction("/api/actions/build", { target: "all", mark: Boolean(state.config?.mark_badges) }, "Building All")
    );
    $("btnVerifyAll").addEventListener("click", () => triggerAction("/api/actions/verify", {}, "Verifying"));
    $("btnShutdown").addEventListener("click", async () => {
      try {
        await apiFetch("/api/shutdown", { method: "POST" });
        toast("Server shutting down. You may close this tab.", "warn");
      } catch (err) {
        toast(`Shutdown error: ${err.message}`, "err");
      }
    });

    // My Tanks Grid Delegation
    $("myTanksGrid").addEventListener("click", async (e) => {
      const card = e.target.closest("[data-tank-key]");
      if (!card || !state.config) return;
      const key = card.dataset.tankKey;
      const tank = (state.config.tanks || []).find((t) => t.key === key);
      if (!tank) return;

      if (e.target.closest(".btn-inspect")) {
        openInspector(tank);
      } else if (e.target.closest(".btn-build-single")) {
        triggerAction("/api/actions/build", { target: tank.key, mark: Boolean(state.config.mark_badges) }, `Building ${tank.display_name || tank.key}`);
      } else if (e.target.closest(".btn-remove-tank")) {
        const nextTanks = state.config.tanks.filter((t) => t.key !== key);
        await saveConfigPatch({ ...state.config, tanks: nextTanks });
        renderMyTanks();
        if (state.catalog.length > 0) renderCatalogPage();
        toast(`Removed ${tank.display_name || key}`, "ok");
      }
    });

    $("myTanksGrid").addEventListener("change", async (e) => {
      const card = e.target.closest("[data-tank-key]");
      if (!card || !state.config) return;
      const key = card.dataset.tankKey;
      const nextTanks = (state.config.tanks || []).map((t) => {
        if (t.key !== key) return t;
        if (e.target.classList.contains("chk-tank-enabled")) return { ...t, enabled: e.target.checked };
        if (e.target.classList.contains("chk-tank-chassis")) return { ...t, include_chassis: e.target.checked };
        return t;
      });
      await saveConfigPatch({ ...state.config, tanks: nextTanks });
      renderMyTanks();
    });

    // Camos Card Delegation
    $("camosCardContainer").addEventListener("click", (e) => {
      if (e.target.closest("#btnInspectCamos")) {
        openInspector();
      } else if (e.target.closest("#btnBuildCamos")) {
        triggerAction("/api/actions/build", { target: "camos" }, "Building Selected Camouflages");
      }
    });

    $("camosCardContainer").addEventListener("change", async (e) => {
      if (e.target.id === "chkCamosEnabled" && state.config) {
        await saveConfigPatch({ ...state.config, include_camos: e.target.checked });
        renderMyTanks();
        renderSettingsAndGit();
      }
    });

    // Shadows, Visuals & Proxy
    $("btnSaveApplyCore").addEventListener("click", async () => {
      if (!state.config) return;
      try {
        await saveConfigPatch({
          ...state.config,
          shadows: collectShadowsConfig(),
        });
        const applyNative = $("chkApplyNative").checked;
        await triggerAction("/api/actions/apply-core", { apply_native: applyNative }, "Applying Core");
      } catch (err) {
        toast(`Save & Apply failed: ${err.message}`, "err");
      }
    });

    $("btnRestoreStock").addEventListener("click", () =>
      triggerAction("/api/actions/stock", {}, "Restoring Stock")
    );

    // Catalog Filters & Actions
    let searchTimer = null;
    $("catalogSearch").addEventListener("input", () => {
      clearTimeout(searchTimer);
      searchTimer = setTimeout(() => loadCatalog(false), 200);
    });
    $("catalogNation").addEventListener("change", () => loadCatalog(false));
    $("catalogTier").addEventListener("change", () => loadCatalog(false));
    $("btnCatalogRescan").addEventListener("click", () => loadCatalog(true));

    $("catalogGrid").addEventListener("click", async (e) => {
      const btn = e.target.closest(".btn-add-catalog");
      if (!btn) return;
      await addVehicleToConfig(btn.dataset.nation, btn.dataset.dir, btn.dataset.name, btn.dataset.tier);
    });

    $("catalogPagination").addEventListener("click", (e) => {
      if (e.target.id === "btnPrevPage" && state.catalogPage > 1) {
        state.catalogPage -= 1;
        renderCatalogPage();
      } else if (e.target.id === "btnNextPage") {
        state.catalogPage += 1;
        renderCatalogPage();
      }
    });

    // Settings Form
    $("settingsForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      if (!state.config) return;
      try {
        await saveConfigPatch({
          ...state.config,
          game_dir: $("cfgGameDir").value.trim(),
          profile: $("cfgProfile").value,
          gpu_id: Number($("cfgGpuId").value) || 0,
          am_model: $("cfgAmModel").value,
          anm_model: $("cfgAnmModel").value,
          e_cores_only: $("cfgECoresOnly").checked,
          use_npu: $("cfgUseNpu").checked,
          compute_mode: $("cfgComputeMode").value,
          include_camos: $("cfgIncludeCamos").checked,
          mark_badges: $("cfgMarkBadges").checked,
        });
        $("settingsSaveMsg").textContent = "Saved";
        setTimeout(() => ($("settingsSaveMsg").textContent = ""), 2500);
        toast("Settings saved", "ok");
      } catch (err) {
        toast(`Failed to save settings: ${err.message}`, "err");
      }
    });

    // Inspector Modal
    $("btnCloseInspector").addEventListener("click", () => ($("inspectorModal").hidden = true));
    $("inspectorModal").addEventListener("click", (e) => {
      if (e.target === $("inspectorModal")) $("inspectorModal").hidden = true;
    });
    $("comparisonSplit").addEventListener("input", (e) => {
      $("comparisonStage").style.setProperty("--split", `${e.target.value}%`);
    });
    $("comparisonZoom").addEventListener("change", updateComparisonZoom);
    $("comparisonView").addEventListener("change", updateComparisonView);
    $("comparisonPrevious").addEventListener("click", () => navigateComparison(-1));
    $("comparisonNext").addEventListener("click", () => navigateComparison(1));
    const comparisonDialog = $("textureComparison");
    document.addEventListener("keydown", (e) => {
      if (!comparisonDialog.open || e.altKey || e.ctrlKey || e.metaKey) return;
      if (e.key === "[" || e.key === "]") {
        e.preventDefault();
        navigateComparison(e.key === "[" ? -1 : 1);
      } else if (!e.repeat && e.key.toLowerCase() === "v") {
        const view = $("comparisonView");
        if (view.disabled) return;
        e.preventDefault();
        view.value = view.value === "vanilla" ? "upscaled" : "vanilla";
        updateComparisonView();
      }
    });
    comparisonDialog.addEventListener("close", () => {
      if (comparisonDialog.open) return;
      comparison.controller.abort();
      comparison = undefined;
      $("comparisonStage").replaceChildren();
    });

    // Drawer Controls
    $("btnCancelJob").addEventListener("click", () => apiFetch("/api/actions/cancel", { method: "POST" }).catch(() => {}));
    $("btnClearLog").addEventListener("click", () => {
      $("logTail").innerHTML = "";
      renderVerifyResults([]);
    });
    $("btnToggleDrawer").addEventListener("click", () => {
      state.drawerCollapsed = !state.drawerCollapsed;
      $("activityDrawer").classList.toggle("collapsed", state.drawerCollapsed);
      $("btnToggleDrawer").textContent = state.drawerCollapsed ? "Expand" : "Collapse";
    });
  }

  // Init
  async function init() {
    bindEvents();
    connectSSE();
    await Promise.all([refreshConfig(), refreshStatus()]);
  }

  init();
})();
