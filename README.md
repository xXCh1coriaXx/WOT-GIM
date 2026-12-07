# WOT G.I.M

Graphics Improvement Mod for World of Tanks.

Unified World of Tanks EU mod suite combining **TankPort** dynamic shadows, shallow-water effects, terrain and texture rules, and optional native tuning with the **WoT 4K Texture Pipeline** for tanks, 3D styles, camouflages, and map albedo.

## Repository & Branch Architecture

- **`main`**: WOT G.I.M stable releases with the unified core, Web GUI, 8-point verification suite, hardware-accelerated texture pipeline, and merged `shadows/` + `textures/` + map albedo packages.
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
Double-click `launch_unified.bat` to open the GUI in a desktop window (no console window). The window needs the Microsoft Edge WebView2 runtime (preinstalled on Windows 11) and one optional package:
```bash
pip install pywebview==6.2.1
```
From the command line, run `python unified/web_gui.py --desktop` for the desktop window, or `python unified/web_gui.py --open` for a browser tab. If pywebview or WebView2 is unavailable, the GUI prints a one-line message and opens an Edge/Chrome/Brave app window or a browser tab instead. In desktop mode, closing the window stops the server; if a build is running, you are asked first whether to cancel it. Launching the same configuration again focuses the existing window.

**First run.** With no `config.json`, the GUI creates one for this PC. It finds the World of Tanks folder from the Windows install entries (falling back to `C:\Games\World_of_Tanks_EU`; change it in **Settings & Git**). It picks the streaming profile from the graphics card's dedicated VRAM (16 GB → Enthusiast, 8 GB → Midrange, otherwise Stock) and lets the upscaler choose the available GPU/NPU/CPU. No tanks, maps or camouflages are selected, and the optional shadow/EXE features start off. `config.json` stays on the PC and is never committed.

Serves the Unified Web UI on loopback, starting at `http://127.0.0.1:8742/`. Launching the same configuration again opens the existing server. Close World of Tanks before deploying or restoring client files. If a browser tab loses its connection during a build, reconnecting restores the current queue and its latest result.

Use the Unified Web UI for texture management. The standalone texture tools remain available through their CLI. See [the repository architecture map](AGENTS.md) for entry points and test locations.

Unified tank builds upscale albedo (AM) and packed normal maps (ANM) for eligible textures. Destroyed-vehicle textures are excluded. The standalone comparison pilot can build the AM and ANM variants separately.

In **Dashboard**, open **Inspect / Preview** and click a texture thumbnail or **Compare**. Move the slider to reveal the vanilla texture on the left and the upscaled texture on the right. Choose **Fit**, **100%**, or **200%** and scroll to pan. Use **Previous** and **Next** or the `[` and `]` keys to move between textures with the same zoom and split.

Press **V** to alternate between full vanilla and full upscaled views, or select **Split** to restore the divider.

Open **Browse Client → Camouflages** to search the installed client's camouflage patterns by display name, texture name, or nation. Vehicle cards use the client’s vehicle artwork when available. Camouflage cards show a texture swatch. Click a swatch to open the comparison viewer, or check **Upscale** to add the pattern to your selection.

Choose **2×** or **4×** for the camouflage selection, then use **Save Selection** to keep your choices for later. **Build Selected** also saves them and rebuilds the shared `camos_4k.wotmod` from those textures. **Build All** and **1-Click Patch Sync** use the saved selection and scale when camouflage is enabled. Clear the selection or disable camouflage and run **1-Click Patch Sync** to remove the deployed camouflage mod.

The catalog reads mounted packages from the configured client and refreshes when their version or file stamps change. **Rescan** forces a refresh. Shared and seasonal camouflage names can point to the same texture, so they share one upscale selection. New patterns start unchecked. After a patch, **Remove unavailable** clears selections whose sources are missing or use an unsupported format. New builds record their source signatures so Patch Sync can detect changed textures. Archives built with earlier versions need a rebuild to record those signatures.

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
- Run the unified verification suite:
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

## Maps & Terrain Pilot

Run `python textures/scripts/build_map_pilot.py` from the repository root. The script writes six separate test packages to `scratch/map_tank_pilot/`. It uses the existing upscaler and encoder, with its own OpenVINO cache and copies of any tank cache inputs. The build step leaves the installed client alone.

