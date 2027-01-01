# TankPort: shadows, water and proxy

TankPort is the part of WOT G.I.M that improves shadows and water. **You control it from the app's Graphics tab, so you don't need this page.** It's here if you want to work on its code.

> Works only with **World of Tanks EU 2.4.2.2 #1018**. After a game update, wait for a new version of the mod.

## For developers

You need Python 3.12 on Windows, plus zig for the proxy. Run these from the repository root. Results go to `shadows/dist/`.

```powershell
python -B -m shadows.build                      # shadow shaders (--probe)
python -B -m shadows.patch_water_effects        # water
python -B -m shadows.patch_xml_optimizations    # terrain blending
python -B shadows\proxy\build_proxy.py          # d3d11.dll, then its tests (--install, --uninstall)
```

- The shader build refuses to run on shaders it doesn't recognise, and checks every result with Direct3D.
- Tank shadows use four filtered reads for a 4×4 footprint. Magnified edges gain contrast gradually without a hard cutoff on faint shadows. The nearest map blends into the next over 15% of its half-size, between 0.25 and 8 m. All transitions ease in and out, including the final fade at the configured range. Tree stages stay stock. See [capture results](docs/FINDINGS.md).
- **Graphics → Reflections** turns on **SSR v3.5** in the Direct3D proxy (water + glossy ice reflections, fused mip filters, and receiver-assisted water recovery). Its parts can be switched separately, and one of them replaces the water surface shader. Ambient occlusion uses the game's shaders.
- The vehicle, tree and particle shadow passes the game runs at high quality come from `shadow_resolve.hlsl`: same picture, 18-40% less GPU time each. They need Direct3D 11 hardware too.
- Scenery shadows are written in HLSL (`asm_soft.hlsl`) and compiled with the Direct3D compiler in Windows. They need Direct3D 11 hardware. The app builds them with the core mod; `build.py` doesn't.
- The proxy build checks that all 51 functions of the real `d3d11.dll` are there, then tests every atlas size.
- Undo snapshots are in `<game>\.shadow-port\2.4.2.2`.

### Proxy settings

The file is `<game>\win64\eu_shadow_proxy.ini`. The app writes it for you, so you rarely need to touch it. In Wargaming's Safe Mode the proxy does nothing.

| Setting | Default | What it does |
|---|---:|---|
| `Profile` | `Replay` | Which TankPort profile wrote the file |
| `Enabled` | `1` | `0` turns the proxy off |
| `BinaryPatch` | `1` | Patch the game in memory at startup. The app patches the EXE file instead and sets this to `0`. |
| `AtlasScale`, `TreeAtlasScale` | `3`, `1` | Shadow resolution, 1–4 |
| `SceneryDistanceDetail` | `0` | `1` keeps scenery shadows sharp further out: wider sharp area, detail stays fine further out, about 340 MB more video memory, sharp out to about 320 m |
| `UpgradeDepth32` | `1` | Use 32-bit shadow depth instead of 16-bit |
| `DynamicShadowDistance` | `600.0` | Tank shadow distance, 70–600 m |
| `TreeShadowDistance` | `12.0` | Tree shadow distance, 12–150 m |
| `DepthBiasScale` | `-1.0` | Shadow depth bias. Below `0` is automatic, `1.0` is stock. |
| `SlopeBiasScale` | `0.20` | Shadow slope bias. Below `0` is automatic, `1.0` is stock. |
| `CasterBiasScale` | `0.20` | Scales the bias the game adds to shadow casters |
| `CasterFixedBiasCancel` | `0.0001` | Cancels the fixed bias in the tank shaders |
| `FrontCullCasterVS` | empty | Tank shaders that cast shadows from their back faces, as a list of up to 16 hashes. Recommended: `b3a74bec86f9cb71, be04eb514ea30424`. Why: [FINDINGS.md](docs/FINDINGS.md). |
| `ZoomFrontCullCasterVS` | wrecks | Like `FrontCullCasterVS`, but only while zoomed, faded in over 0.35 s. Default `bf57233d44d36595, fd9597e734c15dae` (dead tanks); empty turns it off. Needs `SniperShadowFocus`. |
| `SniperShadowFocus` | `1` | Moves the sharp shadow area to where you aim while zoomed, and onto a tank right in front of a wide camera |
| `OwnTankSSS` | `0` | `1` adds fine contact shadows on your own tank, and stronger ones on every close tank while a replay plays |
| `TrackMud` | `0` | `1` draws 3D mud, grass, sand, stones and snow on tracks and wheels. Needs `eu_shadow_track_mud.bin`, which Apply makes from the game's ground textures, and the game script in the core package. |
| `TrackBlur`, `TrackBlurStrength` | `0`, `5` | `1` blurs moving tracks, wheels and their mud, nothing else. Strength goes from 1 to 10: how long the shutter stays open, in tenths of 1/80 s. See [TRACK_BLUR.md](docs/TRACK_BLUR.md). |
| `SpreadBoneUploads` | `0` | Experimental. `1` sends the vehicles' bones through 8 copies of the game's buffer in turn, so that the graphics driver waits less in big battles. Same picture. A newer Direct3D interface asked for on another thread is refused until the drawing thread next binds a constant buffer. In the app: **Smoother tank animation uploads**. |
| `LosslessGpuOpt` | `1` | Same picture for less GPU work: skips passes with nothing to draw and texture reads that cannot matter |
| `FastTAA`, `TAASharpness` | `0`, `0` | `1` replaces the game's TAA with TAA V8. Sharpness goes from 0 to 10. NVIDIA cards get their own version of the main shader; the log then says `Shader kFastTaaResolveCs: NVIDIA version`. |
| `TAAJitter` | `4` | Camera positions Fast TAA averages. `16` gives finer still images; check other effects for flicker. |
| `SSRv34` | `0` | `1` turns on SSR v3.5 reflections (water + glossy ice, fused mip filters, receiver-assisted water recovery). |
| `SSRSurfaces`, `SSRWaterRec` | `1`, `1` | Parts of SSR v3.5: ice and glossy surfaces, water recovery. `0` runs the game's own pass for that part. |
| `WaterSurfaceShader` | `0` | `1` replaces the game's water surface shaders with `water_surface.hlsl`. Needs `SSRv34=1`. |
| `WaterWakes` | `0` | `1` adds the new wake and foam around tanks to it. Needs `WaterSurfaceShader=1`. |
| `WrapAllCallers` | `0` | `1` also affects the in-game browser and overlays |
| `LogLevel` | `1` | `0` off, `1` normal, `2` detailed. The log is `win64\eu_shadow_proxy.log`. |

