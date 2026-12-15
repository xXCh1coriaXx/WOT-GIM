# Opus 5.5 handoff | G.I.M particle V3 and FSR 4.1.2

13 December 2026 · Workspace `D:\World of Tanks MOD` · Repository `wot-unified-v1` · HEAD `a4fae6b` at handoff

## User decision

“Merge V3 and FSR4... ADD to GUI as well and update everything thats needed”

“Replay support now, with V3 available for normal play”

Continue implementation in the unified app. Keep particle work performance-only. The two features have separate execution paths. Normal play must remain free of the FSR proxy and worker. The isolated FSR client currently requires empty mod directories, so simultaneous V3 and FSR rendering has not been established.

Read the global and repo AGENTS.md first and frame_inspector/AGENT_GUIDE.md before capture work. Preserve unrelated work. No game launch, deployment, live proxy changes, cache rebuild, commit or push requested. Leave existing AA, shadows and other settings alone. Use isolated paths and mocked launches. Do not commit generated packages, AMD binaries, game files or captures.

## Current checkpoint

Two **untracked** files in the repo are the implementation so far. Preserve and include both. No managed build wiring, GUI controls or FSR backend have been added yet.

- [shadows/particle_kernel.py](../../../shadows/particle_kernel.py) exposes `particle_specs(EffectSpec)` and guarded DXBC patches.
- [tests/test_particle_kernel.py](../../../tests/test_particle_kernel.py) covers the exact stage set, rejection of unknown bytecode, checksums and expected V3 hashes. All three passed against the isolated replay copy. Both rebuilt FXOs separately matched the tested V3 archives byte for byte with WARP validation. The full integration suite remains pending.
- [V3 results](../particles/WOT-GIM-particles-v3.md) and [reference package](../../../scratch/particle_v3/final/WOT-GIM-particles-v3-EU-2.4.2.1-experimental.wotmod). Package SHA-256 `3e020d00f42920da99fbbf86df42c9f5a90e2cac7b851de7cedc0f4e87935245`. Target EU 2.4.2.1 #1011.

V3 covers 658 of 672 full-resolution draws in the two families across 13 Steppes captures. Saved particle-pass time versus stock was 0.299 ms on fireball 29319, 0.267 ms on dense smoke 29986 and 0.013 ms on Cliff 9983. Exclude 34718 due to replay mismatch. These are offline RX 9070 XT timings of portable DXBC. Live FPS, motion stability and RDNA 4 ISA gains are unproven.

## First change | Wire V3 into managed graphics

1. In `shadows/build.py` import the factory, add the module to recipe sources, create `PARTICLE_SPECS = particle_specs(EffectSpec)` after the type is defined. Keep the existing default standalone EFFECT_SPECS selection. Allow explicit member builds to select the two extra specs. Check the known-resource list in `shadows/shadow_patcher_gui.py`.
2. In `unified/unified_core.py` add a proposed default-off `particle_optimization` to DEFAULT_SHADOWS_CONFIG, SHADER_MEMBERS and the relevant config and recipe signatures. Follow `screen_space_reflections` for verification, sync preview and independent selection. Include `shadows/particle_kernel.py` in source fingerprinting. Check `unified/verify_unified.py` and `unified/gui_static/js/apply.js`.
3. Use exactly `shaders/wg_particles/default_particles.10.dx11.fxo` (#1463, #1464) and `shaders/gpu_particles/six_way_r.10.dx11.fxo` (#151, #152, #186, #187, #188). Keep #1467 stock. Reject unsupported inputs. Warn against duplicate standalone V1/V2/V3 overrides.
4. Add “Particle optimization V3” in `unified/gui_static/index.html` and render/collect in `js/shadows.js`. Cover old profiles, save and reload, status, cache invalidation, toggling off and all independent shader combinations. Start with `tests/test_shadow_feature_status.py`, `tests/test_shadow_controls.py` and `tests/test_tank_page_ui.js`. Compare managed output with the reference and verify unrelated members stay unchanged.

## Second change | FSR replay support

The working prototype lives **outside Git**. Inspect [C5 notes](../../../../fsr41-lab/gate-c/C5.md), [session preflight](../../../../fsr41-lab/gate-c/session.py), [worker and proxy lifecycle](../../../../fsr41-lab/gate-c/c3_session.py) and [launcher](../../../../FSR41-Replay-C1/AMD-FSR-Cliff.cmd). Do not execute the launcher during implementation.

- The reference command selects `--amd --run`. It uses `fsr41-lab/gate-c/amd-build` and the separate `FSR41-Replay-C1` client. The AMD path is Native AA at 2560×1440 with TSSAA Maximum, AMD sharpness 0.15 and WoT sharpening zeroed on routed frames. Retain stock history and fallback. AMD fixtures passed 92/92. No AMD replay log was visible at handoff. The older Soft run was uncapped. A future user-run capped comparison targets 165 FPS.
- **Important** — session.py pins the Cliff replay by filename and SHA-256. Calling the existing launcher from a generic replay picker would play the wrong replay. Preserve all preflight checks. If only Cliff is supported initially, expose an explicitly labelled Cliff-only action and explain the limitation. For broader support validate the selected replay and build compatibility, then ensure the exact validated file reaches the isolated executable. Never silently substitute Cliff.
- Suggested GUI design is an explicit, default-off replay action in `unified/gui_static/js/replays.js` and index.html. Show missing runtime or failed preflight with a useful reason. Keep normal replay launch and Camera Studio intact. Trace `unified/web/handler.py` through `unified/replay_lab/store.py::launch_replay`. Keep status checks read-only. Use existing job locking and report failures and restoration status.
- Reuse the verified worker and proxy lifecycle with trusted local dependencies. Verify runtime identity and paths before execution, reject links into live installs and busy clients, keep original proxy recovery on failure and exit, and never accept executable paths from the browser. Document external prerequisites for packaged builds. Avoid silently installing dependencies. Check whether the runtime can be distributed before including any binaries.
- Mock success, missing dependencies, wrong hashes, rejected replay, busy worker, launch failure and cleanup. Prove ordinary play never invokes the FSR path. Keep UI availability accurate when the lab is absent.

## Verification before reporting

From the repo in a fresh PowerShell process, use a fresh scratch data directory. Confirm isolated paths before tests.

```powershell
$env:WOT_GAME_DIR = 'D:\World of Tanks MOD\FSR41-Replay-C1'
$env:WOT_GIM_DATA_DIR = Join-Path $PWD 'scratch\opus-v3-fsr-tests'
python -B -m unittest discover -s tests -q -b
node --test (Get-ChildItem tests -Filter 'test_*.js').FullName
git diff --check
git status --short
```

Update README, GUI help, packaging and code map as applicable. Do a YAGNI pass, rerun affected checks after edits and report skipped tests, actual supported replay scope and remaining manual validation. Keep the installed client untouched.
