# World of Tanks HD Client: Texture Modding, Streaming & Multi-Tank Architecture Guide
**Target Engine Version:** World of Tanks 2.4.2.0 (auto-detected via `version.xml`; override with `WOT_GAME_DIR` / `--game-dir`, Win64 HD Client / BigWorld Engine)  
**Binary Reference:** `win64\WorldOfTanks.exe` (SHA256 verified)  
**Scope:** Reverse-Engineering 8K Foundational Proofs & Optimized 4K Multi-Tank Suite (`Cruiser Mk. IV`, `Felice`, `E 50 Ausf. M`)  
**Classification:** Deep-Engine Technical Reference for Modding Engineers & Autonomous Agents

---

## 1. TL;DR & The 8K Root Cause Mystery

### The Symptom
Modded 8K textures (`8192x8192`, BC1/BC3 / DXT1/DXT5) are successfully packed into `.wotmod` packages, placed in `mods/<version>/`, and initial D3D11 device queries show `CreateTexture2D` being called with `8192x8192`. However, during battle and hangar rendering, the tank is silently down-copied in VRAM to **2K (`2048x2048` MIP2)**. Even with `TEXTURE_QUALITY = 0` (Maximum) and 16 GB of physical VRAM, the engine refuses to sample Mip 0.

---

### Root Cause Execution Pipeline (Live Reverse-Engineered Flow)

The down-copy occurs due to a race between the tank model loader's **Visual Precache Thumbnail Stub** and the **Texture Streaming Node Constructor**:

```
Model Loading (Hull.visual_processed)
  │
  ├──► 0x142a63d60: Material Property Texture Loader
  │      │ checks [0x144b83080] (precache mode enabled) & StreamingManager != NULL
  │      └──► 0x142a20260 (0x02a20260): TextureManager::get(path, "Precached Texture")
  │             └──► 0x02a3b450: Precache Resolver (checks [TextureManager + 0x1b0])
  │                    │ Reads [rbp + 0x40] -> baked thumbnail mipShift = 7
  │                    └──► 0x142a985b0 (0x02a985b0): ManagedTexture::loadFromMemory
  │                           │ Parses embedded 16x16 DDS thumbnail stub
  │                           │ 0x142a988fb: edx = 16, cl = 7 -> shl edx, cl -> 2048
  │                           └──► mov [texObj + 0xe8], 2048   <-- Bakes 2048 into texObj!
  │                                mov [texObj + 0xec], 2048
  │
  ├──► 0x142a9a3a0 (0x02a9a3a0): ManagedTexture::initLoad
  │      │ 0x142a9a44f..0x142a9a45e: cmp dword ptr [texObj + 0xe8], 0
  │      │ Since [texObj + 0xe8] == 2048 (!= 0), takes jump to 0x142a9a46c!
  │      └──► COMPLETELY SKIPS 0x02a99ef0 (Split-HD DDS Header Reader)!
  │
  ├──► 0x014bf310 (0x014bf4d3..0x014bf4e5): BW::TextureStreamable::TextureStreamable
  │      │ Copies [texObj + 0xe8] -> [node + 0x58]  (2048)
  │      │ Copies [texObj + 0xec] -> [node + 0x5c]  (2048)
  │      └──► Locks streaming node baseDims permanently to 2048x2048!
  │
  └──► 0x014c06b0: Streaming Promotion Worker (CopySubresourceRegion)
         │ targetMipShift = 0, but allocated newTex is (node->baseDims >> targetMipShift) = 2048x2048!
         │ 0x014c0896..0x014c08af:
         │ ecx = bsr(newTex.w) = bsr(2048) = 11
         │ eax = bsr(oldTex.w) = bsr(8192) = 13
         │ srcStartMip = eax - ecx = 13 - 11 = 2
         │ dstStartMip = 0
         └──► ID3D11DeviceContext::CopySubresourceRegion(
                dst = newTex (2048x2048), dstSub = 0,
                src = oldTex (8192x8192), srcSub = 2
              )
              8K MIP0 and 4K MIP1 are silently discarded; 2K MIP2 is promoted as "full resolution"!
```

