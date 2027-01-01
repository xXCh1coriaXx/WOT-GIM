# Changelog

## 2.0.0-beta.5

Beta 4 was not published; its changes are part of this version.

### Release note

- **For:** World of Tanks EU **v.2.4.2.2 #1018**. Game version 2.4.3 is not supported yet.
- **Updating from beta 3:** close the game and WOT G.I.M (including the tray icon), run the new installer, keep your data folder, then click **Apply to game**.
- **Pre-release builds:** if you used one with track mud turned on, click **Apply to game** once, because the old ground data is rejected.
- **Highlights:** experimental realistic wet tanks, 3D mud and snow on tracks and track motion blur (all off by default), steadier water, better tank shadows, and less CPU time for sharper building shadows.
- **Unsigned:** Windows SmartScreen or an antivirus program may warn about the installer and the native DLLs.

### Changes

**WOT G.I.M Lite**

- There are now two installers. **WOT G.I.M Lite** is the same app with no Garage, no texture upscaling, no AI downloads and little disk space. Graphics options, CPU optimizer, Camera Studio and Settings are all there.
- Lite can be installed next to the full app, and both share your graphics options and app settings. Lite leaves the full app's tanks, camouflages and finished upscales alone. Open one at a time: the last **Apply to game** wins, and removing either one puts the original game files back.

**Water and wet tanks** (measured on captured frames; water checked in a battle on Lakeville)

- **Steadier water:** with **Enhanced water surface, waves & foam** on, glints and reflections on moving water shimmer about 10 to 20% less in most captured views, at the same GPU cost. Water that was already calm stays the same. Distant small waves look a little flatter.
- **New wake and foam** (new, experimental, off by default; needs **Enhanced water surface, waves & foam**): tanks in water leave white, broken froth, muddy water and ripples. About 0.08 ms of GPU time with a wake close to the camera in two captured frames (RX 9070 XT, 1440p).
  Known limits: froth can lie on very shallow water at the shore. Seen in the game on one map and one light.
- **Moving tanks in water reflections** no longer leave holes in front of them and a ghost behind them.
- **Reflection brightness:** the blurriest reflections were about 5% too dark and slightly yellow; they now keep the scene's brightness.
- **Wet hulls last longer:** with **Water trails for every tank** on, a tank that leaves a ford dries over about a minute, exposed plates first and crevices last, instead of being dry after about 20 seconds. A tank standing in water stays wet. No GPU cost.
- **Realistic wet tanks** (new, experimental, off by default; checked in one replay): armor gets dark and wet as high as the water reached, and deep water also soaks turret and gun. A closed film of water slides off in the first second, breaks into thin streams for a few seconds and ends in small trickles and drops. Streams bend when the tank tilts or speeds up, and big ones run faster than small ones. Tanks farther away only turn dark and glossy. Armor dries in about 26 seconds, seams last; wheels and tracks glisten. Decals take on some of the finish of the paint below them. About 0.3 ms of GPU time for your own wet tank at the usual distance and up to 0.7 ms when it fills the screen, in captured frames (RX 9070 XT), about 90 MB more mod files.
  Known limits: one wet level for the whole tank, so a tank that only dips its nose gets wet all around. Some hull materials only get the wet line without running water. Road wheels that the game draws separately dry in about a minute. Without **Water trails for every tank** the look ends after about 22 seconds. Turning the turret does not bend its water. Streams and glints stay faint on shaded plates. Seen in the game on one tank, one map and one light.

**3D mud and snow on tracks** (new, experimental, off by default; drawn in a replay, movement and pause fixes not tried in the game yet)

- Tracks and wheels start every battle clean and pick up what the tank drives over: soil, grass, sand, stones or snow, changing over about 15 m. Little sticks on stone and roads, much on soft or wet ground. Water makes it wet, and a longer wade washes it off.
- Your tank gets the full detail and other tanks a cheaper version that they share by tank type. It cost 0.02 to 0.09 ms of GPU time on four saved frames. Needs **High-resolution shadows**.
- The switch is on **Graphics > Experimental**. After a game, its status tooltip says whether mud was drawn, or what was missing.

**Track motion blur** (new, experimental, off by default)

- Moving track links, wheels and the mud on them blur along their motion, like on film. The top of the track blurs most, the part on the ground stays nearly sharp, and everything else stays sharp. A slider sets the strength.
- Slow replays blur as much as normal speed. Works with any anti-aliasing setting. It cost 0.15 to 0.3 ms of GPU time in a replay (RX 9070 XT, 1440p). Needs **High-resolution shadows**.
- Water spray, smoke and dust in front of the tracks stay sharp.

**Performance and fixes**

- **Turn everything on:** after **Welcome** or **What's new**, a pop-up offers the **Everything stable** preset once, unless it is already on. It asks for the same confirmation as the preset button and changes nothing in the game until **Apply to game**.
- **Faster first start:** after installing, after a game update and after **Rescan**, looking up equipped 3D attachments takes about a quarter of the time it did (20 s to 5 s on the PC it was measured on).
- **Sharper building shadows** uses less CPU time: its shadow job took 0.79 ms per frame in a heavy part of one Cliff replay and now takes 0.36 ms (0.19 ms with the option off). The list of scenery it draws is updated instead of rebuilt. Offline the result is byte-identical; frame rate lows stayed within run-to-run noise (one run each).
- **Faster bushes** is removed. It never skipped a leaf in the game and still cost about 0.02 ms of GPU time per frame. A working version saved nothing and left holes in bushes. The picture does not change, and saved settings drop the option by themselves.
- **TAA V8:** no more fine weave pattern in skies and other even areas, or blocky, flickering smoke, on maps with an unusual exposure setting. Other maps look the same. No GPU cost.
- **Crisp own-tank shadows** in replays no longer creates its working buffers again in every frame.
- The small game script that follows your tank for **Crisp own-tank shadows** no longer runs every frame when that option is off, and does less work per frame when it is on.
- **NVIDIA cards, sunny scenes:** scenery shadows are no longer drawn a second time for a shortcut that is not in use.
- **Preview pictures** of camouflages, textures and attachments show a loading ring until they appear.
- **Comparison pictures:** new ones for **Realistic wet tanks**, **3D mud and snow on tracks** and **Track motion blur**, and updated ones for the water reflections.
- **Better reflections** asks the graphics driver for the current target once per target, not before every draw.
- **Smoother tank animation uploads** (new, experimental, off by default) hands tank movement to the graphics card through several buffers in turn. It can reduce stutter in big fights on some graphics cards. Same picture; tried in one replay, on an RX 9070 XT only. Needs **High-resolution shadows**.
- **Faster render-state lookup** (new, experimental, off by default) skips a calculation the game repeats for everything it draws. Same picture. Needs **CPU & frame-time optimizer**.
- **CPU & frame-time optimizer** no longer remembers an outdated colour-blind setting.
- **Intel graphics:** a shortcut that skips repeated texture uploads could leave the game with an out-of-date texture on Intel cards. It is now off there; NVIDIA and AMD cards keep it.
- **Frame Inspector:** on a PC without earlier RenderDoc settings, RenderDoc no longer stops at an "Error loading config" window. A settings file left that way by beta 3 is repaired.
- **Preview pictures:** camouflage, texture and attachment pictures show a loading ring until they load.
- **After a reinstall,** **Apply to game** now says to press **Install what's missing** when the AI texture runtime is not there, instead of "No module named 'onnxruntime'".
- **Uninstalling** also removes the app's browser cache (about 100 MB), which used to stay behind.

