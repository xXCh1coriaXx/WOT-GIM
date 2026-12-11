# WOT G.I.M

**Graphics Improvement Mod for World of Tanks (EU).** Sharper tanks, better shadows, nicer water.

It uses AI to add detail to tank and camouflage textures, and gives you extra graphics options the game doesn't have. Don't like the result? One click puts the game back to normal.

> This is an early version (0.x), so expect a few rough edges.

## What you get

- **Sharper tanks.** Pick the tanks you want, and their textures are upscaled by up to 4× (8K at most).
- **Sharper camouflages and 3D attachments.**
- **Better graphics.** Smoother shadows that reach further, softer shadows for buildings and trees, and water wakes for every tank.
- **Replay Lab.** Fly a free camera through replays with the standalone Camera Studio mod (`wotgim_camera_studio.wotmod`).

## Install

1. Download `WOT-GIM-Setup-<version>.exe` from **Releases** and run it. You don't need administrator rights.
2. Windows may say the app is unrecognized, because the installer isn't signed. Click **More info → Run anyway**.
3. Choose a **data folder** on a drive with plenty of space. It can grow past 10 GB.
4. If the installer offers to add something missing (WebView2 or Visual C++), say yes.

## Set it up (once)

1. Start **WOT G.I.M** from the Start menu. The top of the **Garage** walks you through the first start: choose the game folder, install what's missing, add your first tank, apply.
2. **Settings > Game** has the same steps. It shows **This PC is ready**, or lists only what is missing. **Install what's missing** runs the steps one after another (the upscaler tools, OpenVINO, which makes upscaling faster on AMD and Intel hardware, and the AI models), and stops if one fails. **Show all checks** lists everything with versions and device names.
3. Check the game folder in the same place. It's usually found for you. If not, click **Find it** or **Change…**.

## Improve your first tank

