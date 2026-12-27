<div align="center">

<img src="docs/images/logo.svg" alt="WOT G.I.M logo" width="84" height="84" />

# WOT G.I.M

**Graphics & Performance Suite for World of Tanks (EU)**

Sharper tank textures, deeper shadows, cleaner reflections, smoother frame times, and a full replay Camera Studio — built locally from your own game files with one-click rollback.

<p>
  <a href="https://github.com/xXCh1coriaXx/WOT-GIM/releases"><img alt="Version" src="https://img.shields.io/badge/version-2.0.0--beta.1-fa8337?style=flat-square&labelColor=1d1e20" /></a>
  <img alt="World of Tanks EU 2.4.2.2 #1018" src="https://img.shields.io/badge/WoT_EU-2.4.2.2_%231018-e9e2bf?style=flat-square&labelColor=1d1e20" />
  <img alt="Windows 10 / 11 64-bit" src="https://img.shields.io/badge/platform-Windows_10%2F11_64--bit-5294e2?style=flat-square&labelColor=1d1e20" />
  <a href="https://github.com/xXCh1coriaXx/WOT-GIM/actions/workflows/check.yml"><img alt="CI status" src="https://img.shields.io/github/actions/workflow/status/xXCh1coriaXx/WOT-GIM/check.yml?branch=main&style=flat-square&label=CI&labelColor=1d1e20" /></a>
  <a href="LICENSE"><img alt="MIT License" src="https://img.shields.io/badge/license-MIT-b1cc83?style=flat-square&labelColor=1d1e20" /></a>
</p>

<p>
  <a href="#highlights">Highlights</a> ·
  <a href="#before--after">Before &amp; After</a> ·
  <a href="#quick-start">Quick Start</a> ·
  <a href="#graphics--performance-options">Graphics Options</a> ·
  <a href="#safety-updates--uninstall">Safety & Updates</a> ·
  <a href="#troubleshooting--faq">FAQ</a> ·
  <a href="#for-developers">Developers</a>
</p>

<br />

<img src="docs/images/garage.jpg" alt="WOT G.I.M Garage showing 23 upscaled tanks, equipped style names, Favorites and Recently played filters, and Select/Bulk controls" width="100%" />

</div>

---

## Highlights

<table>
  <tr>
    <td width="50%" valign="top">
      <strong>🛡️ 2×–4× Tank Textures (up to 8K)</strong><br />
      Pick only the tanks you actually drive and upscale their hull, turret, gun, and tracks locally on your GPU or CPU — no bloated all-game texture packs.
    </td>
    <td width="50%" valign="top">
      <strong>🎨 Camouflages, Styles &amp; 3D Attachments</strong><br />
      Reads your in-game Garage to show equipped style names, sharpen shared camo patterns and 3D attachments per tank, filter by <strong>Favorites</strong> or <strong>Recently played</strong>, and reclaim storage for vehicles no longer in your garage.
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <strong>🌑 Deeper Shadows &amp; Sniper Focus</strong><br />
      Extend tank and dynamic shadows to <strong>600 m</strong> with smoother PCF filtering, contact-hardening building shadows, and an optional <strong>2×–4× D32</strong> shadow atlas.
    </td>
    <td width="50%" valign="top">
      <strong>🌊 Reflections, Water &amp; Terrain</strong><br />
      Cleaner, faster screen-space reflections (<strong>SSR v3.5</strong> for water and glossy ice, <em>next beta</em>), multi-tank water wakes, and smoother RU-client terrain blending.
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <strong>⚡ V18 CPU &amp; Frame-Time Optimizer</strong><br />
      Reduces stutter on hybrid CPUs and tank re-entry with P-core Main/Render/TBB pinning, <code>TbbThreads=4</code>, async Wwise sound banks, and heavy-frame HUD pacing.
    </td>
    <td width="50%" valign="top">
      <strong>🎬 Replays, Camera Studio &amp; Inspector</strong><br />
      Browse battles grouped by day with damage, kills, and mastery. Press <strong>F3</strong>/<strong>F4</strong> in replays for free camera, slow motion, depth blur, and 5 film looks — or save RenderDoc frame captures.
    </td>
  </tr>
</table>

> **Requirements:** Windows 10 or 11 (64-bit) · World of Tanks (EU) · 20 GB+ free disk space recommended for cached textures.<br />
> See the [Changelog](CHANGELOG.md) for the full release history and recent changes.

