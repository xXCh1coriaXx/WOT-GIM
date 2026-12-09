  function formatReplayTime(sec) {
    const val = Math.max(0, Number(sec) || 0);
    const mins = Math.floor(val / 60);
    const rem = val - mins * 60;
    return `${String(mins).padStart(2, "0")}:${rem.toFixed(1).padStart(4, "0")}`;
  }

  function captureKey(cap) {
    return cap ? `${cap.scene_id}/${cap.filename}` : "";
  }

  function captureImageUrl(cap) {
    return `/api/replay-lab/capture-image?${new URLSearchParams({ scene: cap.scene_id, file: cap.filename })}`;
  }

  function formatCaptureLabel(cap) {
    if (!cap) return "None";
    return cap.meta?.label || cap.filename;
  }

  function syncAbSlotSelection(captures) {
    const list = captures || [];
    const findMatch = (selected) => selected
      ? list.find((c) => c.scene_id === selected.scene_id && c.filename === selected.filename) || null
      : null;
    state.abCaptureA = findMatch(state.abCaptureA);
    state.abCaptureB = findMatch(state.abCaptureB);
  }

  async function loadReplayLab(forcePopulate = false) {
    try {
      const data = await apiFetch("/api/replay-lab");
      state.replayLab = data;
      const scenes = data.scenes || [];
      if (state.activeSceneId && !scenes.some((s) => s.id === state.activeSceneId)) {
        state.activeSceneId = "";
      }
      if (!state.activeSceneId && !state.replayNewSceneDraft && scenes.length > 0) {
        state.activeSceneId = scenes[0].id;
      }
      syncAbSlotSelection(data.captures);
      renderReplayLab(forcePopulate);
    } catch (err) {
      toast(`Replay Lab error: ${err.message}`, "err");
    }
  }

  function updateSceneAnglesDegrees() {
    const el = $("sceneAnglesDegrees");
    if (!el) return;
    const radToDeg = (id, fallback = 0) => {
      const v = Number($(id)?.value);
      const rad = Number.isFinite(v) ? v : fallback;
      return ((rad * 180) / Math.PI).toFixed(1);
    };
    el.textContent = `Yaw ${radToDeg("sceneCamYaw", 0)}° · Pitch ${radToDeg("sceneCamPitch", 0)}° · Roll ${radToDeg("sceneCamRoll", 0)}° · FOV ${radToDeg("sceneCamFov", 1.0472)}°`;
  }

  function populateSceneInspector(scene) {
    const pos = scene?.camera?.pos || [0, 50, 0];
    const ypr = scene?.camera?.ypr || [0, 0, 0];
    const fov = scene?.camera?.fov ?? 1.0472;
    const timeSec = scene?.time_sec ?? 0;

    if ($("sceneName")) $("sceneName").value = scene?.name || "";
    if ($("sceneReplayPath")) $("sceneReplayPath").value = scene?.replay_path || "";
    if ($("sceneTimeSec")) $("sceneTimeSec").value = String(timeSec);
    if ($("sceneTimeFormatted")) $("sceneTimeFormatted").textContent = formatReplayTime(timeSec);
    if ($("sceneCamX")) $("sceneCamX").value = String(pos[0] ?? 0);
    if ($("sceneCamY")) $("sceneCamY").value = String(pos[1] ?? 0);
    if ($("sceneCamZ")) $("sceneCamZ").value = String(pos[2] ?? 0);
    if ($("sceneCamYaw")) $("sceneCamYaw").value = String(ypr[0] ?? 0);
    if ($("sceneCamPitch")) $("sceneCamPitch").value = String(ypr[1] ?? 0);
    if ($("sceneCamRoll")) $("sceneCamRoll").value = String(ypr[2] ?? 0);
    if ($("sceneCamFov")) $("sceneCamFov").value = String(fov);
    if ($("sceneHideHud")) $("sceneHideHud").checked = scene?.hud_visible === false;
    if ($("sceneNotes")) $("sceneNotes").value = scene?.notes || "";
    if ($("btnDeleteScene")) $("btnDeleteScene").disabled = false;
    if ($("btnLaunchScene")) $("btnLaunchScene").disabled = !scene?.id;
    updateSceneAnglesDegrees();
  }

  function renderReplayCamStatus() {
    const lab = state.replayLab;
    const enabled = (state.draft?.replay_cam_enabled ?? lab?.enabled) !== false;
    if ($("chkReplayCamEnabled")) $("chkReplayCamEnabled").checked = enabled;

    const badge = $("replayCamStatusBadge");
    if (!badge) return;
    if (!lab) {
      badge.textContent = "Checking…";
      badge.className = "pill-badge pill-neutral";
    } else if (enabled && lab.core_has_mod) {
      badge.textContent = "Installed in Core";
      badge.className = "pill-badge pill-green";
    } else if (enabled && !lab.core_has_mod) {
      badge.textContent = "Pending Core Sync";
      badge.className = "pill-badge pill-amber";
    } else if (!enabled && lab.core_has_mod) {
      badge.textContent = "Disabled (Sync to Remove)";
      badge.className = "pill-badge pill-amber";
    } else {
      badge.textContent = "Disabled";
      badge.className = "pill-badge pill-neutral";
    }
  }

  function renderReplayCaptures() {
    const lab = state.replayLab;
    const scenes = lab?.scenes || [];
    const captures = lab?.captures || [];

    if ($("abSlotALabel")) $("abSlotALabel").textContent = formatCaptureLabel(state.abCaptureA);
    if ($("abSlotBLabel")) $("abSlotBLabel").textContent = formatCaptureLabel(state.abCaptureB);
    if ($("btnCompareCaptures")) $("btnCompareCaptures").disabled = !(state.abCaptureA && state.abCaptureB);

    const grid = $("replayCapturesGrid");
    if (!grid) return;
    if (captures.length === 0) {
      grid.innerHTML = `<p class="muted">No PNG captures yet. Launch a scene with Auto-Screenshot or press Ctrl+F9 in a replay.</p>`;
      return;
    }
    const sceneNames = new Map(scenes.map((s) => [s.id, s.name || s.id]));
    const keyA = captureKey(state.abCaptureA);
    const keyB = captureKey(state.abCaptureB);
    grid.innerHTML = captures.map((cap, idx) => {
      const k = captureKey(cap);
      const isA = k === keyA;
      const isB = k === keyB;
      const meta = cap.meta || {};
      const label = meta.label || cap.filename;
      const ts = new Date((meta.captured_at || cap.mtime || 0) * 1000).toLocaleString();
      const sceneLabel = sceneNames.get(cap.scene_id) || (cap.scene_id === "manual" ? "Manual" : cap.scene_id);
      const pills = [
        sceneLabel ? `<span class="pill">${escapeHtml(sceneLabel)}</span>` : "",
        meta.profile ? `<span class="pill">VRAM: ${escapeHtml(meta.profile)}</span>` : "",
        meta.atlas_scale != null ? `<span class="pill">Atlas: ${escapeHtml(meta.atlas_scale)}×</span>` : "",
        meta.tanks_count != null ? `<span class="pill">${escapeHtml(meta.tanks_count)} tanks</span>` : "",
        isA ? `<span class="pill pill-accent">Slot A</span>` : "",
        isB ? `<span class="pill pill-blue">Slot B</span>` : "",
      ].filter(Boolean).join("");
      return `<article class="catalog-card replay-capture-card ${isA ? "is-ab-a" : ""} ${isB ? "is-ab-b" : ""}">
        <div class="replay-capture-preview">
          <img src="${escapeHtml(captureImageUrl(cap))}" alt="${escapeHtml(label)}" loading="lazy" decoding="async" />
        </div>
        <div class="catalog-card-name">${escapeHtml(label)}</div>
        <div class="catalog-card-dir">${escapeHtml(ts)}</div>
        <div class="catalog-stats">${pills}</div>
        <div class="replay-capture-actions">
          <button type="button" class="btn btn-secondary btn-xs" data-capture-set-a="${idx}">${isA ? "A ✓" : "Set A"}</button>
          <button type="button" class="btn btn-secondary btn-xs" data-capture-set-b="${idx}">${isB ? "B ✓" : "Set B"}</button>
          <button type="button" class="btn btn-danger-ghost btn-xs" data-capture-delete="${idx}">Delete</button>
        </div>
      </article>`;
    }).join("");
  }

  function renderReplayLab(forcePopulate = false) {
    const lab = state.replayLab;
    const scenes = lab?.scenes || [];
    const replays = lab?.client_replays || [];

    if ($("tabCountReplays")) $("tabCountReplays").textContent = String(scenes.length);
    renderReplayCamStatus();

    const picker = $("replayClientPicker");
    const openPickerBtn = $("btnOpenClientReplay");
    if (picker && openPickerBtn) {
      if (replays.length === 0) {
        picker.innerHTML = `<option value="">No client replays found</option>`;
        picker.disabled = true;
        openPickerBtn.disabled = true;
      } else {
        const prevVal = picker.value;
        picker.innerHTML = replays.map((r) => {
          const desc = [r.filename, r.map_display_name, r.vehicle].filter(Boolean).join(" · ");
          return `<option value="${escapeHtml(r.path)}">${escapeHtml(desc)}</option>`;
        }).join("");
        if (prevVal && replays.some((r) => r.path === prevVal)) picker.value = prevVal;
        picker.disabled = false;
        openPickerBtn.disabled = false;
      }
    }

    const strip = $("replayScenesStrip");
    if (strip) {
      strip.innerHTML = scenes.map((s) => {
        const active = s.id === state.activeSceneId;
        const meta = [formatReplayTime(s.time_sec), s.map_display_name].filter(Boolean).join(" · ");
        return `<button type="button" class="map-chip ${active ? "active" : ""}" role="tab" aria-selected="${active}" data-select-scene="${escapeHtml(s.id)}">
          <span>${escapeHtml(s.name || s.id)}</span>
          ${meta ? `<span class="map-chip-meta">${escapeHtml(meta)}</span>` : ""}
        </button>`;
      }).join("");
    }

    const activeScene = state.activeSceneId
      ? scenes.find((s) => s.id === state.activeSceneId) || null
      : state.replayNewSceneDraft;

    if ($("replayScenesEmpty")) $("replayScenesEmpty").hidden = Boolean(activeScene) || scenes.length > 0;
    if ($("replaySceneWorkspace")) $("replaySceneWorkspace").hidden = !activeScene;

    const sceneKey = state.activeSceneId
      ? `scene:${state.activeSceneId}`
      : (state.replayNewSceneDraft ? "draft" : "");
    if (activeScene) {
      if (forcePopulate || sceneKey !== state.lastPopulatedSceneKey) {
        populateSceneInspector(activeScene);
        state.lastPopulatedSceneKey = sceneKey;
      }
    } else {
      state.lastPopulatedSceneKey = "";
    }

    renderReplayCaptures();
  }
