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
| **Dashboard** | `tanks` | What's pending, the WOTMOD inventory for the build output and active game version, and summary cards for the core mod, vehicles, camouflages and attachments. The camouflage **Manage** button opens the list of selected patterns here. |
| **Vehicles** | `vehicles` | **My Vehicles** (textures, camouflages and attachments per tank) and **+ Add from Client**. |
| **Shadows, Visuals & Proxy** | `shadows` | Graphics options. |
| **Replay Lab** | `replays` | Standalone Camera Studio toggle/status (`wotgim_camera_studio.wotmod`), detected PC replays list, and controls guide. |
| **Frame Inspector** | `inspector` | Opens a replay for F10 and lists the saved frames. Its buttons act at once and change no settings. |
| **Settings & Git** | `settings` | Setup Assistant, game folder, defaults, hardware, storage, window options and Git info. |

## Saving

- Every control updates `state.draft`. Changing it back to the saved value clears the unsaved mark.
- **Save** (`#btnSaveConfig`) is always visible: `Saved ✓` when there's nothing to save, `Save Config (N)` when there is. **Discard** (`#btnDiscardConfig`) appears next to it.
- **Never add a save button inside a tab.**
- **Review & Apply** opens the Dashboard plan. The preview includes draft changes and shows packages to build, sync, remove, or skip. The Dashboard's **Apply & Sync** saves first, then runs the plan.
- Saving patches changed fields (`flushUnsavedEdits()`, `PATCH /api/config`). Edits made while the request runs stay in the draft. If the file changed on disk too, the edits are merged. If both changed the same setting, `#configConflictDialog` asks the user what to do.
- An orange dot (`.tab-dot`) marks tabs with unsaved or pending changes.

**Default values stay live.** An item set to **Default** has no scale of its own, so it follows the global default in Settings. Never save the resolved number into the item.

**AI models aren't a choice.** Settings shows which ones are used, with no dropdowns.

## The Frame Inspector tab

These actions run at once and never create configuration drafts.

- **Open for F10** opens the chosen replay with RenderDoc loaded. Every file is put back when the game closes. With **Start the game without mods** ticked, it uses the game's Safe Mode. **Open normally** just opens the replay.
- Each saved frame shows its picture and **Show in folder**. Agents find the frames themselves, so there's nothing to copy.
- Agents study frames with `frame_inspector/frame.py`, not through the app.

Use `apiFetch("/api/inspector", ...)`. Load its state when the tab opens, and poll only while a capture replay is active.

## The Replay Lab list

It loads the newest 60 replays first (`/api/replay-lab?limit=60`), then all of them. The search covers every replay, but only 60 more are drawn at a time. An amber version badge means the replay was recorded in another game version.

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
3. If Node is installed, run `node --test tests/test_camo_ui_races.js tests/test_config_draft_ui.js`.
4. You've opened the app and looked at it.
