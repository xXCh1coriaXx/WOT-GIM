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
| `--upscale-mode ai`, `light` or `fast` | Full AI, colour-only AI or local filtering without downloads. |
| `--profile enthusiast` or `midrange` | Texture memory budget: 16 GB cards, or 8–12 GB. |
| `--compute-mode auto`, `gpu` or `cpu` | Automatic with CPU fallback, DirectML only or CPU only. |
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

Full AI uses all three ONNX models. Light AI uses only SPAN for colour. Fast uses Lanczos with mild sharpening for colour. Both lighter modes resize masks without sharpening and normalize surface detail. Explicit size choices still apply.

For a source install on Windows x64 with Python 3.12, use `python -m pip install --require-hashes --only-binary=:all: -r requirements-directml.txt` before generating models. The DirectML wheel includes the CPU provider. Never install plain `onnxruntime` alongside it. Run `python -m textures.scripts.setup_models --verify` to build missing models under `tools/onnx_models/`.

## Saved upscales

Finished upscales are kept in `cache_upscaled/`. Matching legacy PNGs are reused without changing the original files. New AI keys include the ONNX weight hash.

To use your own art, see [Use your own textures](../src_textures/README.md). For the technical details, see [ENGINE_NOTES.md](docs/ENGINE_NOTES.md).
