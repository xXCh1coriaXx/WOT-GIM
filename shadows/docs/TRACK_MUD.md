# 3D track mud, snow and sand (`track_mud`)

| Part | File |
|---|---|
| Amounts per vehicle (Py2.7, in game) | `unified/garage_sync/mod_wotgim_track_mud.py` |
| Drawing | `shadows/proxy/track_mud.cpp`, `shaders/main/track_mud.hlsl` |
| Clump mesh | `shadows/proxy/track_mud_mesh.cpp` |
| Ground textures, made at Apply from the player's game, never shipped | `shadows/track_mud_tiles.py` |
| Test | `test_proxy.exe --check-track-mud` (0 off, 1 on, 2 no textures), via `build_proxy.py` |

## Rules

- A clump mesh is drawn after each link draw (up to 270 instances, slot 9) and wheel draw, in the G-buffer pass only. That pass is known by render target **slot 2**; slot 3 (velocity) can be empty.
- Vertex shaders are recognised by their constant layout, not by hash. A game patch that changes the layout turns the effect off.
- Meshes are built once per tank type on a low-priority thread. The own tank gets 8 link variants and full detail, others 4 and less detail.
- Amounts come through `Local\WotGimTrackMud_<pid>`. Data older than 2 s, or none, means stock.
- The game's painted dirt (`g_dirtWetParams.xy`) is scaled by the same amount. Wheel constants stay mapped until the bones give the wheel's position.
- Gun barrels and mantlets use the wheels' vertex shader too. A part without round wheels gets no clumps and keeps its stock dirt.
- Clumps cast no shadows of their own. Wet tracks are left to wet hulls ([WATER.md](WATER.md)).

## Open

Live look, CPU cost in the game and seeking in replays.
