  // Frame Inspector tab: takes and lists F10 frame captures.
  const INSPECTOR_ACTIVE_STATES = new Set(["starting", "ready", "running"]);
  const INSPECTOR_LABELS = { off: "Idle", starting: "Starting", ready: "Ready", finished: "Complete", error: "Error" };
  const inspector = {
    data: { replays: [], captures: [] },
    replay: "", busy: "", message: "", timer: null,
  };

  const inspectorOpen = () => $("panel-inspector").classList.contains("active");

  async function loadInspector() {
    clearTimeout(inspector.timer);
    try {
      inspector.data = await apiFetch("/api/inspector");
      renderInspector();
    } catch (err) {
      $("inspMessage").textContent = `Frame Inspector: ${err.message}`;
    }
    scheduleInspectorPoll();
  }

  function scheduleInspectorPoll() {
    clearTimeout(inspector.timer);
    if (!INSPECTOR_ACTIVE_STATES.has(inspector.data.capture?.state) || !inspectorOpen()) return;
    inspector.timer = setTimeout(() => {
      if (!document.hidden) loadInspector();
      else scheduleInspectorPoll();
    }, 1500);
  }

  function inspectorPrompt(path) {
    return `Use the Frame Inspector to study a saved World of Tanks frame.

Frame: ${path}
Read first: ${inspector.data.guide}

My question: `;
  }

  function renderInspFrames(items) {
    $("inspFrames").innerHTML = items.length ? items.map((item) => `<li>
      <img src="/api/inspector/picture?name=${encodeURIComponent(item.name)}" alt="" loading="lazy">
      <strong>${new Date(item.saved * 1000).toLocaleString()}</strong>
      <span class="muted">${escapeHtml([item.replay, item.mods === false ? "without mods" : "", formatBytes(item.bytes)].filter(Boolean).join(" · "))}</span>
      <div class="insp-frame-actions">
        <button type="button" class="btn btn-primary btn-sm" data-frame-copy="${escapeHtml(item.path)}">Copy for AI agent</button>
        <button type="button" class="btn btn-ghost btn-sm" data-frame-open="${escapeHtml(item.path)}">Show in folder</button>
      </div>
    </li>`).join("") : `<li class="muted">No saved frames yet.</li>`;
  }

  function fillInspSelect(id, items, selected, placeholder) {
    const select = $(id);
    select.innerHTML = `<option value="">${escapeHtml(placeholder)}</option>${items.map((item) =>
      `<option value="${escapeHtml(item.name)}">${escapeHtml(item.label || item.name)}</option>`).join("")}`;
    select.value = items.some((item) => item.name === selected) ? selected : "";
    return select.value;
  }

  function renderInspector() {
    const data = inspector.data;
    const busy = Boolean(inspector.busy);
    const replays = [...data.replays];
    if (inspector.replay && !replays.some((item) => item.name === inspector.replay)) {
      replays.push({ name: inspector.replay, label: `External: ${inspector.replay}` });
    }
    inspector.replay = fillInspSelect("inspReplay", replays, inspector.replay,
      replays.length ? "Choose a replay" : "No client replays found");
    $("btnOpenInspReplay").disabled = !inspector.replay || busy;
    $("btnOpenInspCapture").disabled = !inspector.replay || busy || !data.renderdoc;
    $("inspSetupHint").hidden = data.renderdoc !== false;

    const capture = data.capture?.state || "off";
    const badge = $("inspCaptureBadge");
    badge.textContent = INSPECTOR_LABELS[capture] || capture;
    badge.className = `pill-badge ${capture === "error" ? "pill-red" : ["ready", "finished"].includes(capture) ? "pill-green"
      : INSPECTOR_ACTIVE_STATES.has(capture) ? "pill-amber" : "pill-neutral"}`;
    $("inspCaptureMessage").textContent = data.capture?.message || "Choose a replay, or browse to a .wotreplay file.";

    renderInspFrames(data.captures);
    $("inspMessage").textContent = inspector.message;
  }

  async function runInspectorTool(action, fields = {}) {
    if (inspector.busy) return;
    inspector.busy = action;
    inspector.message = "";
    renderInspector();
    try {
      inspector.data = await apiFetch("/api/inspector", { method: "POST", body: { action, ...fields } });
    } catch (err) {
      inspector.message = err.message;
    } finally {
      inspector.busy = "";
      renderInspector();
      scheduleInspectorPoll();
    }
  }

  async function browseInspectorReplay() {
    try {
      const gameDir = (state.config?.game_dir || "").trim();
      const result = await apiFetch("/api/replay-lab/browse-replay", {
        method: "POST", body: { initial_dir: gameDir ? `${gameDir}\\replays` : "" },
      });
      if (!result.cancelled && result.path) {
        inspector.replay = result.path;
        renderInspector();
      }
    } catch (err) {
      $("inspCaptureMessage").textContent = err.message;
    }
  }

  function bindInspectorEvents() {
    $("btnRefreshInspector").addEventListener("click", loadInspector);
    $("btnBrowseInspReplay").addEventListener("click", browseInspectorReplay);
    $("btnOpenInspReplay").addEventListener("click", () => runInspectorTool("launch", { replay: inspector.replay }));
    $("btnOpenInspCapture").addEventListener("click", () =>
      runInspectorTool("launch_capture", { replay: inspector.replay, mods: !$("inspWithoutMods").checked }));
    $("btnInspSetup").addEventListener("click", openSetupAssistant);
    $("inspReplay").addEventListener("change", (ev) => {
      inspector.replay = ev.target.value;
      renderInspector();
    });
    $("inspFrames").addEventListener("click", async (ev) => {
      const copy = ev.target.closest("[data-frame-copy]");
      const open = ev.target.closest("[data-frame-open]");
      if (open) await openFolderPath(open.dataset.frameOpen);
      if (!copy) return;
      try {
        await navigator.clipboard.writeText(inspectorPrompt(copy.dataset.frameCopy));
        toast("Copied. Paste it into your agent's chat and add your question.");
      } catch (err) {
        toast(`Could not copy: ${err.message}`, "err");
      }
    });
  }
