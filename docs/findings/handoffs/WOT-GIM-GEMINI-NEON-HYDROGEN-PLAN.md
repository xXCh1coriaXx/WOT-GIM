# WOT G.I.M. | Gemini NEON + Hydrogen swarm
## Small improvements players can feel

### Paste this into Gemini NEON

> Run this implementation sprint with your Hydrogen agent swarm. Work with the G.I.M. features already in the current working tree. Walk through the app as a player, find small annoyances, and fix them. Prioritize improvements that help players actually see better graphics in battle, get rid of unwanted visual settings, and know what Apply will do. Give each agent a narrow edit area. Implement, integrate and test the best changes in this session. Skip anything already solved. Return working changes with a short before/after summary. Keep the existing design and my saved choices.

### What counts as a win

A player picks a tank, improves its appearance, knows which WoT settings matter, and can undo an unwanted change without searching through multiple screens. An experienced player can make one graphics adjustment without disturbing unrelated settings.

Aim for three to five small, independently useful fixes. Include at least one improvement to the actual settings or content players take into battle if a reproducible issue exists. A shorter click path, corrected dependency or clearer next action is enough. Never manufacture a bug or change defaults just to fill a quota.

### NEON preflight

- Work in D:\World of Tanks MOD\wot-unified-v1. Read AGENTS.md, unified/gui_static/AGENTS.md and unified/docs/GUI_DESIGN.md. Read scoped instructions for any other area touched.
- Planning snapshot on 15 December 2026 was 4e1fd88 with 32 status entries. Include pending work such as shadows/cpu_opt/ and shadows/proxy/staging_upload.h. Record current HEAD, status and starting diffs for affected files. Preserve all unrelated edits. No reset, stash, clean or fresh checkout that discards local work.
- Use current UI fixtures or a scratch app with WOT_GAME_DIR pointing to a fake game and WOT_GIM_DATA_DIR to separate scratch data. Verify isolation before launching the app. No live clients, actual game preferences, production caches, --rebuild-cache, deployments, game launches, commits, pushes or releases.
- Dispatch independent Hydrogen agents in parallel within available capacity. Give each the shared rules and its packet below. NEON owns shared files, including index.html, events.js, shell.js, shared CSS, shared tests and docs. Workers return small proposed hunks for those files. If isolated workers cannot see pending changes, use the shared tree with exclusive file ownership or integrate their proposed diffs centrally.
- Start by reproducing the user journey. Confirm each candidate against current code and fixtures. Prefer one small fix per lane. If an issue is already solved, choose a nearby observed annoyance or return no change. After two failed approaches or unresolved ambiguity, stop that item and flag it to NEON.

### H1 · Make improved graphics visible

Own unified/gui_static/js/apply.js and focused Apply tests.

The Garage already has a first-Apply reminder for Maximum Texture Quality. Other requirements are scattered across Graphics. Improve that existing reminder.

- Derive a compact line from the successfully applied features. Mention Maximum Texture Quality for relevant texture work, Maximum Shadow Quality for soft building shadows, and keeping SSR enabled for extended reflections. Verify exact labels against project evidence. Include only relevant advice.
- Example for a player who enabled building shadows and reflections only — “In WoT, set Shadow Quality to Maximum and keep SSR on.”
- A pending edit, unsupported feature, failed build or removal must never trigger misleading advice. Check whether the available state is reliable. If it is insufficient, reuse the existing Graphics hints beside the relevant controls instead of guessing.
- Keep computeApplyState() authoritative. No extra modal, permanent banner or automatic changes to WoT preferences. Test a texture-only case, graphics-only case, mixed case and failure.

### H2 · Make shadow controls behave predictably

Own unified/gui_static/js/shadows.js and focused dependency tests. Read shadows/AGENTS.md if tracing the build path.

