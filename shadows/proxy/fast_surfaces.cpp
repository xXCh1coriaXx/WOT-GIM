#include "fast_surfaces.h"

#include "config.h"
#include "fast_surfaces_dxbc.h"

namespace fast_surfaces {

bool Replace(ID3D11Device* device, uint64_t hash, ID3D11PixelShader** shader) {
    const bool ground = hash == 0x9bcb2f42f32b727full;  // terrain2_5_adaptive_mesh #6
    if (!ground && hash != 0x117006e6ac97a86eull) return false;  // PBS_tiled_atlas_global #2
    ID3D11PixelShader* ours = nullptr;
    const HRESULT hr = ground ? device->CreatePixelShader(kFastGround, sizeof(kFastGround), nullptr, &ours)
                              : device->CreatePixelShader(kFastWall, sizeof(kFastWall), nullptr, &ours);
    if (FAILED(hr)) return false;
    (*shader)->Release();
    *shader = ours;
    ProxyLog(2, "Fast %s shader in use", ground ? "ground" : "wall");
    return true;
}

}  // namespace fast_surfaces