---

### The Surgical Fix: `StreamedTexturePrecache/Mode = "OFF"`

In `res/engine_config.xml`:
```xml
<engine_config.xml>
  <renderer>
    <StreamedTexturePrecache>
      <Mode>OFF</Mode>
    </StreamedTexturePrecache>
  </renderer>
</engine_config.xml>
```

#### Engine Assembly Proof (`0x14037b75e..0x14037bc34` in `WorldOfTanks.exe`):
1. **Parser Execution**:
   - `0x14037b7e8`: Calls `DataSection::readString("renderer/StreamedTexturePrecache/Mode")`.
   - `0x14037bbdb`: `cmp r14, 3` (checks string length == 3).
   - `0x14037bbe4`: Calls `strcmp(str, "OFF")`.
   - `0x14037bbf4`: On match, executes `xor sil, sil` (`sil = 0`).
   - `0x14037b88e`: Calls `0x1403a6050(TextureManager + 0x198, sil)`.
   - Sets `[TextureManager + 0x1B0] = 0`.
   - Client logs: `[INFO] [Main] [C++] Streamed Textures Precache enable = 0`.

2. **Bypass Flow**:
   - In `0x02a3b450` at `0x02a3b477`: `cmp byte ptr [rcx + 0x18], 0` (`[TextureManager + 0x1B0]`). Since it is `0`, it **immediately returns NULL**.
   - `0x142a63d60` checks `[0x144b83080]` and on NULL falls through to `0x142a63ea4` -> `TextureManager::get(path)`.
   - `ManagedTexture::initLoad` runs with `[texObj + 0xe8] == 0`, calling **`0x02a99ef0`**.
   - `0x02a99ef0` parses the on-disk/VFS `.dds` and `_hd.dds` headers, discovering the true dimensions (`8192x8192` hull, `4096x8192` turret, or `4096x4096` 4K target).
   - `[texObj + 0xe8]` is set to full dimensions.
   - `TextureStreamable` constructor (`0x014bf310`) sets `[node + 0x58] = full_width`.
   - `0x014c06b0` computes `srcStartMip = bsr(dim) - bsr(dim) = 0`, allocating and binding the full Mip 0 texture to the GPU pipeline!

> [!IMPORTANT]
> Disabling precache does **NOT** disable texture streaming! Texture eviction, distance LOD, and VRAM budget management remain 100% active. Only the initial 16x16 embedded thumbnail stub calculation is bypassed.

---

## 2. Engine Invariants & Dead-Ends to Avoid (Tested & Proven)

### Trap 1: `<streamable>False</streamable>` in `texture_detail_levels.xml` is Ignored
- **What happens**: Developers attempt to force high-resolution textures to stay unstreamed by setting `<streamable>False</streamable>` in `texture_detail_levels.xml`.
- **Why it fails**:
  - `DetailLevel::init` (`0x02AD4A10` at `0x02ad4c21..0x02ad4c4c`) parses `<streamable>` and writes the boolean to `byte ptr [rsi + 0xa7]`.
  - Disassembly of `.text` across the entire executable reveals `[reg + 0xa7]` is **never read** by `TextureManager`, `TextureStreamingManager`, or the HD texture loader. It is dead legacy code.
- **The True Reality**:
  - `TextureStreamingManager::isStreamable` (`0x014B8F20 -> 0x014B8F50`) decides streamability solely from `res/streaming_config.xml` rules (`[rip+0x36ca1ef]+0x180`).
  - `0x014b60e0` performs a suffix match on registered pool names (e.g. `<content>`, `<tanks>`). Tank vehicle textures match the `<tanks>` pool and are always marked streamable (`[texObj + 0xf4] = 1`).

---

