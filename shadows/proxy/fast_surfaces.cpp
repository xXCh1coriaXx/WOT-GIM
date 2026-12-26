#include "fast_surfaces.h"

#include "config.h"
#include "fast_surfaces_dxbc.h"
#include "shader_override.h"

namespace fast_surfaces {

namespace {

struct Replacement {
    uint64_t hash;
    const char* name;
    shader_override::Code code;
};

const Replacement kReplacements[] = {
    {0x9bcb2f42f32b727full, "ground", PROXY_SHADER(kFastGround)},  // terrain2_5_adaptive_mesh #6
    {0x117006e6ac97a86eull, "wall", PROXY_SHADER(kFastWall)},  // PBS_tiled_atlas_global #2
    {0xc45e75b72b75e528ull, "leaf", PROXY_SHADER(kFastLeaves)},  // wg_spt_leaves #5
    {0xb437c06cd88977a4ull, "facing leaf", PROXY_SHADER(kFastLeaves)},  // wg_spt_facingleaves #5
};

}  // namespace

bool Replace(ID3D11Device* device, uint64_t hash, ID3D11PixelShader** shader) {
    for (const Replacement& r : kReplacements) {
        if (r.hash != hash) continue;
        ID3D11PixelShader* ours = nullptr;
        if (FAILED(shader_override::Create(device, &ID3D11Device::CreatePixelShader, r.code, &ours))) return false;
        (*shader)->Release();
        *shader = ours;
        ProxyLog(2, "Fast %s shader in use", r.name);
        return true;
    }
    return false;
}

}  // namespace fast_surfaces
