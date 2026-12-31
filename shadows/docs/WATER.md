# Water, reflections and wet hulls

Measured offline on F10 captures (RX 9070 XT, 1440p): 34 from one canada_a replay, two of them runs of 8 consecutive frames (burst A 8283-8290, shore and sun glitter; burst B 17098-17105, tank in a lake), plus three older captures from other battles. Not seen in the game yet.

## Why water shimmered

Terms swapped out one at a time, each frame of a burst through a simulated TAA, against a supersampled reference:

- Main cause: the distorted reflection lookup. Neighbouring pixels land many texels apart on the half-size reflection, but the mip came from roughness alone. `water_surface.hlsl` now adds the slope spread (`Nx`, `Ny`, projected by `bend`).
- Then the sun glint and a little Fresnel: waves aliased before their own texels did. `settle()` fades a layer from two mips early, over almost seven mips.
- Foam: almost nothing in these frames.

Shipped to new, water pixels only. Flicker: frame-to-frame change after TAA over 8 jitters. Errors: against 64 samples per pixel of the shipped shader, for one frame and for the mean of the 8 jitters. Detail: local contrast against that reference.

| Frame (water variant) | Flicker | One-frame error | 8-jitter error | Detail |
|---|---|---|---|---|
| 8285 (DASX) | -19% | .0162 to .0152 | .0027 to .0089 | +4% to -9% |
| 17100 (DASX) | -22% | .0095 to .0087 | .0019 to .0054 | +6% to -10% |
| 2521 (DASX) | -15% | .0132 to .0122 | .0025 to .0067 | +6% to -7% |
| 16492 (AX, one wave layer) | -15% | .0065 to .0073 | .0012 to .0044 | +4% to -6% |
| 4376 (DASCX) | -4% | .0052 to .0063 | .0008 to .0042 | +4% to -8% |
| 10943, not used for tuning | -16% | .0118 to .0113 | .0022 to .0060 | +5% to -6% |
| 21947, not used for tuning | -11% | .0067 to .0069 | .0013 to .0035 | +5% to -3% |
| 47564, not used for tuning | -16% | .0069 to .0068 | .0014 to .0036 | +6% to -7% |
| 51611, not used for tuning, calm | 0% | .0012 to .0013 | .0003 to .0004 | +2% to +3% |

- Trade-off: less shimmer for a small loss of accuracy once TAA has settled. Distant small waves are flatter than the reference.
- Two constants set it: `.15` in `settle()` (higher calms and flattens distant waves) and the `-4.4` mip offset (higher is softer). Tuned on burst A and B alone, `.2` and `-3.4` cut flicker by 27% and 32% but raised the one-frame error on every frame above, by 16% to 41%. Check any new value on captures from several battles.
- Only these variants and their `F` twins were drawn; all 96 compile. Only mips 0 to 3 of the reflection are filled.
- R11G11B10F writes cut the low bits, so each reflection mip lost another 1.5% light (blue 3%): 4.5% (blue 9%) at mip 3. The filter rounds, also before the texture write.
- `ssr_v34_resolve.hlsl`, water only: history alpha was never compared, so a moving tank left holes ahead of its reflection and a ghost behind. History is dropped when it lies more than 0.35 outside the range of the five current hits. In burst B, history lag fell 11% (18% around the tank) and frame-to-frame change rose 8%, because about 0.5% of water pixels also drop good history. Solid surfaces keep the old rule; what leaves the screen cannot be reflected.
- Cost, 40 interleaved runs: water, resolve and filter together -0.6% (8285) and -0.5% (17100), water alone -0.6% (16492). All within noise: no slower.
- Rejected: more normal-map mip bias, no fine ripples, extra taps, quad averaging, glint compression, flatter Fresnel.

## Wet hulls

