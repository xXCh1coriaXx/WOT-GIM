# Picture guide

From download to your first sharper tank. Follow the numbers in each picture.

[Install](#1-install) · [Get ready](#2-get-this-pc-ready) · [Add a tank](#3-add-a-tank) · [Graphics](#4-pick-graphics-options) · [Apply](#5-apply-to-the-game) · [Play](#6-play) · [Update](#update-from-an-earlier-version) · [After a game update](#after-a-game-update) · [Lite](#wot-gim-lite) · [Remove](#remove-the-mod)

You need Windows 10 or 11 (64-bit) and World of Tanks EU. Keep 20 GB free for finished textures.

## 1. Install

1. Download `WOT-GIM-Setup-<version>.exe` from the [Releases page](https://github.com/xXCh1coriaXx/WOT-GIM/releases) and run it.
   Only want the graphics options? Take `WOT-GIM-Lite-Setup-<version>.exe` instead, see [WOT G.I.M Lite](#wot-gim-lite).
2. If Windows SmartScreen shows a warning, click **More info → Run anyway**. It appears because the installer is not signed.
3. Choose a **data folder** on a drive with enough free space. Your settings and finished textures go there.
4. Open **WOT G.I.M** and press **Start**.

<img src="images/guide-1-welcome.jpg" alt="Welcome window with an arrow to the Start button" width="100%" />

## 2. Get this PC ready

The app finds your game and lists what is missing. On a new PC that is usually two things, about 199 MB in total:

| Download | What it is |
|---|---|
| **AI upscaling** (54 MB) | Microsoft DirectML and ONNX Runtime, which run the AI on your graphics card |
| **AI models** (145 MB) | The trained files that sharpen the textures |

They go into the WOT G.I.M folder. The game does not change until you press **Apply to game**.

<img src="images/guide-2-get-ready.jpg" alt="Settings page: 1 check the game folder, 2 press Install what's missing, 3 press Next" width="100%" />

If the folder is wrong, press **Find it** or **Change…**.

## 3. Add a tank

Start with one or two tanks you play often. Each tank adds build time and disk space.

<img src="images/guide-3-add-tank.jpg" alt="Tank list: 1 type a tank name in the search box, 2 press Add on the tank card" width="100%" />

## 4. Pick graphics options

This step is optional. The default choices are fine for a first try.

<img src="images/guide-4-graphics.jpg" alt="Graphics page: 1 pick a group, 2 use a preset, 3 or switch on a single option" width="100%" />

- **Mods only** uses normal mod packages.
- **Everything stable** also turns on the options marked **Game program**. These change the game program itself, go beyond what Wargaming allows for mods, and are used at your own risk.
- **Game default** turns everything off.

[What every option does](../README.md#graphics-options)

## 5. Apply to the game

**Close World of Tanks first.** Then press **Apply to game**. The first build can take a while, because the textures are made on your PC.

<img src="images/guide-5-apply.jpg" alt="Garage page: 1 Review changes shows what will change, 2 Apply to game installs it" width="100%" />

When it is done, the Garage says **Your game is up to date**:

<img src="images/guide-6-done.jpg" alt="Garage page saying Your game is up to date" width="100%" />

## 6. Play

Start World of Tanks and set **Texture Quality** to **Maximum**. Lower settings do not show the sharper textures.

If something looks wrong, open **Tools → Check installation**:

<img src="images/guide-7-check.jpg" alt="Tools menu: 1 Check installation, 2 Quit" width="100%" />

Closing the window can leave the app running in the tray. **Tools → Quit** closes it fully.

## Update from an earlier version

1. Close World of Tanks and quit WOT G.I.M from its tray icon.
2. Download the new installer and run it. Keep the same data folder, so your tanks, settings and finished textures stay.
3. Open WOT G.I.M and press **Apply to game**. The app rebuilds what the new version changed.
4. Open **Tools → Check installation** to confirm that every check passes.

## After a game update

1. Close World of Tanks.
2. Open WOT G.I.M and press **Apply to game** again.

If the new game version is not supported yet, **Game program** options pause until the next WOT G.I.M release. Tank textures keep working.

## WOT G.I.M Lite

Lite is the same app without the Garage and without texture upscaling. Use this guide without steps 2 and 3: check the game folder, pick your graphics options and press **Apply to game**. It has no AI downloads and uses little disk space, and **Texture Quality** can stay as it is.

You can have both apps installed, or move from one to the other. They share one data folder, `%LOCALAPPDATA%\WOT-GIM`, so your game folder, graphics options and app settings are the same in both. Lite never changes the tanks, camouflages, upscaling settings or finished upscales of the full app.

- Only one can be open at a time. Quit the first one, also from its tray icon, before you open the other.
- The last **Apply to game** wins. Applying with Lite removes the tank textures of the full app from the game, after asking. Your tank list stays, and **Apply to game** in the full app puts the textures back.
- Removing either app puts the original game files back and keeps the shared data folder. If you keep the other app, press **Apply to game** in it again.
- Lite can't move the data folder. Use **Move…** in the Settings of the full app, or choose the folder when you install.

## Remove the mod

**Only from the game:** close World of Tanks, open **Graphics**, scroll to the bottom, open **Remove everything from the game** and press the button. Your settings and finished textures stay on the PC.

<img src="images/guide-8-remove.jpg" alt="Bottom of the Graphics page with an arrow to Remove everything" width="100%" />

**The whole app:** close World of Tanks, quit WOT G.I.M, then uninstall it in **Windows Settings → Apps**. This also puts the original game files back.

## Still stuck?

See the [FAQ](../README.md#faq) or [report a problem](https://github.com/xXCh1coriaXx/WOT-GIM/issues) with your game version, graphics card and a screenshot.
