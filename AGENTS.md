# AGENTS.md — WOT G.I.M (`wot-unified-v1`, branch `main`)

Repo root: `D:\World of Tanks MOD\wot-unified-v1`. User workflows: [README.md](README.md). Windows PowerShell 5.1: chain with `;`, not `&&`.

## Map (grep `def <name>` and read line ranges; the big files are 2k+ lines)
- `unified/unified_core.py`: builds the core, plans sync, deploys, applies native settings, restores stock (`--apply`, `--core-only`, `--patch-sync`, `--stock`). Writes take `mutation_lock()`; `ClientDeploymentTarget` checks client metadata first. `SUPERSEDED_WOTMODS` are removed from `MOD/` and `<game>/mods/<ver>/` on sync. `normalize_shadows()` migrates `p_cores_only` from `cpu_io_tuning`.
- `unified/verify_unified.py`: dashboard status (shares archive observations with the sync plan) and the full verification suite.
- `unified/web_gui.py`: loopback UI and API. `JobManager` owns cancellation, queued dependencies and revisioned SSE. Mutations need the session token, and config saves carry a revision. `--desktop` (pywebview, which owns the main thread) and `--tray` (Win32 loop on its own thread). `POST /api/desktop/activate` is token-less but needs a loopback `Host` and no `Origin`. `--debug` enables devtools. Without pywebview/WebView2 it falls back to `--app-window` or a browser tab.
- `unified/gui_static/`: `app.js` (dashboard, catalogs, jobs), `comparison.js` (compare dialog).
- `textures/scripts/`: `build_mod.py` (tank/camo upscale and `.wotmod` CLI), `map_textures.py` (map albedo 2×/4×, capped at 4096 px, manifest validation), `wot_discovery.py` (client `.pkg` scans, cached in `MOD/.discovery_cache.json`), `ov_upscaler.py` (OpenVINO `gpu+npu`/`npu`/`gpu`; `--no-npu` falls back to NCNN `realesrgan-ncnn-vulkan`), `hw_compute.py` (pins workers to the 12 E-cores at below-normal priority; `--all-cores` turns this off; OpenVINO IR models live in `tools/openvino_models/`), `verify_mod.py` (standalone verify), `build_map_pilot.py` (test packages to `scratch/map_tank_pilot/`), `wot_common.py`, `setup_models.py`, `cache_report.py`, `wot_lock.py`.
- `shadows/`: upstream TankPort (`build.py`, `shadow_patcher_gui.py` Tk app, `patch_water_effects.py`, `patch_xml_optimizations.py`, `proxy/` D3D11 proxy). Unified owns its shadow package; standalone TankPort owns its profile packages.
- `tests/`: unittest. Writes and recovery: `test_deployment_safety.py`, `test_map_lifecycle.py`. HTTP/jobs: `test_unified.py`, `test_web_job_regressions.py`. Desktop: `test_desktop_mode.py` (mocks pywebview).

## Invariants
- Every `.wotmod` uses `ZIP_STORED`, because the BigWorld VFS memory-maps it.
- Package fingerprints include source files. Editing any file listed in `_core_config_signature()` (`unified_core.py`, `wot_common.py`, `wot_discovery.py` and 7 `shadows/` modules) marks the core for rebuild. Editing `shadows/build.py`, `effect.py`, `*_kernel.py`, `validate_shader.py` or `patch_water_effects.py` changes the shadow/water package recipes. Don't touch these files for cosmetic reasons.
- Client port: check the realm/build in `shadows/build.py`, the EXE hash and patch regions in `shadow_patcher_gui.py`, the PE guard in `proxy/config.cpp`, and the stock FXO fingerprints, then run the WARP harness.
- `config.json`: `game_dir profile am_model anm_model gpu_id e_cores_only use_npu compute_mode include_camos camo_textures camo_mark_badges tanks[] shadows{} maps[]`. A shadow `profile: "stock"` disables all native features. `frame_pacing` needs a non-stock top-level `profile`.

## Commands (keep output small)
```powershell
python -m unittest discover -s tests -q -b   # -b hides passing tests' build logs (~100 B vs ~13 KB)
python unified/verify_unified.py             # full verification, ~1.4 KB of output
python unified/web_gui.py --open             # UI at http://127.0.0.1:8742/ ; --desktop = native window
```
Desktop mode needs `pip install pywebview==6.2.1` and WebView2.

## Hard guards
- Never pass `--rebuild-cache` or delete PNGs in `cache_upscaled/`.
- Never commit `config.json`, `MOD/`, `*.wotmod`, `scratch/`, `cache_upscaled/`, `dist/`, `tools/`, `__pycache__/` or `.shadow-port/`. These are gitignored, so search with `git grep` or `rg`.
- Optional review: on request or before a release, run the `code-ux-audit` skill ([SKILL.md](.agents/skills/code-ux-audit/SKILL.md)) in a fresh read-only subagent.
