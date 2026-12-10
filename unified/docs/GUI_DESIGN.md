# Interface guide

Read this before changing anything in `unified/gui_static/`. It keeps the six tabs feeling like one app.

## The basics

- **Nothing saves by itself.** Every change goes into a draft. The user saves with one button at the top.
- **Show the truth.** Only say "Built" or "Applied" after checking the real file.
- **Keep the Dashboard simple.** Details belong in their own tab.
- **Explain errors in one line.** Never show a wall of backend messages.

## The six tabs

| Tab | `data-tab` | What belongs there |
|---|---|---|
| **Dashboard** | `tanks` | What's pending, and summary cards for the core mod, vehicles, camouflages and attachments. No texture galleries or catalogs. The camouflage **Manage** button opens the list of selected patterns here. |
| **Vehicles** | `vehicles` | **My Vehicles** (textures, camouflages and attachments per tank) and **+ Add from Client**. |
| **Shadows, Visuals & Proxy** | `shadows` | Graphics options. |
| **Replay Lab** | `replays` | Free camera, saved scenes, screenshots and comparisons. |
| **Performance** | `performance` | The battle recorder, replay/trace workflow, WPR artifacts and comparisons. Its buttons act at once and change no settings. |
| **Settings & Git** | `settings` | Setup Assistant, game folder, defaults, hardware, storage, window options and Git info. |

## Saving

- Every control updates `state.draft`. Changing it back to the saved value clears the unsaved mark.
- **Save** (`#btnSaveConfig`) is always visible: `Saved ✓` when there's nothing to save, `Save Config (N)` when there is. **Discard** (`#btnDiscardConfig`) appears next to it.
- **Never add a save button inside a tab.**
- **Apply & Sync** (`#btnApplySync`) saves first, then builds.
- Saving sends only the changed fields (`flushUnsavedEdits()`, `PATCH /api/config`). If the file changed on disk too, the edits are merged. If both changed the same setting, `#configConflictDialog` asks the user what to do.
- An orange dot (`.tab-dot`) marks tabs with unsaved or pending changes.

**Default values stay live.** An item set to **Default** has no scale of its own, so it follows the global default in Settings. Never save the resolved number into the item.

**AI models aren't a choice.** Settings shows which ones are used, with no dropdowns.

## Performance and trace tools

The Performance tab keeps the existing F11 recorder and adds a **Replay & Trace** panel. These actions run immediately and never create configuration drafts:

- Pick a replay listed from the client or browse to a `.wotreplay` file. **Open Replay** launches it; **Open for F10 Capture** launches it with the `dynamic_shadows #18` trace preset.
- **Run Replay Benchmark** uses the selected replay and currently applied G.I.M. dynamic-shadow core; it does not require **Apply & Sync**. Optional WPR is off by default. Keep replay/WPR setup intact for retries, label the button **Retry Benchmark** after an error or cancellation, and move the prior result into a clearly labeled **Previous run** area when a new run starts. Show job state, progress message, verdict, report, and results folder, with **Cancel** while active. Make clear this reports and restores the core, G.I.M closes only instances it launched, and offline shader checks do not prove live rendering. WPR can require Windows administrator approval.
- When the backend reports staged cores, show a session-only **Replay core** selector: **Current build** by default, **Checkpoint baseline (36 taps)**, or the candidate label from the backend. Send `checkpoint_core: "baseline"` or `checkpoint_core: "candidate"` only for an explicit staged selection; send no override for Current build. Either staged choice restores the previously installed core when the replay closes. Keep the scene and baseline display settings the same for comparison. While a staged replay reports `running`, disable both launch buttons until it closes.
- **Record 30 Seconds** asks for confirmation, shows a three-second countdown, then explains that Windows may ask for administrator approval. WPR starts eight seconds after approval, so tell users to return to combat after approving. Display backend capture/WPR status and the saved artifact paths.
- List available F10 captures and WPR `.etl` files. Let the user compare two F11 recordings or two F10 captures; show the backend comparison text as plain text so messages and paths stay safe.
- Compare F10 captures from the same replay and matching pass. The backend checks that the pre-draw target inputs match before treating the post-draw pixel result as valid. F11 A/B comparison uses one run per side by default; optional A2/B2 runs must be distinct from all other selected runs.

Use `apiFetch("/api/performance/tools", ...)` for the tools endpoint so POST requests carry the current session token. Refresh the tools state when Performance opens and poll while a launch, WPR capture, or replay benchmark is active. The F11 recorder and its report endpoints remain independent.

## The Vehicles layout

From top to bottom:

1. **Vehicle chips** to switch tank (`.maps-workspace-bar`, always horizontal).
2. **Header card:** name, status, scales and toggles. Build buttons go on the left, delete and uninstall on the right.
3. **Part tabs:** All, Hull, Turret, Gun and so on, with counts.
4. **Filters:** a wide search box (at least 240px), dropdowns and checkboxes.
5. **Bulk actions,** when there's something to select.
6. **Texture gallery,** then equipped camouflages and 3D attachments.

Clicking a texture opens the comparison window (`comparison.js`), limited to the textures that match the current filter.

`map-*` and `maps-*` in class names are left over from an old feature. They're now shared styles.

## Garage Sync

A small script inside the game writes `%LOCALAPPDATA%\WOT-GIM\garage_snapshot.json` when the Garage loads. `GET /api/garage` matches it to the player's tanks, styles, camouflages and attachments.

- No snapshot yet? Show a hint asking the user to open the Garage once.
- A camouflage choice applies to every tank that uses the pattern. The interface must say so.
- Attachments always upscale 2×.
- The Dashboard must still let users remove an attachment after they unequip it.

## Reloading

The ↻ button covers the page with `#reloadOverlay` until the new code has loaded. **Every error path must call `setReloading(false)`**, or the user is stuck behind it.

## Look and feel

All colours and fonts are variables in `styles.css`. Use those, not new values.

- **Colours:** dark background (`--bg-base`), orange accent (`--accent`), cream text (`--text-main`).
- **Fonts:** `--font-heading`, `--font-sans` and `--font-mono`.
- **Corners:** nearly square (`--radius`, 4px).
- **Settings forms:** two columns per row.

| Status colour | Meaning |
|---|---|
| Green | Installed and up to date |
| Amber | Needs a rebuild, unsaved, or a warning |
| Red | Blocked, or an error |
| Neutral | For information, or waiting |

**Normal maps** must look like normal purple-blue ones in previews. Use `_reconstruct_dxt5nm_preview`, never the raw channels.

**MIP badges** go only on texture levels larger than the game's own, and show both sizes when the texture isn't square (`4Kx2K MIP0`). If you change the rules, change `BADGE_RULES_TAG` too, so old builds are redone.

**Accessibility:** when a tab or view changes, update `aria-selected`, `hidden` and the roles with it.

## Before you finish

1. Every `$("...")` ID in the JavaScript exists in `index.html` or in a template.
2. `python -m unittest discover -s tests -q -b` passes.
3. If Node is installed, `node --test tests/test_camo_ui_races.js` passes. It needs `  init();`, `loadCamoCatalog`, `saveCamoCatalogSelection` and `camoGeneration` to keep their names in `app.js`.
4. You've opened the app and looked at it.
