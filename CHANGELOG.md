# Changelog

## 1.0.2 (13 December 2026)

**Graphics**

- Tank and dynamic object shadows now reach **600 m**, while trees keep the game's 12 m range. Fixed cascade weights keep nearby shadows detailed at wide camera angles. Use **Apply to game** to update an existing installation.
- Added an independent **Graphics → Reflections** switch for the SSR enhancement. Ambient occlusion now uses the game's stock shaders and setting.
- Fixed trembling in the replay Cupola camera.

**Reliability and tools**

- Improved package safety and settings handling during apply, reload and conflicting saves.
- Added an [offline frame-time report](textures/docs/STREAMING_FRAME_PACING.md) for comparing replay captures. Streaming variant checks now show the stored precache value and its type.

## Unreleased

## 1.0.1

- Fixed **Water trails for every tank** by refreshing the EU client's vehicle data cache when the installed water rules change. **Tools → Rebuild everything** also refreshes the cache after Safe Mode.

## 1.0.0 (11 December 2026)

**New**

- A new look inspired by the game, in four sections: **Garage**, **Graphics**, **Replays** and **Settings**.
- One **Apply to game** button. It says what will change, saves your settings and shows the progress on every page.
- Tanks show their real names, flags, classes and tiers, read from your own game. Search finds "E 50 Ausf. M" and "belier".
- The replay list shows the result, damage, kills and mastery badge of battles recorded to the end. Filter by tank or wins, and sort by damage or kills.
- Camera Studio: a film window for replays, with tank-mounted cameras, blur, slow motion and sound settings. [Guide](docs/CAMERA_STUDIO.md)
- **Sharper building shadows**, an experimental option that is off by default.
- The Garage guides you through the first start.

**Changed**

- Settings are in plain language, and the PC check is one line when everything is fine.
- **Restore Stock** is now **Remove everything**, and says what it removes.
- The Frame Inspector uses RenderDoc and moved to **Settings > Advanced**.

**Fixed**

- **Settings > Storage > Move…** really moves your finished upscales and packages. The old checkbox did nothing.
- The app no longer says "up to date" while it is still checking.
- The installation check reads the folder you chose for built packages.
- Uninstalling works again. In 0.9.0 it always stopped, so update to 1.0.0 first and then uninstall.
- Leftover temporary build files are cleaned up.

**Removed**

- Detailed Ground Relief, for now.

After updating, close the game and click **Apply to game** once. Your settings and finished upscales stay.

## 0.9.0 (10 December 2026)

- Frame Inspector, Terrain Blending, and replays from current game versions.
- Removed Max Frame Latency and the WoT Perf companion app.

## 0.7.0 (7 December 2026)

- First Windows installer, with the Setup Assistant.
