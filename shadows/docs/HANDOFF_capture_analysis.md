# Graphics findings and open ideas

What we tried while improving shadows on EU 2.4.2.1 in December 2026, what worked, and what's left. Read this before starting new shadow work, so you don't repeat tests. The evidence and the capture tools are in [TRACE_CAPTURES.md](TRACE_CAPTURES.md).

## Solved

| Problem | Cause | Fix |
|---|---|---|
| Dark arcs on zoomed objects | Ambient shading read a low-precision depth texture | `ao_kernel.py` uses the precise one when zoomed in. Confirmed in game, before it was limited to zoomed views. |
| Jagged "teeth" on sunlit armour | Armour was shadowing itself | `shadow_kernel.py` adds a small offset that follows the surface slope |
| Missing shadow between fender and track | That offset was too big | The proxy draws rigid tank parts from their back faces (`FrontCullCasterVS`), so the offset could drop to about 0.5 cm. **Not yet confirmed in game.** |
| Blurry shadows of a tank on itself, and solid false shadows on the turret in close-ups | The 6×6 filter was as wide as a handrail. Near the border of the sharp shadow map it also read the wrong spot. | `shadow_kernel.py` uses 4×4 taps with sharpened edges, reads up to the border, and blends into the coarser map over 1 m instead of 4 m. See [finding 5](TRACE_CAPTURES.md#finding-5-blurry-shadows-of-a-tank-on-itself). **Not yet confirmed in game.** |
| Scenery shadows as sharp at the top of a tower as at its feet | The game's filter has one width for every height | `asm_soft.hlsl` widens it with the distance to what casts the shadow. See [finding 7](TRACE_CAPTURES.md#finding-7-scenery-shadows-are-equally-sharp-at-any-height). **Not yet confirmed in game.** |
| Two shadows of the same part on a tank, at some angles | Our own contact shadows treated every thin part as up to 1.5 m thick | Removed from the mod. The game's own contact shadows are back. See [finding 6](TRACE_CAPTURES.md#finding-6-two-shadows-of-the-same-part). |
| Rocks turning black up close | Map textures lost their blue channel | Fixed, and map textures were later removed from the mod |

## What didn't help

- A slope bias of 0.6 or 1.0. No visible change, so it went back to 0.20.
- More shadow filtering for the "teeth". The teeth came from the armour shadowing itself.
- Turning off contact shadows, using stock textures, or lowering the game's shadow quality. The "teeth" stayed, so none of these caused them.
- Copying the RU client. Its shadow filter is simpler than ours, and its static shadows work the same way as EU's.

## Ideas still open

Roughly in order of expected value:

1. **Depth halos.** Check light rays and bilateral blurs. AO stages 9–10 bind low-precision depth but lack a hierarchical-Z binding. Capture an active draw before attempting a replacement. The SSR and water draws checked in [finding 9](TRACE_CAPTURES.md#finding-9-reflections-and-ambient-shading-on-eu-2421) already use R32F depth.
2. **Static and distant shadows in sniper zoom.** Compare the sharpness of each shadow distance in captures 140040, 140042, 140128 and 140132.
3. **Ambient shading strength.** Now that its input is precise, check that corners aren't too dark, and whether it could be cheaper.
4. **Anti-aliasing and resolution.** The captures were 1280×1360, the user's window size. That limits edge quality more than anything else, so ask before calling it a bug.
5. **What each effect costs.** Captures include GPU time per pass (`pass_timings.csv`). Use it before making any claim about speed.

## Tessellation and parallax

**Ground tessellation.** What the captures show for the main terrain pass:

- The relief reaches 120 m (`g_vtDisplacementFadeParams.w`) and is only a few centimetres tall.
- The ground is divided up to 17 times per edge close up, fading out at 70 m (`g_tessFactorMax`, `g_tessDistanceRcp`). The shader allows 33.
- It's only divided where tanks left track marks. A "near camera" boost adds detail within 15 m, but again only on track marks.

Read these values from `cb_c17276e2038d5b74_s0_*`. Other passes use the same names with leftover values, such as 32 and 60 m.

**Detailed Ground Relief** (`terrain_kernel.py`) was a test option. It is left out of 1.0; the patch and its tests stay here, unused. It removes the track-mark condition and moves the boost from 15 m to 60 m. **Its look and FPS cost haven't been checked in game.** Watch for sinking tracks, flickering bumps and odd ground shadows, because the shadow pass still uses the coarse ground.

**Parallax.** Shell marks on tanks already use it, with up to 32 steps. Adding it to tanks or buildings would need height maps, which the game doesn't have. Not worth doing.

## How to work on this

- The user wants small, fast code and **no FPS loss**. Measure it, or say it isn't measured.
- The user tests in game and sends screenshots. Don't control the game yourself.
- Find the cause in a capture or in the shader code. Don't guess.
- Check which texture is really bound (the `srvs` column in `draws.csv`). Shader names can mislead.
- Try patches offline first. `shadows/build.py` checks them with Direct3D, without the game.
- A new shader patch has to be registered in `build.py` (`EFFECT_SPECS`, `SHADOW_RECIPE_SOURCES`) and in `_core_config_signature()` in `unified_core.py`. Use `ao_kernel.py` (small bytecode edit) as a model. For compiled HLSL, see the removed `git show cded181:shadows/ss_shadows_kernel.py`.
- Save comparison images in the `analysis` folder next to the captures.