### Trap 2: Split-HD Strict 2x Dimension Rule (`0x02a99ef0`)
World of Tanks HD client splits textures into two files:
1. Base/SD file: `<name>.dds` (contains Mip 1 through Mip N down to 1x1).
2. Split-HD file: `<name>_hd.dds` (contains Mip 0 only).

- **The Assembly Rule (`0x02a99fa5..0x02a99fb7`)**:
  ```asm
  0x02a99f92: call 0x2a9b520             ; read split _hd.dds header
  0x02a99fa5: cmp  split.h, (base.h << ebx) ; ebx = 1
  0x02a99fa9: jne  0x2a99fcb             ; MISMATCH -> REJECT HD
  0x02a99faf: cmp  split.w, (base.w << ebx)
  0x02a99fb7: jne  0x2a99fcb             ; MISMATCH -> REJECT HD
  0x02a99fb9: mov  [texObj+0xe8], split.w ; BOTH MATCH: accept HD dimensions
  0x02a99fbf: mov  [texObj+0xec], split.h
  ```
- **The Invariant**:
  $$\text{split.w} == \text{base.w} \ll 1 \quad \text{AND} \quad \text{split.h} == \text{base.h} \ll 1$$
- If you upscale `_hd.dds` to `4096x4096` but leave the base `.dds` at vanilla `1024x1024` (4x ratio):
  - `4096 != 1024 << 1` (2048).
  - The check fails (`jne 0x2a99fcb`).
  - At `0x02a992f3` / `0x02a994cf`, the engine resets dimensions to base `.dds` and ignores `_hd.dds` entirely!
- **Mandatory Specification for Split-HD**:
  | File | Dimensions | Mipmap Count (`dwMipMapCount`) | Content |
  |---|---|---|---|
  | `<name>_hd.dds` | `Target_W x Target_H` | `1` | Mip 0 only |
  | `<name>.dds` | `(Target_W // 2) x (Target_H // 2)` | $\log_2(\max(W,H))$ | Full mip chain down to 1x1 |

---

### Trap 3: The `nolimits = 16384` Throttle Inversion (`streaming_config.xml`)
In `res/streaming_config.xml`, `<nolimits>` specifies the VRAM threshold in MB.
- **Engine Logic (`0x014bd9a6..0x014bdb83` and `0x014be7aa..0x014be7cc`)**:
  ```cpp
  float tier_factor = engine_config.readFloat("renderer/streaming/" + activePreset); // MAX=1.0, HIGH=0.5
  int divisor = round(1.0f / tier_factor);
  int threshold = nolimits / divisor;

  if (actual_GPU_VRAM_MB > threshold) {
      return 0; // UNLIMITED streaming budget: soft pool limits bypassed!
  } else {
      return divisor; // THROTTLED: budget pool divided by divisor!
  }
  ```
- **The Trap**:
  - On a 16 GB GPU (e.g. `16304 MB` reported DXGI VRAM on Radeon RX 9070 XT, or `16384 MB` nominal):
    - Setting `<nolimits>16384</nolimits>` results in `16304 <= 16384` evaluated as **FALSE** for `actual_VRAM_MB > threshold`! The engine enters throttled mode and enforces pool limits (`tanks = 3500 MB`).
    - Vanilla `<nolimits>4100</nolimits>` results in `16304 > 4100` evaluated as **TRUE** -> Unlimited budget!
- **Best Practice Configuration & Player-Tank 4K Streaming Optimization**:
  - **Enthusiast (`--profile enthusiast`, default)**: `<nolimits>8192</nolimits>`, `<loadrate>120</loadrate>`, `<textures><tanks>4096</tanks></textures>`.
  - **Mid-Range (`--profile midrange`)**: `<nolimits>4100</nolimits>`, `<loadrate>60</loadrate>`, `<textures><tanks>2000</tanks></textures>`.
  - Set `<flatteningFactor>4</flatteningFactor>` (vanilla engine camera-distance falloff factor).
  - Explicitly remove / omit `<minScale>` (ensuring no artificial lower-bound mip clamp).
  - In `res/engine_config.xml`, set `<renderer><streaming><MAX>1</MAX><HIGH>1</HIGH><MEDIUM>1</MEDIUM><LOW>1</LOW><MIN>1</MIN></streaming>` to prevent `divisor = 2` or `4` on non-MAX presets.

