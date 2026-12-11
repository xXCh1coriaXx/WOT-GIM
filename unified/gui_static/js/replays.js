  const REPLAY_PAGE = 60;

  function renderReplayCamStatus() {
    const studio = state.status?.replay_studio || state.replayLab?.studio;
    const enabled = (state.draft?.replay_cam_enabled ?? studio?.enabled ?? state.replayLab?.enabled) !== false;
    if ($("chkReplayCamEnabled")) $("chkReplayCamEnabled").checked = enabled;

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

  function setReplayStatus(text) {
    const el = $("replayStatus");
    el.textContent = text;
    el.hidden = !text;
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
    const art = r.map_name ? `style="--map: url('/api/map-icon?map=${encodeURIComponent(r.map_name)}')"` : "";
    return `<button type="button" class="replay-row${starting ? " is-starting" : ""}" data-open-replay="${escapeHtml(r.path)}" ${art}
        aria-label="${escapeHtml(replayRowLabel(r, state.vehicleFacts))}${starting ? ", starting" : ""}"
        title="${escapeHtml([r.filename, r.size ? formatBytes(r.size) : ""].filter(Boolean).join(" · "))}">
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

  function renderReplayList() {
    const lab = state.replayLab;
    const replays = lab?.client_replays || [];
    const listEl = $("replayClientList");
    const f = state.replayFilters;
    if (!listEl) return;
    $("replayFolderPath").textContent = lab?.replays_dir ? `Folder: ${lab.replays_dir}` : "";

    // Controls: only the filters that can give a result are offered.
    const usable = usableReplayFilters(replays, new Set((state.config?.tanks || []).map((t) => t.vehicle_dir)));
    for (const [key, id] of [["wins", "replayFilterWins"], ["ace", "replayFilterAce"], ["mine", "replayFilterMine"]]) {
      if (!usable[key]) f[key] = false;
      $(id).hidden = !usable[key];
      $(id).setAttribute("aria-pressed", String(f[key]));
      $(id).classList.toggle("active", f[key]);
    }
    const options = replayTankOptions(replays, state.vehicleFacts);
    const select = $("replayTankFilter");
    const signature = JSON.stringify(options);
    if (select._signature !== signature) {
      select._signature = signature;
      select.innerHTML = `<option value="">All tanks</option>${options.map((o) =>
        `<option value="${escapeHtml(o.dir)}">${escapeHtml(o.name)} (${o.count})</option>`).join("")}`;
    }
    if (f.tank && !options.some((o) => o.dir === f.tank)) f.tank = "";
    select.value = f.tank;
    select.hidden = options.length < 2;
    for (const option of $("replaySort").options) option.hidden = option.value !== "newest" && !usable.results;
    if (!usable.results) f.sort = "newest";
    $("replaySort").value = f.sort;

    const filters = replayFiltersFromPage();
    const filtered = sortReplays(filterReplays(replays, filters, state.vehicleFacts), f.sort);
    const anyFilter = Boolean(f.tank || f.wins || f.ace || f.mine || filters.query.trim());
    $("btnClearReplayFilters").hidden = !anyFilter;
    $("replayResultsHint").hidden = !replays.length || replays.every((r) => resultInfo(r));

    const reading = state.replayLoading ? " · reading the rest…" : "";
    $("replayListCount").textContent = !replays.length ? (state.replayLoading ? "Reading your replays…" : "")
      : (anyFilter ? `${filtered.length} of ${replays.length} replays` : `${replays.length} replays`) + reading;

    const emptyEl = $("replayClientEmpty");
    const shown = filtered.slice(0, state.replayShown);
    emptyEl.hidden = true;
    $("btnMoreReplays").hidden = shown.length >= filtered.length;
    $("btnMoreReplays").textContent = `Show more (${filtered.length - shown.length})`;

    const focusedPath = document.activeElement?.dataset?.openReplay;
    const scrollY = window.scrollY;
    const gameVersion = lab?.client_version;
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
    // A second load or a new filter redraws the rows: keep the focused one and the scroll position.
    if (focusedPath) {
      [...listEl.querySelectorAll("[data-open-replay]")].find((el) => el.dataset.openReplay === focusedPath)?.focus({ preventScroll: true });
    }
    window.scrollTo({ top: scrollY });
  }

  function renderReplayLab() {
    renderReplayCamStatus();
    renderReplayList();
  }

  function showMoreReplays() {
    state.replayShown += REPLAY_PAGE;
    renderReplayList();
  }

  function filtersChanged() {
    state.replayShown = REPLAY_PAGE;
    renderReplayList();
  }

  function clearReplayFilters() {
    Object.assign(state.replayFilters, { tank: "", wins: false, ace: false, mine: false });
    $("replaySearchInput").value = "";
    filtersChanged();
  }

  // Opening a replay starts the game, so it takes a click on a row, and only one start at a time.
  async function openReplay(path) {
    if (!path || state.replayOpening) return;
    if (state.gameRunning === true) {
      setReplayStatus("World of Tanks is already running. Close it to open a replay.");
      return;
    }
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

  function bindReplayEvents() {
    $("chkReplayCamEnabled").addEventListener("change", (e) => {
      if (!state.draft) return;
      state.draft.replay_cam_enabled = e.target.checked;
      updateApplyArea();
      renderReplayCamStatus();
    });
    $("btnRefreshReplayLab").addEventListener("click", () => loadReplayLab());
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
    $("replaySearchInput").addEventListener("input", W.debounce(filtersChanged, 120));
    $("replayTankFilter").addEventListener("change", (e) => { state.replayFilters.tank = e.target.value; filtersChanged(); });
    $("replaySort").addEventListener("change", (e) => { state.replayFilters.sort = e.target.value; filtersChanged(); });
    for (const [key, id] of [["wins", "replayFilterWins"], ["ace", "replayFilterAce"], ["mine", "replayFilterMine"]]) {
      $(id).addEventListener("click", () => { state.replayFilters[key] = !state.replayFilters[key]; filtersChanged(); });
    }
    $("btnClearReplayFilters").addEventListener("click", clearReplayFilters);
    $("btnMoreReplays").addEventListener("click", showMoreReplays);
    $("replayClientList").addEventListener("click", (e) => {
      if (e.target.closest("[data-clear-replay-filters]")) return clearReplayFilters();
      const row = e.target.closest("[data-open-replay]");
      if (row) openReplay(row.dataset.openReplay);
    });
  }

  let replayLoad = 0;

  async function loadReplayLab() {
    const load = ++replayLoad;  // a newer load replaces this one
    state.replayLoading = true;
    renderReplayList();
    try {
      if (!state.replayLab) {  // the newest ones at once, as reading a full folder takes a while
        const first = await apiFetch(`/api/replay-lab?limit=${REPLAY_PAGE}`);
        if (load !== replayLoad) return;
        state.replayLab = first;
        renderReplayLab();
      }
      const all = await apiFetch("/api/replay-lab");
      if (load === replayLoad) state.replayLab = all;
    } catch (err) {
      if (load === replayLoad) toast(`Could not read your replays: ${err.message}`, "err");
    } finally {
      if (load === replayLoad) {
        state.replayLoading = false;
        renderReplayLab();
      }
    }
  }
