# Texture tools

These are the commands behind the app's texture features. Most people should just use the app ([main README](../README.md)).

Run them from the main project folder. They read your game folder and tank list from `config.json`.

## Common commands

```powershell
python textures/scripts/setup_models.py                             # download the AI models
python textures/scripts/build_mod.py --all                          # build everything
python textures/scripts/build_mod.py --textures --tank cruiser_iv   # build one tank (its key in config.json)
python textures/scripts/build_mod.py --textures --tank camos        # build the camouflages
python textures/scripts/build_mod.py --patch-sync                   # after a game update
python textures/scripts/verify_mod.py                               # check the results
python textures/scripts/cache_report.py                             # find cached files nothing uses any more
```

Built mods go to `MOD/` and are then copied into the game.

> **Never use `--rebuild-cache`.** It throws away saved upscales that can take hours to make again.

## Handy options for `build_mod.py`

| Option | What it does |
|---|---|
| `--no-sync` | Build only. Don't copy anything into the game. |
| `--mark` | Put coloured size labels on the textures, to check what the game loads. |
| `--no-ai` | Plain resize without AI. Quick, for testing. |
| `--profile enthusiast` or `midrange` | Texture memory budget: 16 GB cards, or 8–12 GB. |
| `--compute-mode gpu+npu`, `gpu` or `npu` | Which hardware OpenVINO uses. |
| `--no-npu` | Use the Vulkan upscaler instead of OpenVINO. |
| `--all-cores`, `--workers N` | Use more of the CPU. By default only the efficiency cores are used. |

## What gets built

| File | What's inside |
|---|---|
| `wotgim_tank_<tank>.wotmod` | One tank, including its 3D styles. Chassis only if you turned them on. Wreck textures are skipped. |
| `wotgim_camos.wotmod` | Your chosen camouflages. |
| `zzz_wotgim_streaming.wotmod` | Settings that let the game load the bigger textures. The app puts these in `zzz_wotgim_core.wotmod` instead. |

## AI models

| Used for | Model |
|---|---|
| Colour textures (`_AM`) and camouflages | `4x-PBRify_UpscalerSPANV4` |
| Normal maps (`_ANM`, surface detail) | `4x-Normal-RG0-DXT5nm` |
| Transparency and camouflage masks | `4xLSDIRCompactC3` |

The app always uses this set. On the command line you can try others with `--am-model` and `--anm-model`.

A model runs on OpenVINO if an OpenVINO copy is in `tools/openvino_models/`, and on Vulkan otherwise.

## Saved upscales

Finished upscales are kept in `cache_upscaled/`. If the game's texture or the model changes, a new one is made and the old one stays.

To use your own art, see [Use your own textures](../src_textures/README.md). For the technical details, see [ENGINE_NOTES.md](docs/ENGINE_NOTES.md).