- The client keeps one wet level per tank (function RVA `0x2265240`) and `PBS_tank*` draws it. It reads `maps/dirt_presets/*.xml`: `matkinds` 0 = driving through water, 1 = standing in water, **2 = standing on land**, then ground kinds. Raising 2 wets every parked tank.
- Stock: a ford gives about .20 (submerged share of the height), gone in 40 s, visible for about 22 s; standing in water, a tank dries.
- `shadows/wet_tanks.py` sets `waterStrength` of 0 and 1 to at least .15 and `dryingSpeed` to at least 100, for everyone with `water_effects` on. By the client's formula the hull bottom looks wet for 55 s after a .20 ford, a quarter of the height for 40 s (46 s and 31 s when the ground kind changes every 5 s).
- It was .35 and 150 until the first battles: every contact with water jumped to .35 at once, and the level had only fallen from .49 to .48 about 10 s after leaving the lake.
- Data only, no GPU cost. The hull shader already dries exposed plates first and crevices last.
- Rain wetness and puddles are tuned per map in `environment.xml` and stay stock.

## Realistic wet tanks

`wet_tank_shading`, off by default. `shadows/wet_shading.py` patches the pixel shaders with a wet block in 15 `PBS_tank*.10` effects and `PBS_wheel_skinned.10` (`.11` has none) and inserts `wet_shading.hlsl` after the engine has blended the stickers in.

- Wet line, in all 978 wet shaders: paint is wet below `max(submerged share now, wet level) * (1.2 + .25 * dirt texture)` of the tank's height and fades over 22% of the height. The game's own five instructions wet the whole tank from half the level, so they are replaced by four. A tank that only touches water stays dry above the running gear, and the line falls as it dries.
- Three stock constants (darkening, gloss, how easily open plates get wet). Free. The game still dries exposed plates first and crevices last.
- Water is computed, no texture: per 7.5 cm column, drops run down at 25-70 cm/s (`g_time`), each on its own path with a short fading tail. Metre-long streaks at 5-22 cm/s looked painted on in game. Still drops: 1.4 cm grid. They need paint well below the wet line, so they thin out and stop before the paint is dry.
- The first version read them from the blue channel of `g_globalDirtNormalSml`. That channel is empty in the game's texture; only the prototype's edited copy had a pattern, so no water ever showed in game.
- They appear only on shaders with both `tintMap` and `excludeMaskAndAOMap`, because only those have occlusion (green) to place the sources with. Everything else gets paint and stickers.
- Stickers: the engine blends them over the wet paint with a dry finish of their own, which made them look like they float. They now follow the paint below, wet or dry. The geometry was never the cause: within 0.4 cm of the hull in 7 captures. The registers come from the blending itself: 70 `_fade` and `_ao` shaders move the paint after the wet block.
- Wheels (8 shaders) and 12 shaders of `_skinned_ao` and `_uvtransform_skinned_ao` have a shorter wet block: wet line and constants only. `PBS_tank_gdr` (12 shaders, two waterlines) and the seven `*preview*` effects stay stock; where the game uses the previews is unknown.
- Shader Model 4.0 programs become 5.0, which the inserted code needs, so graphics cards without DirectX 11.0 features cannot run them.
- Judged on two lake captures, which use five of the shaders; the others are only checked by validation. `tests/test_wet_shading.py` checks the registers in a sample of every effect and, in every shader, that nothing reads what the wet line overwrites. The HLSL itself is only judged by eye.
- Cost, all tank draws, one tank, 1440p, RX 9070 XT, 23 to 27 interleaved runs each. Hull deep in water (stock .322 ms): +.025 ms [.022, .027], the first version +.038. Drying at level .35: +.005 to +.012 ms in two sessions, the first version +.021. Dry +.003 ms, same as the first version.
- Known leftovers: some drops start where there is no edge, still drops are hard to see at a distance, mud on stickers is unchecked. Drying was rendered by setting the level by hand in the captures. Rain, moving tanks and the `_fade` and `_ao` shaders were not captured. Water follows one of 8 directions, picked from the screen, so it could switch while a tank tilts. Steep painted plates stop at .70 gloss (more sparkles), wheels and tracks can reach .84.
- A first build takes about 25 s, then the package cache serves it.