**Tank shadows** (needs **High-resolution shadows** and **Adaptive sniper shadows**)

- **Zoomed and moving:** the sharp shadow area now stays still while a tank moves inside it, so shadow edges flicker much less.
- **Large maps:** the sharp area was aimed at the wrong distance on maps with a longer view range. It now lands on the tank at every zoom level.
- **Wide camera close to a tank:** the sharp area ends just behind that tank, for up to 3.6 times finer shadows with the same video memory.
- **First sniper zoom:** the shaders for the sharp shadow area are now made before you zoom, so the first zoom no longer waits for them.
- **Backing the camera up:** a tank 20 to 40 m away no longer drops to the coarser shadow area as soon as it passes 20 m.
- **Lit armour** no longer shows fine stripes where the shadow map is coarse.
- **Crisp own-tank shadows** in replays now cover every tank near the camera, with longer and finer shadows. A two-pass compute tile cull and 8-step depth chunking cut replay contact-shadow GPU time by ~72–73% on an RX 9070 XT (median 0.469 to 0.125–0.130 ms, every capture faster) while a monotonic ray-end envelope stops multi-step tail hits from compounding back to solid black at the ray end. On NVIDIA cards the pass now draws only the parts of the screen near a tank: 14% less time for that pass on an RTX 2070, same picture. **Replay cost:** on that card at 1920x1080 a replay frame takes about 0.2 to 0.3 ms (3 to 4%) more GPU time than in beta.3, all of it from these shadows; turn **Crisp own-tank shadows** off to get it back. Live battles keep beta.3's own-tank shader.
- **Smoother shadow joins:** vehicle shadow cascades now use a C2 quintic box fade and a smooth final-distance fade (97–100% of dynamic shadow distance, e.g. 582–600 m at 600 m) in `shadow_resolve.hlsl` with identical detail outside the join areas.
- **Less overhead:** on AMD cards, scenery shadow filtering (`scenery_shadow_amd.hlsl`, −13.1%, 0 diff), parallel tree-reduction tank probing (`kTankProbeAmdCs`, 0.045 to 0.023 ms up to 1440p), and volumetric early-exit (`shadow_resolve.hlsl` #1, −3.7%, 0 diff) cut non-caster outside-replay shadow GPU time by ~11% (same pixels). Proxy shadow CPU overhead is roughly halved (probe readback 61.1 to 14.5 µs bit-identical over 120k steps; wrapper calls 43.5 to 38.5 µs).

## 2.0.0-beta.3

### Release note

- **For:** World of Tanks EU **v.2.4.2.2 #1018**. Game version 2.4.3 is not supported yet.
- **Updating from beta 2:** close the game and WOT G.I.M (including the tray icon), run the new installer, keep your data folder, then click **Apply to game**.
- **Highlights:** faster graphics code on NVIDIA cards, a fix for Apply failing on some tanks, a restyled Camera Studio with motion presets, and a clearer first run.
- **Unsigned:** Windows SmartScreen or an antivirus program may warn about the installer and the native DLLs.

### Changes

**Graphics and performance**

- **NVIDIA cards:** more of the game's ground, leaf, lighting, smoke, shadow and interface passes skip work that does not change the picture, and soft scenery and vehicle shadows use faster code. Measured pass times are in [docs/PERFORMANCE.md](docs/PERFORMANCE.md). Other cards keep their own shaders.
- **Faster bushes** now stays off on NVIDIA cards, even when the option is on, because it costs more there than it saves.
- **FPS charts:** **Graphics → CPU & frame-time optimizer → More** shows the measured frame rates with and without the optimizer, and the whole mod against the stock game.

**Tanks and first run**

- **Apply no longer fails** with "Invalid value specified with -f (DX10)" on tanks whose normal maps are BC7. They are now built as BC7.
- **First run:** Sync Garage waits for the game's item list instead of giving up silently; Welcome, Add tank and Sync Garage say what the first Apply does; build progress follows texture size and moves tile by tile.

**Camera Studio** (turn it on and **Apply to game** again to update)

- The window now uses the app's colours, with reordered pages and a **Keys** tab in place of the **?** button.
- Pausing keeps your replay speed, and the flying speed slider covers 0.2 to 120.
- Far-off shots and blasts shake the camera much less; a bigger gun shakes longer and is felt farther.
- The free camera shows the normal shot effects, and blasts move the grass and bushes again.
- **Oscillating turrets** (AMX 13, AMX 50 B, EMIL and others): **Cupola** and **Attach → Turret** now follow the turret as it tilts with the gun.

**App**

- Changing texture **Detail** (or other build settings) and saving now marks the affected camouflages and tanks for rebuilding.
- One music switch, **Background music**; **Mute music** is gone.
- TAA V8 sharpness now starts at **3** instead of 0; a saved value is kept.
- **Background music** is now on by default; a saved choice is kept.
- An optional Ko-fi support link; web links open in your browser. Garage music resumes after a reload.

**Studio tools, diagnostics and fixes**

- **Camera motion** · In the Camera tab, try Cinema, Realistic, Action or Steady. Custom restores your last manual motion settings in this replay.
- **Replay controls** · In Time, Back defaults to 5 seconds. Choose 1, 3, 5 or 10 seconds and wait 1.5 seconds between rewinds. Studio blocks timeline rewinds over 10 seconds because they can crash WoT. For longer jumps back, restart the replay and jump forward. The game's own controls are unchanged.
- **Apply** · The app shows elapsed time from when it starts watching a job. Confirmed changes show the duration in the Garage.
- **Settings → Advanced** · Reopen What’s new or export a local diagnostics ZIP. The report includes hardware, display drivers, versions and the latest job status. Review the files before sharing.

- **Camera Studio sound:** the studio's own tank sounds are put away for now. The **Audio** tab sets the game's own volumes.
- **Package conflict fixed:** a tank's own 3D style could be packed twice, in the tank's package and in `wotgim_attachments.wotmod`. The game then showed "Package ... ignored due to conflict" and skipped the tank. Textures of an enabled tank now stay in that tank's package only.
- **Keep original:** the Garage notice about new customization can be dismissed for good. Only items found later are announced.
- **Garage music** fades out while the app isn't in front, while a replay starts and while the game runs, then continues where it stopped.

## 2.0.0-beta.2

### Release note

- **For:** World of Tanks EU **v.2.4.2.2 #1018**. Game version 2.4.3 is not supported yet.
- **Updating from beta 1:** close the game and WOT G.I.M (including the tray icon), run the new installer, keep your data folder, then click **Apply to game**.
- **Highlights:** reflections and water (SSR v3.5), TAA V8, a faster and clearer app with bulk tank actions and a guided setup, less processor work per frame, and safer Restore and uninstall.
- **Off by default:** Better reflections (including the new water surface), TAA V8, Faster bushes, and everything else marked *experimental*. Turn them on under **Graphics**.
- **Unsigned:** Windows SmartScreen or an antivirus program may warn about the installer and the native DLLs.

### Changes

- **UI unification, performance & bulk workflows (`GUI-038`, `GUI-039`):**
  - **Unified styling & menus (`GUI-038`):** unified full-bleed animated banners, shared card/radio styling, rapid 90 ms opacity transitions, and right-click context menus (`js/context_menu.js`) with native input passthrough. Cut UI startup latency by ~50% and tab-switch latency by ~28% via deferred boot, Garage memoization, and `content-visibility` (also fixed welcome dialog positioning, memoization refs, hover clipping, and `pagehide` flush).
  - **Garage Select & Bulk actions (`GUI-039`):** added **Select** mode (`Esc` exits), **Bulk** menu (incl. **Select all shown**, **Clear selection**, and **Remove selected…**), right-click **Remove tank** / **Rebuild** / **Select** (with Select/Deselect toggle and Open tank in Select mode), aligned checkmarks, WoT radio buttons, Graphics search polish, and deduplicated `pages.css`.
  - **Add Tank overhaul (`GUI-039`):** paginated catalog (`#catalogPager`), ascending tier filter pills (`I → XI`), click-to-pick multi-select with **Select all shown** and a sticky **Add** bar, and compact **Already added for upscaling** cards pinned at the bottom.
  - **Missing AI tools:** when tanks are already set up but the AI tools are not installed (for example after a reinstall that kept your data), the Apply area now offers **Install what's missing** instead of failing late. The prompt lists what it installs and the download size.
  - **UI fixes:** fixed stuck cancel state, deduplicated and repositioned toasts, sanitized stale running/queued jobs when the server reports `job_running=false`, made **Tools → Reload app** land on the main Garage page, and updated frontend behavioral tests.

- **Reliability, storage, installer & Rust host hardening:**
  - **Recovery & migrations:** preserved conflicting packages during recovery with idempotent rollback retries; published one-time config migration backups without overwriting another writer in Python and Rust.
  - **Storage & cache safety:** preserved changed storage files and prevented migration destination collisions, rechecked storage settings and cancellation before switching paths, serialized worker/CLI builds with shared-cache maintenance/cleanup/quarantine locks, kept prior orphan exports, and isolated repeated quarantine batches.
  - **Installer & worker:** validated downloads before publishing, preserved previous installer stages on failure, locked shared installer artifacts through staging/manifest/compilation, reaped failed helper processes, propagated scheduler failures, and isolated parallel log fragments.
  - **Memory, polling & Rust host:** released stale inference state and tile buffers, reused DXGI `ctypes` declarations, shared overlapping game-running requests, rejected missing results and late worker failures in the Rust host, and refreshed package hashes/metadata on explicit rescan while invalidating storage cache after pruning.
  - **Checks & tests:** kept `quick_check` JSON/exit status consistent at timing limits, isolated budget tests from inherited MCP fixture paths, recognized IDs assigned to newly created DOM elements in UI checks, and updated `test_cp4_regression` for ambience-only audio (`GUI-037`). Also guarded unverified pending details and kept the CPU optimizer label accurate (`GUI-036`).

- **Garage, Graphics & Settings QoL (`GAR-004`, `GAR-006`, `GAR-012`, `GUI-008`, `GUI-009`, `GUI-034`):**
  - **Style names (`GAR-006`):** fixed `outfit.id` lookup in `mod_wotgim_garage.py` and added `scripts.pkg` + `lc_messages/*.mo` style resolution so Garage cards and tank headers show real equipped style names instead of legacy corrupt item names.
  - **Favorites & recently played (`GAR-004`):** star favorite tanks (persisted in `gui_state.json` via `/api/ui-state`), filter by **Favorites** or **Recently played** (30 days from `.wotreplay` timestamps), sort by recently played, and search by equipped style name.
  - **Not-in-garage storage recovery (`GAR-012`):** **Settings → Storage → Finished upscales per tank** highlights configured vehicles absent from your active EU Garage snapshot, totals exclusive reclaimable bytes (shared files stay), warns on stale snapshots, and offers confirmed per-tank or batch cleanup.
  - **Measured cost chips (`GUI-008`):** **Graphics** options show sourced VRAM/GPU measurements with hardware and saved-frame scope; unmeasured options are labeled **Cost not measured**.
  - **Hardware recommendations (`GUI-009`):** **Settings → Quality → Recommended for this PC** suggests draft-only profile, detail scales, upscaling mode, and hybrid E-core settings based on detected VRAM, DirectML readiness, and CPU topology.
  - **Single Gunmetal theme (`GUI-034`) & Development tab:** removed extra accent palettes; reorganized the read-only **Development** tab into 6 plain-English areas with a grouped **Right now** view that hides parked/rejected/superseded noise by default.
  - **UX polish:** added Garage **Clear** filter button (and inline empty-state clear), tightened narrow-width filter wrapping, updated loading tips, and only says "once installed" for Camera Studio when it isn't installed yet.

- **GUI polish and stability (`GUI-025`–`GUI-033`):**
  - Fixed SSE, audio, replay, subpage and modal edge cases, and added a TOCTOU guard in `publish.py`.
  - Refined sober classic WoT styling, dynamic Graphics counters, metallic replay ribbons/dates, `.wipe-bar` comparison bar and clickable alert badge.
  - Added fluid layouts from `21:9` ultrawide down to `640px` and short viewports.
  - Simplified audio to background music only (`garage_ambience.*`), dropping legacy `sfx`, `notifications`, `sfx_volume` and `notification_volume` keys from `/api/ui-state`.
  - Aligned UI copy to US English.

- **Security:** a web page open in your browser could ask the running app for a file on another computer, and Windows would then try to sign in to that computer. The app now refuses such requests before opening anything.
- **Restore and uninstall:**
  - Both work again after a game update. The mod's own DLL and INI files are removed, and a game program the app does not recognise is left alone.
  - Another tool's files in the game folder no longer make Restore fail or stop the uninstaller. They stay where they are and the log lists them. The same goes for your own game configs and for password-protected mods.
  - Restore also removes this app's packages from older `mods` version folders, and after a game update the log lists anything it left behind.
  - Uninstall restores every game client the app applied mods to, starting with clients you Apply to from now on. A leftover folder without the game no longer blocks it.
  - Uninstall deletes the undo copies of the game program (about 160 MB) once the game is restored.
  - If the settings file is damaged, the uninstaller restores the game folders Apply recorded. With none recorded, it asks before it continues without restoring.
- **After a game update,** turning every Game program option off and pressing Apply now removes the app's DLL and INI files. Before, Apply refused that step and only Restore could do it. The command-line `--apply` skips these options with a message instead of failing.
  - The app compares the full game build, as Apply does, and not only the `mods` folder name. An update that keeps the folder name no longer leaves an Apply that can never finish.
  - Another tool's `d3d11.dll` or `version.dll` is no longer mistaken for this app's, and options that are all off no longer show a game version warning.
- **Fixes:**
  - Moving the storage folders stops before copying if a different file with the same name is already there. It used to overwrite that file.
  - A blocked settings save now gives an error instead of possibly leaving a half-written file.
  - A new install starts with no camouflage selected and a streaming profile that fits your graphics card.
  - "Sharpened before" now appears for textures already in the cache.
  - Adding, changing or removing your own camouflage image now marks the camouflage package for a rebuild. If you already use one, this happens once after the update.
  - Work folders left behind by an interrupted build are cleaned up.
  - Setup refuses a colour model download that does not match the expected file.
- **Shadows and reflections:**
  - **Crisp own-tank shadows** no longer blink for single frames while your tank moves. In one replay they dropped out about 100 times in 40 seconds; after the fix, not once in over three minutes.
  - The mod no longer touches a graphics device the game has already closed, which could crash the game when it reset or quit.
  - If the graphics card has no room for the enlarged shadow maps, the game's own size is used instead of passing the error on to the game.
  - Reflections near the bottom edge of the screen no longer miss objects at resolutions such as 2560×1440.
- **Interface fixes:**
  - Closing the minimized app with unsaved changes shows the question. Before, the window disappeared and the app kept running.
  - Closing the app during a build hides it in the tray, as intended. Before, the window stayed open.
  - If the app's page has stopped responding, answering **Yes** to closing it closes the app at once instead of asking again.
  - Going back to a tank that is still loading shows its own textures.
  - Keyboard focus stays where it was after you change styles, camouflage or attachments.
  - A failed job stays named in the footer, and defeats in the battle list are easier to read.
  - Notifications make a sound without a sound file, and Settings says where to put your own background music.
  - The Development task list keeps its scroll position.
- **New vehicles and automatic install:**
  - A tank you bought before opening the app is no longer missed: your choice for new vehicles (enable, skip or ask) now applies to it too.
  - With several accounts, that choice goes to the account the Garage data came from, not the one selected in the app.
  - After **Remove everything** or a game update, automatic install waits for your next Apply. Before, it could put a mod back into the clean game, or hide the reminder to Apply again.
  - Prepared vehicles no longer stay on "Ready for Apply" after an Apply, and paused jobs say when to choose **Retry**.
- **CPU optimizer, less work per frame** (measured in replays on an i7-10750H, not yet in a live battle):
  - Hidden battle interface panels are no longer recalculated every frame; each is updated when it is shown (`UiHiddenOpt`). A checking build compared about 780,000 element positions in two replays, on Great Wall and Steppes, and found no difference.
  - The graphics card no longer draws steps that cannot change the picture: tank outlines while none are shown, lens flare with nothing bright, the interface layer while it is blank (`LosslessGpuOpt`). The colour grading reads the scene directly instead of a copy. Ground, wall and leaf shaders skip texture reads with no weight, and their test pictures match the game's exactly on an RTX 2070 and an RX 9070 XT. This part comes with **High-resolution shadows**.
  - Interface lists are loaded into memory shortly before they are needed: about 1% less processor time per frame on an i7-10750H, and 3 to 4% shorter frames on a Core Ultra 5 250K Plus.
  - On processors with efficient cores, worker threads look for work a little longer before they sleep (0.7 to 1.8% shorter frames on a Core Ultra 5 250K Plus). Other processors are unchanged.
  - All optimizations together, against the stock game in replays on Great Wall and Steppes (RTX 2070 laptop, two runs each): 14% and 13% less processor time per frame in a small window; at 1080p 7% and 6% less GPU time, a 16% and 21% higher 1% low, and a 24% and 25% higher 0.1% low.
  - When a tank appears, its description is read once instead of twice, and its paint data is no longer worked out twice (part of `PythonEnterOpt`).
- **CPU optimizer:** removed the custom memory allocator and the `RenderSyncOpt` experiment, which were already switched off, and `AutoExitBattleSec`, which did nothing. Installed copies show as out of date until the next Apply.
- **Comparison pictures:** the Graphics page now shows moving shadows without and with the mod, from the same replay moment. **Compare shadows** opens them larger.
- **Extended scenery detail** (in a replay on Cliff the picture looked the same with it on and off) costs less processor time: the shadow index it enlarges is filled with a faster loop, with identical shadows. In two replays each way on one PC, a frame took 5.05 ms instead of 5.32 ms to prepare (4.42 ms with the option off).
- **Development:** the spike profiler (`Profile=1`) also samples the TBB worker threads, and `ProfileFromFrame` lets it record the start of a battle.
- **Shader fixes and speed** (pictures checked in replays on nine maps; times measured on one saved frame at 2560×1440):
  - **Faster bushes** skipped no leaves in that frame, because the game builds its depth picture twice and the second build threw the result away. It now keeps the result. It stays off on NVIDIA cards, where it costs more than it saves (about 0.05 ms per frame on an RTX 2070).
  - **Crisp own-tank shadows** are drawn only around the tank: with a test tank over a ninth of the screen, 0.137 to 0.077 ms on an RTX 2070 and 0.044 to 0.024 ms on an RX 9070 XT, with the same picture.
  - **Realistic soft shadows** take 4% less time on an RTX 2070 (0.613 to 0.588 ms) and 0.6% more on an RX 9070 XT, with the same picture.
- **Weaker PCs** (not yet tried on one): on processors without efficient cores, **Efficient cores only** now lowers the priority of the texture threads instead of doing nothing. The app's status reports the same processor layout and worker count the builder uses. The status call no longer re-reads the shadow proxy and its sources every time.
- **Tank upscaling on 8 GB cards:** AI models that were swapped out stayed in video memory while textures still used them, and more copies were loaded on top. In one test on an RTX 2070 the card was full, Windows reset it, and the build finished on the processor in 28 minutes. A model now leaves only when nothing uses it, and the next one waits. The same tank takes about 79 s and 3.1 GiB of video memory, with the same textures at every setting tested. Cards from 8 GB now keep two models loaded instead of one, which saved 7% on one tank and nothing on two at once. Only tested on that card with the game closed; it needs 1.4 GiB more than one model.
- **Graphics card:** builds now use the fastest card by default (**Automatic**) instead of the first one Windows lists, which on many laptops is the integrated chip. A card you chose yourself is kept. A saved `0` from before counts as Automatic. The DirectML status no longer reports "not ready" before the PC has been checked.
- **Fixes:** automatic installation of a single tank no longer stops with an error on a supported game client. On an unsupported client it pauses, as intended. A garage sound that isn't installed no longer counts as an error.
- **Easier to use** (not yet tried in the app window): background music plays on every page. The first run is three steps (your game, pick tanks, Apply). Apply says what you can do while it works, that your changes are in the game, or what to try after a failure. Graphics has three presets (**Game default**, **Mods only**, **Everything stable**, replacing **Standard (.wotmod only)**), "Needs …" tags and shorter descriptions with **More**.
- **Better reflections (SSR v3.5) with a new water surface** (SSR-022, pictures checked in replays on nine maps): reflections now have three parts you can switch on their own: reflections on surfaces, reflections on water, and an experimental new water surface. The new surface has finer waves near the camera that fade with distance, foam with real texture and highlights, a clearer shallow shoreline and steadier reflections; each map keeps its own water colour. It also puts sharper shore foam textures in the Graphics pack, made on your PC from the game's own files. Any water shader the app does not know stays stock. New before/after pictures under **Graphics**.
- **Fixes, SSR v3.4** (SSR-021, pictures checked in replays on nine maps): blurry reflections on rough surfaces and water no longer read empty or outdated pictures. The game's vertical blur was still drawn over the reflection levels the shadow proxy had already filled. The proxy also keeps its water reflection history between frames now; it was dropped at the end of every frame. Water also no longer shows black or wrong patches where it reflects something that just came into view while the camera turns.
- **Better reflections (SSR v3.4, SSR-020):** replaced legacy SSR v2.7, SSR v3.1, retired `water_planar`, and Extended SSR shader overrides with unified proxy **SSR v3.4** (`SSRv34=1`) covering both water and glossy/Glacier ice reflections via fixed-point distance marching with sky-hit rejection, double-buffered prior-depth disocclusion resolve, fused compute pyramid filters (12 draws → 3 CS per chain), and receiver-assisted water recovery (`0.78x` native mean GPU cost on RX 9070 XT 1440p, `0/24` frames slower than native). Also preserves Camera Studio when launching captures with **Load my mods** unchecked and moves staged captures to external storage asynchronously.
- **CPU optimizer and shadow proxy** (ran in replays on nine maps with clean pictures): the game's Flash HUD animations (minimap, markers) now wait only in frames that are heavier than usual, instead of in most battle frames, and no longer lose animation time. The wait is about 50 ms at most at 165 FPS, plus a frame or two at lower rates. The crosshair never waits. Tank dirt can no longer be held back without limit, and damage marks and other tank updates are never skipped. The proxy no longer flushes the GPU command buffer on every repeated query poll, and the own-tank shadow helper creates less garbage per frame. Rebuild and apply the **Game program** options to use it.
- **CPU optimizer** (CPU-013; compared in two replays, three times each way, on one PC: the frame in which a tank appears took 0.7 to 0.8 ms less, about 10.6 ms instead of 11.4 ms; frames over 12 ms fell from about 24 to 19 on Steppes and from 13 to 10 on Great Wall): less work in the frame in which a tank comes into view (the game redrew its marker to hide status icons it did not show, and drew the same health twice). Each has its own switch in `wot_cpu_opt.ini` (`MarkerIdleOpt`, `MarkerHealthOpt`). The spike profiler now saves every 5 seconds, so a normal game exit keeps its profile, and `ProfileStartMs` lets it see the start of a long frame.
- **Development:** a graphics setting's name, default and limits are edited only in `schema/graphics_settings.json`. `python scripts/dev/graphics_schema.py` writes the interface's fallback, option names, slider limits, the README names and the new `docs/GRAPHICS_SETTINGS.md`. The checks fail when a copy differs.
- **Fixes:** the app's status and **Check installation** now read the shadow proxy's INI as the game does, so a hand-edited value (for example `TAASharpness=-1`, `=5.7` or `=7 ; note`) no longer gets a wrong or different answer from each. The log switch counts any `LogLevel` above 0 as on, and an INI saved as UTF-16, with accented comments, or empty is read instead of being treated as missing. A sharpness or shadow detail value in `config.json` that the app would not save no longer stops Apply or **Check installation**: a whole number outside the limits becomes the nearest allowed one (shadow detail `1` becomes 2×, `5` becomes 4×) and anything else the default. An on/off option counts as on only when it is `true`, so a damaged one is off. Such a value no longer blocks saving other settings, and the next save writes the repaired one; the app still refuses to save a bad value. The shadow detail buttons show the value in use. Apply no longer fails on a proxy INI saved as UTF-16 or with accented comments (it is rewritten as UTF-8). `wot_cpu_opt.ini` is read as the CPU optimizer reads it: only `1`, `true` and `yes` turn it on, and the last of two values counts. A temporary file left by an interrupted install is now always removed by the next one.
- **Development:** replay sessions, the proxy and CPU optimizer builds and the Frame Inspector tool now always use their own checkout's code.
- **8 GB graphics cards:** the colour model now uses the larger 512 px tiles meant for them. These cards report slightly less than 8 GB, so they got the smallest tiles.
- **Fixes:** a folder given as a Windows short name (`NAME~1`) is no longer taken for a junction, which skipped the cleanup after moving storage. With no dedicated graphics memory the app now reports the `stock` streaming profile, as the builder does.
- **Fixes:** an outdated Graphics pack or Camera Studio package (after a settings change or an app update) is now offered for rebuild instead of showing as up to date. A game folder first seen without its packages is detected again once they appear.
- **TAA V8** (named **Fast anti-aliasing** before; off by default, pictures checked in replays on nine maps): every pixel keeps four brightness points, so leaves, branches and wires stay finer and flicker less while the camera moves. Thin tank antennas no longer leave copies in camera turns or flicker while standing still. At sharpness 0, V8 keeps more real detail than V7 and the game's anti-aliasing in all seven measured battle recordings. A picture that drifts very slowly no longer blurs, and thin smoke no longer makes the tank behind it shimmer as much. On an RX 9070 XT at 2560×1369 it takes about 0.175 ms, like V7, and the game's own pass 0.198 ms. On an RTX 2070 (laptop) its main pass takes 0.59 ms in one saved frame at 2560×1440, 16% less than before, with the same picture. A later change takes another 4% off that pass on the same card and frame (0.62 to 0.60 ms, with the small copy it needs), again with the same picture. Only NVIDIA cards use it, as it saves nothing on an RX 9070 XT; the proxy's log says which shader runs. It uses about 70 MB of video memory at 1440p. If its shaders or textures cannot be created, the previous version runs. **Compare TAA** shows it at sharpness 0 against the game's anti-aliasing on three captured scenes.
- **Backend & startup performance:** Added authoritative negative-caching and disk persistence (`attachment_assets.json`) with a single-flight lock for attachment asset resolution (`/api/garage` ~9–10 s → ~15 ms warm), added a 20 s TTL storage usage cache invalidated on job completion and cache clears (`/api/storage` ~1.2–8.5 s → ~6 ms warm), batched SHA-256 cache disk flushes outside the mutex, added concurrent startup cache pre-warming in `wot-gim.exe`, moved `/api/setup` off the blocking boot path, and hardened the loopback HTTP server (64-connection cap, 128-request keep-alive cap, 30 s write timeout, and single-flight `probe-compute`).
- **Loading screen UX:** Replaced the looping startup bar with a determinate 4-step progress checklist (`Settings & game status`, `Garage & 3D attachments`, `Vehicle catalog`, `Interface`) with live state labels and a shorter splash hold.
- **Graphics & repo hygiene:** Integrated SSR v3.1 validated history and graphics controls (and retired the Live Oaks planar reflection trial), added a null-resource guard in `fast_taa.cpp`, fixed `@unittest.skipUnless` placement in `tests/test_asm_kernel.py`, and added lint CI + pre-push hooks.

## 2.0.0-beta.1 (20 December 2026)

### Release note

- **Tested with:** World of Tanks EU **v.2.4.2.2 #1018** (client build 2683203, released 17 December 2026), verified in game and on fresh scratch copies of the client. After a future game update, **Game program** options and client-specific shader/water options (softer shadows, soft building shadows, SSR, water trails, particle optimization) pause automatically until WOT G.I.M supports the new build, and a line under the header names them. Tank textures, camouflages, attachments, smoother ground blending, and Camera Studio keep working.
- **Available features:**
  - Local AI or **Fast (No AI)** tank texture upscaling (up to 8K), camouflages, and 3D attachments (2×), with a before/after viewer.
  - **Graphics (Mod package):** softer tank and tree shadows, soft building shadows, extended SSR, water trails for every tank, and smoother ground blending.
  - **Graphics (Game program, optional — one-click *Standard (.wotmod only)* turns all off):** 600 m shadows, sniper-view shadow focus, 2×–4× shadow atlas, and the V18 CPU & frame-time optimizer (`win64\version.dll`).
  - **Replays & Camera Studio:** battle browser, replay-only free camera (**F3**) and film/audio window (**F4**), **Save frames with F10** on **Replays**, plus RenderDoc **Frame Inspector** under **Settings → Advanced**.
  - **Safety & recovery:** transactional all-or-nothing installs, **Tools → Check installation**, **Tools → Check texture cache**, **Graphics → Remove everything from the game**, and **Settings → Advanced → Export diagnostics**.
- **Quick start:**
  1. Run `WOT-GIM-Setup-<version>.exe` (no admin rights needed; pick a data folder with 20 GB+ free space).
  2. Open **WOT G.I.M**, finish the Garage's first-start check (**Install what's missing** if prompted), and add any tanks you want to upscale.
  3. Close World of Tanks, click **Apply to game**, then set in-game **Texture Quality** to **Maximum**.
  4. Use **Tools → Check installation** to confirm installed packages and game files.
  5. To revert, close World of Tanks and use **Graphics → Remove everything from the game → Remove everything…**. To uninstall, close World of Tanks and WOT G.I.M (including the system tray icon) and uninstall from **Windows Settings → Apps**. See [README.md](README.md#quick-start) for details.
- **Release check:** The installer, Apply, restart, Check installation, and Remove everything were checked on fresh scratch copies of the client (stock files and third-party mods stayed byte-identical), and EU `v.2.4.2.2 #1018` was verified in game (`d3d11.dll` / `version.dll` loaded, all 8 CPU optimizer hooks active, 600 m shadows active, 19 packages loaded).
- **Known limitations:**
  - Windows 10 or 11 (64-bit) and the **EU** client only.
  - Options under **Graphics → Experimental** (sharper building shadows, crisp own-tank shadows, particle optimization V3) are off by default and marked *(experimental)* in the pending-changes list before Apply.
  - The installer and native proxy DLLs (`d3d11.dll`, `version.dll`) are unsigned and may trigger Windows SmartScreen or antivirus warnings; **Game program** options go beyond standard `.wotmod` packages and are optional.
  - **Remove everything** keeps a small undo snapshot of the graphics patch (`.shadow-port\<version>\previous.zip`) in the game folder.
  - The uninstaller stops while any copy of WOT G.I.M is running (including the system tray icon or another installed copy).

### Changes

- **All-or-nothing installs:** Apply and Build now make every package in the output folder first, then install them in one step. Each staged copy must pass a structural and CRC check (stored members, safe unique names, `meta.xml`). A failure, cancel, crash or graphics-patch error puts back exactly the files that were there before. An interrupted install is rolled back before the next Apply or Remove everything.
- **Installation check:** Compares the game's packages with a record of what was installed (missing, changed or damaged files), reports an interrupted install, and says when the game was updated since the last Apply.
- **Remove everything** also removes our packages when the output folder holds a newer build than the game.
- **Install status in the app:** a line under the header names an interrupted install, a game update since the last Apply, or a missing or changed package, with a **Check installation** button.
- **Pending changes** mark experimental options *(experimental)* before Apply.
- **Patch day:** the line naming the paused options after a game update shows again (the native host always reported none).
- **Game client 2.4.2.2 #1018** supported: EXE patch sites, the shadow proxy and the CPU optimizer moved to the new build. Shaders and game configs were unchanged. The CPU optimizer's hook addresses now come from `client_manifest.json` too.
- **Apply stability:** the graphics pack now builds alone before GPU texture upscales start, avoiding a Direct3D WARP / DirectML GPU reset that could stall Apply or force CPU fallback.
- **Verification & desktop window:** fixed a pipe deadlock during large installation checks, improved Aero Snap / multi-monitor window placement restoration, and added WebView2 crash recovery.
- **Installer:** fixed a damaged `pillow` hash pin in `requirements.txt` that stopped the installer from building.
- **Texture cache check** (**Tools → Check texture cache**, or `python -m unified.worker cache-check [--quarantine]`): finds empty, truncated, damaged or wrong-size upscales and leftover files; damaged files are moved aside, never deleted. Builds remake a cached upscale whose size doesn't match its name.

## 1.3.1 (15 December 2026)

- **Native Task Manager name & icon:** Embedded Windows PE `VERSIONINFO` (`FileDescription: WOT G.I.M — WoT 3.0`) and `favicon.ico` directly into `wot-gim.exe` so Task Manager, Explorer, and the Taskbar show the mod's name and icon cleanly.
- **Tactical `WoT 3.0` branding:** Added `WoT 3.0` branding to the window title, header badge, startup splash subtitle, and README while preserving all `WOT-GIM` paths and upgrade compatibility.

## 1.3.0 (15 December 2026)

Major architecture, performance, and UX upgrade featuring a native Rust desktop host, ~10× lower idle RAM & startup latency, a branded startup splash animation, and organized research documentation:

- **Native Rust + WebView2 host (`wot-gim.exe`, `wotgim-core`):** Replaces the Python HTTP server and `pythonnet`/.NET CLR bridge with a 2.15 MiB native Rust host (`tao` + `wry` + `tray-icon` + native Win32 dialogs). Scanning 1,017 HD tanks, 1,277 vehicle facts, and 2,655 replays runs natively in milliseconds at **~11 MB Private / ~18 MB Working Set** (and **0 MB Python RAM at idle**), with WebView2 destroyed while minimized to tray.
- **On-demand Python worker (`unified.worker`):** OpenVINO/Real-ESRGAN upscaling, DXBC shader patching, and setup installs run in a short-lived child process with JSON-lines progress streaming and exit cleanly when finished.
- **~10× faster Python backend & leak fixes:** Eliminated the 409 MB `attachments._index` RAM leak, 4.6 s `blast_wave` `.pkg` scan, 2.88 s replay-lab re-parse, 552 MB eager `numpy`/OpenBLAS import, and 636 MB in-process OpenVINO load via disk-persisted indexes and bounded LRU caches.
- **UI/UX, startup splash & comparison fixes:** Added a branded **WOT G.I.M** startup splash animation before first paint, collapsed the 9-request boot waterfall into `GET /api/bootstrap`, fixed the comparison viewer `V` hotkey double-bind and alpha bleed-through (plus wheel-zoom, click-drag pan, and draggable divider), paused off-tab F10 polling, and improved ARIA/keyboard navigation and browser history.
- **Shadows, CPU optimizer & diagnostics:** Added experimental own-tank subsurface scattering (`own_tank_sss`), CPU optimizer **V18** (`playlist` & `frame_clock` improvements, battle-only UI pacing, background threads left to Windows instead of E-core pinning), diagnostic log export enhancements, and organized all research findings under `docs/findings/`.

## 1.2.0 (15 December 2026)

Consolidates everything from the `1.1.0` pre-release with verified V13 CPU/frame-time optimization, stable tank shadows, UI/installer polish, and documentation updates:

- **CPU & frame-time optimizer (`win64\version.dll`, V13):** Hybrid P/E-core thread pinning, `TbbThreads=4` + 2048-cycle spin, Wwise async SoundBank preload/unload, `O(N)` Scaleform GFx playlist rebuild + AS3 `MarkPlayList` read-only guard, Render Command Thread boost, `3.8 / 5.2 ms` UI spike pacing (`battleCrosshairsApp` exempt), and Py2.7 AoI/GC/TabView/FIFO HUD pacing.
- **Stable tank shadows & sniper focus:** Extends sunward cascade reach (`0xFF` stable mask), adds GPU-assisted sniper-view tank shadow focus so zoomed-in tank shadows stay sharp without cascade crawling, and ensures `AimProbe` never retains swapchain backbuffers across `ResizeBuffers` / `ClearState`.
- **D3D11 proxy fast paths:** 32 KB `StagingUpload` partial-write redirect, lock-free shadow DSV tag cache, 16-slot `ProxyContext` rasterizer-state cache, and 32-slot `ProxyDevice` PerView constant-buffer pointer cache.
- **UI/UX & installer polish:** Refined Garage, Graphics, Replays, and Settings flows, Game program vs. Mod package tagging with one-click **Standard (.wotmod only)**, **Settings → Advanced → Export diagnostics**, and per-tank storage cleanup. Updated the Windows installer to exclude dev/test files and `__pycache__` from staged builds, clean up module `__pycache__` directories on upgrade/uninstall, read UTF-8 BOM config paths reliably, and validate UNC/drive data paths.
- **Documentation overhaul:** Rewrote `README.md` with a 3-step install & first-tank guide, added `docs/images/CAPTURE_CHECKLIST.md` with showcase image slots, and tightened all subsystem agent guides.

## 1.1.0 (14 December 2026, pre-release)

- **CPU & frame-time optimizer (`win64\version.dll`, V13)**: on by default for new profiles (off in Safe Mode and legacy Stock profiles). Adds Wwise async SoundBank preload/unload, `O(N)` Scaleform GFx playlist rebuild + AS3 `MarkPlayList` read-only guard, Render Command Thread boost, Scaleform/Cohtml `3.8 ms` + `5.2 ms` emergency spike pacer (`battleCrosshairsApp` exempt), and Py2.7 FIFO HUD/ribbon/message/postmortem/action-marker pacing alongside hybrid P/E-core scheduling, TBB worker capping (`TbbThreads=4`), GC control, AoI outfit/sticker caching, and hidden `TabView` deferral.
- **D3D11 proxy fast paths**: added 32 KB `StagingUpload` partial-write redirect, lock-free shadow DSV tag cache, 16-slot rasterizer-state fast cache on `ProxyContext`, and 32-slot PerView constant-buffer pointer cache on `ProxyDevice`.
- **Game updates**: when the game is newer than WOT G.I.M supports, the shader and water options pause by themselves instead of failing the whole build, and a line at the top of the app says so. Tank textures, engine and streaming settings and Camera Studio keep working, and your settings stay as they are.
- **Graphics**: every option is marked **Mod package** or **Game program**, and **Standard (.wotmod only)** turns the Game program options off in one click.
- **Settings → Advanced → Export diagnostics** saves the Camera Studio and proxy logs, your settings and an installation check in one zip for bug reports, without your Windows user name or home folder.
- **Settings → Storage → Finished upscales per tank** shows how much each tank uses and deletes one tank's files after asking. Files another tank also uses stay.
- Building a tank shows how far it is: *25% done · 12 of 48 textures*.
- The Garage reminds you when an enabled tank still has **Size labels** on.
- **Camera Studio**: a **?** button next to the window's **x** lists the keys. Rebuild Camera Studio to update.
- For developers: the app is now a Python package (`pip install -e .`, then `python -m unified.web_gui`), with smaller modules, native ES modules in the interface and a quick check script (`scripts/dev/quick_check.py`).
- **Graphics → Experimental → Particle optimization V3**: off by default. Smoke and fire skip hidden pixels earlier on EU 2.4.2.2 #1018. A standalone particle package installed at the same time shows as **Duplicate mod**.
- **Replays**: **Save frames with F10** moved here from the Frame Inspector page, with a **Load my mods** choice.
- **Camera Studio → Audio**: the other tanks near the camera are lifted too, by distance, with their turrets turning. New **Nearby tanks** volume and **Nearby range** (10–120 m) sliders. The status line counts them: *You hear LEOX + 3 nearby tanks*.
- **Camera Studio → Camera**: blasts now shake the free camera in layers, with the ground thump before the air when shells land far away. Shells passing close whip the camera, close blasts punch the lens slightly wider, and destroyed tanks shake hardest. Shells landing near the camera blow the grass and bushes away in every direction, and heavy tanks driving close make the ground rumble. Rebuild Camera Studio to update.
- **Camera Studio → Film**: five film looks for replays (35mm Film, Fury, 16mm War, Golden, Cold Steel) with Filter strength, Film grain, Halation, Lens fringing and Warmth sliders, plus a **Sharpness** slider that works with or without a film. The graphics proxy draws them over the finished picture, under the interface. Rebuild Camera Studio and use **Apply to game** to update the proxy.
- **Scenery shadows** no longer show dashed lines along an 8 cm grid on close surfaces, such as boxes in front of the Cupola camera. Rebuild the core mod to update.
- **Tank shadows on the game's own shadow map** (when the proxy is turned off) no longer shadow lit armour in diagonal bands: the shader uses a looser bias when the atlas is the stock size. The mod's 2×–4× maps are unchanged.

## 1.0.2 (13 December 2026)

**Graphics**

- Tank and dynamic object shadows now reach **600 m**, while trees keep the game's 12 m range. Fixed cascade weights keep nearby shadows detailed at wide camera angles. Use **Apply to game** to update an existing installation.
- Added an independent **Graphics → Reflections** switch for the SSR enhancement. Ambient occlusion now uses the game's stock shaders and setting.
- Fixed trembling in the replay Cupola camera.

**Reliability and tools**

- Improved package safety and settings handling during apply, reload and conflicting saves.
- Added an [offline frame-time report](textures/docs/ENGINE_NOTES.md) for comparing replay captures. Streaming variant checks now show the stored precache value and its type.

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