#### Why `flatteningFactor = 4` & No `minScale` Optimizes VRAM for Player-Tank Only:
In BigWorld's texture streaming metric calculation (`TextureStreamingManager::calculateMip`), the camera distance $D$ to each vehicle instance determines the required mip level.
1. **Camera Distance Falloff**:
   - At close proximity ($D \le 10\text{ m}$), which corresponds to the player's own vehicle in the Garage and close third-person / sniper camera in Battle, the projected texel footprint on screen is large enough that the streaming metric demands Mip 0. The engine promotes `_hd.dds` into VRAM.
   - For distant ally and enemy vehicles ($D > 15\text{ m}$), the distance falloff curve drops sharply under `flatteningFactor = 4`. Because `minScale` is absent (not clamped to `1.0`), the engine automatically requests Mip 1 (`2K`), Mip 2 (`1K`), or Mip 3 (`512`). The engine never streams `4K MIP0` (`_hd.dds`) for these distant tanks, eliminating massive VRAM bloat and PCIe bus thrashing during 30-player battles.
2. **Singleton ManagedTexture Sharing**:
   If an ally or enemy vehicle on the battlefield shares the exact same vehicle model or 3D style as the player, BigWorld's `TextureManager` accesses the shared singleton `ManagedTexture` instance already loaded in VRAM. It renders at zero additional VRAM cost.

---

### Trap 4: BigWorld PackedSection Binary XML (`b'EN\xa1b'`) Quirks
All `.xml` configuration files inside `.wotmod` packages must be encoded as BigWorld PackedSection binary XML:
- **Magic**: `0x62a14e45` Little-Endian (`b'EN\xa1b'`), Version byte `0x00`.
- **String Table**: Null-terminated, alphabetically sorted, ending with an extra `\x00`.
- **Data Types (`scripts/wot_common.py`)**:
  - `TYPE_SECTION = 0` (child container / hierarchy)
  - `TYPE_STRING = 1` (UTF-8 encoded string)
  - `TYPE_INT = 2` (variable length signed LE integer: 0 bytes if 0, 1 byte if $[-128, 127]$, 2 bytes if $[-32768, 32767]$, 4 bytes otherwise)
  - `TYPE_FLOAT = 3` (4 bytes IEEE-754 single-precision float per value)
  - `TYPE_BOOL = 4` (1 byte: `0x01` = True, empty/0 bytes = False)
  - `TYPE_BLOB = 5` (raw byte slice; e.g. base64-packed string)
- **The `"AUTO"` vs `"OFF"` Encoding Trap**:
  - Vanilla `res/engine_config.xml` stores `<Mode>AUTO</Mode>` as a 3-byte `TYPE_BLOB` (`b'\x01D\xce'`), which is base64-packed 4-character ASCII.
  - When overriding to `"OFF"`, do **NOT** use `TYPE_BLOB`. Encode it as `TYPE_STRING` with value `"OFF"`. The engine's `DataSection::readString()` reads `TYPE_STRING` directly and matches `strcmp(str, "OFF")`.

---

### Trap 5: `.wotmod` Archive Compression Requirement
- Every `.wotmod` archive is a standard zip file.
- **Rule**: All entries must be stored uncompressed with **`ZIP_STORED` (`compress_type = 0`)**.
- **Consequence**: If files are compressed with `ZIP_DEFLATED`, BigWorld VFS file mappers cannot memory-map raw DDS streams or binary XMLs. The engine either fails silently, reads corrupt headers, or crashes during asset streaming.

---

