# Texture tools

The command-line tools behind the GUI's texture features. Most people should use the GUI instead (see the [main README](../README.md)). Run these from the repo root; they read `config.json` for the game folder, tanks and models.

## What gets built

| Package | Contents |
|---|---|
| `wotgim_tank_<tank>.wotmod` | One per tank in `config.json`. Every HD albedo (`_AM`) and normal (`_ANM`) map of the tank and its 3D styles. Chassis are included only if enabled; destroyed and damaged textures are skipped. |
| `wotgim_camos.wotmod` | The selected camouflage patterns, upscaled seamlessly. |
| `zzz_wotgim_streaming.wotmod` | Streaming settings so the game actually loads the upscaled versions (see [ENGINE_NOTES.md](docs/ENGINE_NOTES.md)). Unified GUI packs these into `zzz_wotgim_core.wotmod`. |
| Map packages | Built from the GUI (**Browse Client → Maps**). Choose 2× or 4× independently for albedo and DXT5nm normals. Tree trunks and bark are selectable. Decal companions follow the albedo scale to stay the same size. |

Packages go to `MOD/` and are copied to `<game>\mods\<version>\` unless you pass `--no-sync`.

## Commands

```powershell
python textures/scripts/setup_models.py                 # download/convert the AI models (--openvino: OpenVINO models only)
python textures/scripts/build_mod.py --all              # streaming config + all tanks + camouflages
python textures/scripts/build_mod.py --textures --tank cruiser_iv   # one tank (key from config.json), or --tank camos
python textures/scripts/build_mod.py --patch-sync       # after a game update: carry packages over, build what's missing
python textures/scripts/verify_mod.py                   # check packages and the client (--tank, --check-marks)
python textures/scripts/cache_report.py                 # find cache files no tank uses any more
```

Useful `build_mod.py` options:

| Option | Effect |
|---|---|
| `--mark` | Stamp coloured MIP badges (green 4K MIP0, yellow 2K MIP1, red 1K MIP2, purple 512 MIP3). Build again without it for clean textures. |
| `--profile enthusiast\|midrange` | Streaming budget. Enthusiast is for 16 GB cards, Midrange for 8–12 GB. |
| `--am-model`, `--anm-model` | Upscale model for albedo and normal maps. |
| `--compute-mode gpu+npu\|gpu\|npu` | Where OpenVINO runs. The GUI also offers `auto` and CPU modes. |
| `--no-npu` | Use the NCNN Vulkan upscaler (`realesrgan-ncnn-vulkan`) instead of OpenVINO. |
| `--all-cores`, `--workers N` | By default, worker threads stay on the CPU's efficiency cores at low priority. |
| `--no-ai` | Plain resize, no AI. Fast, for testing. |
| `--no-sync` | Build into `MOD/` only. |

**Never use `--rebuild-cache`.** The upscale cache (`cache_upscaled/`) takes hours to recreate.

## Models

| Texture | Default | Alternatives |
|---|---|---|
| Albedo `_AM` | `ultrasharp-4x` | `4x-PBRify_UpscalerSPANV4` (OpenVINO only), `4xNomos8kSC`, `4x_NMKD-Siax_200k`, `remacri-4x`, `4xLSDIRCompactC3` |
| Normals `_ANM` | `4x-Normal-RG0-DXT5nm` | `4x-Normal-RG0-BC1`, `4x-Normal-RG0` |
| Alpha masks, camouflage masks | `4xLSDIRCompactC3` | — |

A model runs on OpenVINO when an OpenVINO copy of it is installed (`tools/openvino_models/`); otherwise it runs on NCNN Vulkan. Normal maps are upscaled as `[X, Y, 0]`, the format the RG0 models were trained on, then renormalised. A cut-out mask in the red channel is kept.

## Cache and overrides

- Upscaled images are cached as `cache_upscaled/<texture>_<source hash>_<model>_<w>x<h>.png`. A changed game texture or a different model gets a new entry; old entries stay.
- To use your own art instead, see [src_textures/README.md](../src_textures/README.md).

## Testing map changes

`python textures/scripts/build_map_pilot.py` writes separate test packages to `scratch/map_tank_pilot/` without touching the game (`--tundra`, `--tundra-road` for those test sets). Test one package at a time. A change passes if it's visibly better, adds no seams or stutter, and adds at most 5% to the 95th-percentile frame time (median of 3 runs on a fixed camera route).

Terrain atlas tiles are never resized; the game shows blue ground if they are.
