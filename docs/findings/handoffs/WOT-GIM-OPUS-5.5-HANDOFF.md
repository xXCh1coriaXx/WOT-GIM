# WOT G.I.M handoff for OPUS 5.5

14 December 2026 · user stopped implementation during Gate 2. Resume only on user direction.

## Workspace and scope

- Repo D:\World of Tanks MOD\wot-unified-v1, main a4fae6b. 169 status entries at stop. No commits, staging, deployment or game actions. Preserve ALL dirty/untracked work. Initial state had 57 entries including untracked particle, FSR, cinema modules, tests and shader files. Git diff against HEAD includes earlier user work. Never reset, clean or replace files wholesale from HEAD.
- Original detailed request C:\Users\ADMIN\.codex\attachments\7009d75a-8664-4377-adc8-2f8e90ed8bce\Pasted text.txt. Also honor the subsequent chat request for three-tier documentation compaction. Read global and repo AGENTS.md, scoped guides and unified/docs/GUI_DESIGN.md. User requested lead architecture/review with parallel Luna agents, disjoint ownership and explicit verification. PowerShell 5.1, chain with semicolons. Filter output. Stop after two failed approaches and ask if ambiguous.
- Never touch live game or production caches. Never close WorldOfTanks.exe. No --rebuild-cache, no deleting cache_upscaled or PNGs. Preserve config/defaults/looks/INI, API JSON, DOM IDs and ZIP_STORED. Preserve lock identity, request security, apply semantics, hot reload rollback. No deployment authorized.

## Reproduction

Run in repo root. Python 3.12.10, Node 24.24.0, installed setuptools and Ruff and editable project in existing Python. Use the existing isolated fixtures. Do not source anything from live game.

```powershell
$env:PYTHONUTF8='1'
$env:WOT_GAME_DIR="$PWD\scratch\gate\game"
$env:WOT_GIM_DATA_DIR="$PWD\scratch\gate\data"
$env:APPDATA="$PWD\scratch\gate\appdata"
python scripts/dev/code_map.py
python scripts/dev/quick_check.py --fast
python scripts/dev/quick_check.py --full
python unified/verify_unified.py
```

- quick_check sets both WOT variables to those scratch locations. Full mode includes python -B shadows/proxy/build_proxy.py without install. Scratch game has copied shader, scripts, misc packages, XML and stock EXE from separate FSR41-Replay-C1. Preferences are synthetic. Scratch data contains no configured tanks. If recipe changes require fixture refresh, inspect scratch/gate/prepare.py first. It builds graphics and Camera Studio archives and copies only to scratch game. Run with the above environment. Never invoke game or install proxy.
- Ignore scratch migration scripts imports.py, split.py and exports.py. These are one-time transformations, rerunning would overwrite subsequent edits. scratch/gate/old.wotmod is the pre-split comparison core. No pristine snapshot of entire initial dirty tree. Logs in scratch/gate/.

## Verification at stop

- Initial Python attempt ran 681 in 25.442s, one error from incomplete fixture, three skipped. Node 108/108 across nine files, 95 ms. User brief's 656 count was stale. After fixtures and Sprint 1, g1c.log 681 in 25.330s, two skipped, 25.61s total. Fast smoke 46 Python cases plus JS/static checks 0.78s before later splits.
- After splits unit5.log ran 684 in 26.376s, OK with two skipped. Latest full.log Python 684 in 25.720s, OK with two skipped, 108 JS pass, Ruff clean, 236 DOM IDs verified. Gate 2 is NOT green. Doc gate reported four retired files missing and I stopped the combined runner at user request. Standalone split proxy previously exited 0 with cinema, PE, frame tool and WARP scenarios in proxy2.log. Re-run combined gate after fixing doc discovery.
- All eight verify_unified checks passed with scratch stock EXE, no proxy, two packages, zero tanks. After XML codec/split only meta.xml changed versus old core, other members identical. No live behavior, visual quality, installed installer, actual texture workload or browser inspection verified. Search found 0 sys.path references in unified, textures/scripts, shadows, frame_inspector and tests, down from 97 lines in 60 files.

## First fix and review

