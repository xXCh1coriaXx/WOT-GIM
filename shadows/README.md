# TankPort for WoT EU

TankPort brings Lesta quality-of-life and visual changes to World of Tanks EU and adds graphics and streaming optimizations. This source targets **WoT EU 2.4.2.1 #1011**, client build **2672068**. The Universal package overrides the shared DX11 dynamic and tree shadow receivers across maps, tanks, and modes. A scene uses the revised filter when it selects a patched receiver. Other renderer paths and presets retain EU behavior. A game update needs a matching build and shader archives before the package can be rebuilt or applied.

## Profiles

Run `Launch_TankPort.bat` and close the game before applying a profile. TankPort checks the client, detects loose overrides and packages with overlapping resources, and saves a recovery snapshot before changing managed files. Existing launch shortcuts and package filenames still work.

Use **Visuals** for the shared visual ports and shadow/executable features (water, terrain & textures, live-vehicle contact shadows, volumetric godrays, ASM static shadows, and Universal distance/atlas options). Use **Engine** for CPU/I/O tuning, `MaxFrameLatency=1`, and 4K texture streaming/precache profiles across either active profile. **Offline replay** holds the proxy, atlas, bias, distance, and disk controls for Replay Original. Select the profile above the tabs before applying.

Universal ports the 18-stage dynamic + tree receiver filter and can add live-vehicle contact shadows (`id == 5`). Its distance option sets dynamic and tree shadow distances to 300 m and 50 m where the corresponding preset enables them, and volumetric godrays (150 m Ultra + High/Max unlock) and ASM static shadow upgrades can be toggled independently. On **Visuals**, enable **D32 shadow atlas** and choose **2×**, **3×**, or **4×**. The default is 3×. The proxy pairs the atlas with Replay Original’s dynamic caster correction, rasterizer bias settings, and 32-bit ASM static shadow promotion (`UpgradeAsmDepth32=1`). When the atlas option is off, Universal restores the stock caster bias. The local Lesta 1.47 shader also has engine inputs for a detailed shadow area and normal bias that the stock EU shader does not bind. Exact Lesta parity has not been verified.

**Keep detailed shadows farther out** is available with Universal's extended shadow distances. It keeps the near cascade tighter for close-up detail, moves the second split farther out, and extends the game's camera-target focus from a map-scaled cutoff of up to 12 m to 28 m. The first cascade can grow to cover the camera target plus 3 m while that boundary fits before the next cascade. The total draw distance (300 m) and selected atlas size stay the same; split lambdas are re-solved per distance so the first cascade boundary keeps its 240 m-tuned position. The game can still select a coarser cascade at some angles and distances.

| Profile | Rendering changes |
| --- | --- |
| **Universal** | Optimized 18-stage dynamic & tree shadows, extended shadow distances (300 m / 50 m), volumetric godrays, and ASM static shadow upgrades by default. The optional **D32 shadow atlas** supports 2×, 3×, and 4× with 32-bit ASM depth promotion and `MaxFrameLatency=1`. Shallow water effects, terrain & textures (with smart 4K `.wotmod` layering), live-vehicle contact shadows (`id == 5`), and streaming profiles (`stock` / `midrange` / `enthusiast`) are independent options. |
| **Replay Original** | Offline replay stack with the existing atlas, bias, distance, and disk controls, sharing **Visuals** (godrays, ASM static shadows, contact shadows, water, terrain/textures) and **Engine** (CPU/I/O, `MaxFrameLatency=1`, streaming profile). The default main atlas is 3× D32. Select 2× with D32 enabled for a test, which takes the main atlas from 216 MiB to 96 MiB per texture before driver overhead. |
| **Stock** | Restores the stock shadow executable bytes and reverses project `engine_config.xml` and `streaming_config.xml` edits from `.bak` backups. Removes this project's mod packages, proxy, and proxy INI. Other mods and the game's graphics preferences are preserved. |

**Preview Changes** shows files that would be added, updated, or removed and which texture rules would take precedence. **Restore Previous** returns the contents and presence of files changed during the last switch, while preserving loose texture rules edited outside TankPort. If a switch was interrupted, it first recovers the saved state from before that switch. Backups and rollback data for this update live under `.shadow-port/2.4.2.1` in the client. Restore Previous uses that build’s snapshot and skips obsolete TankPort proxies. The proxy passes Direct3D calls through in Wargaming Safe Mode. To compare with the stock renderer and stock game files, apply **Stock** before launching.