- Reproduce this sequence in a fixture. Enable High-resolution shadows and Sharper building shadows, then turn High-resolution shadows off. Inspect the visible control, collected draft, saved config, plan and reload.
- applyShadowDeps() currently disables the dependent control while collectShadowsConfig() reads its checked state. Check downstream handling before declaring a bug. Compare with Longer shadow distance and Sharper shadows far away.
- If the UI leaves an impossible selection active, align the displayed state with the effective result. Preserve intentional dormant preferences when supported. Only explicit user edits may change saved choices. Rendering and game updates must never clear them.
- Confirm Standard clears applicable Game program options without touching unrelated effects or atlas scale. Check 2×, 3× and 4×. Preserve the existing 600 m option and renderer.
- Explain the observable improvement in one sentence. Do not promise sharper shadows or higher FPS without measurements.

### H3 · Help players remove debug markings before battle

Own unified/gui_static/js/tanks.js and vehicles.js plus focused tank-page tests.

- The Garage already warns about Size labels. Check how many clicks it takes to find and fix the affected tank. Reuse existing tank navigation, per-tank controls and bulk actions.
- For one affected tank, make the warning lead directly to its existing control if that path is missing. For several tanks, reuse an existing relevant selection or clearly identify the affected tanks. Avoid a new filter system or silently changing the whole garage.
- Confirm the player can turn labels off and Apply without losing tank selection, upscaling choices, camouflages or attachments. Check disabled tanks, unsaved edits and failed Apply. Make the distinction between pending removal and installed content clear.
- If already handled, inspect the existing before/after texture viewer. Fix one concrete discoverability or empty-state issue only if needed. Never build a second comparison viewer.

### H4 · Make Apply understandable

Own unified/gui_static/js/dashboard.js and draft.js where relevant. Give NEON proposed changes for shared files and H1-owned Apply logic. H1 integrates any apply.js hunk after its first task.

- Walk one tank edit, one graphics-only edit, one removal and one blocked action. Look for generic “Graphics patch” wording when the player changed only the CPU optimizer, or a button that gives no useful next step.
- Use existing plan details to distinguish the affected feature when reliable. For ambiguous plans use accurate neutral wording such as “Game program changes”. Make a removal distinguishable from an installation if the plan exposes it. Keep existing risk information visible.
- Keep the Garage and compact Apply bar consistent. Use the existing details area. Do not add a wizard, extra confirmation on routine changes or duplicate status badges.
- Verify that saving, waiting, running, failure and success remain truthful. Never infer installation from a checkbox.

### NEON integration and player check

1. Integrate the strongest changes, dropping cosmetic churn and speculative work. Keep shared event handlers, keyboard behavior and the existing draft/save flow intact. Avoid changing optimizer defaults, native code, models, presets or shader behavior in this UX sprint. Flag any separate release risks briefly.
2. Walk a fresh profile and a returning profile through add tank → adjust graphics → review → Apply → correct a setting → Apply again using fixtures. Check a narrow window, normal desktop width and keyboard navigation. Capture before/after screenshots if the scratch UI is available. Label any unverified visual behavior.
3. Reassign a Hydrogen worker to review another worker's result. Check for extra clicks, clutter, accidental configuration changes, confusing copy and stale state. Fix reproducible regressions.
4. Perform a YAGNI pass. Remove redundant helpers, dead copy and unused styles. Update only affected documentation and tests. Run focused regressions, git diff --check and python scripts/dev/quick_check.py --fast after integration. Use the full Python suite if backend behavior changed. Inspect new files separately. Report any failing checks accurately.
5. Return a short table with the old friction, what changed, how to try it and test result. Include changed paths, unresolved risks and any live visual checks still needed. No research dossier, roadmap expansion or marketing work.

### Boundaries

Keep the sprint centered on the current app. No new rendering systems, FSR expansion, CPU tuning, benchmark campaigns, new settings pages or large redesigns. If a change needs a new subsystem, defer it and pick a smaller improvement. The owner wants working polish from existing features.
