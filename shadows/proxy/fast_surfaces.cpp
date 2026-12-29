#include "fast_surfaces.h"

#include "config.h"
#include "fast_surfaces_dxbc.h"
#include "shader_override.h"
#include "shader_patches.h"
#include "tank_shadow_dxbc.h"

namespace fast_surfaces {

namespace {

struct Replacement {
    uint64_t hash;
    const char* name;
    shader_override::Code code;
    bool nvidiaOnly;  // not timed on another brand yet
};

const Replacement kReplacements[] = {
    {0x9bcb2f42f32b727full, "ground", PROXY_SHADER(kFastGround), false},  // terrain2_5_adaptive_mesh #6
    {0x117006e6ac97a86eull, "wall", PROXY_SHADER(kFastWall), false},  // PBS_tiled_atlas_global #2
    {0xc45e75b72b75e528ull, "leaf", PROXY_SHADER(kFastLeaves), false},  // wg_spt_leaves #5
    {0xb437c06cd88977a4ull, "facing leaf", PROXY_SHADER(kFastLeaves), false},  // wg_spt_facingleaves #5
    {0x36416086050dcb9eull, "leaf colour", PROXY_SHADER(kFastLeafColours), true},  // wg_spt_leaves #23
    {0xc7d8ea58909c1c85ull, "facing leaf colour", PROXY_SHADER(kFastFacingLeafColours), true},  // wg_spt_facingleaves #14
    {0x72a3ef887b52a50full, "smoke", PROXY_SHADER(kFastSmoke), true},  // resolve_oit #4
    {0xa0c9537b744c20d3ull, "tank shadow", PROXY_SHADER(kFastTankShadow), true},  // dynamic_shadows #7 of the mod package
};

// NVIDIA only, like the last ones above.
const shader_patch::Patch* const kPatches[] = {&shader_patch::kGroundTiles};

void Swap(ID3D11PixelShader** shader, ID3D11PixelShader* ours, const char* name) {
    (*shader)->Release();
    *shader = ours;
    ProxyLog(2, "Fast %s shader in use", name);
}

}  // namespace

void Replace(ID3D11Device* device, uint64_t hash, const void* code, SIZE_T size, ID3D11PixelShader** shader) {
    for (const shader_patch::Patch* p : kPatches) {
        if (p->hash != hash) continue;
        if (shader_override::CardVendor(device) != shader_override::kNvidia) return;
        if (ID3D11PixelShader* const ours = shader_patch::Create(device, *p, hash, code, size)) Swap(shader, ours, p->name);
        return;
    }
    for (const Replacement& r : kReplacements) {
        if (r.hash != hash) continue;
        if (r.nvidiaOnly && shader_override::CardVendor(device) != shader_override::kNvidia) return;
        ID3D11PixelShader* ours = nullptr;
        if (FAILED(shader_override::Create(device, &ID3D11Device::CreatePixelShader, r.code, &ours))) return;
        Swap(shader, ours, r.name);
        return;
    }
}

}  // namespace fast_surfaces
