# Guide for agents

WOT G.I.M is a Windows-only Python 3.12 app that builds texture and shadow mods for World of Tanks EU. This page covers what you need before changing it. User docs are in [README.md](README.md).

The shell is PowerShell 5.1, so chain commands with `;`, not `&&`.

## Never do these

- **Never touch the user's real game from tests or experiments.** No `--stock`, uninstall or app actions. Use a fake game folder (`WOT_GAME_DIR`) and a scratch data folder (`WOT_GIM_DATA_DIR`).
- **Never use `--rebuild-cache` or delete PNGs in `cache_upscaled/`.** They take hours to make again.
- **Never close World of Tanks without asking.** Check if `WorldOfTanks.exe` is running before any EXE, proxy or apply step.
- **Never commit** `config.json`, `MOD/`, `*.wotmod`, `scratch/`, `cache_upscaled/`, `dist/`, `tools/`, `__pycache__/`, `.shadow-port/`, `installer/.cache/` or `installer/build/`. They're in `.gitignore`.

## Check your work

```powershell
python -m unittest discover -s tests -q -b   # all tests; -b hides build logs
python tools/quick_check.py                  # syntax, DOM IDs, tests and speed in one go
python unified/verify_unified.py             # reads the installed game state, changes nothing
python unified/web_gui.py --open             # run the app in a browser (--desktop for its own window)
python -B shadows/proxy/build_proxy.py       # after changing the proxy: build it and run its tests
```

`tools/` isn't in git, so `quick_check.py` only exists on the main development PC. `test_warm_api_status_latency_under_10ms` depends on machine speed and is known to fail by a millisecond or so.

## Where things are

[.agents/CODE_MAP.md](.agents/CODE_MAP.md) lists functions by file. Refresh it with `python tools/code_map.py`.

**`unified/`: the app**

| File | What it does |
|---|---|
| `unified_core.py` | Builds the core mod, plans and runs Apply to game, restores stock. Anything that writes to the game takes `mutation_lock()`. |
| `verify_unified.py` | Garage status and the Verify checks. |
| `web_gui.py`, `web/` | Local web server and API. `handler.py` has the routes, `game_art.py` reads tank names, tiers, classes, flags and class icons from the player's own game (nothing is copied into the repo), `jobs.py` runs builds, `config_api.py` checks settings, `hot_reload.py` powers the ↻ button. Changes need an `X-Session-Token`, and config saves need a `revision`. |
| `gui_static/` | The interface: `index.html`, `app.js`, `js/`, `comparison.js`. `js/apply.js` is the one pure function that says what the apply area shows, `js/tanks.js` is the one place for tank names, tiers, classes and the Add tank filters, and `js/shell.js` has the pages, Tools menu and apply views, and `js/settings_model.js` holds the pure parts of the Settings page (setup summary, dots, compute mode). **Read [unified/docs/GUI_DESIGN.md](unified/docs/GUI_DESIGN.md) first.** |
| `setup_assistant.py` | Checks the PC and installs tools, OpenVINO and models. Downloads are checked against known hashes. |
| `garage_sync/` | Small in-game script that exports the player's garage. |
| `replay_lab/` | Standalone replay Camera Studio (`wotgim_camera_studio.wotmod`) built by `package.py` and `store.py` for listing/opening `.wotreplay` files. `replay_lab/studio/` is the film window (`tabs.py` lays it out, `__init__.py` runs it): it runs in the game's Python 2.7, and `studio_art.py` draws its colours and letters when the package is built. The engine takes constants like `GUI.Simple.eHAnchor.LEFT`, not text, and ignores the colour of a box. |

**`textures/scripts/`: textures**

| File | What it does |
|---|---|
| `build_mod.py` | Upscales tanks and camouflages and packs them. |
| `attachment_textures.py` | The same for 3D attachments, with its own cache folder. |
| `wot_discovery.py` | Reads game packages, `config.json` defaults and target sizes. |
| `ov_upscaler.py`, `hw_compute.py` | OpenVINO upscaling and hardware detection. |
| `wot_common.py` | File formats: packed XML, DDS, `.wotmod`. |
| `app_paths.py`, `wot_locate.py` | Where our data lives, and where the game is. |

