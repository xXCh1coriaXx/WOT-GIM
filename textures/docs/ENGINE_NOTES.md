# How the game loads tank textures

What we learned by taking `WorldOfTanks.exe` (EU 2.4.2.x) apart. Short version first, details below. Addresses change with every game update, so check them again after one.

## The short version

- **Turn texture precache off** (`StreamedTexturePrecache/Mode = OFF`). The app always does.
- **Big textures come as two files**, and the `_hd` one must be exactly twice the size of the other.
- **`.wotmod` files must be uncompressed and under 2 GiB.**
- **Only colour (`_AM`) and normal (`_ANM`) maps are worth upscaling.**
- **The biggest side of a tank texture is 8192.**
- **Small textures at a distance are normal.** Get within about 1 m, or use sniper zoom, to see the biggest one.

## Vehicle data cache

The EU client saves parsed vehicle definitions in `data.wgpdc` in the game folder. A valid cache can keep the client from rereading modded vehicle definitions. Any change to `scripts/item_defs` needs a cache refresh with the game closed. On the next start the client logs `Data has been created for <vehicles_cache>` and regenerates the file. Later starts use the new cache.

Other XML files, shaders, textures and Camera Studio are outside this cache. **Tools → Rebuild everything** forces a refresh if Safe Mode built the cache with mods disabled.

## 1. Texture precache

From the code, precache looks like it limits tank textures to 2048, which would waste a 4K or 8K texture.

> **But we saw it work anyway.** On 2026-12-09 a tank showed the green `8Kx4K MIP0` badge in battle with precache on (`Mode = AUTO`, `loadrate 60`). We don't know why the limit didn't apply. If a texture looks small, check its badge up close before blaming precache.

How the limit should happen:

1. The material loader (`0x142a63d60`) asks for a "Precached Texture" (`0x142a20260`, then `0x02a3b450`) if precache is on (`[0x144b83080]`).
2. `ManagedTexture::loadFromMemory` (`0x142a985b0`) reads a 16×16 thumbnail and works out `16 << 7 = 2048` (`0x142a988fb`). It stores that at `[texObj+0xe8/0xec]`.
3. `ManagedTexture::initLoad` (`0x142a9a3a0`) sees a size is already set, so it jumps to `0x142a9a46c` and never reads the real `_hd` size (`0x02a99ef0`).
4. The streaming node (`0x014bf310`) copies 2048 as the base size (`[node+0x58/0x5c]`).
5. The streaming worker (`0x014c06b0`) then skips the two biggest levels of an 8192 texture.

With `renderer/StreamedTexturePrecache/Mode = "OFF"` in `res/engine_config.xml`, the parser (`0x14037b7e8`) sets `[TextureManager+0x1B0] = 0`, step 1 returns nothing (`0x02a3b477`), and the real size is read. `game.log` then says `Streamed Textures Precache enable = 0`. Streaming and distance levels still work as usual.

## 2. Rules and traps

**Texture files**
- `<name>_hd.dds` holds only the biggest level. `<name>.dds` holds everything from half that size down. If the sizes aren't exactly 2:1, the game silently ignores the `_hd` file (`0x02a99fa5..fb7`). `verify_mod.py` checks this.
- `.wotmod` files must be `ZIP_STORED` and under 2 GiB, because the game maps them straight into memory. Past 2 GiB it reads the wrong place and crashes. Use `wot_common.write_wotmod_stored`.
- Terrain atlas layers must keep their size, or the ground turns blue.

**Streaming settings** (`streaming_config.xml`)
- `nolimits` works backwards (`0x014bd9a6`, `0x014be7aa`): more video memory than this number means no limit. This 16 GB card reports 16,191 MiB (`dedicatedVideo` in game.log), so `nolimits=16384` would slow it down. `loadrate` caps load requests per frame. See [STREAMING_FRAME_PACING.md](STREAMING_FRAME_PACING.md).
- Set every tier in `engine_config` `renderer/streaming` (MAX, HIGH, MEDIUM, LOW, MIN) to 1. Otherwise lower presets shrink the budget.
- Both profiles use `flatteningFactor 4` and no `minScale`, so only nearby tanks load their biggest level.

