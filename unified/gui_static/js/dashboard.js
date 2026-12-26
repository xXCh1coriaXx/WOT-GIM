import { apiFetch } from "./api.js";
import { syncCamoDraftFromSelection, tankEffectiveScales } from "./core.js";
import { $, escapeHtml, formatBytes, PAGE_SIZE, state, toast } from "./state.js";
import { countGraphicsOptions, GRAPHICS_OPTION_KEYS } from "./apply.js";
import { latestPlayedByVehicle } from "./replay_list.js";
import {
  compareTanks, equippedStyleSummary, isRecentlyPlayed, nationLabel, normalizeSearch,
  sizeLabelReminderInfo, TANK_EDITS, tankInfo,
} from "./tanks.js";
import { canQueueTarget, targetBadgeState, updateApplyArea } from "./draft.js";
import { showPage } from "./shell.js";
import { renderVehicleHeader, syncVehicleSelectors } from "./vehicles.js";

  // The graphics pack row inside "Package files".
  function renderCoreSummary() {
    const core = state.status?.core_wotmod || state.status?.core || {};
    const exists = core.built ?? core.exists ?? core.installed ?? false;
    const synced = core.synced ?? exists;
    const el = $("coreStatus");
    const active = targetBadgeState("core");
    let text = "In game";
    let cls = "pill-green";
    if (!state.status) [text, cls] = ["Checking…", "pill-neutral"];
    else if (active) [text, cls] = [active.text, active.cls];
    else if (!exists) [text, cls] = ["Not built yet", "pill-amber"];
    else if (core.rebuild || !synced) [text, cls] = ["Ready to apply", "pill-amber"];
    else if (core.size != null) text = `In game · ${formatBytes(core.size)}`;
    el.textContent = text;
    el.className = `pill-badge ${cls}`;
    if ($("btnRebuildCore")) $("btnRebuildCore").disabled = !canQueueTarget("core");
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
    const configTanks = new Map((state.config?.tanks || []).map((t) => [t.key, t]));
    const tankName = (tank) => {
      const entry = configTanks.get(tank.key);
      return entry ? tankInfo(entry, state.vehicleFacts).name : tank.display_name;
    };
    const configured = [
      [status.core?.wotmod, "Graphics pack"],
      [status.replay_studio?.wotmod, "Camera Studio"],
      [status.camos?.wotmod, "Camouflages"],
      [status.attachments?.wotmod, "3D attachments"],
      ...(status.tanks || []).map((tank) => [tank.wotmod, tankName(tank)]),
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

  export function tankStatusInfo(t) {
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
    let pillClass = "pill-amber";
    let pillText = "Not built yet";
    const activeTank = targetBadgeState(t.key);
    if (checking) {
      pillClass = "pill-neutral";
      pillText = "Checking…";
    } else if (activeTank) {
      pillClass = activeTank.cls;
      pillText = activeTank.text;
    } else if (t.enabled === false) {
      pillClass = "pill-neutral";
      pillText = "Turned off";
    } else if (needsRebuild || (exists && !synced)) {
      pillText = "Ready to apply";
    } else if (exists) {
      pillClass = "pill-green";
      pillText = "In game";
    }
    return { st, exists, synced, needsRebuild, checking, pillClass, pillText };
  }

  // A tank's flag and class picture come from the player's own game. If one is missing the card just has no picture.
  export function gameArtUrl(kind, name) {
    return `/api/game-art?kind=${kind}&name=${encodeURIComponent(name)}`;
  }

  export function customizationAlerts(cfg = state.config) {
    if (!cfg || !state.garage?.available || !state.garage.vehicles) {
      return { byTank: new Map(), list: [], unupscaledAttachmentCount: 0 };
    }
    const chosenAtt = new Set(cfg.attachment_ids || []);
    const chosenCamo = state.savedCamoSelection ? state.camoSelection : new Set(cfg.camo_textures || []);
    const declined = state.declinedCustom || new Set();
    // A tank's 3D style is listed as an attachment too, but an enabled tank's own package already sharpens it.
    const tankDirs = (cfg.tanks || []).filter((t) => t.enabled !== false)
      .map((t) => `vehicles/${t.nation}/${t.vehicle_dir}/`.toLowerCase());
    const inTankPackage = (tex) => tankDirs.some((dir) => String(tex?.entry || "").toLowerCase().startsWith(dir));
    const isNewAtt = (a) => Number.isInteger(a?.id) && a.id > 0 && a.textures?.length
      && !chosenAtt.has(a.id) && !declined.has(`att:${a.id}`) && !a.textures.every(inTankPackage);
    const garageAttIds = new Set();
    for (const gVeh of Object.values(state.garage.vehicles)) {
      for (const a of gVeh?.attachments || []) {
        if (isNewAtt(a)) garageAttIds.add(a.id);
      }
    }
    const byTank = new Map();
    const list = [];
    for (const t of cfg.tanks || []) {
      if (t.enabled === false) continue;
      const gVeh = state.garage.vehicles[t.vehicle_dir];
      if (!gVeh) continue;
      const attIds = [...new Set((gVeh.attachments || [])
        .filter(isNewAtt)
        .map((a) => a.id))];
      const camoEntries = cfg.include_camos !== false
        ? [...new Set((gVeh.camos || []).filter((c) => c?.entry && !chosenCamo.has(c.entry) && !declined.has(c.entry)).map((c) => c.entry))]
        : [];
      if (!attIds.length && !camoEntries.length) continue;
      const tag = attIds.length && camoEntries.length ? "New camo & attachment"
        : attIds.length ? (attIds.length === 1 ? "New 3D attachment" : `${attIds.length} new attachments`)
        : (camoEntries.length === 1 ? "New camo" : `${camoEntries.length} new camos`);
      const entry = { key: t.key, name: tankInfo(t, state.vehicleFacts).name, attIds, camoEntries, tag };
      byTank.set(t.key, entry);
      list.push(entry);
    }
    return { byTank, list, unupscaledAttachmentCount: garageAttIds.size };
  }

  // "Keep original": save the listed items as declined. The tank page can still make each one sharper.
  export async function declineNewCustomization() {
    const { list } = customizationAlerts(state.draft || state.config);
    if (!list.length) return;
    const prev = state.declinedCustom;
    const next = new Set(prev);
    for (const item of list) {
      for (const id of item.attIds) next.add(`att:${id}`);
      for (const entry of item.camoEntries) next.add(entry);
    }
    state.declinedCustom = next;
    renderMyTanks();
    try {
      await apiFetch("/api/ui-state", { method: "POST", body: JSON.stringify({ declined_customization: [...next] }) });
      toast("Saved. These stay as they are in the game. You can still pick them on the tank's page.", "ok");
    } catch (err) {
      state.declinedCustom = prev;
      renderMyTanks();
      toast(`Could not save your choice: ${err.message}`, "err");
    }
  }

  let favSaveSeq = 0;

  export function isFavoriteVehicle(vehicleDir) {
    const dir = String(vehicleDir || "").trim();
    if (!dir) return false;
    const low = dir.toLowerCase();
    for (const item of state.favoriteVehicles || []) {
      if (String(item).toLowerCase() === low) return true;
    }
    return false;
  }

  export async function toggleFavoriteVehicle(vehicleDir) {
    const dir = String(vehicleDir || "").trim();
    if (!dir) return;
    if (!(state.favoriteVehicles instanceof Set)) state.favoriteVehicles = new Set();
    const prev = new Set(state.favoriteVehicles);
    const low = dir.toLowerCase();
    let removed = false;
    for (const item of [...state.favoriteVehicles]) {
      if (String(item).toLowerCase() === low) {
        state.favoriteVehicles.delete(item);
        removed = true;
      }
    }
    if (!removed) state.favoriteVehicles.add(dir);
    renderMyTanks();
    const seq = ++favSaveSeq;
    try {
      await apiFetch("/api/ui-state", {
        method: "POST",
        body: JSON.stringify({ favorite_vehicles: [...state.favoriteVehicles] }),
      });
    } catch (err) {
      if (seq === favSaveSeq) {
        state.favoriteVehicles = prev;
        renderMyTanks();
        toast(`Could not save favorite: ${err.message}`, "err");
      }
    }
  }

  let recentLoadPromise = null;

  export function ensureRecentPlayedLoaded() {
    if (state.recentPlayed instanceof Map) return Promise.resolve(state.recentPlayed);
    if (Array.isArray(state.replayLab?.client_replays) && state.replayLab.client_replays.length) {
      state.recentPlayed = latestPlayedByVehicle(state.replayLab.client_replays);
      state.recentPlayedError = "";
      return Promise.resolve(state.recentPlayed);
    }
    if (recentLoadPromise) return recentLoadPromise;
    state.recentPlayedLoading = true;
    recentLoadPromise = apiFetch("/api/replay-lab?limit=0")
      .then((res) => {
        const list = Array.isArray(res?.client_replays) ? res.client_replays : [];
        state.recentPlayed = latestPlayedByVehicle(list);
        state.recentPlayedError = "";
        return state.recentPlayed;
      })
      .catch((err) => {
        state.recentPlayed = null;
        state.recentPlayedError = err.message || "Could not read replays.";
        return null;
      })
      .finally(() => {
        state.recentPlayedLoading = false;
        recentLoadPromise = null;
        if (state.page === "tanks") renderGarageCards();
      });
    return recentLoadPromise;
  }

  function tankCardHtml(t, info, changed, index, ownedSet = null, customTag = "") {
    const { st, exists, pillClass, pillText } = tankStatusInfo(t);
    const size = exists ? formatBytes(st.size) : "";
    const { amOverride, amScale } = tankEffectiveScales(t);
    const key = escapeHtml(t.key);
    const dirAttr = escapeHtml(t.vehicle_dir || "");
    const name = escapeHtml(info.name);
    const fav = isFavoriteVehicle(t.vehicle_dir);
    const quality = (amOverride ? "Custom " : "Default ") + amScale + "×";
    const unowned = Boolean(ownedSet && !ownedSet.has(t.vehicle_dir));
    const garageVeh = state.garage?.available ? state.garage.vehicles?.[t.vehicle_dir] : null;
    const { styles: equippedStyles } = equippedStyleSummary(garageVeh);
    const styleTag = equippedStyles.length
      ? (equippedStyles.length === 1 ? equippedStyles[0].name : `${equippedStyles[0].name} +${equippedStyles.length - 1}`)
      : "";
    const styleTitle = equippedStyles.map((s) => `${s.name}${s.is3d ? " (3D)" : ""}`).join(", ");
    const label = [info.name, info.roman ? `tier ${info.roman}` : "", info.classLabel.toLowerCase(), fav ? "favorite" : "", styleTag ? `style ${styleTitle}` : "", changed ? "Unsaved" : pillText, customTag, unowned ? "Not in active snapshot" : "", size].filter(Boolean).join(", ");
    const selected = garageSelectMode && garageSelected.has(t.key);
    return `
      <article class="vehicle-card${selected ? " is-selected" : ""}">
      <button type="button" class="tank-card ${t.enabled === false ? "is-off" : ""}" data-tank-key="${escapeHtml(t.key)}"
        aria-label="${escapeHtml(label)}. Open tank page">
        ${t.nation ? `<img class="tank-flag" alt="" loading="lazy" decoding="async" src="${escapeHtml(gameArtUrl("flag", t.nation))}">` : ""}
        <span class="tank-card-top">
          ${info.cls ? `<img class="tank-class-icon" alt="" src="${escapeHtml(gameArtUrl("class", info.cls))}">` : ""}
          <b class="tank-tier">${escapeHtml(info.roman)}</b>
        </span>
        <img class="tank-art" alt="" ${index < 6 ? 'loading="eager"' : 'loading="lazy" decoding="async"'} src="/api/vehicle-icon?vehicle=${encodeURIComponent(t.vehicle_dir)}">
        <span class="tank-card-name">${escapeHtml(info.name)}</span>
        ${styleTag ? `<span class="tank-style-tag" title="${escapeHtml(styleTitle)}">${escapeHtml(styleTag)}</span>` : ""}
        <span class="tank-card-status">
          <span class="pill-badge ${changed ? "pill-amber" : pillClass}" data-tank-badge="${key}">${changed ? "Unsaved" : escapeHtml(pillText)}</span>
          ${customTag ? `<span class="tank-custom-tag">${escapeHtml(customTag)}</span>` : ""}
          ${unowned ? '<span class="tank-ownership-tag">Not in snapshot</span>' : ""}
          <em>${escapeHtml(size)}</em>
        </span>
      </button>
      <div class="vehicle-controls">
        <label><input type="checkbox" role="switch" data-upscale="${key}" aria-label="Upscale ${name}" ${t.enabled === false ? "" : "checked"}>Upscale</label>
        <span class="vehicle-controls-actions">
          <button type="button" class="btn-star" data-favorite="${dirAttr}" aria-pressed="${fav}" aria-label="${fav ? "Remove" : "Add"} ${name} ${fav ? "from" : "to"} favorites" title="${fav ? "Remove from favorites" : "Add to favorites"}">
            <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 2.5l2.9 6 6.6.9-4.8 4.6 1.2 6.5L12 17.4 6.1 20.5l1.2-6.5L2.5 9.4l6.6-.9Z"/></svg>
          </button>
          <button type="button" data-quality="${key}" aria-label="Texture quality for ${name}, ${quality}" aria-haspopup="dialog">
            ${quality} <svg viewBox="0 0 24 24" aria-hidden="true"><path d="m10 2-.6 2.4-2 .9L5 4 2 9l2 1.6v2.8L2 15l3 5 2.4-1.3 2 .9L10 22h4l.6-2.4 2-.9L19 20l3-5-2-1.6v-2.8L22 9l-3-5-2.4 1.3-2-.9L14 2Z"/><circle cx="12" cy="12" r="3"/></svg>
          </button>
        </span>
      </div></article>`;
  }

  export function renderGarageTiles(cfg) {
    const optionKeys = GRAPHICS_OPTION_KEYS.length;
    $("tileGraphicsText").textContent = `${countGraphicsOptions(cfg.shadows)} of ${optionKeys} options on`;

    const camosSt = state.status?.camos || {};
    const garageEquipped = state.garage?.available ? (state.garage.equipped_camo_entries || []) : [];
    const configuredCamos = new Set(cfg.camo_textures || []);
    const chosen = state.savedCamoSelection ? state.camoSelection : configuredCamos;
    const notYet = garageEquipped.filter((e) => !chosen.has(e)).length;
    const picked = state.savedCamoSelection ? state.camoSelection.size : configuredCamos.size;
    $("tileCamosText").textContent = cfg.include_camos === false ? "Turned off"
      : camosSt.error ? "Needs attention"
      : [`${picked} sharper`, notYet > 0 ? `${notYet} to add` : ""].filter(Boolean).join(" · ");

    const attachments = (cfg.attachment_ids || []).length;
    const { unupscaledAttachmentCount } = customizationAlerts(cfg);
    $("tileAttachmentsText").textContent = state.status?.attachments?.error ? "Needs attention"
      : [attachments ? `${attachments} sharper` : "", unupscaledAttachmentCount > 0 ? `${unupscaledAttachmentCount} to add` : ""]
          .filter(Boolean).join(" · ") || "None picked yet";

    const studio = state.status?.replay_studio;
    $("tileStudioText").textContent = cfg.replay_cam_enabled === false ? "Turned off"
      : studio?.installed ? "Installed · F4 in any replay" : state.status ? "Ready to apply" : "Checking…";
  }

  let garageLimit = PAGE_SIZE;
  let onlyOutdated = false; // "Show them": just the tanks the update notice counts
  let garageSelectMode = false;
  const garageSelected = new Set();

  export function isGarageSelecting() { return garageSelectMode; }
  export function isGarageSelected(key) { return garageSelected.has(key); }

  function syncBulkControls(totalTanks) {
    const hasTanks = stageRows.length > 0;
    const selectBtn = $("btnGarageSelect");
    const bulkWrap = $("garageBulkWrap");
    const grid = $("myTanksGrid");
    if (grid) grid.classList?.toggle("is-selecting", garageSelectMode);
    // Prune any selected keys no longer in config
    if (state.draft?.tanks) {
      const valid = new Set(state.draft.tanks.map((t) => t.key));
      for (const k of [...garageSelected]) if (!valid.has(k)) garageSelected.delete(k);
    }
    const selCount = garageSelected.size;
    if (selectBtn) {
      selectBtn.hidden = totalTanks < 2;
      selectBtn.setAttribute?.("aria-pressed", String(garageSelectMode));
      selectBtn.textContent = garageSelectMode ? (selCount ? `Done (${selCount})` : "Done") : "Select";
    }
    if (bulkWrap) bulkWrap.hidden = !hasTanks;
    const header = $("garageBulkHeader");
    if (header) {
      header.textContent = selCount
        ? `${selCount} selected ${selCount === 1 ? "tank" : "tanks"}`
        : stageRows.length === totalTanks
          ? `All ${stageRows.length} ${stageRows.length === 1 ? "tank" : "tanks"}`
          : `${stageRows.length} shown ${stageRows.length === 1 ? "tank" : "tanks"}`;
    }
    const showSelActions = garageSelectMode;
    if ($("garageBulkSelectSep")) $("garageBulkSelectSep").hidden = !showSelActions;
    if ($("btnGarageSelectAll")) $("btnGarageSelectAll").hidden = !showSelActions;
    if ($("btnGarageSelectClear")) {
      $("btnGarageSelectClear").hidden = !showSelActions;
      $("btnGarageSelectClear").disabled = selCount === 0;
    }
    if ($("btnGarageBulkRemove")) {
      $("btnGarageBulkRemove").hidden = !showSelActions;
      $("btnGarageBulkRemove").disabled = selCount === 0;
      $("btnGarageBulkRemove").textContent = selCount ? `Remove selected (${selCount})…` : "Remove selected…";
    }
  }

  export function setGarageSelectMode(on) {
    garageSelectMode = Boolean(on);
    if (!garageSelectMode) garageSelected.clear();
    renderGarageCards();
  }

  export function toggleGarageSelection(key) {
    if (!key) return;
    if (garageSelected.has(key)) garageSelected.delete(key);
    else garageSelected.add(key);
    renderGarageCards();
  }

  export function runGarageBulkAction(action) {
    if (!state.draft) return 0;
    if (action === "select-all") {
      for (const { t } of stageRows) garageSelected.add(t.key);
      renderGarageCards();
      return garageSelected.size;
    }
    if (action === "select-clear") {
      garageSelected.clear();
      renderGarageCards();
      return 0;
    }
    const targets = garageSelected.size
      ? (state.draft.tanks || []).filter((t) => garageSelected.has(t.key))
      : stageRows.map((r) => r.t);
    if (!targets.length) return 0;

    let changed = 0;
    if (action === "enable" || action === "disable") {
      const on = action === "enable";
      for (const t of targets) {
        if ((t.enabled !== false) !== on) {
          TANK_EDITS.enabled(t, on);
          changed += 1;
        }
      }
      if (changed) {
        renderMyTanks({ force: true });
        updateApplyArea();
        toast(`${on ? "Enabled" : "Disabled"} upscaling for ${changed} ${changed === 1 ? "tank" : "tanks"} in draft.`, "ok");
      } else {
        toast(`All ${targets.length} ${targets.length === 1 ? "tank is" : "tanks are"} already ${on ? "enabled" : "disabled"}.`, "ok");
      }
      return changed;
    }
    if (action === "quality-default" || action === "quality-2" || action === "quality-4") {
      const scale = action === "quality-default" ? "" : action.slice("quality-".length);
      const want = scale ? Number(scale) : undefined;
      for (const t of targets) {
        if (t.am_scale !== want) {
          TANK_EDITS.quality(t, scale);
          changed += 1;
        }
      }
      if (changed) {
        renderMyTanks({ force: true });
        updateApplyArea();
        const label = scale ? `${scale}×` : "Default";
        toast(`Set quality to ${label} for ${changed} ${changed === 1 ? "tank" : "tanks"} in draft.`, "ok");
      } else {
        toast("Quality already matches.", "ok");
      }
      return changed;
    }
    if (action === "remove-selected") {
      if (!garageSelected.size) return 0;
      const keys = [...garageSelected];
      document.dispatchEvent(new CustomEvent("gim:remove-tanks-bulk", { detail: { keys } }));
      return keys.length;
    }
    if (action === "fav-add" || action === "fav-remove") {
      const add = action === "fav-add";
      for (const t of targets) {
        const dir = String(t.vehicle_dir || "").trim();
        if (!dir) continue;
        if (add && !state.favoriteVehicles.has(dir)) { state.favoriteVehicles.add(dir); changed += 1; }
        else if (!add && state.favoriteVehicles.has(dir)) { state.favoriteVehicles.delete(dir); changed += 1; }
      }
      if (changed) {
        apiFetch("/api/ui-state", { method: "POST", body: JSON.stringify({ favorite_vehicles: [...state.favoriteVehicles] }) }).catch(() => {});
        renderMyTanks({ force: true });
        toast(`${add ? "Added" : "Removed"} ${changed} ${changed === 1 ? "tank" : "tanks"} ${add ? "to" : "from"} favorites.`, "ok");
      } else {
        toast("Favorites already match.", "ok");
      }
      return changed;
    }
    return 0;
  }

  export function bindGarageFilters() {
    const filter = () => {
      onlyOutdated = false;
      garageLimit = PAGE_SIZE;
      renderGarageCards();
    };
    const clearGarageFilters = () => {
      onlyOutdated = false;
      garageLimit = PAGE_SIZE;
      for (const id of ["garageSearch", "garageNation", "garageTier", "garageClass", "garageOwnership"]) {
        if ($(id)) $(id).value = "";
      }
      for (const id of ["garagePending", "garageFavorites", "garageRecent"]) {
        if ($(id)) $(id).checked = false;
      }
      renderGarageCards();
      renderUpdateNotice();
      $("garageSearch")?.focus({ preventScroll: true });
    };
    $("btnGarageClear")?.addEventListener("click", clearGarageFilters);
    $("myTanksGrid").addEventListener("click", (e) => {
      if (e.target.closest("[data-garage-clear]")) clearGarageFilters();
    });
    const followCard = (event) => {
      const key = event.target.closest?.(".vehicle-card")?.querySelector("[data-tank-key]")?.getAttribute("data-tank-key");
      if (key && key !== stageKey) showOnStage(key);
    };
    $("myTanksGrid").addEventListener("pointerover", followCard);
    $("myTanksGrid").addEventListener("focusin", followCard);
    $("hangarArt").addEventListener("error", () => { $("hangarArt").hidden = true; });
    $("garageList").addEventListener("click", (event) => {
      const compact = $("myTanksGrid").classList.toggle("compact");
      event.currentTarget.setAttribute("aria-pressed", String(compact));
    });
    for (const id of ["garageNation", "garageTier", "garageClass", "garageOwnership"]) $(id)?.addEventListener("change", filter);
    $("garageSearch").addEventListener("input", filter);
    $("garageFavorites")?.addEventListener("change", filter);
    $("garageRecent")?.addEventListener("change", () => {
      if ($("garageRecent").checked) ensureRecentPlayedLoaded();
      filter();
    });
    $("garageSort").addEventListener("change", () => {
      if ($("garageSort").value === "recent") ensureRecentPlayedLoaded();
      filter();
    });
    $("garagePending").addEventListener("change", filter);
    for (const id of ["garageSearch", "garageNation", "garageTier", "garageClass", "garageOwnership", "garageFavorites", "garageRecent", "garagePending", "garageSort"]) {
      $(id)?.addEventListener(id === "garageSearch" ? "input" : "change", renderUpdateNotice);
    }
    $("btnShowOutdated").addEventListener("click", () => {
      const show = !onlyOutdated;
      if (show) {
        for (const id of ["garageSearch", "garageNation", "garageTier", "garageClass", "garageOwnership"]) $(id).value = "";
        for (const id of ["garagePending", "garageFavorites", "garageRecent"]) {
          if ($(id)) $(id).checked = false;
        }
      }
      filter();
      onlyOutdated = show;
      renderGarageCards();
      renderUpdateNotice();
    });
    $("garageMore").addEventListener("click", () => {
      const firstNew = garageLimit;
      garageLimit += PAGE_SIZE;
      renderGarageCards();
      $("myTanksGrid").children[firstNew]?.querySelector("button")?.focus({ preventScroll: true });
    });
    $("btnEnableNewCustom")?.addEventListener("click", () => {
      if (!state.draft) return;
      const { list } = customizationAlerts(state.draft);
      if (!list.length) return;
      const attSet = new Set(state.draft.attachment_ids || []);
      let addedAtt = 0;
      let addedCamo = 0;
      for (const item of list) {
        for (const id of item.attIds) {
          if (!attSet.has(id)) { attSet.add(id); addedAtt += 1; }
        }
        for (const entry of item.camoEntries) {
          if (!state.camoSelection.has(entry)) { state.camoSelection.add(entry); addedCamo += 1; }
        }
      }
      if (addedAtt) state.draft.attachment_ids = [...attSet].sort((a, b) => a - b);
      if (addedCamo) syncCamoDraftFromSelection();
      renderMyTanks();
      updateApplyArea();
      toast("Equipped customization added. Apply to game to upscale.", "ok");
    });
    $("btnDeclineNewCustom")?.addEventListener("click", declineNewCustomization);
    $("btnReviewNewCustom")?.addEventListener("click", () => {
      const { list } = customizationAlerts(state.draft || state.config);
      if (!list.length) return;
      state.catalogReturnTo = "tanks";
      state.activeVehicle = list[0].key;
      state.vehicleView = "mine";
      showPage("vehicles", { focusBack: true });
    });
  }

  // The hangar stage follows the card under the pointer or focus, as the client's carousel does.
  let stageRows = [];
  let stageKey = "";
  function showOnStage(key) {
    const row = stageRows.find((r) => r.t.key === key) || stageRows[0];
    const stage = $("hangarStage");
    stage.hidden = !row;
    if (!row) return;
    stageKey = row.t.key;
    const { t, info } = row;
    $("hangarTier").textContent = info.roman;
    $("hangarName").textContent = info.name;
    $("hangarFacts").textContent = [info.classLabel, nationLabel(info.nation)].filter(Boolean).join(" · ");
    const art = $("hangarArt");
    const src = `/api/vehicle-icon?size=big&vehicle=${encodeURIComponent(t.vehicle_dir)}`;
    if (art._src !== src) {
      art.hidden = false;
      art.src = art._src = src;
    }
  }

  // Built tanks whose package is out of date in the game, as after a game update.
  export function outOfDateTanks() {
    return (state.savedConfig?.tanks || []).filter((t) => {
      if (t.enabled === false) return false;
      const { exists, synced, needsRebuild } = tankStatusInfo(t);
      return exists && (needsRebuild || !synced);
    });
  }

  export function showOnlyOutdated(show) { onlyOutdated = show; }

  // The keys "Show them" narrows the list to, or null. It ends by itself once nothing is out of date.
  export function outdatedFilter() {
    if (!onlyOutdated) return null;
    const keys = new Set(outOfDateTanks().map((t) => t.key));
    onlyOutdated = keys.size > 0;
    return onlyOutdated ? keys : null;
  }

  export function renderUpdateNotice() {
    const n = outOfDateTanks().length;
    if (!n) onlyOutdated = false;
    // While the list is narrowed the notice stays, so "Show all tanks" is always there.
    $("updateNotice").hidden = !n || (Boolean(state.jobRunning) && !onlyOutdated);
    $("updateNoticeText").textContent = n === 1 ? "1 tank needs updating in the game. Apply updates it."
      : `${n} tanks need updating in the game. Apply updates them.`;
    $("btnShowOutdated").textContent = onlyOutdated ? "Show all tanks" : "Show them";
  }

  function renderGarageCards(precomputedCustomByTank = null) {
    const tanks = state.config?.tanks || [];
    const query = normalizeSearch($("garageSearch").value);
    const pending = $("garagePending").checked;
    const onlyFav = Boolean($("garageFavorites")?.checked);
    const onlyRecent = Boolean($("garageRecent")?.checked);
    const sort = $("garageSort").value;
    if ((onlyRecent || sort === "recent") && !(state.recentPlayed instanceof Map) && !state.recentPlayedLoading && !state.recentPlayedError) {
      ensureRecentPlayedLoaded();
    }
    const recentWrap = $("garageRecentWrap");
    const recentBox = $("garageRecent");
    if (recentBox && recentWrap) {
      const noReplays = state.recentPlayed instanceof Map && state.recentPlayed.size === 0;
      recentBox.disabled = noReplays && !onlyRecent;
      recentWrap.title = state.recentPlayedError
        ? `Could not read replays: ${state.recentPlayedError}`
        : noReplays
          ? "No replays found in game folder."
          : state.recentPlayedLoading
            ? "Loading replay history…"
            : "Vehicles with a saved replay in the last 30 days.";
    }
    const recentMap = state.recentPlayed instanceof Map ? state.recentPlayed : null;
    const nowMs = Date.now();
    const facts = tanks.map((t) => tankInfo(t, state.vehicleFacts));
    const select = (id, all, values) => {
      const field = $(id);
      const html = [all, ...new Set(values.filter(Boolean))].map((v, i) =>
        `<option value="${i ? escapeHtml(v) : ""}">${escapeHtml(v)}</option>`).join("");
      if (field._choices !== html) {
        const previous = field.value;
        field.innerHTML = field._choices = html;
        field.value = values.includes(previous) ? previous : "";
      }
      return field.value;
    };
    const nation = select("garageNation", "All nations", facts.map(i => nationLabel(i.nation)).sort());
    const cls = select("garageClass", "All classes", facts.map(i => i.classLabel).sort());
    const tier = select("garageTier", "All tiers", [...facts].sort(compareTanks).map(i => i.roman));
    const ownershipFilter = $("garageOwnership")?.value || "";
    const ownedSet = state.accounts?.ownership_state === "known" ? new Set(state.accounts.active_owned_dirs || []) : null;
    const savedByKey = new Map((state.savedConfig?.tanks || []).map(t => [t.key, t]));
    const rows = [];
    let totalBytes = 0;
    const outdated = outdatedFilter();
    for (const [index, t] of tanks.entries()) {
      if (outdated && !outdated.has(t.key)) continue;
      const { st, exists, synced, needsRebuild } = tankStatusInfo(t);
      const size = Number(st.size) || 0;
      totalBytes += size;
      const saved = savedByKey.get(t.key);
      const changed = state.savedConfig && (!saved || saved.enabled !== t.enabled || saved.am_scale !== t.am_scale);
      if (pending && !changed && (t.enabled === false || (exists && synced && !needsRebuild))) continue;
      if (onlyFav && !isFavoriteVehicle(t.vehicle_dir)) continue;
      const lastPlayed = recentMap ? (recentMap.get(String(t.vehicle_dir || "").toLowerCase()) || 0) : 0;
      if (onlyRecent && recentMap && !isRecentlyPlayed(lastPlayed, nowMs)) continue;
      if (ownedSet && ownershipFilter === "owned" && !ownedSet.has(t.vehicle_dir)) continue;
      if (ownedSet && ownershipFilter === "not_owned" && ownedSet.has(t.vehicle_dir)) continue;
      const info = facts[index];
      if ((nation && nation !== nationLabel(info.nation)) || (cls && cls !== info.classLabel) || (tier && tier !== info.roman)) continue;
      if (query) {
        const gVeh = state.garage?.available ? state.garage.vehicles?.[t.vehicle_dir] : null;
        const styleNames = equippedStyleSummary(gVeh).styles.map((s) => s.name).join(" ");
        if (!normalizeSearch([info.name, info.short, nationLabel(info.nation), t.vehicle_dir, styleNames].join(" ")).includes(query)) continue;
      }
      rows.push({ t, info, size, changed, lastPlayed });
    }
    const anyFilter = Boolean(query || nation || cls || tier || ownershipFilter || onlyFav || onlyRecent || pending || outdated);
    if ($("btnGarageClear")) $("btnGarageClear").hidden = !anyFilter;
    rows.sort((a, b) => sort === "name" ? a.info.name.localeCompare(b.info.name)
      : sort === "recent" ? (b.lastPlayed - a.lastPlayed) || compareTanks(a.info, b.info)
      : (sort === "size" && b.size - a.size) || compareTanks(a.info, b.info));
    $("garageFilters").hidden = !tanks.length;
    const count = rows.length === tanks.length ? tanks.length : rows.length + " of " + tanks.length;
    $("garageSummary").textContent = tanks.length
      ? count + (tanks.length === 1 ? " tank" : " tanks") + (totalBytes ? " · " + formatBytes(totalBytes) + (rows.length === tanks.length ? "" : " total") : "") : "";
    const { byTank: customByTank } = precomputedCustomByTank ? { byTank: precomputedCustomByTank } : customizationAlerts(state.config);
    stageRows = rows;
    syncBulkControls(tanks.length);
    showOnStage(stageKey || state.activeVehicle);
    const grid = $("myTanksGrid");
    // An empty garage slot closes the carousel, as in the client. Not shown inside a filtered or cut-off list.
    const slot = '<button type="button" class="tank-slot" data-add-slot><span aria-hidden="true">+</span>'
      + (tanks.length ? "Add a tank" : "Add your first tank") + '<small>Sharper textures in the game</small></button>';
    const html = rows.length ? rows.slice(0, garageLimit).map(({ t, info, changed }, i) =>
      tankCardHtml(t, info, changed, i, ownedSet, customByTank.get(t.key)?.tag || "")).join("")
      + (rows.length === tanks.length && rows.length <= garageLimit ? slot : "")
      : tanks.length ? '<p class="muted">No tanks match these filters. <button type="button" class="link-button" data-garage-clear="1">Clear filters</button></p>' : slot;
    if (grid._cards !== html) {
      const active = document.activeElement;
      const attr = ["data-tank-key", "data-upscale", "data-favorite", "data-quality"].find(a => active?.hasAttribute?.(a));
      const focused = attr && active.getAttribute(attr);
      grid.innerHTML = html;
      grid._cards = html;
      if (focused) (grid.querySelector(`[${attr}="${CSS.escape(focused)}"]`) || $("garageSearch")).focus({ preventScroll: true });
    }
    $("garageMore").hidden = rows.length <= garageLimit;
    $("garageMore").textContent = "Show more (" + Math.max(0, rows.length - garageLimit) + ")";
  }

  let lastGarageStateKey = "";
  let lastGarageRefs = null;

  export function renderMyTanks({ force = true } = {}) {
    if (state.page !== "tanks") {
      if (state.page === "vehicles") {
        syncVehicleSelectors();
        const activeTank = state.config?.tanks?.find((t) => t.key === state.activeVehicle);
        if (state.vehicleView === "mine" && activeTank) renderVehicleHeader(activeTank);
      }
      return;
    }
    const cfg = state.config;
    const grid = $("myTanksGrid");
    if (!cfg) {
      lastGarageStateKey = "";
      lastGarageRefs = null;
      grid._cards = null;
      grid.innerHTML = `<p class="muted">Loading your tanks…</p>`;
      return;
    }
    const refsMatch = Boolean(
      lastGarageRefs
      && lastGarageRefs.cfg === cfg
      && lastGarageRefs.saved === state.savedConfig
      && lastGarageRefs.status === state.status
      && lastGarageRefs.garage === state.garage
      && lastGarageRefs.accounts === state.accounts
      && lastGarageRefs.facts === state.vehicleFacts
    );
    const stateKey = JSON.stringify([
      cfg.tanks,
      cfg.defaults,
      cfg.include_camos,
      cfg.camo_mark_badges,
      cfg.replay_cam_enabled,
      cfg.shadows,
      [...(state.favoriteVehicles || [])],
      [...(state.declinedCustom || [])],
    ]);
    if (!force && refsMatch && grid._cards != null && lastGarageStateKey === stateKey) return;
    lastGarageRefs = {
      cfg,
      saved: state.savedConfig,
      status: state.status,
      garage: state.garage,
      accounts: state.accounts,
      facts: state.vehicleFacts,
    };
    lastGarageStateKey = stateKey;
    renderCoreSummary();
    renderWotmodInventory();
    renderGarageTiles(cfg);
    const customAlerts = customizationAlerts(cfg);
    const customEl = $("customizationNotice");
    if (customEl) {
      const { list } = customAlerts;
      customEl.hidden = list.length === 0;
      if (list.length) {
        const attTotal = new Set(list.flatMap((x) => x.attIds)).size;
        const camoTotal = new Set(list.flatMap((x) => x.camoEntries)).size;
        const parts = [];
        if (attTotal) parts.push(`${attTotal} 3D ${attTotal === 1 ? "attachment" : "attachments"}`);
        if (camoTotal) parts.push(`${camoTotal} ${camoTotal === 1 ? "camouflage" : "camouflages"}`);
        const names = list.slice(0, 3).map((x) => x.name).join(", ") + (list.length > 3 ? ` +${list.length - 3} more` : "");
        $("customizationNoticeText").textContent = `New in Garage on ${names}: ${parts.join(" and ")} not yet upscaled.`;
      }
    }

    renderGarageCards(customAlerts.byTank);
    renderUpdateNotice();
    const reminder = sizeLabelReminderInfo(
      cfg.tanks,
      state.vehicleFacts,
      state.status?.tanks,
      {
        enabled: cfg.include_camos !== false,
        mark_badges: Boolean(cfg.camo_mark_badges),
        marked: Boolean(state.status?.camos?.marked),
      },
    );
    const reminderEl = $("garageBadgeReminder");
    reminderEl.hidden = !reminder.text;
    if (reminder.text) {
      reminderEl.innerHTML = `<span>${escapeHtml(reminder.text)}</span>${reminder.action
        ? `<button type="button" class="link-button badge-reminder-action" data-open-size-labels="${escapeHtml(reminder.action.key || "")}" data-size-labels-target="${escapeHtml(reminder.action.target)}">${escapeHtml(reminder.action.label)}</button>`
        : ""}`;
    } else {
      reminderEl.textContent = "";
    }
  }
