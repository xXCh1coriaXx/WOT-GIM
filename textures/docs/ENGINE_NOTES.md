# Engine notes: how WoT loads and streams tank textures

Reverse-engineered on `win64\WorldOfTanks.exe` (BigWorld, EU 2.4.2.x). The addresses are from that binary; re-check them after a client update. Each rule below is enforced in code (`build_mod.py`, `wot_common.py`, `verify_mod.py`).

## 1. Precache caps tanks at 2K → set `StreamedTexturePrecache/Mode = OFF`

**Symptom:** a 4K or 8K `_hd.dds` loads (`CreateTexture2D` at full size), but VRAM holds a 2048² copy (MIP2).

**Chain** (absolute VAs, or RVAs written `0x02…`):
1. `0x142a63d60`, the material texture loader: if precache is on (`[0x144b83080]`) → `TextureManager::get(path,"Precached Texture")` `0x142a20260` → precache resolver `0x02a3b450`.
2. `ManagedTexture::loadFromMemory` `0x142a985b0` parses the embedded 16×16 thumbnail with mipShift 7. At `0x142a988fb`, `16<<7 = 2048` is written to `[texObj+0xe8/0xec]`.
3. `ManagedTexture::initLoad` `0x142a9a3a0`: since `[texObj+0xe8] != 0`, it jumps to `0x142a9a46c` and skips the Split-HD header reader `0x02a99ef0`.
4. `TextureStreamable` ctor `0x014bf310` copies 2048 into `[node+0x58/0x5c]`, which locks baseDims.
5. The promotion worker `0x014c06b0` computes `srcStartMip = bsr(8192)-bsr(2048) = 2`, and `CopySubresourceRegion` drops MIP0 and MIP1.

**Fix:** in `res/engine_config.xml`, set `renderer/StreamedTexturePrecache/Mode = "OFF"`. The parser at `0x14037b7e8` matches `strcmp(str,"OFF")` with length 3, sets `[TextureManager+0x1B0]=0`, and logs `Streamed Textures Precache enable = 0`. The resolver then returns NULL (`0x02a3b477`), `0x02a99ef0` reads the real `_hd.dds` size, and the worker promotes MIP0.
Streaming, eviction and distance LOD stay active. This only bypasses the thumbnail size.

## 2. Rules and traps

- **Split-HD needs exactly 2×** (`0x02a99fa5..fb7`). `<name>_hd.dds` holds MIP0 only (`dwMipMapCount=1`, W×H). `<name>.dds` holds W/2×H/2 with the full chain down to 1×1. Any other ratio makes the engine silently ignore `_hd.dds`. `verify_mod.py` checks `HD == 2*SD`.
- **`<streamable>` in `texture_detail_levels.xml` is dead.** It's written to `[rsi+0xa7]` in `DetailLevel::init` `0x02AD4A10` and never read. Streamability comes only from the `streaming_config.xml` pool suffix match (`0x014b60e0`), and tank textures fall in the `<tanks>` pool.
- **`nolimits` works backwards** (`0x014bd9a6`, `0x014be7aa`). `threshold = nolimits / round(1/tier_factor)`. VRAM above the threshold means **unlimited**; at or below means throttled. A 16 GB card reports 16304 MB, so `nolimits=16384` throttles it.
  - Enthusiast: `nolimits 8192`, `loadrate 120`, `textures/tanks 4096`, `content 2048`, `geometry/tanks 512`.
  - Midrange: `nolimits 4100`, `loadrate 60`, `tanks 2000`, `content 1024`, `geometry 256`.
  - Both use `flatteningFactor 4` and no `minScale`, so distant tanks fall to MIP1–3 and only nearby tanks stream MIP0.
  - Set `engine_config renderer/streaming/{MAX,HIGH,MEDIUM,LOW,MIN} = 1` so lower presets don't divide the budget.
- **PackedSection binary XML.** Magic `b'EN\xa1b'`, version 0. Sorted, null-terminated string table with an extra `\0`. Types: 0 section, 1 string, 2 int (0, 1, 2 or 4 bytes LE), 3 float32, 4 bool, 5 blob. Write `"OFF"` as a STRING; vanilla stores `AUTO` as a 3-byte base64 BLOB. Codec: `wot_common.encode_packed_xml` / `decode_packed_xml`.
- **`.wotmod` must be `ZIP_STORED` and `< 2 GiB` (no ZIP64)**, because the VFS memory-maps entries and does not support ZIP64 central directory/offset extensions (entries past 2 GiB wrap to offset `0` and crash `AtlasTexture`). Writer: `wot_common.write_wotmod_stored`; deployed map packages stay under `1.8 GB` (`allowZip64=False`) and automatically shard into `wotgim_maps.wotmod`, `wotgim_maps-part2.wotmod`, etc.
- **`texture_detail_levels.xml`:**
  - Vanilla `misc.pkg` has no `vehicles/italy` directory node, so rules under it are dropped unless the node is created.
  - Rules on a vehicle dir also apply to its `_skin/` and `_skins/` 3D styles.
  - Keep `allowSplit=False` exclusions for `_HangarShadowMap.dds`, `_ID.dds` and `_T2DA.dds`.
- **Load order:** `zzz_wotgim_core.wotmod` (and standalone `zzz_wotgim_streaming.wotmod`) must sort after `zz_eu_visual_optimizations.wotmod`. It merges the `texture_detail_levels.xml` already present (from installed mods or `misc.pkg`) instead of replacing it.
- **Terrain atlas layers must keep their size.** A resized layer renders blue ground.

## 3. Verifying MIP0 in game

- At normal battle distance (~15 m, 400 px on screen), the GPU correctly samples MIP2–3 of a 4096 texture. That isn't a failure. To see MIP0, get within ~1 m or use sniper zoom.
- Build with `--mark` to stamp badges into the mips: MIP0 green `rgb(0,230,118)`, MIP1 yellow `(255,214,0)`, MIP2 red `(255,59,48)`, MIP3 purple `(213,0,249)`. `verify_mod.py --check-marks` checks for at least 50 px of MIP0 and MIP1 badges.
- `game.log` should contain `Streamed Textures Precache enable = 0`.
- To see what's bound, check the SRVs on `PBS_tank` slots `t8` (`_AM`) and `t9` (`_ANM`) during `DrawIndexed`: expect `MostDetailedMip=0` at full size.

## 4. Why only `_AM` and `_ANM`

`PBS_tank.fx` binds `t8` `_AM` (albedo + spec), `t9` `_ANM` (normal), `t10` `_GMM` (gloss/metal/camo mask) and `t11` `_AO`. Each map streams independently. Nearly all visible detail is in `_AM` and `_ANM`; `_GMM` and `_AO` are low-frequency, so upscaling them costs VRAM for no visible gain.

Target size: `wot_discovery.compute_smart_4k_target`. Up to 512 px → ×4 (max 2048). 1024² turrets → 4096². Everything else → ×2 (max 4096).

## 5. `_ANM` channel layout

- DXT5nm stores X in alpha and Y in green. The RG0 models expect `[X, Y, 0]`. `build_mod` packs it that way, upscales, unpacks and renormalises (`_normalize_dxt5nm`, unit-circle clamp, B=0).
- Some `_ANM` maps (for example E 50 M hulls) keep an alpha-test cut-out mask in **red**. A constant red channel is copied; a varying one is upscaled separately with `4xLSDIRCompactC3`. Red is never zeroed.
- `_AM` alpha with `min < 250` is upscaled separately with `4xLSDIRCompactC3`.
