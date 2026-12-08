# AGENTS.md: WOT G.I.M

Windows-only Python 3.12 app that builds WoT EU texture/shadow mods. PowerShell 5.1: chain with `;`, not `&&`. Big files are 2k+ lines: `grep "def <name>"` and read line ranges. User docs: [README.md](README.md).

## Map
- `unified/unified_core.py`: core build, sync plan, deploy, native settings, stock restore (`--apply --core-only --patch-sync --stock`). Writes take `mutation_lock()`; `ClientDeploymentTarget` checks client metadata first. `SUPERSEDED_WOTMODS` are removed from `MOD/` and `<game>/mods/<ver>/` on sync.
- `unified/web_gui.py`: loopback HTTP UI/API (port 8742+).
  - `JobManager`: cancellation, queued dependencies, revisioned SSE.
  - Mutations need the session token, and config saves carry a revision.
  - `--desktop`: pywebview owns the main thread. `--tray`: Win32 loop on its own thread. Fallback: `--app-window`, then a browser tab.
  - `/api/restart` spawns a replacement. `/api/ui-state` + `DesktopWindowShell` persist the tab and window placement (`%LOCALAPPDATA%\WOT-GIM\gui_state.json`).
- `unified/setup_assistant.py`: `assess(cfg)` → per-PC checklist (GPU/VRAM via DXGI, OpenVINO, tools, models, WebView2, VC++, game, disk). `run_action(tools|openvino|models)` does sha256-pinned downloads, then `pip --require-hashes -r requirements-openvino.txt`, then `setup_models`. Served at `GET /api/setup` and `POST /api/setup/run`.
- `unified/verify_unified.py`: dashboard status and the full verification suite. `unified/running_instances.py`: the uninstaller's "app still running" check (exit 3).
- `unified/gui_static/`: `app.js` (Dashboard, Vehicles, Shadows, Settings, Setup Assistant), `comparison.js` (compare dialog). Read [unified/docs/GUI_DESIGN.md](unified/docs/GUI_DESIGN.md) before editing UI files.
- `textures/scripts/`:
  - `build_mod.py`: tank/camo upscale and `.wotmod` CLI.
  - `attachment_textures.py`: selected 3D accessory AM/ANM at 2× in one shared package, with its own upscale helpers and cache dir (`cache_upscaled/attachments`). Garage Sync resolves attachment IDs to mounted sources.
  - `wot_discovery.py`: `.pkg` scans and `config.json` defaults. `first_run_config()` is machine-neutral.
  - `ov_upscaler.py`: OpenVINO. `hw_compute.py`: device detection, E-core pinning, `list_gpu_adapters()`.
  - `setup_models.py`, `verify_mod.py`, `wot_common.py` (PackedSection, DDS, `write_wotmod_stored`).
  - `app_paths.py`: `APP_ROOT` vs `DATA_ROOT`. `wot_locate.py`: game dir from registry Uninstall keys.
- `shadows/`: TankPort (`build.py`, `shadow_patcher_gui.py` Tk app, `patch_water_effects.py`, `patch_xml_optimizations.py`, `proxy/` D3D11 proxy built with zig).
- `installer/`: `build_installer.py` (embedded Python + hash-pinned `requirements.txt` + Inno Setup) and `wot-gim.iss`. `VERSION` holds the app version (0.x).
- `tests/` (unittest):
  - Deploy safety: `test_deployment_safety.py`, `test_deploy_hardening.py`.
  - HTTP/jobs: `test_unified.py`, `test_web_job_regressions.py`.
  - Desktop: `test_desktop_mode.py`, which mocks pywebview.
  - Fresh-install and Setup Assistant: `test_fresh_install.py`, `test_setup_assistant.py`.
- Docs: [GUI Design](unified/docs/GUI_DESIGN.md) (5-tab layout, visual tokens, workspace pattern, global Save & live defaults, agent guardrails), `textures/docs/ENGINE_NOTES.md` (engine RVAs and streaming rules), `textures/README.md`, `shadows/README.md`, `src_textures/README.md`.
- Frame tracer (proxy `Trace=1`, F10) and the archived EU captures: [shadows/docs/TRACE_CAPTURES.md](shadows/docs/TRACE_CAPTURES.md). Read it before you guess at what a shader or pass does.

## Data vs code
`DATA_ROOT` is resolved in this order:
1. `WOT_GIM_DATA_DIR`
2. `<APP_ROOT>/install.json` `data_dir` (installed copy)
3. the repo root (checkout)

`config.json`, `MOD/` and `cache_upscaled/` live under `DATA_ROOT`. `tools/`, `src_textures/` and the code live under `APP_ROOT`. Override the game folder with `WOT_GAME_DIR`.

`MOD/`, `cache_upscaled/` and `tools/openvino_models/cache/` can be junctions to another drive. Stage texture builds under their output or cache directory and use a destination-volume temporary file for atomic cross-volume installs.

## Invariants
- Every `.wotmod` uses `ZIP_STORED`, because the VFS memory-maps it.
- Package fingerprints include source files.
  - Editing a file listed in `_core_config_signature()` (`unified_core.py`, `wot_common.py`, `wot_discovery.py`, 7 `shadows/` modules) marks the core for rebuild.
  - Editing `shadows/build.py`, `effect.py`, `*_kernel.py`, `validate_shader.py` or `patch_water_effects.py` changes package recipes.
  - Don't touch these files for cosmetic reasons.
- Client port: update the realm/build in `shadows/build.py`, the EXE hash and patch regions in `shadow_patcher_gui.py`, the PE guard in `proxy/config.cpp`, and the stock FXO fingerprints, then run the WARP harness.
- `config.json` keys: `game_dir profile am_model anm_model gpu_id e_cores_only use_npu compute_mode include_camos camo_textures camo_scale camo_mark_badges defaults{} tanks[] shadows{} attachment_ids[]`.
  - `am_model`/`anm_model` are locked to `4x-PBRify_UpscalerSPANV4` and `4x-Normal-RG0-DXT5nm` (`4xLSDIRCompactC3` is used internally for masks).
  - `defaults{}` holds `tank_am_scale`, `tank_anm_scale` and `camo_scale` live-inherited when per-item scales are omitted.
  - A shadow `profile: "stock"` disables all native features. `frame_pacing` needs a non-stock top-level `profile`.
  - A missing `camo_textures` falls back to the built-in camo list, so never add it to merge defaults.

## Commands (keep output small)
```powershell
python -m unittest discover -s tests -q -b   # -b hides passing tests' build logs
python unified/verify_unified.py             # ~1.4 KB of output
python unified/web_gui.py --open             # --desktop = native window; --port N --no-open for tests
python installer/build_installer.py          # → dist/installer/WOT-GIM-Setup-<VERSION>.exe
```

## Hard guards
- Never pass `--rebuild-cache`, and never delete PNGs in `cache_upscaled/`.
- Never commit `config.json`, `MOD/`, `*.wotmod`, `scratch/`, `cache_upscaled/`, `dist/`, `tools/`, `__pycache__/`, `.shadow-port/` or `installer/{.cache,build}/`. They're gitignored, so use `git grep` or `rg`.
- Never run `--stock`, uninstall or app actions against the user's real game. Tests use a fake game dir (`WOT_GAME_DIR`) and a scratch data dir (`WOT_GIM_DATA_DIR`).
- Close World of Tanks only after asking the user.
- Optional review, on request or before a release: [code-ux-audit](.agents/skills/code-ux-audit/SKILL.md) in a fresh read-only subagent.
