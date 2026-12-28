import { $, escapeHtml, formatBytes, PAGE_SIZE, state, toast } from "./state.js";
import { apiFetch } from "./api.js";
import { defaultScales, loadCamoCatalog, syncCamoDraftFromSelection, tankEffectiveScales } from "./core.js";
import {
  attachmentLabel, camoLabels, CLASS_LABELS, CLASS_ORDER, compareTanks, describeCatalogEntry,
  equippedStyleSummary, filterCatalog, nationLabel, normalizeSearch, romanTier, tankInfo,
} from "./tanks.js";
import { canQueueTarget, targetBadgeState, updateApplyArea } from "./draft.js";
import { pushHistoryState } from "./shell.js";
import { gameArtUrl, isFavoriteVehicle, renderMyTanks, tankStatusInfo } from "./dashboard.js";
import { openTextureComparison } from "../comparison.js";

  export function getVehicleState(key) {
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

  export function sortedConfigTanks() {
    return (state.config?.tanks || []).map((t) => ({ t, info: tankInfo(t, state.vehicleFacts) }))
      .sort((a, b) => compareTanks(a.info, b.info));
  }

  // The tank switcher: previous, next and a list, in the same order as the Garage.
  export function syncVehicleSelectors() {
    const tanks = state.config?.tanks || [];
    if (tanks.length && !tanks.some((t) => t.key === state.activeVehicle)) {
      state.activeVehicle = sortedConfigTanks()[0].t.key;
    } else if (!tanks.length) {
      state.activeVehicle = "";
    }
    const emptyEl = $("vehiclesEmptyState");
    const wsEl = $("vehicleWorkspace");
    if (emptyEl) emptyEl.hidden = tanks.length > 0;
    if (wsEl) wsEl.hidden = tanks.length === 0;
    const select = $("vehSwitcher");
    const rows = sortedConfigTanks();
    const signature = JSON.stringify(rows.map(({ t, info }) => [t.key, info.name, info.roman]));
    if (select._signature !== signature) {
      select._signature = signature;
      select.innerHTML = rows.map(({ t, info }) =>
        `<option value="${escapeHtml(t.key)}">${escapeHtml(info.roman ? `${info.roman} · ${info.name}` : info.name)}</option>`).join("");
    }
    select.value = state.activeVehicle;
    const index = rows.findIndex(({ t }) => t.key === state.activeVehicle);
    const rail = $("vehicleRail");
    rail.hidden = rows.length < 2;
    if (!rail.hidden && state.page === "vehicles" && state.vehicleView === "mine") {
      const start = Math.max(0, Math.min(index - 3, rows.length - 7));
      const visible = rows.slice(start, start + 7);
      const railSignature = JSON.stringify(visible.map(({ t, info }) => [t.key, t.vehicle_dir, t.nation, info.name]));
      const focused = rail.contains(document.activeElement);
      if (rail._signature !== railSignature) {
        rail._signature = railSignature;
        rail.innerHTML = visible.map(({ t, info }) => `
          <button type="button" class="vehicle-slot" data-vehicle-key="${escapeHtml(t.key)}">
            ${t.nation ? `<img class="tank-flag" alt="" loading="lazy" decoding="async" src="${escapeHtml(gameArtUrl("flag", t.nation))}">` : ""}
            <img class="slot-art" alt="" loading="lazy" decoding="async" src="/api/vehicle-icon?vehicle=${encodeURIComponent(t.vehicle_dir)}">
            <span>${escapeHtml(info.name)}</span>
          </button>`).join("");
      }
      for (const button of rail.children) {
        const active = button.dataset.vehicleKey === state.activeVehicle;
        if (button.getAttribute("aria-pressed") === String(active)) continue;
        button.setAttribute("aria-pressed", String(active));
        if (active) {
          if (focused) button.focus({ preventScroll: true });
          if (rail.scrollWidth > rail.clientWidth) rail.scrollLeft = button.offsetLeft - (rail.clientWidth - button.offsetWidth) / 2;
        }
      }
    }
    $("vehSwitcherCount").textContent = rows.length > 1 && index >= 0 ? `${index + 1} of ${rows.length}` : "";
    $("btnPrevTank").disabled = rows.length < 2;
    $("btnNextTank").disabled = rows.length < 2;
  }

  function updateVehiclesBackButton() {
    const btn = document.querySelector?.("#panel-vehicles [data-back-to]");
    if (!btn) return;
    const tank = state.catalogReturnTo === "mine"
      ? (state.config?.tanks || []).find((t) => t.key === state.activeVehicle)
      : null;
    if (state.vehicleView === "catalog" && tank) {
      btn.textContent = `‹ ${tankInfo(tank, state.vehicleFacts).short}`;
      btn.title = "Return to tank";
    } else {
      btn.textContent = "‹ Garage";
      btn.title = "";
    }
  }

  export function switchActiveTank(key) {
    if (!key || key === state.activeVehicle) return;
    state.activeVehicle = key;
    if (state.page === "vehicles" && state.vehicleView === "mine" && typeof pushHistoryState === "function") {
      pushHistoryState();
    }
    loadActiveVehicleTextures(key);
  }

  const QUALITY_NAMES = { 2: "Sharp (2×)", 4: "Sharpest (4×)" };

  // "Before and after" for the first hull color texture, through the same comparison window as the texture list.
  function renderVehicleCompare(vehState) {
    const button = $("btnVehCompare");
    const list = vehState.textures;
    const index = Math.max(0, list.findIndex((tex) => tex.tex_type === "AM" && tex.part === "hull"));
    const tex = list[index];
    button.disabled = !tex;
    button.dataset.index = String(index);
    const thumb = $("vehCompareThumb");
    thumb.hidden = !tex;
    if (tex) {
      const params = new URLSearchParams({ entry: tex.entry, variant: "vanilla", thumb: "1" });
      if (tex.pkg) params.set("pkg", tex.pkg);
      const src = `/api/texture-image?${params}`;
      if (thumb.getAttribute("src") !== src) thumb.src = src;
    } else if (thumb.src) {
      thumb.removeAttribute("src");
    }
    $("vehCompareHint").textContent = tex ? "Compares the color texture of the hull with the original."
      : vehState.loading ? "Reading the textures…" : "No texture to compare yet.";
  }

  export function openVehicleSizeLabels(target = "single") {
    const fold = $("vehAdvanced");
    if (fold) fold.open = true;
    const bulkBtn = $("btnDisableVehicleMipBadges");
    const focusEl = target === "bulk" && bulkBtn && !bulkBtn.hidden && !bulkBtn.disabled
      ? bulkBtn
      : $("vehOptBadges");
    focusEl?.scrollIntoView?.({ block: "nearest" });
    focusEl?.focus?.();
  }

  // Rewriting these lists drops the focused control, so give focus back to the new one for the same item.
  const FOCUS_LISTS = ["vehSkinsToggles", "vehGarageCamosList", "vehGarageAttachmentsList", "attachmentPackageItems"];
  const FOCUS_KEYS = ["data-veh-skin-chassis", "data-vehicle-camo", "data-vehicle-camo-preview", "data-attachment-id", "data-attachment-preview"];

  function keepListFocus(render) {
    const active = document.activeElement;
    const key = active && FOCUS_KEYS.find((name) => active.hasAttribute?.(name));
    const box = key && FOCUS_LISTS.map((id) => $(id)).find((list) => list?.contains(active));
    const value = box && active.getAttribute(key);
    render();
    if (!box) return;
    const same = [...box.querySelectorAll(`[${key}]`)].find((el) => el.getAttribute(key) === value);
    (same || box.querySelector("input"))?.focus({ preventScroll: true });
  }

  // Status events redraw this page many times during a build. Unchanged markup stays, or a picture that takes a moment
  // to load would start again each time and never show.
  function setHtml(el, html) {
    if (el._html === html && el.childElementCount) {
      for (const box of el.querySelectorAll('input[type="checkbox"]')) box.checked = box.defaultChecked;
      return;
    }
    el._html = html;
    el.innerHTML = html;
  }

  export function renderVehicleHeader(tank) {
    if (tank) keepListFocus(() => drawVehicleHeader(tank));
  }

  function drawVehicleHeader(tank) {
    const { st, exists, needsRebuild, checking, pillClass, pillText } = tankStatusInfo(tank);
    const info = tankInfo(tank, state.vehicleFacts);
    setHtml($("vehHeaderIcon"), `<img class="vehicle-preview-image" src="/api/vehicle-icon?size=big&vehicle=${encodeURIComponent(tank.vehicle_dir)}" alt="" />`);
    $("vehHeaderTitle").closest(".tank-head").style.setProperty("--flag", `url('${gameArtUrl("flag", tank.nation || "")}')`);
    $("vehHeaderTitle").textContent = info.name;
    $("vehHeaderTitle").title = tank.vehicle_dir || "";
    $("vehHeaderMeta").textContent = [info.roman, info.classLabel, nationLabel(tank.nation)].filter(Boolean).join(" · ");
    const badge = $("vehHeaderBadge");
    badge.textContent = pillText;
    badge.className = `pill-badge ${pillClass}`;

    const vehState = getVehicleState(tank.key);
    const defs = defaultScales();
    const { amOverride, anmOverride, amScale, anmScale } = tankEffectiveScales(tank);
    const noTextures = vehState.loaded && vehState.textures.length === 0;
    $("vehHeaderFacts").textContent = vehState.error ? `Could not read this tank's textures: ${vehState.error}`
      : noTextures ? "This game version has no textures for this tank, so it can't be built."
      : [
        exists ? `${formatBytes(st.size)} built` : checking ? "Checking…" : "Not built yet",
        vehState.loaded ? `${vehState.textures.length} textures` : "",
        st.marked && tank.enabled !== false
          ? (tank.mark_badges ? "Size labels in game" : "Size labels in game (Apply to remove)")
          : (tank.enabled !== false && tank.mark_badges ? "Size labels pending" : ""),
        state.garage?.available && !state.garage.vehicles?.[tank.vehicle_dir] ? "Not in the garage you last opened" : "",
      ].filter(Boolean).join(" · ");

    // Default means no value of its own: it follows Settings, and saving never writes the resolved number.
    document.querySelectorAll('input[name="vehQuality"]').forEach((radio) => {
      radio.checked = radio.value === (amOverride == null ? "" : String(amOverride));
    });
    $("vehQualityDefault").textContent = `Uses global quality: ${QUALITY_NAMES[defs.tank_am_scale] || `${defs.tank_am_scale}×`}.`;
    const anmSel = $("vehAnmScale");
    anmSel.options[0].textContent = defs.tank_anm_scale === 1 ? "Use global (original, 1×)" : `Use global (${defs.tank_anm_scale}×)`;
    anmSel.value = anmOverride == null ? "" : String(anmOverride);

    $("vehOptEnabled").checked = tank.enabled !== false;
    const favBtn = $("vehFavoriteBtn");
    if (favBtn) {
      const fav = isFavoriteVehicle(tank.vehicle_dir);
      favBtn.setAttribute("aria-pressed", String(fav));
      favBtn.setAttribute("aria-label", fav ? `Remove ${info.name} from favorites` : `Add ${info.name} to favorites`);
      const labelEl = favBtn.querySelector("span");
      if (labelEl) labelEl.textContent = fav ? "Favorited" : "Favorite";
    }
    $("vehOptChassis").checked = Boolean(tank.include_chassis);
    $("vehOptBadges").checked = Boolean(tank.mark_badges);
    renderVehicleCompare(vehState);

    const garageVeh = state.garage?.available ? state.garage.vehicles?.[tank.vehicle_dir] : null;
    const styleInfo = equippedStyleSummary(garageVeh);
    const stylesEl = $("vehHeaderStyles");
    if (stylesEl) {
      if (styleInfo.styles.length) {
        const label = styleInfo.styles.length === 1 ? "Style: " : "Styles: ";
        const items = styleInfo.styles.map((s) =>
          `<span class="tank-style-item">${escapeHtml(s.name)}${s.is3d ? ' <span class="pill pill-accent">3D</span>' : ""}</span>`
        ).join(", ");
        setHtml(stylesEl, `<span class="muted">${label}</span>${items}`);
        stylesEl.hidden = false;
      } else if (styleInfo.unverifiedCount > 0) {
        setHtml(stylesEl, `<span class="muted">${styleInfo.unverifiedCount === 1 ? "Equipped style name unavailable for this game version." : "Equipped style names unavailable for this game version."}</span>`);
        stylesEl.hidden = false;
      } else {
        setHtml(stylesEl, "");
        stylesEl.hidden = true;
      }
    }
    const skinDirs = equippedStyleDirs(garageVeh, vehState.skinDirs);
    const styleNames = new Map((garageVeh?.styles || [])
      .filter((style) => style.is_3d && style.name && style.name_verified !== false)
      .map((style) => [style.models_set, style.name]));
    const skinsRow = $("vehSkinsRow");
    const skinsToggles = $("vehSkinsToggles");
    if (skinDirs.length > 0) {
      const enabledSkins = new Set(tank.include_skins_chassis || []);
      setHtml(skinsToggles, skinDirs.map((skin) => `
        <label class="toggle-row">
          <input type="checkbox" data-veh-skin-chassis="${escapeHtml(skin)}" ${enabledSkins.has(skin) ? "checked" : ""} />
          <span>${escapeHtml(styleNames.get(skin) || skin)}</span>
          <span class="pill pill-accent">Equipped</span>
        </label>
      `).join(""));
      skinsRow.hidden = false;
    } else {
      setHtml(skinsToggles, "");
      skinsRow.hidden = true;
    }

    renderVehicleAttachments(garageVeh);
    const garageCamosRow = $("vehGarageCamosRow");
    const garageCamosList = $("vehGarageCamosList");
    if (garageCamosRow && garageCamosList) {
      const vehCamos = garageVeh?.camos || [];
      garageCamosRow.hidden = false;
      if (!state.garage?.available) {
        setHtml(garageCamosList, '<p class="muted">Open the game\'s Garage once and its camouflages show up here.</p>');
      } else if (!vehCamos.length) {
        setHtml(garageCamosList, '<p class="muted">This tank has no camouflage equipped in your garage.</p>');
      } else if (state.camoCatalogError) {
        setHtml(garageCamosList, `<p class="muted">Could not load camouflage patterns: ${escapeHtml(state.camoCatalogError)}</p>`);
      } else if (!state.camoCatalogLoaded) {
        setHtml(garageCamosList, '<p class="muted">Loading camouflages…</p>');
        loadCamoCatalog();
      } else {
        const textures = vehCamos.map((c) => state.camoCatalog.find((tex) => tex.entry === c.entry)).filter(Boolean);
        const labels = camoLabels(vehCamos.map((c) => ({ name: c.name || state.camoCatalog.find((tex) => tex.entry === c.entry)?.name, entry: c.entry })));
        setHtml(garageCamosList, vehCamos.map((c, i) => {
          const tex = textures.find((item) => item.entry === c.entry);
          const selected = state.camoSelection.has(c.entry);
          if (!tex) return `<p class="muted">${escapeHtml(labels[i].text)}: not in this game version</p>`;
          const reason = textureBuildLimit(tex, state.camoScale);
          const params = new URLSearchParams({ entry: tex.entry, variant: "vanilla", thumb: "1" });
          return `<article class="catalog-card camo-card">
            <button type="button" class="camo-card-preview" data-vehicle-camo-preview="${textures.indexOf(tex)}" aria-label="Inspect ${escapeHtml(labels[i].text)}"><img class="catalog-preview-image" src="/api/texture-image?${escapeHtml(params)}" alt="" loading="lazy" decoding="async"></button>
            <div class="catalog-card-name" title="${escapeHtml(labels[i].tip)}">${escapeHtml(labels[i].text)}</div>
            <div class="catalog-stats"><span class="pill">${escapeHtml(textureTargetLabel(tex, state.camoScale, reason))}</span>${tex.built ? '<span class="pill pill-green">Built</span>' : tex.cache_file ? '<span class="pill">Sharpened before</span>' : ''}</div>
            <label class="toggle-row"><input type="checkbox" data-vehicle-camo="${escapeHtml(tex.entry)}" data-blocked="${Boolean(reason)}" ${selected ? 'checked' : ''} ${reason && !selected ? 'disabled' : ''}> ${escapeHtml(reason || 'Make sharper')}</label>
          </article>`;
        }).join(""));
        garageCamosList.onclick = (event) => {
          const button = event.target.closest("[data-vehicle-camo-preview]");
          if (button) openTextureComparison(textures, Number(button.dataset.vehicleCamoPreview));
        };
      }
    }

    const buildBtn = $("btnBuildVehicle");
    buildBtn.hidden = !exists;
    buildBtn.disabled = !canQueueTarget(tank.key);
    $("btnVehicleRefresh").disabled = state.jobRunning || vehState.loading;
    $("btnDeleteVehicle").disabled = state.jobRunning;
  }

  export function selectedAttachments() {
    return new Set(state.draft?.attachment_ids || []);
  }

  // The game's own picture of an attachment; events.js hides it when the game has none.
  function attachmentThumb(id) {
    return `<span class="thumb-slot"><img class="attachment-thumb" src="${gameArtUrl("attachment", id)}" alt="" loading="lazy" decoding="async"></span>`;
  }

  // The detail chosen in Settings, Quality (unsaved choice included).
  function attachmentScale() {
    return Number((state.draft || state.config)?.defaults?.attachment_scale) || 2;
  }

  function savedAttachmentScale() {
    return Number(state.savedConfig?.defaults?.attachment_scale) || 2;
  }

  // The picked set or the detail differs from what was saved.
  function attachmentsUnsaved() {
    const saved = new Set(state.savedConfig?.attachment_ids || []);
    const picked = selectedAttachments();
    return savedAttachmentScale() !== attachmentScale() || saved.size !== picked.size || [...picked].some((id) => !saved.has(id));
  }

  // The size and format pills tank textures show, summed up for an attachment's textures:
  // "3 textures", the largest "1024×1024 → 4096×4096" and "AM · DXT1, ANM · DXT5". Unknown sizes are left out.
  function attachmentTexturePills(assets) {
    const sized = assets.filter((asset) => asset.width > 0 && asset.height > 0);
    const pills = [`<span class="pill">${assets.length} ${assets.length === 1 ? "texture" : "textures"}</span>`];
    if (sized.length) {
      const largest = sized.reduce((a, b) => (a.width * a.height >= b.width * b.height ? a : b));
      const tex = { vw: largest.width, vh: largest.height };
      const limit = textureBuildLimit(tex, attachmentScale());
      pills.push(`<span class="pill" title="Largest texture">${escapeHtml(textureTargetLabel(tex, attachmentScale(), limit))}${limit ? ` · ${escapeHtml(limit)}` : ""}</span>`);
    }
    const kinds = [...new Set(assets.filter((a) => a.format).map((a) => `${/_anm(_hd)?\.dds$/i.test(a.entry) ? "ANM" : "AM"} · ${a.format}`))];
    if (kinds.length) pills.push(`<span class="pill">${escapeHtml(kinds.sort().join(", "))}</span>`);
    return pills.join("");
  }

  // Built / Not built yet / Unsaved, like a tank texture's status pill; "" when not picked.
  function attachmentStatusPill(id) {
    const picked = selectedAttachments().has(id);
    const saved = new Set(state.savedConfig?.attachment_ids || []);
    if (picked !== saved.has(id) || (picked && savedAttachmentScale() !== attachmentScale())) return '<span class="pill">Unsaved</span>';
    if (!picked) return "";
    return state.status?.attachments?.built ? '<span class="pill pill-green">Built</span>' : '<span class="pill">Not built yet</span>';
  }

  // id -> textures, from every tank in the garage data (the package page has no tank of its own).
  function garageAttachmentTextures() {
    const map = new Map();
    for (const vehicle of Object.values(state.garage?.vehicles || {})) {
      for (const item of vehicle.attachments || []) if (item.textures?.length) map.set(item.id, item.textures);
    }
    return map;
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
      setHtml(list, '<p class="muted">Open the game\'s Garage once to see the attachments your tanks have equipped.</p>');
      return;
    }
    const selected = selectedAttachments();
    const status = state.status?.attachments;
    const savedIds = new Set(state.savedConfig?.attachment_ids || []);
    const previews = [];
    setHtml(list, attachments.map((item) => {
      const label = attachmentLabel(item.id, item.name, garageAttachmentNames());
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
        <div class="catalog-card-name" title="${escapeHtml(label.tip)}">${escapeHtml(label.text)}</div>
        ${attachmentThumb(item.id)}
        ${previewButtons}
        <div class="catalog-stats">${assets.length ? attachmentTexturePills(assets) : ""}${attachmentStatusPill(item.id)}</div>
        <label class="toggle-row"><input type="checkbox" data-attachment-id="${item.id}" ${checked ? "checked" : ""} ${!checked && !assets.length ? "disabled" : ""}>
          ${assets.length ? `Make sharper (${attachmentScale()}×)` : escapeHtml(item.blocked_reason || "No supported textures")}
        </label>
      </article>`;
    }).join(""));
    list.onclick = (event) => {
      const button = event.target.closest("[data-attachment-preview]");
      if (button) openTextureComparison(previews, Number(button.dataset.attachmentPreview));
    };
  }

  // id -> the game's own name, from every tank in the garage data.
  function garageAttachmentNames() {
    const names = new Map();
    for (const vehicle of Object.values(state.garage?.vehicles || {})) {
      for (const item of vehicle.attachments || []) if (item.name) names.set(item.id, item.name);
    }
    return names;
  }

  export function renderAttachmentPackage() {
    keepListFocus(drawAttachmentPackage);
  }

  function drawAttachmentPackage() {
    const status = state.status?.attachments;
    const selected = selectedAttachments();
    const texts = { build: "Not built yet", sync: "Ready to apply", remove: "Ready to apply" };
    $("attachmentPackageStatus").textContent = status?.error
      || (status?.action === "remove" ? "They will be removed from the game when you apply." : "")
      || (selected.size && !status?.installed ? "Apply to game to build the ones you picked." : "");
    const badge = $("attachmentPackageBadge");
    const [text, cls] = status?.error ? ["Needs attention", "pill-red"]
      : texts[status?.action] ? [texts[status.action], "pill-amber"]
      : status?.installed ? ["In game", "pill-green"]
      : selected.size ? ["Not built yet", "pill-amber"] : ["None picked yet", "pill-neutral"];
    const unsaved = attachmentsUnsaved() && !status?.error;
    badge.textContent = unsaved ? "Unsaved" : text;
    badge.className = `pill-badge ${unsaved ? "pill-amber" : cls}`;
    $("attachmentHeaderMeta").textContent = `${selected.size} selected · ${attachmentScale()}×`;
    const names = new Map((status?.items || []).map((item) => [item.id, item.name]));
    const garageNames = garageAttachmentNames();
    const textures = garageAttachmentTextures();
    for (const item of status?.items || []) if (item.textures?.length) textures.set(item.id, item.textures);
    $("attachmentPackageItems").innerHTML = selected.size ? [...selected].map((id) => {
      const label = attachmentLabel(id, names.get(id), garageNames);
      const assets = textures.get(id) || [];
      return `<div class="attachment-pick" title="${escapeHtml(label.tip)}">${attachmentThumb(id)}
        <label class="toggle-row"><input type="checkbox" data-attachment-id="${id}" checked> ${escapeHtml(label.text)}</label>
        <div class="catalog-stats">${assets.length ? attachmentTexturePills(assets) : ""}${attachmentStatusPill(id)}</div></div>`;
    }).join("") : '<p class="muted">Nothing picked yet.</p>';
  }

  export function renderCurrentAttachmentSelections() {
    const tank = state.config?.tanks.find((item) => item.key === state.activeVehicle);
    keepListFocus(() => {
      renderVehicleAttachments(state.garage?.vehicles?.[tank?.vehicle_dir]);
      renderAttachmentPackage();
    });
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
    bar.innerHTML = defs.map((p) => {
      const active = vehState.category === p.id;
      return `
      <button type="button" class="cat-pill ${active ? "active" : ""}" role="tab" aria-selected="${active}" tabindex="${active ? "0" : "-1"}" data-veh-cat="${escapeHtml(p.id)}">
        <span>${escapeHtml(p.label)}</span>
        <span class="cat-count">${p.count}</span>
      </button>
    `;
    }).join("");
  }

  export function renderActiveVehicleTextures() {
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
      summary.textContent = "Reading the textures…";
      grid.innerHTML = "";
      return;
    }
    const shown = vehicleShownTextures(key);
    summary.textContent = `${shown.length} of ${vehState.textures.length} textures`;
    grid.innerHTML = shown.map((tex, idx) => {
      const params = new URLSearchParams({ entry: tex.entry, variant: "vanilla", thumb: "1" });
      if (tex.pkg) params.set("pkg", tex.pkg);
      const subLabel = tex.skin ? `${tex.part_label} · 3D: ${tex.skin}` : (tex.part_label || tex.pkg);
      const statusPill = tex.skipped
        ? '<span class="pill">Original (1×)</span>'
        : tex.built
          ? '<span class="pill pill-green">Built</span>'
          : tex.cache_file
            ? '<span class="pill">Sharpened before</span>'
            : '<span class="pill">Not built yet</span>';
      const dimsLabel = tex.skipped ? `${tex.vw}×${tex.vh} (original)` : `${tex.vw}×${tex.vh} → ${tex.tw}×${tex.th}`;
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

  let vehicleTexRequest = 0;
  let activeTexLoad = null;

  // The textures are out of date, but the lists built from them stay on screen until the new ones arrive.
  export function invalidateVehicleTextures(key) {
    const cached = state.vehicleTextures[key];
    if (cached) Object.assign(cached, { loaded: false, loading: false });
    if (activeTexLoad?.key !== key) return;
    // The reply on its way describes the textures before the change: ignore it.
    if (activeTexLoad.request === vehicleTexRequest) vehicleTexRequest++;
    activeTexLoad = null;
  }

  export async function loadActiveVehicleTextures(tankKey = state.activeVehicle, { force = false } = {}) {
    syncVehicleSelectors();
    const key = state.activeVehicle;
    const tank = (state.config?.tanks || []).find((t) => t.key === key);
    if (!tank) return;
    const vehState = getVehicleState(key);
    renderVehicleHeader(tank);
    if (!force && vehState.loading && activeTexLoad?.key === key) {
      // Keep the sequence number strictly monotonic while adopting the in-flight request.
      activeTexLoad.request = ++vehicleTexRequest;
      renderActiveVehicleTextures();
      return activeTexLoad.promise;
    }
    const request = ++vehicleTexRequest;
    if (vehState.loaded && !force) {
      renderActiveVehicleTextures();
      return;
    }
    vehState.loading = true;
    renderActiveVehicleTextures();
    const load = { key, request, promise: null };
    load.promise = (async () => {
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
        if (load.request !== vehicleTexRequest) return;
        vehState.textures = data.textures || [];
        vehState.skinDirs = data.skin_dirs || [];
        vehState.includeSkinsChassis = data.include_skins_chassis || [];
        vehState.loaded = true;
        vehState.error = "";
      } catch (err) {
        if (load.request !== vehicleTexRequest) return;
        vehState.error = err.message;
        $("vehTexSummary").textContent = `Could not read the textures: ${err.message}`;
      } finally {
        if (load.request === vehicleTexRequest || state.activeVehicle !== key) vehState.loading = false;
        if (activeTexLoad === load) activeTexLoad = null;
        if (load.request === vehicleTexRequest) renderActiveVehicleTextures();
      }
    })();
    activeTexLoad = load;
    return load.promise;
  }

  let catalogRequest = 0;
  let described = { catalog: null, facts: null, list: [] };

  export async function loadCatalog(rescan = false) {
    const request = ++catalogRequest;
    $("catalogSummary").textContent = "Loading tanks…";
    try {
      // The catalogue is about a thousand entries: it is loaded once and filtered in the browser.
      const data = await apiFetch(`/api/catalog${rescan ? "?rescan=1" : ""}`);
      if (request !== catalogRequest) return;
      state.catalog = data.vehicles || data.catalog || (Array.isArray(data) ? data : []);
      state.catalogLoaded = true;
      state.catalogPage = 1;
      renderCatalogPage();
    } catch (err) {
      if (request === catalogRequest) $("catalogSummary").textContent = `Could not load the tank list: ${err.message}`;
    }
  }

  function describedCatalog() {
    if (described.catalog !== state.catalog || described.facts !== state.vehicleFacts) {
      described = { catalog: state.catalog, facts: state.vehicleFacts,
        list: state.catalog.map((entry) => describeCatalogEntry(entry, state.vehicleFacts)) };
    }
    return described.list;
  }

  // Filter buttons are built once per catalogue and then only toggled, so a focused button keeps its focus.
  function renderFilterGroup(el, kind, options, selected) {
    const signature = JSON.stringify(options.map((o) => o.value));
    if (el._signature !== signature) {
      el._signature = signature;
      el.innerHTML = options.map((o) => `
        <button type="button" class="filter-btn" data-filter="${kind}" data-value="${escapeHtml(o.value)}" aria-pressed="false" title="${escapeHtml(o.title)}">
          ${o.art ? `<img class="filter-art" alt="" src="${escapeHtml(o.art)}">` : ""}<span>${escapeHtml(o.label)}</span>
        </button>`).join("");
    }
    el.hidden = options.length === 0;
    el.querySelectorAll(".filter-btn").forEach((button) => {
      const pressed = selected.has(kind === "tiers" ? Number(button.dataset.value) : button.dataset.value);
      button.setAttribute("aria-pressed", String(pressed));
      button.classList.toggle("active", pressed);
    });
  }

  export function renderPickBar() {
    const n = state.catalogPicked.size;
    $("catalogPickBar").hidden = !n;
    $("btnCatalogAddPicked").textContent = `Add ${n} ${n === 1 ? "tank" : "tanks"}`;
    const selectAllBtn = $("btnCatalogSelectAll");
    const boxes = [...($("catalogGrid")?.querySelectorAll?.(".tank-pick") || [])];
    if (selectAllBtn && boxes.length >= 2) {
      const allPicked = boxes.every((box) => box.checked);
      selectAllBtn.textContent = allPicked ? `Deselect shown (${boxes.length})` : `Select all shown (${boxes.length})`;
    }
  }

  export function pickTank(data, picked) {
    const key = `${data.nation}:${data.dir}`;
    if (picked) state.catalogPicked.set(key, { nation: data.nation, dir: data.dir, name: data.name, tier: data.tier });
    else state.catalogPicked.delete(key);
    renderPickBar();
  }

  export async function addPickedTanks() {
    const draft = state.draft;
    if (!draft) return;
    const before = draft.tanks?.length || 0;
    for (const [key, tank] of [...state.catalogPicked]) {
      if (state.draft !== draft) break; // selections were reloaded; the rest stay ticked
      const wanted = () => state.catalogPicked.has(key); // unticked or cleared while waiting
      if (!wanted()) continue;
      await addVehicleToConfig(tank.nation, tank.dir, tank.name, tank.tier, { quiet: true, wanted });
      if (state.draft?.tanks?.some((t) => t.nation === tank.nation && t.vehicle_dir === tank.dir)) state.catalogPicked.delete(key);
    }
    renderCatalogPage();
    $("catalogSearch").focus?.({ preventScroll: true }); // the button bar is gone
    const added = (state.draft?.tanks?.length || 0) - before;
    if (added > 0) toast(`Added ${added} ${added === 1 ? "tank" : "tanks"}. Apply to game to finish.`, "ok");
  }

  export function renderCatalogPage() {
    const all = describedCatalog();
    const query = $("catalogSearch").value;
    const searching = normalizeSearch(query) !== "";
    const garageVehicles = state.garage?.available ? (state.garage.vehicles || {}) : null;
    const knownOwnedDirs = state.accounts?.ownership_state === "known"
      ? new Set(state.accounts.active_owned_dirs || [])
      : null;
    const garageDirs = knownOwnedDirs || (garageVehicles ? new Set(Object.keys(garageVehicles)) : null);
    const filters = state.catalogFilters;

    const nations = [...new Set(all.map((d) => d.entry.nation).filter(Boolean))]
      .sort((a, b) => nationLabel(a).localeCompare(nationLabel(b)));
    const tiers = [...new Set(all.map((d) => d.info.tier).filter((t) => t > 0))].sort((a, b) => a - b);
    const classes = CLASS_ORDER.filter((c) => all.some((d) => d.info.cls === c));
    renderFilterGroup($("catalogNations"), "nations", nations.map((n) => ({
      value: n, label: nationLabel(n), title: nationLabel(n), art: gameArtUrl("nation", n) })), filters.nations);
    renderFilterGroup($("catalogTiers"), "tiers", tiers.map((t) => ({
      value: String(t), label: romanTier(t), title: `Tier ${romanTier(t)}` })), filters.tiers);
    renderFilterGroup($("catalogClasses"), "classes", classes.map((c) => ({
      value: c, label: CLASS_LABELS[c], title: CLASS_LABELS[c], art: gameArtUrl("class", c) })), filters.classes);

    const garageWrap = $("catalogGarageWrap");
    garageWrap.hidden = !garageDirs;
    $("catalogGarageOnly").checked = state.catalogGarageOnly;
    $("catalogGarageOnly").disabled = searching;
    garageWrap.title = searching ? "Searching looks in all tanks" : "";
    if (garageDirs) {
      const inGarage = all.filter((d) => garageDirs.has(d.entry.vehicle_dir) && d.info.tier > 0).length;
      $("catalogGarageLabel").textContent = `Only my garage (${inGarage})`;
    }
    $("garageHintBanner").hidden = Boolean(garageDirs);
    const anyFilter = filters.nations.size || filters.tiers.size || filters.classes.size;
    $("btnCatalogClear").hidden = !anyFilter;

    const results = filterCatalog(all, {
      query, nations: filters.nations, tiers: filters.tiers, classes: filters.classes,
      garageDirs, onlyGarage: state.catalogGarageOnly,
    });
    const configuredByDir = new Map((state.config?.tanks || []).map((t) => [`${t.nation}:${t.vehicle_dir}`, t]));
    const unaddedAll = results.filter(({ entry: v }) => !configuredByDir.has(`${v.nation}:${v.vehicle_dir}`));
    const addedAll = results.filter(({ entry: v }) => configuredByDir.has(`${v.nation}:${v.vehicle_dir}`));
    const totalPages = Math.max(1, Math.ceil(unaddedAll.length / PAGE_SIZE));
    state.catalogPage = Math.max(1, Math.min(state.catalogPage || 1, totalPages));
    const start = (state.catalogPage - 1) * PAGE_SIZE;
    const unaddedShown = unaddedAll.slice(start, start + PAGE_SIZE);
    $("catalogSummary").textContent = !state.catalogLoaded ? "Loading tanks…"
      : `${results.length} ${results.length === 1 ? "tank" : "tanks"}${searching ? " found in all tanks" : ""}`;

    const selectAllBtn = $("btnCatalogSelectAll");
    if (selectAllBtn) {
      selectAllBtn.hidden = unaddedShown.length < 2;
      const allPicked = unaddedShown.length > 0 && unaddedShown.every(({ entry: v }) => state.catalogPicked.has(`${v.nation}:${v.vehicle_dir}`));
      selectAllBtn.textContent = allPicked
        ? `Deselect shown (${unaddedShown.length})`
        : `Select all shown (${unaddedShown.length})`;
    }

    const renderCatalogCard = ({ entry: v, info }) => {
      const existingTank = configuredByDir.get(`${v.nation}:${v.vehicle_dir}`);
      const gVeh = garageVehicles ? garageVehicles[v.vehicle_dir] : null;
      const isOwned = knownOwnedDirs ? knownOwnedDirs.has(v.vehicle_dir) : Boolean(gVeh);
      const equipped3d = (gVeh?.styles || []).filter((s) => s.is_3d);
      const picked = !existingTank && state.catalogPicked.has(`${v.nation}:${v.vehicle_dir}`);
      const label = [info.name, info.roman ? `tier ${info.roman}` : "", info.classLabel.toLowerCase()].filter(Boolean).join(", ");
      return `
        <article class="tank-card tank-card-add${existingTank ? " is-added" : ""}${picked ? " is-picked" : ""}" aria-label="${escapeHtml(label)}">
          ${existingTank ? "" : `<input type="checkbox" class="tank-pick" aria-label="Select ${escapeHtml(info.name)} to add" ${picked ? "checked" : ""}
            data-nation="${escapeHtml(v.nation)}" data-dir="${escapeHtml(v.vehicle_dir)}" data-name="${escapeHtml(v.display_name || v.vehicle_dir)}" data-tier="${info.tier || ""}">`}
          ${v.nation ? `<img class="tank-flag" alt="" loading="lazy" decoding="async" src="${escapeHtml(gameArtUrl("flag", v.nation))}">` : ""}
          <span class="tank-card-top">
            ${info.cls ? `<img class="tank-class-icon" alt="" src="${escapeHtml(gameArtUrl("class", info.cls))}">` : ""}
            <b class="tank-tier">${escapeHtml(info.roman)}</b>
          </span>
          <img class="tank-art" alt="" loading="lazy" decoding="async" src="/api/vehicle-icon?vehicle=${encodeURIComponent(v.vehicle_dir)}">
          <span class="tank-card-name">${escapeHtml(info.name)}</span>
          <span class="tank-card-status">
            ${existingTank ? '<span class="pill-badge pill-green">Added</span>' : isOwned ? '<span class="pill-badge pill-green">In your garage</span>' : "<span></span>"}
            ${equipped3d.length ? `<em title="Equipped 3D style: ${escapeHtml(equipped3d.map((s) => s.name).join(", "))}">3D style</em>` : ""}
          </span>
          ${existingTank
            ? `<button type="button" class="btn btn-secondary btn-sm" data-open-added-tank="${escapeHtml(existingTank.key)}" aria-label="${escapeHtml(info.name)} is added. Open it">Open</button>`
            : `<button type="button" class="btn btn-secondary btn-sm btn-add-catalog" aria-label="Add ${escapeHtml(info.name)}"
                data-nation="${escapeHtml(v.nation)}" data-dir="${escapeHtml(v.vehicle_dir)}" data-name="${escapeHtml(v.display_name || v.vehicle_dir)}"
                data-tier="${info.tier || ""}">Add</button>`}
        </article>`;
    };

    $("catalogGrid").innerHTML = unaddedShown.length
      ? unaddedShown.map(renderCatalogCard).join("")
      : !addedAll.length
        ? `<p class="muted">${state.catalogLoaded ? "No tanks match." : ""}</p>`
        : "";

    const addedGrid = $("catalogAddedGrid");
    if (addedGrid) {
      addedGrid.hidden = addedAll.length === 0;
      addedGrid.innerHTML = addedAll.length
        ? `<div class="catalog-section-head"><span>Already added for upscaling (${addedAll.length})</span></div>`
          + addedAll.map(renderCatalogCard).join("")
        : "";
    }

    for (const key of [...state.catalogPicked.keys()]) if (configuredByDir.has(key)) state.catalogPicked.delete(key);
    renderPickBar();

    const pager = $("catalogPager");
    if (pager) {
      pager.hidden = totalPages <= 1;
      if (totalPages > 1) {
        const cur = state.catalogPage;
        const nums = new Set([1, totalPages]);
        for (let p = Math.max(1, cur - 2); p <= Math.min(totalPages, cur + 2); p++) nums.add(p);
        const sorted = [...nums].sort((a, b) => a - b);
        const btns = [`<button type="button" class="btn btn-secondary btn-sm" data-catalog-page="${cur - 1}" ${cur <= 1 ? "disabled" : ""}>‹ Prev</button>`];
        let prev = 0;
        for (const p of sorted) {
          if (prev && p - prev > 1) btns.push('<span class="pager-ellipsis" aria-hidden="true">…</span>');
          btns.push(`<button type="button" class="btn btn-secondary btn-sm${p === cur ? " is-current" : ""}" data-catalog-page="${p}" ${p === cur ? 'aria-current="page"' : ""}>${p}</button>`);
          prev = p;
        }
        btns.push(`<button type="button" class="btn btn-secondary btn-sm" data-catalog-page="${cur + 1}" ${cur >= totalPages ? "disabled" : ""}>Next ›</button>`);
        btns.push(`<span class="muted pager-info">Page ${cur} of ${totalPages}</span>`);
        pager.innerHTML = btns.join("");
      } else {
        pager.innerHTML = "";
      }
    }
  }

  export function switchVehicleView(view, { fromHistory = false } = {}) {
    state.vehicleView = view === "catalog" ? "catalog" : "mine";
    $("myVehiclesView").hidden = state.vehicleView !== "mine";
    $("vehiclesCatalog").hidden = state.vehicleView !== "catalog";
    updateVehiclesBackButton();
    if (!fromHistory && state.page === "vehicles" && typeof pushHistoryState === "function") {
      pushHistoryState();
    }
    if (state.vehicleView === "mine") {
      loadActiveVehicleTextures(state.activeVehicle);
    } else if (!state.catalogLoaded) {
      loadCatalog();
    } else {
      renderCatalogPage();
    }
    if (state.vehicleView === "catalog") $("catalogSearch").focus();
  }

  export function savedTexturePaths(data) {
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

  export function unavailableTextures(textures, chosen, scale) {
    if (!chosen.size) return [];
    const available = new Set(textures.filter((tex) => chosen.has(tex.entry) && !textureBuildLimit(tex, scale)).map((tex) => tex.entry));
    return [...chosen].filter((entry) => !available.has(entry));
  }

  function selectionChanged(saved, chosen, savedScale, scale) {
    return saved !== null && (savedScale !== scale || saved.size !== chosen.size || [...chosen].some((entry) => !saved.has(entry)));
  }

  export function camoSelectionChanged() {
    if (state.savedCamoSelection === null) return false;
    return selectionChanged(
      state.savedCamoSelection,
      state.camoSelection,
      state.savedCamoScaleOverride,
      state.camoScaleOverride,
    ) || state.savedCamoScale !== state.camoScale;
  }

  export function updateCamoControls() {
    if (state.savedCamoSelection === null) return;
    const unavailable = unavailableTextures(state.camoCatalog, state.camoSelection, state.camoScale);
    $("camoScale").options[0].textContent = `Use global (${defaultScales().camo_scale}×)`;
    $("camoScale").value = state.camoScaleOverride == null ? "" : String(state.camoScaleOverride);
    $("vehGarageCamosList").querySelectorAll("[data-vehicle-camo]").forEach((el) => { el.disabled = el.dataset.blocked === "true" && !el.checked; });
    $("camoOptEnabled").checked = state.config?.include_camos !== false;
    $("camoOptBadges").checked = Boolean(state.config?.camo_mark_badges);
    $("camoHeaderMeta").textContent = `${state.camoSelection.size} selected · ${state.camoScale}×`;
    $("camoSummary").textContent = unavailable.length ? `${unavailable.length} selected pattern(s) not available at this detail. Remove them before building.` : "";
    $("btnRemoveMissingCamos").hidden = !unavailable.length;
    $("btnBuildCatalogCamos").disabled = state.jobRunning || !state.camoSelection.size || Boolean(unavailable.length);
    const badge = targetBadgeState("camos");
    $("camoHeaderBadge").textContent = badge?.text || (camoSelectionChanged() ? "Unsaved" : state.status?.camos?.synced ? "In game" : "Not built yet");
    $("camoHeaderBadge").className = `pill-badge ${badge?.cls || (camoSelectionChanged() || !state.status?.camos?.synced ? "pill-amber" : "pill-green")}`;
    updateApplyArea();
  }

  export function renderCamoCatalog() {
    if (!state.camoCatalogLoaded) return;
    const items = state.camoCatalog.filter((tex) => state.camoSelection.has(tex.entry));
    const missing = [...state.camoSelection].filter((entry) => !state.camoCatalog.some((tex) => tex.entry === entry));
    const labels = camoLabels(items);
    $("camoCatalogGrid").innerHTML = items.map((tex, index) => {
      const params = new URLSearchParams({ entry: tex.entry, variant: "vanilla", thumb: "1" });
      const reason = textureBuildLimit(tex, state.camoScale);
      const label = labels[index];
      return `<article class="catalog-card camo-card"><button class="camo-card-preview" type="button" data-camo-preview="${index}" aria-label="Inspect ${escapeHtml(label.text)}"><img class="catalog-preview-image" src="/api/texture-image?${escapeHtml(params)}" alt="" loading="lazy" decoding="async"></button><div class="catalog-card-name" title="${escapeHtml(label.tip)}">${escapeHtml(label.text)}</div><div class="catalog-stats"><span class="pill">${escapeHtml(textureTargetLabel(tex, state.camoScale, reason))}</span>${tex.fourcc ? `<span class="pill">${escapeHtml(tex.tex_type || "AM")} · ${escapeHtml(tex.fourcc)}</span>` : ""}</div><label class="toggle-row"><input type="checkbox" data-camo-remove="${escapeHtml(tex.entry)}" checked> ${escapeHtml(reason || "Make sharper")}</label></article>`;
    }).join("") + missing.map((entry) => `<article class="catalog-card"><div class="catalog-card-name">${escapeHtml(entry.split("/").at(-1))}</div><p class="muted">Not in this game version</p><button type="button" class="btn btn-secondary btn-sm" data-camo-remove="${escapeHtml(entry)}">Remove</button></article>`).join("") || '<p class="muted">No patterns picked yet.</p>';
    $("camoCatalogGrid").onclick = (event) => {
      const preview = event.target.closest("[data-camo-preview]");
      if (preview) openTextureComparison(items, Number(preview.dataset.camoPreview));
      const remove = event.target.closest("button[data-camo-remove]");
      if (remove) {
        state.camoSelection.delete(remove.dataset.camoRemove);
        syncCamoDraftFromSelection();
        renderCamoCatalog();
        renderMyTanks();
      }
    };
    updateCamoControls();
  }

  function equippedStyleDirs(vehicle, available) {
    const equipped = new Set((vehicle?.skin_dirs || []).map(s => s.toLowerCase()));
    return (available || []).filter(s => equipped.has(s.toLowerCase()));
  }

  function selectEquippedExtras(vehicle) {
    if (!vehicle) return;
    const patterns = new Set((vehicle.camos || []).map(c => c.entry));
    const ids = new Set((vehicle.attachments || []).filter(a =>
      Number.isInteger(a.id) && a.id > 0 && a.textures?.length && !a.blocked_reason).map(a => a.id));
    // Both packages are shared. Never reverse an existing tank's opt-out.
    for (const tank of state.draft.tanks || []) {
      const other = state.garage.vehicles[tank.vehicle_dir];
      for (const c of other?.camos || []) patterns.delete(c.entry);
      for (const a of other?.attachments || []) ids.delete(a.id);
    }
    if (ids.size) {
      const selected = selectedAttachments();
      for (const id of ids) selected.add(id);
      state.draft.attachment_ids = [...selected].sort((a, b) => a - b);
    }
    if (!patterns.size || state.draft.include_camos === false || !state.camoCatalogLoaded) return;
    const previous = state.camoSelection.size;
    for (const tex of state.camoCatalog) {
      if (patterns.has(tex.entry) && !textureBuildLimit(tex, state.camoScale)) state.camoSelection.add(tex.entry);
    }
    if (state.camoSelection.size !== previous) syncCamoDraftFromSelection();
  }

  export async function addVehicleToConfig(nation, vehicleDir, displayName, tier, { quiet = false, wanted = () => true } = {}) {
    if (!state.draft) return;
    const garageVeh = state.garage?.available ? state.garage.vehicles?.[vehicleDir] : null;
    if (garageVeh?.camos?.length && state.draft.include_camos !== false && !state.camoCatalogLoaded) {
      const draft = state.draft;
      const loaded = await loadCamoCatalog();
      if (draft !== state.draft) {
        toast("Your selections changed while loading. Add the tank again.", "warn");
        return;
      }
      if (!loaded) toast("Camouflages couldn't be checked. Review them on the tank page.", "warn");
    }
    if (!wanted() || state.draft.tanks?.some(t => t.vehicle_dir === vehicleDir && t.nation === nation)) return;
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
    const shownName = tankInfo({ vehicle_dir: vehicleDir, display_name: displayName }, state.vehicleFacts).name;
    const equippedSkinChassis = equippedStyleDirs(garageVeh, catalogRec?.skin_dirs);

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
    selectEquippedExtras(garageVeh);
    state.draft.tanks = [...(state.draft.tanks || []), newTank];
    state.activeVehicle = key;
    renderMyTanks();
    renderCatalogPage();
    updateApplyArea();
    if (quiet) return;
    toast(
      equippedSkinChassis.length > 0
        ? `Added ${shownName} with its equipped 3D style. Apply to game to finish.`
        : `Added ${shownName}. Apply to game to finish.`,
      "ok",
    );
  }
