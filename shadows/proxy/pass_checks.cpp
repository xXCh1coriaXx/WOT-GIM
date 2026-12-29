#include "pass_checks.h"

namespace pass_checks {

namespace {

bool KeepsStencil(const D3D11_DEPTH_STENCILOP_DESC& face) {
    return face.StencilFailOp == D3D11_STENCIL_OP_KEEP && face.StencilDepthFailOp == D3D11_STENCIL_OP_KEEP &&
           face.StencilPassOp == D3D11_STENCIL_OP_KEEP;
}

bool CoversTarget(ID3D11DeviceContext* ctx, const D3D11_TEXTURE2D_DESC& desc) {
    D3D11_VIEWPORT view[D3D11_VIEWPORT_AND_SCISSORRECT_OBJECT_COUNT_PER_PIPELINE];
    UINT count = D3D11_VIEWPORT_AND_SCISSORRECT_OBJECT_COUNT_PER_PIPELINE;
    ctx->RSGetViewports(&count, view);
    if (!count || view[0].TopLeftX != 0 || view[0].TopLeftY != 0 || view[0].Width != static_cast<float>(desc.Width) ||
        view[0].Height != static_cast<float>(desc.Height)) {
        return false;
    }
    ID3D11RasterizerState* state = nullptr;
    ctx->RSGetState(&state);
    if (!state) return true;
    D3D11_RASTERIZER_DESC d;
    state->GetDesc(&d);
    state->Release();
    return !d.ScissorEnable;
}

}  // namespace

void SafeRelease(IUnknown* object) {
    if (object) object->Release();
}

ID3D11Resource* ResourceOf(ID3D11View* view) {
    ID3D11Resource* resource = nullptr;
    if (view) {
        view->GetResource(&resource);
        if (resource) resource->Release();  // the view keeps it
    }
    return resource;
}

ID3D11Resource* Input(ID3D11DeviceContext* ctx, UINT slot) {
    ID3D11ShaderResourceView* view = nullptr;
    ctx->PSGetShaderResources(slot, 1, &view);
    ID3D11Resource* resource = ResourceOf(view);
    SafeRelease(view);  // still bound
    return resource;
}

bool Followable(ID3D11Resource* resource, D3D11_TEXTURE2D_DESC* desc, bool allowUav) {
    D3D11_RESOURCE_DIMENSION dimension;
    resource->GetType(&dimension);
    if (dimension != D3D11_RESOURCE_DIMENSION_TEXTURE2D) return false;
    static_cast<ID3D11Texture2D*>(resource)->GetDesc(desc);
    return desc->MipLevels == 1 && desc->ArraySize == 1 && desc->SampleDesc.Count == 1 &&
           desc->Usage == D3D11_USAGE_DEFAULT && !desc->CPUAccessFlags && !desc->MiscFlags &&
           (allowUav || !(desc->BindFlags & D3D11_BIND_UNORDERED_ACCESS));
}

bool DepthAllows(ID3D11DeviceContext* ctx, bool overlay) {
    ID3D11DepthStencilView* view = nullptr;
    ctx->OMGetRenderTargets(0, nullptr, &view);
    if (!view) return true;
    view->Release();
    ID3D11DepthStencilState* state = nullptr;
    UINT ref;
    ctx->OMGetDepthStencilState(&state, &ref);
    if (!state) return false;
    D3D11_DEPTH_STENCIL_DESC d;
    state->GetDesc(&d);
    state->Release();
    if (!overlay) return !d.DepthEnable && !d.StencilEnable;
    return (!d.DepthEnable || d.DepthWriteMask == D3D11_DEPTH_WRITE_MASK_ZERO) &&
           (!d.StencilEnable || (KeepsStencil(d.FrontFace) && KeepsStencil(d.BackFace)));
}

bool BlendAllows(ID3D11DeviceContext* ctx, bool overlay) {
    ID3D11BlendState* state = nullptr;
    FLOAT factor[4];
    UINT sampleMask;
    ctx->OMGetBlendState(&state, factor, &sampleMask);
    if (!state) return !overlay && sampleMask == 0xffffffff;
    D3D11_BLEND_DESC d;
    state->GetDesc(&d);
    state->Release();
    const D3D11_RENDER_TARGET_BLEND_DESC& t = d.RenderTarget[0];
    if (d.AlphaToCoverageEnable) return false;
    if (!overlay) return !t.BlendEnable && t.RenderTargetWriteMask == D3D11_COLOR_WRITE_ENABLE_ALL && sampleMask == 0xffffffff;
    const bool alphaKept = !(t.RenderTargetWriteMask & D3D11_COLOR_WRITE_ENABLE_ALPHA) ||
                           (t.DestBlendAlpha == D3D11_BLEND_INV_SRC_ALPHA && t.BlendOpAlpha == D3D11_BLEND_OP_ADD);
    return t.BlendEnable && t.SrcBlend == D3D11_BLEND_SRC_ALPHA && t.DestBlend == D3D11_BLEND_INV_SRC_ALPHA &&
           t.BlendOp == D3D11_BLEND_OP_ADD && alphaKept;
}

bool Replaces(ID3D11DeviceContext* ctx, ID3D11Resource* target, DXGI_FORMAT format, bool allowUav) {
    D3D11_TEXTURE2D_DESC desc;
    return Followable(target, &desc, allowUav) && (format == DXGI_FORMAT_UNKNOWN || desc.Format == format) && CoversTarget(ctx, desc) &&
           BlendAllows(ctx, false) && DepthAllows(ctx, false);
}

bool EnginePredicates(ID3D11DeviceContext* ctx) {
    ID3D11Predicate* predicate = nullptr;
    WINBOOL value;
    ctx->GetPredication(&predicate, &value);
    SafeRelease(predicate);
    return predicate != nullptr;
}

}  // namespace pass_checks
