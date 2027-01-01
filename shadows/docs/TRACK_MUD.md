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
- Clump shapes and the look of map-wide materials (mud, dry, snow, sand) are chosen per map. The ground under a track only changes the amount, the mix and the wetness.
- Clumps cast no shadows of their own. Wet tracks are left to wet hulls ([WATER.md](WATER.md)).

## Ground, amount and water

The game's ground kind (`terrainMatKind`) decides everything. Its hardness (`terrainGroundType`) is not used. All changes depend on the metres rolled, never on time, and a replay seek restores the last 5 s checkpoint.

| Ground | Kinds | Steady amount | Picked up |
|---|---|---|---|
| Hard | 107 rock, 109 firm road, 111 stone | 0.10 | stones 75 %, soil 25 % |
| Hard, leaves nothing | 106, 108, 112, 117 (things, not ground) | 0.10 | mix stays |
| Medium | 101 grass, 102 moss | 0.48 | grass 65 %, soil 35 % |
| Medium | 104 forest ground, 105 ground | 0.48 | soil |
| Medium | 103 sand, 113 sand road | 0.48 | sand |
| Soft | 110 snow | 1.0 | snow |
| Soft, always damp | 114 dirt, 115 oil, 116 black sand | 1.0 | soil, 116 sand |

- **Mix** (`Side.mix`): shares of soil, grass, sand, stones and snow. It moves toward the new ground by 63 % every 15 m (about 90 % after 35 m), also on hard ground where hardly anything sticks. On snow maps `_SNOW_MAP` mixes snow into every ground.
- **Amount:** moves toward the steady amount by 63 % every 12 m on soft ground, 30 m on medium, and 20 m where it sheds. Damp ground wets the mud within about 10 m.
- **Water:** wetness rises within the first metre (`_SOAK_METRES`), while washing starts only after 4 m of wading and then takes 63 % every 6 m (about 10 % is left after 18 m of water). Wheels in shallow water keep the mud above the water line. Out of the water the wetness drops by 63 % every 60 m, and about 20 m of land restores the full 4 m before washing. Shallow water makes any ground but stone soft. The game reports `isInWater` with depths that are far off for distant tanks, so `_water_share` ignores depths outside -1 to 20 m.
- **Drawing:** the shader cuts one noise field into patches by the shares (`pick`), each with its own `kLooks` entry and tile. Patches end along the soil's own height. The map's dirt tint applies only to the map's own material.
- **Per side:** each side of a tank has its own mix, amount and wetness, used by its links and its wheels. Left on grass and right on stones shows exactly that.
- **Edge to the metal:** each vertex stores its height over the metal (-32 to 95 mm) and its distance to the nearest metal of its own link or wheel face that the mud leaves bare, at three amounts (`Vertex.clear`, up to 3 cm). Mud gets thinner toward that metal, its sides lean back to it, and over the last 2 cm of height the colour fades into the tank's own through alpha blending on the albedo target only. The dark occlusion goes away with it. Gloss and metalness cannot be blended this way and end where the clump is cut off. Everything else keeps the game's blend state, which is put back after each draw.
- **Borders between chunks:** chunks appear at different amounts. `SpreadBirth` brings the later one forward beside the earlier one, and `Simplify` counts a difference in it as distance, so the border is a slope and not a few large cut triangles.
- Shared memory layout: `Vehicle` in `track_mud.h`, mirrored by `_VEHICLE` and `_MIX` in the mod. Change both and `SHM_VERSION`/`kShmVersion` together. The tile file has its own version.
- Kinds 110, 114, 115 and 116 were not seen in nine replays on nine maps, so they are tested but not seen in a game.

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