### Trap 6: Hardware Mipmath vs VRAM Clamping (Visual Differentiation)
When testing high-resolution textures, agents frequently look at 1080p or 768p viewport screenshots taken at normal third-person battle camera distance (~15 meters) and claim: *"The tank looks like 2K, the mod failed!"*
- **Hardware Mipmath Reality**:
  - At 15 meters on a 1280x768 viewport, a tank hull spans roughly 400x400 pixels on screen.
  - The GPU rasterizer calculates anisotropic footprint LOD:
    $$\lambda = \log_2\left(\max\left(\left\|\frac{\partial uv}{\partial x}\right\|, \left\|\frac{\partial uv}{\partial y}\right\|\right)\right)$$
  - Sampling a 4096 texel texture into 400 screen pixels mathematically dictates **Mip 2 or Mip 3** ($\approx \frac{4096}{2^3} = 512$ or $1024$).
- **How to Accurately Verify Mip 0**:
  1. **Zoom in close**: Move camera within 1 meter of the armor plate in battle replay or sniper mode. Mip 0 activates naturally.
  2. **Diagnostic Badges (`--mark`)**: Run `python scripts/build_mod.py --all --mark` to stamp color-coded badges directly into each mip level across all 28 `_AM` texture pairs in the 3-tank suite:
     - **Mip 0**: `4K MIP0` (Bright Green, `rgb(0, 230, 118)`)
     - **Mip 1**: `2K MIP1` (Yellow, `rgb(255, 214, 0)`)
     - **Mip 2**: `1K MIP2` (Red, `rgb(255, 59, 48)`)
     - **Mip 3**: `512 MIP3` (Purple, `rgb(213, 0, 249)`)

     **Badge Mapping Coverage**:
     - *Cruiser Mk. IV* (3 `_AM` pairs): Custom coordinates defined in `MIP_MARKER_REGIONS` (hull engine deck & fenders, turret side plates & roof, gun mantlet).
     - *Felice + RL_3DSt* (7 `_AM` pairs) & *E 50 Ausf. M + 3D styles* (18 `_AM` pairs): Uniformly covered by `DEFAULT_AM_MARKER_REGIONS` (8 rectangular flat-plate regions) — 28 `_AM` pairs total.
     - **Verification**: `python scripts/verify_mod.py --check-marks` decodes all 28 `_AM` pairs using `texconv.exe` and verifies Mip 0 green (>=50 px) and Mip 1 yellow (>=50 px) badges.
     - **Production Stripping**: To strip diagnostic badges later and ship clean upscaled textures, run `python scripts/build_mod.py --all` (without `--mark`).
  3. **Direct D3D11 SRV Query**: Query `ID3D11ShaderResourceView::GetResource()` and `GetDesc()` during `DrawIndexed` on slot `t8` (`_AM`) and `t9` (`_ANM`). It reports `Width = 4096, Height = 4096, MipLevels = 13, MostDetailedMip = 0`.

---

## 3. The 4K Multi-Tank & Selective Optimization Architecture

### Selective `_AM` + `_ANM` on Hull/Turret/Gun
The BigWorld engine's vehicle rendering pipeline in `PBS_tank.fx` binds material texture maps to distinct Direct3D 11 shader resource view (SRV) registers:
- `t8`: Diffuse Albedo & Specular (`_AM`)
- `t9`: Tangent Space Normal Vector (`_ANM`)
- `t10`: Gloss, Metalness & Camouflage Masks (`_GMM`)
- `t11`: Baked Ambient Occlusion (`_AO`)

#### Why Independent UV Sampling Enables Selective Scaling:
1. **Independent `TextureStreamingNode` Allocation**:  
   Inside the engine (`BW::TextureStreamable`), every map (`_AM`, `_ANM`, `_AO`, `_GMM`) is managed by its own streaming node. The streaming worker (`0x014c06b0`) independently computes `targetMipShift` and allocates GPU textures for each map without coupling.
2. **Perceptual Acuity Distribution**:  
   Over 90% of visual micro-detail—such as stamped factory numbers, armor rolled-plate grain, weld seams, rivets, bolt heads, scratch highlights, and camouflage edges—is carried exclusively by the **Albedo (`_AM`)** and **Normal (`_ANM`)** maps.
