# WOT G.I.M

**Graphics Improvement Mod for World of Tanks (EU).** It makes tanks, camouflages and maps sharper with AI upscaling, and can improve shadows, water and texture streaming.

> Early version (0.x). Expect rough edges, and back up anything you care about.

## What it does

- **Sharper tanks.** Upscales the paint (albedo) and surface detail (normal maps) of the tanks you choose, up to 4K.
- **Camouflages, 3D attachments, and maps.** Upscales the appearance textures you choose.
- **Better graphics options.** Longer and sharper shadows, contact shadows under tanks, water wakes for every tank, longer volumetric light rays, and texture streaming tuned to your graphics card.
- **Safe to undo.** One click restores the stock game, and uninstalling does it for you.

## Install

1. Download `WOT-GIM-Setup-<version>.exe` from **Releases**.
2. Run it. Windows SmartScreen may warn that the app is unrecognized, because the installer isn't code-signed; click **More info → Run anyway**. No administrator rights are needed.
3. Choose a **data folder**. It holds your settings, built mods and the texture cache, which can grow past 10 GB, so pick a drive with space.
4. If Microsoft Edge WebView2 or the Visual C++ runtime is missing, the installer offers to install it.

## First run

1. Start **WOT G.I.M** from the Start menu.
2. Open **Settings & Git**. The **Setup Assistant** checks your PC and lists only what's missing. Click each button:
   - **Download tools**: the upscaler and texture converter.
   - **Install OpenVINO**: recommended for AMD and Intel GPUs and Intel CPUs/NPUs. It makes upscaling faster.
   - **Download models**: the AI models your settings use.
3. Check that the game folder is right. It's detected automatically. If it isn't found, set it in **Settings & Git**.

## Using it

**Close World of Tanks before building or installing anything.**

1. **Pick what to upscale.** Go to **Browse Client**:
   - **Vehicles:** search for a tank and click **+ Add to 4K**.
   - **Camouflages:** in **Vehicles**, select a vehicle and tick **Upscale** on its equipped patterns. The Dashboard camouflage card's **Manage** button shows all selected patterns and their shared resolution.
   - **3D attachments:** build and sync the core mod, then open the in-game hangar once to export your equipped accessories. Back in **Vehicles**, select eligible attachments for shared 2× albedo and normal upscaling. The Dashboard lists selected accessories so you can remove one after unequipping it.
   - **Maps:** pick a map, select textures, then **Build Selected** and **Install**.
2. **Choose graphics options** on **Shadows, Visuals & Proxy** (see below).
3. **Click Apply & Sync.** It builds anything new or out of date and installs it into the game. Progress shows in **Live Activity** at the bottom. The first build of a tank takes a while; later builds reuse the cache.
4. **Start the game** and set **Texture Quality** to **Maximum**.

Other buttons:

| Button | What it does |
|---|---|
| **Apply & Sync** | Builds what's missing or outdated and installs it. Run it after every game update. |
| **Rebuild All** | Rebuilds everything from the cache. Use it if something looks wrong. |
| **Verify** | Checks the installed mods and game settings. |
| **Restore Stock** | Removes all mods and patches from the game. You find it on **Shadows, Visuals & Proxy**. |
| ↻ (top right) | Restarts the app and rescans the client. A window reload also refreshes vehicle and camouflage catalogs, configured maps, garage data, and installed mod status. |

**Compare before and after.** On **Dashboard**, open **Inspect / Preview** on a tank and click a texture. Drag the slider to compare, press **V** to flip between vanilla and upscaled, and use `[` and `]` to move between textures.

**MIP Badges** (on each Dashboard card) stamp coloured labels into the texture so you can see in game which resolution is loaded. Turn them off and rebuild before playing normally.

### Graphics options

| Option | Effect |
|---|---|
| Dynamic & Tree Shadows | Smoother, more detailed shadow edges. |
| Live-Vehicle Contact Shadows | Soft shadows where tanks touch the ground and under barrels. |
| Shallow Water Effects | All tanks leave wakes and foam in shallow water, not only yours. |
| Terrain2 & Texture No-Split | Better terrain blending and texture loading rules. |
| VRAM profile (Settings & Git) | **Enthusiast** for 16 GB cards, **Midrange** for 8–12 GB, **Stock** otherwise. Picked for you on first run. |
| EXE Shadow Patch, Extended Shadow Detail | Shadows drawn further (300 m, trees 50 m) with sharper close-up detail. |
| Volumetric Godrays, ASM Static Shadows | Longer light rays and sharper static shadows. |
| D3D11 proxy options | Larger shadow maps, lower input latency (Max Frame Latency), P-core pinning on hybrid Intel CPUs. |

The EXE and proxy options only work on **EU client 2.4.2.1 #1011**. On any other version they switch themselves off until an update supports it. The texture features work on any version.

## After a game update

Close the game, open WOT G.I.M and click **Apply & Sync**. Textures are carried over to the new version. Anything that changed in the game is rebuilt, and the log tells you about it.

## Uninstall

Close the game and WOT G.I.M, then uninstall from **Windows Settings → Apps**. Uninstalling restores the stock game first, then removes the program. You're asked whether to keep your data folder.

## Troubleshooting

- **"World of Tanks not found".** Set the game folder in **Settings & Git** (the folder that contains `WorldOfTanks.exe`).
- **A build or install fails because a file is in use.** Close the game and its launcher completely, then try again.
- **Textures don't look sharper.** Check that Texture Quality is **Maximum**, and get close to the tank: from far away the game uses lower-resolution versions on purpose. MIP Badges show what's loaded.
- **Uninstall says the app is still running.** Close WOT G.I.M, including its tray icon, and run the uninstaller again.
- **The window doesn't open.** Install Microsoft Edge WebView2. Without it the app opens in your browser instead.

## Good to know

- Patching the game EXE and loading a D3D11 proxy goes beyond the mods Wargaming permits. You use those options at your own risk. The texture mods are ordinary `.wotmod` packages.
- Some antivirus tools may flag the proxy DLL (`d3d11.dll`).

---

## For developers

Needs Windows, Python 3.12 and a World of Tanks EU client.

```powershell
pip install numpy pillow pywebview==6.2.1   # pinned versions: requirements.txt
python unified/web_gui.py --desktop         # or --open for a browser tab
python -m unittest discover -s tests -q -b  # tests
python unified/verify_unified.py            # checks the installed game state
python installer/build_installer.py         # builds dist/installer/WOT-GIM-Setup-<version>.exe (needs Inno Setup 6)
```

Command-line equivalents of the GUI: `python unified/unified_core.py --apply` (Apply & Sync), `--core-only` (build the core package only) and `--stock` (Restore Stock).

A checkout keeps its data (`config.json`, `MOD/`, `cache_upscaled/`) in the repo folder. An installed copy keeps it in the data folder chosen during setup.

**More docs**
- [AGENTS.md](AGENTS.md): code map, invariants and guard rails (written for AI agents, useful for people too)
- [textures/README.md](textures/README.md): texture build tools
- [shadows/README.md](shadows/README.md): shadow, water and proxy tools
- [src_textures/README.md](src_textures/README.md): replacing textures with your own art
- [textures/docs/ENGINE_NOTES.md](textures/docs/ENGINE_NOTES.md): how the game loads and streams textures
