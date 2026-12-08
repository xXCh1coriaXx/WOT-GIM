# TankPort: shadows, water and proxy

TankPort contains the shadow, water and graphics-tuning parts of WOT G.I.M. It can also run on its own. In WOT G.I.M you control everything from the **Shadows, Visuals & Proxy** tab, so you only need this page to use TankPort standalone or to work on it.

**Supported client: World of Tanks EU 2.4.2.1 #1011 (build 2672068).** The EXE patch and the shader packages are tied to this exact build. After a game update they stay off until a matching release is available.

## Profiles

Run `Launch_TankPort.bat`, pick a profile, choose options, and click Apply. Close the game first.

| Profile | What it does |
|---|---|
| **Universal** | Improved dynamic and tree shadows on every map and mode. By default it also extends shadow distances (300 m, trees 50 m), and adds longer godrays and sharper static (ASM) shadows. Water, terrain/texture rules, contact shadows, the D32 shadow atlas and streaming profiles are separate options. |
| **Replay Original** | For offline replays only: the larger atlas with bias and distance controls. |
| **Stock** | Puts the game back as it was: original EXE bytes and config files, and this project's packages and proxy removed. Other mods and your graphics settings are kept. |

Before changing anything, TankPort checks the client and looks for mods that would conflict. It also saves a snapshot, so **Restore Previous** can undo the last switch, even one that was interrupted. Snapshots live in `<game>\.shadow-port\2.4.2.1`.

### Options

- **D32 shadow atlas (2×, 3× or 4×, default 3×).** Higher-resolution, 32-bit shadow maps through the D3D11 proxy. Each main atlas texture takes 96, 216 or 384 MiB. If the GPU can't create that size, the proxy uses the largest scale it can and logs it.
- **Keep detailed shadows farther out.** Sharper shadows near the camera at the extended distance, with a 28 m camera-focus range instead of up to 12 m. The game can still pick a coarser level at some angles.
- **Contact shadows.** Soft shadows on live tanks only: hull, tracks and barrel.
- **Smooth combat streaming.** With Midrange or Enthusiast streaming, precache becomes `AUTO` and the load rate drops to 60. Textures may arrive a little later, but there's less stutter.
- **Streaming profiles.** Midrange and Enthusiast raise texture and geometry budgets in `streaming_config.xml` and `engine_config.xml`. Both files are backed up to `.bak` for an exact restore.

**Gun effects tip.** The newer muzzle flash and impact effects need **Increase effects contrast** turned on in the game's graphics settings. TankPort doesn't change that setting.

## Command line

Run from this folder:

```powershell
python -B shadow_patcher_gui.py --status
python -B shadow_patcher_gui.py --profile universal --with-water --with-visual --dry-run   # preview only
python -B shadow_patcher_gui.py --profile universal --with-universal-atlas --atlas-scale 3 --extend-shadow-detail --engine-config --streaming-profile enthusiast
python -B shadow_patcher_gui.py --profile stock
python -B shadow_patcher_gui.py --restore-previous
```

`--help` lists every option. When 4K tank packages are installed, Universal picks the `enthusiast` streaming profile automatically, unless you pass `--streaming-profile`.

## Checking it works in game

1. Apply with `--probe` added. A **3×3** checker near the crosshair means an improved dynamic shadow is drawing, and a **5×5** checker means an improved tree shadow. With contact shadows, a **2×2** or **4×4** checker appears near the top-left. Aim at sunlit ground.
2. If a marker is missing, look in `game.log` for the mounted package and `[eu-shadow-probe]` lines.
3. Apply again without `--probe` when done.

Good test spots: barrel shadows across the hull, thin shadows around tracks, and tree shadow edges while rotating the camera.

## Building (developers)

Needs Python 3.12 on Windows. Outputs go to `dist/`.

```powershell
python -B build.py                    # dist/zz_eu_dynamic_tank_shadows.wotmod (--probe, --with-ss-shadows variants)
python -B patch_water_effects.py      # water package
python -B patch_xml_optimizations.py  # dist/zz_eu_visual_optimizations.wotmod (terrain + streaming XML)
python -B proxy\build_proxy.py        # dist\proxy\d3d11.dll via zig c++, then WARP tests (--install, --uninstall)
```

- **Shader package:** patches dynamic receiver stages 1–16 and tree receiver stages 17–18. Every stage uses a 6×6-tap filter (a 5-texel box with bilinear weights at texel centres), so shadow edges stay smooth instead of stair-stepped when zoomed in. The build checks stock fingerprints, byte-exact restore, reflection bindings and Direct3D WARP shader creation.
- **Proxy build:** checks that all 51 exports match `System32\d3d11.dll`, then runs WARP tests for every atlas scale, the fallbacks and log rotation.

### Proxy settings (`<game>\win64\eu_shadow_proxy.ini`)

| Key | Default | Meaning |
|---|---:|---|
| `Profile` | `Replay` | Mode label set by TankPort (`Replay` or `Universal`) |
| `Enabled` | `1` | `0` = pass everything through untouched |
| `BinaryPatch` | `1` | Patch the EXE in memory. With `0`, memory stays stock; a patch already on disk is detected. |
| `AtlasScale` / `TreeAtlasScale` | `3` / `2` | Shadow atlas scale, 1–4 |
| `UpgradeDepth32` | `1` | Promote 16-bit shadow depth to 32-bit |
| `DepthBiasScale` | `-1.0` | Depth bias multiplier (`<0` = automatic `1/scale`, `1.0` = stock) |
| `FrontCullCasterVS` | empty | Hex FNV-1a-64 hashes of vertex-shader bytecode (list, up to 16). Draws using a matching VS are front-face culled in the shadow pass only; `RSGetState` still reports the game's state. Empty = off. Use `b3a74bec86f9cb71`, `be04eb514ea30424` for rigid tank casters (see `docs/TRACE_CAPTURES.md`) |
| `SlopeBiasScale` | `0.20` | Slope bias multiplier (`<0` = automatic, `1.0` = stock) |
| `CasterBiasScale` | `0.20` | Scales the shadow-caster bias during shadow passes |
| `CasterFixedBiasCancel` | `0.0001` | Cancels the game's fixed caster bias in the tank shaders |
| `DynamicShadowDistance` | `300.0` | Metres, 70–600 |
| `TreeShadowDistance` | `50.0` | Metres, 12–150 |
| `MaxFrameLatency` | `2` | Queued frames (`1` = lowest latency, `0` = stock, max 16). Works even with `Enabled=0`. |
| `VolumetricGodrays` | `1` | Godrays on High/Max, 150 m on Ultra |
| `AsmStaticShadows` / `UpgradeAsmDepth32` | `1` / `1` | Sharper static shadows / 32-bit depth for them |
| `WrapAllCallers` | `0` | `0` = only wrap `WorldOfTanks.exe` (not the browser or overlays) |
| `PCoresOnly` | `0` | Keep the game on performance cores (hybrid Intel CPUs) |
| `Trace` | `0` | Diagnostics. `1` = F10 captures one frame (draw list, shader hashes, bias, constant buffers, depth/RT dumps) to `win64\shadow_trace\`; read it with `trace_analyze.py`. With `Enabled=0`, or in the RU `Tanki.exe` (the only case where that exe is wrapped), the proxy only observes |
| `TraceDraws` | `8000` | Draws recorded per capture |
| `LogLevel` | `1` | `0` off, `1` info, `2` verbose. Log: `win64\eu_shadow_proxy.log`, rotated at 512 KB |

In Wargaming Safe Mode the proxy passes everything through.
