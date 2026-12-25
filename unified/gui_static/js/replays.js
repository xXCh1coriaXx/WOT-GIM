import { $, debounce, escapeHtml, formatBytes, state, toast } from "./state.js";
import { apiFetch } from "./api.js";
import { triggerAction } from "./core.js";
import {
  filterReplays, formatThousands, groupByDay, modeNote, replayDate, replayModeView, replayRowLabel, replayTank,
  replayTankOptions, resultInfo, shortVersion, sortReplays, timeText, usableReplayFilters, versionNote,
} from "./replay_list.js";
import { gameArtUrl } from "./dashboard.js";
import { updateApplyArea } from "./draft.js";
import { confirmDialog, pollGameRunning } from "./shell.js";

  const REPLAY_PAGE = 60;
  let replayLoad = 0;
  let replayComplete = false;
  let replayRequest = null;
  let replayFullRequest = null;

  function studioHintText(studio, enabled) {
    if (!studio) return "Checking Camera Studio…";
    if (studio.error) return "Camera Studio needs attention before it can be applied.";
    if (!enabled) return studio.installed ? "Camera Studio is set to turn off when you apply." : "Turn on Camera Studio and apply to use it in replays.";
    if (studio.synced) return "In a replay, press F4 to open Camera Studio.";
    return "Apply to game to use Camera Studio, then press F4 in a replay.";
  }

  export function renderReplayCamStatus() {
    const studio = state.status?.replay_studio || state.replayLab?.studio;
    const enabled = (state.draft?.replay_cam_enabled ?? studio?.enabled ?? state.replayLab?.enabled) !== false;
    if ($("chkReplayCamEnabled")) $("chkReplayCamEnabled").checked = enabled;

    const hint = $("studioHint");
    if (hint) hint.textContent = studioHintText(studio, enabled);
    const badge = $("replayCamStatusBadge");
    if (!badge) return;
    badge.title = "";
    let text = "Turned off";
    let cls = "pill-neutral";
    if (!studio && !state.replayLab) {
      [text, cls] = ["Checking…", "pill-neutral"];
    } else if (studio?.error) {
      [text, cls] = ["Can't apply", "pill-red"];
      badge.title = studio.error;
    } else if (enabled && studio?.synced) {
      [text, cls] = ["In game", "pill-green"];
    } else if (enabled) {
      [text, cls] = ["Ready to apply", "pill-amber"];
    } else if (studio?.installed) {
      [text, cls] = ["Ready to apply", "pill-amber"];
      badge.title = "It is removed from the game when you apply.";
    }
    badge.textContent = text;
    badge.className = `pill-badge ${cls}`;
  }

  function replayFiltersFromPage() {
    const f = state.replayFilters;
    return { query: $("replaySearchInput").value, tank: f.tank, wins: f.wins, ace: f.ace,
      mine: f.mine ? new Set((state.draft?.tanks || state.config?.tanks || []).map((t) => t.vehicle_dir)) : null };
  }

  let dismissedCaptureMsg = "";

  function setReplayStatus(text) {
    const el = $("replayStatus");
    if (!text) {
      el.innerHTML = "";
      delete el.dataset.rawMessage;
      el.title = "";
      el.hidden = true;
      return;
    }
    const rdcListMatch = /^Saved\s+(.+?\.rdc)(?:\.\s+Your files were restored\.|\.)?$/i.exec(text.trim());
    const rdcMatches = rdcListMatch
      ? rdcListMatch[1].split(/,\s*/).map((s) => s.trim()).filter((s) => /\.rdc$/i.test(s))
      : [];
    if (rdcMatches.length >= 2) {
      const restored = /restored/i.test(text) ? " Your files were restored." : "";
      const summary = `Saved ${rdcMatches.length} frames.${restored}`;
      el.title = rdcMatches.join("\n");
      el.dataset.rawMessage = text;
      el.innerHTML = `<span class="replay-status-copy">${escapeHtml(summary)}</span>`
        + `<span class="replay-status-actions">`
        + `<button type="button" class="btn btn-secondary btn-xs" data-go="inspector">Frame Inspector</button>`
        + `<button type="button" class="btn btn-ghost btn-xs" data-dismiss-replay-status aria-label="Dismiss message">Dismiss</button>`
        + `</span>`;
    } else {
      const shortened = text.replace(/[A-Za-z]:\\(?:[^\\]+\\)+([^\\]+?)(?=\s+in\s+the\s+|\s*$|[.,;])/g, "$1");
      if (shortened !== text) {
        el.dataset.rawMessage = text;
        el.title = text;
        el.textContent = shortened;
      } else {
        el.title = "";
        delete el.dataset.rawMessage;
        el.textContent = text;
      }
    }
    el.hidden = false;
  }

  function replayRowHtml(r, gameVersion) {
    const info = replayTank(r, state.vehicleFacts);
    const date = replayDate(r);
    const result = resultInfo(r);
    const mode = modeNote(r);
    const version = versionNote(r, gameVersion);
    const starting = state.replayOpening === r.path;
    const sub = starting ? "Starting World of Tanks…" : [r.map_display_name || r.map_name || "", timeText(date), mode].filter(Boolean).join(" · ");
    const stats = result ? [result.damage != null ? `${formatThousands(result.damage)} damage` : "",
      result.kills != null ? `${result.kills} ${result.kills === 1 ? "kill" : "kills"}` : "", result.mastery].filter(Boolean).join(" · ") : "";
    const mapBg = r.map_name
      ? `<img class="replay-map-bg" alt="" loading="lazy" decoding="async" src="/api/map-icon?map=${encodeURIComponent(r.map_name)}">`
      : "";
    return `<button type="button" class="replay-row${starting ? " is-starting" : ""}" data-open-replay="${escapeHtml(r.path)}"
        aria-label="${escapeHtml(replayRowLabel(r, state.vehicleFacts))}${starting ? ", starting" : ""}"
        title="${escapeHtml([r.filename, r.size ? formatBytes(r.size) : ""].filter(Boolean).join(" · "))}">
      ${mapBg}
      <span class="replay-art">${r.vehicle_dir ? `<img class="tank-art" alt="" loading="lazy" decoding="async" src="/api/vehicle-icon?vehicle=${encodeURIComponent(r.vehicle_dir)}">` : ""}</span>
      <span class="replay-main">
        <span class="replay-tank">
          ${info.cls ? `<img class="tank-class-icon" alt="" src="${escapeHtml(gameArtUrl("class", info.cls))}">` : ""}
          <b class="tank-tier">${escapeHtml(info.roman)}</b>
          <span class="replay-tank-name">${escapeHtml(info.name)}</span>
        </span>
        <span class="replay-sub">${escapeHtml(sub)}${version && !starting ? ` · <span class="replay-warn" title="${escapeHtml(version)}">Recorded in ${escapeHtml(shortVersion(r.replay_version))}</span>` : ""}</span>
      </span>
      ${result ? `<span class="replay-result"><span class="result-${result.outcome}">${result.outcomeText}</span><span class="replay-sub">${escapeHtml(stats)}</span></span>` : ""}
    </button>`;
  }

  let selectedReplay = "";
  function selectReplay(replay, version) {
    const panel = $("battleDetails");
    if (!panel) return;
    selectedReplay = replay?.path || "";
    panel.hidden = !replay;
    if (!replay) return;
    for (const row of $("replayClientList").querySelectorAll("[data-open-replay]")) {
      row.setAttribute("aria-pressed", String(row.dataset.openReplay === selectedReplay));
    }
    const result = resultInfo(replay);
    const warning = versionNote(replay, version);
    const recorded = shortVersion(replay.replay_version);
    const date = replayDate(replay);
    const stats = [result?.outcomeText, result?.damage != null ? formatThousands(result.damage) + " damage" : "",
      result?.kills != null ? result.kills + " kills" : "", result?.mastery].filter(Boolean).join(" · ");
    const map = replay.map_display_name || replay.map_name;
    const tankName = replayTank(replay, state.vehicleFacts).name;
    const metaRows = [
      ["Tank", tankName],
      ["Date", date ? date.toLocaleString() : ""],
      ["Mode", modeNote(replay)],
      ["Size", replay.size ? formatBytes(replay.size) : ""],
    ].filter(([, value]) => Boolean(value));
    panel.innerHTML = `
      ${replay.map_name ? `<div class="battle-map-frame is-empty"><img class="battle-map" alt="" src="/api/map-icon?map=${encodeURIComponent(replay.map_name)}&size=screen"></div>` : ""}
      <div class="garage-kicker">Battle details</div>
      <h3>${escapeHtml(map || replay.filename)}</h3>
      <dl class="battle-meta">${metaRows.map(([label, value]) => `<div><dt>${escapeHtml(label)}</dt><dd>${escapeHtml(value)}</dd></div>`).join("")}</dl>
      ${stats ? `<p>${escapeHtml(stats)}</p>` : ""}
      <p class="${warning ? "replay-warn" : "muted"}">${escapeHtml(warning || (recorded && shortVersion(version) ? "Matching version · " + recorded : "Version unknown"))}</p>
      <button class="btn btn-go" data-play-selected ${state.replayOpening ? "disabled" : ""}>▶ Play replay</button>
      <p class="muted">Press F4 in a replay to open Camera Studio once installed.</p>`;
    const mapImg = panel.querySelector(".battle-map");
    if (mapImg) {
      const frame = mapImg.closest(".battle-map-frame");
      const syncMapFrame = () => {
        const ok = mapImg.complete && mapImg.naturalWidth > 0 && !mapImg.hidden;
        frame?.classList.toggle("is-empty", !ok);
      };
      mapImg.addEventListener("load", syncMapFrame);
      mapImg.addEventListener("error", () => {
        mapImg.hidden = true;
        frame?.classList.add("is-empty");
      });
      syncMapFrame();
    }
  }

  export function renderReplayList() {
    const lab = state.replayLab;
    const replays = lab?.client_replays || [];
    const listEl = $("replayClientList");
    const f = state.replayFilters;
    if (!listEl) return;
    $("replayFolderPath").textContent = lab?.replays_dir ? `Folder: ${lab.replays_dir}` : "";

    // Controls: only the filters that can give a result are offered.
    const usable = replayComplete ? usableReplayFilters(replays, new Set((state.config?.tanks || []).map((t) => t.vehicle_dir)))
      : { wins: true, ace: true, mine: true, results: true };
    for (const [key, id] of [["wins", "replayFilterWins"], ["ace", "replayFilterAce"], ["mine", "replayFilterMine"]]) {
      if (!usable[key]) f[key] = false;
      $(id).hidden = !usable[key];
      $(id).setAttribute("aria-pressed", String(f[key]));
      $(id).classList.toggle("active", f[key]);
    }
    const options = replayTankOptions(replays, state.vehicleFacts);
    const select = $("replayTankFilter");
    const signature = JSON.stringify([replayComplete, options]);
    if (select._signature !== signature) {
      select._signature = signature;
      select.innerHTML = `<option value="">All tanks</option>${options.map((o) =>
        `<option value="${escapeHtml(o.dir)}">${escapeHtml(o.name)}${replayComplete ? ` (${o.count})` : ""}</option>`).join("")}`;
    }
    if (replayComplete && f.tank && !options.some((o) => o.dir === f.tank)) f.tank = "";
    select.value = f.tank;
    select.hidden = replayComplete && options.length < 2;
    for (const option of $("replaySort").options) option.hidden = option.value !== "newest" && !usable.results;
    if (!usable.results) f.sort = "newest";
    $("replaySort").value = f.sort;

    const filters = replayFiltersFromPage();
    const filtered = sortReplays(filterReplays(replays, filters, state.vehicleFacts), f.sort);
    const anyFilter = Boolean(f.tank || f.wins || f.ace || f.mine || filters.query.trim());
    $("btnClearReplayFilters").hidden = !anyFilter;
    $("replayResultsHint").hidden = !replays.length || replays.every((r) => resultInfo(r));

    const reading = state.replayLoading ? " · loading…" : replayComplete ? "" : " · recently modified first";
    $("replayListCount").textContent = !replays.length ? (state.replayLoading ? "Reading your replays…" : "")
      : (anyFilter ? `${filtered.length} of ${replays.length} replays` : `${replayComplete ? replays.length : (lab?.total ?? replays.length)} replays`) + reading;

    const emptyEl = $("replayClientEmpty");
    const shown = filtered.slice(0, state.replayShown);
    emptyEl.hidden = true;
    const moreBtn = $("btnMoreReplays");
    const wasMoreFocused = document.activeElement === moreBtn;
    const remaining = replayComplete ? filtered.length - shown.length : Math.max(0, (lab?.total ?? replays.length) - shown.length);
    moreBtn.hidden = remaining === 0;
    moreBtn.disabled = state.replayLoading;
    moreBtn.textContent = `Show more (${remaining})`;

    const focusedPath = document.activeElement?.dataset?.openReplay;
    const scrollY = window.scrollY;
    const gameVersion = lab?.client_version;
    if (!shown.length) selectReplay(null);
    if (!replays.length) {
      listEl.innerHTML = "";
      if (!state.replayLoading) {
        emptyEl.hidden = false;
        $("replayEmptyText").textContent = lab?.replays_dir
          ? "No replays yet. Turn on battle recording in the game's Settings, play a battle, and it shows up here. You can also use Open another replay…."
          : "The game has no replays folder yet. Turn on battle recording in the game's Settings and play a battle, or use Open another replay….";
      }
      return;
    }
    if (!filtered.length) {
      listEl.innerHTML = `<p class="muted replay-none">No replays match. <button type="button" class="btn btn-ghost btn-sm" data-clear-replay-filters>Clear filters</button></p>`;
      return;
    }
    const groups = f.sort === "newest" ? groupByDay(shown, new Date()) : [{ key: "all", label: "", items: shown }];
    listEl.innerHTML = groups.map((g) => `<section class="day-group"${g.label ? ` aria-label="${escapeHtml(g.label)}"` : ""}>
      ${g.label ? `<h3 class="day-heading">${escapeHtml(g.label)}</h3>` : ""}
      <div class="replay-rows">${g.items.map((r) => replayRowHtml(r, gameVersion)).join("")}</div>
    </section>`).join("");
    selectReplay(shown.find(r => r.path === selectedReplay) || shown[0], gameVersion);
    // A second load or a new filter redraws the rows: keep the focused one and the scroll position.
    if (focusedPath) {
      [...listEl.querySelectorAll("[data-open-replay]")].find((el) => el.dataset.openReplay === focusedPath)?.focus({ preventScroll: true });
    } else if (wasMoreFocused && moreBtn.hidden) {
      const rows = listEl.querySelectorAll("[data-open-replay]");
      rows[rows.length - 1]?.focus?.({ preventScroll: true });
    }
    const docHeight = document.documentElement?.scrollHeight;
    if (typeof docHeight === "number") {
      const maxScroll = Math.max(0, docHeight - (window.innerHeight || 0));
      const targetY = Math.min(scrollY, maxScroll);
      if (Math.abs(window.scrollY - targetY) > 1) {
        window.scrollTo({ top: targetY });
      }
    }
  }

  // F10 capture and FSR are test modes for the next replay opened here; neither is saved.
  const F10_ACTIVE = new Set(["starting", "ready"]);
  let f10Timer = null;
  let replayOpeningTimer = null;

  export function resetReplayTools() {
    pauseF10Polling();
    clearTimeout(replayOpeningTimer);
    replayOpeningTimer = null;
    state.replayF10 = state.replayFsr = state.captureRequested = false;
    state.replayMods = true;
    state.f10Info = null;
    if (state.replayLab) delete state.replayLab.fsr_replay;
    setReplayStatus("");
    renderReplayModes();
  }

  export function renderReplayModes() {
    if (!state.developerMode) {
      state.replayF10 = state.replayFsr = false;
      $("chkF10Capture").checked = $("chkFsrReplay").checked = false;
      $("btnInstallRenderdoc").hidden = true;
      $("replayModeNote").textContent = "";
      return;
    }
    const view = replayModeView({
      fsr: state.engineering ? state.replayLab?.fsr_replay : null, renderdoc: state.f10Info?.renderdoc, f10: Boolean(state.replayF10),
      fsrOn: Boolean(state.replayFsr), mods: state.replayMods !== false,
      jobRunning: Boolean(state.jobRunning), gameRunning: state.gameRunning === true,
    });
    state.replayF10 = view.f10On;
    state.replayFsr = view.fsrOn;
    // A request without RenderDoc offers setup, but never arms capture.
    const setup = state.captureRequested && state.f10Info?.renderdoc === false;
    $("btnInstallRenderdoc").hidden = !setup;
    $("chkF10Capture").disabled = state.f10Info?.renderdoc == null;
    $("chkF10Capture").checked = view.f10On;
    $("fsrModeRow").hidden = view.fsrHidden;
    $("chkFsrReplay").disabled = view.fsrDisabled;
    $("chkFsrReplay").checked = view.fsrOn;
    $("replayModsRow").hidden = view.modsHidden;
    $("chkReplayMods").checked = view.mods;
    $("replayModeNote").textContent = view.f10Disabled && !setup ? "" : view.note;
  }

  // RenderDoc's presence and the state of a running capture come from the Frame Inspector API.
  export function pauseF10Polling() {
    clearTimeout(f10Timer);
    f10Timer = null;
    clearTimeout(replayOpeningTimer);
    replayOpeningTimer = null;
  }

  export function resumeF10Polling() {
    if (state.page === "replays" && !document.hidden && F10_ACTIVE.has(state.f10Info?.capture?.state)) {
      loadF10Info();
    }
  }

  async function loadF10Info() {
    pauseF10Polling();
    if (!state.developerMode || state.page !== "replays" || document.hidden) return;
    try {
      const info = await apiFetch("/api/inspector");
      if (!state.developerMode) return;
      state.f10Info = info;
    } catch (err) {
      setReplayStatus(`Couldn't check frame saving: ${err.message}`);
      return;
    }
    showF10Capture();
  }

  function showF10Capture() {
    const capture = state.f10Info?.capture;
    if (!capture || capture.state === "off") {
      dismissedCaptureMsg = "";
    } else if (capture.message && capture.message !== dismissedCaptureMsg) {
      setReplayStatus(capture.message);
    }
    renderReplayModes();
    if (F10_ACTIVE.has(capture?.state) && state.page === "replays" && !document.hidden) {
      f10Timer = setTimeout(loadF10Info, 1500);
    }
  }

  async function startF10Capture(path) {
    if (state.f10Starting) return;
    state.f10Starting = true;
    state.replayOpening = path;
    setReplayStatus("Starting the replay for F10. Loading RenderDoc takes a little longer.");
    renderReplayList();
    let started = false;
    try {
      const info = await apiFetch("/api/inspector", { method: "POST", body: JSON.stringify(
        { action: "launch_capture", replay: path, mods: state.replayMods !== false }) });
      if (!state.developerMode) return;
      state.f10Info = info;
      started = true;
      showF10Capture();
      setTimeout(pollGameRunning, 3000);
    } catch (err) {
      setReplayStatus(`Couldn't open the replay for F10: ${err.message}`);
    } finally {
      state.f10Starting = false;
      clearTimeout(replayOpeningTimer);
      replayOpeningTimer = setTimeout(() => {
        replayOpeningTimer = null;
        if (state.replayOpening === path) {
          state.replayOpening = "";
          renderReplayList();
        }
      }, started ? 10000 : 0);
    }
  }

  function renderReplayLab() {
    renderReplayCamStatus();
    renderReplayModes();
    renderReplayList();
  }

  async function startFsrReplay(path) {
    const replay = (state.replayLab?.client_replays || []).find((r) => r.path === path);
    const name = replay ? replayRowLabel(replay, state.vehicleFacts) : path.split(/[\\/]/).pop();
    const mods = state.replayMods !== false;
    const capture = Boolean(state.replayF10);
    const ok = await confirmDialog({
      title: "Play this replay with FSR 4.1?",
      text: `${name}. The lab's own copy of World of Tanks plays a copy of it with the FSR 4.1.2 test proxy `
        + "(Native AA at 1440p, AMD sharpening 0.15). "
        + (mods ? "Your mods are copied in for the run, so V3 and your other mods load too. " : "No mods are loaded. ")
        + (capture ? "RenderDoc loads too: pause, click inside the game and press F10 to save a frame (about 1 GB). " : "")
        + "Your own game isn't changed. Close the game normally when the replay ends; the app then checks the logs, "
        + "says whether RTSS drew its overlay, puts the copy's proxy back and removes the copies.",
      action: "Play with FSR 4.1",
    });
    if (!ok || !state.developerMode || !state.engineering || !state.replayFsr) return;
    try {
      await triggerAction("/api/replay-lab/fsr", { replay_path: path, mods, capture }, "FSR 4.1 replay");
    } finally {
      renderReplayModes();
    }
  }

  async function showMoreReplays() {
    if (!replayComplete && state.replayShown >= (state.replayLab?.client_replays?.length || 0)) {
      await loadReplayPage();
      return;
    }
    const wasFocused = document.activeElement === $("btnMoreReplays");
    const prevCount = state.replayShown;
    state.replayShown += REPLAY_PAGE;
    renderReplayList();
    if (wasFocused && $("btnMoreReplays").hidden) {
      const rows = $("replayClientList")?.querySelectorAll?.("[data-open-replay]") || [];
      (rows[prevCount] || rows[rows.length - 1])?.focus?.();
    }
  }

  function filtersChanged() {
    state.replayShown = REPLAY_PAGE;
    const f = state.replayFilters;
    if (!replayComplete && (f.tank || f.wins || f.ace || f.mine || f.sort !== "newest" || $("replaySearchInput").value.trim())) {
      loadAllReplays();
      return;
    }
    renderReplayList();
  }

  function clearReplayFilters() {
    Object.assign(state.replayFilters, { tank: "", wins: false, ace: false, mine: false });
    $("replaySearchInput").value = "";
    filtersChanged();
  }

  // Every launch gesture goes through the same version warning and running-game guard.
  async function openReplay(path) {
    if (!path || state.replayOpening || state.modeSaving) return;
    if (state.gameRunning === true) {
      setReplayStatus("World of Tanks is already running. Close it to open a replay.");
      return;
    }
    const replay = state.replayLab?.client_replays?.find(r => r.path === path);
    const warning = replay && versionNote(replay, state.replayLab.client_version);
    if (warning && !await confirmDialog({ title: "Different game version", text: warning, action: "Play anyway" })) return;
    if (state.replayOpening || state.gameRunning === true || state.modeSaving) return;
    if (state.developerMode && state.engineering && state.replayFsr) return startFsrReplay(path);
    if (state.developerMode && state.replayF10 && state.f10Info?.renderdoc === true) return startF10Capture(path);
    state.replayOpening = path;
    setReplayStatus("Starting World of Tanks…");
    renderReplayList();
    let started = false;
    try {
      await apiFetch("/api/replay-lab/launch", { method: "POST", body: JSON.stringify({ replay_path: path }) });
      started = true;
      const studio = state.status?.replay_studio || state.replayLab?.studio;
      setReplayStatus(studio?.installed && state.draft?.replay_cam_enabled !== false
        ? "World of Tanks is starting. Press F4 in the replay to open Camera Studio."
        : "World of Tanks is starting. Camera Studio isn't in the game yet: use Apply to game first to get it.");
      setTimeout(pollGameRunning, 3000);
    } catch (err) {
      setReplayStatus(err.status === 409 ? "World of Tanks is already running. Close it to open a replay."
        : `Could not start the game: ${err.message}`);
    }
    // A started game needs a moment before it shows as running; keep the row busy until then.
    setTimeout(() => {
      state.replayOpening = "";
      renderReplayList();
    }, started ? 10000 : 0);
  }

  export function bindReplayEvents() {
    $("chkReplayCamEnabled").addEventListener("change", (e) => {
      if (!state.draft) return;
      state.draft.replay_cam_enabled = e.target.checked;
      updateApplyArea();
      renderReplayCamStatus();
    });
    $("btnRefreshReplayLab").addEventListener("click", () => loadReplayLab({ force: true }));
    document.addEventListener("visibilitychange", () => {
      if (document.hidden) pauseF10Polling();
      else resumeF10Polling();
    });
    // Without the lab's capture build only one mode can be on: switching one on switches the other off.
    const together = () => Boolean(state.replayLab?.fsr_replay?.capture);
    $("btnInstallRenderdoc").addEventListener("click", () => {
      if (state.developerMode && state.captureRequested && state.f10Info?.renderdoc === false) {
        triggerAction("/api/setup/run", { action: "renderdoc" }, "Download RenderDoc");
      }
    });
    $("chkF10Capture").addEventListener("change", (e) => {
      if (!state.developerMode) return;
      state.captureRequested = e.target.checked;
      state.replayF10 = e.target.checked && state.f10Info?.renderdoc === true;
      if (state.replayF10) {
        if (!together()) state.replayFsr = false;
        loadF10Info();
      }
      renderReplayModes();
    });
    $("chkFsrReplay").addEventListener("change", (e) => {
      state.replayFsr = state.developerMode && state.engineering && e.target.checked;
      if (state.replayFsr && !together()) state.replayF10 = false;
      renderReplayModes();
    });
    $("chkReplayMods").addEventListener("change", (e) => {
      state.replayMods = e.target.checked;
      renderReplayModes();
    });
    $("btnBrowseOpenReplay").addEventListener("click", async () => {
      try {
        const gameDir = (state.config?.game_dir || "").trim();
        const res = await apiFetch("/api/replay-lab/browse-replay", {
          method: "POST", body: JSON.stringify({ initial_dir: gameDir ? `${gameDir}\\replays` : "" }),
        });
        if (!res.cancelled && res.path) await openReplay(res.path);
      } catch (err) {
        toast(`Couldn't open the file picker: ${err.message}`, "err");
      }
    });
    $("replaySearchInput").addEventListener("input", debounce(filtersChanged, 120));
    $("replayTankFilter").addEventListener("focus", () => { if (!replayComplete) loadAllReplays(); });
    $("replayTankFilter").addEventListener("change", (e) => { state.replayFilters.tank = e.target.value; filtersChanged(); });
    $("replaySort").addEventListener("change", (e) => { state.replayFilters.sort = e.target.value; filtersChanged(); });
    for (const [key, id] of [["wins", "replayFilterWins"], ["ace", "replayFilterAce"], ["mine", "replayFilterMine"]]) {
      $(id).addEventListener("click", () => { state.replayFilters[key] = !state.replayFilters[key]; filtersChanged(); });
    }
    $("btnClearReplayFilters").addEventListener("click", clearReplayFilters);
    $("btnMoreReplays").addEventListener("click", showMoreReplays);
    $("replayStatus").addEventListener("click", (e) => {
      if (!e.target.closest("[data-dismiss-replay-status]")) return;
      dismissedCaptureMsg = $("replayStatus").dataset.rawMessage || $("replayStatus").textContent;
      setReplayStatus("");
    });
    $("replayClientList").addEventListener("click", (e) => {
      if (e.target.closest("[data-clear-replay-filters]")) return clearReplayFilters();
      const row = e.target.closest("[data-open-replay]");
      if (!row) return;
      selectReplay(state.replayLab?.client_replays?.find(r => r.path === row.dataset.openReplay), state.replayLab?.client_version);
    });
    $("battleDetails").addEventListener("click", e => {
      if (e.target.closest("[data-play-selected]")) openReplay(selectedReplay);
    });
    for (const type of ["dblclick", "keydown"]) $("replayClientList").addEventListener(type, e => {
      if (type === "keydown" && (e.key !== "Enter" || e.repeat)) return;
      const row = e.target.closest("[data-open-replay]");
      if (!row) return;
      e.preventDefault();
      openReplay(row.dataset.openReplay);
    });
  }

  function loadAllReplays() {
    if (replayComplete) return Promise.resolve();
    if (replayFullRequest) return replayFullRequest;
    const request = readAllReplays();
    replayFullRequest = request;
    request.finally(() => { if (replayFullRequest === request) replayFullRequest = null; });
    return request;
  }

  async function readAllReplays() {
    if (replayRequest) {
      const current = replayLoad;
      await replayRequest;
      if (current !== replayLoad || replayComplete) return;
    }
    const load = ++replayLoad;
    state.replayLoading = true;
    renderReplayList();
    const request = (async () => {
      try {
        const all = await apiFetch("/api/replay-lab");
        if (load !== replayLoad) return;
        state.replayLab = all;
        replayComplete = true;
      } catch (err) {
        if (load === replayLoad) toast(`Could not read your replays: ${err.message}`, "err");
      } finally {
        if (load === replayLoad) { state.replayLoading = false; renderReplayLab(); }
      }
    })();
    replayRequest = request;
    await request;
    if (replayRequest === request) replayRequest = null;
  }

  async function loadReplayPage() {
    if (state.replayLoading || !state.replayLab) return;
    const load = ++replayLoad;
    const offset = state.replayLab.client_replays.length;
    state.replayLoading = true;
    renderReplayList();
    const request = (async () => {
      try {
        const page = await apiFetch(`/api/replay-lab?limit=${REPLAY_PAGE}&offset=${offset}`);
        if (load !== replayLoad) return;
        // A changed folder invalidates offsets; reload to avoid duplicate or missing rows.
        if (page.total !== state.replayLab.total || page.client_replays.some((r) => state.replayLab.client_replays.some((old) => old.path === r.path))) {
          replayRequest = null;
          await loadReplayLab({ force: true });
          return;
        }
        state.replayLab = { ...page, client_replays: [...state.replayLab.client_replays, ...page.client_replays] };
        state.replayShown += REPLAY_PAGE;
        replayComplete = state.replayLab.client_replays.length >= page.total;
      } catch (err) {
        if (load === replayLoad) toast(`Could not read your replays: ${err.message}`, "err");
      } finally {
        if (load === replayLoad) { state.replayLoading = false; renderReplayLab(); }
      }
    })();
    replayRequest = request;
    await request;
    if (replayRequest === request) replayRequest = null;
  }

  export async function loadReplayLab({ force = false } = {}) {
    if (state.replayLab && !force) {
      renderReplayLab();
      await loadF10Info();
      return;
    }
    if (replayRequest && !force) return replayRequest;
    if (force) replayFullRequest = null;
    const load = ++replayLoad;
    replayComplete = false;
    const f10Promise = loadF10Info();
    state.replayLoading = true;
    renderReplayList();
    const request = (async () => {
      try {
        const first = await apiFetch(`/api/replay-lab?limit=${REPLAY_PAGE}`);
        if (load !== replayLoad) return;
        state.replayLab = first;
        state.replayShown = REPLAY_PAGE;
        replayComplete = (first.client_replays?.length || 0) >= (first.total ?? Infinity);
      } catch (err) {
        if (load === replayLoad) toast(`Could not read your replays: ${err.message}`, "err");
      } finally {
        if (load === replayLoad) { state.replayLoading = false; renderReplayLab(); }
      }
    })();
    replayRequest = request;
    await request;
    if (replayRequest === request) replayRequest = null;
    await f10Promise;
    if (load === replayLoad && !replayComplete) filtersChanged();
  }
