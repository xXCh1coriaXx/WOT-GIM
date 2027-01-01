<div align="center">

<img src="docs/images/logo.svg" alt="WOT G.I.M logo" width="84" height="84" />

# WOT G.I.M

**Sharper tanks, better shadows and smoother frames for World of Tanks (EU)**

<p>
  <a href="https://github.com/xXCh1coriaXx/WOT-GIM/releases"><img alt="Version" src="https://img.shields.io/badge/version-2.0.0--beta.5-fa8337?style=flat-square&labelColor=1d1e20" /></a>
  <img alt="World of Tanks EU 2.4.2.2 #1018" src="https://img.shields.io/badge/WoT_EU-2.4.2.2_%231018-e9e2bf?style=flat-square&labelColor=1d1e20" />
  <img alt="Windows 10 / 11 64-bit" src="https://img.shields.io/badge/platform-Windows_10%2F11_64--bit-5294e2?style=flat-square&labelColor=1d1e20" />
  <a href="https://github.com/xXCh1coriaXx/WOT-GIM/actions/workflows/check.yml"><img alt="CI status" src="https://img.shields.io/github/actions/workflow/status/xXCh1coriaXx/WOT-GIM/check.yml?branch=main&style=flat-square&label=CI&labelColor=1d1e20" /></a>
  <a href="LICENSE"><img alt="MIT License" src="https://img.shields.io/badge/license-MIT-b1cc83?style=flat-square&labelColor=1d1e20" /></a>
  <a href="https://ko-fi.com/xxch1coriaxx"><img alt="Support on Ko-fi" src="https://img.shields.io/badge/support-Ko--fi-ff5e5b?style=flat-square&logo=ko-fi&logoColor=white&labelColor=1d1e20" /></a>
</p>

### [⬇️ Download](https://github.com/xXCh1coriaXx/WOT-GIM/releases) &nbsp;·&nbsp; [📖 Picture guide](docs/GUIDE.md) &nbsp;·&nbsp; [☕ Support on Ko-fi](https://ko-fi.com/xxch1coriaxx)

<img src="docs/images/garage.jpg" alt="WOT G.I.M Garage showing 23 upscaled tanks" width="100%" />

</div>

## What it does

- **Tank textures:** makes the tanks you pick 2× to 4× sharper, up to 8K, with their camouflages and 3D attachments.
- **Graphics:** better shadows, reflections, water and anti-aliasing. You choose what to turn on.
- **Performance:** a CPU optimizer that reduces stutter, and faster graphics code. Replays on an Intel Core i7-10750H with an RTX 2070 had 11 to 28% higher 1% lows than the stock game, mostly from the CPU optimizer ([results](docs/PERFORMANCE.md)).
- **Replays:** Camera Studio with free camera, slow motion and film looks.

Everything is built on your PC from your own game files, and one button removes it all.

### Two editions

| | WOT G.I.M | WOT G.I.M Lite |
|---|---|---|
| Graphics, performance and replays | Yes | Yes |
| Garage, sharper tank textures, camouflages and 3D attachments | Yes | No |
| Installer | `WOT-GIM-Setup-<version>.exe` | `WOT-GIM-Lite-Setup-<version>.exe` |
| Extra downloads and disk space | AI files, about 20 GB free | No AI files, little space |

