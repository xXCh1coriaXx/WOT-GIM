# Water, reflections and wet hulls

Measured on 34 consecutive F10 captures (canada_a replay, 1440p, RX 9070 XT): burst A 8283-8290 (shore, sun glitter), burst B 17098-17105 (tank in a lake). Offline only.

## Why water shimmered

Terms swapped out one at a time, each frame of a burst through a simulated TAA, against a supersampled reference:

- Main cause: the distorted reflection lookup. Neighbouring pixels land many texels apart on the half-size reflection, but the mip came from roughness alone. `water_surface.hlsl` now adds the slope spread (`Nx`, `Ny`, projected by `bend`).
- Then the sun glint and a little Fresnel: waves aliased before their own texels did. `settle()` fades a layer from two mips early, over five mips.
- Foam: almost nothing in these frames.

| After TAA, shipped to new | Burst A (8285) | Burst B (17100) |
|---|---|---|
| Flicker | .00391 to .00286 (-27%) | .00202 to .00138 (-32%) |
| Aliasing error | .0228 to .0154 | .0135 to .0085 |
| Detail (reference .0176, .0118) | .0184 to .0141 | .0125 to .0092 |

Trade-off: slightly softer than the reference. The `-3.4` mip offset sets it (higher is sharper and noisier). Only mips 0 to 3 of the reflection are filled.

- Mips lost 1.5% light (blue 3%) because R11G11B10F writes cut the low bits. The filter rounds, also before the texture write.
- `ssr_v34_resolve.hlsl`, water only: history alpha was never compared, so a moving tank left holes ahead of its reflection and a ghost behind. History is dropped when it lies more than 0.35 outside all five current hits. Solid surfaces keep the old rule; what leaves the screen cannot be reflected.
- Cost, 60 interleaved runs, normalised by unchanged passes: water, resolve and filter together -0.74% on both frames.
- Rejected: more normal-map mip bias, no fine ripples, extra taps, quad averaging, glint compression, flatter Fresnel.

## Wet hulls

- The client keeps one wet level per tank (function RVA `0x2265240`) and `PBS_tank*` draws it. It reads `maps/dirt_presets/*.xml`: `matkinds` 0 = driving through water, 1 = standing in water, **2 = standing on land**, then ground kinds. Raising 2 wets every parked tank.
- Stock: a ford gives about .20 (submerged share of the height), gone in 40 s, visible for about 22 s; standing in water, a tank dries.
- `shadows/wet_tanks.py` raises `waterStrength` of 0 and 1 to .35 and `dryingSpeed` to 150. By the client's formula the hull bottom looks wet for 111 s, half height for 70 s (99 s and 51 s when the ground kind changes every 5 s).
- Data only, no GPU cost. The hull shader already dries exposed plates first and crevices last.
- Rejected: running drips (an extra stretched texture read per tank pixel in about 20 shader families). Rain wetness and puddles are tuned per map in `environment.xml` and stay stock.
