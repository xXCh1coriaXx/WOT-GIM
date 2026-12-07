# Custom Source Textures & Caching Architecture (4K Mod Suite)

This directory allows you to place custom high-resolution source textures (`.png`, `.tga`, or `.dds`) to override the automated upscaling pipeline. It also documents the texture cache structure and model upscaling rules used across the 3-tank suite.

## Custom Override Behavior (`src_textures/`)

- **Precedence**: Tank overrides go in `src_textures/<nation>/<vehicle>/<texture-relative-path>`, using a `.png`, `.tga`, or `.dds` extension. For example, use `src_textures/british/GB59_Cruiser_Mk_IV/_skin/MySkin/hull_AM.png` for that skin's hull. The qualified override takes precedence over the cache and AI upscaling. Move older basename-only tank overrides to the matching vehicle or skin path.
- **Resizing & Channel Normalization**:
  - Images are resized using unpremultiplied Lanczos (`_resize_rgba_unpremultiplied`) if dimensions differ from the target.
  - For `_ANM` normal maps, `(X, Y)` normals are clamped to the unit circle and the Blue channel is zeroed (`B = 0`), while the Red cutout mask (`_ANM.r`) is preserved intact.
- **Cache Safety**: Using a `src_textures/` override **never overwrites** the corresponding `cache_upscaled/` PNG.

---

## 1. Upscaled Cache Structure (`cache_upscaled/`)

Tank cache entries identify the full source member, its content, the model, and the output dimensions:
```
cache_upscaled/{member_id}_{source_digest}_{model}_{target_w}x{target_h}.png
```
Legacy basename-only tank entries remain on disk. A qualified entry is generated on demand for the current source. Lanczos outputs use `model="lanczos"` so later AI builds use their own cache entry.

---

## 2. AI Upscaling Rules, Models & Channel Packing