Preview and Apply can reuse validated water and non-probe shadow packages from `dist/cache` in the TankPort folder. Cache entries depend on the supported client build, the stock resource bytes, and the build source. TankPort checks the output hash and archive before reusing it. A missing, stale, or corrupt entry triggers a fresh build. An already matching Universal executable is checked against the full stock hash with its known patch bytes reversed during hashing.

Equivalent PowerShell commands from this folder:

```powershell
python -B shadow_patcher_gui.py --status
python -B shadow_patcher_gui.py --profile universal --with-visual --dry-run
python -B shadow_patcher_gui.py --profile universal --with-water --with-visual
python -B shadow_patcher_gui.py --profile universal --with-water --engine-config --streaming-profile enthusiast
python -B shadow_patcher_gui.py --profile universal --with-universal-atlas --with-godrays --with-asm-shadows
python -B shadow_patcher_gui.py --profile universal --with-universal-atlas --atlas-scale 3 --extend-shadow-detail --with-water --with-visual --engine-config --streaming-profile enthusiast --dry-run
python -B shadow_patcher_gui.py --profile universal --with-universal-atlas --with-water --with-visual --engine-config --streaming-profile enthusiast --frame-pacing --dry-run
python -B shadow_patcher_gui.py --profile universal --no-universal-shadow-patch --no-godrays --no-asm-shadows
python -B shadow_patcher_gui.py --profile replay --atlas-scale 2 --depth32 --low-latency
python -B shadow_patcher_gui.py --profile stock
python -B shadow_patcher_gui.py --restore-previous
```

In the CLI, Universal defaults to dynamic shadows, extended shadow distances, volumetric godrays, and ASM static shadow upgrades, and auto-selects the `enthusiast` streaming profile when `z_tank_4k_streaming.wotmod` or `*_4k.wotmod` is present (unless `--streaming-profile` is passed). The binary changes require a matching SHA-256 for the verified stock EU executable and apply to the shared paths across modes (`SHADOWS ONLY`, `CASTER ONLY`, `VISUALS ONLY`, or `PATCHED`). **Replay Original is for offline replays only.** The CLI aliases `--enable` and `--disable` select Replay Original and Stock.

With **Midrange** or **Enthusiast** selected, the **Smooth combat streaming** option on the Engine tab sets texture precache to `AUTO` and streaming `loadrate` to `60`. Enthusiast normally uses `120`. The option keeps the selected texture and geometry budgets and the profile's shadow settings. It can shift texture work toward battle loading and may slow texture arrival. The CLI uses `--frame-pacing` and `--no-frame-pacing` alongside your other profile options. Preview Changes shows both effective setting changes.

When another `.wotmod` package sorting before `zz_eu_visual_optimizations.wotmod` provides `res/system/data/texture_detail_levels.xml` (such as `z_tank_4k_streaming.wotmod`), TankPort layers its 5 `_LM`, `_(POS|ROT)_VAT`, and `_(GRAD|RAMP)` `<allowSplit>false</allowSplit>` rules on top of that package's rules. The resulting loose merge in `res_mods` is tracked by its SHA-256 digest. An older, untracked merge is recognized only if it exactly matches the merge TankPort would produce for the installed terrain package. If a third-party loose override or a later-sorting `.wotmod` takes precedence, TankPort applies **Terrain only** and keeps those texture rules. Conflicts with terrain, shadows, or water stop the switch before installation.

## Gun visuals on EU 2.4.2.0

On the tested EU 2.4.2.0 build, the newer muzzle flash and impact effects depended on the **Increase effects contrast** graphics option. In `%APPDATA%/Wargaming.net/WorldOfTanks/preferences.xml`, `INCREASE_EFFECTS_CONTRAST_ENABLED` uses `activeOption` value `1` for the newer effects. The client still checks whether the battle supports them. Close the game before changing the preference. TankPort profiles and their rollback do not change account graphics preferences.

## Build artifacts and shader behavior

Build with Python 3.12 on Windows. `--client` selects another installation of the same supported build. These commands generate artifacts in `dist`.

```powershell
python -B build.py
python -B build.py --probe
python -B build.py --with-ss-shadows
python -B build.py --probe --with-ss-shadows
python -B patch_water_effects.py
python -B patch_xml_optimizations.py
```

