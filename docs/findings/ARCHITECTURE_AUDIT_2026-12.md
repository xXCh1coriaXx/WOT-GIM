# WOT G.I.M Architecture, Performance & UX Audit (December 2026)

Summary of the December 2026 codebase audit and the resulting **Option A** native-host + on-demand-worker overhaul.

## 1. Audited Bottlenecks & Bugs

### Backend RAM & Cold-Start Findings

| Area | Measured bottleneck | Root cause | Resolution direction |
|---|---|---|---|
| Attachment discovery (`unified/garage_sync/attachments.py`) | **~409 MB RAM**, **~4.1 s** | Unbounded `@lru_cache` storing ~308,441 entries and keeping all ~338 `.pkg` `ZipFile` handles open simultaneously in `_shared_archives()` | Stream `.pkg` archives one at a time (close immediately), index only customization/attachment paths, persist compact disk cache keyed by `(name, size, mtime_ns)` |
| Blast-wave source lookup (`unified/replay_lab/blast_wave.py`) | **~4.6 s** cold scan | `_locate_sources_cached` re-scanning `.pkg` contents from scratch per process lifetime | Persist per-`.pkg` `(name, size, mtime_ns)` disk index; target `<15 ms` warm |
| Replay Lab listing (`unified/replay_lab/store.py`, `routes/replays.py`) | **~2.88 s** per listing | Re-parsing `.wotreplay` headers/JSON/battle results on every `/api/replay-lab` fetch | Disk metadata cache keyed by `(filename, size, mtime_ns)` + bounded LRU (`maxsize=2048`) + pagination (`limit`, `offset`) |
| Eager `numpy` / OpenBLAS (`textures/scripts/ov_upscaler.py`, `unified/web_gui.py`) | **+552 MB** virtual commit on GUI boot | Top-level `import numpy` / `PIL` pulled into web GUI startup even when no upscaling runs | Defer `numpy`/`PIL` imports to upscaling/worker execution paths |
| In-process OpenVINO (`textures/scripts/hw_compute.py`) | **+49 MB WS / +636 MB Private** | `detect_compute_devices()` instantiated `ov.Core()` directly inside the long-lived GUI process | Probe compute devices in a short-lived child subprocess (`python -m unified.worker probe-compute`), cached on disk by OpenVINO version + DXGI adapter signature |
| Zip TOC & discovery caches (`wot_common.py`, `wot_discovery.py`, `game_art.py`) | Unbounded growth + redundant I/O | Unbounded `_ZIP_TOC_CACHE`, unlocked `_CATALOG_CACHE`, per-miss `.hash_cache.json`/`.discovery_cache.json` flushes, `scripts.pkg` opened 11x in `game_art.py`, `tasklist.exe` subprocesses | Bound caches with `maxsize` + `threading.Lock`, batch JSON cache flushes, open `scripts.pkg` once, use native Toolhelp32 (`is_process_running`) |
| `JobManager` (`unified/web/jobs.py`) | Concurrency & stdout hazards | `state_lock` race on `had_error`, `operation_lock` leak if cleanup raises, process-global `sys.stdout`/`sys.stderr` hijack | Fix lock scoping with `try/finally`, run heavy/worker jobs in isolated subprocesses |

### Frontend UX, Rendering & Bug Findings

| Area | Finding | Resolution direction |
|---|---|---|
| Comparison modal double-bind (`events.js`, `comparison.js`) | `bindComparisonDialog()` registered twice (`app.js` + `events.js`), causing `V` toggle double-flip and `[` / `]` double-stepping; `Object.assign(window, ...)` leaked globals | Remove duplicate bind and global leak; cleanly clip/hide `rightImg` in `"vanilla"` / `"split"` modes to eliminate alpha bleed-through; add zoom, pan, and draggable split handle |
| Startup waterfall & flash (`app.js`, `styles.css`, `index.html`) | Multiple sequential boot fetches (`/api/config`, `/api/status`, `/api/ui-state` x2, `/api/garage`, `/api/game-running`), serial CSS `@import`s, `#myTanksGrid` rendered up to 4x, `#applyHero` flashed wrong CTA | Single `GET /api/bootstrap` endpoint (with fallback), parallel `vehicle-facts` + `setup`, direct `<link>` tags for `css/*.css`, single batched initial render |
| Re-render & polling waste (`settings.js`, `replays.js`, `css/`) | Settings keystrokes re-rendered `#myTanksGrid`; F10 `/api/inspector` polled when hidden/off-tab; Replays tab unconditionally refetched `/api/replay-lab`; `background-attachment: fixed` & heavy `drop-shadow` hurt scrolling | Decouple settings form draft from tank grid, pause hidden/off-page polling, cache replay list with manual Refresh, use lightweight CSS + `content-visibility: auto` |
| Accessibility & dead code | Duplicate `role="tabpanel"` / `aria-labelledby`, missing roving `tabindex` on `#vehCategoryBar`, suppressed `:focus-visible` outlines, missing history Back navigation, unused selectors/helpers | Fix ARIA/focus contracts, add `pushState`/`popstate` subpage navigation, prune dead JS/CSS |

## 2. Target Architecture: Option A (Pure-Rust Host + On-Demand Python Worker)

Option A splits the application cleanly between an always-lightweight native Windows host and an on-demand Python worker that consumes **0 MB RAM when idle**:

1. **`rust/crates/wotgim-core`** (pure-Rust library, `x86_64-pc-windows-gnu` compatible):
   - Native config/state (`config.json`, `gui_state.json`), DXGI VRAM enumeration, Toolhelp32 `WorldOfTanks.exe` check, single-instance mutex, BigWorld `PackedSection` binary XML + `.mo` reader, streaming `.pkg`/`.wotmod` central-directory scanner with compact disk indexes, parallel `.wotreplay` parser, pure-Rust DDS (BC1/BC3/DXT5nm) preview decoder, and `bootstrap`/`status`/`sync_plan`/`storage` builders.
2. **`rust/crates/wotgim-host`** (`wot-gim.exe`, `tao` + `wry` + `tray-icon` + `rfd`):
   - In-process `127.0.0.1` loopback micro-router serving `unified/gui_static/` and `/api/*` + SSE `/api/events` (drop-in compatibility with existing frontend `fetch()`/`EventSource`).
   - Tray RAM superpower: destroys WebView2 when minimized to tray while keeping the Rust tray/state daemon alive (~8–15 MB RAM while WoT runs), recreating WebView2 on demand.
3. **`unified/worker.py`** (on-demand Python worker CLI):
   - Invoked as `python -m unified.worker <cmd>` (`apply-core`, `build`, `verify`, `stock`, `setup-run`, `migrate`, `fsr-replay`, `probe-compute`) using a JSON-lines stdout protocol (`progress`, `log`, `result`, `error`), exiting cleanly after completion so OpenVINO/NumPy/PIL stay at **0 MB** during normal idle/tray operation.