### CPU optimizer settings

The file is `<game>\win64\wot_cpu_opt.ini`, next to `version.dll`. The app writes it. An on/off setting is on only for `1`, `true` or `yes`. In Safe Mode (`-safe`) the optimizer does nothing.

| Setting | Shipped | What it does |
|---|---:|---|
| `Enabled` | `1` | `0` turns the optimizer off |
| `LogLevel` | `1` | `0` turns its log off |
| `RecordFrames` | `0` | `1` records frame times |
| `Profile` | `0` | `1` runs the spike profiler |
| `SpikeThresholdMs` | `8.5` | Length from which the profiler keeps a frame, 1 to 100 ms |
| `ProfileStartMs` | `0` | Start sampling this far into a frame. `0` starts at `SpikeThresholdMs`. |
| `ProfileFromFrame` | `4500` | Ignore frames before this one. The default skips loading and most of the countdown. |
| `TimerRes05ms`, `DisableEcoQoS` | `1` | 0.5 ms timer, no Windows power throttling |
| `ProcessPriority`, `ThreadPriority`, `Mmcss` | `auto` | Above-normal process and thread priority and the Windows Games class. `0` off; for the last two also `main` or `render` for one thread. |
| `PinMainRender`, `PinTbbWorkers` | `auto` | Keep these threads on performance cores. `auto` is on only for processors with efficiency cores. |
| `TbbOptimize`, `TbbThreads` | `1`, `4` | The game's worker threads, counting the main one. `0` picks by core count. |
| `TbbSpin`, `TbbWorkerPriority` | `auto` | Longer worker spin before sleeping (on), worker priority (normal) |
| `ProfileEveryMs` | `0` | Above `0`, with `Profile=1`, samples every frame for `scripts/dev/cpu_profile.py` |
| `PythonGcOpt`, `PythonEnterOpt` | `1` | Less Python work in battle and when a tank appears |
| `MarkerIdleOpt`, `MarkerHealthOpt` | `1` | Skips marker redraws that change nothing |
| `UiPaceOpt` | `1` | Lets HUD animations wait in heavy frames |
| `UiHiddenOpt` | `1` | Updates hidden HUD panels only when they are shown |
| `PipelineHashOpt` | `0` | Experimental. Remembers the hashes the game computes for every draw it records. In the app: **Faster render-state lookup** |
