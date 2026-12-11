  const ROMAN_TIERS = ["", "I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X", "XI"];
  const SHORT_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

  function formatReplayVehicle(r) {
    if (r?.vehicle_display_name) return r.vehicle_display_name;
    const text = String(r?.vehicle_dir || r?.vehicle || "").trim();
    if (!text) return "";
    const idx = text.indexOf(":");
    const dash = text.indexOf("-");
    const splitAt = idx >= 0 ? idx : dash;
    const model = splitAt >= 0 ? text.slice(splitAt + 1) : text;
    return model.replace(/^[A-Za-z]+\d+_/, "").replace(/_/g, " ");
  }

  function formatRomanTier(tier) {
    const n = Number(tier);
    if (!Number.isInteger(n) || n < 1) return "";
    return ROMAN_TIERS[n] || String(n);
  }

  function formatFriendlyDate(r) {
    const raw = String(r?.date_time || "").trim();
    const m = /^(\d{2})\.(\d{2})\.(\d{4})\s+(\d{2}):(\d{2})/.exec(raw);
    if (m) {
      const month = SHORT_MONTHS[Number(m[2]) - 1] || m[2];
      return `${m[1]} ${month} ${m[3]} · ${m[4]}:${m[5]}`;
    }
    if (raw) return raw;
    if (r?.mtime) {
      const d = new Date(r.mtime * 1000);
      return d.toLocaleDateString(undefined, { day: "2-digit", month: "short", year: "numeric" });
    }
    return "";
  }

  function renderReplayCamStatus() {
    const studio = state.status?.replay_studio || state.replayLab?.studio;
    const enabled = (state.draft?.replay_cam_enabled ?? studio?.enabled ?? state.replayLab?.enabled) !== false;
    if ($("chkReplayCamEnabled")) $("chkReplayCamEnabled").checked = enabled;

    const pill = $("replayStudioFilePill");
    if (pill) {
      const sizeText = studio?.size ? ` · ${formatBytes(studio.size)}` : "";
      pill.textContent = `${studio?.wotmod || "wotgim_camera_studio.wotmod"}${sizeText}`;
    }

    const badge = $("replayCamStatusBadge");
    if (!badge) return;
    if (!studio && !state.replayLab) {
      badge.textContent = "Checking…";
      badge.className = "pill-badge pill-neutral";
    } else if (studio?.error) {
      badge.textContent = "Blocked";
      badge.className = "pill-badge pill-red";
      badge.title = studio.error;
    } else if (enabled && studio?.synced) {
      badge.textContent = "Installed";
      badge.className = "pill-badge pill-green";
    } else if (enabled && studio?.action === "sync") {
      badge.textContent = "Sync Pending";
      badge.className = "pill-badge pill-amber";
    } else if (enabled) {
      badge.textContent = "Pending Build";
      badge.className = "pill-badge pill-amber";
    } else if (!enabled && studio?.installed) {
      badge.textContent = "Disabled (Sync to Remove)";
      badge.className = "pill-badge pill-amber";
    } else {
      badge.textContent = "Disabled";
      badge.className = "pill-badge pill-neutral";
    }
  }

  function renderReplayList() {
    const lab = state.replayLab;
    const replays = lab?.client_replays || [];
    const listEl = $("replayClientList");
    const emptyEl = $("replayClientEmpty");

    if ($("tabCountReplays")) $("tabCountReplays").textContent = String(replays.length);
    if ($("replayFolderPath")) {
      $("replayFolderPath").textContent = lab?.replays_dir ? `Folder: ${lab.replays_dir}` : "";
    }
    if (!listEl) return;

    const query = ($("replaySearchInput")?.value || "").trim().toLowerCase();
    const filtered = query
      ? replays.filter((r) => {
          const hay = [
            r.map_display_name,
            r.map_name,
            r.vehicle_display_name,
            r.vehicle_dir,
            r.vehicle,
            r.battle_type_name,
            r.filename,
            r.date_time,
          ].filter(Boolean).join(" ").toLowerCase();
          return hay.includes(query);
        })
      : replays;

    if (emptyEl) emptyEl.hidden = replays.length > 0;
    if (replays.length === 0) {
      listEl.innerHTML = "";
      return;
    }
    if (filtered.length === 0) {
      listEl.innerHTML = `<p class="muted">No replays match "${escapeHtml(query)}".</p>`;
      return;
    }

    listEl.innerHTML = filtered.map((r) => {
      const title = r.map_display_name || r.map_name || r.filename;
      const vehicleName = formatReplayVehicle(r);
      const roman = formatRomanTier(r.vehicle_tier);
      const dateStr = formatFriendlyDate(r);
      const sizeStr = r.size ? formatBytes(r.size) : "";
      const meta = [vehicleName, dateStr, sizeStr].filter(Boolean).join(" · ");
      const mapImg = r.map_name
        ? `<img class="replay-thumb-img" src="/api/map-icon?map=${encodeURIComponent(r.map_name)}" alt="" loading="lazy" decoding="async" />`
        : "";
      const tankImg = r.vehicle_dir
        ? `<img class="replay-thumb-img" src="/api/vehicle-icon?vehicle=${encodeURIComponent(r.vehicle_dir)}" alt="" loading="lazy" decoding="async" />`
        : "";
      const badges = [
        roman ? `<span class="pill">Tier ${escapeHtml(roman)}</span>` : "",
        r.battle_type_name ? `<span class="pill">${escapeHtml(r.battle_type_name)}</span>` : "",
      ].filter(Boolean).join("");
      return `<div class="replay-item" role="listitem" title="${escapeHtml(r.filename || "")}">
        <div class="replay-item-thumbs">
          <div class="replay-thumb-map">${mapImg}</div>
          ${r.vehicle_dir ? `<div class="replay-thumb-tank">${tankImg}</div>` : ""}
        </div>
        <div class="replay-item-main">
          <div class="replay-item-head">
            <span class="replay-item-title">${escapeHtml(title)}</span>
            ${badges ? `<div class="replay-item-badges">${badges}</div>` : ""}
          </div>
          <div class="replay-item-meta">${escapeHtml(meta || r.filename)}</div>
        </div>
        <button type="button" class="btn btn-primary btn-sm" data-open-replay="${escapeHtml(r.path)}">Open</button>
      </div>`;
    }).join("");
  }

  function renderReplayLab() {
    renderReplayCamStatus();
    renderReplayList();
  }

  async function loadReplayLab() {
    try {
      state.replayLab = await apiFetch("/api/replay-lab");
      renderReplayLab();
    } catch (err) {
      toast(`Replay Lab error: ${err.message}`, "err");
    }
  }
