  // Frame Inspector tab: takes, lists and compares F10 frame captures.
  const INSPECTOR_ACTIVE_STATES = new Set(["starting", "ready", "running"]);
  const INSPECTOR_LABELS = { off: "Idle", starting: "Starting", ready: "Ready", finished: "Complete", error: "Error" };
  const inspector = {
    data: { replays: [], traces: [] },
    replay: "", traceA: "", traceB: "", busy: "", comparison: "", message: "", timer: null,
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

  function renderInspCaptures(items) {
    $("inspArtifacts").innerHTML = items.length ? items.map((item) => `<li>
      <span>${escapeHtml(item.name)}${item.selected ? ' <span class="pill">Selected</span>' : ""}</span>
      <code>${escapeHtml(item.path)}</code>
      <div class="insp-artifact-actions">
        <button type="button" class="btn btn-ghost btn-sm" data-artifact-copy="${escapeHtml(item.path)}">Copy path</button>
        <button type="button" class="btn btn-ghost btn-sm" data-artifact-open="${escapeHtml(item.path)}">Open folder</button>
      </div>
    </li>`).join("") : `<li class="muted">No F10 captures found.</li>`;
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
    $("btnOpenInspReplay").disabled = $("btnOpenInspTrace").disabled = !inspector.replay || busy;

    inspector.traceA = fillInspSelect("inspTraceA", data.traces, inspector.traceA, "Select capture A");
    inspector.traceB = fillInspSelect("inspTraceB", data.traces, inspector.traceB, "Select capture B");
    $("btnCompareInspTraces").disabled = busy || !inspector.traceA || !inspector.traceB || inspector.traceA === inspector.traceB;

    const capture = data.capture?.state || "off";
    const badge = $("inspCaptureBadge");
    badge.textContent = INSPECTOR_LABELS[capture] || capture;
    badge.className = `pill-badge ${capture === "error" ? "pill-red" : ["ready", "finished"].includes(capture) ? "pill-green"
      : INSPECTOR_ACTIVE_STATES.has(capture) ? "pill-amber" : "pill-neutral"}`;
    $("inspCaptureMessage").textContent = data.capture?.message || "Choose a client replay or browse to a .wotreplay file.";

    renderInspCaptures(data.traces);
    const result = $("inspComparison");
    result.textContent = inspector.comparison;
    result.hidden = !inspector.comparison;
    $("inspMessage").textContent = inspector.message;
  }

  async function runInspectorTool(action, fields = {}) {
    if (inspector.busy) return;
    inspector.busy = action;
    inspector.comparison = inspector.message = "";
    renderInspector();
    try {
      const response = await apiFetch("/api/inspector", { method: "POST", body: { action, ...fields } });
      if (action === "compare_traces") inspector.comparison = response.comparison;
      else inspector.data = response;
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
    $("btnOpenInspTrace").addEventListener("click", () => runInspectorTool("launch_trace", { replay: inspector.replay }));
    $("btnCompareInspTraces").addEventListener("click", () =>
      runInspectorTool("compare_traces", { a: inspector.traceA, b: inspector.traceB }));
    for (const [id, field] of [["inspReplay", "replay"], ["inspTraceA", "traceA"], ["inspTraceB", "traceB"]]) {
      $(id).addEventListener("change", (ev) => {
        inspector[field] = ev.target.value;
        renderInspector();
      });
    }
    $("inspArtifacts").addEventListener("click", async (ev) => {
      const copy = ev.target.closest("[data-artifact-copy]");
      const open = ev.target.closest("[data-artifact-open]");
      if (open) await openFolderPath(open.dataset.artifactOpen);
      if (!copy) return;
      try {
        await navigator.clipboard.writeText(copy.dataset.artifactCopy);
        toast("Path copied.");
      } catch (err) {
        toast(`Could not copy the path: ${err.message}`, "err");
      }
    });
  }
