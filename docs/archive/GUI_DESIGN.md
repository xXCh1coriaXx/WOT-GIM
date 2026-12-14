# Interface guide

Read this before changing anything in `unified/gui_static/`. It keeps the pages feeling like one app.

## The basics

- **Nothing saves by itself.** Every change goes into a draft. The user saves with one button at the top.
- **Show the truth.** Only say "Built" or "Applied" after checking the real file.
- **Keep the Garage simple.** Details belong in their own page.
- **Explain errors in one line.** Never show a wall of backend messages.

## The pages

Four tabs sit in the header: **Garage**, **Graphics**, **Replays** and **Settings**. Some pages are sub-pages, so their tab stays selected and a back button (`data-back-to`) returns.

| Page | Panel | Tab that stays selected | What belongs there |
|---|---|---|---|
| **Garage** | `panel-tanks` (`data-tab="tanks"`) | Garage | The apply hero, **Your tanks** (count and total size, **+ Add tank**, one card button per tank, sorted by tier then name), four tiles (Graphics, Camouflages, 3D attachments, Camera Studio) and a closed **Package files** `<details>` (the graphics pack row with its **Rebuild** button, and the package table). The hint "N more in your garage" lives only in the Camouflages tile. |
| Camouflages, 3D attachments | `panel-camos`, `panel-attachments` | Garage, with **‹ Garage** | Opened from their tiles. Camouflages: detail, use in game, size labels, build, rescan, remove unavailable and the chosen patterns. Attachments: status and the chosen ones. Both pick things on a tank's page. |
| Tank page and Add tank | `panel-vehicles` | Garage, with **‹ Garage** | The tank page (`#myVehiclesView`: textures, camouflages and attachments per tank, plus **Enabled** and **Build & Sync** that the cards no longer carry) and **Add tank** (`#vehiclesCatalog`). |
| **Graphics** | `panel-shadows` (`data-tab="shadows"`) | Graphics | Four groups of options (Shadows, Reflections, Water and ground, Experimental), the "Game program status" fold and **Remove everything** at the bottom. |
| **Replays** | `panel-replays` (`data-tab="replays"`) | Replays | One Camera Studio line, the replay modes line (**Save frames with F10**, the FSR 4.1 switch only when the lab is on the PC, **Load my mods**), a sticky toolbar and the replay list grouped by day. |
| **Settings** | `panel-settings` (`data-tab="settings"`) | Settings | A side list with five sections, one on screen at a time: Game, Quality, Storage, App, Advanced (see below). |
| Frame Inspector | `panel-inspector` | Settings, with **‹ Settings** | Opens a replay for F10 and lists the saved frames. Opened by **Open Frame Inspector** in Settings > Advanced. Its buttons act at once and change no settings. |

`showPage(page)` (in `js/shell.js`) is the only way to change page. It updates the tab, panel, `aria-selected`, `hidden` and the roving `tabindex`, and remembers the page with `/api/ui-state`. Saved last-page values `vehicles`, `camos`, `attachments` and `inspector` and the startup tab values `tanks`, `vehicles`, `shadows`, `replays` still work. The tabs answer to the arrow keys, Home and End.

The **header** also holds the game status (`World of Tanks 2.4.2.1 · closed|running`, or a red **Game not found**; the game folder is its tooltip) and the **Tools** menu: **Check installation** (`#btnVerifyAll`), **Rebuild everything** (`#btnRebuildAll`), **Reload app** (`#btnRestartGui`) and **Quit** (`#btnShutdown`). It is a real menu: `aria-expanded`, Escape and a click outside close it, the arrow keys move. Reload and Quit are disabled under the same conditions as before. Quit asks first ("This stops the build.") when a job runs or edits are unsaved.

## One way to apply

