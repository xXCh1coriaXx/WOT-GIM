# AGENTS.md — WOT G.I.M (`wot-unified-v1`)

Instructions for coding agents (Codex, Claude, Antigravity) working in `D:\World of Tanks MOD\wot-unified-v1` (branch `main`).

## Repository Layout & Module Dependency Map

- **`unified/`** — Unified core builder, verification suite, and Web GUI:
  - `unified/unified_core.py`: Builds `MOD/zzz_wot_unified_v1_core.wotmod`, cleans `SUPERSEDED_WOTMODS`, syncs enabled tank/camo/map `.wotmod`s to `<game_dir>/mods/<version>/`, and manages native EXE/D3D11 proxy state.
  - `unified/verify_unified.py`: Unified verification suite (`Preferences XML`, `Unified Core WOTMOD`, `4K Textures & Camos WOTMODs`, `Client Sync & Zero VFS Collisions`, `Albedo-Only Tank Packages`, `Native EXE & D3D11 Proxy`, plus configured map packages), `get_unified_status()`, and `get_git_info()`.
  - `unified/web_gui.py`: Localhost `127.0.0.1:8742` REST + SSE server serving `unified/gui_static/`.
- **`textures/scripts/`** — 4K tank, camo, and map albedo texture pipeline:
  - `textures/scripts/hw_compute.py`: Hybrid CPU E-core affinity pinning (`e_cores_only`, `--all-cores`) and below-normal worker priority.
  - `textures/scripts/ov_upscaler.py`: Intel AI Boost NPU + OpenVINO GPU FP16 tiled upscaling (`gpu+npu`, `npu`, `gpu`) using static IR models in `tools/openvino_models/` (e.g., `4x-PBRify_UpscalerSPANV4`, `4xLSDIRCompactC3`).
  - `textures/scripts/build_mod.py`: Tank/camo upscaling & `.wotmod` packaging CLI (`--all`, `--streaming`, `--textures`, `--tank`, `--patch-sync`, `--all-cores`, `--no-npu`, `--compute-mode`, `--workers`, `--mark`, `--no-ai`, `--no-sync`).
  - `textures/scripts/map_textures.py`: Production multi-map 2×/4× albedo upscaling (capped at 4096 px), `<map>_albedo.wotmod` packaging, and manifest validation.
  - `textures/scripts/wot_discovery.py`: Dynamic client `.pkg` scanner for vehicles, camouflages, and maps (`compute_smart_4k_target`).
  - `textures/scripts/build_map_pilot.py`: Standalone map/terrain pilot builder writing test packages to `scratch/map_tank_pilot/`.
  - `textures/scripts/wot_common.py`, `setup_models.py`, `verify_mod.py`, `web_gui.py`: Shared helpers, model setup, standalone verification, and standalone texture GUI.
- **`shadows/`** — Upstream TankPort shadow, water, visual, and D3D11 proxy modules (`build.py`, `shadow_patcher_gui.py`, `patch_water_effects.py`, `patch_xml_optimizations.py`, `proxy/build_proxy.py`).
- **`tests/`** — `unittest` suite (`test_unified.py`, `test_texture_mod.py`, `test_map_lifecycle.py`).

## VFS & `ZIP_STORED` Invariants + `SUPERSEDED_WOTMODS`

- All `.wotmod` archives **MUST** be written with `ZIP_STORED` (uncompressed, `compress_type=0`) for BigWorld VFS memory-mapped streaming.
- `unified/unified_core.py` defines `SUPERSEDED_WOTMODS` and removes them from both `MOD/` and `<game_dir>/mods/<version>/` during `--apply` / sync to prevent VFS collisions:
  - `zz_eu_dynamic_tank_shadows.wotmod`
  - `zz_eu_all_tanks_water_effects.wotmod`
  - `zz_eu_visual_optimizations.wotmod`
  - `zzz_tank_4k_streaming.wotmod`
  - `z_tank_4k_streaming.wotmod`
  - `zz_shadows_300m.wotmod`
  - `cruiser_iv_8k_textures.wotmod`
  - `z_cruiser_iv_8k_streaming.wotmod`

## Hardware Compute Stack

- **CPU E-core pinning (`textures/scripts/hw_compute.py`)**: On Intel hybrid CPUs, worker threads and `texconv`/`realesrgan` subprocesses are pinned to 12 E-cores (keeping 6 P-cores free) at below-normal priority by default (`e_cores_only: true`). Override with `--all-cores`.
- **Intel AI Boost NPU + OpenVINO GPU (`textures/scripts/ov_upscaler.py`)**: Static FP16 OpenVINO IR models in `tools/openvino_models/` run with tiled reflection/wrap padding across `gpu+npu` (default), `npu`, or `gpu`.
- **NCNN Vulkan fallback**: Pass `--no-npu` (or set `use_npu: false`) to disable OpenVINO NPU/iGPU and fall back to `realesrgan-ncnn-vulkan.exe`.

## Multi-Map 2×/4× Albedo Pipeline

- `textures/scripts/map_textures.py` handles production multi-map albedo-only upscaling (2× or 4×, longest edge capped at 4096 px), `<map>_albedo.wotmod` packaging, and manifest validation.
- `textures/scripts/wot_discovery.py` scans mounted client `.pkg` archives for map-local and shared textures.
- `textures/scripts/build_map_pilot.py` builds isolated test packages in `scratch/map_tank_pilot/` (supports `--tundra`, `--tundra-road`) without touching the installed client.

## `config.json` Schema

Top-level keys in `config.json`:
- `game_dir`, `profile`, `am_model`, `anm_model`, `gpu_id`
- `e_cores_only` (bool), `use_npu` (bool), `compute_mode` (`"gpu+npu"`, `"npu"`, `"gpu"`)
- `include_camos` (bool), `camo_textures` (list of selected camo texture paths, written by Web GUI), `camo_mark_badges` (bool, camo-blended MIP debug badges)
- `tanks` (list of enabled/configured tank entries, with per-tank `mark_badges` bool)
- `shadows` (TankPort shadow/water/proxy/engine options)
- `maps` (configured map albedo packages, selections, and per-map `mark_badges` bool)

## Post-Change Independent Audit

After every major feature or batch of changes, run the **`code-ux-audit`** skill ([SKILL.md](.agents/skills/code-ux-audit/SKILL.md)) using a fresh, read-only `self` subagent (`Model: "flash"`) to review UX, code quality/YAGNI, performance, security, and edge cases before finalizing.

## Test & Verification Commands

Run from the repository root (`D:\World of Tanks MOD\wot-unified-v1`):

```powershell
# Unit tests
python -m unittest discover -s tests -q

# Unified 8-point verification suite
python unified/verify_unified.py

# Launch Web GUI (http://127.0.0.1:8742/)
python unified/web_gui.py --open
```

> [!NOTE]
> **PowerShell 5.1:** Use `;` instead of `&&` to chain commands in Windows PowerShell 5.1.

## Hard Guards

- **NEVER** pass `--rebuild-cache` or delete PNGs in `cache_upscaled/`.
- **NEVER** commit `config.json`, `MOD/`, `*.wotmod`, `scratch/`, `cache_upscaled/`, `dist/`, `tools/`, `__pycache__/`, or `.shadow-port/`.
- **All `.wotmod` archives MUST use `ZIP_STORED`** (uncompressed).