- The main package is `dist/zz_eu_dynamic_tank_shadows.wotmod`. It patches dynamic receiver stages 1–16 and tree receiver stages 17–18 (`treeDepthAtlas` `t1`, `[0, 1]` UV clamp) in both `.10` and `.11`. The compact variants use five comparison taps per cascade, and detailed variants use nine weighted taps and smoothstep. Conditional two-cascade blending can run the filter twice. Atlas width scales the kernel footprint via runtime `resinfo`, and EU supplies the caster geometry, receiver position, cascade selection, tile bounds, and distance fade.
- The build omits the previous zero-strength receiver normal-bias instructions. It preserves the generated filter sample counts and validates stock fingerprints, byte-for-byte stage restoration, reflection bindings, and Direct3D WARP shader creation. [Direct3D shader validation](https://learn.microsoft.com/en-us/windows/win32/api/d3d11/nf-d3d11-id3d11device-createpixelshader)
- `--with-ss-shadows` adds the 12-step contact pass (slope-scaled bias, soft occlusion, distance/edge fades; noise only in the TAA-jittered stages) gated strictly on the 5-bit G-buffer `dynamicObject == true` live-vehicle material ID (`id == 5`, covering `PBS_tank*`, `PBS_wheel_skinned*`, `PBS_tank_tracks*`, `PBS_flag_skinned*`, and `PBS_ext_skinned*`, while excluding `id == 4` static props/wrecks). Contact builds go in `dist/contact`, and probe builds go in `dist/probe` or `dist/probe/contact`. Only one shadow package variant is installed at a time.
- `build.py --install` applies Universal while retaining currently installed optional port, godrays, ASM, low-latency, and streaming selections. Use the patcher to choose a different combination if those selections conflict.
- `dist/zz_eu_visual_optimizations.wotmod` updates `terrain2.xml` (`blendGlobalThreshold` → `1.0`) and layers `texture_detail_levels.xml` non-split rules over earlier `.wotmod` packages. The `midrange` and `enthusiast` streaming profiles tune `res/streaming_config.xml` (stripping `minScale` caps and raising `nolimits`, `loadrate`, and tank/content texture & geometry budgets) and `res/engine_config.xml` (precache defaults to `OFF`, `maxDetailDistance=150`, `streamCacheSizeKB=131072`, `renderer/streaming/*=1`), with `.bak` backups for exact restoration.
- The water package restores shallow-water wakes, displacement, and foam for non-player vehicles using the shared track-effect definitions. Neither package replaces the combat VFX introduced in EU 2.4. When comparing combat effects, check the in-game Effects settings and compare third-person with sniper view, where aiming visibility can reduce the effect around the reticle. [Wargaming VFX overview](https://worldoftanks.eu/en/news/general-news/2-4-upgraded-vfx-sfx/)

## In-game checklist

1. Apply Universal and compare a Standard Battle replay with a Steel Hunter replay. Check barrel shadows across the hull, thin shadows around tracks, and tree shadow edges while rotating the camera. Sample tracked and wheeled vehicles, variants, and maps with different lighting or water. A shared resource path alone cannot verify every map and vehicle combination.
2. If a scene looks unchanged, run `python -B shadow_patcher_gui.py --profile universal --probe`, adding your optional port flags as needed. Near the crosshair, a **3×3** checker marks an optimized dynamic receiver and a **5×5** checker marks an optimized tree receiver (stages 17–18). Aim at sunlit ground if the marker falls on sky or UI.
3. If testing opt-in contact shadows, add `--with-ss-shadows`. A small **2×2** or **4×4** checker near the top-left marks the contact pass.
4. Check `game.log` for the mounted package and `[eu-shadow-probe]` resource fingerprints if a marker is absent. Mounting and resource fingerprints confirm loading. The markers indicate which passes actually ran. Reapply Universal without `--probe` after testing.

## Offline replay proxy reference

The proxy can scale the dynamic and tree shadow atlases, promote supported R16 depth textures (dynamic, tree, and ASM static shadow atlases) to D32, adjust matching viewports, scissors, and caster bias, and cap `MaxFrameLatency`. It also detects on-disk Patch A when `BinaryPatch=0` and rotates `eu_shadow_proxy.log` on startup once it reaches 512 KB. Use the profiles above for a coordinated switch. The standalone commands below are for proxy development.

The main 2×, 3×, and 4× D32 atlases use 96, 216, and 384 MiB per texture before driver overhead. When a requested atlas exceeds the Direct3D feature level’s texture limit, the proxy uses the largest supported integer scale and logs the effective scale. For example, the main atlas uses 2× D32 when 3× D32 is requested on a feature-level 10 device. [Direct3D feature-level limits](https://learn.microsoft.com/en-us/windows/win32/direct3d11/overviews-direct3d-11-devices-downlevel-intro)

### Build, test, and install

```powershell
python -B proxy\build_proxy.py
python -B proxy\build_proxy.py --install
python -B proxy\build_proxy.py --uninstall
```

- `python -B proxy\build_proxy.py` compiles `dist\proxy\d3d11.dll` and `dist\proxy\test_proxy.exe` via `zig c++`, verifies all 51 exports match `System32\d3d11.dll` with zero `d3d11.dll` or MinGW runtime DLL imports, and runs automated Direct3D WARP tests (2×, 3×, and 4× D32, 2× without D32, 2× with D32 but stock ASM depth, proxy disabled, feature-level fallback, and log rotation). Pass `--skip-tests` to skip WARP tests, or `--client <path>` for a custom EU client directory.
- `--install` copies `d3d11.dll` and `eu_shadow_proxy.ini` into `<client>\win64\` (pass `--overwrite-ini` to replace an existing `.ini`).
- `--uninstall` removes `win64\d3d11.dll`, `win64\eu_shadow_proxy.ini`, and `win64\eu_shadow_proxy.log`.

### Configuration (`win64\eu_shadow_proxy.ini`)

| Key | Default | Description |
| --- | ---: | --- |
| `Profile` | `Replay` | `Replay` or `Universal` mode label synced by TankPort |
| `Enabled` | `1` | `1` enables atlas scaling; `0` acts as a clean passthrough |
| `BinaryPatch` | `1` | `1` applies in-memory `WorldOfTanks.exe` shadow patches; `0` leaves memory stock (auto-detecting on-disk Patch A) |
| `AtlasScale` | `3` | Main shadow atlas scale (`1`–`4`; e.g. `2` = `4096×6144`, `3` = `6144×9216`, `4` = `8192×12288`) |
| `TreeAtlasScale` | `2` | Tree shadow atlas scale (`1`–`4`) |
| `UpgradeDepth32` | `1` | `1` promotes `R16_TYPELESS` → `R32_TYPELESS`, `D16_UNORM` → `D32_FLOAT`, `R16_UNORM` → `R32_FLOAT`; `0` keeps stock format |
| `DepthBiasScale` | `-1.0` | `DepthBias` multiplier (`< 0.0` = automatic `1.0 / scale`, `0.0` = literal zero, `1.0` = stock) |
| `SlopeBiasScale` | `0.20` | `SlopeScaledDepthBias` multiplier (`< 0.0` = automatic `0.5 / scale` when D32 upgraded else `1.0 / scale`, `0.0` = literal zero, `0.10..0.35` = tight tuning, `1.0` = stock) |
| `CasterBiasScale` | `0.20` | Scale factor applied to `PerView` `cb1[71].x` (`g_shadowAlgoParams.x`) during shadow passes |
| `CasterFixedBiasCancel` | `0.0001` | Subtracts EU's hardcoded `+0.000100` (`60 mm`) clip-space vertex-shader bias in `PBS_tank*.10.dx11.fxo` |
| `DynamicShadowDistance` | `300.0` | Dynamic shadow max view distance in meters (`70.0`–`600.0`) |
| `TreeShadowDistance` | `50.0` | Tree dynamic shadow max distance in meters (`12.0`–`150.0`) |
| `MaxFrameLatency` | `2` | DXGI maximum queued frames (`1` = lowest input latency, `0` = stock). Applies whenever `> 0`, including `Enabled=0` (latency only, device not wrapped). Negative values count as `0`; maximum `16` |
| `VolumetricGodrays` | `1` | `1` unlocks godrays on High/Max & extends Ultra to 150 m; `0` keeps stock |
| `AsmStaticShadows` | `1` | `1` enables ASM static shadow upgrade; `0` keeps stock |
| `UpgradeAsmDepth32` | `1` | `1` promotes ASM static shadow atlas (`4096/6144/8192 × 4096`) to D32 at 1× scale when `UpgradeDepth32=1` |
| `WrapAllCallers` | `0` | `0` wraps only `WorldOfTanks.exe` callers (skip CEF/overlays); `1` wraps all |
| `PCoresOnly` | `0` | Narrows the existing process mask to allowed P-cores on a supported single-group hybrid client. It can run with graphics wrapping disabled. |
| `LogLevel` | `1` | `0` off, `1` info, `2` verbose; writes to `win64\eu_shadow_proxy.log` (rotated at 512 KB on startup) |
