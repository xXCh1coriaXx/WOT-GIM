# WOT G.I.M

**Graphics Improvement Mod for World of Tanks (EU).** Sharper tanks, better shadows, nicer water.

It uses AI to add detail to tank and camouflage textures, and gives you extra graphics options the game doesn't have. Don't like the result? One click puts the game back to normal.

![The Garage page with eight tanks, all up to date in the game](docs/images/garage.jpg)

## What you get

- **Sharper tanks.** Pick the tanks you want, and their textures are upscaled by up to 4× (8K at most).
- **Sharper camouflages and 3D attachments.**
- **Better graphics.** Smoother shadows that reach further, softer building shadows, extended reflections and water wakes for every tank.
- **Camera Studio.** Fly a free camera through your replays and make films with slow motion, blur and tank-mounted views.

You need Windows 10 or 11 (64-bit) and the EU version of World of Tanks. Upscaling runs on your own PC, on the graphics card, an Intel NPU or the CPU. The [changelog](CHANGELOG.md) lists what's new.

## Install

1. Download `WOT-GIM-Setup-<version>.exe` from the [latest release](https://github.com/xXCh1coriaXx/WOT-GIM/releases/latest) and run it. You don't need administrator rights.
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

![The Add tank page with flag, tier and class buttons](docs/images/add-tank.jpg)

That's it. Get close to your tank to see the difference.

## More you can do

**Camouflages.** In the **Garage**, open a tank and turn on **Make sharper** for the patterns it has equipped.

**3D attachments.** Click **Apply to game** once, start the game and wait for the Garage to load. The app then knows what your tanks have equipped, and you can turn on **Make sharper (2×)** for each attachment on the tank's page.

**Compare before and after.** Click any texture on a tank's page. Drag the slider, press **V** to switch between the original and upscaled version, and use **[** and **]** to change texture.

**Replays.** The **Replays** tab lists your battles by day, with the tank, map and (for battles recorded to the end) the result. Search, or filter by tank, wins, Ace Tanker and your own tanks, and sort by newest, damage or kills. Click a row to open that replay: it starts World of Tanks, which must be closed first.

**FSR 4.1 replays (developers only).** On a PC that has the FSR 4.1 lab (`fsr41-lab`, `fsr41-evaluation` and the `FSR41-Replay-C1` replay copy next to this folder), the Replays tab shows an **Open replays with FSR 4.1** switch. While it's on, clicking a replay (or **Open another replay…**) asks for confirmation and then plays it in that separate copy of the game with AMD FSR 4.1.2 Native AA (1440p, TSSAA Maximum, AMD sharpening 0.15, the game's sharpening off on FSR frames) and stock TSSAA as fallback. The switch is off whenever the app starts, and normal play and **Apply to game** never use FSR. The copy is EU 2.4.2.1, so only replays recorded in 2.4.2 can play; others are refused with the reason. The app copies the exact replay into the copy's `replays` folder for the run and removes it afterwards, and it never overwrites a different file with the same name. Your own mods (everything in the game's `mods\2.4.2.1` and `res_mods\2.4.2.1` folders, including the G.I.M graphics pack with Particle optimization V3) are copied into the copy after the lab's checks pass and removed when the run ends, so the first seconds of each run go to copying them (about 1.7 GB here). FSR keeps upscaling while the replay is paused. Turn on **Save frames with F10** as well to save frames with FSR in them; this needs the lab's capture build (`fsr41-lab/gate-c/build_capture.py`). At the end, the log says whether RivaTuner Statistics Server hooked the game and drew its overlay, with the FPS RTSS measured. Before starting, the app checks the lab files against the versions that passed testing, refuses links and a copy that overlaps your game folder, and waits until World of Tanks and the FSR worker are closed. The lab's own checks then run as before. FSR was only tested on the lab's Cliff replay; other maps fall back to stock TSSAA where the lab can't verify a frame. Close the game normally when the replay ends; the result and whether the copy's original proxy was put back appear in the log, and the full output is saved as `fsr_replay.log` in the data folder. The switch is hidden when the lab isn't there. Installed copies don't include the lab or any AMD files.

**Camera Studio.** In a replay, press **F3** to fly a free camera and **F4** to open the film window. The [Camera Studio guide](docs/CAMERA_STUDIO.md) explains every tab. It only runs in replays, never in a battle.