Both share your graphics settings, so you can switch at any time. Use one at a time: the last **Apply to game** wins. [More about Lite](docs/GUIDE.md#wot-gim-lite)

## Before and after

<img src="docs/images/compare-texture.jpg" alt="E 50 Ausf. M hull: original 2K game texture beside the WOT G.I.M 4x 8K upscale" width="100%" />
<sub>Tank texture: original 2K and upscaled 8K, zoomed in.</sub>

<img src="docs/images/compare-shadows-super-pershing.jpg" alt="A Super Pershing on Airfield, stock game and with WOT G.I.M: with the mod the wheels and tracks sit in shadow and the shadow edges are clearer" width="100%" />
<sub>Shadows on Airfield: a Super Pershing in two runs of the same replay, a moment apart, with 3× shadow detail and the full graphics pack on.</sub>

<img src="docs/images/compare-ssr-v35.jpg" alt="Water on Cliff: stock beside WOT G.I.M reflections with finer waves and sharper foam" width="100%" />
<sub>Water on Cliff: rendered offline from a captured frame. The new water surface is off by default.</sub>

## Frame rate

Replays on two PCs, game 2.4.2.2, average, 1% low and 0.1% low FPS. Your numbers will differ. More runs: [performance results](docs/PERFORMANCE.md).

### Desktop: RX 9070 XT, Core Ultra 5 250K Plus, 1440p

<img src="docs/images/fps-vanilla-vs-full.png" alt="Desktop, vanilla against the full mod: average 246 and 249 FPS, 1% low 132 and 150, 0.1% low 76 and 107" width="100%" />
<img src="docs/images/fps-vanilla-vs-cpu.png" alt="Desktop, vanilla against the CPU optimizer only: average 246 and 257 FPS, 1% low 132 and 157, 0.1% low 76 and 102" width="100%" />

### Laptop: RTX 2070, Core i7-10750H, 1080p

<img src="docs/images/fps-laptop-vanilla-vs-full.png" alt="Laptop, vanilla against the full mod: average 142 and 147 FPS, 1% low 74 and 83, 0.1% low 44 and 53" width="100%" />
<img src="docs/images/fps-laptop-vanilla-vs-cpu.png" alt="Laptop, vanilla against the CPU optimizer only: average 141 and 144 FPS, 1% low 71 and 84, 0.1% low 41 and 53" width="100%" />

## Quick start

**New here? Follow the [picture guide](docs/GUIDE.md).** It shows every click.

1. [Download](https://github.com/xXCh1coriaXx/WOT-GIM/releases) and run the installer.
2. Open the app, check your game folder and press **Install what's missing**.
3. Add a tank, close World of Tanks and press **Apply to game**.
4. In the game, set **Texture Quality** to **Maximum**.

You need Windows 10 or 11 (64-bit), World of Tanks EU and about 20 GB of free space (Lite needs far less). Game version 2.4.3 is not supported yet.

## Is it allowed?

> [!WARNING]
> Textures, camouflages and Camera Studio are normal mod packages. Camera Studio works in replays only.
> Options marked **Game program** change `WorldOfTanks.exe` or load extra DLLs (`d3d11.dll`, `version.dll`). That goes **beyond what Wargaming allows for mods**, so use them at your own risk. Antivirus programs may also warn about these unsigned files.

## Graphics options

<details>
<summary><strong>Show every option</strong></summary>

| Option | What it does | Type |
|---|---|---|
| <!--opt:dynamic_shadows-->**Improved shadow filtering** | Smoother tank and tree shadow edges | Mod |
| <!--opt:soft_scenery_shadows-->**Realistic soft shadows** | Building shadows soften with distance. Needs Shadow Quality on Maximum | Mod |
| <!--opt:water_effects-->**Water trails for every tank** | All tracked tanks leave wakes, not just yours, and wet hulls take longer to dry | Mod |
| <!--opt:terrain_visuals-->**Smoother ground blending** | Softer changes between ground textures | Mod |
| <!--opt:universal_atlas-->**High-resolution shadows** | 2× to 4× shadow detail. Start with 3× | Game program |
| <!--opt:exe_shadow_patch-->**Longer shadow distance** | Tank shadows up to 600 m | Game program |
| <!--opt:extend_shadow_detail-->**Sharper distant shadows** | Needs Longer shadow distance | Game program |
| <!--opt:sniper_shadow_focus-->**Adaptive sniper shadows** | Sharper shadows where you aim ¹ | Game program |
| <!--opt:screen_space_reflections-->**Better reflections** | Cleaner reflections on ice, glossy surfaces and water ¹ | Game program |
| <!--opt:cpu_opt-->**CPU & frame-time optimizer** | Less stutter. On by default | Game program |
| <!--opt:sharp_scenery_shadows-->**Extended scenery detail** | Detailed building shadows farther away, about 340 MB more video memory ¹ | Game program, experimental |
| <!--opt:own_tank_sss-->**Crisp own-tank shadows** | Fine shadows on your own tank ¹ | Game program, experimental |
| <!--opt:track_mud-->**3D mud and snow on tracks** | Tracks start clean and pick up soil, grass, sand, stones or snow from the ground ¹ | Game program, experimental |
| <!--opt:track_blur-->**Track motion blur** | Moving tracks and wheels blur like on film, everything else stays sharp ¹ | Game program, experimental |
| <!--opt:particle_optimization-->**Particle optimization V3** | Cheaper smoke and fire | Mod, experimental |
| <!--opt:wet_tank_shading-->**Realistic wet tanks** | Dark, soaked armor after water, a film of water that breaks into streams and drops, and glistening tracks | Mod, experimental |
| <!--opt:water_wakes-->**New wake and foam** | Tanks in water leave ripples, white broken froth and muddy water ² | Game program, experimental |
| <!--opt:fast_taa-->**TAA V8** | Faster anti-aliasing with adjustable sharpening ¹ | Game program, experimental |
| <!--opt:spread_bone_uploads-->**Smoother tank animation uploads** | Can reduce stutter in big fights on some graphics cards ¹ | Game program, experimental |
| <!--opt:pipeline_hash_opt-->**Faster render-state lookup** | Less repeated processor work. Needs CPU & frame-time optimizer | Game program, experimental |

¹ Needs High-resolution shadows. ² Needs Enhanced water surface, waves & foam.

</details>

## FAQ

<details>
<summary><strong>How do I update from an earlier beta?</strong></summary>

Close World of Tanks, quit the app from its tray icon and run the new installer. Keep your data folder, then press **Apply to game**.

</details>

<details>
<summary><strong>The game was updated. What now?</strong></summary>

Close World of Tanks, open the app and press **Apply to game**. Options that don't support the new version pause on their own.

</details>

<details>
<summary><strong>How do I remove it?</strong></summary>

Close World of Tanks and quit the app from its tray icon. Then uninstall it in **Windows Settings → Apps**. The original game files come back, and your data folder stays. To clean only the game, use **Graphics → Remove everything from the game**.

</details>

<details>
<summary><strong>World of Tanks isn't found</strong></summary>

In **Settings → Game**, press **Find it**, or **Change…** and pick the folder that contains `version.xml`.

</details>

<details>
<summary><strong>"File is in use" during Apply</strong></summary>

Close World of Tanks and Wargaming Game Center, then press **Try again**.

</details>

<details>
<summary><strong>Textures don't look sharper</strong></summary>

Set **Texture Quality** to **Maximum** in the game, then zoom in on a tank you added and applied.

</details>

<details>
<summary><strong>Water trails are missing on other tanks</strong></summary>

Close the game and run **Tools → Rebuild everything**.

</details>

<details>
<summary><strong>The app window doesn't open</strong></summary>

Install the **Microsoft Edge WebView2 Runtime**. The installer offers it when it is missing.

</details>

Something else? [Report a problem](https://github.com/xXCh1coriaXx/WOT-GIM/issues).

## More

[Changelog](CHANGELOG.md) · [Camera Studio](docs/CAMERA_STUDIO.md) · [Performance results](docs/PERFORMANCE.md) · [How it works](docs/HOW_IT_WORKS.md) · [Build from source](CONTRIBUTING.md)

---

<div align="center">

<sub>
  WOT G.I.M is an independent fan project, not affiliated with or endorsed by Wargaming.net. No game assets are distributed; everything is built locally from your own installation.<br />
  Licensed under the <a href="LICENSE">MIT License</a> with no warranty · <a href="THIRD_PARTY_NOTICES.md">Third-Party Notices</a> · <a href="CHANGELOG.md">Changelog</a> · <a href="https://github.com/xXCh1coriaXx/WOT-GIM/releases">Releases</a> · <a href="https://ko-fi.com/xxch1coriaxx">Support on Ko-fi</a>
</sub>

</div>