> [!NOTE]
> **This page describes the next beta, which isn't out yet.** The newest installer on the [Releases page](https://github.com/xXCh1coriaXx/WOT-GIM/releases) is **2.0.0-beta.1**. Anything marked **Next beta** is not in it:
> SSR v3.5 with the new water surface (beta 1 has SSR v2.7), TAA V8 (beta 1 has the earlier **Fast anti-aliasing**), the three Graphics presets, the guided setup, and the Simple, Advanced and Developer views.
> Support for game version 2.4.3 is being prepared and is not ready.

---

## Before & After

Click any image to inspect at full resolution. Interactive split sliders for textures, SSR, and TAA are built directly into the app.

### Tank Texture Upscale (2K → 8K, 4×)

<img src="docs/images/compare-texture.jpg" alt="Side-by-side 640x640 detail crop of the E 50 Ausf. M hull texture: original 2K game texture vs WOT G.I.M 4x 8K upscale" width="100%" />

<sub>Zoomed <code>640×640</code> crop of the <strong>E 50 Ausf. M</strong> hull engine deck (original 2K DDS vs. locally upscaled 8K DDS).</sub>

### Reflections & Water (Stock vs. SSR v3.5, Next Beta)

<img src="docs/images/compare-ssr-v35.jpg" alt="Side-by-side comparison on Cliff: stock water vs WOT G.I.M SSR v3.5 with the new water surface, showing finer waves and sharper foam" width="100%" />

<sub>Rendered offline from a captured <strong>Cliff</strong> frame with all three reflection parts on, including the new water surface, which is <strong>off by default</strong>.</sub>

### Tank Shadows (Stock vs. Modded In-Game)

<img src="docs/images/compare-shadows-steppes.jpg" alt="Side-by-side in-game comparison on Steppes: the tank's shadow edge and thin gun shadow are blurred on the stock client and sharper with WOT G.I.M" width="100%" />

<sub>The same replay moment on <strong>Steppes</strong>, without and with WOT G.I.M (<strong>3×</strong> shadow detail and every graphics option of the test setup on). Enlarged 1.3×. Look at the shadow edge and the thin gun shadow beside the wheeled tank.</sub>

---

## Quick Start

Get your first sharpened tank in game in three steps:

