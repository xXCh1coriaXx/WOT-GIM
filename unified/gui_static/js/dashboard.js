  function renderCoreSummary() {
    const cfg = state.config || {};
    const sh = cfg.shadows || {};
    const core = state.status?.core_wotmod || state.status?.core || {};
    const exists = core.built ?? core.exists ?? core.installed ?? false;
    const synced = core.synced ?? exists;

    $("coreSizePill").textContent = !state.status ? "Checking…" : exists ? formatBytes(core.size) : "Not built";
    const syncPill = $("coreSyncPill");
    const activeCore = targetBadgeState("core");
    if (!state.status) {
      syncPill.textContent = "Checking…";
      syncPill.className = "pill-badge pill-neutral";
    } else if (activeCore) {
      syncPill.textContent = activeCore.text;
      syncPill.className = `pill-badge ${activeCore.cls}`;
    } else if (exists && core.rebuild) {
      syncPill.textContent = "Rebuild needed";
      syncPill.className = "pill-badge pill-amber";
    } else if (exists && synced) {
      syncPill.textContent = "Synced";
      syncPill.className = "pill-badge pill-green";
    } else if (exists) {
      syncPill.textContent = "Outdated";
      syncPill.className = "pill-badge pill-amber";
    } else {
      syncPill.textContent = "Missing";
      syncPill.className = "pill-badge pill-red";
    }
    if ($("btnRebuildCore")) $("btnRebuildCore").disabled = !canQueueTarget("core");

    const features = [
      { label: `VRAM: ${cfg.profile || "enthusiast"}`, on: (cfg.profile || "enthusiast") !== "stock" },
      { label: "Dynamic & Tree Shadows", on: Boolean(sh.dynamic_shadows) },
      { label: "Soft Scenery Shadows", on: Boolean(sh.soft_scenery_shadows) },
      { label: "Shallow Water Effects", on: Boolean(sh.water_effects) },
      { label: "Terrain Blending", on: Boolean(sh.terrain_visuals) },
      { label: "Detailed Ground Relief", on: Boolean(sh.ground_relief) },
    ];
    const precache = state.status?.game_log_precache;
    if (precache?.checked && precache.enabled_zero === false) {
      features.push({
        label: "Precache: active (check game.log)",
        on: false,
        title: precache.line || "Texture precaching is active in game.log",
      });
    }

    $("coreFeaturesList").innerHTML = features
      .map((f) => `<span class="feature-chip ${f.on ? "on" : ""}"${f.title ? ` title="${escapeHtml(f.title)}"` : ""}>${f.on ? "✓ " : ""}${escapeHtml(f.label)}</span>`)
      .join("");
  }

  function renderWotmodInventory() {
    const table = $("wotmodInventoryTable");
    if (!table) return;
    const status = state.status;
    const files = status?.wotmod_files;
    const message = $("wotmodInventoryState");
    if (!files) {
      table.hidden = true;
      message.hidden = false;
      message.textContent = "Checking package files…";
      return;
    }

    const packages = new Map();
    const item = (name) => {
      const key = name.toLowerCase();
      if (!packages.has(key)) packages.set(key, { name });
      return packages.get(key);
    };
    const configured = [
      [status.core?.wotmod, "Unified Core"],
      [status.replay_studio?.wotmod, "Camera Studio"],
      [status.camos?.wotmod, "Camouflages"],
      [status.attachments?.wotmod, "3D Attachments"],
      ...(status.tanks || []).map((tank) => [tank.wotmod, tank.display_name]),
    ];
    for (const [name, label] of configured) {
      if (name) item(name).label = label;
    }
    for (const source of ["output", "installed"]) {
      const entries = Object.entries(files[source] || {}).sort(([a], [b]) => a.localeCompare(b));
      for (const [name, size] of entries) {
        const row = item(name);
        row.name = name;
        row[source] = size;
      }
    }

    const version = status.client?.version;
    $("wotmodInstalledHeading").textContent = version ? `Installed · ${version}` : "Installed";
    const fileCell = (source, size, missing) => {
      if (size != null) return formatBytes(size);
      return `<span class="muted">${files[source] == null ? "Unavailable" : missing}</span>`;
    };
    $("wotmodInventoryRows").innerHTML = [...packages.values()].map(({ name, label, output, installed }) => `
      <tr>
        <th scope="row">
          ${label ? `<span>${escapeHtml(label)}</span>` : ""}
          <code>${escapeHtml(name)}</code>
        </th>
        <td>${fileCell("output", output, "Not built")}</td>
        <td>${fileCell("installed", installed, "Not installed")}</td>
      </tr>
    `).join("");
    table.hidden = packages.size === 0;
    message.hidden = packages.size > 0;
    message.textContent = "No WOTMOD packages found.";
  }

  let indexedTanks;
  let statusByTank = {};

  function tankStatusInfo(t) {
    const rawTanks = state.status?.tanks;
    if (rawTanks !== indexedTanks) {
      indexedTanks = rawTanks;
      statusByTank = Array.isArray(rawTanks)
        ? Object.fromEntries(rawTanks.map((item) => [item.key, item]))
        : (rawTanks || {});
    }
    const st = statusByTank[t.key] || {};
    const exists = st.built ?? st.exists ?? st.installed ?? false;
    const synced = st.synced ?? exists;
    const needsRebuild = Boolean(exists && (st.rebuild || (st.marked != null && Boolean(st.marked) !== Boolean(t.mark_badges))));
    const checking = !state.status;
    let pillClass = "pill-red";
    let pillText = "Missing";
    const activeTank = targetBadgeState(t.key);
    if (checking) {
      pillClass = "pill-neutral";
      pillText = "Checking…";
    } else if (activeTank) {
      pillClass = activeTank.cls;
      pillText = activeTank.text;
    } else if (needsRebuild) {
      pillClass = "pill-amber";
      pillText = "Rebuild needed";
    } else if (exists && synced) {
      pillClass = "pill-green";
      pillText = "Synced";
    } else if (exists) {
      pillClass = "pill-amber";
      pillText = "Outdated";
    }
    return { st, exists, synced, needsRebuild, checking, pillClass, pillText };
  }

  function renderMyTanks() {
    renderCoreSummary();
    renderWotmodInventory();
    const cfg = state.config;
    const grid = $("myTanksGrid");
    if (!cfg) {
      grid.innerHTML = `<p class="muted">Loading configuration...</p>`;
      return;
    }

    const tanks = cfg.tanks || [];
    if ($("tabCountVehicles")) $("tabCountVehicles").textContent = String(tanks.length);

    if (tanks.length === 0) {
      grid.innerHTML = `<div class="card"><p class="muted">No 4K tanks configured yet. Click "+ Add Vehicle" to browse the client catalog.</p></div>`;
    } else {
      grid.innerHTML = tanks
        .map((t) => {
          const { st, exists, needsRebuild, checking, pillClass, pillText } = tankStatusInfo(t);
          const { amScale, anmScale } = tankEffectiveScales(t);
          const scaleLabel = `AM ${amScale}× · ANM ${anmScale === 1 ? "Stock" : `${anmScale}×`}`;
          const tierLabel = t.tier ? `Tier ${t.tier}` : "";
          const buildDisabled = !canQueueTarget(t.key);
          return `
            <article class="card ${t.enabled === false ? "disabled-card" : ""}" data-tank-key="${escapeHtml(t.key)}">
              ${vehiclePreview(t.vehicle_dir)}
              <div class="card-top">
                <div>
                  <h3 class="card-title">${escapeHtml(t.display_name || t.vehicle_dir || t.key)}</h3>
                  <div class="card-meta">
                    <span>${escapeHtml(t.nation || "—")}</span>
                    ${tierLabel ? `<span>• ${escapeHtml(tierLabel)}</span>` : ""}
                    <span>• ${escapeHtml(t.vehicle_dir || "")}</span>
                  </div>
                </div>
                <span class="pill-badge ${pillClass}" data-tank-badge="${escapeHtml(t.key)}">${pillText}</span>
              </div>

              <div class="card-file">
                <span>${escapeHtml(t.wotmod || `wotgim_tank_${t.key}.wotmod`)}</span>
                <span>${scaleLabel} · ${exists ? `${formatBytes(st.size)}${t.include_chassis ? " · Chassis" : ""}${st.marked ? " · MIP badges" : ""}` : checking ? "Checking…" : "Not built"}</span>
              </div>

              <div class="card-actions">
                <label class="toggle-row">
                  <input type="checkbox" class="chk-tank-enabled" ${t.enabled !== false ? "checked" : ""} />
                  <span>Enabled</span>
                </label>
                <button class="btn btn-secondary btn-sm" data-manage-tank="${escapeHtml(t.key)}">Manage</button>
                <button class="btn btn-primary btn-sm btn-build-single" ${buildDisabled ? "disabled" : ""}>${needsRebuild ? "Rebuild" : "Build &amp; Sync"}</button>
              </div>
            </article>
          `;
        })
        .join("");
    }

    const camosSt = state.status?.camos || {};
    const camosExists = camosSt.built;
    const selectedCamos = camosSt.selected_count;
    const rebuildCamos = selectedCamos > 0 && camosExists && (
      Boolean(camosSt.rebuild) ||
      !camosSt.selection_matches ||
      (camosSt.marked != null && Boolean(camosSt.marked) !== Boolean(cfg.camo_mark_badges))
    );
    const activeCamos = targetBadgeState("camos");
    const camosLabel = activeCamos ? activeCamos.text
      : selectedCamos == null ? "Checking…"
      : camosSt.error ? "Check selection"
      : selectedCamos === 0 ? "None selected"
      : rebuildCamos ? "Rebuild needed"
      : camosSt.synced ? "Synced" : camosExists ? "Built" : "Not built";
    const camosCls = activeCamos ? activeCamos.cls
      : camosSt.error ? "pill-red" : rebuildCamos ? "pill-amber" : camosSt.synced ? "pill-green" : "pill-neutral";
    const garageEquipped = state.garage?.available ? (state.garage.equipped_camo_entries || []) : [];
    const configuredCamos = new Set(cfg.camo_textures || []);
    const missingGarageCamos = state.savedCamoSelection
      ? garageEquipped.filter((e) => !state.camoSelection.has(e)).length
      : garageEquipped.filter((e) => !configuredCamos.has(e)).length;
    $("camosCardContainer").innerHTML = `
      <article class="card package-summary ${cfg.include_camos === false ? "disabled-card" : ""}" aria-labelledby="camoSummaryTitle">
        <div>
          <div class="core-title-row">
            <h2 class="card-title" id="camoSummaryTitle">Camouflages &amp; Style Patterns</h2>
            <span class="pill-badge ${camosCls}" id="camosSummaryBadge">${camosLabel}</span>
          </div>
          <div class="card-meta">
            ${selectedCamos == null ? "" : `<span>${selectedCamos} selected</span>`}
            ${camosSt.error ? `<span>${escapeHtml(camosSt.error)}</span>` : ""}
            ${missingGarageCamos > 0 ? `<span class="pill pill-accent">${missingGarageCamos} equipped in garage not selected</span>` : ""}
            ${camosExists ? `<code>${escapeHtml(camosSt.wotmod || "wotgim_camos.wotmod")}</code><span>${formatBytes(camosSt.size)}${camosSt.marked ? " · MIP badges" : ""}</span>` : ""}
          </div>
        </div>
        <div class="card-actions">
          <label class="toggle-row">
            <input type="checkbox" id="chkCamosEnabled" ${cfg.include_camos !== false ? "checked" : ""} />
            <span>Enabled</span>
          </label>
          <button class="btn btn-secondary btn-sm" id="btnInspectCamos">Manage</button>
          <button class="btn btn-primary btn-sm" id="btnBuildCamos" ${selectedCamos === 0 || !canQueueTarget("camos") ? "disabled" : ""}>${rebuildCamos ? "Rebuild" : "Build &amp; Sync"}</button>
        </div>
      </article>
    `;
    syncVehicleSelectors();
    if ($("panel-vehicles")?.classList.contains("active") && state.vehicleView === "mine") {
      const activeTank = tanks.find((t) => t.key === state.activeVehicle);
      if (activeTank) renderVehicleHeader(activeTank);
    }
  }
