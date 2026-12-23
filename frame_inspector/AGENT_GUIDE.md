# Frame Inspector: agent guide

## Invariants

- Enable Settings→Advanced→Developer mode first. User alone captures: Replays→Save frames with F10 (request RenderDoc setup here if missing)→open replay, pause, F10. Sidecar `fsr`: separate D3D12 FSR; RenderDoc sees only result copy into HDR after TSSAA (`CopyResource`); `try` cannot rerun FSR.
- JSON output (~20s then 2–8s); artifacts `<frame>_files\`, capture unchanged. Open PNGs. Never copy/delete ~1 GB captures without asking.

## Active Architecture & Limits

`python -B frame_inspector/frame.py <cmd>`

- `list` / `passes <frame>` (reads/writes/GPU ms; `--slow` top20; ~30KB) / `find <frame> <name>` (effect/hash/shader/texture).
- `draw <frame> <event>` (`--all` arrays) / `shader <frame> <event|hash>` (`--stage vs`, `--stock`).
- `image <frame> <event>` (`--before`, `--texture <num|name>`, `--crop x,y,w,h`, `--range lo,hi`, `--channel r`, `--mip`, `--slice`).
- `pixel <frame> <x> <y>` (screen history; `--texture <num>` target coords) / `source <frame> <texture>`.
- `samplers <frame>` (`--anisotropic`) / `try <frame> <event> <file>` (`--texture`, `--crop`, `--range`, `--channel`) / `diff <a> <b>`.

Event = draw #; texture IDs (`#2939`) frame-local. Pass order (effect→output):

- Ground: `terrain/terrain2_5_virtual_texture`→cached tiles. Objects: `std_effects/PBS_*`, `speedtree/*`, `terrain/*`→G-buffer (4 targets+depth; 0=metal/gloss/flags, 1=normals, 2=colour, 3=motion).
- Shadows: `PBS_*`→main atlas 6144×9216 (3×); `speedtree/*`→1024×2048. `asm` distant atlas 6144×4096 updates incrementally.
- Depth: `auxiliary/hierarchical_z`→`g_hierarchicalZMap` R32F full; `ssao/ao#13`→`g_LowPrecisionDepthTexture` R16F half.
- AO/Contact: `ssao/ao#1–4`→half + TAA/blur; `std_effects/ss_shadows`→ambient target.
- Shadow mask: `shadow/dynamic_shadows#1–16` (tanks/objects), `#17–18` (trees), `volumetric_shadows`, `asm`; R=near, G/B=distant; 1=shadow, 0=sun.
- Reflections/Lighting: `std_effects/ssr`→half; `std_effects/resolve_lighting`→HDR R11G11B10; `water/*`, `wg_particles/*`, `gpu_particles/*`→HDR; `hdr/pbs_bloom`, `god_rays`, `lens_flare`→small targets.
- Resolve/UI: `hdr/combined_hdr_resolve`, `wg_color_grading`→screen; `unnamed...`, `gameface/*`→screen.

## Rejected / Do-Not-Retry

- Red `screen_mismatch.png` vs `screen_real.png`/`screen_replay.png`: check earlier image. Replay shapes valid, hidden maps untested, distant rock/tree/mountain shadows unreliable (3/17), tank mip/badges/normals unreliable, tiny UI errors.
- `try` = 1 frame (old AO/SSR/distant history dilutes). `stock` swaps 1 shader only. `diff` requires identical replay/camera F10 ±Load my mods (`with_mods`/`shadow_settings`); motion invalidates diff.
- GPU replay ≠ live FPS (×4 diff). PNG ≤1600 px; match `--range` (`black_to_white`).

## Traps & Verification

- Flow: `passes`→`draw.made_by`→`shader` (`.asm.txt`, `[unused]`, `code_starts_at_line`)→`image`. Compare bad/good pixel on full `screen_replay.png`; trace first divergence upstream; prove with `try` near/far; label inference.
- Rebuild `main()` from asm in `<hash>_template.hlsl` (verify unchanged first; flat colour isolates; `draws_affected` includes shared draws).
- Ask before core rebuild. Match `shadow/dynamic_shadows.10.dx11.fxo#7`, `*_kernel.py`, both `.10` (`ps_4_0`) & `.11` (`ps_5_0`), `shadows/build.py` `EFFECT_SPECS`. Check `git show cded181:shadows/ss_shadows_kernel.py`. Verify with `AGENTS` checks + `try <frame> <event> my.dxbc`.
- Shared candidates: verify VS, textures, constants (`resinfo` counts bound vs read). `unnamed` = UI or newer mod. Refresh `<frame>_files/index.json` if `changed by mod` is stale.
- Main depth reversed, shadow normal, Hi-Z far=1. D3D11 shares samplers (8× tanks/buildings). [Findings](../shadows/docs/FINDINGS.md).
