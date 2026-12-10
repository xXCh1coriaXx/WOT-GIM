  // Performance tab: opens the WoT Perf app, and takes and compares F10 shader captures.
  const PERF_TOOL_ACTIVE_STATES = new Set(["starting", "ready", "running"]);
  const PERF_TOOL_LABELS = { off: "Idle", starting: "Starting", ready: "Ready", finished: "Complete", error: "Error" };
  const perfTools = {
    data: { replays: [], traces: [] },
    replay: "", traceA: "", traceB: "", busy: "", comparison: "", message: "", timer: null,
  };

  const perfTabOpen = () => $("panel-performance").classList.contains("active");

  async function loadPerformance() {
    clearTimeout(perfTools.timer);
    try {
      perfTools.data = await apiFetch("/api/performance/tools");
      renderPerformance();
    } catch (err) {
      $("perfToolsMessage").textContent = `Performance: ${err.message}`;
    }
    schedulePerformancePoll();
  }

  function schedulePerformancePoll() {
    clearTimeout(perfTools.timer);
    if (!PERF_TOOL_ACTIVE_STATES.has(perfTools.data.capture?.state) || !perfTabOpen()) return;
    perfTools.timer = setTimeout(() => {
      if (!document.hidden) loadPerformance();
      else schedulePerformancePoll();
    }, 1500);
  }

  function renderPerfCaptures(items) {
    $("perfTraceArtifacts").innerHTML = items.length ? items.map((item) => `<li>
      <span>${escapeHtml(item.name)}${item.selected ? ' <span class="pill">Selected</span>' : ""}</span>
      <code>${escapeHtml(item.path)}</code>
      <div class="perf-artifact-actions">
        <button type="button" class="btn btn-ghost btn-sm" data-artifact-copy="${escapeHtml(item.path)}">Copy path</button>
        <button type="button" class="btn btn-ghost btn-sm" data-artifact-open="${escapeHtml(item.path)}">Open folder</button>
      </div>
    </li>`).join("") : `<li class="muted">No F10 captures found.</li>`;
  }

  function fillPerfSelect(id, items, selected, placeholder) {
    const select = $(id);
    select.innerHTML = `<option value="">${escapeHtml(placeholder)}</option>${items.map((item) =>
      `<option value="${escapeHtml(item.name)}">${escapeHtml(item.label || item.name)}</option>`).join("")}`;
    select.value = items.some((item) => item.name === selected) ? selected : "";
    return select.value;
  }

  function renderPerformance() {
    const data = perfTools.data;
    const busy = Boolean(perfTools.busy);
    const installed = data.wot_perf_installed === true;
    $("btnOpenWotPerf").disabled = busy || !installed;
    $("wotPerfBadge").hidden = installed;
    if (!installed) $("wotPerfMessage").textContent = "Run the G.I.M. installer again and choose to install WoT Perf.";

    const replays = [...data.replays];
    if (perfTools.replay && !replays.some((item) => item.name === perfTools.replay)) {
      replays.push({ name: perfTools.replay, label: `External: ${perfTools.replay}` });
    }
    perfTools.replay = fillPerfSelect("perfToolReplay", replays, perfTools.replay,
      replays.length ? "Choose a replay" : "No client replays found");
    $("btnOpenPerfReplay").disabled = $("btnOpenPerfTrace").disabled = !perfTools.replay || busy;

    perfTools.traceA = fillPerfSelect("perfTraceA", data.traces, perfTools.traceA, "Select capture A");
    perfTools.traceB = fillPerfSelect("perfTraceB", data.traces, perfTools.traceB, "Select capture B");
    $("btnComparePerfTraces").disabled = busy || !perfTools.traceA || !perfTools.traceB || perfTools.traceA === perfTools.traceB;

    const capture = data.capture?.state || "off";
    const badge = $("perfCaptureBadge");
    badge.textContent = PERF_TOOL_LABELS[capture] || capture;
    badge.className = `pill-badge ${capture === "error" ? "pill-red" : ["ready", "finished"].includes(capture) ? "pill-green"
      : PERF_TOOL_ACTIVE_STATES.has(capture) ? "pill-amber" : "pill-neutral"}`;
    $("perfCaptureMessage").textContent = data.capture?.message || "Choose a client replay or browse to a .wotreplay file.";

    renderPerfCaptures(data.traces);
    const result = $("perfToolsComparison");
    result.textContent = perfTools.comparison;
    result.hidden = !perfTools.comparison;
    $("perfToolsMessage").textContent = perfTools.message;
  }

  async function runPerformanceTool(action, fields = {}) {
    if (perfTools.busy) return;
    perfTools.busy = action;
    perfTools.comparison = perfTools.message = "";
    renderPerformance();
    try {
      const response = await apiFetch("/api/performance/tools", { method: "POST", body: { action, ...fields } });
      if (action === "compare_traces") perfTools.comparison = response.comparison;
      else perfTools.data = response;
      if (action === "open_wot_perf") $("wotPerfMessage").textContent = "Windows asks for administrator access, then the window opens.";
    } catch (err) {
      if (action === "open_wot_perf") toast(err.message, "err");
      else perfTools.message = err.message;
    } finally {
      perfTools.busy = "";
      renderPerformance();
      schedulePerformancePoll();
    }
  }

  async function browsePerformanceReplay() {
    try {
      const gameDir = (state.config?.game_dir || "").trim();
      const result = await apiFetch("/api/replay-lab/browse-replay", {
        method: "POST", body: { initial_dir: gameDir ? `${gameDir}\\replays` : "" },
      });
      if (!result.cancelled && result.path) {
        perfTools.replay = result.path;
        renderPerformance();
      }
    } catch (err) {
      $("perfCaptureMessage").textContent = err.message;
    }
  }

  function bindPerformanceEvents() {
    $("btnOpenWotPerf").addEventListener("click", () => runPerformanceTool("open_wot_perf"));
    $("btnRefreshPerfTools").addEventListener("click", loadPerformance);
    $("btnBrowsePerfReplay").addEventListener("click", browsePerformanceReplay);
    $("btnOpenPerfReplay").addEventListener("click", () => runPerformanceTool("launch", { replay: perfTools.replay }));
    $("btnOpenPerfTrace").addEventListener("click", () => runPerformanceTool("launch_trace", { replay: perfTools.replay }));
    $("btnComparePerfTraces").addEventListener("click", () =>
      runPerformanceTool("compare_traces", { a: perfTools.traceA, b: perfTools.traceB }));
    for (const [id, field] of [["perfToolReplay", "replay"], ["perfTraceA", "traceA"], ["perfTraceB", "traceB"]]) {
      $(id).addEventListener("change", (ev) => {
        perfTools[field] = ev.target.value;
        renderPerformance();
      });
    }
    $("perfTraceArtifacts").addEventListener("click", async (ev) => {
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
