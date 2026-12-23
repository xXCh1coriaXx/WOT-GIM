# TankPort: shadows, water and proxy

TankPort is the part of WOT G.I.M that improves shadows and water. **In the app, you control it from the Graphics tab, so you don't need this page.** It's here if you want to run TankPort by itself or work on its code.

> Works only with **World of Tanks EU 2.4.2.2 #1018**. After a game update, wait for a new version of the mod.

## Run it by itself

Close the game, run `Launch_TankPort.bat`, pick a profile and click **Apply Profile**.

| Profile | What it does |
|---|---|
| **Universal** | Better shadows everywhere. This is the one for normal play. |
| **Replay Original** | Extra shadow controls, for watching offline replays only. |
| **Stock** | Puts the game back to normal. Your other mods and settings stay. |

Changed your mind? **Restore Previous** undoes the last change, even if it was interrupted.

### Options

- **Executable shadows:** tank and dynamic object shadows reach 600 m (trees stay at stock 12 m). Both camera paths use fixed cascade weights to prevent reversed splits in wide views. Apply again to update older installations.
- **Keep detailed shadows farther out:** sharper shadows at a distance.
- **D32 shadow atlas (2Ã—, 3Ã— or 4Ã—):** higher-resolution shadows. Each step needs more video memory: 96, 216 or 384 MiB per shadow map. If your card can't do it, a smaller size is used.
- **4K texture streaming:** gives big textures more memory. **Midrange** for 8 GB cards, **Enthusiast** for 16 GB.

**Tip:** to see the newer muzzle flashes and impacts, turn on **Increase effects contrast** in the game's own graphics settings.

## Command line

Run these from this folder:

```powershell
python -B shadow_patcher_gui.py --status
python -B shadow_patcher_gui.py --profile universal --with-water --with-visual --dry-run   # preview, changes nothing
python -B shadow_patcher_gui.py --profile universal --with-universal-atlas --atlas-scale 3 --extend-shadow-detail
python -B shadow_patcher_gui.py --profile stock
python -B shadow_patcher_gui.py --restore-previous
```

`--help` shows every option.

## Check that it works

1. Apply again with `--probe`, start a battle and aim at sunlit ground.
2. A **3Ã—3** checker near the crosshair means tank shadows work, and **5Ã—5** means tree shadows work.
3. No checker? Look for `[eu-shadow-probe]` in `game.log`.
4. Apply once more without `--probe` to remove the checkers.

## For developers

You need Python 3.12 on Windows, plus zig for the proxy. Run these from the repository root. Results go to `shadows/dist/`.

```powershell
python -B -m shadows.build                      # shadow shaders (--probe)
python -B -m shadows.patch_water_effects        # water
python -B -m shadows.patch_xml_optimizations    # terrain blending
python -B shadows\proxy\build_proxy.py          # d3d11.dll, then its tests (--install, --uninstall)
```

- The shader build refuses to run on shaders it doesn't recognise, and checks every result with Direct3D.
- Tank shadows use four filtered reads for a 4×4 footprint. Magnified edges gain contrast gradually without a hard cutoff on faint shadows. The nearest two maps blend over 2 m. All transitions ease in and out, including the final fade at the configured range. Tree stages stay stock. See [capture results](docs/FINDINGS.md).
- **Graphics â†’ Reflections** selects the SSR override (`std_effects/ssr.10`). The standalone builder includes it by default. Ambient occlusion uses the game's shaders.
- `ssr.hlsl` traces up to 16 steps and fades near the screen border. `ssr_resolve.hlsl` sharpens high-confidence reflections using the existing neighbouring samples. See [measurements and limitations](docs/FINDINGS.md).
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
| `AtlasScale`, `TreeAtlasScale` | `3`, `1` | Shadow resolution, 1â€“4 |
| `SceneryDistanceDetail` | `0` | `1` keeps scenery shadows sharp further out: wider sharp area, detail stays fine further out, about 340 MB more video memory, sharp out to about 320 m |
| `UpgradeDepth32` | `1` | Use 32-bit shadow depth instead of 16-bit |
| `DynamicShadowDistance` | `600.0` | Tank shadow distance, 70â€“600 m |
| `TreeShadowDistance` | `12.0` | Tree shadow distance, 12â€“150 m |
| `DepthBiasScale` | `-1.0` | Shadow depth bias. Below `0` is automatic, `1.0` is stock. |
| `SlopeBiasScale` | `0.20` | Shadow slope bias. Below `0` is automatic, `1.0` is stock. |
| `CasterBiasScale` | `0.20` | Scales the bias the game adds to shadow casters |
| `CasterFixedBiasCancel` | `0.0001` | Cancels the fixed bias in the tank shaders |
| `FrontCullCasterVS` | empty | Tank shaders that cast shadows from their back faces, as a list of up to 16 hashes. Recommended: `b3a74bec86f9cb71, be04eb514ea30424`. Why: [FINDINGS.md](docs/FINDINGS.md). |
| `ZoomFrontCullCasterVS` | wrecks | Like `FrontCullCasterVS`, but only while zoomed, faded in over 0.35 s. Default `bf57233d44d36595, fd9597e734c15dae` (dead tanks); empty turns it off. Needs `SniperShadowFocus`. |
| `WrapAllCallers` | `0` | `1` also affects the in-game browser and overlays |
| `LogLevel` | `1` | `0` off, `1` normal, `2` detailed. The log is `win64\eu_shadow_proxy.log`. |
