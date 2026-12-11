  function getVehicleState(key) {
    if (!state.vehicleTextures[key]) {
      state.vehicleTextures[key] = {
        textures: [],
        skinDirs: [],
        includeSkinsChassis: [],
        category: "all",
        loading: false,
        loaded: false,
      };
    }
    return state.vehicleTextures[key];
  }

  function syncVehicleSelectors() {
    const tanks = state.config?.tanks || [];
    if ($("tabCountVehicles")) $("tabCountVehicles").textContent = String(tanks.length);
    if (tanks.length && !tanks.some((t) => t.key === state.activeVehicle)) {
      state.activeVehicle = tanks[0].key;
    } else if (!tanks.length) {
      state.activeVehicle = "";
    }
    const emptyEl = $("vehiclesEmptyState");
    const wsEl = $("vehicleWorkspace");
    if (emptyEl) emptyEl.hidden = tanks.length > 0;
    if (wsEl) wsEl.hidden = tanks.length === 0;
    const strip = $("vehiclesListStrip");
    if (strip) {
      strip.innerHTML = tanks.map((t) => {
        const { pillClass } = tankStatusInfo(t);
        const dotCls = pillClass === "pill-green" ? "dot-green" : pillClass === "pill-red" ? "dot-red" : pillClass === "pill-neutral" ? "" : "dot-amber";
        const active = t.key === state.activeVehicle;
        return `<button type="button" class="map-chip ${active ? "active" : ""} ${t.enabled === false ? "disabled-chip" : ""}" role="tab" aria-selected="${active}" data-select-active-vehicle="${escapeHtml(t.key)}">
          <span class="map-chip-dot ${dotCls}"></span>
          <span>${escapeHtml(t.display_name || t.vehicle_dir || t.key)}</span>
          <span class="map-chip-meta">${escapeHtml(t.nation || "")}${t.tier ? ` · T${t.tier}` : ""}</span>
        </button>`;
      }).join("");
    }
  }

  function renderVehicleHeader(tank) {
    if (!tank) return;
    const { st, exists, synced, needsRebuild, checking, pillClass, pillText } = tankStatusInfo(tank);
    $("vehHeaderIcon").innerHTML = `<img class="vehicle-preview-image" src="/api/vehicle-icon?vehicle=${encodeURIComponent(tank.vehicle_dir)}" alt="" loading="lazy" />`;
    $("vehHeaderTitle").textContent = tank.display_name || tank.vehicle_dir || tank.key;
    $("vehHeaderDir").textContent = tank.vehicle_dir || "";
    const badge = $("vehHeaderBadge");
    badge.textContent = pillText;
    badge.className = `pill-badge ${pillClass}`;

    const vehState = getVehicleState(tank.key);
    const defs = defaultScales();
    const { amOverride, anmOverride, amScale, anmScale } = tankEffectiveScales(tank);
    const metaParts = [
      tank.nation || "",
      tank.tier ? `Tier ${tank.tier}` : "",
      `AM ${amScale}× · ANM ${anmScale === 1 ? "Stock (1×)" : `${anmScale}×`}`,
      exists ? `Local archive: ${formatBytes(st.size)}` : checking ? "Checking…" : "Not built yet",
      vehState.loaded ? `${vehState.textures.length} textures (AM + ANM)` : "",
      st.marked ? "MIP badges on" : "",
    ].filter(Boolean);
    $("vehHeaderMeta").textContent = metaParts.join(" · ");

    const amSel = $("vehAmScale");
    if (amSel) {
      amSel.options[0].textContent = `Default (${defs.tank_am_scale}×)`;
      amSel.value = amOverride == null ? "" : String(amOverride);
    }
    const anmSel = $("vehAnmScale");
    if (anmSel) {
      anmSel.options[0].textContent = defs.tank_anm_scale === 1 ? "Default (1× Stock)" : `Default (${defs.tank_anm_scale}×)`;
      anmSel.value = anmOverride == null ? "" : String(anmOverride);
    }

    $("vehOptEnabled").checked = tank.enabled !== false;
    $("vehOptChassis").checked = Boolean(tank.include_chassis);
    $("vehOptBadges").checked = Boolean(tank.mark_badges);

    const skinDirs = vehState.skinDirs || [];
    const garageVeh = state.garage?.available ? state.garage.vehicles?.[tank.vehicle_dir] : null;
    const equippedSkins = new Set(garageVeh?.skin_dirs || []);
    const styleNames = new Map((garageVeh?.styles || []).filter((style) => style.is_3d)
      .map((style) => [style.models_set, style.name]));
    const skinsRow = $("vehSkinsRow");
    const skinsToggles = $("vehSkinsToggles");
    if (skinDirs.length > 0) {
      const enabledSkins = new Set(tank.include_skins_chassis || []);
      skinsToggles.innerHTML = skinDirs.map((skin) => `
        <label class="toggle-row">
          <input type="checkbox" data-veh-skin-chassis="${escapeHtml(skin)}" ${enabledSkins.has(skin) ? "checked" : ""} />
          <span>${escapeHtml(styleNames.get(skin) || skin)}</span>
          ${equippedSkins.has(skin) ? '<span class="pill pill-accent">Equipped</span>' : ""}
        </label>
      `).join("");
      skinsRow.hidden = false;
    } else {
      skinsToggles.innerHTML = "";
      skinsRow.hidden = true;
    }

    renderVehicleAttachments(garageVeh);
    const garageCamosRow = $("vehGarageCamosRow");
    const garageCamosList = $("vehGarageCamosList");
    if (garageCamosRow && garageCamosList) {
      const vehCamos = garageVeh?.camos || [];
      garageCamosRow.hidden = false;
      if (!state.garage?.available) {
        garageCamosList.innerHTML = '<p class="muted">Garage data is unavailable. Open the game hangar to update it.</p>';
      } else if (!vehCamos.length) {
        garageCamosList.innerHTML = '<p class="muted">No matched equipped camouflage patterns in the garage snapshot.</p>';
      } else if (!state.camoCatalogLoaded) {
        garageCamosList.innerHTML = '<p class="muted">Loading camouflage patterns…</p>';
        loadCamoCatalog();
      } else {
        const textures = vehCamos.map((c) => state.camoCatalog.find((tex) => tex.entry === c.entry)).filter(Boolean);
        garageCamosList.innerHTML = vehCamos.map((c) => {
          const tex = textures.find((item) => item.entry === c.entry);
          const selected = state.camoSelection.has(c.entry);
          if (!tex) return `<p class="muted">${escapeHtml(c.name || c.entry)}: unavailable in this client</p>`;
          const reason = textureBuildLimit(tex, state.camoScale);
          const params = new URLSearchParams({ entry: tex.entry, variant: "vanilla", thumb: "1" });
          return `<article class="catalog-card camo-card">
            <button type="button" class="camo-card-preview" data-vehicle-camo-preview="${textures.indexOf(tex)}" aria-label="Inspect ${escapeHtml(tex.name)}"><img class="catalog-preview-image" src="/api/texture-image?${escapeHtml(params)}" alt="" loading="lazy" decoding="async"></button>
            <div class="catalog-card-name">${escapeHtml(c.name || tex.name)}</div>
            <div class="catalog-stats"><span class="pill">${escapeHtml(textureTargetLabel(tex, state.camoScale, reason))}</span>${tex.built ? '<span class="pill pill-green">Built</span>' : tex.cache_file ? '<span class="pill">Cached</span>' : ''}</div>
            <label class="toggle-row"><input type="checkbox" data-vehicle-camo="${escapeHtml(tex.entry)}" data-blocked="${Boolean(reason)}" ${selected ? 'checked' : ''} ${state.camoSaving || (reason && !selected) ? 'disabled' : ''}> ${escapeHtml(reason || 'Upscale')}</label>
          </article>`;
        }).join("");
        garageCamosList.onclick = (event) => {
          const button = event.target.closest("[data-vehicle-camo-preview]");
          if (button) openTextureComparison(textures, Number(button.dataset.vehicleCamoPreview));
        };
      }
    }

    const buildBtn = $("btnBuildVehicle");
    const tankDirty = isTankDirty(tank.key);
    buildBtn.textContent = (needsRebuild || tankDirty) ? "Rebuild & Sync" : (exists && synced ? "Synced ✓" : "Build & Sync");
    buildBtn.disabled = !canQueueTarget(tank.key) || (exists && synced && !needsRebuild && !tankDirty);
    $("btnVehicleRefresh").disabled = state.jobRunning || vehState.loading;
    $("btnDeleteVehicle").disabled = state.jobRunning;
  }

  function selectedAttachments() {
    return new Set(state.draft?.attachment_ids || []);
  }

  function renderVehicleAttachments(vehicle) {
    const row = $("vehGarageAttachmentsRow");
    const list = $("vehGarageAttachmentsList");
    const attachments = vehicle?.attachments || [];
    if (!row || !list) return;
    row.hidden = !vehicle || (state.garage?.attachments_available && !attachments.length);
    if (row.hidden) {
      list.replaceChildren();
      return;
    }
    if (!attachments.length) {
      list.innerHTML = '<p class="muted">Open the hangar with the updated core mod to detect equipped attachments.</p>';
      return;
    }
    const selected = selectedAttachments();
    const status = state.status?.attachments;
    const savedIds = new Set(state.savedConfig?.attachment_ids || []);
    const previews = [];
    list.innerHTML = attachments.map((item) => {
      const assets = item.textures || [];
      const previewButtons = assets.map((asset) => {
        const name = asset.entry.split("/").at(-1).replace(/\.dds$/i, "");
        const params = new URLSearchParams({ attachment: item.id, entry: asset.entry, variant: "vanilla", thumb: "1" });
        const index = previews.push({
          attachment: item.id, entry: asset.entry, name, fourcc: asset.format,
          vw: asset.width, vh: asset.height,
          built: Boolean(status?.built && savedIds.has(item.id)),
        }) - 1;
        return `<button type="button" class="camo-card-preview" data-attachment-preview="${index}" aria-label="Inspect ${escapeHtml(name)}">
          <img class="catalog-preview-image" src="/api/texture-image?${escapeHtml(params)}" alt="" loading="lazy" decoding="async">
        </button>`;
      }).join("");
      const checked = selected.has(item.id);
      return `<article class="catalog-card camo-card">
        <div class="catalog-card-name">${escapeHtml(item.name || item.id)}</div>
        ${previewButtons}
        <label class="toggle-row"><input type="checkbox" data-attachment-id="${item.id}" ${checked ? "checked" : ""} ${state.attachmentSaving || (!checked && !assets.length) ? "disabled" : ""}>
          ${assets.length ? "Upscale shared textures (2×)" : escapeHtml(item.blocked_reason || "No supported textures")}
        </label>
      </article>`;
    }).join("");
    list.onclick = (event) => {
      const button = event.target.closest("[data-attachment-preview]");
      if (button) openTextureComparison(previews, Number(button.dataset.attachmentPreview));
    };
  }

  function renderAttachmentPackage() {
    const section = $("attachmentPackage");
    const status = state.status?.attachments;
    const selected = selectedAttachments();
    section.hidden = !selected.size && !status?.installed && !status?.error;
    const messages = { build: "Build pending", sync: "Install pending", remove: "Removal pending" };
    $("attachmentPackageStatus").textContent = status?.error || messages[status?.action]
      || (status?.installed ? "Synced" : "Use Apply & Sync to build selected attachments");
    const badge = $("attachmentPackageBadge");
    if (badge) {
      badge.textContent = status?.error ? "Issue"
        : status?.action === "build" ? "Not built"
        : status?.action === "sync" ? "Needs sync"
        : status?.action === "remove" ? "Removal pending"
        : status?.installed ? `Synced · ${selected.size}` : `${selected.size} selected`;
      badge.className = `pill-badge ${
        status?.error ? "pill-red"
        : status?.action ? "pill-amber"
        : status?.installed ? "pill-green"
        : "pill-neutral"
      }`;
    }
    const names = new Map((status?.items || []).map((item) => [item.id, item.name]));
    $("attachmentPackageItems").innerHTML = [...selected].map((id) =>
      `<label class="toggle-row"><input type="checkbox" data-attachment-id="${id}" checked ${state.attachmentSaving ? "disabled" : ""}> ${escapeHtml(names.get(id) || `Attachment ${id}`)}</label>`
    ).join("");
  }

  function renderCurrentAttachmentSelections() {
    const tank = state.config?.tanks.find((item) => item.key === state.activeVehicle);
    renderVehicleAttachments(state.garage?.vehicles?.[tank?.vehicle_dir]);
    renderAttachmentPackage();
  }

  function vehicleShownTextures(tankKey) {
    const vehState = getVehicleState(tankKey);
    const q = ($("vehTexSearch")?.value || "").trim().toLowerCase();
    const tType = $("vehTexType")?.value || "all";
    const builtOnly = Boolean($("vehTexBuiltOnly")?.checked);
    const cachedOnly = Boolean($("vehTexCachedOnly")?.checked);
    return vehState.textures.filter((tex) => {
      if (q) {
        const hay = `${tex.name} ${tex.rel_base} ${tex.part_label || ""} ${tex.skin || ""} ${tex.pkg}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      if (vehState.category === "skins") {
        if (!tex.skin) return false;
      } else if (vehState.category !== "all" && tex.part !== vehState.category) {
        return false;
      }
      if (tType !== "all" && tex.tex_type !== tType) return false;
      if (builtOnly && !tex.built) return false;
      if (cachedOnly && !tex.cache_file) return false;
      return true;
    });
  }

  function renderVehicleCategories(tankKey) {
    const bar = $("vehCategoryBar");
    if (!bar) return;
    const vehState = getVehicleState(tankKey);
    const counts = {};
    let skinCount = 0;
    for (const tex of vehState.textures) {
      counts[tex.part || "other"] = (counts[tex.part || "other"] || 0) + 1;
      if (tex.skin) skinCount += 1;
    }
    const defs = [
      { id: "all", label: "All", count: vehState.textures.length },
      { id: "hull", label: "Hull", count: counts.hull || 0 },
      { id: "turret", label: "Turret", count: counts.turret || 0 },
      { id: "gun", label: "Gun", count: counts.gun || 0 },
      { id: "chassis", label: "Chassis", count: counts.chassis || 0 },
      { id: "other", label: "Other", count: counts.other || 0 },
    ].filter((p) => p.id === "all" || p.count > 0);
    if (skinCount > 0) defs.push({ id: "skins", label: "3D Styles", count: skinCount });
    if (!defs.some((p) => p.id === vehState.category)) vehState.category = "all";
    bar.innerHTML = defs.map((p) => `
      <button type="button" class="map-cat-pill ${vehState.category === p.id ? "active" : ""}" role="tab" aria-selected="${vehState.category === p.id}" data-veh-cat="${escapeHtml(p.id)}">
        <span>${escapeHtml(p.label)}</span>
        <span class="map-cat-count">${p.count}</span>
      </button>
    `).join("");
  }

  function renderActiveVehicleTextures() {
    const key = state.activeVehicle;
    syncVehicleSelectors();
    const tank = (state.config?.tanks || []).find((t) => t.key === key);
    if (!tank) return;
    renderVehicleHeader(tank);
    renderVehicleCategories(key);
    const vehState = getVehicleState(key);
    const grid = $("vehTexGrid");
    const summary = $("vehTexSummary");
    if (vehState.loading) {
      summary.textContent = "Inspecting vehicle DDS textures…";
      grid.innerHTML = "";
      return;
    }
    const shown = vehicleShownTextures(key);
    summary.textContent = `${shown.length} of ${vehState.textures.length} textures`;
    grid.innerHTML = shown.map((tex, idx) => {
      const params = new URLSearchParams({ entry: tex.entry, variant: "vanilla", pkg: tex.pkg, thumb: "1" });
      const subLabel = tex.skin ? `${tex.part_label} · 3D: ${tex.skin}` : (tex.part_label || tex.pkg);
      const statusPill = tex.skipped
        ? '<span class="pill">Stock (1×)</span>'
        : tex.built
          ? '<span class="pill pill-green">Built</span>'
          : tex.cache_file
            ? '<span class="pill">Cached</span>'
            : '<span class="pill">Pending</span>';
      const dimsLabel = tex.skipped ? `${tex.vw}×${tex.vh} (Vanilla)` : `${tex.vw}×${tex.vh} → ${tex.tw}×${tex.th}`;
      return `<article class="catalog-card camo-card ${tex.skipped ? "tex-card-skipped" : ""}">
        <button class="camo-card-preview" type="button" data-veh-texture="${idx}" aria-label="Compare ${escapeHtml(tex.name)}">
          <img class="catalog-preview-image" src="/api/texture-image?${escapeHtml(params)}" alt="" loading="lazy" decoding="async">
        </button>
        <div class="catalog-card-name">${escapeHtml(tex.name)}</div>
        <div class="catalog-card-dir" title="${escapeHtml(`${tex.rel_base} (${tex.pkg})`)}">${escapeHtml(subLabel)}</div>
        <div class="catalog-stats">
          <span class="pill">${dimsLabel}</span>
          <span class="pill">${escapeHtml(tex.tex_type)} · ${escapeHtml(tex.fourcc)}</span>
          ${statusPill}
        </div>
      </article>`;
    }).join("") || '<p class="muted">No matching textures for this vehicle.</p>';
    grid.onclick = (event) => {
      const button = event.target.closest("[data-veh-texture]");
      if (button) openTextureComparison(shown, Number(button.dataset.vehTexture));
    };
  }

  async function loadActiveVehicleTextures(tankKey = state.activeVehicle, { force = false } = {}) {
    syncVehicleSelectors();
    const key = state.activeVehicle;
    const tank = (state.config?.tanks || []).find((t) => t.key === key);
    if (!tank) return;
    const vehState = getVehicleState(key);
    renderVehicleHeader(tank);
    if (vehState.loaded && !force) {
      renderActiveVehicleTextures();
      return;
    }
    vehState.loading = true;
    renderActiveVehicleTextures();
    try {
      const { amScale, anmScale } = tankEffectiveScales(tank);
      const qs = new URLSearchParams({
        nation: tank.nation,
        vehicle_dir: tank.vehicle_dir,
        include_chassis: tank.include_chassis ? "1" : "0",
        include_skins_chassis: (tank.include_skins_chassis || []).join(","),
        am_scale: String(amScale),
        anm_scale: String(anmScale),
      });
      const data = await apiFetch(`/api/tank-textures?${qs}`);
      vehState.textures = data.textures || [];
      vehState.skinDirs = data.skin_dirs || [];
      vehState.includeSkinsChassis = data.include_skins_chassis || [];
      vehState.loaded = true;
    } catch (err) {
      $("vehTexSummary").textContent = `Texture scan error: ${err.message}`;
    } finally {
      vehState.loading = false;
      renderActiveVehicleTextures();
    }
  }

  let catalogRequest = 0;

  async function loadCatalog(rescan = false) {
    const request = ++catalogRequest;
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
      if (request !== catalogRequest) return;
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
      if (request === catalogRequest) $("catalogSummary").textContent = `Catalog error: ${err.message}`;
    }
  }

  function renderCatalogPage() {
    const garageOnly = Boolean($("catalogGarageOnly")?.checked);
    const garageVehicles = state.garage?.available ? (state.garage.vehicles || {}) : null;
    const garageWrap = $("catalogGarageWrap");
    if (garageWrap) {
      garageWrap.hidden = !garageVehicles;
      if (garageVehicles && $("catalogGarageLabel")) {
        const gCount = state.catalog.filter((v) => Boolean(garageVehicles[v.vehicle_dir])).length;
        $("catalogGarageLabel").textContent = `In My Garage (${gCount})`;
      }
    }
    const hintBanner = $("garageHintBanner");
    if (hintBanner) hintBanner.hidden = Boolean(state.garage?.available);

    const items = garageOnly && garageVehicles
      ? state.catalog.filter((v) => Boolean(garageVehicles[v.vehicle_dir]))
      : state.catalog;
    const totalPages = Math.max(1, Math.ceil(items.length / PAGE_SIZE));
    state.catalogPage = Math.min(state.catalogPage, totalPages);
    const start = (state.catalogPage - 1) * PAGE_SIZE;
    const slice = items.slice(start, start + PAGE_SIZE);

    $("catalogSummary").textContent = `${items.length} vehicle${items.length === 1 ? "" : "s"} • Page ${state.catalogPage} of ${totalPages}`;

    const configuredByDir = new Map((state.config?.tanks || []).map((t) => [`${t.nation}:${t.vehicle_dir}`, t]));
    const grid = $("catalogGrid");

    if (slice.length === 0) {
      grid.innerHTML = `<p class="muted">No matching vehicles found.</p>`;
    } else {
      grid.innerHTML = slice
        .map((v) => {
          const existingTank = configuredByDir.get(`${v.nation}:${v.vehicle_dir}`);
          const styleCount = Array.isArray(v.skin_dirs) ? v.skin_dirs.length : 0;
          const gVeh = garageVehicles ? garageVehicles[v.vehicle_dir] : null;
          const equipped3d = (gVeh?.styles || []).filter((s) => s.is_3d);
          const styleBadge = equipped3d.length > 0
            ? `<span class="pill pill-accent" title="Equipped 3D style: ${escapeHtml(equipped3d.map((s) => s.name).join(", "))}">3D: ${escapeHtml(equipped3d[0].name)}</span>`
            : "";
          return `
            <article class="catalog-card">
              ${vehiclePreview(v.vehicle_dir)}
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
                ${gVeh ? '<span class="pill pill-green">In Garage</span>' : ""}
                ${styleBadge}
              </div>
              ${existingTank
                ? `<button class="btn btn-secondary btn-sm" data-manage-added-tank="${escapeHtml(existingTank.key)}">Manage in My Vehicles</button>`
                : `<button
                    class="btn btn-primary btn-sm btn-add-catalog"
                    data-nation="${escapeHtml(v.nation)}"
                    data-dir="${escapeHtml(v.vehicle_dir)}"
                    data-name="${escapeHtml(v.display_name || v.vehicle_dir)}"
                    data-tier="${v.tier ?? ""}"
                  >+ Add to 4K</button>`}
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

  function switchVehicleView(view) {
    state.vehicleView = view === "catalog" ? "catalog" : "mine";
    document.querySelectorAll("[data-vehicle-view]").forEach((button) => {
      const active = button.dataset.vehicleView === state.vehicleView;
      button.classList.toggle("active", active);
      button.setAttribute("aria-selected", String(active));
    });
    $("myVehiclesView").hidden = state.vehicleView !== "mine";
    $("vehiclesCatalog").hidden = state.vehicleView !== "catalog";
    if (state.vehicleView === "mine") {
      loadActiveVehicleTextures(state.activeVehicle);
    } else if (state.catalog.length === 0) {
      loadCatalog();
    }
  }

  function savedTexturePaths(data) {
    return new Set([...data.missing, ...data.textures.filter((tex) => tex.selected).map((tex) => tex.entry)]);
  }

  // Textures cap at 4096 px (and atlases at 8192 px).
  const TEXTURE_CAP = 4096;
  const ATLAS_MAX_DIM = 8192;

  function requestedTextureScale(tex, scale) {
    if (typeof scale === "number") return scale;
    if (tex.coupled_scales) return Math.min(scale.scale, scale.normalScale);
    return tex.normal ? scale.normalScale : scale.scale;
  }

  function effectiveScale(tex, scale) {
    scale = requestedTextureScale(tex, scale);
    const longest = Math.max(tex.vw, tex.vh);
    const cap = TEXTURE_CAP;
    const atlasDim = Number(tex.atlas_max_dim || 0);
    const fits = (f) => longest * f <= cap && (!atlasDim || atlasDim * f <= ATLAS_MAX_DIM);
    if (scale === 4 && !fits(4) && fits(2)) return 2;
    return scale;
  }

  function textureBuildLimit(tex, scale) {
    if (tex.blocker) return tex.blocker;
    if (tex.supported === false) return "Unsupported layout";
    const cap = TEXTURE_CAP;
    const eff = effectiveScale(tex, scale);
    if (Math.max(tex.vw, tex.vh) * eff > cap) return `Exceeds ${cap} px`;
    if (tex.atlas_max_dim && tex.atlas_max_dim * eff > ATLAS_MAX_DIM) return `Exceeds ${ATLAS_MAX_DIM} px atlas`;
    return "";
  }

  function textureTargetLabel(tex, scale, limited) {
    const source = `${tex.vw}×${tex.vh}`;
    if (limited) return source;
    const eff = effectiveScale(tex, scale);
    const suffix = eff !== requestedTextureScale(tex, scale) ? ` (${eff}× cap)` : "";
    return `${source} → ${tex.vw * eff}×${tex.vh * eff}${suffix}`;
  }

  function unavailableTextures(textures, chosen, scale) {
    if (!chosen.size) return [];
    const available = new Set(textures.filter((tex) => chosen.has(tex.entry) && !textureBuildLimit(tex, scale)).map((tex) => tex.entry));
    return [...chosen].filter((entry) => !available.has(entry));
  }

  function selectionChanged(saved, chosen, savedScale, scale) {
    return saved !== null && (savedScale !== scale || saved.size !== chosen.size || [...chosen].some((entry) => !saved.has(entry)));
  }

  function camoSelectionChanged() {
    if (state.savedCamoSelection === null) return false;
    return selectionChanged(
      state.savedCamoSelection,
      state.camoSelection,
      state.savedCamoScaleOverride,
      state.camoScaleOverride,
    ) || state.savedCamoScale !== state.camoScale;
  }

  function updateCamoControls() {
    if (state.savedCamoSelection === null) return;
    const unavailable = unavailableTextures(state.camoCatalog, state.camoSelection, state.camoScale);
    $("camoScale").options[0].textContent = `Default (${defaultScales().camo_scale}×)`;
    $("camoScale").value = state.camoScaleOverride == null ? "" : String(state.camoScaleOverride);
    $("camoScale").disabled = state.camoSaving;
    $("btnCamoRescan").disabled = state.camoSaving;
    $("camoCatalogGrid").querySelectorAll("[data-camo-remove]").forEach((el) => { el.disabled = state.camoSaving; });
    $("vehGarageCamosList").querySelectorAll("[data-vehicle-camo]").forEach((el) => { el.disabled = state.camoSaving || (el.dataset.blocked === "true" && !el.checked); });
    $("camoOptEnabled").checked = state.config?.include_camos !== false;
    $("camoOptBadges").checked = Boolean(state.config?.camo_mark_badges);
    $("camoHeaderMeta").textContent = `${state.camoSelection.size} selected · ${state.camoScale}×`;
    $("camoSummary").textContent = unavailable.length ? `${unavailable.length} selected pattern(s) unavailable at this resolution. Remove them or restore their client files before building.` : "";
    $("btnRemoveMissingCamos").hidden = !unavailable.length;
    $("btnRemoveMissingCamos").disabled = state.camoSaving;
    $("btnBuildCatalogCamos").disabled = state.camoSaving || state.jobRunning || !state.camoSelection.size || Boolean(unavailable.length);
    const badge = targetBadgeState("camos");
    $("camoHeaderBadge").textContent = badge?.text || (camoSelectionChanged() ? "Unsaved" : state.status?.camos?.synced ? "Synced" : "Not synced");
    $("camoHeaderBadge").className = `pill-badge ${badge?.cls || (camoSelectionChanged() ? "pill-amber" : "pill-neutral")}`;
    updateApplySyncButton();
  }

  function renderCamoCatalog() {
    if (!state.camoCatalogLoaded) return;
    const items = state.camoCatalog.filter((tex) => state.camoSelection.has(tex.entry));
    const missing = [...state.camoSelection].filter((entry) => !state.camoCatalog.some((tex) => tex.entry === entry));
    $("camoCatalogGrid").innerHTML = items.map((tex, index) => {
      const params = new URLSearchParams({ entry: tex.entry, variant: "vanilla", thumb: "1" });
      const reason = textureBuildLimit(tex, state.camoScale);
      return `<article class="catalog-card camo-card"><button class="camo-card-preview" type="button" data-camo-preview="${index}" aria-label="Inspect ${escapeHtml(tex.name)}"><img class="catalog-preview-image" src="/api/texture-image?${escapeHtml(params)}" alt="" loading="lazy" decoding="async"></button><div class="catalog-card-name">${escapeHtml(tex.name)}</div><div class="catalog-stats"><span class="pill">${escapeHtml(textureTargetLabel(tex, state.camoScale, reason))}</span></div><label class="toggle-row"><input type="checkbox" data-camo-remove="${escapeHtml(tex.entry)}" checked> ${escapeHtml(reason || "Upscale")}</label></article>`;
    }).join("") + missing.map((entry) => `<article class="catalog-card"><div class="catalog-card-name">${escapeHtml(entry)}</div><p class="muted">Unavailable in this client</p><button type="button" class="btn btn-secondary btn-sm" data-camo-remove="${escapeHtml(entry)}">Remove</button></article>`).join("") || '<p class="muted">No patterns selected.</p>';
    $("camoCatalogGrid").onclick = (event) => {
      const preview = event.target.closest("[data-camo-preview]");
      if (preview) openTextureComparison(items, Number(preview.dataset.camoPreview));
      const remove = event.target.closest("button[data-camo-remove]");
      if (remove && !state.camoSaving) {
        state.camoSelection.delete(remove.dataset.camoRemove);
        syncCamoDraftFromSelection();
        renderCamoCatalog();
        renderMyTanks();
      }
    };
    updateCamoControls();
  }

  function addVehicleToConfig(nation, vehicleDir, displayName, tier) {
    if (!state.draft) return;
    const existingKeys = new Set((state.draft.tanks || []).map((t) => t.key));
    const keyBase = vehicleDir.replace(/^[A-Z][A-Za-z]*\d+_/, "").toLowerCase().replace(/[^a-z0-9]+/g, "_") || vehicleDir.toLowerCase();
    let key = keyBase;
    if (existingKeys.has(key)) {
      const nationKey = `${nation.toLowerCase()}_${keyBase}`;
      if (!existingKeys.has(nationKey)) {
        key = nationKey;
      } else {
        let suffix = 2;
        while (existingKeys.has(`${keyBase}_${suffix}`)) {
          suffix += 1;
        }
        key = `${keyBase}_${suffix}`;
      }
    }
    const catalogRec = state.catalog.find((v) => v.nation === nation && v.vehicle_dir === vehicleDir);
    const catalogSkins = new Set(catalogRec?.skin_dirs || []);
    const garageVeh = state.garage?.available ? state.garage.vehicles?.[vehicleDir] : null;
    const equippedSkinChassis = (garageVeh?.skin_dirs || []).filter((s) => catalogSkins.has(s));

    const newTank = {
      key,
      wotmod: `wotgim_tank_${key}.wotmod`,
      nation,
      vehicle_dir: vehicleDir,
      display_name: displayName,
      enabled: true,
      include_chassis: false,
      mark_badges: false,
      include_skins_chassis: equippedSkinChassis,
    };
    if (tier) newTank.tier = Number(tier);
    state.draft.tanks = [...(state.draft.tanks || []), newTank];
    state.activeVehicle = key;
    renderMyTanks();
    renderCatalogPage();
    updateApplySyncButton();
    toast(
      equippedSkinChassis.length > 0
        ? `Added ${displayName} with equipped 3D style chassis (click Save Config to save)`
        : `Added ${displayName} (click Save Config to save)`,
      "ok",
    );
  }
