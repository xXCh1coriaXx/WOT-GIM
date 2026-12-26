# GUI design

## Invariants

- Draft only: state.draft; no autosave/tab Save; shared bottom bar offers Apply/Save for later. Revert clears dirty. flushUnsavedEdits()→PATCH /api/config: in-flight edits stay drafted, disjoint disk changes merge, same-field conflicts #configConflictDialog. Page change/save failure/refused conflict retain draft; Discard confirms, reload warns. Default removes override (e.g. am_scale), follows global live value. Fixed models/no dropdown.
- Apply alone mutates game. Claim Built/Applied only after file/server confirmation. Close to tray releases clean views after JS acknowledgement. One-line errors. Long/destructive actions: confirmDialog({title,text,action,danger}), exact effect, Cancel focus; never window.confirm.
- Sync aria-selected, hidden, tabindex, roles; tabs/sections arrows/Home/End. Preserve IDs/draft keys; keyboard menus/dialogs; hide missing art. Filter toggles=.filter-btn, switches=role="switch", sliders/popups in skin.css. Right-click (`js/context_menu.js`): #contextMenu, native input passthrough, fallback app menu. Shortcuts: Ctrl+K/slash search, Alt+1-5 tabs, Ctrl+L log.
- CSS vars only: --bg-base, --accent, --text-main, --font-heading, --font-sans, --font-mono, --radius 2px, --gold, --space-1..6, --text-xs..xl. Every color in tokens.css; shared look in skin.css; no filter/backdrop or idle animation. Fluid clamp(); 2200/1800/900/640 & max-height 760/660. Music only (garage_ambience.*). Status: green current, amber warn, red error, neutral idle.
- Check $() IDs, quick_check.py.

## Architecture & Limits