Nothing reaches the game except through **Apply to game**. There is one state function, `computeApplyState()` in `js/apply.js`. It is pure: its inputs are the status, the plan, the draft diff, the jobs, whether the game runs, the server's last outcome and the setup items. Its output is `{kind, tone, title, text, notes, count, groups, progress, buttons}`. The hero at the top of the Garage (`#applyHero`) and the compact bar stuck above the activity footer on every other page (`#applyBar`, shown only for `changes`, `save-only`, `bad-folder`, `game-running`, `working`, `failed` and `blocked`) both render that one answer in `js/shell.js`. Change the wording or a state in `apply.js` and its test (`tests/test_apply_state.js`), never in the views.

| Kind | Title | Main button |
|---|---|---|
| `loading` | Checking your game… | none |
| `no-client` | World of Tanks not found | Choose folder |
| `setup` | Get this PC ready (first start, tools missing) | Install what's missing |
| `first-tank` | Pick your first tank | Add tank |
| `up-to-date` | Your game is up to date | none |
| `blocked` | Some changes can't be applied (a package error, a foreign package in the way of ours, or a wanted graphics patch that can't install, with nothing else to run; the first reason is the text) | See details |
| `changes` | 1 change ready / N changes ready | Apply to game |
| `save-only` | 1 setting changed / N settings changed (nothing to change in the game) | Save |
| `bad-folder` | Check the game folder (World of Tanks isn't in that folder.) | Choose folder, plus Discard |
| `game-running` | Close World of Tanks to apply | Apply to game, disabled |
| `working` | Applying… / Building … | Cancel |
| `failed` | That didn't work | Try again, plus Show log |

- Count what the user sees: each tank, the core, camouflages, attachments, Camera Studio and the graphics patch is one change. A draft edit and the rebuild it causes are one, because the plan already includes the draft. Edits that rebuild nothing (a setting) count one each.
- **Apply to game** is `flushUnsavedEdits()`, then `POST /api/actions/apply-core` with `{}`. It sends no `apply_native`, so the graphics patch follows the Graphics settings. If saving fails or the user keeps their edits in the conflict dialog, nothing is applied and the draft stays.
- Under the button: **See details** (the plan groups), and, with unsaved edits, **Save for later** and **Discard** (which asks first).
- `failed` comes from the server: `last_outcome` in the SSE `state` event and the `done` event. It survives a reload and clears when the next run starts. A cancelled run (`cancelled: true`) and a Verify report (`checks`) are not failures. An old failure is not shown when nothing is left to apply, or while the user has a new edit.
- `/api/game-running` is answered from a process snapshot (no subprocess). The page asks once on load, on window focus and after each status refresh, and every 5 s only while the apply model has `pollGame` (changes waiting, or a failure) and the page is visible, so an app left open during play costs nothing. `state.gameRunning` is `null` until the first answer and the header then leaves out "· closed". The safety check before applying stays on the server.
- While a job runs the progress line names the part ("Step 2 of 3 · 3D attachments"), never texture files; those are in the log. The footer queue shows only when the log is open.
- Never claim success before the server says so, and never invent time estimates.

## The activity footer

A thin footer: a dot, **Ready** or the current job, and **Show log**. It is collapsed by default and opens by itself only when a run fails. Verify results open in a dialog (`#verifyDialog`), problems first, one line each. Questions use `confirmDialog({title, text, action, danger})` on a `<dialog>`, with focus on Cancel. Never use `window.confirm`.

## Saving

- **Nothing saves by itself.** Every control updates `state.draft`. Changing it back to the saved value clears the unsaved mark.
- There is no Save button. The apply area saves as part of **Apply to game**, and **Save for later** saves without applying. **Never add a save button inside a tab.**
- Saving patches changed fields (`flushUnsavedEdits()`, `PATCH /api/config`). Edits made while the request runs stay in the draft. If the file changed on disk too, the edits are merged. If both changed the same setting, `#configConflictDialog` asks the user what to do.
- A draft is never lost silently: changing page, a failed save and a refused conflict dialog leave it alone, **Discard** asks first, and the browser warns before a page reload while it is unsaved.
- An orange dot (`.tab-dot`) marks a header tab only for unsaved edits made on that tab (`tabDotStates` in `js/settings_model.js`), never for what the server plan still has to apply. The Garage dot covers the tank pages too. Settings also gets one when the setup check needs something.

**Default values stay live.** An item set to **Default** has no scale of its own, so it follows the global default in Settings. Never save the resolved number into the item.

**AI models aren't a choice.** Settings > Advanced shows which ones are used, with no dropdowns.

## The Settings page

`js/settings_model.js` holds the pure parts (section keys, the setup summary, dots, the compute-mode sentence, video memory, storage rows), `js/settings.js` draws and wires them, and `tests/test_settings_ui.js` tests both. Controls keep their ids and write the same draft keys as before; rendering never changes a saved value.

- **Side list** (`#settingsNav`, a vertical `tablist`; a row under 900 px): Game, Quality, Storage, App, Advanced. One `.settings-section` panel is shown (`showSettingsSection`); the arrow keys, Home and End move and select, and the last section is remembered by `/api/ui-state` (`settings_section`). A dot on a section means an unsaved edit there, a failed setup check (Game; disk space is Storage) or a game folder that isn't found.
- **Game**: one row with Found / Not found, the version, the folder (`#cfgGameDir`) and Change… / Find it / Open. Under it the setup check is one line, **This PC is ready**, or only the rows that need attention, each with one sentence and its button (`setupSummary`: loading, failed, ready, attention). **Install what's missing** runs `runSetupSteps`. **Show all N checks** is a plain name and value table: versions, device names and paths live only there.
- **Quality**: colour, surface and camouflage detail as the same radio cards as the tank page (`cfgDefTankAm`, `cfgDefTankAnm`, `cfgDefCamoScale`, saved as `defaults`), **Use sharper camouflages in the game** (`include_camos`), and **Video memory** (`profile`) named by card size with the detected card and the choice that fits it marked (`/api/setup` returns `gpus` and `streaming_profile`). Tanks with their own choice keep it.
- **Storage**: a bar and a table of finished upscales, built packages and the AI model cache, free space once, paths in the tooltip and behind **Open folder**. **Move…** really moves the files (`/api/storage/migrate`) after a confirmation. **Clean up** has two actions; each says what it deletes, and finished upscales say they can take hours to make again.
- **App**: start page, window options, version and data folder.
- **Advanced**: what does the upscaling (`compute_mode`) and **Allow the Intel NPU** (`use_npu`) are shown as one sentence (`computeModeSummary`, the same rule as `effective_compute_mode`); the NPU switch is greyed out, never changed, when the mode has no NPU. Then efficient cores, graphics card number, the fixed AI models, a closed **Folders** fold (the draft `paths`; it doesn't move files), Frame Inspector (with **Download RenderDoc**) and, only when run from source, the Git info.
- Every destructive or long action asks with `confirmDialog` and says exactly what it does (checked against `clean_stale_version_packages`, `prune_unused_cache` and `migrate_storage_folders`).

## First start

There is no wizard. The Garage hero walks through it: `no-client` (Choose folder) then `setup` (Install what's missing) then `first-tank` (Add tank) then `changes` (Apply to game). `runSetupSteps` runs the recommended steps one after another, stops at the first failure or cancel, never runs a step twice (a step that still shows as needed after it finished stops the loop with a message in `state.setupNote`) and ends when nothing is left. A session that went through those kinds counts as a first start; after its first successful apply the hero adds one line, **Start the game and set Texture Quality to Maximum.**, which goes away with the next change.

## The Frame Inspector page

These actions run at once and never create configuration drafts.

- Frames are saved from the **Replays** page (**Save frames with F10**). This page only explains that, links there (**Go to Replays**) and points to the RenderDoc install when it's missing.
- Each saved frame shows its picture and **Show in folder**. Agents find the frames themselves, so there's nothing to copy.
- Agents study frames with `frame_inspector/frame.py`, not through the app.

Use `apiFetch("/api/inspector", ...)`. Load its state when the page opens, and poll only while a capture replay is active.

## The Replay Lab list

It loads the newest 60 replays first (`/api/replay-lab?limit=60`), then all of them. The search covers every replay, but only 60 more are drawn at a time. An amber version badge means the replay was recorded in another game version.

## Tank names, Add tank and shared parts

- `js/tanks.js` is pure. `tankInfo(entry, facts)` is the one answer for a tank's name, short name, tier, Roman tier, class and nation: the game's own `/api/vehicle-facts` (loaded once into `state.vehicleFacts`), else `display_name`/`tier` from config or the catalogue. Never read `display_name` directly for what the user sees. Pictures (flag, class icon, tank) come from the player's own game; a missing one is hidden, never a broken image.
- **Add tank** loads `/api/catalog` once and filters in the browser (`filterCatalog`): accents, case, spaces and punctuation don't matter, and the real name matches ("E 50 Ausf. M", "belier"). Flag, tier and class buttons are toggles (`aria-pressed`) built once and only toggled afterwards, so focus stays. **Only my garage** is on by default when garage data exists; a search looks in all tanks. Tanks without a tier are hidden unless searched for. Sorted tier high to low, 60 at a time with **Show more**. **Add** becomes **Added ✓ · Open**.
- A Garage tank card is one `<button class="tank-card">` with a spoken name ("AMX 29 Bélier, tier X, medium tank, In game, 128.0 MB. Open tank page"), so it holds no other control. What the old cards had (Enabled, Build & Sync) is on the tank page (`#vehOptEnabled`, `#btnBuildVehicle`).
- Shared parts, to reuse on every page: `.btn` (neutral; the only orange button is `.btn-go`, Apply to game), `.pill-badge` with `.pill-green|amber|red|neutral` (status: a dot and words), `.card`, `.tile`, `.tank-card`, `.fold` (a closed `<details>`), `.filter-btn` in a `.filter-group`, `.section-row`, `.page-head`, `.control-row`/`.action-row`, `.hint`, switches (`<input type="checkbox" role="switch">`) and `.modal` dialogs. Colours and sizes come from the variables at the top of `styles.css` (`--gold`, `--space-1..6`, `--text-xs..2xl`). Orange marks only the selected tab, a switch that is on, focus and Apply to game. Breakpoints are 900px and 640px.
- **Tank page** (`#myVehiclesView`): a previous/next/list switcher (same order as the Garage), the tank (picture, name, tier, class, status, **Use in game**), **Quality** as radio cards (*Sharp (2×)*, *Sharpest (4×)*, *Default (from Settings)* with what Default is now; Default deletes `am_scale`, see `TANK_EDITS` in `tanks.js`), a **Before and after** button that opens the normal comparison on the first hull colour texture, Camouflages, 3D attachments, a closed **Advanced** fold (Surface detail, Tracks and wheels, 3D style chassis, Size labels and the all-tanks buttons, the texture list, **Rebuild this tank**, Refresh list) and **Remove tank** at the bottom. Rebuild is only shown for a tank that is already built: **Apply to game** builds everything else. Attachments show the garage's own name, else a readable one with the raw id as tooltip; camouflages with the same name get their nation (then file) added.
- The garage list belongs to the account that last opened the game's Garage, so a tank from another account is "Not in the garage you last opened".
- **Graphics** (`js/shadows.js`): each option is a switch with one sentence, one cost note and a status on the right. A status shows only when the option is on, or a change waits to be applied (an unsaved edit counts), or it can't apply. The three options that change the game program share one note and, on a game version we can't patch, can be turned off but not on, and say why. The SSR switch stores the reflection setting separately from the other graphics options. Dependencies (`applyShadowDeps`): turning off *Longer shadow distance* turns off *Sharper shadows far away*; *Sharper shadows far away*, the atlas detail and *Sharper building shadows* are greyed out with a reason while their parent is off. Rendering never changes a saved value, only a user edit does. *Particle optimization V3* sits in Experimental and can show a red **Duplicate mod** status when a standalone particle package also replaces its shaders.
- **Replays** (`js/replay_list.js` is pure, `js/replays.js` draws it): the toolbar stays on top while the list scrolls (search over tank, map, mode, date and file name, a tank list with counts, Wins / Ace Tanker / Only my tanks, sort, count, Clear filters). A filter that could never match is hidden. When sorted by newest the rows are grouped by local day. A row is one button: map picture fading behind, class icon, gold tier, real tank name, map and time, and on the right Victory / Defeat / Draw with damage, kills and mastery. A battle without a result shows nothing there (one hint explains). The mode shows only when it isn't a random battle, the version only when it differs from the game's. Opening starts the game, so it is one click per row, one start at a time, and it says so when the game is already running. The list is drawn 60 at a time (**Show more**) and filtered over all of them; the second load keeps filters, focus and scroll. The replay modes (`replayModeView`) aren't saved. Both can be on when the lab reports its capture build (`fsr_replay.capture`); then opening a replay starts the FSR job with `capture: true` and F10 saves frames into the usual frames folder. Without that build only one is on at a time. **Save frames with F10** is disabled until RenderDoc is installed; while it's on, opening a replay starts a capture session through `/api/inspector` (RenderDoc loaded, every file put back when the game closes; without mods it uses the game's Safe Mode) and the status line follows it. The FSR 4.1 switch is hidden when the lab is absent and disabled with the reason while a lab check fails; while it's on, opening a replay asks for confirmation and starts an FSR job instead of the game, and the server refuses replays the copy can't play. **Load my mods** shows while either mode is on and applies to both.

## Garage Sync

A small script inside the game writes `%LOCALAPPDATA%\WOT-GIM\garage_snapshot.json` when the Garage loads. `GET /api/garage` matches it to the player's tanks, styles, camouflages and attachments.

- No snapshot yet? Show a hint asking the user to open the Garage once.
- A camouflage choice applies to every tank that uses the pattern. The interface must say so.
- Attachments always upscale 2×.
- The Garage must still let users remove an attachment after they unequip it.

## Reloading

The ↻ button covers the page with `#reloadOverlay` until the new code has loaded. **Every error path must call `setReloading(false)`**, or the user is stuck behind it.

## Look and feel

All colours and fonts are variables in `styles.css`. Use those, not new values.

- **Colours:** dark background (`--bg-base`), orange accent (`--accent`), cream text (`--text-main`).
- **Fonts:** `--font-heading`, `--font-sans` and `--font-mono`.
- **Corners:** nearly square (`--radius`, 4px).

| Status colour | Meaning |
|---|---|
| Green | Installed and up to date |
| Amber | Needs a rebuild, unsaved, or a warning |
| Red | Blocked, or an error |
| Neutral | For information, or waiting |

**Normal maps** must look like normal purple-blue ones in previews. Use `_reconstruct_dxt5nm_preview`, never the raw channels.

**MIP badges** go only on texture levels larger than the game's own, and show both sizes when the texture isn't square (`4Kx2K MIP0`). If you change the rules, change `BADGE_RULES_TAG` too, so old builds are redone.

**Accessibility:** when a page or view changes, update `aria-selected`, `hidden`, `tabindex` and the roles with it (`showPage` does this for pages).

## Before you finish

1. Every `$("...")` ID in the JavaScript exists in `index.html` or in a template.
2. `python -m unittest discover -s tests -q -b` passes.
3. If Node is installed, run `node --test tests/*.js` (the Python suite does this too).
4. You've opened the app and looked at it.
