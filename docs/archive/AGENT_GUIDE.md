# Frame Inspector: guide for agents

A saved frame holds everything World of Tanks drew for one picture. With `frame.py` you can see every step, follow a pixel back to what made it, and test a shader change without the game.

```powershell
python -B frame_inspector/frame.py list
python -B frame_inspector/frame.py passes 3963      # part of the name is enough
```

**Never start the game.** Only the user saves frames: **Replays** page, turn on **Save frames with F10**, click a replay, pause, press **F10**. If the frame you need isn't there, ask for it and say what must be on screen. Frames whose sidecar has `fsr` come from an FSR 4.1 replay (also switch on **Open replays with FSR 4.1**): there FSR runs in a separate D3D12 program, so RenderDoc only records its result being copied into the game's HDR target (a `CopyResource` after the TSSAA steps). The copied picture is what the FSR texture held when RenderDoc saved it, and `try` can't re-run FSR.

Answers are JSON. The first command on a frame takes about 20 seconds, the rest 2 to 8. Everything the tool makes goes into `<frame>_files\` beside the frame. The frame itself never changes.

## Check this first: does the replay match the screen?

RenderDoc draws the frame again from the recording, and sometimes a part comes out wrong. The tool compares the result with the picture of the real screen and starts its answer with a `warning` when they differ.

- **Don't draw conclusions from the areas it lists.** `screen_mismatch.png` marks them in red.
- It sees only the finished screen. A wrong shadow map or a wrong part that ends up hidden doesn't show. If a result looks odd, look at `image` for the steps before it.
- Compare `screen_real.png` with `screen_replay.png` yourself. Both have the size of the screen. In a marked area the colours are wrong, but the list of draws and the shapes usually hold.
- Two causes keep coming back, in 17 frames so far:
  - **Distant shadows** on far rocks, trees and mountains (3 frames). They come out too dark, or in the wrong place. Near shadows and tanks in the same frame are fine.
  - **Texture detail** on tanks. The replay picks a slightly different mip level. It shows most on the coloured 4K MIP badges and hardly on normal textures. So don't judge mip levels from a replay.
- Very small areas are often interface symbols. Look at the picture before you throw a frame away.

## The commands

| Command | Answer |
|---|---|
| `list` | Saved frames, newest first |
| `passes <frame>` | Map of the frame: each step, what it reads, what it writes, its GPU time. `--slow` shows the 20 slowest. It's about 30 KB, so save it to a file. |
| `find <frame> <name>` | Draws that use an effect, a shader hash, or a texture by the name shaders give it |
| `draw <frame> <event>` | One draw: shaders, textures and who made them, named constants, render state. `--all` shows every entry of long arrays. |
| `shader <frame> <event or hash>` | Readable code, every game file that holds it, stock or changed by a mod, and an HLSL template. `--stage vs` for the vertex shader, `--stock` for the game's own version of one the mod changed. |
| `image <frame> <event>` | PNG of what the draw wrote. `--before`, `--texture <number or name>`, `--crop x,y,w,h`, `--range low,high`, `--channel r`, `--mip`, `--slice` |
| `pixel <frame> <x> <y>` | Every draw that changed this screen pixel, with the colour before and after. `surface_draw` is the object you see. `--texture <number>` follows another colour target, such as a half-size one. `x` and `y` then count its own pixels. |
| `source <frame> <texture>` | Who wrote and who read a texture |
| `samplers <frame>` | Every sampler object: filtering, anisotropy, bias and LOD limits, and which shaders sample which textures through it. `--anisotropic` for those only. `draw` shows the same per slot. |
| `try <frame> <event> <file>` | Replays the whole frame with your shader in that draw's place. `stock` uses the game's own version. Takes `--texture`, `--crop`, `--range` and `--channel` too. |
| `diff <a> <b>` | Shaders, constants, targets and pictures that differ |

**Event** = draw number. **Texture numbers** (`#2939`) belong to one frame. Look them up again in the next.

Always open the PNGs. Numbers alone miss most problems.

## Recipe: understand how the engine does something

1. `passes`, and find the step by its effect name.
2. `draw` on it. `made_by` says which draw filled each texture, so you can walk backwards.
3. `shader`, then read the `.asm.txt` file. The top lists the constants by name, and `[unused]` means the shader never reads it. The instructions begin at `code_starts_at_line`.
4. `image` for what goes in and what comes out.

## Recipe: explain something that looks wrong

1. Get its position on screen in pixels of the full frame. `screen_replay.png` is the finished picture.
2. `pixel` on a wrong spot **and** on a good spot beside it. The first row where they part ways is the step to study.
3. `draw` on that step, then look at the textures it reads: `pixel --texture` for colour targets, `image --crop` for depth and shadow maps. Repeat until the input is right and the output is wrong.
4. Prove it with `try`: change only that step and see if the problem goes away.

Say what you measured and what you assume. "The shadow mask is 0.4 here and 1.0 beside it" is a finding. "Shadows look off" isn't.

## Recipe: try a shader change

1. `shader <frame> <event>` writes `<hash>_template.hlsl`. It declares everything at the place the game uses.
2. Copy it and write `main()`. The instructions are in the `.asm.txt` file. **Rebuild the original first**, and check with `try` that nothing changes. Then make your change.
3. `try <frame> <event> my.hlsl`. `draws_affected` says how many draws share the shader: they all change.
4. Open `..._before.png`, `..._after.png` and `..._difference.png`, for the step and for the finished screen. The difference is 4 times stronger than in reality. **Big pictures are shrunk to 1600 pixels, which hides fine edges.** Add `--crop x,y,w,h` to see real pixels. The numbers always cover the whole texture.

