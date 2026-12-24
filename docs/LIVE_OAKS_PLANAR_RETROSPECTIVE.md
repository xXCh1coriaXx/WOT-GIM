# Live Oaks planar reflection trial

> **Kept as history.** The app now uses SSR v3.5. The versions named below (v3.1, v3.2) are the plans of that day.

**Decision on December 21, 2026.** Drop the per-frame planar water mirror from the planned game feature. Keep the replay trial, captures and source as a visual reference for SSR v3.2. The author's own client runs SSR v3.1 with the existing environment reflection path. In the app v3.1 is an option that is off by default. The planar prototype required the dedicated Live Oaks replay launcher and a local scene package.

## What worked

The D3D11 trial rendered static scenery from a mirrored camera and added it to water in the game's reflection merge. It filled some missing water reflections in three actual replay captures without changing non-water pixels or fully opaque direct SSR. That lets visible moving tanks keep their screen-space reflections. GPU receiver bounds cut the mirror cost by 15–46% on five fixture cameras. Packing the static geometry cut vertex and index bytes by about 80%, with identical merge output in all 26 fixtures, but shaved only 0.3–0.6% off mirror GPU time.

## Why we dropped it

The user found the planar replay too slow. In the latest packed replay, the mirror logged 120-frame GPU means around 0.25–0.45 ms shortly after activation. In a later sequence, the logged means climbed from 1.22 to 3.63 ms. Those intervals cover the mirror work only. Earlier isolated tests still took 1.08–3.43 ms with most mirror material shading removed. An earlier shader-replacement control measured 0.173 ms for selected stock reflection and water passes in a single capture. These scopes differ. The trial never demonstrated a 5% reduction in total water reflection GPU cost versus matched stock.

The cost of rendering reflected geometry remained the bottleneck after exact culling and packing. The replay trial also used baked scenery and lighting. Live destruction, moving vegetation and general map support remain unverified.

## SSR v3.2 scope

Keep SSR primary for valid reflections and moving tanks. Research baked, parallax-corrected local scenery cubemaps for missing water reflections, with sky cubemaps covering the remaining directions. Prioritize image quality and use the retired planar trial as a comparison for off-screen bridge and shoreline coverage, thin foliage and camera motion. The prior 1.72 GiB station-atlas experiment lost coverage and often selected the wrong depth, so additional memory alone did not establish equivalent quality.

The local technical report, GPU data, captures and replay launcher are in `scratch/ssr31/live-planar/`. Development tasks SSR-005 and SSR-006 record the deployment history and the successor research respectively.