| | Enthusiast | Midrange |
|---|---:|---:|
| `nolimits` | 8192 | 4100 |
| `loadrate` | 120 | 60 |
| `textures/tanks` | 4096 | 2000 |
| `textures/content` | 4096 | 1024 |
| `geometry/tanks` | 512 | 256 |

**Texture rules** (`texture_detail_levels.xml`)
- `<streamable>` does nothing. The game reads it (`0x02AD4A10`) and never uses it. The pools in `streaming_config.xml` decide instead (`0x014b60e0`).
- The game's own file has no `vehicles/italy` folder entry. Create it, or rules for Italian tanks are lost.
- Rules on a vehicle also apply to its 3D styles (`_skin/`, `_skins/`).
- Keep `allowSplit=False` for `_HangarShadowMap.dds`, `_ID.dds` and `_T2DA.dds`.

**Load order**
- `zzz_wotgim_core.wotmod` must come after `zz_eu_visual_optimizations.wotmod` in the alphabet. It adds to the existing rules file and doesn't replace it.

**Packed XML**
- Starts with `EN\xa1b`, version 0, then a sorted list of strings, then the data. Types: 0 section, 1 string, 2 integer, 3 float, 4 true/false, 5 raw bytes.
- Write `"OFF"` as a string. The game stores `AUTO` as raw bytes.
- Use `encode_packed_xml` and `decode_packed_xml` from `wot_common`.

## 3. Checking which size is loaded

Turn on **MIP Badges** (or build with `--mark`). Only levels bigger than the game's own texture get a label. **No label means you're seeing the game's normal size or smaller**, which is right at a distance: from 15 m a tank is only about 400 pixels wide.

| Level | Colour |
|---|---|
| MIP0, the biggest | Green |
| MIP1 | Yellow |
| MIP2 | Red |
| MIP3 | Purple |

A 4× texture has labels on MIP0 and MIP1. A 2× texture has only MIP0.

To check files without the game, run `verify_mod.py --check-marks`. In a frame capture, look at slots `t8` (`_AM`) and `t9` (`_ANM`) while `PBS_tank` draws.

## 4. Which textures we upscale

`PBS_tank` uses four textures: `t8` `_AM` (colour), `t9` `_ANM` (normals), `t10` `_GMM` (gloss, metal and camouflage mask) and `t11` `_AO` (soft shading). Almost all visible detail is in the first two, so upscaling the others only costs memory.

Both sides are always scaled by the same amount, and the scale is halved until the longest side fits in 8192 (`compute_tank_target`):

| Original | 4× gives |
|---|---|
| 2048×1024 | 8192×4096 |
| 2048×2048 | 8192×8192 |
| 4096×4096 | 8192×8192 (2×) |

## 5. How normal maps are stored

- `_ANM` keeps X in alpha and Y in green. The AI models expect `[X, Y, 0]`, so `build_mod` converts, upscales, converts back and fixes the lengths (`_normalize_dxt5nm`).
- Some maps, like the E 50 M hull, hide a cut-out mask in **red**. It's upscaled separately and never set to zero.
- `_AM` transparency is also upscaled separately when it's actually used (`min < 250`).

## 6. Map textures (no longer in the mod)

Map upscaling was removed in December 2026. These notes are kept in case someone tries again.

- **Blue matters on map normals.** `PBS_tiled_atlas_global` multiplies colour by `2 × blue` of the object's `_NM`. Setting blue to 0, as we do for tanks, turned rocks black up close. Keep the original blue.
- **Rock detail comes from three atlases:** `_AM` (colour), `_GBMT` (gloss and fine normals) and `_MAO` (metal and shading, half the size). Upscaling only `_AM` gives rocks that are sharp in places and muddy in others. Scale all three together.
- **`.atlas_processed` files** start with four numbers (version, width, height, type). Each slot is then four numbers (x0, x1, y0, y1) and a path ending in a zero byte.