- Test `karelia_soil.wotmod` and `shared_rock.wotmod` separately in Karelia. The soil override targets the map-local Outland path. The rock override can affect any map that uses the shared texture.
- Test `malinovka_roof.wotmod` around the cowshed in Malinovka. Inspect the roof close up and while changing distance to check the HD/SD transition.
- For Tundra replay testing, run `python textures/scripts/build_map_pilot.py --tundra`. Test the local moss, shared ground, and mine shed packages one at a time.
- Run `python textures/scripts/build_map_pilot.py --tundra-road` to build separate 2× albedo test packages for the Tundra track and dark soil decals. With **MIP Debug Badges** enabled, the build writes `tundra_road_marked.wotmod` and `tundra_road_soil_marked.wotmod`. Both decals are referenced by Tundra. Test one at a time to identify the decal at a specific position.
- Open **Browse Client → Maps** (or click **+ Add Map** on **Dashboard**) to manage **Karelia**, **Tundra**, or any installed client map package. Every map shares the same albedo-only workflow: inspect map-local and shared textures, choose **2×** or **4×** (capped at 4096 px), select textures, **Build Selected**, **Install**, and **Remove**. Production map packaging and validation live in `textures/scripts/map_textures.py`.
- Terrain atlas tiles stay at their original size and are available for vanilla inspection. The current client rejects resized atlas layers, which can show up as blue ground on maps that share those textures.
- To see when an upscaled mip loads in game, enable **MIP Badges** on any tank or map card on the **Dashboard** and rebuild that package. Only the added higher-resolution mips receive badges.
- **Install** checks the archive, its current source textures, and the active client mod folder for conflicts before copying the WOTMOD. Close and reopen the game when testing a package change. **Remove** takes the owned package out of the game and keeps the local build and selections. Shared asset overrides may also appear on other maps.
- **1-Click Patch Sync** carries the last installed package forward when its source textures and DDS layout still match. When a source changes or disappears, the log identifies it and the selection stays saved for rebuilding. **Verify All** checks the local and installed packages when present.
- Both catalogs cap the longest output edge at 4096 pixels. An asset that exceeds the cap at 4× can still be selected at 2× if it fits.
- Compare the Cruiser Mk IV with stock textures, `cruiser_iv_am.wotmod` for albedo only, `cruiser_iv_anm.wotmod` for normals only, and `cruiser_iv_am_anm.wotmod` for both. Shared DDS payloads match byte for byte across variants. Load one variant at a time in a test client without the regular Cruiser texture override.

The Maps & Terrain tab depends on in-game validation. For each environment variant, use a repeatable camera route and run three equal-duration baseline and variant captures. Require a visible improvement, no new seams or visible stutter, and no more than a 5% increase in the median of the three runs' 95th-percentile frame times.

## Hard Guards

- **Never pass `--rebuild-cache`** and never delete PNGs in `cache_upscaled/`.
- **All `.wotmod` archives MUST use `ZIP_STORED`** (uncompressed) for World of Tanks VFS loading.
- **Never commit large binaries or generated artifacts** (`cache_upscaled/`, `MOD/`, `dist/`, `tools/`, `scratch/`, `*.wotmod`, `config.json`, `__pycache__/`).

## Installer

- Build: `python installer/build_installer.py` (dev Python 3.12 with tkinter; needs Inno Setup 6, e.g. `winget install --id JRSoftware.InnoSetup -e --scope user`). Output: `dist/installer/WOT-GIM-Setup-<version>.exe`. The script stages an embedded Python 3.12 + hash-pinned `requirements.txt`, the app, local `tools/` and the prebuilt shadow proxy.
- Per-user install (no admin) into `%LOCALAPPDATA%\Programs\WOT G.I.M`; the wizard asks for a data folder (default `%LOCALAPPDATA%\WOT-GIM`; settings, built mods and the texture cache, 10+ GB). Silent: `/VERYSILENT /DIR="..." /DATADIR="..."`.
- Setup detects Microsoft Edge WebView2 Runtime and the Visual C++ 2015-2022 x64 runtime, asks, and downloads/installs only what is missing (silent installs skip this unless `/INSTALLPREREQS`).
- The choice is stored in `<app>\install.json`; OpenVINO is installed later by the Setup Assistant from `requirements-openvino.txt`.
- Uninstall first restores the stock game (`unified_core.py --stock`); if that fails (e.g. the game is running) uninstall is cancelled. It then removes the program folder and asks whether to delete the data folder (default: keep).
