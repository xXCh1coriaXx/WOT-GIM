# World of Tanks: 3-Tank Optimized 4K Texture Mod Suite

**Target Client:** World of Tanks 2.4.2.0 (auto-detected from `version.xml`; override via `WOT_GAME_DIR` / `--game-dir`, Win64 HD Client / BigWorld Engine)  
**Supported Vehicles:**
- **Cruiser Mk. IV** (`GB59_Cruiser_Mk_IV`) — British Tier IV Light Cruiser Tank
- **Felice** (`It35_Felice`) — Italian Tier IX Medium Tank (Base + `_skins/It35_Felice_RL_3DSt` 3D Style)
- **E 50 Ausf. M** (`G73_E50_Ausf_M`) — German Tier X Medium Tank (Base + `_skin/G73_E50_Ausf_M_3DSt_ChP21`, `_skin/G73_E50_Ausf_M_BPXVI_3Dst`, and `_skin/Halloween_3Dst` 3D Styles)

**Target Resolution:** Optimized 4K tier (4096 hulls, 4096 square turrets, 4096x2048 / 2048x4096 rectangular turrets, 2048 guns)

---

## Overview

This project provides a reverse-engineered texture modification and runtime streaming configuration suite for World of Tanks. It solves the engine limitation where high-resolution modded textures are loaded via Direct3D 11 `CreateTexture2D`, but silently down-copied in VRAM to 2K (`2048x2048` Mip 2) by the engine's streaming promotion worker.

### The Selective 4K Optimization Architecture
Rather than indiscriminately upscaling all 22+ texture maps per vehicle to 8K, this mod suite selectively targets the high-impact visual maps: **Albedo (`_AM`)** and **Tangent Normal (`_ANM`)** on **Hull, Turret, and Gun** assemblies.

- **Independent Texture Streaming Nodes in `PBS_tank.fx`:**  
  The BigWorld tank physically based shader (`PBS_tank.fx`) samples texture channels independently:
  - `t8`: Albedo / Diffuse + Specular (`_AM`)
  - `t9`: Tangent Space Normal Vector (`_ANM`)
  - `t10`: Gloss / Metalness / Camouflage Mask (`_GMM`)
  - `t11`: Ambient Occlusion (`_AO`)  
  Each map is registered as an independent `BW::TextureStreamable` node with its own dimensions, mip chain, and streaming promotion worker. The GPU rasterizer calculates anisotropic LOD independently per slot.
- **Why It Cuts Footprint by ~65–85%:**  
  Albedo and Normal maps account for >90% of perceived visual sharpness, surface relief, rivets, plate seams, and scratch details. Secondary maps (`_AO`, `_GMM`, chassis assemblies, and track links) are low-frequency shading or repetitive tiling maps where 1K/2K is already visually saturated. Selective `_AM` + `_ANM` upscaling reduces per-tank VRAM consumption and build times by ~65–85% compared to full-set 8K, eliminating micro-stutters and memory thrashing while maintaining pristine visual clarity.

---

## Package Architecture