3. **Low-Frequency Map Saturation**:  
   Ambient Occlusion (`_AO`) and Gloss/Metalness (`_GMM`) are smoothly varying, low-frequency masks. Scaling `_AO` or `_GMM` from 1K/2K to 4K or 8K yields virtually zero perceptible visual difference while consuming massive VRAM and bandwidth. Chassis assemblies and track links are similarly small or repetitive tiling geometry.
4. **Footprint & Performance Savings**:  
   Selectively targeting `_AM` and `_ANM` on Hull, Turret, and Gun reduces overall mod archive size, VRAM footprint, and upscaling computation time by **~65–85%** compared to full-set 8K modding, eliminating all micro-stutters and memory thrashing.

---

### Uniform 4K Target Tiers
Across all vehicles in the suite, target resolutions are assigned to uniform geometric tiers:

| Component | Target Resolution | Upscale Factor | Notes |
|---|---|---|---|
| **Hulls** | `4096 x 4096` | $2\times$ | Standard square hull layout (Cruiser IV, Felice, E 50 M base, ChP21, Halloween) |
| **Square Turrets** | `4096 x 4096` | $2\times$ / **$4\times$** | E 50 M base, ChP21, and Halloween have vanilla `1024 x 1024` turrets ($4\times$ upscale to achieve full parity with hull resolution; note `BPXVI_3Dst` turret is rectangular `2048 x 1024` -> `4096 x 2048`) |
| **Rectangular Turrets** | `4096 x 2048` / `2048 x 4096` | $2\times$ | Preserves aspect ratios: Cruiser IV (`2048 x 4096`), Felice (`4096 x 2048`), Felice RL 3DSt (`4096 x 2048`), E 50 M BPXVI (`4096 x 2048`) |
| **Guns** | `2048 x 2048` / `2048 x 1024` | $2\times$ | Cruiser IV (`2048 x 2048`), Felice (`2048 x 2048`), E 50 M (`2048 x 1024`) |
| **Secondary Hull Sheets** | `4096 x 2048` / `2048 x 2048` | $2\times$ | E 50 M ChP21 hull 2 (`4096 x 2048`), Halloween hull 2 (`2048 x 2048`) |

---

### Critical `texture_detail_levels.xml` Pitfall & Directory Hierarchy

When engineering multi-tank streaming rules in `res/system/data/texture_detail_levels.xml`, two engine behaviors must be accounted for:

#### Pitfall 1: The Missing `italy` Nation Directory in Vanilla `misc.pkg`
In vanilla World of Tanks (`res/packages/misc.pkg`), the `<directory><path>vehicles</path>` section defines nation subdirectories:
```xml
<directory>
  <path>vehicles</path>
  <directory><path>american</path>...</directory>
  <directory><path>british</path>...</directory>
  <directory><path>german</path>...</directory>
  <directory><path>russian</path>...</directory>
  <!-- NOTE: Vanilla has american, british, chinese, czech, french, german, japan, poland, russian, sweden. No <directory><path>italy</path></directory> exists in vanilla! -->
</directory>
```
If a mod attempts to add `<path>It35_Felice</path>` under a nonexistent `italy` node, the rule is silently dropped. The mod builder (`wot_common.py` / `build_mod.py`) must check for `<path>italy</path>` and dynamically create it under `vehicles` before appending Italian tank rules.

#### Pitfall 2: Recursive Subdirectory Traversal for 3D Styles
The engine's `DetailLevelManager` parses texture paths relative to the vehicle's base path and matches rules recursively:
- Placing rules on `<path>It35_Felice</path>` automatically matches textures inside `_skins/It35_Felice_RL_3DSt/`.
- Placing rules on `<path>G73_E50_Ausf_M</path>` automatically matches textures inside `_skin/G73_E50_Ausf_M_3DSt_ChP21/`, `_skin/G73_E50_Ausf_M_BPXVI_3Dst/`, and `_skin/Halloween_3Dst/`.
- Mandatory exclusions (`_HangarShadowMap.dds$` and `_ID.dds$`) with `allowSplit=False` remain effective across all sub-skin directories.

