# WOT G.I.M

**Graphics Improvement Mod for World of Tanks (EU).** Sharper tanks, better shadows, nicer water.

It uses AI to add detail to tank and camouflage textures, and gives you extra graphics options the game doesn't have. Don't like the result? One click puts the game back to normal.

> This is an early version (0.x), so expect a few rough edges.

## What you get

- **Sharper tanks.** Pick the tanks you want, and their textures are upscaled by up to 4× (8K at most).
- **Sharper camouflages and 3D attachments.**
- **Better graphics.** Smoother shadows that reach further, soft shadows under tanks, and water wakes for every tank.
- **Replay Lab.** Fly a free camera through replays, save your favourite shots and compare screenshots side by side.
- **WoT Perf (optional).** A companion app that plays a replay and shows what costs CPU time.

## Install

1. Download `WOT-GIM-Setup-<version>.exe` from **Releases** and run it. You don't need administrator rights.
2. Windows may say the app is unrecognized, because the installer isn't signed. Click **More info → Run anyway**.
3. Choose a **data folder** on a drive with plenty of space. It can grow past 10 GB.
4. Choose if you also want **WoT Perf**, the performance analyzer. You can change this later by running the installer again.
5. If the installer offers to add something missing (WebView2 or Visual C++), say yes.

## Set it up (once)

1. Start **WOT G.I.M** from the Start menu and open **Settings & Git**.
2. The **Setup Assistant** lists anything your PC still needs. Click the buttons it shows:
   - **Download tools**
   - **Install OpenVINO**, which makes upscaling faster on AMD and Intel hardware
   - **Download models**
3. Check the game folder. It's usually found for you. If not, click **Auto-Detect** or **Browse…**.

## Improve your first tank

1. **Close World of Tanks.**
2. Go to **Vehicles → + Add from Client**, find your tank and click **+ Add to 4K**.
3. Click **Apply & Sync** at the top. The first build of a tank takes a while. Later builds are much quicker.
4. Start the game and set **Texture Quality** to **Maximum**.

That's it. Get close to your tank to see the difference.

## More you can do

**Camouflages.** In **Vehicles**, select a tank and turn on **Upscale** for the patterns it has equipped.

**3D attachments.** Click **Apply & Sync** once, start the game and wait for the Garage to load. The app then knows what your tanks have equipped, and you can turn on upscaling for each attachment in **Vehicles**.

**Compare before and after.** Click any texture in **Vehicles**. Drag the slider, press **V** to switch between the original and upscaled version, and use **[** and **]** to change texture.

**Replay Lab.** Open a replay from the **Replay Lab** tab. In the replay, press **F3** for the free camera, **Ctrl+F8** to save the scene and **Ctrl+F9** to take a screenshot. The tab lists all the controls.

**WoT Perf.** Open the **Performance** tab and click **Open WoT Perf**. Pick a replay and click **Record**. It plays the whole replay in the game, closes the game, and writes a report with the functions that cost the most CPU time. Record again after a change and compare the two. It needs administrator access and [RivaTuner Statistics Server](https://www.guru3d.com/download/rtss-rivatuner-statistics-server-download/), which includes the tool that measures frames. The reports are written for an AI agent: point yours at [AGENT_GUIDE.md](wot-perf/AGENT_GUIDE.md).

### Graphics options

These are on the **Shadows, Visuals & Proxy** tab, except the last one. Click **Apply & Sync** after changing them.

| Option | What it does |
|---|---|
| Dynamic & Tree Shadows | Smoother shadow edges. |
| Live-Vehicle Contact Shadows | Soft shadows where tanks touch the ground and under gun barrels. |
| Shallow Water Effects | Every tank leaves wakes in shallow water, not only yours. |
| Terrain Blending | Uses the RU client's setting for how ground textures mix where they meet. |
| Detailed Ground Relief (test) | Adds finer bumps to the ground within about 60 m, not only on track marks. Off by default and may lower FPS. Needs Terrain Tessellation on in the game's graphics settings. |
| EXE Shadow Patch | Shadows reach further: 300 m for tanks, 50 m for trees. |
| Extended Shadow Detail | Keeps shadows sharp further away. Needs EXE Shadow Patch. |
| D32 Shadow Atlas | Higher-resolution shadows. 3× is a good start; 4× needs a strong card. |
| Max Frame Latency | `1` responds fastest, `0` keeps the game's own setting. Needs the D32 Shadow Atlas. |
| VRAM Streaming Profile (in **Settings & Git**) | Picked for you. **Enthusiast** for 16 GB cards, **Midrange** for 8–12 GB, **Stock** for less. |

The EXE and D32 options only work on **EU client 2.4.2.1 #1011**. On other versions they stay off until the mod is updated. The texture features work on any version.

### The buttons

| Button | Use it to |
|---|---|
| **Apply & Sync** | Build what's new or changed and put it in the game. |
| **Rebuild All** | Build everything again if something looks wrong. |
| **Verify** | Check that everything is installed correctly. |
| **Restore Stock** | Remove every mod and patch from the game (on the Shadows tab). |
| **↻** | Reload the app. |

## After a game update

Close the game, open the app and click **Apply & Sync**. That's all.

## Uninstall

Close the game and the app, then uninstall from **Windows Settings → Apps**. The game is put back to normal first, and you can choose whether to keep your data folder.

## Something not right?

| Problem | Try this |
|---|---|
| The game isn't found | In **Settings & Git**, choose the main World of Tanks folder. |
| "File is in use" | Close the game and the Wargaming launcher, then try again. |
| Textures don't look sharper | Set Texture Quality to **Maximum** and get close to the tank. The game uses smaller textures at a distance on purpose. |
| I want proof it's working | Turn on **MIP Badges** for the tank and click **Apply & Sync**. Coloured labels on the tank show which texture size is loaded. Turn them off when you're done. |
| The uninstaller says the app is running | Close it from the tray icon too. |
| The app opens in a browser | Install Microsoft Edge WebView2 to get the normal window. |

## Before you use it

- Texture mods are ordinary `.wotmod` files. **Patching the game EXE and using the D3D11 proxy go beyond what Wargaming allows for mods, so you use those options at your own risk.**
- Some antivirus programs may flag the proxy file, `d3d11.dll`.

---

## For developers

You need Windows, Python 3.12 and the EU client.

```powershell
pip install numpy pillow pywebview==6.2.1   # exact versions are in requirements.txt
python unified/web_gui.py --desktop         # run the app (--open uses a browser tab)
python -m unittest discover -s tests -q -b  # run the tests
python installer/build_installer.py         # build the installer (needs Inno Setup 6, Rust and zig)
```

You can also skip the window: `python unified/unified_core.py --apply` does the same as **Apply & Sync**, and `--stock` the same as **Restore Stock**.

When you run from source, your settings, cache and built mods stay in this folder.

**More to read**

- [Texture tools](textures/README.md)
- [Shadow, water and proxy tools](shadows/README.md)
- [Use your own textures](src_textures/README.md)
- [How the game loads textures](textures/docs/ENGINE_NOTES.md)
- [WoT Perf](wot-perf/AGENT_GUIDE.md): how an AI agent uses it
- [AGENTS.md](AGENTS.md): how the code is organised, and the rules for changing it