1. scripts/dev/quick_check.py doc_budgets uses git ls-files -co, which lists deleted but tracked paths until staged. Filter discovered optional entries by is_file before adding limits, while retaining mandatory named checks. Do NOT stage to fix it. Retired paths are shadows/docs/TRACE_CAPTURES.md, HANDOFF_capture_analysis.md and textures/docs/STREAMING_FRAME_PACING.md, RDNA4_TEXTURE_EXPERIMENTS.md. Confirm map regenerated and budget, links/anchors, timings and skips. Inspect git diff --check and new files. Do final YAGNI pass. No blanket Ruff auto-fix on reexports.
2. Hot docs root/scoped AGENTS + .agents/CODE_MAP.md. Warm four-section guides shadows/docs/FINDINGS.md 5876 B, textures/docs/ENGINE_NOTES.md 4937 B, unified/docs/GUI_DESIGN.md 7248 B, frame_inspector/AGENT_GUIDE.md 4480 B. Caps 6000/5000/7500/4500 respectively, root 3000, scoped 1500, other warm 8000, map 8192. Cold docs/archive exempt. Seven original source documents archived verbatim, both shadows concatenated with two LF separator bytes. SHA256s verified against scratch/gate/history.json (shadow first 26902 bytes, second begins at 26904). Never read docs/archive/ unless auditing historical experiments. Raw history retained. Exhaustive semantic comparison of compact guides and final token count still pending. Recheck Markdown formatting, flags, RVAs, caster hashes, apply kinds, CSS tokens, accessibility and relative links. README and scoped pointers updated.
3. Sprint 1 includes .ignore/.rgignore, scripts/dev harness, client_manifest.json and generated proxy header. Review remaining literal stock hashes and public launch paths, manifest change invalidation, and installer smoke. FSR lab session uses explicit file loader. Do not run external lab. No material under tools/ should be committed.
4. Sprint 2 includes pyproject, canonical imports, installer ._pth, reload paths/locks, unified/types.py, router + seven route modules, unified/core/* and pure unified/core_recipe.py, textures/scripts splits and shared packed_xml codec, shadow CLI plus exe_patches/proxy_config/profile_apply/legacy_tk_gui, proxy_shared.h and four proxy translation units. Tk is lazy. Three new architecture tests. Baseline lines handler 1444, unified_core 1891, build_mod 2532, shadow_patcher_gui 2751, proxy_d3d11.cpp 2168, styles.css 2821. Recount final. Review generated import churn, facade exports, disabled feature fingerprint scope, script startup without editable install, pre-existing WIP preservation, and safety semantics. GUI and CLI profile consumers now use profile_apply. Replay check retains historical fallback, mutation path fails closed.

## Sprint 3 pending

- No frontend conversion or UX features landed. Luna-E interrupted while preparing scratch/gate/esm-front and scratch/gate/esm_convert.py. Inspect before using, assume incomplete, do not overwrite newer repo edits. Luna-F staged scratch/gate/css-stage/styles.css and css/{tokens,base,components,pages}.css. Agent verified byte-identical concatenation to original 51604 B. Not installed. HTTP static allowlist in unified/web/handler.py must allow /css/ if imported from /styles.css. Keep root path containment, gzip, ETags, CSP, session and CSRF.
- Native relative ESM, no bundler or window.WotGim.state. app.js already module, sixteen classic scripts. Replace shared writable bindings carefully. Convert all nine Node tests keeping assertions, direct imports for pure models. Check browser startup and UI on scratch server.
- Graphics tier badges and Standard (.wotmod only) preset. Patch-day banner and real safe degradation across builder/signature/planner/verify/status, without overwriting user preferences. Keep textures and Camera Studio active. Mismatched shader and water builders currently fail client validation. Preserve native safeguards.
- POST /api/diagnostics/export plus Settings Advanced, sanitize config and logs, include verification summary. Garage enabled Size labels amber reminder. Studio ? legend for listed keys, inspect PATHS=False and keep dormant film/path unless demonstrably safe. Per-tank texture counter (tank_packer progress already carries tank,current,total, jobs currently drops some fields). Per-tank storage size and safe clear action using proven hashed cache ownership, confirmation, mutation lock, no live testing. Add Python and JS tests for every feature. Re-run full gate, verify scratch, browser inspection, final docs/map/YAGNI and report counts/times/limitations.