---

### 5-Archive `.wotmod` Architecture & Inventory

The suite outputs 5 distinct `.wotmod` archives (56 tank texture pairs / 112 split DDS files + 12 unsplit camo DDS files = 124 DDS files total):

```
mods/2.4.2.0/
  ├── zzz_tank_4k_streaming.wotmod  # Shared runtime config (21,661 bytes, 3 tanks registered; loads after zz_eu_*)
  ├── cruiser_iv_4k.wotmod          # Cruiser Mk. IV (6 pairs / 12 DDS, clean unmarked)
  ├── felice_4k.wotmod              # Felice + RL 3DSt (14 pairs / 28 DDS, clean unmarked)
  ├── e50m_4k.wotmod                # E 50 M + 3 styles (36 pairs / 72 DDS, clean unmarked)
  └── camos_4k.wotmod               # 12 seamless unsplit full-mip DDS camos
```

#### Verified Checksums & File Specifications
All archives are encoded with `ZIP_STORED` (uncompressed), include `meta.xml` (`version="1.1.0"`), and are synchronized 1:1 between `MOD/` and `<client>/mods/2.4.2.0/`:

| Package | Contents | Size (bytes) | SHA256 Checksum |
|---|---|---|---|
| `zzz_tank_4k_streaming.wotmod` | 3 Packed Binary XMLs (merged `zz_eu_visual_optimizations`) + `meta.xml` | `21,661` | `67101a187e9320e55bd664f5373a1a471a41417a27eac4c433a61eaec8fe649d` |
| `cruiser_iv_4k.wotmod` | 6 pairs (12 DDS) + `meta.xml`, clean unmarked | `58,724,829` | `f67f9280eabef77927c85dd7a546efdc53505e66fa1608a3d3c3bb327c580a87` |
| `felice_4k.wotmod` | 14 pairs (28 DDS) + `meta.xml`, clean unmarked | `134,228,233` | `d9cebe4d5c15060a14c0720a1c9e6f7bdadca9026d6a4d9192c4be1f0e5fa21d` |
| `e50m_4k.wotmod` | 36 pairs (72 DDS) + `meta.xml`, clean unmarked | `329,981,574` | `40614739f2a568bd744bf894f4863c3a5b28cb3dd7a8f07394d40b966f950d3e` |
| `camos_4k.wotmod` | 12 seamless unsplit full-mip DDS + `meta.xml` | `134,221,996` | `aca9327b678db6be63299468fabd6bd71294c3435a1b283e9d70b6b669a8f1eb` |

---

## 4. Step-by-Step Recipe to Mod Any Tank (4K & 8K)

Follow this verified procedure to add any vehicle to the mod suite:

```
Multi-Tank Mod Architecture:
  ├── mods/<version>/zzz_tank_4k_streaming.wotmod (Shared engine precache OFF + merged XML rules; loads after zz_eu_*)
  └── mods/<version>/<tank>_4k.wotmod             (Paired Split-HD DDS textures for target vehicle)
```