| Page | Contract |
|---|---|
| Header | Garage/Graphics/Replays/Settings. showPage() syncs ARIA+/api/ui-state. Subpages keep parent+data-back-to (vehicles, camos, attachments, inspector). WoT version/missing+folder tooltip. Tools Verify/Rebuild/Reload/Quit (btnVerifyAll, btnRebuildAll, btnRestartGui, btnShutdown), aria-expanded/outside/Esc/arrows, Reload→Garage, Quit/✕ ask #closeDialog when dirty/job (close.js). #patchDayBanner=patchDayLine. |
| Garage | --hangar-art, #hangarStage (≥1200px, follows hover/focus), shortcuts, count/size/Select/Bulk/Add. Cards/list, search (incl styles), filters (Favorites/Recent 30d/Clear), sorts, 60/page. Select (Esc exits)+Bulk (Remove)+right-click Remove/Rebuild/Select. Out-of-date notice. Package fold. No nested controls (star sibling). Switch stages upscaling. Gear overrides color/Default. Size label reminder. |
| Camos/attachments | Add selects supported equipped items, preserving shared opt-outs. Only equipped 3D styles build. Camos detail/use/size/build/rescan/remove unavailable/chosen, explain sharing. Attachments status/chosen, game thumbs by id, Settings scale, removable unequipped. |
| Tank/Add | --workshop-art, faint flag; .workspace-banner (also camos/attachments). Garage back, myVehiclesView/vehiclesCatalog. Prev/next/list + ≤7 flags, Garage order, art/name/tier/class/status/Use. 2×/4×/Default radios. Compare first hull color (2048 px copy, full when zoomed). Camos/attachments. Closed Advanced: surface, tracks/wheels, 3D chassis, size labels/all, textures, Rebuild if built, Refresh. Remove. Apply builds missing. Attachment name+ID tooltip. Duplicate camos +nation/file. |
| Graphics | Left tabs, split SSR/TAA inspector, artwork or CPU info, draft summary (incl diagnostic_logs), Game program/removal folds. Switch+sentence/cost, status iff on/pending/blocked. Unsupported off-only; one version notice (banner, else #nativeVersionWarn). applyShadowDeps syncs schema range limits and disables unmet deps. Particle V3 red Duplicate mod. Mod package/Game program/Diagnostics/Needs badges; rest under More. Presets draft-only, never Experimental; Stable confirms. Logging in Settings. Amber Paused. |
| Replays | Camera Studio, sticky search/tank/Wins/Ace/Mine/sort/Clear, hide impossible. replay_list.js pure; replays.js pages by 60, keep filters/focus/scroll. Blank+hint missing result, hide random+same version, amber others. Select for details. Double-click/Enter/Play share openReplay version and running guards. Developer mode only: F10/mods, RenderDoc setup on request and Inspector. Capture never persists. |
| Settings | settingsNav vertical (<900px row), persist settings_section. Dots dirty/setup/disk/folder. settings_model.js pure; settings.js draws. Game/setupSummary/Install/Show all. Quality cfgUpscaleMode, hardwareRecommendation (draft), defaults (attachment_scale saved if set/not 2), include_camos, VRAM profile. Storage bar/table/Move/cleanups/per-tank Delete + not-in-garage recovery. App/Simple/Advanced via ui-state. Developer mode: logs/Git/replays/read-only Development (6 areas, Right now default). Welcome: 3-step guide, never applies. |
| Apply | Pure computeApplyState(status/plan/diff/jobs/game/outcome/setup) in apply.js drives shell.js #applyHero+#applyBar. Bar across pages for changes/Apply, save-only/Save, bad-folder/Choose+Discard, game-running/disabled, working/red Cancel (.btn-stop, Apply's spot), failed/Retry+log+diagnostics+next step, blocked/details. Also loading, plan-error, no-client, setup, up-to-date. Review dialog has Apply. Activity: right panel ≥1051px, Esc closes; log fills it and follows at the end; equal notices merge ×N. |

## Rejected / Do-Not-Retry

- One Apply path: flushUnsavedEdits() then POST /api/actions/apply-core {} (no apply_native). Stop on failure/conflict. Review changes, dirty Save for later/Discard. No guessed estimates.
- Render never mutates draft. _reconstruct_dxt5nm_preview for normals. MIP above native only, both axes non-square. Bump BADGE_RULES_TAG on changes.
- Inspector immediate, no draft/copy UI. Show image/folder, link Replays F10, hint RenderDoc. Garage Sync %LOCALAPPDATA%/WOT-GIM/garage_snapshot.json missing → open Garage.

## Traps & Verification

- Count each tank/core/camos/attachments/Studio/patch once incl edits; no-build settings once. SSE state.last_outcome/done survives reload until next run. Ignore cancel/Verify checks, hide stale failure on idle/edit.
- /api/game-running snapshot/no subprocess: ask load/focus/status refresh; poll 5s only if pollGame+visible. gameRunning=null initially; omit “· closed”. Progress names part, never files (log); queue only with log open. Footer collapsed/opens on failure; Verify #verifyDialog problems first/one-line; confirmDialog.
- First run no-client→setup→first-tank→changes. runSetupSteps once in order, stop failure/cancel/still needed (state.setupNote). Applied/rebuilt: say so + WoT settings line.
- js/tanks.js tankInfo(entry,facts) sole name/short/tier/Roman/class/nation (/api/vehicle-facts once, else config/catalogue; no raw display_name). Add loads /api/catalog once; filterCatalog ignores case/accents/spaces/punctuation (E 50 Ausf. M/belier). Flag/tier(I→XI)/class toggles once (aria-pressed, focus stays). Only my garage defaults on; search all; hide no-tier unless searched; #catalogPager, pinned Already added grid, click-pick+Select all+sticky Add; Add→Added ✓ · Open. Ticked add "Add N tanks". Sibling open/switch/quality. modules.js registers previews/deps. Confirm planned removals.
- Reload #reloadOverlay: every error path calls setReloading(false).
