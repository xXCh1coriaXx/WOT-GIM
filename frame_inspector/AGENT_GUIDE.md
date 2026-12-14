# Frame Inspector: agent guide

## Invariants

- User alone runs/captures: Replays→Save frames with F10→open replay, pause, F10. Ask for needed view. Sidecar fsr: separate D3D12 FSR; RenderDoc sees only result copy into HDR after TSSAA (CopyResource); try cannot rerun FSR.
- JSON; ~20s then 2–8s; artifacts <frame>_files\, source unchanged. Open PNGs. Never copy/delete ~1GB captures without asking.

## Active Architecture & Limits

python -B frame_inspector/frame.py list or passes 3963 (substring).

- list: newest saved frames.
- passes <frame>: passes/read/write/GPU time; --slow top20; ~30KB, save.
- find <frame> <name>: effect/hash/shader texture draws.
- draw <frame> <event>: shaders/textures/provenance/constants/state; --all arrays.
- shader <frame> <event-or-hash>: code/files/stock-mod/template; --stage vs; --stock original.
- image <frame> <event>: output; --before,--texture <num-or-name>,--crop x,y,w,h,--range low,high,--channel r,--mip,--slice.
- pixel <frame> <x> <y>: screen draw/color history (surface_draw visible); --texture <num> target coords.
- source <frame> <texture>: texture writers/readers.
- samplers <frame>: filter/aniso/bias/LOD + slots; --anisotropic; draw slots.
- try <frame> <event> <file>: replace shader (stock original); --texture,--crop,--range,--channel.
- diff <a> <b>: shader/constants/targets/pictures.

Event=draw number; texture IDs (#2939) frame-local. Pass order (effect→output):

- Ground textures: terrain/terrain2_5_virtual_texture→cached tiles.
- Objects: std_effects/PBS_*, speedtree/*, terrain/*→G-buffer (4 targets+depth).
- Tank/object shadows: PBS_*, no colour→main atlas 6144×9216 at 3×. Tree shadows: speedtree/*, no colour→1024×2048.
- Precise depth: auxiliary/hierarchical_z→g_hierarchicalZMap R32F full. Rough depth: ssao/ao#13→g_LowPrecisionDepthTexture R16F half.
- Ambient shading: ssao/ao#1–4→half, TAA/upsample/blur. Contact shadows: std_effects/ss_shadows→ambient target.
- Shadow mask: shadow/dynamic_shadows#1–16 tanks/objects, #17–18 trees, volumetric_shadows, asm; red near, green/blue distant; 1 shadow, 0 sun.
- Reflections: std_effects/ssr→half. Lighting: std_effects/resolve_lighting→HDR R11G11B10.
- Water/particles: water/*,wg_particles/*,gpu_particles/*→HDR. Bloom/rays/flares: hdr/pbs_bloom,god_rays,lens_flare→small targets.
- Finished picture: hdr/combined_hdr_resolve,wg_color_grading→screen. Interface: unnamed ...,gameface/*→screen.

G-buffer 0 metal/gloss/flags; 1 normals; 2 colour; 3 movement. asm distant atlas 6144×4096 updates over frames; only refreshed part appears.

## Rejected / Do-Not-Retry

- Red screen_mismatch.png vs screen_real.png/screen_replay.png: check earlier image. Replay shapes often valid, hidden maps untested, distant rock/tree/mountain shadows unreliable (3/17), tank mip/badges/normals unreliable, tiny UI errors.
- try=one frame, old AO/SSR/distant history dilutes result. stock changes one shader only (before mod/after stock, other mods/atlas remain). diff needs identical replay/camera F10 ±Load my mods, check with_mods/shadow_settings. Movement invalidates comparison.
- GPU replay ≠ live FPS. Difference ×4. PNG ≤1600px, full-res numbers. Crop, match --range (black_to_white).

## Traps & Verification

- passes→draw.made_by→shader (.asm.txt, [unused], code_starts_at_line)→image. Compare bad/good pixel on full screen_replay.png. First divergence→draw→pixel --texture (colour) or image --crop (depth/mask). Repeat upstream. Prove with try near/far. Label inference.
- Rebuild main() from asm in <hash>_template.hlsl. Verify unchanged first. Flat colour isolates. Inspect before/after/difference at step+screen across frames. draws_affected includes shared draws.
- Ask before core rebuild. Match effect/index shadow/dynamic_shadows.10.dx11.fxo#7, *_kernel.py, both .10 ps_4_0 and .11 ps_5_0 (template), shadows/build.py EFFECT_SPECS. Reject stock/binding/D3D mismatch. git show cded181:shadows/ss_shadows_kernel.py. AGENTS checks + try <frame> <event> my.dxbc.
- Shared candidates: verify VS, textures, constants. Bound ≠ read (resinfo counts), inspect VS manually. unnamed often UI or newer mod. changed by mod compares current install. Refresh <frame>_files/index.json.
- Main depth reversed, shadow normal, hierarchical far=1. D3D11 shares samplers (8× tanks/buildings), inspect first. [Prior findings](../shadows/docs/FINDINGS.md).
