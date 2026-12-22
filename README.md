# WOT G.I.M

**2.0.0-beta.1 · Prerelease for EU 2.4.2.2 #1018**

Stock TAA remains available when Fast TAA is off or falls back. Fast anti-aliasing and Faster bushes are experimental, off by default and require High-resolution shadows. The 0–10 sharpness control affects Fast TAA only. In a RenderDoc capture session, F10 captures one frame and F11 captures a burst of eight by default.

**WoT 3.0 â€” Graphics & Performance Overhaul for World of Tanks (EU).** Sharper tanks, deeper shadows, nicer water, and smoother frame timesâ€”built for your own PC.

WOT G.I.M uses local AI upscaling to bring out crisp detail on your favourite tanks and camouflages, and adds extra graphics and CPU tuning options the game doesn't have. Everything stays non-destructive: one click puts World of Tanks back to stock.

![The Garage page with eight tanks, all up to date in the game](docs/images/garage.jpg)

## What you get

- **4Ã— sharper tanks (up to 8K):** Pick only the tanks you drive and upscale their hull, turret, gun, and tracks locally on your graphics card or CPU.
<!-- ![Before and after 4x tank texture upscale in the garage](docs/images/showcase-tank-4x.jpg) -->
- **Sharper camouflages & 3D attachments:** Enhance equipped camo patterns and 3D attachments (2Ã—) per tank.
- **Extended shadows & sniper focus:** Tank shadows reach 600 m with stable cascade fit, softer edges, sharper distant shadows, and a sniper-view shadow focus.
<!-- ![Extended 600 m tank shadows and sniper-view shadow focus](docs/images/showcase-shadows-sniper.jpg) -->
- **Reflections & water trails:** Stronger screen-space reflections (SSR), smoother ground blending, and water wakes for every tracked tank.
<!-- ![Extended screen-space reflections and tank water trails](docs/images/showcase-reflections-water.jpg) -->
- **CPU & frame-time optimizer (`win64\version.dll`):** V18 reduces frame-time spikes on hybrid CPUs and Python 2.7 tank re-entry with P-core Main/Render/TBB pinning (Windows places background threads), `TbbThreads=4`, Wwise async SoundBank preload/unload, `O(N)` GFx playlist rebuild, and UI spike pacing.
- **Camera Studio & Replays:** Browse battles by day, damage, or mastery, and press **F3**/**F4** in replays for a free camera, slow motion, depth blur, and 5 film looks.
<!-- ![Camera Studio free camera with film look in a replay](docs/images/showcase-camera-studio-film.jpg) -->

> **Requirements:** Windows 10 or 11 (64-bit) and the EU version of World of Tanks. See the [changelog](CHANGELOG.md) for the release note and recent changes.

---

## Install & set up in 3 steps

1. **Install WOT G.I.M:** Download `WOT-GIM-Setup-<version>.exe` from the [newest pre-release on the Releases page](https://github.com/xXCh1coriaXx/WOT-GIM/releases) and run it (no admin rights needed). If Windows SmartScreen warns that the installer isn't signed, click **More info â†’ Run anyway**. Pick a **data folder** on a drive with plenty of free space (it can grow past 10 GB) and accept WebView2 or Visual C++ if offered.
2. **Run the first-start check:** Open **WOT G.I.M** from the Start menu. The **Garage** guides you through confirming your World of Tanks folder (or click **Find it** / **Changeâ€¦** in **Settings > Game**) and clicking **Install what's missing** to fetch the texture converter and any AI downloads needed for your chosen quality.

   In **Settings > Quality**, choose **Full AI** for colour and surface detail, **Light AI** for AI colour only, or **Fast (No AI)** to resize and sharpen without AI downloads. Automatic mode tries DirectML first and falls back to the CPU.
3. **Improve your first tank:**
   - **Close World of Tanks.**
   - In the **Garage**, click **Add tank**, search by name (accents don't matter) or filter by flag, tier, and class, then click **Add**.
   - Click **Apply to game** at the top of the Garage (the first build takes a little while; later updates are much faster).
   - Launch World of Tanks and set **Texture Quality** to **Maximum**.

![The Add tank page with flag, tier and class buttons](docs/images/add-tank.jpg)

Get close to your tank in the garage or battle to see the difference.

---

## More you can do

- **Camouflages & 3D attachments:** Open any tank in the **Garage** and enable **Make sharper** on its equipped camouflages. For 3D attachments, click **Apply to game** once, load the in-game Garage so WOT G.I.M sees what is mounted, then enable **Make sharper (2Ã—)** per attachment.
- **Before & after texture viewer:** Click any texture on a tank's page to open the comparison slider. Press **V** to toggle original vs. upscaled, and **[** / **]** to cycle textures.
<!-- ![Interactive before and after tank texture comparison viewer](docs/images/showcase-texture-compare.jpg) -->
- **Replays:** The **Replays** tab groups your battles by day with tank, map, damage, kills, and mastery badges. Filter by wins, Ace Tanker, or your own tanks, and click any row to launch it (close World of Tanks first).
- **Camera Studio:** Switch it on at the top of **Replays**, click **Apply to game**, then open a replay and press **F3** (free camera) and **F4** (film window). See the [Camera Studio guide](docs/CAMERA_STUDIO.md) for every tab and keybind. Runs in replays only, never in live battles.
- **Settings & Frame Inspector:** Configure game paths (**Game**), default upscale quality & VRAM tier (**Quality**), disk usage & per-tank cleanup (**Storage**), startup/window options (**App**), and hardware device, diagnostics zip export, or RenderDoc-based **Frame Inspector** (**Advanced**). To capture a frame, enable **Save frames with F10** on **Replays**, pause in a replay, and press **F10**.

---

## Graphics & CPU optimizer options

![The Graphics page with the shadow options](docs/images/graphics.jpg)

All options below live on the **Graphics** tab (except Video memory, in **Settings > Quality**). Active switches show **In game**, or **Ready to apply** while pending. Each option is tagged **Mod package** (`.wotmod` only) or **Game program** (patches `WorldOfTanks.exe` or adds a native proxy DLL); click **Standard (.wotmod only)** at the top to turn all Game program options off in one click.

| Option | Type | What it does |
|---|---|---|
| **Softer tank and tree shadows** | Mod package | Smoother shadow edges on tanks and foliage. |
| **Soft building shadows** | Mod package | Contact-hardening shadows on buildings, bridges, and distant trees. Needs **Shadow Quality: Maximum**. |
| **Better reflections (SSR v2.7)** | Mod package | With **High-resolution shadows** on, the native proxy runs SSR v2.7 (with opt-in **Experimental SSR v3.1** using depth-checked history and subpixel reconstruction). Without it, the packaged Extended SSR shaders are used. |
| **Water trails for every tank** | Mod package | Tracked tanks leave wakes in shallow water. If missing, run **Tools â†’ Rebuild everything**. |
| **Smoother ground blending** | Mod package | Uses the RU client's terrain blending setting for smoother ground transitions. |
| **Longer shadow distance** | Game program | Extends tank and dynamic shadows to 600 m with fixed cascade weights and stable cascade fit (`EU 2.4.2.2 #1018`). |
| **Sharper shadows far away** | Game program | Keeps shadows crisp at distance with sniper-view tank focus (`EU 2.4.2.2 #1018`). Needs *Longer shadow distance*. |
| **High-resolution shadows** | Game program | 2Ã—â€“4Ã— shadow atlas resolution (`EU 2.4.2.2 #1018`). Start with 3Ã—; 4Ã— needs a strong GPU. |
| **Sharper building shadows (experimental)** | Game program | Keeps building/landscape shadows sharp further away: wider sharp area, detail stays fine further out (~340 MB extra VRAM, sharp out to ~320 m, best at the highest Shadow Quality). Off by default; needs *High-resolution shadows*. |
| **CPU & frame-time optimizer** | Game program | `win64\version.dll` (V18): P-core Main/Render/TBB pinning, TBB cap (`TbbThreads=4`), Wwise async SoundBank preload/unload, `O(N)` GFx playlist rebuild + AS3 `MarkPlayList` guard, Py2.7 AoI/GC/TabView caching, and UI spike pacing (`EU 2.4.2.2 #1018`). On by default for new profiles; off in Safe Mode (`-safe`). |
| **Crisp own-tank shadows (experimental)** | Game program | Adds fine contact shadows on your own tank (turrets, guns, hatches, 3D attachments). Off by default; needs *High-resolution shadows*. |
| **Particle optimization V3 (experimental)** | Mod package | Smoke and fire skip hidden pixels earlier (`EU 2.4.2.2 #1018`). Off by default; remove standalone `WOT-GIM-particles` mods if flagged **Duplicate mod**. |
| **Video memory** (*Settings > Quality*) | App setting | Auto-detected from your GPU (**16 GB+**, **8â€“12 GB**, or **< 8 GB**) to tune texture streaming. |

> **Client version note:** **Game program** options and client-specific shader/water options target **EU client 2.4.2.2 #1018**. After a game update, if the new client isn't supported yet, those options pause automatically while tank textures, smoother ground blending, and Camera Studio keep working.

### Quick actions

| Button | What it does |
|---|---|
| **Apply to game** | Saves changes, builds new/changed packs, and installs them (waits if World of Tanks is running). |
| **Save for later / Discard** | Keeps pending edits without applying, or drops them. |
| **Tools â†’ Rebuild everything** | Rebuilds all packages from scratch if something looks off. |
| **Tools â†’ Check installation** | Verifies installed packages against what was installed, the game program files, and whether the game was updated since the last Apply. |
| **Tools â†’ Check texture cache** | Finds damaged or unfinished upscales and moves them aside (never deletes them); the next Apply remakes them. |
| **Graphics â†’ Remove everything from the game** | Removes all WOT G.I.M files from the game and restores stock executables (keeps your settings and texture cache). |

---

## After a game update & uninstall

- **After a WoT patch:** Close the game, open **WOT G.I.M**, and click **Apply to game** (a line under the header says when the game changed since your last Apply). Unsupported EXE/proxy and client-specific shader/water options pause safely until WOT G.I.M is updated.
- **If Apply stops or the PC crashes mid-install:** nothing is left half-installed. The next **Apply to game** or **Remove everything** puts the previous files back first.
- **Uninstall:** Close the game and WOT G.I.M (including the system tray icon), then uninstall from **Windows Settings â†’ Apps**. The uninstaller restores the game folder and keeps your data folder (settings, saved frames, and texture cache).

---

## Something not right?

| Problem | Try this |
|---|---|
| The game isn't found | In **Settings > Game**, select your main World of Tanks folder. |
| "File is in use" | Close World of Tanks and the Wargaming Game Center, then retry. |
| Textures don't look sharper | Set in-game **Texture Quality** to **Maximum** and zoom in close. |
| Water trails missing on other tanks | Close the game and run **Tools â†’ Rebuild everything**. |
| Want proof upscaling is active? | Enable **Size labels** on a tank, click **Apply to game**, check the coloured mip labels in-game, then turn them off. |
| Uninstaller says the app is running | Quit WOT G.I.M from the system tray icon. |
| App opens in a browser | Install **Microsoft Edge WebView2** for the desktop window. |

---

## Before you use it

- Texture mods are standard `.wotmod` packages. **Patching `WorldOfTanks.exe` and loading native proxy DLLs (`d3d11.dll`, `version.dll`) go beyond what Wargaming officially allows for modsâ€”use those options at your own risk.**
- Some antivirus tools may flag unsigned native proxy DLLs (`d3d11.dll`, `version.dll`).
- WOT G.I.M is an independent fan project, not affiliated with or endorsed by Wargaming.net. No game assets are distributed; everything is built from your own installation.
- Released under the [MIT licence](LICENSE) with no warranty. See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) for included tools and AI models.

---

## For developers

Requires Windows 10/11, Python 3.12, and the EU client. When running from source, settings, cache, and built mods stay inside the repository.

```powershell
pip install -r requirements.txt              # numpy, pillow
pip install -e .                             # once: makes packages importable
cargo build --manifest-path rust/Cargo.toml --release
.\rust\target\release\wot-gim.exe            # launch Rust WebView2/tray host (or .\launch_unified.bat)
python scripts/dev/quick_check.py --fast     # smoke tests, JS, syntax, DOM, lint, doc budgets
python scripts/dev/quick_check.py            # full Python + Rust test suite
python installer/build_installer.py          # build installer (requires Inno Setup 6)
```

CLI shortcuts: `python -m unified.unified_core --apply` (same as **Apply to game**) and `--stock` (same as **Remove everything**).

<details>
<summary>FSR 4.1 replays (developers only â€” hidden unless external lab is present)</summary>

When the external FSR 4.1 lab (`fsr41-lab`, `fsr41-evaluation`, and `FSR41-Replay-C1`) sits next to this repo, **Replays** shows an **Open replays with FSR 4.1** switch (always off at startup; never used by normal play or **Apply to game**; never shipped in installers).

- Plays EU 2.4.2 replays in the isolated `FSR41-Replay-C1` copy with AMD FSR 4.1.2 Native AA (1440p, TSSAA Maximum, AMD sharpening 0.15, game sharpening off on FSR frames, stock TSSAA fallback on unverified maps).
- Copies the replay and your `mods\2.4.2.2` + `res_mods\2.4.2.2` (~1.7 GB) after lab hash/link checks pass, and removes them on exit.
- Keeps upscaling while paused; combine with **Save frames with F10** (requires `fsr41-lab/gate-c/build_capture.py`) to inspect FSR frames, and logs RTSS overlay/FPS plus proxy restoration in `fsr_replay.log`.

</details>

**Further reading**

- [Texture tools](textures/README.md) Â· [Shadow, water & proxy tools](shadows/README.md) Â· [Custom textures](src_textures/README.md)
- [Engine texture loading](textures/docs/ENGINE_NOTES.md) Â· [Graphics findings](shadows/docs/FINDINGS.md) Â· [Frame analysis](frame_inspector/AGENT_GUIDE.md)
- [AGENTS.md](AGENTS.md) â€” repository rules and module boundaries
