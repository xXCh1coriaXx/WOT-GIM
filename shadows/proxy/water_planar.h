#pragma once

#include <d3d11.h>

namespace water_planar {

struct Scene;

// The asset root is set only by the Live Oaks replay test launcher. Ordinary
// game launches retain the existing SSR path without allocating these assets.
bool Enabled();
Scene* Create(ID3D11Device* device, ID3D11DeviceContext* immediate);
void Destroy(Scene*& scene);
bool Render(Scene& scene, ID3D11DeviceContext* immediate, UINT width, UINT height,
            ID3D11Buffer* frame, ID3D11Buffer* view, ID3D11ShaderResourceView* depth);
ID3D11ShaderResourceView* Mirror(Scene& scene);
ID3D11PixelShader* Merge(Scene& scene);
ID3D11Buffer* Calibration(Scene& scene);

}  // namespace water_planar