### Step 1: Extract Vanilla HD Textures
Locate the vehicle packages in `<WoT_Dir>\res\packages\`:
- `vehicles_level_<tier>_hd*.pkg`: Contains vanilla `_hd.dds` textures.
Extract the target `_AM` (Albedo) and `_ANM` (Tangent Normal) files for Hull, Turret, and Gun.

### Step 2: AI Upscale & Channel Processing
1. **Albedo (`_AM`)**: Upscale RGB with `ultrasharp-4x` (fallback `realesrgan-x4plus`). If camouflage or transparency alpha is present (`min(alpha) < 250`), upscale alpha channel with `4xLSDIRCompactC3`.
2. **Tangent Normal (`_ANM`)**: Pack NormalX (Alpha) and NormalY (Green) into RGB (`[A, G, 0]`, `RG0` format). Upscale with `4x-Normal-RG0-DXT5nm` (fallback `realesr-animevideov3` / `-x2` for $2\times$). Post-process via `_normalize_dxt5nm` to guarantee unit vector length and zero Blue while preserving Red (`_ANM.r`) cutout masks, and repack into RGBA (`[R, G, 0, A]`).

### Step 3: DDS Generation and Split-HD Partitioning
Encode full mipmapped DDS via `texconv.exe`, then split into `_hd.dds` (Mip 0 only, `dwMipMapCount=1`) and `.dds` (Mips 1..N, half dimensions, full mip chain). Strict $2\times$ dimension parity between `_hd.dds` and `.dds` is required.

### Step 4: Register Vehicle in `wot_common.py`
Add the vehicle specification to `TANK_SPECS`:
```python
TANK_SPECS["new_tank"] = {
    "wotmod": "new_tank_4k.wotmod",
    "nation": "<nation>",
    "vehicle_dir": "<vehicle_dir>",
    "textures": [
        ("<rel_base_no_ext>", "<pkg_name>", vanilla_w, vanilla_h, target_w, target_h, "DXT1"|"DXT5", "AM"|"ANM"),
    ],
}
```

### Step 5: Build and Verify
Run the unified build pipeline:
```powershell
python scripts/build_mod.py --all --tank new_tank
python scripts/verify_mod.py --tank new_tank
```

---

## 5. Repository Layout & Tooling Reference

- **`scripts/wot_common.py`**: Shared definitions and codecs:
  - Canonical `TANK_SPECS` dictionary defining all texture pairs, source packages, vanilla/target dimensions, and formats.
  - BigWorld `PackedSection` binary XML codec (`BWNode`, `decode_packed_xml`, `encode_packed_xml`).
  - DDS binary math and header generation (`build_dds_header`, `parse_dds_header`, `calc_total_dds_size`).
  - Uncompressed package writer (`write_wotmod_stored`, `ZIP_STORED`).
- **`scripts/build_mod.py`**: Unified multi-tank builder:
  - Supported flags: `--all`, `--streaming`, `--textures`, `--tank {all,cruiser_iv,felice,e50m,camos}`, `--profile {enthusiast,midrange}`, `--am-model`, `--anm-model`, `--gpu-id`, `--mark`, `--no-ai`, `--rebuild-cache`, `--no-sync` (game dir overridable via `WOT_GAME_DIR`).
  - Cache lookup: Uses model-keyed cache `{base}_{model}_{w}x{h}.png` (with legacy `{base}_{w}x{h}.png` fallback for default models).
  - Automatically cleans legacy archives (`cruiser_iv_8k_textures.wotmod`, `z_cruiser_iv_8k_streaming.wotmod`, `z_tank_4k_streaming.wotmod`).
- **`scripts/verify_mod.py`**: Comprehensive verification suite:
  - Validates `preferences.xml` (`TEXTURE_QUALITY=0`).
  - Validates `zzz_tank_4k_streaming.wotmod` (`ZIP_STORED`, `Mode='OFF'`, `flatteningFactor=4`, `minScale` absent, `enthusiast` default `nolimits=8192` / `textures/tanks=4096`, `midrange` `nolimits=4100` / `textures/tanks=2000`, rules for all 3 vehicles).
  - Validates texture `.wotmod` packages (`ZIP_STORED`, strict `HD == 2 * SD`, exact byte lengths).
  - Validates stamped MIP resolution badges with `--check-marks` (verifies Mip 0 green >= 50 px and Mip 1 yellow >= 50 px across all 28 `_AM` texture pairs).
  - Verifies SHA256 sync against the game client and absence of legacy files.
- **`scratch/frida_re2_final_natural.py`**: Frida dynamic instrumentation hook verifying runtime D3D11 SRV slot bindings (`t8`, `t9`), mip levels, and texture dimensions during live gameplay. **Caution:** Frida scripts in `scratch/` are for offline replays only and must not ship.