**`shadows/`: TankPort**

| File | What it does |
|---|---|
| `build.py`, `*_kernel.py`, `effect.py` | Shader patches. |
| `shadow_patcher_gui.py` | EXE patches, proxy settings and the standalone app. |
| `profile_transaction.py` | Snapshots and undo. |
| `proxy/` | The D3D11 proxy (C++, built with zig). |
| `trace_analyze.py` | Reads old frame captures (`.wtrc`), and finds shaders inside game files. |

**`frame_inspector/`: study a saved frame.** Read [AGENT_GUIDE.md](frame_inspector/AGENT_GUIDE.md) first.

| File | What it does |
|---|---|
| `frame.py` | The command-line tool. |
| `replay_side.py` | Runs inside RenderDoc's own Python 3.8, so it can't import the rest. |
| `shaders.py` | Names shaders, reads their code and writes templates. |
| `engine.py` | Where RenderDoc is. The app (Settings > Advanced) installs it into `tools/renderdoc/`. |

The **Frame Inspector** tab saves the frames: `unified/web/capture_session.py` loads RenderDoc through the proxy for one replay, then puts every file back. It's never loaded in normal play.

**`installer/`** builds the setup program and `VERSION` holds the version number.

## Where data lives

The data folder is the first of these that's set:

1. `WOT_GIM_DATA_DIR`
2. `data_dir` in `install.json` (installed copies)
3. the repo folder (running from source)

It holds `config.json`, `MOD/` and `cache_upscaled/`. Those last two, and the OpenVINO cache, can be links to another drive. So write temporary files next to their destination, or the final move may fail.

## Rules that are easy to break

- **`.wotmod` files must be uncompressed** (`ZIP_STORED`). The game can't read them otherwise.
- **Editing some files makes users rebuild.** The core mod's fingerprint includes `unified_core.py`, `wot_common.py`, `wot_discovery.py`, the in-game scripts and most shader code in `shadows/`. `_core_config_signature()` has the list. Don't make cosmetic edits there.
- **The AI models are fixed:** `4x-PBRify_UpscalerSPANV4` for colour, `4x-Normal-RG0-DXT5nm` for normals, `4xLSDIRCompactC3` for masks.
- **"Default" means no value.** A tank set to Default has no scale of its own in `config.json`, so it follows `defaults{}`. Never write the resolved number back.
- **Don't add `camo_textures` to the default config.** When it's missing, the built-in list is used.
- **Old configs must keep loading.** `normalize_shadows()` drops settings that no longer exist. An old `shadows.profile: "stock"` turns the EXE and proxy options off.
- **Godray and static-shadow byte tables** in `shadow_patcher_gui.py` are there only to restore EXEs patched by older versions.

## Supporting a new game version

1. Update the version in `shadows/build.py`.
2. Update the EXE hash and patch locations in `shadow_patcher_gui.py`.
3. Update the build check in `shadows/proxy/config.cpp`.
4. Update the stock shader fingerprints.
5. Build the proxy and run all tests.

## Read more when you need it

- [GUI design](unified/docs/GUI_DESIGN.md): before editing the interface
- [Engine notes](textures/docs/ENGINE_NOTES.md): how the game loads textures
- [Texture experiments](textures/docs/RDNA4_TEXTURE_EXPERIMENTS.md): mip splice, sampler sharing and streaming tests, and what still needs a live check
- [Streaming and frame pacing](textures/docs/STREAMING_FRAME_PACING.md): what loadrate and nolimits really do, and how to measure combat stutter
- [Frame Inspector guide](frame_inspector/AGENT_GUIDE.md): before guessing what the game draws, or to test a shader change
- [Frame findings](shadows/docs/TRACE_CAPTURES.md): what earlier frames showed
- [Graphics findings](shadows/docs/HANDOFF_capture_analysis.md): what was tried, and what's still open
- [Code and UX audit](.agents/skills/code-ux-audit/SKILL.md): a review to run on request or before a release