1. **Close World of Tanks.**
2. In the **Garage**, click **Add tank**, search for your tank (the real name works, accents don't matter) or use the flag, tier and class buttons, and click **Add**. With garage data, only your garage tanks show until you search. Use the **‹ Garage** button to go back.
3. Click **Apply to game** at the top of the Garage (it also shows at the bottom of every other page when there is something to apply). The first build of a tank takes a while. Later builds are much quicker.
4. Start the game and set **Texture Quality** to **Maximum**. After your first apply, the Garage reminds you of this once.

That's it. Get close to your tank to see the difference.

## More you can do

**Camouflages.** In the **Garage**, open a tank and turn on **Make sharper** for the patterns it has equipped.

**3D attachments.** Click **Apply to game** once, start the game and wait for the Garage to load. The app then knows what your tanks have equipped, and you can turn on **Make sharper (2×)** for each attachment on the tank's page.

**Compare before and after.** Click any texture on a tank's page. Drag the slider, press **V** to switch between the original and upscaled version, and use **[** and **]** to change texture.

**Replay Lab.** The **Replays** tab lists your battles by day, with the tank, map and (for battles recorded to the end) the result. Search, or filter by tank, wins, Ace Tanker and your own tanks, and sort by newest, damage or kills. Click a row to open that replay: it starts World of Tanks, which must be closed first. Press **F3** for Free Camera and **F4** for Studio. Hold **Ctrl** to use the panel. Every tab has its own reset button, and a line at the bottom explains what the mouse is on. Camera and tracking settings carry through a rewind in the same replay. It follows the tank that recorded the replay. Switch on **Other tanks too** in the Tank tab to choose another one. Within 3 m of that tank, the free camera hears it from the inside. In Cupola mode the sound follows your mounted tank, with an engine mix that grows louder as the tank drives. The **Audio** tab sets how loud the turning turret, the tracks, the engine and the idling engine are, and from how far you hear them. The standalone `wotgim_camera_studio.wotmod` selects enhanced muzzle-blast prefabs during replay playback.

For films, hold **Ctrl** in a replay and click **Studio** (or press **F4**). The window has any replay speed, jumps in time, and film effects such as a blurred background (**Both**, **Far only**, or **Near only**) and black bars. In the free camera it adds shot/hit camera reactions and amplified cannon blast waves on trees and grass, and includes camera smoothing. Choose **Handheld** for operator sway and a softer recoil recovery, or **Fixed** for a steady view with a brief vibration when the gun fires or the tank takes a hit. **Shot & hit reaction** controls the strength in both modes. **T** locks on to your tank (with **Other tanks too**, the one in the middle of the screen); the **Tank** tab can also circle it, attach to its hull/turret/gun, or place a 1st-person camera on the commander's **Cupola**, where the flying keys move your seat. Cupola has its own blur, which starts on with **Near only**, the nearest focus and 0%. **Reset look** turns the effects off, and they end with the replay. **Save settings**, at the bottom of every tab, makes every later replay start with your current look, Tank options, flying speed and Camera sliders. To keep several looks, press **Save** and a number in the **Look** tab, then press that number in any replay.

**Settings.** A list on the left: **Game** (folder and the PC check), **Quality** (the detail new tanks and camouflages get, and video memory), **Storage** (what is kept where, **Move…**, and clean-up that says what it deletes), **App** (start page, window options, version) and **Advanced** (which hardware upscales, folders, Frame Inspector). An amber dot marks a section that needs you.

**Frame Inspector.** Save everything the game draws in one frame, for you or an AI agent to study. Pick a replay, click **Open for F10**, pause where you want and press **F10**. Agents that work in this project find the saved frames on their own. It uses RenderDoc, which you install once in **Settings > Advanced** (**Download RenderDoc**). Open the Inspector from the same place with **Open Frame Inspector**, and use **‹ Settings** to go back.

### Graphics options

These are on the **Graphics** tab, except the last one. A switch that is off shows no status; one that is on shows **In game**, and **Ready to apply** while a change waits. Click **Apply to game** after changing them.

| Option | What it does |
|---|---|
| Softer tank and tree shadows | Smoother shadow edges. |
| Soft building shadows | Shadows of buildings, bridges and distant trees are sharp where they touch the ground and softer the higher the object is. Needs the game's Shadow Quality on Maximum. |
| Water trails for every tank | Every tank leaves wakes in shallow water, not only yours. |
| Smoother ground blending | Uses the RU client's setting for how ground textures mix where they meet. |
| Longer shadow distance | Shadows reach further: 300 m for tanks, 50 m for trees. |
| Sharper shadows far away | Keeps shadows sharp further away. Needs Longer shadow distance. |
| High-resolution shadows | Higher-resolution shadows. 3× is a good start; 4× needs a strong card. |
| Sharper building shadows (experimental) | Doubles the resolution of building and landscape shadows, for about 150 MB more video memory. Easiest to see when zoomed in on distant places. Off by default. Needs High-resolution shadows. |
| Video memory (in **Settings > Quality**) | Picked for you from your card: **16 GB or more**, **8 to 12 GB**, or **Less than 8 GB**. |

The three options that change the game program (Longer shadow distance, Sharper shadows far away, High-resolution shadows) only work on **EU client 2.4.2.1 #1011**. On other versions they stay off until the mod is updated. The texture features work on any version.

### The buttons

| Button | Use it to |
|---|---|
| **Apply to game** | Save your changes, build what's new or changed and put it in the game. It waits while World of Tanks is running. **Save for later** keeps your changes without applying them, and **Discard** drops them. |
| **Tools → Rebuild everything** | Build everything again if something looks wrong. |
| **Tools → Check installation** | Check that everything is installed correctly. |
| **Tools → Reload app** | Reload the app. |
| **Tools → Quit** | Stop the app. |
| **Remove everything** | Remove all WOT G.I.M packages from the game and put the original game files back (on the Graphics tab). Your settings and finished upscales stay on this PC. |

## After a game update

Close the game, open the app and click **Apply to game**. That's all.

## Uninstall

Close the game and the app, then uninstall from **Windows Settings → Apps**. The uninstaller restores the configured game and keeps the data folder with your settings, saved frames and texture cache.

## Something not right?

| Problem | Try this |
|---|---|
| The game isn't found | In **Settings > Game**, choose the main World of Tanks folder. |
| "File is in use" | Close the game and the Wargaming launcher, then try again. |
| Textures don't look sharper | Set Texture Quality to **Maximum** and get close to the tank. The game uses smaller textures at a distance on purpose. |
| I want proof it's working | Turn on **Size labels** for the tank and click **Apply to game**. Coloured labels on the tank show which texture size is loaded. Turn them off when you're done. |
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
python installer/build_installer.py         # build the installer (needs Inno Setup 6)
```

You can also skip the window: `python unified/unified_core.py --apply` does the same as **Apply to game**, and `--stock` the same as **Remove everything**.

When you run from source, your settings, cache and built mods stay in this folder.

**More to read**

- [Texture tools](textures/README.md)
- [Shadow, water and proxy tools](shadows/README.md)
- [Use your own textures](src_textures/README.md)
- [How the game loads textures](textures/docs/ENGINE_NOTES.md)
- [AGENTS.md](AGENTS.md): how the code is organised, and the rules for changing it