The mod suite is deployed as 5 complementary `.wotmod` packages in `<WoT_Dir>/mods/2.4.2.0/` (auto-detected via `version.xml`, synced to `c:\Games\World_of_Tanks_EU_(2)\mods\2.4.2.0\`):

1. **`cruiser_iv_4k.wotmod`** (6 pairs / 12 DDS entries):
   - Hull, Turret, and Gun `_AM` (DXT1) & `_ANM` (DXT5nm) maps.
   - Built via NCNN AI upscaling (`ultrasharp-4x` / `4x-Normal-RG0-DXT5nm`).
2. **`felice_4k.wotmod`** (14 pairs / 28 DDS entries):
   - Base tank maps (Hull, Turret, Gun) + `_skins/It35_Felice_RL_3DSt` 3D Style (Hull, Equipment, Turret, Gun — including `particles_hd.pkg` assets).
3. **`e50m_4k.wotmod`** (36 pairs / 72 DDS entries):
   - Base tank maps + 3 full 3D styles: `ChP21` (Hull 1, Hull 2, Turret, Gun), `BPXVI_3Dst` (*Altbewährt* — Hull, Equipment, Chassis, Foliage `leafs`, Net, Turret, Gun across `vehicles_level_10_hd*` and `particles_hd.pkg`), and `Halloween_3Dst` (Hull 1, Hull 2, Turret, Gun).
   - Includes 4x AI upscaling on vanilla 1024x1024 turrets and 256x256/512x512 3D style foliage/net maps.
4. **`camos_4k.wotmod`** (12 unsplit full-mip DDS entries):
   - Seamless wrap-padded (`mode="wrap"`, 16px pad) 4K/2K camouflages for **Ranger** (`generic_custom_look_3_01..03`), **Tankfest 2018** (`Bovington_camo`, `bovington`), **Altbewährt** camo (`bp2025_3dstyles`), **Wu Xing Element: Metal** (`lunar_NY`), and **Map Pattern** (`mapbox_summer`, `mapbox_winter`, `mapbox_desert`, `mapbox_2022`, `mapbox_2023`).
   - Uses `4xLSDIRCompactC3` independently per active channel on `CAMO_MASK` textures and `ultrasharp-4x` on full-color `CAMO_RGB` textures (`allowSplit=False`, `lodMode=0`, full mip chain `DXT5`).
5. **`zzz_tank_4k_streaming.wotmod`**:
   - Consolidated runtime streaming configuration for all 3 tanks (56 tank texture pairs / 112 split DDS files + 12 camo DDS files = 124 DDS entries across the suite). Named with `zzz_` prefix so it loads alphabetically after `zz_eu_visual_optimizations.wotmod`.
   - Always packages **3 XMLs** (`res/engine_config.xml`, `res/streaming_config.xml`, `res/system/data/texture_detail_levels.xml`) plus `meta.xml`.
   - **`res/engine_config.xml`**: Sets `<renderer><StreamedTexturePrecache><Mode>OFF</Mode></StreamedTexturePrecache></renderer>`, bypassing the embedded 16x16 thumbnail stub that locks VRAM resolution to 2048x2048, plus streaming multipliers (`MAX` through `MIN`) to `1` and `renderer/maxDetailDistance = 150`.
   - **`res/streaming_config.xml`** (`--profile {enthusiast,midrange}`):
     - `enthusiast` *(default)*: `<nolimits>8192</nolimits>`, `<loadrate>120</loadrate>`, `<textures><tanks>4096</tanks><content>2048</content></textures>`, `<geometry><tanks>512</tanks></geometry>`.
     - `midrange`: `<nolimits>4100</nolimits>`, `<loadrate>60</loadrate>`, `<textures><tanks>2000</tanks><content>1024</content></textures>`, `<geometry><tanks>256</tanks></geometry>`.
     - Keeps `<flatteningFactor>4</flatteningFactor>` and `<minScale>` explicitly absent so BigWorld enforces natural camera-distance LOD falloff.
   - **`res/system/data/texture_detail_levels.xml`**: Automatically merges `res/system/data/texture_detail_levels.xml` from any installed `.wotmod` (e.g. `zz_eu_visual_optimizations.wotmod`) or falls back to `misc.pkg`, then injects streaming directory rules for `british/GB59_Cruiser_Mk_IV`, `italy/It35_Felice` (creating missing `italy` nation directory under `vehicles`), and `german/G73_E50_Ausf_M` with `lodMode = 0`, `allowSplit = True`, and exclusions for `_HangarShadowMap.dds`, `_ID.dds`, and `_T2DA.dds`.

> [!NOTE]
> All `.wotmod` packages are stored uncompressed (`ZIP_STORED`, `compress_type=0`), which is strictly required by the BigWorld virtual file system (VFS) for direct memory-mapped streaming. Legacy 8K packages (`cruiser_iv_8k_textures.wotmod`, `z_cruiser_iv_8k_streaming.wotmod`) are automatically cleaned up during build. Camouflage textures are encoded with `texconv -wrap` for seamless mipmap wrapping.

---

## AI Upscaling Models & `RG0` Normal Pipeline

All custom NCNN models are installed and converted into `tools\realesrgan\models\` by `scripts/setup_models.py` (including a pure-Python legacy PyTorch `.pth` $\to$ NCNN FP16 converter with zero PyTorch dependency):

### Default Upscaling Models
| Target | Default Model | Notes / Fallback |
|---|---|---|
| **Albedo (`_AM`)** | `ultrasharp-4x` | 4x game-texture model (`realesrgan-x4plus` fallback); unpremultiplied Lanczos downscale (`_resize_rgba_unpremultiplied`) when target is 2x vanilla. |
| **Tangent Normals (`_ANM`)** | `4x-Normal-RG0-DXT5nm` | 50/50 float32 weight-space blend of `4x-Normal-RG0-BC1` and `4x-Normal-RG0` (`4x-Normal-RG0-BC1` also selectable directly via `--anm-model`; `realesr-animevideov3` fallback). |
| **Alpha & Cutout Masks (`_AM.a`, `_ANM.r`)** | `4xLSDIRCompactC3` | Upscales `_AM` alpha (`min < 250`) and varying `_ANM.r` cutout masks (`realesr-animevideov3` fallback). |

### Installed Alternative Models (`--am-model` / `--anm-model`)
- **Albedo (`--am-model`)**: `ultrasharp-4x` *(default)*, `4xNomos8kSC`, `4x_NMKD-Siax_200k`, `remacri-4x`, `4xLSDIRCompactC3` *(plus `realesrgan-x4plus`)*
- **Tangent Normals (`--anm-model`)**: `4x-Normal-RG0-DXT5nm` *(default)*, `4x-Normal-RG0-BC1`, `4x-Normal-RG0`

### `RG0` Normal Packing & `_ANM.r` Cutout Mask Preservation
- **`RG0` Packing (`[Alpha, Green, 0]`)**: World of Tanks stores DXT5nm tangent normals as `X = Alpha`, `Y = Green`. `build_mod.py` packs `[Alpha, Green, 0]` (Blue = `0`, matching the `4x-Normal-RG0*` training format) instead of setting Blue = `255`, runs NCNN upscaling on GPU (`--gpu-id`, default `0`, with automatic `256 -> 128 -> 64` tile fallback), unpacks back to `A = X, G = Y, B = 0`, and clamps `(X, Y)` to the unit circle in `_normalize_dxt5nm`.
- **E 50 Ausf. M `_ANM.r` Alpha-Cutout Mask Preservation**: World of Tanks stores an alpha-cutout / opacity mask (`alphaTestEnable = True`) in the Red channel (`arr[:, :, 0]`) of 11 E 50 Ausf. M `_ANM` maps (`E50_Ausf_M_hull_01_ANM`, `E50_Ausf_M_turret_01_ANM`, `E50_Ausf_M_guns_ANM`, `E50_Ausf_M_3DSt_ChP21_hull_01_ANM`, `E50_Ausf_M_3DSt_ChP21_hull_01_2_ANM`, `E50_Ausf_M_BPXVI_3Dst_hull_01_ANM`, `E50_Ausf_M_BPXVI_3Dst_equipment_ANM`, `E50_Ausf_M_BPXVI_3Dst_leafs_ANM`, `E50_Ausf_M_BPXVI_3Dst_net_ANM`, `E50_Ausf_M_Hallowen_3Dst_hull_01_ANM`, `E50_Ausf_M_Hallowen_3Dst_hull_01_2_ANM`). Uniform Red channels (`min == max`) are copied directly with zero extra GPU passes; varying Red channels (`min != max`) are upscaled with `4xLSDIRCompactC3`; `_normalize_dxt5nm` preserves Red intact and zeroes only Blue (`arr[:, :, 2] = 0`).

---

## Quick-Start Commands (`scripts/` & Web GUI)

### Localhost Web GUI (`launch_gui.bat` / `scripts/web_gui.py`)
Double-click `launch_gui.bat` (or run `python scripts/web_gui.py --open`) to launch the **WoT 4K Texture Manager** on `http://127.0.0.1:8742`:
- **My 4K Tanks**: Enable/disable configured tanks, toggle chassis upscaling, preview cached upscaled PNGs, and build individual `.wotmod` packages.
- **Browse All Client Tanks**: Dynamically scans mounted `vehicles_level_*_hd*.pkg` and `particles_hd.pkg` via `scripts/wot_discovery.py` so any vehicle in the client can be added to `config.json` with smart 4K target sizing (`compute_smart_4k_target`).
- **1-Click Patch Sync**: Re-reads `paths.xml` after a World of Tanks client update, rebuilds `zzz_tank_4k_streaming.wotmod` against the new patch's companion mods, and syncs all enabled `.wotmod` packages into `mods/<version>/` without re-upscaling textures.
- **Settings & Verification**: Configure `game_dir`, `--profile`, `--am-model`, `--anm-model`, `--gpu-id`, and run live 5-stage verification with SSE progress logs.

### CLI Operations
All CLI operations are orchestrated by `scripts/setup_models.py`, `scripts/build_mod.py`, `scripts/verify_mod.py`, and `scripts/web_gui.py` (persisting defaults in `config.json`):

```powershell
# 0. Launch the Web GUI (or double-click launch_gui.bat):
python scripts/web_gui.py --open

# 0b. Sync mods to a new WoT patch without re-running AI upscaling:
python scripts/build_mod.py --patch-sync

# 1. Download, convert, and smoke-test all 8 custom NCNN models:
python scripts/setup_models.py

# 1. Build everything (streaming configuration + all 3 tank 4K texture packages):
python scripts/build_mod.py --all

# 2. Build only the consolidated streaming configuration package:
python scripts/build_mod.py --streaming

# 3. Build 4K textures for all tanks + camos (or a specific target):
python scripts/build_mod.py --textures
python scripts/build_mod.py --textures --tank cruiser_iv
python scripts/build_mod.py --textures --tank felice
python scripts/build_mod.py --textures --tank e50m
python scripts/build_mod.py --textures --tank camos

# 4. Build textures with visual color-coded MIP resolution badges across all 28 AM pairs:
python scripts/build_mod.py --all --mark
# Or for a specific vehicle:
python scripts/build_mod.py --textures --tank cruiser_iv --mark

# Note: To strip diagnostic badges and ship clean upscaled textures, run without --mark:
python scripts/build_mod.py --all

# 5. Build without AI upscaling (fast Lanczos fallback):
python scripts/build_mod.py --textures --tank felice --no-ai

# 6. Rebuild cache from scratch (removes stale 8K cache PNGs) with model/GPU selection:
python scripts/build_mod.py --all --rebuild-cache
python scripts/build_mod.py --all --rebuild-cache --am-model 4xNomos8kSC --anm-model 4x-Normal-RG0-BC1 --gpu-id 0

# 7. Build without copying to the game client mods directory:
python scripts/build_mod.py --all --no-sync

# 8. Run the full verification test suite (includes [CHECK 5/5] _ANM R/B/XY validation):
python scripts/verify_mod.py
python scripts/verify_mod.py --check-marks
python scripts/verify_mod.py --tank felice
```

---

## Installation Guide (Two-PC Setup)

The mod suite is engineered for both high-end enthusiast rigs and mid-range gaming systems.

### Step 1: Copy Packages
The build script automatically syncs `.wotmod` files to `c:\Games\World_of_Tanks_EU_(2)\mods\2.4.2.0\` (or `%WOT_GAME_DIR%\mods\<version>\`). When installing manually or transferring to a second PC, copy the `.wotmod` files from `MOD/`:
```
<World_of_Tanks_Dir>/mods/2.4.2.0/cruiser_iv_4k.wotmod
<World_of_Tanks_Dir>/mods/2.4.2.0/felice_4k.wotmod
<World_of_Tanks_Dir>/mods/2.4.2.0/e50m_4k.wotmod
<World_of_Tanks_Dir>/mods/2.4.2.0/camos_4k.wotmod
<World_of_Tanks_Dir>/mods/2.4.2.0/zzz_tank_4k_streaming.wotmod
```

### Step 2: Set Texture Quality
In World of Tanks graphics settings:
- Set **Texture Quality** to **Maximum** (equivalent to `<TEXTURE_QUALITY><activeOption> 0 </activeOption>` in `%APPDATA%\Wargaming.net\WorldOfTanks\preferences.xml`).

### Step 3: Hardware Compatibility (`--profile`)
- **`enthusiast` *(default, 16 GB+ VRAM, e.g. RX 9070 XT, RTX 4080/4090)***:
  - `nolimits = 8192`, `textures/tanks = 4096`, `loadrate = 120`. Grants high/unlimited streaming budget so 4K Mip 0 textures remain locked in VRAM without eviction.
- **`midrange` *(4 GB – 8 GB VRAM)***:
  - `nolimits = 4100`, `textures/tanks = 2000`, `loadrate = 60`. Provides a dedicated 2000 MB pool for tank textures while keeping distance LOD falloff and pool eviction active.

### Verified Package Checksums (Client Synced — Enthusiast Build, WoT 2.4.2.0)
| Package | Files / Scope | Size (bytes) | SHA256 Hash |
|---|---|---|---|
| `zzz_tank_4k_streaming.wotmod` | 3 Packed Binary XMLs (merged `zz_eu_visual_optimizations`) + `meta.xml` | `21,661` | `67101a187e9320e55bd664f5373a1a471a41417a27eac4c433a61eaec8fe649d` |
| `cruiser_iv_4k.wotmod` | 6 pairs (12 DDS) + `meta.xml`, clean unmarked | `58,724,829` | `f67f9280eabef77927c85dd7a546efdc53505e66fa1608a3d3c3bb327c580a87` |
| `felice_4k.wotmod` | 14 pairs (28 DDS) + `meta.xml`, clean unmarked | `134,228,233` | `d9cebe4d5c15060a14c0720a1c9e6f7bdadca9026d6a4d9192c4be1f0e5fa21d` |
| `e50m_4k.wotmod` | 36 pairs (72 DDS) + `meta.xml`, clean unmarked | `329,981,574` | `40614739f2a568bd744bf894f4863c3a5b28cb3dd7a8f07394d40b966f950d3e` |
| `camos_4k.wotmod` | 12 seamless unsplit full-mip DDS + `meta.xml` | `134,221,996` | `aca9327b678db6be63299468fabd6bd71294c3435a1b283e9d70b6b669a8f1eb` |

---

## In-Game Verification & Diagnostic MIP Badges

To verify that 4K Mip 0 is active in-game:
1. **`game.log` Verification**:
   Open `<WoT_Dir>\game.log` and confirm that precache is disabled:
   ```text
   [INFO] [Main] [C++] Streamed Textures Precache enable = 0
   ```
2. **Visual Inspection with Stamped Badges (`--mark`)**:
   When built with `--mark`, all 28 Albedo (`_AM`) textures across all 3 vehicles and 4 3D styles are stamped with diagnostic color-coded MIP resolution badges:
   - **Mip 0**: `[4K MIP0]` (Green, `rgb(0, 230, 118)`) — displayed when within `0–10m` of the vehicle in Garage or close-range Battle camera.
   - **Mip 1**: `[2K MIP1]` (Yellow, `rgb(255, 214, 0)`) — displayed at medium distances (`>10–15m`).
   - **Mip 2**: `[1K MIP2]` (Red, `rgb(255, 59, 48)`) — displayed at long distances.
   - **Mip 3**: `[512 MIP3]` (Purple, `rgb(213, 0, 249)`) — displayed at distant LODs.

   **Badge Placement Regions:**
   - **Cruiser Mk. IV** (3 `_AM` pairs): Custom coordinates defined in `MIP_MARKER_REGIONS` (hull engine deck & fenders, turret side plates & roof, gun mantlet).
   - **Felice + RL_3DSt** (7 `_AM` pairs) and **E 50 Ausf. M + 3D styles** (18 `_AM` pairs): Uniformly covered by `DEFAULT_AM_MARKER_REGIONS` (8 rectangular flat-plate regions across the UV layout).

   **Automated Verification:**
   Run `python scripts/verify_mod.py --check-marks` to decode and verify presence of Mip 0 green (>=50 px) and Mip 1 yellow (>=50 px) badges across all 28 `_AM` texture pairs.

3. **Reverting to Clean Textures**:
   To strip all diagnostic badges and deploy pristine upscaled textures, run:
   ```powershell
   python scripts/build_mod.py --all
   ```

---

## Technical Documentation & References

- [WOT_8K_TEXTURES_GUIDE.md](file:///a:/World%20of%20Tanksm%20MODS/texture_mod/docs/WOT_8K_TEXTURES_GUIDE.md): Technical whitepaper covering BigWorld engine disassembly RVAs, DirectX 11 pipeline bindings, Split-HD 2x invariants, PackedSection binary encoding, and the 4K multi-tank architecture.
- [src_textures/README.md](file:///a:/World%20of%20Tanksm%20MODS/texture_mod/src_textures/README.md): Specifications for custom textures, `cache_upscaled\` caching, AI upscaling models, and full texture inventory across all 3 vehicles.

---

## Repository Structure

```
a:\World of Tanksm MODS\texture_mod\
  ├── launch_gui.bat                    # Windows launcher for localhost Web GUI
  ├── config.json                       # Persistent user config (game_dir, profile, models, tanks[])
  ├── docs\
  │   └── WOT_8K_TEXTURES_GUIDE.md      # Comprehensive reverse-engineering guide
  ├── MOD\
  │   ├── cruiser_iv_4k.wotmod          # Cruiser Mk. IV 4K textures (6 pairs / 12 DDS)
  │   ├── felice_4k.wotmod              # Felice 4K textures (14 pairs / 28 DDS)
  │   ├── e50m_4k.wotmod                # E 50 Ausf. M 4K textures (36 pairs / 72 DDS)
  │   ├── camos_4k.wotmod               # Seamless unsplit full-mip camouflages (12 DDS)
  │   └── zzz_tank_4k_streaming.wotmod  # Consolidated streaming & precache mod (56 pairs + 12 camos)
  ├── scripts\
  │   ├── wot_common.py                 # Core codec: PackedSection XML, DDS math, TANK_SPECS
  │   ├── wot_discovery.py              # Dynamic paths.xml, any-tank catalog & texture discovery, config.json
  │   ├── web_gui.py                    # Localhost HTTP/SSE Web GUI server + gui_static/
  │   ├── setup_models.py               # Downloads, converts (.pth->NCNN), & smoke-tests 8 models
  │   ├── build_mod.py                  # Unified builder (--all, --patch-sync, --streaming, --textures, --profile, --mark)
  │   └── verify_mod.py                 # Automated 5-stage verification suite (incl. dynamic _ANM.r & XY normals)
  ├── cache_upscaled\                   # Precomputed AI textures ({base}_{model}_{w}x{h}.png, legacy fallback)
  ├── src_textures\                     # User custom high-resolution override textures
  ├── tools\                            # DirectXTex texconv.exe & Real-ESRGAN Vulkan + custom NCNN models
  └── scratch\                          # Frida native hooks & captures (for offline replays only; do not ship)
```
