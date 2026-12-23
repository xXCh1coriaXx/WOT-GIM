# GUI design

## Invariants

- Draft only: state.draft; no autosave/tab Save; top apply area offers Apply/Save for later. Revert clears dirty. flushUnsavedEdits()→PATCH /api/config: in-flight edits stay drafted, disjoint disk changes merge, same-field conflicts #configConflictDialog. Page change/save failure/refused conflict retain draft; Discard confirms, reload warns. Default removes override (e.g. am_scale), follows global live value. Fixed models/no dropdown.
- Apply alone mutates game. Claim Built/Applied only after file/server confirmation. Close to tray releases clean views after JS acknowledgement. One-line errors. Long/destructive actions: confirmDialog({title,text,action,danger}), exact effect, Cancel focus; never window.confirm.
- Sync aria-selected, hidden, tabindex, roles; tabs/sections arrows/Home/End. Preserve IDs/draft keys; keyboard menus/dialogs; hide missing art.
- CSS vars only: --bg-base, --accent, --text-main, --font-heading, --font-sans, --font-mono, --radius 2px, --gold, --space-1..6, --text-xs..2xl. Dark/orange/cream; orange only selected tab/on switch/focus/Apply; breakpoints 900/640. Shared .btn neutral/.btn-go/.pill-badge/.card/.tile/.tank-card/closed .fold/.filter-btn+group/.section-row/.page-head/.control-row+.action-row/.hint/switch role/.modal. Status: green current, amber rebuild-unsaved-warning, red blocked-error, neutral info-waiting.
- Check $() IDs in HTML/templates, quick_check.py, and inspect app.

## Active Architecture & Limits

| Page | Contract |
|---|---|
| Header | Garage/Graphics/Replays/Settings. showPage() syncs ARIA+/api/ui-state. Subpages keep parent+data-back-to (vehicles, camos, attachments, inspector). Startup: tanks, vehicles, shadows, replays. WoT version/missing+folder tooltip. Tools Verify/Rebuild/Reload/Quit (btnVerifyAll, btnRebuildAll, btnRestartGui, btnShutdown), aria-expanded/outside/Esc/arrows, retain disables, Quit confirms dirty/job. #patchDayBanner=patchDayLine. |
| Garage | Compact Apply, shortcuts, count/size/Add. Flag cards or list, search/build filter, tier/name/size sort, 60 at a time. Package files fold: graphics/Rebuild+table. No nested controls. Enable/build on tank page. Size label reminder+jump. |
| Camos/attachments | Add selects supported equipped items, preserving shared opt-outs. Only equipped 3D styles build. Camos detail/use/size/build/rescan/remove unavailable/chosen, explain sharing. Attachments status/chosen, game thumbs by id, Settings scale, removable unequipped. |
| Tank/Add | Garage back, myVehiclesView/vehiclesCatalog. Prev/next/list + ≤7 flag shortcuts in Garage order, art/name/tier/class/status/Use. Sharp 2×/Sharpest 4×/Default radios. Compare first hull colour. Camos/attachments. Closed Advanced: surface, tracks/wheels, 3D chassis, size labels/all, textures, Rebuild if built, Refresh. Remove last. Apply builds missing. Attachment garage/readable name+ID tooltip. Duplicate camos +nation/file. Explain last-account mismatch. |
| Graphics | Five tabs, draft summary (incl diagnostic_logs), Game program/removal folds. Switch+sentence/cost, status iff on/pending/blocked. Expanded CSM/ASM. Shared program note, unsupported off-only+reason. SSR independent. applyShadowDeps syncs schema range limits and disables unmet deps. Particle V3 red Duplicate mod. Mod package/Game program/Diagnostics badges; Standard clears GAME_PROGRAM_OPTIONS. Logging in Settings. Amber Paused. |
| Replays | Camera Studio, sticky search/tank/Wins/Ace/Mine/sort/Clear, hide impossible. replay_list.js pure; replays.js pages by 60, keep filters/focus/scroll. Newest local days. Blank+hint missing result, hide random+same version, amber others. One launch, explain running. Developer mode only: F10/mods, RenderDoc setup on request and Inspector. Capture never persists. FSR needs authorized Engineering and lab, confirm/check replay. Exclusive unless fsr_replay.capture. |
| Settings | settingsNav vertical (<900px row), persist settings_section. Dots dirty/setup/disk/folder. settings_model.js pure; settings.js draws. Game version/cfgGameDir/Change/Find/Open, setupSummary, Install missing, Show all checks. Quality cfgUpscaleMode, defaults (attachment_scale saved only if set/not 2), include_camos, VRAM profile, retain overrides. Storage bar/table/Move/cleanups/per-tank Delete. App startup/window/version/data. Advanced computeModeSummary/cores/GPU/models/Folders/Diagnostics always available. Developer mode (off by default, immediate ui.developer_mode) adds logging, Git info and replay tools. Private tab requires a separate authorized connector. |
| Apply | Pure computeApplyState(status/plan/diff/jobs/game/outcome/setup) in apply.js drives shell.js #applyHero+#applyBar. Bar only changes/Apply, save-only/Save, bad-folder/Choose+Discard, game-running/disabled, working/Cancel, failed/Retry+log, blocked/details. Also loading, plan-error, no-client/Choose, setup/Install missing, first-tank/Add, up-to-date. Test in test_apply_state.js. |

## Rejected / Do-Not-Retry

- One Apply path: flushUnsavedEdits() then POST /api/actions/apply-core {} (omit apply_native). Stop on failure/conflict. See details, dirty Save for later/Discard. No guessed estimates.
- Render never mutates draft. _reconstruct_dxt5nm_preview for normals. MIP above native only, both axes non-square. Bump BADGE_RULES_TAG on changes.
- Inspector immediate, no draft/copy UI. Show image/folder, link Replays F10, hint RenderDoc. Garage Sync %LOCALAPPDATA%/WOT-GIM/garage_snapshot.json missing → open Garage.

## Traps & Verification

- Count each tank/core/camos/attachments/Studio/patch once incl edits, no-build setting once. SSE state.last_outcome/done survives reload until next run. Ignore cancel/Verify checks, hide stale failure on idle/edit.
- /api/game-running snapshot/no subprocess: ask load/focus/status refresh; poll 5s only if pollGame+visible. gameRunning=null initially; omit “· closed”. Progress names part, never files (log); queue only with log open. Footer collapsed/opens on failure; Verify #verifyDialog problems first/one-line; confirmDialog <dialog>, Cancel focused.
- First run no-client→setup→first-tank→changes. runSetupSteps once in order, stop failure/cancel/still needed (state.setupNote). First success until edit: applied WoT settings line.
- js/tanks.js pure tankInfo(entry,facts) sole name/short/tier/Roman/class/nation: /api/vehicle-facts once (state.vehicleFacts), else config/catalogue; never show display_name directly. Game pictures, hide missing. Add loads /api/catalog once; filterCatalog ignores case/accents/spaces/punctuation (E 50 Ausf. M/belier). Flag/tier/class toggles built once (aria-pressed, focus stays). Only my garage defaults on if data; search all; hide no-tier unless searched; tier-desc, batches 60/Show more; Add→Added ✓ · Open. Card 1 button, spoken name/tier/class/In game/size/Open.
- Reload #reloadOverlay: every error path calls setReloading(false).