1. **Install WOT G.I.M**
   - Download `WOT-GIM-Setup-<version>.exe` from the [Releases page](https://github.com/xXCh1coriaXx/WOT-GIM/releases) and run it (no admin rights required).
   - If Windows SmartScreen warns that the installer is unsigned, click **More info → Run anyway**.
   - Choose a **data folder** on a drive with plenty of free space and accept WebView2 or Visual C++ if prompted.

2. **Finish the First-Start Check & Pick Quality**
   - Open **WOT G.I.M** from the Start menu. The **Garage** guides you through confirming your game folder (or use **Find it** / **Change…** in **Settings → Game**) and clicking **Install what's missing**.
   - Choose an upscaling mode in **Settings → Quality**:

   | Mode | Downloads | Surface Detail (ANM) | Best For |
   |---|---|---|---|
   | **Full AI** | 3 AI models | AI-upscaled | Maximum sharpness & PBR detail |
   | **Light AI** | 1 small model | Original / basic | Great quality with lighter setup |
   | **Fast (No AI)** | None | Local resize + sharpen | Instant setup, no AI downloads |

   *Automatic hardware mode tries **DirectML** (GPU) first and falls back to **CPU** if unavailable. **Recommended for this PC** suggests draft settings based on detected VRAM, DirectML readiness, and CPU topology. See [Hardware](#hardware).*

   - **Next beta:** new installations offer a skippable setup guide. Choose **Simple**, **Advanced** or **Developer** in Settings. Switching views preserves edits.

3. **Add Your First Tank & Apply**
   - **Close World of Tanks.**
   - In the **Garage**, click **+ Add tank**, search by name (accents ignored) or filter by nation flag, ascending tier (`I–XI`), and class, then click **Add** — or click cards to multi-select (**Select all shown**) across paginated results and add them with the sticky bar. Already-added tanks stay pinned at the bottom.
   - Use **Upscale** on a tank card to stage a change, star **Favorites**, filter by **Recently played**, or right-click any card to open, rebuild, select, or remove it. **Select** mode (`Esc` exits) and the **Bulk** menu manage multiple tanks at once. The gear lets you choose a custom texture scale or return to **Default**.
   - Choose **Review changes** in the bottom bar to check pending work across all pages, then click **Apply to game**. The first build can take a while.
   - Launch World of Tanks and set **Texture Quality** to **Maximum**.

> [!TIP]
> **Built-in Comparison Viewer:** Open any tank and click **Before and after** (or any texture under *Advanced*) to drag a split slider between original and upscaled detail. Press **V** to cycle views and **[** / **]** to jump between textures.

<table>
  <tr>
    <td width="50%" align="center">
      <img src="docs/images/graphics.jpg" alt="Graphics tab showing presets, option search, measured cost chips, Moving shadows options, and a live comparison preview" width="100%" /><br />
      <sub><strong>Graphics</strong> — Grouped switches, measured cost chips &amp; one-click presets</sub>
    </td>
    <td width="50%" align="center">
      <img src="docs/images/replays.jpg" alt="Replays tab grouped by day with tank art, map backgrounds, Camera Studio toggle, and battle details" width="100%" /><br />
      <sub><strong>Replays &amp; Camera Studio</strong> — Filter by wins, mastery &amp; your tanks</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <img src="docs/images/add-tank.jpg" alt="Add Tank catalog with nation flags, ascending tier pills I to XI, class filters, and multi-select checkboxes" width="100%" /><br />
      <sub><strong>Add Tank</strong> — Ascending tiers (I–XI), multi-select &amp; paginated catalog</sub>
    </td>
    <td width="50%" align="center">
      <img src="docs/images/settings.jpg" alt="Settings Quality tab showing Recommended for this PC hardware suggestions and upscaling mode choices" width="100%" /><br />
      <sub><strong>Settings → Quality</strong> — Hardware recommendations &amp; upscaling modes</sub>
    </td>
  </tr>
</table>

---

## Graphics & Performance Options

Every option on the **Graphics** tab is clearly tagged **Mod package** (`.wotmod` only) or **Game program** (patches `WorldOfTanks.exe` or adds a native proxy DLL). Active switches display **In game**, or **Ready to apply** while pending. Measured VRAM/GPU cost chips cite their source hardware and frame scope (unmeasured options say **Cost not measured**), and modified options include a per-option **Reset** button.

**Next beta:** presets on the Graphics page change your draft in one click: **Game default** (everything off), **Mods only** (`.wotmod` packages only) and **Everything stable** (also the Game program options). No preset turns on an experimental option. In beta 1, **Standard (.wotmod only)** turns the Game program options off.

### Standard Enhancements (`.wotmod` Mod Packages)

| Option | What It Does |
|---|---|
| <!--opt:dynamic_shadows-->**Improved shadow filtering** | Smoother, more stable edges on tank and tree shadows. |
| <!--opt:soft_scenery_shadows-->**Realistic soft shadows** | Contact-hardening shadows on buildings, bridges, and distant trees. Requires **Shadow Quality: Maximum**. |
| <!--opt:water_effects-->**Water trails for every tank** | All tracked tanks leave wakes in shallow water, not just yours. |
| <!--opt:terrain_visuals-->**Smoother ground blending** | Enables the RU client's terrain texture blending for softer ground transitions. |

### Game Program Options (`EU 2.4.2.2 #1018` · Optional)

| Option | What It Does | Notes |
|---|---|---|
| <!--opt:universal_atlas-->**High-resolution shadows** | 32-bit depth & **2×–4×** larger shadow atlas. | Start with **3×**; **4×** needs a strong GPU. |
| <!--opt:exe_shadow_patch-->**Longer shadow distance** | Tank and dynamic shadows reach **600 m** with stable cascade fit. | Small FPS cost at long distances. |
| <!--opt:extend_shadow_detail-->**Sharper distant shadows** | Keeps shadows crisp further away. | Requires *Longer shadow distance*. |
| <!--opt:sniper_shadow_focus-->**Adaptive sniper shadows** | Shifts shadow focus smoothly as you aim; cleans up dead-tank shadows while zoomed. | Requires *High-resolution shadows*. |
| <!--opt:screen_space_reflections-->**Better reflections** | **Next beta** (SSR v3.5): three parts you can switch separately: ice & glossy surfaces, water with shoreline recovery, and (off by default) a new water surface with finer waves, real foam detail, and clearer shallows. | Requires *High-resolution shadows*. |
| <!--opt:cpu_opt-->**CPU & frame-time optimizer** | `win64\version.dll` (V18): P-core pinning, `TbbThreads=4`, async Wwise sound banks, `O(N)` GFx playlist rebuild, Py2.7 caching, and heavy-frame HUD pacing (crosshair exempt). | On by default for new profiles; off in Safe Mode (`-safe`). |

### Experimental Options (Off by Default)

| Option | Type | What It Does |
|---|---|---|
| <!--opt:sharp_scenery_shadows-->**Extended scenery detail** | Game program | Detailed building/landscape shadows out to ~320 m (+~340 MB VRAM). Needs *High-resolution shadows* & Maximum Shadow Quality. |
| <!--opt:own_tank_sss-->**Crisp own-tank shadows** | Game program | Fine contact shadows on your turret, gun, hatches, and 3D attachments. Needs *High-resolution shadows*. |
| <!--opt:particle_optimization-->**Particle optimization V3** | Mod package | Smoke and fire skip hidden pixels sooner. Remove standalone `WOT-GIM-particles` mods if flagged **Duplicate mod**. |
| <!--opt:fast_taa-->**TAA V8** | Game program | **Next beta.** Replaces stock TAA with a single faster pass and 0–10 sharpening (stock TAA stays available when off or on fallback). Needs *High-resolution shadows*. |
| <!--opt:foliage_cull-->**Faster bushes** | Game program | Skips occluded bush/grass leaves to lower GPU cost in dense foliage. Needs *High-resolution shadows*. The next beta leaves it off on NVIDIA cards, where it costs more than it saves. **Known issue:** in a saved battle frame it skipped no leaves. The next beta has a fix: a replay looks the same with it on and off, and the saving in battle is not measured yet. |

### Essential Controls

| Action | What It Does |
|---|---|
| **Apply to game** | Saves draft edits, builds only what changed, and installs transactionally (waits if WoT is running). |
| **Save for later / Discard** | Keeps your draft without modifying the game, or reverts unsaved changes. |
| **Tools → Check installation** | Verifies installed `.wotmod` packs, game program files, and whether WoT updated since last Apply. |
| **Tools → Check texture cache** | Finds damaged/incomplete upscales and sets them aside (never deletes them) to rebuild cleanly. |
| **Tools → Rebuild everything** | Rebuilds all packages from scratch if anything looks off. |
| **Graphics → Remove everything** | Deletes all WOT G.I.M files from the game and restores stock files (keeps your settings & cache). |

### Hardware

| Part | What the App Does |
|---|---|
| **Graphics card** (next beta) | **Settings → Advanced → Graphics card** is **Automatic (fastest card)**: the dedicated card with the most video memory, not the integrated chip. A card you picked yourself is kept. |
| **Video memory** | **Settings → Quality** has a texture budget for **16 GB or more** and one for **8 to 12 GB**, and marks the one that fits your card. |
| **Processor** | **Use only the efficient CPU cores** keeps texture work off the fast cores on Intel CPUs that have both kinds. In the next beta, other CPUs run that work at a lower priority instead. |
| **NVIDIA and AMD cards** (next beta) | One download for every card. **TAA V8** picks its own faster shader on NVIDIA. AMD and Intel cards use the main shaders. The picture is the same. |

---

## Safety, Updates & Uninstall

> [!WARNING]
> **Mod Policy Notice:** Tank textures, camouflages, attachments, and Camera Studio use standard `.wotmod` packages (Camera Studio runs **in replays only**, never in live battles). Options tagged **Game program** modify `WorldOfTanks.exe` or load native proxy DLLs (`d3d11.dll`, `version.dll`), which go **beyond what Wargaming officially allows for mods** — use those at your own risk. Unsigned native proxy DLLs may also trigger false-positive antivirus warnings.

- **After a World of Tanks update:** Close WoT, open **WOT G.I.M**, and click **Apply to game**. A banner under the header tells you if the game version changed; unsupported **Game program** and client-specific shader/water options pause automatically while tank textures, ground blending, and Camera Studio keep working.
- **Crash-safe installs:** All changes apply transactionally — if your PC loses power or Apply is cancelled mid-run, the next **Apply to game** or **Remove everything** restores the previous files first.
- **Clean uninstall:** Close WoT and quit **WOT G.I.M** (including the system tray icon), then uninstall from **Windows Settings → Apps**. The uninstaller restores the game folder to stock and leaves your data folder (settings, saved frames, and texture cache) intact.
- **Camera Studio & Frame Inspector:** Toggle **Camera Studio** on **Replays**, apply, then press **F3** (free cam) / **F4** (film window) in any replay. For graphics debugging in the next beta, first enable **Settings → Advanced → Developer mode** (off by default, saved immediately). **Replays → Save frames with F10** offers a separate RenderDoc download if needed. Enable capture after setup, then select a battle and choose **Play replay**. **F10** saves one frame and **F11** saves eight. Open **Frame Inspector** under **Replays**. Turning Developer mode off clears capture choices and keeps saved frames. **Diagnostics** always offers support reports. Its optional logging switch uses the usual Apply workflow.

---

## Troubleshooting & FAQ

<details>
<summary><strong>World of Tanks isn't found</strong></summary>

Open **Settings → Game**, click **Find it**, or use **Change…** to pick your main World of Tanks installation folder (the folder containing `version.xml`).

</details>

<details>
<summary><strong>"File is in use" during Apply</strong></summary>

Close World of Tanks **and** the Wargaming Game Center completely, then click **Try again**.

</details>

<details>
<summary><strong>Textures don't look noticeably sharper</strong></summary>

Make sure in-game **Texture Quality** is set to **Maximum** (WOT G.I.M warns you on the Garage hero if it isn't) and zoom in close on a tank you added and applied.

</details>

<details>
<summary><strong>How can I prove upscaling is actually loaded in game?</strong></summary>

Open the tank page → **Advanced** → turn on **Size labels**, click **Apply to game**, inspect the colored mip labels in-game (e.g. `4Kx2K MIP0`), then switch **Size labels** back off and apply.

</details>

<details>
<summary><strong>Water trails are missing on other tanks</strong></summary>

Close the game and run **Tools → Rebuild everything**.

</details>

<details>
<summary><strong>The app window doesn't open</strong></summary>

Install the **Microsoft Edge WebView2 Runtime**, which WOT G.I.M needs for its window. The installer offers it when it is missing.

</details>

<details>
<summary><strong>The uninstaller says WOT G.I.M is still running</strong></summary>

Right-click the **WOT G.I.M** icon in the Windows system tray and choose **Quit**.

</details>

---

## For Developers

[CONTRIBUTING.md](CONTRIBUTING.md) covers building from source, checks and pull requests.

| Topic | Guide |
|---|---|
| How the app, packages and DLLs fit together | [docs/HOW_IT_WORKS.md](docs/HOW_IT_WORKS.md) |
| Measured results | [docs/PERFORMANCE.md](docs/PERFORMANCE.md) |
| Camera Studio keybinds & tabs | [docs/CAMERA_STUDIO.md](docs/CAMERA_STUDIO.md) |
| Updating for a new WoT client patch | [docs/CLIENT_UPDATE.md](docs/CLIENT_UPDATE.md) |
| Texture pipeline & engine notes | [textures/README.md](textures/README.md) · [ENGINE_NOTES.md](textures/docs/ENGINE_NOTES.md) · [src_textures/README.md](src_textures/README.md) |
| Shadows, water, proxy & findings | [shadows/README.md](shadows/README.md) · [FINDINGS.md](shadows/docs/FINDINGS.md) |
| RenderDoc Frame Inspector guide | [frame_inspector/AGENT_GUIDE.md](frame_inspector/AGENT_GUIDE.md) |
| Architecture & repo rules | [AGENTS.md](AGENTS.md) |

---

<div align="center">

<sub>
  WOT G.I.M is an independent fan project, not affiliated with or endorsed by Wargaming.net. No game assets are distributed; everything is built locally from your own installation.<br />
  Licensed under the <a href="LICENSE">MIT License</a> with no warranty · <a href="THIRD_PARTY_NOTICES.md">Third-Party Notices</a> · <a href="CHANGELOG.md">Changelog</a> · <a href="https://github.com/xXCh1coriaXx/WOT-GIM/releases">Releases</a>
</sub>

</div>