Models are installed and validated via `scripts/setup_models.py`, which downloads pre-converted NCNN `.param`/`.bin` pairs and converts legacy PyTorch `.pth` normal models into NCNN FP16 `.bin` + `.param` (pure Python, zero PyTorch dependency) under `tools\realesrgan\models\`.

### Active Default Models (`build_mod.py`)

| Map / Channel | Default Model | Scale | Tile Size | Processing Pipeline |
|---|---|---|---|---|
| **Albedo (`_AM`)** | `ultrasharp-4x` *(fallback: `realesrgan-x4plus`)* | 4x | 256 -> 128 -> 64 | Upscaled in RGB on GPU (`--gpu-id`, default `0`), then unpremultiplied-Lanczos resized (`_resize_rgba_unpremultiplied`) if target is 2x vanilla. |
| **Alpha / Cutout Masks (`_AM.a`, `_ANM.r`) & `CAMO_MASK`** | `4xLSDIRCompactC3` *(fallback: `realesr-animevideov3`)* | 4x | 256 -> 128 -> 64 | Used for `_AM` alpha (`min < 250`), varying `_ANM.r` cutout masks, and independent R/G/B/A stencil channels on wrap-padded `CAMO_MASK` camos. |
| **Full-Color Camos (`CAMO_RGB`)** | `ultrasharp-4x` *(fallback: `realesrgan-x4plus`)* | 4x | 256 -> 128 -> 64 | Wrap-padded (`mode="wrap"`, 16px pad, cropped 64px) seamless upscaling for full-color DXT5 camouflage textures (plus `4xLSDIRCompactC3` alpha if `min < 250`). |
| **Tangent Normal (`_ANM`)** | `4x-Normal-RG0-DXT5nm` *(50/50 weight-space blend of `4x-Normal-RG0-BC1` + `4x-Normal-RG0`; fallback: `realesr-animevideov3` / `-x2`)* | 4x | 256 -> 128 -> 64 | **`RG0` packing**: Normal `X` (Alpha) and Normal `Y` (Green) packed into RGB as `[Alpha, Green, 0]` (`B = 0`), upscaled at 4x, unpacked back to `A=X, G=Y, B=0`, resized to target dims, and unit-circle clamped via `_normalize_dxt5nm`. |

### `RG0` Packing & `_ANM.r` Cutout Mask Preservation (E 50 Ausf. M)
- **Why `RG0` (`[Alpha, Green, 0]`) instead of `[Alpha, Green, 255]`**: The `4x-Normal-RG0*` models are trained specifically on tangent-space normal maps with `R = Normal.X`, `G = Normal.Y`, and `B = 0`. Packing Blue as `0` matches the model's training distribution and prevents bias/artifacts in reconstructed `(X, Y)` normals.
- **Preserving `_ANM.r` (`alphaTestEnable = True`)**: World of Tanks stores the alpha-cutout / opacity mask in the Red channel (`arr[:, :, 0]`) of `_ANM` maps on 11 E 50 Ausf. M textures (`E50_Ausf_M_hull_01_ANM`, `E50_Ausf_M_turret_01_ANM`, `E50_Ausf_M_guns_ANM`, `E50_Ausf_M_3DSt_ChP21_hull_01_ANM`, `E50_Ausf_M_3DSt_ChP21_hull_01_2_ANM`, `E50_Ausf_M_BPXVI_3Dst_hull_01_ANM`, `E50_Ausf_M_BPXVI_3Dst_equipment_ANM`, `E50_Ausf_M_BPXVI_3Dst_leafs_ANM`, `E50_Ausf_M_BPXVI_3Dst_net_ANM`, `E50_Ausf_M_Hallowen_3Dst_hull_01_ANM`, `E50_Ausf_M_Hallowen_3Dst_hull_01_2_ANM`).
  - Uniform `R` channels (`min == max`, e.g., constant `0` on `Cruiser_Mk_IV` / `Felice` / unmasked E 50 M parts, or constant `255` on E 50 M turret/guns) are copied directly without an extra GPU pass.
  - Varying `R` channels (`min != max`, hull cutout masks) are upscaled independently with `4xLSDIRCompactC3`.
  - `_normalize_dxt5nm` zeroes only Blue (`arr[:, :, 2] = 0`) and preserves Red (`arr[:, :, 0]`) intact.

### Installed Alternative Models & CLI Flags

All 8 custom models installed in `tools\realesrgan\models\` can be selected via CLI flags on `scripts/build_mod.py`:
- **`--am-model`** (default: `ultrasharp-4x`):
  - `ultrasharp-4x` — Default crisp game-texture albedo model.
  - `4xNomos8kSC` — Alternative high-detail pre-converted NCNN model.
  - `4x_NMKD-Siax_200k` — Alternative sharpness/texture-preserving NCNN model.
  - `remacri-4x` — Alternative natural-detail NCNN model.
  - `4xLSDIRCompactC3` — Lightweight compact model (default for alpha/cutout masks).
  - `realesrgan-x4plus` — Legacy baseline fallback.
- **`--anm-model`** (default: `4x-Normal-RG0-DXT5nm`):
  - `4x-Normal-RG0-DXT5nm` — Default 50/50 float32 weight-space blend of `4x-Normal-RG0-BC1` and `4x-Normal-RG0`.
  - `4x-Normal-RG0-BC1` — BC1-trained `RG0` tangent-space normal model.
  - `4x-Normal-RG0` — Clean `RG0` tangent-space normal model.
- **`--gpu-id`** (default: `0`): Vulkan GPU device index passed as `-g <gpu_id>` to `realesrgan-ncnn-vulkan.exe`.

```powershell
# Install/verify all 8 custom models:
python scripts/setup_models.py