**Settings.** A list on the left: **Game** (folder and the PC check), **Quality** (the detail new tanks and camouflages get, and video memory), **Storage** (what is kept where, **Move…**, clean-up that says what it deletes, and each tank's finished upscales), **App** (start page, window options, version) and **Advanced** (which hardware upscales, folders, **Export diagnostics** for bug reports, Frame Inspector). An amber dot marks a section that needs you.

**Frame Inspector.** Save everything the game draws in one frame, for you or an AI agent to study. On the **Replays** page, turn on **Save frames with F10** (and untick **Load my mods** for a stock frame), click a replay, pause where you want and press **F10**. Agents that work in this project find the saved frames on their own. It uses RenderDoc, which you install once in **Settings > Advanced** (**Download RenderDoc**). Open the Inspector from the same place with **Open Frame Inspector**, and use **‹ Settings** to go back.

### Graphics options

![The Graphics page with the shadow options](docs/images/graphics.jpg)

These are on the **Graphics** tab, except the last one. A switch that is off shows no status; one that is on shows **In game**, and **Ready to apply** while a change waits. Click **Apply to game** after changing them. Each option is marked **Mod package** (only a `.wotmod` file) or **Game program** (changes `WorldOfTanks.exe` or adds the shadow proxy); **Standard (.wotmod only)** at the top turns the Game program ones off.

| Option | What it does |
|---|---|
| Softer tank and tree shadows | Smoother shadow edges. |
| Soft building shadows | Shadows of buildings, bridges and distant trees are sharp where they touch the ground and softer the higher the object is. Needs the game's Shadow Quality on Maximum. |
| Extended screen-space reflections (SSR) | Sharpens fine reflection detail and keeps reflections stronger near screen edges. GPU cost varies by scene. |
| Water trails for every tank | Tracked tanks leave wakes in shallow water. If trails are missing, use **Tools → Rebuild everything**. |
| Smoother ground blending | Uses the RU client's setting for how ground textures mix where they meet. |
| Longer shadow distance | Tank and dynamic object shadows reach 600 m. Fixed cascade weights keep nearby shadows detailed when the view widens. Use **Apply to game** again to update an older installation. |
| Sharper shadows far away | Keeps shadows sharp further away. Needs Longer shadow distance. |
| High-resolution shadows | Higher-resolution shadows. 3× is a good start; 4× needs a strong card. |
| Sharper building shadows (experimental) | Doubles the resolution of building and landscape shadows, for about 150 MB more video memory. Easiest to see when zoomed in on distant places. Off by default. Needs High-resolution shadows. |
| Particle optimization V3 (experimental) | Smoke and fire skip hidden pixels earlier, so dense effects cost less GPU time; they should look the same. Off by default, EU 2.4.2.1 #1011 only. Measured on saved Steppes frames (up to 0.3 ms less particle time on an RX 9070 XT), not yet in live play. Remove any standalone `WOT-GIM-particles` package first: the option shows **Duplicate mod** while one is installed. |
| Video memory (in **Settings > Quality**) | Picked for you from your card: **16 GB or more**, **8 to 12 GB**, or **Less than 8 GB**. |

Ambient occlusion uses the game's own shaders and graphics setting. **Graphics → Reflections** controls the SSR mod independently of tank shadows and water trails. It starts on for new profiles. Older profiles without a saved SSR choice inherit the tank-shadow setting. To restore the game's reflections, turn the switch off and choose **Apply to game**.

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

If the new game version isn't supported yet, a line at the top of the app says how many graphics options are paused. They are left out of the game until WOT G.I.M is updated, without changing your settings; tank textures and Camera Studio keep working.

## Uninstall

Close the game and the app, then uninstall from **Windows Settings → Apps**. The uninstaller restores the configured game and keeps the data folder with your settings, saved frames and texture cache.

## Something not right?

| Problem | Try this |
|---|---|
| The game isn't found | In **Settings > Game**, choose the main World of Tanks folder. |
| "File is in use" | Close the game and the Wargaming launcher, then try again. |
| Textures don't look sharper | Set Texture Quality to **Maximum** and get close to the tank. The game uses smaller textures at a distance on purpose. |
| Water trails are missing on other tracked tanks | Close the game and use **Tools → Rebuild everything**. The next game start takes a little longer. |
| I want proof it's working | Turn on **Size labels** for the tank and click **Apply to game**. Coloured labels on the tank show which texture size is loaded. Turn them off when you're done. |
| The uninstaller says the app is running | Close it from the tray icon too. |
| The app opens in a browser | Install Microsoft Edge WebView2 to get the normal window. |

## Before you use it

- Texture mods are ordinary `.wotmod` files. **Patching the game EXE and using the D3D11 proxy go beyond what Wargaming allows for mods, so you use those options at your own risk.**
- Some antivirus programs may flag the proxy file, `d3d11.dll`.
- This is a fan project. It isn't made, approved or supported by Wargaming. World of Tanks and its pictures belong to Wargaming.net. Nothing from the game is included here: the app reads the files of your own installation.
- The code is free to use, change and share under the [MIT licence](LICENSE), and comes without any warranty. [Third-party notices](THIRD_PARTY_NOTICES.md) lists the tools and AI models it uses, and who made them.

---

## For developers

You need Windows, Python 3.12 and the EU client.

```powershell
pip install numpy pillow pywebview==6.2.1   # exact versions are in requirements.txt
pip install -e .                            # once: makes the app's packages importable
python -m unified.web_gui --desktop         # run the app (--open uses a browser tab)
python -m unittest discover -s tests -q -b  # run the tests
python installer/build_installer.py         # build the installer (needs Inno Setup 6)
```

You can also skip the window: `python -m unified.unified_core --apply` does the same as **Apply to game**, and `--stock` the same as **Remove everything**.

When you run from source, your settings, cache and built mods stay in this folder.

**More to read**

- [Texture tools](textures/README.md)
- [Shadow, water and proxy tools](shadows/README.md)
- [Use your own textures](src_textures/README.md)
- [How the game loads textures](textures/docs/ENGINE_NOTES.md)
- [Graphics findings](shadows/docs/FINDINGS.md) and [frame analysis](frame_inspector/AGENT_GUIDE.md)
- [AGENTS.md](AGENTS.md): how the code is organised, and the rules for changing it