To see only where a draw ends up, return a flat colour.

Try it on more than one frame, near and far, before you call it better.

### Turn a working test into a real change

`try` changes nothing in the mod. The mod patches the game's compiled shaders in `shadows/`:

1. Find the effect file and number with `shader` (`shadow/dynamic_shadows.10.dx11.fxo#7`). `.10` and `.11` files are separate: patch both.
2. Add or edit the patch in the matching `*_kernel.py`. They edit instructions. Compiling HLSL is easier: a removed patch shows how, see `git show cded181:shadows/ss_shadows_kernel.py`.
3. Register it in `EFFECT_SPECS` in [build.py](../shadows/build.py). The build refuses a stock shader it doesn't know, changed bindings, and code Direct3D rejects. Templates compile as `ps_5_0`, but `.10` files need `ps_4_0`.
4. Run the tests in [AGENTS.md](../AGENTS.md), and `try <frame> <event> my.dxbc` with the built shader.

This makes every user rebuild the core mod, so ask the user first.

## Recipe: check what a mod change does

**One shader:** `try <frame> <event> stock` shows the same frame without the change. Nothing else differs, so this is the cleanest test. Mind the direction: `before` is with the mod, `after` is the game's own. The mod's larger shadow maps and its other shaders stay on.

**Everything:** compare two frames with `diff`. The view must be the same, so ask the user to:
1. open the replay with **Save frames with F10** on, load a saved **Replay Lab** scene, pause and press **F10**
2. do it again with **Load my mods** unticked, at the same scene and moment

`diff` warns if the camera moved. Then most differences mean nothing: use `try` instead. `with_mods` and `shadow_settings` say how each frame was made.

## How a frame is built

Numbers differ per frame. The order doesn't.

| Step | Effect | Result |
|---|---|---|
| Ground textures | `terrain/terrain2_5_virtual_texture` | Cached tiles for later |
| Objects | `std_effects/PBS_*`, `speedtree/*`, `terrain/*` | G-buffer: 4 targets and depth, see below |
| Tank and object shadows | `PBS_*`, no colour target | Main atlas, 6144×9216 at 3× |
| Tree shadows | `speedtree/*`, no colour target | 1024×2048 |
| Precise depth | `auxiliary/hierarchical_z` | `g_hierarchicalZMap`, R32F, full size |
| Rough depth | `ssao/ao#13` | `g_LowPrecisionDepthTexture`, R16F, half size |
| Ambient shading | `ssao/ao#1–4` | Half size, then `taa`, upsample and blur |
| Contact shadows | `std_effects/ss_shadows` | Same target as ambient shading |
| Shadow mask | `shadow/dynamic_shadows#1–16` (tanks and objects), `#17–18` (trees), `volumetric_shadows`, `asm` | Red: near shadows. Green and blue: distant ones. **1 is full shadow, 0 is sun.** |
| Reflections | `std_effects/ssr` | Half size |
| Lighting | `std_effects/resolve_lighting` | HDR picture, `R11G11B10` |
| Water, particles | `water/*`, `wg_particles/*`, `gpu_particles/*` | Onto the HDR picture |
| Bloom, rays, flares | `hdr/pbs_bloom`, `god_rays`, `lens_flare` | Small targets |
| Finished picture | `hdr/combined_hdr_resolve`, `wg_color_grading` | The screen |
| Interface | `unnamed ...`, `gameface/*` | The screen |

**G-buffer:** target 0 is metal, gloss and flags, 1 is normals, 2 is colour, 3 is movement.

Distant shadows (`asm`) sit in a 6144×4096 atlas that the game fills over many frames. One frame shows only the part it renewed.

Earlier findings are in [Frame captures](../shadows/docs/TRACE_CAPTURES.md) and [Graphics findings](../shadows/docs/HANDOFF_capture_analysis.md). Read them before you study shadows or ambient shading.

## Traps

- **Shared shaders.** Many effects hold the same code. `shared by 23 effects` means the name is only one candidate. The vertex shader, textures and constants tell you what's being drawn.
- **A bound texture isn't always used.** The game leaves old ones in place. The tool marks those `never reads`. Asking for a texture's size (`resinfo`) counts as a read, so look at the code. The vertex shader is the exception: check its code yourself.
- **`unnamed`** shaders aren't in the game files. Nearly all draw the interface.
- **`changed by mod` is checked against the mod files installed today**, at the first command on a frame. If the mod was rebuilt since the frame was saved, its old shaders show as `unnamed`. Delete `index.json` in `<frame>_files\` to look them up again.
- **Effects with memory.** Ambient shading, reflections and distant shadows blend in earlier frames. `try` replays one frame, so their old result stays and the change looks weaker than in the game.
- **Depth is reversed in the main view** (near is large) and normal in the shadow atlas. `g_hierarchicalZMap` runs the other way: far is 1.
- **Pictures are stretched** so you can see something. `black_to_white` gives the range. Use the same `--range` when you compare two by eye.
- **GPU times** come from the replay, one draw at a time. Use them to find expensive steps, not to promise frame rates.
- **One sampler serves many materials.** D3D11 gives identical settings one object, so the tank 8x sampler is also every building's. Run `samplers` before changing filtering where samplers are created.
- **Frames are about 1 GB each.** Don't copy or delete them without asking.
