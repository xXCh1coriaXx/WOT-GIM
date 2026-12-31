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
- Amounts come through `Local\WotGimTrackMud_<pid>`. No data, or data marked inactive (outside a battle), means stock. Old data stays in use: a paused replay stops the mod, not the picture. Positions are brought forward by at most 0.2 s, and a tank anywhere along that way is matched.
- The game slides all links by less than one place and then jumps them back, so an instance index is a place on the path, not a link. `State::Shift` counts the jumps from link 0 and the distance driven, and moves the deposits along with their links.
- Level of detail uses the camera from the game's own view constants, as the mod's stands still in a pause.
- The game's painted dirt (`g_dirtWetParams.xy`) is scaled by the same amount. Wheel constants stay mapped until the bones give the wheel's position.
- Gun barrels and mantlets use the wheels' vertex shader too. A part without round wheels gets no clumps and keeps its stock dirt.
- **Skirts and fenders, on every tank without a list:** each vertex carries how far it stands out past the bare track to the side and above (`Vertex.beside`, `above`, in mm). The vertex shader moves only its depth back to just behind that plane, so whatever covers the track covers the mud too, while an open track shows it in full. The shift stops at 25 cm for very shallow views. Side clumps stay under about 3 cm on links and wheels, and wheel rims are worn clean.
- Of 996 tracked tanks, 362 have something beside at least half of the upper track, with a median gap of 41 mm. On about 15 the skirt touches the track (gap under 3 mm); a sliver of mud can still show there.
- **Velocity is always written.** The game's own shaders write 0 when `g_writeGBufferVelocityBranch` is off, as in battle, but its temporal filter still reads the target. Mud with 0 smeared along a running track and looked like fur. The previous place of a link comes from how far its side of the tank moved. On a locked, sliding or spinning track that is wrong, so mud there can blur a little.
- Clumps cast no shadows of their own. Wet tracks are left to wet hulls ([WATER.md](WATER.md)).

## Which link is broken

While it is on, the proxy writes `Track mud status: <code>` to `win64/eu_shadow_proxy.log`, also at `LogLevel=0`. The app shows the last one in the option's status tooltip ("Last game: ..."), unless the DLL or the ground textures were written after the log. The mod writes `[WOT-GIM] Track mud: on` at start and one line per battle to `game.log`.

| Code | Meaning |
|---|---|
| `started`, `inactive` | Proxy loaded; `inactive` = safe mode or unsupported game version |
| `no-mod`, `wrong-data`, `stale` | Shared memory missing, of another layout, or older than 2 s without anything drawn |
| `waiting` | Mod runs, no battle yet |
| `no-shader`, `no-draw` | No track or wheel shader recognised, or none drawn |
| `no-tank`, `wrong-pass` | Drawn parts match no tank of the mod, or not in the G-buffer pass |
| `building`, `no-mesh` | Clump mesh in work, or not made |
| `clean`, `drawing` | Works: nothing to draw yet, or clumps drawn |
| `no-textures`, `failed` | `eu_shadow_track_mud.bin` missing or bad, or D3D refused a resource |

A code is logged when it gets further down the chain than the last one, checked once a second. Codes below `drawing` must last 5 s first. A new battle starts the chain again.

## Open

CPU cost in the game and seeking in replays.
