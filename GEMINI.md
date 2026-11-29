# GEMINI.md — WOT G.I.M Context

## Architecture
- **`main` (WOT G.I.M)**: Unified Graphics Improvement Mod combining `shadows/` (TankPort) and `textures/` (4K tank/camo/map texture pipeline) via `unified/`.
- **`unified/unified_core.py`**: Builds `MOD/zzz_wot_unified_v1_core.wotmod` (`ZIP_STORED`) containing shaders, water `trackSlip_effects.xml`, `terrain2.xml`, unified `texture_detail_levels.xml` (TankPort 5 no-split patterns + all enabled 4K tank rules), `engine_config.xml`, and `streaming_config.xml`. Cleans `SUPERSEDED_WOTMODS` (`zz_eu_*`, `zzz_tank_4k_streaming.wotmod`, etc.) to guarantee zero VFS collisions.
- **`textures/scripts/map_textures.py`**: Production multi-map albedo upscaling (2×/4×), packaging (`<map>_albedo.wotmod`), and manifest validation.
- **`unified/verify_unified.py`**: Unified verification (`Preferences XML`, `Unified Core WOTMOD`, `4K Textures & Camos WOTMODs`, `Client Sync & Zero VFS Collisions`, `Albedo-Only Tank Packages`, `Native EXE & D3D11 Proxy`, plus all configured map packages) + `get_unified_status()` (including `compute` device topology) + `get_git_info()`.
- **`unified/web_gui.py`**: Localhost `127.0.0.1:8742` REST + SSE server for `unified/gui_static/`.
- **`textures/scripts/hw_compute.py` & `ov_upscaler.py`**: Windows hybrid CPU E-core affinity pinning (`e_cores_only`, `--all-cores`) and Intel AI Boost NPU / OpenVINO GPU FP16 tiled upscaling (`4x-PBRify_UpscalerSPANV4`, `--no-npu`, `--compute-mode {gpu+npu,npu,gpu}`).
- **`shadows` branch / `textures` branch**: Upstream component branches.

## Commands
- Launch Web UI: `launch_unified.bat` or `python unified/web_gui.py --open`
- Apply & sync: `python unified/unified_core.py --apply`
- Verify: `python unified/verify_unified.py`
- Test: `python -m unittest discover -s tests -v`

## Hard Rules
- NEVER pass `--rebuild-cache` or delete PNGs in `cache_upscaled/`.
- All `.wotmod` archives MUST be `ZIP_STORED` (uncompressed).
- NEVER stage/commit `cache_upscaled/`, `MOD/`, `dist/`, `tools/`, `scratch/`, `*.wotmod`, `config.json`, `__pycache__/`, `.shadow-port/`.
