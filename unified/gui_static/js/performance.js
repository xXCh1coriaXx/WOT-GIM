  // Performance tab: the battle recorder (perf/record_battle.py) and its reports.
  const PERF_STATES = {
    off: ["Off", "pill-neutral"],
    starting: ["Starting…", "pill-neutral"],
    ready: ["Ready", "pill-green"],
    recording: ["Recording", "pill-red"],
    saving: ["Writing the report…", "pill-amber"],
  };
  const PERF_GRAPH_TOP_MS = 100;
  const perf = { status: { state: "off" }, folder: "", recordings: [], selected: "", shown: "", timer: null };

  const perfTabOpen = () => $("panel-performance").classList.contains("active");

  async function loadPerformance() {
    clearTimeout(perf.timer);
    try {
      applyRecorderStatus(await apiFetch("/api/performance"));
      await loadRecordings();
    } catch (err) {
      toast(`Performance error: ${err.message}`, "err");
    }
    schedulePerfPoll();
  }

  // F11 changes the recorder outside this page, so ask for its state while the tab is open.
  function schedulePerfPoll() {
    clearTimeout(perf.timer);
    perf.timer = setTimeout(async () => {
      if (!perfTabOpen()) return;
      if (!document.hidden) {
        try {
          const before = perf.status.saved;
          applyRecorderStatus(await apiFetch("/api/performance"));
          if (perf.status.saved !== before) await loadRecordings(perf.status.saved);
        } catch {
          // The app may be restarting; the next try tells.
        }
      }
      schedulePerfPoll();
    }, 1000);
  }

  async function sendRecorder(action) {
    $("btnPerfHotkey").disabled = $("btnPerfRecord").disabled = true;
    try {
      applyRecorderStatus(await apiFetch("/api/performance/recorder", { method: "POST", body: { action } }));
    } catch (err) {
      renderRecorder();
      toast(err.message, "err");
    }
    schedulePerfPoll();
  }

  function applyRecorderStatus(status) {
    perf.status = status;
    renderRecorder();
  }

  function renderRecorder() {
    const s = perf.status;
    const key = s.hotkey_name || "F11";
    const recording = s.state === "recording";
    let [label, pill] = PERF_STATES[s.state] || PERF_STATES.off;
    if (recording) label += ` ${formatReplayTime(Date.now() / 1000 - s.started).slice(0, 5)}`;
    const badge = $("perfStateBadge");
    if (badge.textContent !== label) badge.textContent = label;
    badge.className = `pill-badge ${pill}`;

    const on = s.state !== "off";
    $("btnPerfHotkey").textContent = on ? `Turn off ${key}` : `Turn on ${key}`;
    $("btnPerfHotkey").disabled = !["off", "ready"].includes(s.state);
    $("btnPerfRecord").textContent = recording ? "Stop Recording" : "Start Now";
    $("btnPerfHotkey").className = `btn btn-sm ${on ? "btn-secondary" : "btn-primary"}`;
    $("btnPerfRecord").className = `btn btn-sm ${recording ? "btn-primary" : "btn-secondary"}`;
    $("btnPerfRecord").disabled = !["off", "ready", "recording"].includes(s.state);

    const message = s.message || (s.state === "ready"
      ? `Go play. Press ${key} in battle to start and ${key} again to stop.`
      : s.state === "off" ? `Turn on ${key}, then start and stop from inside the battle.` : "");
    const line = $("perfMessage");
    if (line.textContent !== message) line.textContent = message;
    line.classList.toggle("is-error", Boolean(s.error) || s.hotkey === false);
  }

  async function loadRecordings(savedPath = "") {
    const data = await apiFetch("/api/performance/recordings");
    perf.folder = data.folder;
    perf.recordings = data.recordings;
    const saved = data.recordings.find((r) => r.path === savedPath);
    if (saved) perf.selected = saved.name;
    if (!data.recordings.some((r) => r.name === perf.selected)) perf.selected = data.recordings[0]?.name || "";
    renderRecordings();
    await showRecording();
  }

  // battle_20261209_213000 -> local date and time
  function recordingTitle(name) {
    const m = /(\d{4})(\d\d)(\d\d)_(\d\d)(\d\d)(\d\d)$/.exec(name);
    if (!m) return name;
    return new Date(+m[1], m[2] - 1, +m[3], +m[4], +m[5], +m[6])
      .toLocaleString([], { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
  }

  function renderRecordings() {
    $("perfEmpty").hidden = perf.recordings.length > 0;
    $("perfRecordingsBar").hidden = perf.recordings.length === 0;
    $("perfRecordings").innerHTML = perf.recordings.map((r) => {
      const active = r.name === perf.selected;
      const meta = r.failed ? "no report" : `${formatReplayTime(r.seconds).slice(0, 5)} · ${Math.round(r.avg_fps)} FPS`;
      return `<button type="button" class="map-chip ${active ? "active" : ""}" aria-pressed="${active}" data-recording="${escapeHtml(r.name)}">
        <span>${escapeHtml(recordingTitle(r.name))}</span><span class="map-chip-meta">${escapeHtml(meta)}</span>
      </button>`;
    }).join("");
  }

  async function showRecording() {
    const item = perf.recordings.find((r) => r.name === perf.selected);
    const box = $("perfReport");
    box.hidden = !item;
    if (!item || perf.shown === item.name) return;
    const name = item.name;
    let html;
    let data = null;
    if (item.failed) {
      html = `<p class="muted">This recording has no report. It may still be saving, or it was too short.</p>`;
    } else {
      try {
        data = await apiFetch(`/api/performance/recording?${new URLSearchParams({ name })}`);
        html = perfReportHtml(data);
      } catch (err) {
        data = null;
        html = `<p class="muted">${escapeHtml(err.message)}</p>`;
      }
    }
    if (perf.selected !== name) return; // another one was picked meanwhile
    $("perfReportTitle").textContent = recordingTitle(name);
    $("perfReportBody").innerHTML = html;
    perf.shown = data ? name : "";
    if (data?.graph) bindPerfGraph(data.graph);
  }

  function perfTable(heads, rows) {
    return `<div class="conflict-table-wrap"><table class="conflict-table">
      <thead><tr>${heads.map((h) => `<th scope="col">${escapeHtml(h)}</th>`).join("")}</tr></thead>
      <tbody>${rows.map((r) => `<tr>${r.map((c) => `<td>${escapeHtml(c)}</td>`).join("")}</tr>`).join("")}</tbody>
    </table></div>`;
  }

  function perfReportHtml(d) {
    const f = d.frames;
    const ms = f.frametime_ms;
    const list = (items) => `<ul class="perf-list">${items.map((v) => `<li>${escapeHtml(v).replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")}</li>`).join("")}</ul>`;
    const tile = (label, value, unit) => `<div class="perf-tile"><span class="muted">${label}</span>
      <strong>${escapeHtml(value)}</strong><span class="muted">${unit}</span></div>`;
    const section = (title, body) => `<h3 class="perf-heading">${title}</h3>${body}`;
    const details = (title, body) => `<details class="perf-details"><summary>${title}</summary>${body}</details>`;
    const parts = [
      list(d.verdict),
      d.warnings.length ? `<div class="perf-warnings"><strong>Limits of this recording</strong>${list(d.warnings)}</div>` : "",
      `<div class="perf-tiles">
        ${tile("Average", f.avg_fps, "FPS")}
        ${tile("1% low", f.low_1pct_fps, "FPS")}
        ${tile("Typical frame", ms.p50, "ms")}
        ${tile("Worst frame", ms.max, "ms")}
        ${tile("Spikes", d.spikes.count, `${d.spikes.per_minute} a minute`)}
        ${tile("Uneven frames", `${f.uneven_frames_pct}%`, "microstutter")}
      </div>`,
      d.graph ? section("Frame time", perfGraphHtml(d.graph)) : "",
      section("What limited the frame rate", (d.limits || []).map((l) => `<div class="perf-bar-row">
        <span>${escapeHtml(l.text)}</span>
        <span class="perf-bar"><span style="width:${Number(l.pct)}%"></span></span>
        <span class="perf-bar-value">${escapeHtml(l.pct)}%</span></div>`).join("")),
      section("What caused the spikes", d.spikes.causes.length
        ? perfTable(["Likely cause", "Spikes", "Time lost"], d.spikes.causes.map((c) => [c.text, c.spikes, `${c.lost_ms} ms`]))
        : `<p class="muted">No spikes.</p>`),
    ];
    if (d.spikes.worst.length) {
      const names = new Map(d.spikes.causes.map((c) => [c.cause, c.text]));
      parts.push(details("Worst spikes", perfTable(["Time", "Took", "Usual", "Likely cause"],
        d.spikes.worst.slice(0, 20).map((x) => [formatReplayTime(x.t), `${x.ms} ms`, `${x.usual_ms} ms`, names.get(x.cause) || x.cause]))));
    }
    if (d.threads?.busiest?.length) {
      parts.push(details("Busiest game threads", perfTable(["Thread", "Average", "Busy moments", "Seconds flat out"],
        d.threads.busiest.map((t) => [`${t.tid}${t.first_thread ? " (started first)" : ""}`, `${t.avg_pct}%`, `${t.p95_pct}%`, `${t.saturated_seconds_pct}%`]))));
    }
    if (d.other_programs.length) {
      parts.push(details("Other programs", `<p class="muted">For CPU, 100% is one full core.</p>${perfTable(["Program", "CPU average", "CPU peak", "GPU average"],
        d.other_programs.map((p) => [p.name, `${p.avg_core_pct}%`, `${p.peak_core_pct}%`, `${p.avg_gpu_pct}%`]))}`));
    }
    return parts.join("");
  }

  const PERF_GRAPH = { w: 1000, h: 220, left: 34, bottom: 20, top: 8 };

  function perfGraphScale(g) {
    const { w, h, left, bottom, top } = PERF_GRAPH;
    const end = Math.max(g.t[g.t.length - 1], 1);
    const max = Math.min(PERF_GRAPH_TOP_MS, Math.max(20, ...g.slowest_ms));
    return {
      end, max,
      x: (t) => left + (t / end) * (w - left),
      y: (v) => top + (1 - Math.min(v, max) / max) * (h - top - bottom),
    };
  }

  function perfGraphHtml(g) {
    const { w, h, left } = PERF_GRAPH;
    const s = perfGraphScale(g);
    const point = (values, i) => `${s.x(g.t[i]).toFixed(1)} ${s.y(values[i]).toFixed(1)}`;
    const typical = g.t.map((_, i) => `${i ? "L" : "M"}${point(g.typical_ms, i)}`).join("");
    const stems = g.t.map((_, i) => `M${point(g.typical_ms, i)}L${point(g.slowest_ms, i)}`).join("");
    const step = s.max > 50 ? 25 : 10;
    const yTicks = [];
    for (let v = 0; v <= s.max; v += step) yTicks.push(v);
    const tStep = [1, 5, 10, 30, 60, 120, 300].find((n) => s.end / n <= 10) || 600;
    const tTicks = [];
    for (let t = tStep; t < s.end * 0.97; t += tStep) tTicks.push(t);
    const clipped = Math.max(...g.slowest_ms) > s.max;
    return `<div class="perf-legend">
        <span><i class="perf-key perf-key-slow"></i>Slowest frame</span>
        <span><i class="perf-key perf-key-typical"></i>Typical frame</span>
        <span class="muted">in each moment, in ms. Lower is better.${clipped ? ` Cut off at ${s.max} ms; point at a peak for its real value.` : ""}</span>
      </div>
      <div class="perf-graph" id="perfGraph">
        <svg viewBox="0 0 ${w} ${h}" preserveAspectRatio="none" role="img" aria-label="Frame time over the recording">
          ${yTicks.map((v) => `<line class="perf-grid" x1="${left}" x2="${w}" y1="${s.y(v)}" y2="${s.y(v)}" />`).join("")}
          <path class="perf-slow" d="${stems}" />
          <path class="perf-typical" d="${typical}" />
        </svg>
        ${yTicks.map((v) => `<span class="perf-tick perf-tick-y" style="top:${(s.y(v) / h) * 100}%">${v}</span>`).join("")}
        ${tTicks.map((t) => `<span class="perf-tick perf-tick-x" style="left:${(s.x(t) / w) * 100}%">${formatReplayTime(t).slice(0, 5)}</span>`).join("")}
        <div class="perf-cursor" hidden></div>
        <div class="perf-tip" hidden></div>
      </div>`;
  }

  function bindPerfGraph(g) {
    const graph = $("perfGraph");
    const cursor = graph.querySelector(".perf-cursor");
    const tip = graph.querySelector(".perf-tip");
    const s = perfGraphScale(g);
    graph.addEventListener("pointermove", (ev) => {
      const box = graph.getBoundingClientRect();
      const t = (((ev.clientX - box.left) / box.width) * PERF_GRAPH.w - PERF_GRAPH.left) / (PERF_GRAPH.w - PERF_GRAPH.left) * s.end;
      let i = g.t.findIndex((v) => v >= t);
      if (i < 0) i = g.t.length - 1;
      if (i > 0 && t - g.t[i - 1] < g.t[i] - t) i -= 1;
      const left = s.x(g.t[i]) / PERF_GRAPH.w;
      cursor.hidden = tip.hidden = false;
      cursor.style.left = `${left * 100}%`;
      tip.classList.toggle("is-left", left > 0.7);
      tip.style.left = `${left * 100}%`;
      tip.innerHTML = `<span class="muted">${formatReplayTime(g.t[i])}</span>
        <span><i class="perf-key perf-key-slow"></i><strong>${Number(g.slowest_ms[i])} ms</strong> slowest</span>
        <span><i class="perf-key perf-key-typical"></i><strong>${Number(g.typical_ms[i])} ms</strong> typical</span>`;
    });
    graph.addEventListener("pointerleave", () => { cursor.hidden = tip.hidden = true; });
  }

  function bindPerformanceEvents() {
    $("btnPerfHotkey").addEventListener("click", () => sendRecorder(perf.status.state === "off" ? "on" : "off"));
    $("btnPerfRecord").addEventListener("click", () => sendRecorder(perf.status.state === "recording" ? "stop" : "start"));
    $("perfRecordings").addEventListener("click", (ev) => {
      const chip = ev.target.closest("[data-recording]");
      if (!chip) return;
      perf.selected = chip.dataset.recording;
      renderRecordings();
      showRecording();
    });
    const selectedPath = () => perf.recordings.find((r) => r.name === perf.selected)?.path || perf.folder;
    $("btnPerfOpenFolder").addEventListener("click", () => openFolderPath(selectedPath()));
    $("btnPerfCopyPath").addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(selectedPath());
        toast("Folder path copied. Paste it to your agent.");
      } catch (err) {
        toast(`Could not copy the path: ${err.message}`, "err");
      }
    });
  }