# Rebuild cache using an alternative AM or ANM model on GPU 0:
python scripts/build_mod.py --all --rebuild-cache --am-model 4xNomos8kSC --anm-model 4x-Normal-RG0-BC1 --gpu-id 0
```

---

## 3. Supported Scope & Target Resolutions

The mod suite focuses on high-impact **`_AM`** (Albedo) and **`_ANM`** (Tangent Normal) maps on vehicle Hulls, Turrets, and Guns:

### Vehicle 1: Cruiser Mk. IV (`GB59_Cruiser_Mk_IV`) — 6 Pairs / 12 DDS
Source Package: `vehicles_level_04_hd.pkg`
- **Hull**:
  - `Cruiser_Mk_IV_hull_01_AM` — Target: `4096 x 4096` (DXT1, vanilla `2048 x 2048`)
  - `Cruiser_Mk_IV_hull_01_ANM` — Target: `4096 x 4096` (DXT5, vanilla `2048 x 2048`)
- **Turret**:
  - `Cruiser_Mk_IV_turret_01_AM` — Target: `2048 x 4096` (DXT1, vanilla `1024 x 2048`)
  - `Cruiser_Mk_IV_turret_01_ANM` — Target: `2048 x 4096` (DXT5, vanilla `1024 x 2048`)
- **Guns**:
  - `Cruiser_Mk_IV_guns_AM` — Target: `2048 x 2048` (DXT1, vanilla `1024 x 1024`)
  - `Cruiser_Mk_IV_guns_ANM` — Target: `2048 x 2048` (DXT5, vanilla `1024 x 1024`)

---

### Vehicle 2: Felice (`It35_Felice`) — 14 Pairs / 28 DDS
Source Packages: `vehicles_level_09_hd-part1.pkg`, `part2.pkg`, `part3.pkg`, `particles_hd.pkg`
- **Base Vehicle**:
  - `Felice_hull_01_AM` — Target: `4096 x 4096` (DXT1, vanilla `2048 x 2048`)
  - `Felice_hull_01_ANM` — Target: `4096 x 4096` (DXT5, vanilla `2048 x 2048`)
  - `Felice_turret_01_AM` — Target: `4096 x 2048` (DXT1, vanilla `2048 x 1024`)
  - `Felice_turret_01_ANM` — Target: `4096 x 2048` (DXT5, vanilla `2048 x 1024`)
  - `Felice_guns_AM` — Target: `2048 x 2048` (DXT1, vanilla `1024 x 1024`)
  - `Felice_guns_ANM` — Target: `2048 x 2048` (DXT5, vanilla `1024 x 1024`)
- **3D Style (`_skins/It35_Felice_RL_3DSt/`)**:
  - `_skins/It35_Felice_RL_3DSt/Felice_RL_3Dst_hull_01_AM` — Target: `4096 x 4096` (DXT1, `particles_hd.pkg`)
  - `_skins/It35_Felice_RL_3DSt/Felice_RL_3Dst_hull_01_ANM` — Target: `4096 x 4096` (DXT5, `particles_hd.pkg`)
  - `_skins/It35_Felice_RL_3DSt/Felice_RL_3Dst_equipment_01_AM` — Target: `4096 x 2048` (DXT1, `particles_hd.pkg`)
  - `_skins/It35_Felice_RL_3DSt/Felice_RL_3Dst_equipment_01_ANM` — Target: `4096 x 2048` (DXT5, `particles_hd.pkg`)
  - `_skins/It35_Felice_RL_3DSt/Felice_RL_3Dst_turret_01_AM` — Target: `4096 x 2048` (DXT1)
  - `_skins/It35_Felice_RL_3DSt/Felice_RL_3Dst_turret_01_ANM` — Target: `4096 x 2048` (DXT5)
  - `_skins/It35_Felice_RL_3DSt/Felice_RL_3Dst_guns_AM` — Target: `2048 x 2048` (DXT1)
  - `_skins/It35_Felice_RL_3DSt/Felice_RL_3Dst_guns_ANM` — Target: `2048 x 2048` (DXT5)

---

### Vehicle 3: E 50 Ausf. M (`G73_E50_Ausf_M`) — 36 Pairs / 72 DDS
Source Packages: `vehicles_level_10_hd-part1.pkg`, `part2.pkg`, `part3.pkg`, `particles_hd.pkg`
- **Base Vehicle**:
  - `E50_Ausf_M_hull_01_AM` — Target: `4096 x 4096` (DXT1, vanilla `2048 x 2048`)
  - `E50_Ausf_M_hull_01_ANM` — Target: `4096 x 4096` (DXT5, vanilla `2048 x 2048`)
  - `E50_Ausf_M_turret_01_AM` — Target: `4096 x 4096` (DXT1, **$4\times$ upscale** from vanilla `1024 x 1024`)
  - `E50_Ausf_M_turret_01_ANM` — Target: `4096 x 4096` (DXT5, **$4\times$ upscale** from vanilla `1024 x 1024`)
  - `E50_Ausf_M_guns_AM` — Target: `2048 x 1024` (DXT1, vanilla `1024 x 512`)
  - `E50_Ausf_M_guns_ANM` — Target: `2048 x 1024` (DXT5, vanilla `1024 x 512`)
- **3D Style 1 (`_skin/G73_E50_Ausf_M_3DSt_ChP21/`)**:
  - `..._ChP21_hull_01_AM` (`4096 x 4096`), `_ANM` (`4096 x 4096`)
  - `..._ChP21_hull_01_2_AM` (`4096 x 2048`), `_ANM` (`4096 x 2048`)
  - `..._ChP21_turret_01_AM` (`4096 x 4096`), `_ANM` (`4096 x 4096`)
  - `..._ChP21_guns_AM` (`2048 x 2048`), `_ANM` (`2048 x 2048`)
- **3D Style 2 (`_skin/G73_E50_Ausf_M_BPXVI_3Dst/` — *Altbewährt*)**:
  - `..._BPXVI_3Dst_hull_01_AM` (`4096 x 4096`), `_ANM` (`4096 x 4096`, `particles_hd.pkg`)
  - `..._BPXVI_3Dst_equipment_AM` (`4096 x 2048`), `_ANM` (`4096 x 2048`, `particles_hd.pkg`)
  - `..._BPXVI_3Dst_chassis_01_AM` (`2048 x 1024`), `_ANM` (`2048 x 1024`)
  - `..._BPXVI_3Dst_leafs_AM` (`1024 x 1024`, **$4\times$**, DXT5), `_ANM` (`1024 x 1024`, `particles_hd.pkg`)
  - `..._BPXVI_3Dst_net_AM` (`2048 x 2048`, **$4\times$**), `_ANM` (`2048 x 2048`, `particles_hd.pkg`)
  - `..._BPXVI_3Dst_turret_01_AM` (`4096 x 2048`), `_ANM` (`4096 x 2048`)
  - `..._BPXVI_3Dst_guns_AM` (`2048 x 1024`), `_ANM` (`2048 x 1024`)
- **3D Style 3 (`_skin/Halloween_3Dst/`)**:
  *(Note: Vanilla textures retain the game's internal spelling `E50_Ausf_M_Hallowen_3Dst_*`)*
  - `..._Hallowen_3Dst_hull_01_AM` (`4096 x 4096`), `_ANM` (`4096 x 4096`)
  - `..._Hallowen_3Dst_hull_01_2_AM` (`2048 x 2048`), `_ANM` (`2048 x 2048`)
  - `..._Hallowen_3Dst_turret_01_AM` (`4096 x 4096`), `_ANM` (`4096 x 4096`)
  - `..._Hallowen_3Dst_guns_AM` (`2048 x 1024`), `_ANM` (`2048 x 1024`)

---

### Seamless Camouflages (`camos_4k.wotmod`) — 12 Unsplit Full-Mip DDS (`DXT5`)
Source Packages: `shared_content_sandbox-part1.pkg`, `part2.pkg`, `vehicles_level_10-part3.pkg`
- **Ranger Style (`generic_custom_look_3`, Summer / Desert / Winter)**:
  - `vehicles/russian/Camouflage/generic_custom_look_3_01..03.dds` — `2048 x 2048` (`CAMO_MASK`)
- **Tankfest 2018 (`Bovington_camo` & `bovington`)**:
  - `vehicles/german/Camouflage/Bovington_camo.dds` — `2048 x 2048` (`CAMO_MASK`)
  - `vehicles/russian/Camouflage/bovington.dds` — `2048 x 2048` (`CAMO_RGB`)
- **Altbewährt Style Camo (`G73_E50_Ausf_M_BPXVI_3Dst`)**:
  - `vehicles/russian/Camouflage/bp2025_3dstyles.dds` — `2048 x 2048` (`CAMO_MASK`)
- **Wu Xing Element: Metal (`lunar_NY_metall` / `_low_bright`)**:
  - `vehicles/russian/Camouflage/lunar_NY.dds` — `2048 x 2048` (`CAMO_MASK`)
- **Map Pattern (`mapbox_summer` / `winter` / `desert` / `2022` / `2023`)**:
  - `vehicles/russian/Camouflage/mapbox_summer.dds`, `mapbox_winter.dds`, `mapbox_desert.dds`, `mapbox_2022.dds` — `4096 x 4096` (`CAMO_RGB`)
  - `vehicles/russian/Camouflage/mapbox_2023.dds` — `2048 x 2048` (`CAMO_RGB`)

---

## 4. Custom Source Override Instructions

To override any texture with custom hand-authored art:
1. Save your custom image into `src_textures\` with either the base name or `_hd` suffix (e.g., `Cruiser_Mk_IV_hull_01_AM.png` or `Felice_hull_01_AM_hd.png`).
2. Run the builder for the target vehicle:
   ```powershell
   python scripts/build_mod.py --textures --tank felice
   ```
3. The build script will prioritize your custom file, resize to the required target dimensions if necessary, encode the Split-HD paired DDS files, and package them into the appropriate `.wotmod` archive.
