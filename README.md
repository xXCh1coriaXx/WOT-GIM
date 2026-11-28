# WoT Unified Mod V1 (`v1.4.0`)

Unified World of Tanks EU mod suite combining **TankPort** (dynamic/contact shadows, all-tanks shallow-water effects, terrain/TDL fixes, CPU/I/O tuning, frame pacing, and optional native EXE/D3D11 proxy) with the **WoT 4K Texture Pipeline** (4K tank textures, 3D styles, seamless 4K/2K camouflages, and VRAM-aware streaming).

## Repository & Branch Architecture

- **`main`**: Unified V1 releases with the unified core, Web GUI, verification suite, hardware-accelerated texture pipeline, and merged `shadows/` + `textures/`.
- **`shadows`**: Upstream TankPort shadow, water, visual, and D3D11 proxy modules.
- **`textures`**: Upstream WoT 4K AI-upscaled texture pipeline with E-core parallel pool and Intel NPU/GPU OpenVINO runner.

## Hardware Compute & OpenVINO Acceleration

- **E-Core Affinity (`textures/scripts/hw_compute.py`)**: On Intel hybrid CPUs, worker threads and `texconv`/`realesrgan` subprocesses are pinned to E-cores (`12 E-cores` with `6 P-cores` kept free for foreground responsiveness) at below-normal priority by default.
- **Intel AI Boost NPU + OpenVINO GPU (`textures/scripts/ov_upscaler.py`)**: Static FP16 OpenVINO IR models in `tools/openvino_models/` (including `4x-PBRify_UpscalerSPANV4` and `4xLSDIRCompactC3`) run with tiled reflection/wrap padding across Intel GPU + NPU concurrently (`gpu+npu`), or on `npu` / `gpu` alone.
- **CLI Flags (`textures/scripts/build_mod.py`)**:
  - `--all-cores`: Use all CPU cores instead of pinning workers to E-cores.
  - `--no-npu`: Disable OpenVINO NPU/iGPU upscaling and use NCNN Vulkan (`realesrgan-ncnn-vulkan.exe`).
  - `--compute-mode {gpu+npu,npu,gpu}`: Select OpenVINO compute target (default: `gpu+npu`).
  - `--workers N`: Override parallel worker thread count (`0` = auto).

## Quick Start

### Web GUI
Double-click `launch_unified.bat` or run:
```bash
python unified/web_gui.py --open
```
Serves the Unified Web UI on `http://127.0.0.1:8742/`.

In **My 4K Tanks**, open **Inspect / Preview** and click a texture thumbnail or **Compare**. Move the slider to reveal the vanilla texture on the left and the upscaled texture on the right. Choose **Fit**, **100%**, or **200%** and scroll to pan. Use **Previous** and **Next** or the `[` and `]` keys to move between textures with the same zoom and split.

Press **V** to alternate between full vanilla and full upscaled views, or select **Split** to restore the divider.

Under **4K Camouflages & 3D Style Patterns**, open **Inspect / Select** to compare the available camouflage textures. Use the **Upscale** checkboxes and **Save Selection**, then click **Build Selected** on the camouflage card. The selected textures replace the contents of the shared `camos_4k.wotmod`. **Build All** and **1-Click Patch Sync** use the saved selection when camouflage is enabled. To remove the deployed camouflage mod, clear the selection or disable camouflage and run **1-Click Patch Sync**.

The viewer shows RGB from the installed vanilla package and the matching DDS in the local build. If the build is unavailable for that texture, it uses the matching upscaling cache. **View vanilla** is available before a texture is built or cached.

### CLI
- Build & deploy unified core + synced 4K `.wotmod`s (plus native EXE/proxy if enabled in `config.json`):
  ```bash
  python unified/unified_core.py --apply
  ```
- Build `MOD/zzz_wot_unified_v1_core.wotmod` only:
  ```bash
  python unified/unified_core.py --core-only
  ```
- Run the 6-point unified verification suite:
  ```bash
  python unified/verify_unified.py
  ```
- Run unit tests:
  ```bash
  python -m unittest discover -s tests -v
  ```
- Restore stock client state:
  ```bash
  python unified/unified_core.py --stock
  ```

## Hard Guards

- **Never pass `--rebuild-cache`** and never delete PNGs in `cache_upscaled/`.
- **All `.wotmod` archives MUST use `ZIP_STORED`** (uncompressed) for World of Tanks VFS loading.
- **Never commit large binaries or generated artifacts** (`cache_upscaled/`, `MOD/`, `dist/`, `tools/`, `scratch/`, `*.wotmod`, `config.json`, `__pycache__/`).
