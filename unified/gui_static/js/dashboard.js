import { $, escapeHtml, formatBytes, PAGE_SIZE, state } from "./state.js";
import { countGraphicsOptions, GRAPHICS_OPTION_KEYS } from "./apply.js";
import { compareTanks, nationLabel, normalizeSearch, sizeLabelReminderInfo, tankInfo } from "./tanks.js";
import { canQueueTarget, targetBadgeState } from "./draft.js";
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

  function tankCardHtml(t, info, index = 0) {
    const { st, exists, pillClass, pillText } = tankStatusInfo(t);
    const size = exists ? formatBytes(st.size) : "";
    const label = [info.name, info.roman ? `tier ${info.roman}` : "", info.classLabel.toLowerCase(), pillText, size].filter(Boolean).join(", ");
    return `
      <button type="button" class="tank-card ${t.enabled === false ? "is-off" : ""}" data-tank-key="${escapeHtml(t.key)}"
        aria-label="${escapeHtml(label)}. Open tank page">
        ${t.nation ? `<img class="tank-flag" alt="" loading="lazy" decoding="async" src="${escapeHtml(gameArtUrl("flag", t.nation))}">` : ""}
        <span class="tank-card-top">
          ${info.cls ? `<img class="tank-class-icon" alt="" src="${escapeHtml(gameArtUrl("class", info.cls))}">` : ""}
          <b class="tank-tier">${escapeHtml(info.roman)}</b>
        </span>
        <img class="tank-art" alt="" ${index < 6 ? 'loading="eager"' : 'loading="lazy" decoding="async"'} src="/api/vehicle-icon?vehicle=${encodeURIComponent(t.vehicle_dir)}">
        <span class="tank-card-name">${escapeHtml(info.name)}</span>
        <span class="tank-card-status">
          <span class="pill-badge ${pillClass}" data-tank-badge="${escapeHtml(t.key)}">${escapeHtml(pillText)}</span>
          <em>${escapeHtml(size)}</em>
        </span>
      </button>`;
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
      : [`${picked} sharper`, notYet > 0 ? `${notYet} more in your garage` : ""].filter(Boolean).join(" · ");

    const attachments = (cfg.attachment_ids || []).length;
    $("tileAttachmentsText").textContent = state.status?.attachments?.error ? "Needs attention"
      : attachments ? `${attachments} sharper` : "None picked yet";

    const studio = state.status?.replay_studio;
    $("tileStudioText").textContent = cfg.replay_cam_enabled === false ? "Turned off"
      : studio?.installed ? "Installed · F4 in any replay" : state.status ? "Ready to apply" : "Checking…";
  }

  let garageLimit = PAGE_SIZE;

  export function bindGarageFilters() {
    const filter = () => {
      garageLimit = PAGE_SIZE;
      renderGarageCards();
    };
    $("garageList").addEventListener("click", (event) => {
      const compact = $("myTanksGrid").classList.toggle("compact");
      event.currentTarget.setAttribute("aria-pressed", String(compact));
    });
    $("garageSearch").addEventListener("input", filter);
    $("garageSort").addEventListener("change", filter);
    $("garagePending").addEventListener("change", filter);
    $("garageMore").addEventListener("click", () => {
      const firstNew = garageLimit;
      garageLimit += PAGE_SIZE;
      renderGarageCards();
      $("myTanksGrid").children[firstNew]?.focus({ preventScroll: true });
    });
  }

  function renderGarageCards() {
    const tanks = state.config?.tanks || [];
    const query = normalizeSearch($("garageSearch").value);
    const pending = $("garagePending").checked;
    const sort = $("garageSort").value;
    const rows = [];
    let totalBytes = 0;
    for (const t of tanks) {
      const { st, exists, synced, needsRebuild } = tankStatusInfo(t);
      const size = Number(st.size) || 0;
      totalBytes += size;
      if (pending && (t.enabled === false || (exists && synced && !needsRebuild))) continue;
      const info = tankInfo(t, state.vehicleFacts);
      if (query && !normalizeSearch([info.name, info.short, nationLabel(info.nation), t.vehicle_dir].join(" ")).includes(query)) continue;
      rows.push({ t, info, size });
    }
    rows.sort((a, b) => sort === "name" ? a.info.name.localeCompare(b.info.name)
      : (sort === "size" && b.size - a.size) || compareTanks(a.info, b.info));
    $("garageFilters").hidden = !tanks.length;
    const count = rows.length === tanks.length ? tanks.length : rows.length + " of " + tanks.length;
    $("garageSummary").textContent = tanks.length
      ? count + (tanks.length === 1 ? " tank" : " tanks") + (totalBytes ? " · " + formatBytes(totalBytes) + (rows.length === tanks.length ? "" : " total") : "") : "";
    const grid = $("myTanksGrid");
    const html = rows.length ? rows.slice(0, garageLimit).map(({ t, info }, i) => tankCardHtml(t, info, i)).join("")
      : '<p class="muted">' + (tanks.length ? "No tanks match these filters." : "No tanks yet. Add one to get sharper textures in the game.") + '</p>';
    if (grid._cards !== html) {
      const focused = document.activeElement?.dataset?.tankKey;
      grid.innerHTML = html;
      grid._cards = html;
      grid.querySelectorAll?.(".tank-art").forEach((img) => {
        img.addEventListener("error", () => {
          img.hidden = true;
        }, { once: true });
      });
      if (focused) grid.querySelector('[data-tank-key="' + CSS.escape(focused) + '"]')?.focus({ preventScroll: true });
    }
    $("garageMore").hidden = rows.length <= garageLimit;
    $("garageMore").textContent = "Show more (" + Math.max(0, rows.length - garageLimit) + ")";
  }

  export function renderMyTanks() {
    if (state.page !== "tanks") {
      if (state.page === "vehicles") {
        syncVehicleSelectors();
        const activeTank = state.config?.tanks?.find((t) => t.key === state.activeVehicle);
        if (state.vehicleView === "mine" && activeTank) renderVehicleHeader(activeTank);
      }
      return;
    }
    renderCoreSummary();
    renderWotmodInventory();
    const cfg = state.config;
    const grid = $("myTanksGrid");
    if (!cfg) {
      grid._cards = null;
      grid.innerHTML = `<p class="muted">Loading your tanks…</p>`;
      return;
    }
    renderGarageTiles(cfg);

    renderGarageCards();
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
