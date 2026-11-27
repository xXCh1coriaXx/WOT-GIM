# WoT Unified Mod V1 (`v1.0.0`)

Unified World of Tanks EU mod suite combining **TankPort** (dynamic/contact shadows, all-tanks shallow-water effects, terrain/TDL fixes, CPU/I/O tuning, frame pacing, and optional native EXE/D3D11 proxy) with the **WoT 4K Texture Pipeline** (4K tank textures, 3D styles, seamless 4K/2K camouflages, and VRAM-aware streaming).

## Repository & Branch Architecture

- **`main` (tagged `v1.0.0`)**: Unified V1 release — `unified/` core, Web GUI, verification suite, and merged `shadows/` + `textures/`.
- **`shadows`**: Upstream TankPort shadow, water, visual, and D3D11 proxy modules.
- **`textures`**: Upstream WoT 4K AI-upscaled texture pipeline.

## Quick Start

### Web GUI
Double-click `launch_unified.bat` or run:
```bash
python unified/web_gui.py --open
```
Serves the Unified Web UI on `http://127.0.0.1:8742/`.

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
