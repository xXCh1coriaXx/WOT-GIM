#include "water_planar.h"

#include "config.h"
#include "shader_override.h"
#include "water_planar_dxbc.h"

#include <algorithm>
#include <array>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <memory>
#include <vector>

namespace water_planar {
namespace {
namespace fs = std::filesystem;
constexpr UINT kTextureSize = 512;
constexpr UINT kMipCount = 10;
constexpr UINT kShadowSize = 8192;
constexpr float kWaterY = -8.0f;

template<class T> struct Com {
    T* value = nullptr;
    ~Com() { reset(); }
    void reset() { if (value) value->Release(); value = nullptr; }
    T** put() { reset(); return &value; }
    T* operator->() const { return value; }
};

struct Batch { UINT index, count, base, first, instances, texture, cutout; };
struct Material { UINT texture, cutout, first, unused; };
struct Lighting {
    float sun[4], direct[4], ambient[4];
    float plane, mirror, nearZ, unused;
    float axes[12];
};
struct MergeConstants { float gain[4]; float plane, padding[3]; };
struct CullDimensions { UINT width,height,batchCount; float plane; };
struct GpuBuffer {
    Com<ID3D11Buffer> buffer;
    Com<ID3D11ShaderResourceView> srv;
    Com<ID3D11UnorderedAccessView> uav;
};

bool CreateGpuBuffer(ID3D11Device* device, GpuBuffer& out, UINT bytes, UINT stride,
                     const void* input, bool read, bool write, bool indirect=false) {
    D3D11_BUFFER_DESC b={};
    b.ByteWidth=bytes;
    b.BindFlags=(read?D3D11_BIND_SHADER_RESOURCE:0) | (write?D3D11_BIND_UNORDERED_ACCESS:0);
    b.MiscFlags=(stride?D3D11_RESOURCE_MISC_BUFFER_STRUCTURED:D3D11_RESOURCE_MISC_BUFFER_ALLOW_RAW_VIEWS) |
        (indirect?D3D11_RESOURCE_MISC_DRAWINDIRECT_ARGS:0);
    b.StructureByteStride=stride;
    D3D11_SUBRESOURCE_DATA init={input,0,0};
    HRESULT hr=device->CreateBuffer(&b,input?&init:nullptr,out.buffer.put());
    if (FAILED(hr)) {
        ProxyLog(0,"Planar cull buffer: bytes %u stride %u args %d: 0x%08lx",bytes,stride,indirect,hr);
        return false;
    }
    const UINT elements=bytes/(stride?stride:4);
    if (read) {
        D3D11_SHADER_RESOURCE_VIEW_DESC srv={};
        srv.Format=stride?DXGI_FORMAT_UNKNOWN:DXGI_FORMAT_R32_TYPELESS;
        if (stride) {
            srv.ViewDimension=D3D11_SRV_DIMENSION_BUFFER;
            srv.Buffer.NumElements=elements;
        } else {
            srv.ViewDimension=D3D11_SRV_DIMENSION_BUFFEREX;
            srv.BufferEx.NumElements=elements;
            srv.BufferEx.Flags=D3D11_BUFFEREX_SRV_FLAG_RAW;
        }
        hr=device->CreateShaderResourceView(out.buffer.value,&srv,out.srv.put());
        if (FAILED(hr)) {
            ProxyLog(0,"Planar cull SRV: bytes %u stride %u: 0x%08lx",bytes,stride,hr);
            return false;
        }
    }
    if (write) {
        D3D11_UNORDERED_ACCESS_VIEW_DESC uav={};
        uav.Format=stride?DXGI_FORMAT_UNKNOWN:DXGI_FORMAT_R32_TYPELESS;
        uav.ViewDimension=D3D11_UAV_DIMENSION_BUFFER;
        uav.Buffer.NumElements=elements;
        uav.Buffer.Flags=stride?0:D3D11_BUFFER_UAV_FLAG_RAW;
        hr=device->CreateUnorderedAccessView(out.buffer.value,&uav,out.uav.put());
        if (FAILED(hr)) {
            ProxyLog(0,"Planar cull UAV: bytes %u stride %u: 0x%08lx",bytes,stride,hr);
            return false;
        }
    }
    return true;
}

struct GpuTimer {
    Com<ID3D11Query> disjoint, start, end;
    bool pending = false;
};

fs::path AssetRoot() {
    wchar_t path[32768];
    const DWORD n = GetEnvironmentVariableW(L"WOTGIM_LIVE_OAKS_PLANAR", path, DWORD(std::size(path)));
    return n && n < std::size(path) ? fs::path(path) : fs::path();
}

bool Read(const fs::path& path, size_t max, std::vector<char>& buffer) {
    std::ifstream in(path, std::ios::binary | std::ios::ate);
    if (!in) return false;
    const auto length = in.tellg();
    if (length <= 0 || uint64_t(length) > max) return false;
    buffer.resize(size_t(length));
    return bool(in.seekg(0).read(buffer.data(), length));
}

bool Buffer(ID3D11Device* device, const void* src, UINT size, UINT bind, Com<ID3D11Buffer>& out) {
    D3D11_BUFFER_DESC desc={};
    desc.ByteWidth=size;
    desc.BindFlags=bind;
    desc.Usage=D3D11_USAGE_IMMUTABLE;
    D3D11_SUBRESOURCE_DATA init={src,0,0};
    return SUCCEEDED(device->CreateBuffer(&desc,&init,out.put()));
}

bool Depth(ID3D11Device* device, UINT width, UINT height, bool sampled,
           Com<ID3D11Texture2D>& texture, Com<ID3D11DepthStencilView>& dsv) {
    D3D11_TEXTURE2D_DESC desc={};
    desc.Width=width; desc.Height=height;
    desc.ArraySize=desc.MipLevels=desc.SampleDesc.Count=1;
    desc.Format=sampled?DXGI_FORMAT_R32_TYPELESS:DXGI_FORMAT_D32_FLOAT;
    desc.BindFlags=D3D11_BIND_DEPTH_STENCIL | (sampled?D3D11_BIND_SHADER_RESOURCE:0);
    D3D11_DEPTH_STENCIL_VIEW_DESC view={};
    view.Format=DXGI_FORMAT_D32_FLOAT;
    view.ViewDimension=D3D11_DSV_DIMENSION_TEXTURE2D;
    return SUCCEEDED(device->CreateTexture2D(&desc,nullptr,texture.put())) &&
           SUCCEEDED(device->CreateDepthStencilView(texture.value,&view,dsv.put()));
}

bool MakeTimer(ID3D11Device* device, GpuTimer& timer) {
    D3D11_QUERY_DESC query={D3D11_QUERY_TIMESTAMP_DISJOINT,0};
    if (FAILED(device->CreateQuery(&query,timer.disjoint.put()))) return false;
    query.Query=D3D11_QUERY_TIMESTAMP;
    return SUCCEEDED(device->CreateQuery(&query,timer.start.put())) &&
           SUCCEEDED(device->CreateQuery(&query,timer.end.put()));
}

}  // namespace

struct Scene {
    ID3D11Device* device = nullptr;  // owned by the proxy
    Com<ID3D11DeviceContext> deferred;
    Com<ID3D11CommandList> commands;
    Com<ID3D11Buffer> vertices, indices, instances, lighting, shadowLighting, calibration;
    std::vector<std::unique_ptr<Com<ID3D11Buffer>>> materials;
    std::vector<Batch> batches;
    Com<ID3D11VertexShader> vs;
    Com<ID3D11PixelShader> opaque, cutout, shadowPs, merge;
    Com<ID3D11InputLayout> layout, indirectLayout;
    Com<ID3D11VertexShader> indirectVs;
    Com<ID3D11ComputeShader> demandCs,selectCs;
    GpuBuffer transformData,batchData,boundsData,screenRect,indirectArgs,visible;
    Com<ID3D11Buffer> cullDimensions;
    ID3D11ShaderResourceView* recordedDepth = nullptr;
    DXGI_FORMAT indexFormat = DXGI_FORMAT_R32_UINT;
    bool useCull = false;
    Com<ID3D11ShaderResourceView> albedo, shadow, mirror;
    Com<ID3D11RenderTargetView> colorTarget;
    Com<ID3D11DepthStencilView> depthTarget, shadowTarget;
    Com<ID3D11RasterizerState> raster;
    Com<ID3D11DepthStencilState> depthState;
    Com<ID3D11SamplerState> colorSampler, shadowSampler;
    ID3D11Buffer* recordedFrame = nullptr;
    ID3D11Buffer* recordedView = nullptr;
    UINT width = 0, height = 0;
    std::array<GpuTimer,4> timestamps;
    size_t timerIndex = 0;
    unsigned submitted = 0, measured = 0;
    double sumMs = 0;

    void DrawGeometry(ID3D11DeviceContext* ctx, bool shadowPass) {
        ID3D11Buffer* streams[]={vertices.value,instances.value};
        const UINT strides[]={20,64}, offsets[]={0,0};
        ctx->IASetVertexBuffers(0,2,streams,strides,offsets);
        ctx->IASetIndexBuffer(indices.value,indexFormat,0);
        ctx->IASetInputLayout(layout.value);
        ctx->IASetPrimitiveTopology(D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
        ctx->RSSetState(raster.value);
        ctx->OMSetDepthStencilState(depthState.value,0);
        const bool indirect=useCull && !shadowPass;
        if (indirect) {
            ID3D11ShaderResourceView* inputs[]={transformData.srv.value,visible.srv.value};
            ctx->VSSetShaderResources(2,2,inputs);
            ctx->IASetInputLayout(indirectLayout.value);
        }
        ctx->VSSetShader(indirect?indirectVs.value:vs.value,nullptr,0);
        ID3D11PixelShader* last = nullptr;
        ctx->PSSetShader(nullptr,nullptr,0);
        for (size_t j=0;j<batches.size();++j) {
            const Batch& b=batches[j];
            ID3D11PixelShader* shader=shadowPass?(b.cutout?shadowPs.value:nullptr)
                                               :(b.cutout?cutout.value:opaque.value);
            if (shader!=last) {
                ctx->PSSetShader(shader,nullptr,0);
                last=shader;
            }
            if (shader) ctx->PSSetConstantBuffers(1,1,&materials[j]->value);
            if (indirect) {
                ctx->VSSetConstantBuffers(1,1,&materials[j]->value);
                ctx->DrawIndexedInstancedIndirect(indirectArgs.buffer.value,UINT(j)*20);
            } else {
                ctx->DrawIndexedInstanced(b.count,b.instances,b.index,INT(b.base),b.first);
            }
        }
    }

    bool InitCull(const fs::path& path, UINT count) {
        if (GetEnvironmentVariableW(L"WOTGIM_PLANAR_FULL_RASTER",nullptr,0)>1) return false;
        std::vector<char> data;
        if (!Read(path/L"instances.bin",size_t(count)*64,data) || data.size()!=size_t(count)*64 ||
            !CreateGpuBuffer(device,transformData,count*64,64,data.data(),true,false)) return false;
        if (!Read(path/L"instance-aabbs.bin",size_t(count)*32,data) || data.size()!=size_t(count)*32 ||
            !CreateGpuBuffer(device,boundsData,count*32,32,data.data(),true,false)) return false;
        if (!CreateGpuBuffer(device,batchData,UINT(batches.size()*sizeof(Batch)),sizeof(Batch),batches.data(),true,false) ||
            !CreateGpuBuffer(device,screenRect,16,0,nullptr,true,true) ||
            !CreateGpuBuffer(device,indirectArgs,UINT(batches.size()*20),0,nullptr,false,true,true) ||
            !CreateGpuBuffer(device,visible,count*4,4,nullptr,true,true)) return false;
        if (FAILED(CREATE_PROXY_SHADER(device,CreateComputeShader,kWaterPlanarDemand,demandCs.put())) ||
            FAILED(CREATE_PROXY_SHADER(device,CreateComputeShader,kWaterPlanarSelect,selectCs.put())) ||
            FAILED(CREATE_PROXY_SHADER(device,CreateVertexShader,kWaterPlanarIndirectVs,indirectVs.put()))) return false;
        const D3D11_INPUT_ELEMENT_DESC elements[]={
            {"POSITION",0,DXGI_FORMAT_R32G32B32_FLOAT,0,0,D3D11_INPUT_PER_VERTEX_DATA,0},
            {"TEXCOORD",0,DXGI_FORMAT_R32G32_FLOAT,0,12,D3D11_INPUT_PER_VERTEX_DATA,0},
        };
        return SUCCEEDED(device->CreateInputLayout(elements,UINT(std::size(elements)),kWaterPlanarIndirectVs,
                                                    sizeof(kWaterPlanarIndirectVs),indirectLayout.put()));
    }

    void RecordCull(ID3D11DeviceContext* ctx, UINT w, UINT h, ID3D11Buffer* frame, ID3D11Buffer* view,
                    ID3D11ShaderResourceView* depth) {
        const UINT reset[4]={0xffffffff,0xffffffff,0,0};
        ctx->UpdateSubresource(screenRect.buffer.value,0,nullptr,reset,0,0);
        ctx->CSSetShader(demandCs.value,nullptr,0);
        ctx->CSSetShaderResources(2,1,&depth);
        ctx->CSSetUnorderedAccessViews(0,1,&screenRect.uav.value,nullptr);
        ctx->Dispatch((w+7)/8,(h+7)/8,1);
        ID3D11UnorderedAccessView* nullUav[3]={};
        ctx->CSSetUnorderedAccessViews(0,1,nullUav,nullptr);
        ID3D11ShaderResourceView* inputs[]={batchData.srv.value,boundsData.srv.value,screenRect.srv.value};
        ID3D11Buffer* constants[]={frame,view,cullDimensions.value};
        ID3D11UnorderedAccessView* outputs[]={indirectArgs.uav.value,visible.uav.value};
        ctx->CSSetShader(selectCs.value,nullptr,0);
        ctx->CSSetShaderResources(3,3,inputs);
        ctx->CSSetConstantBuffers(2,3,constants);
        ctx->CSSetUnorderedAccessViews(1,2,outputs,nullptr);
        ctx->Dispatch((UINT(batches.size())+63)/64,1,1);
        ctx->CSSetUnorderedAccessViews(0,3,nullUav,nullptr);
    }

    bool Init(ID3D11Device* dev, ID3D11DeviceContext* immediate, const fs::path& path) {
        device=dev;
        if (FAILED(dev->CreateDeferredContext(0,deferred.put()))) return false;
        std::vector<char> data;
        auto load=[&](const wchar_t* name, size_t limit, UINT stride, UINT bind, Com<ID3D11Buffer>& out, UINT& count) {
            if (!Read(path/name,limit,data) || data.size()%stride) return false;
            count=UINT(data.size()/stride);
            return Buffer(dev,data.data(),UINT(data.size()),bind,out);
        };
        UINT nv=0,ni=0,nt=0;
        std::error_code indexError;
        const bool compact=fs::is_regular_file(path/L"indices16.bin",indexError);
        indexFormat=compact?DXGI_FORMAT_R16_UINT:DXGI_FORMAT_R32_UINT;
        if (!load(L"vertices.bin",192ull<<20,20,D3D11_BIND_VERTEX_BUFFER,vertices,nv) ||
            !load(compact?L"indices16.bin":L"indices.bin",32ull<<20,compact?2:4,D3D11_BIND_INDEX_BUFFER,indices,ni) ||
            !load(L"instances.bin",8ull<<20,64,D3D11_BIND_VERTEX_BUFFER,instances,nt)) return false;

        if (!Read(path/L"textures.bin",384ull<<20,data)) return false;
        const UINT sliceBytes=kTextureSize*kTextureSize*4;
        if (data.size()%sliceBytes) return false;
        const UINT layers=UINT(data.size()/sliceBytes);
        D3D11_TEXTURE2D_DESC desc={};
        desc.Width=desc.Height=kTextureSize;
        desc.ArraySize=layers;
        desc.MipLevels=kMipCount;
        desc.SampleDesc.Count=1;
        desc.Format=DXGI_FORMAT_R8G8B8A8_UNORM_SRGB;
        desc.BindFlags=D3D11_BIND_SHADER_RESOURCE|D3D11_BIND_RENDER_TARGET;
        desc.MiscFlags=D3D11_RESOURCE_MISC_GENERATE_MIPS;
        Com<ID3D11Texture2D> texture;
        if (FAILED(dev->CreateTexture2D(&desc,nullptr,texture.put())) ||
            FAILED(dev->CreateShaderResourceView(texture.value,nullptr,albedo.put()))) return false;
        for (UINT i=0;i<layers;++i)
            immediate->UpdateSubresource(texture.value,D3D11CalcSubresource(0,i,kMipCount),nullptr,
                                         data.data()+size_t(i)*sliceBytes,kTextureSize*4,0);
        immediate->GenerateMips(albedo.value);
        std::vector<char>().swap(data);

        std::ifstream batchFile(path/L"batches.txt");
        for (Batch b; batchFile>>b.index>>b.count>>b.base>>b.first>>b.instances>>b.texture>>b.cutout;) {
            if (batches.size()>=2048 || b.count==0 || b.count%3 || b.base>=nv || b.texture>=layers ||
                uint64_t(b.first)+b.instances>nt || uint64_t(b.index)+b.count>ni || b.cutout>1) return false;
            auto constant=std::make_unique<Com<ID3D11Buffer>>();
            Material m={b.texture,b.cutout,b.first,0};
            if (!Buffer(dev,&m,sizeof(m),D3D11_BIND_CONSTANT_BUFFER,*constant)) return false;
            batches.push_back(b);
            materials.push_back(std::move(constant));
        }
        if (!batchFile.eof() || batches.empty()) return false;
        if (FAILED(CREATE_PROXY_SHADER(dev,CreateVertexShader,kWaterPlanarVs,vs.put())) ||
            FAILED(CREATE_PROXY_SHADER(dev,CreatePixelShader,kWaterPlanarOpaque,opaque.put())) ||
            FAILED(CREATE_PROXY_SHADER(dev,CreatePixelShader,kWaterPlanarCutout,cutout.put())) ||
            FAILED(CREATE_PROXY_SHADER(dev,CreatePixelShader,kWaterPlanarShadow,shadowPs.put())) ||
            FAILED(CREATE_PROXY_SHADER(dev,CreatePixelShader,kWaterPlanarMerge,merge.put()))) return false;
        const D3D11_INPUT_ELEMENT_DESC elements[]={
            {"POSITION",0,DXGI_FORMAT_R32G32B32_FLOAT,0,0,D3D11_INPUT_PER_VERTEX_DATA,0},
            {"TEXCOORD",0,DXGI_FORMAT_R32G32_FLOAT,0,12,D3D11_INPUT_PER_VERTEX_DATA,0},
            {"INSTANCE",0,DXGI_FORMAT_R32G32B32A32_FLOAT,1,0,D3D11_INPUT_PER_INSTANCE_DATA,1},
            {"INSTANCE",1,DXGI_FORMAT_R32G32B32A32_FLOAT,1,16,D3D11_INPUT_PER_INSTANCE_DATA,1},
            {"INSTANCE",2,DXGI_FORMAT_R32G32B32A32_FLOAT,1,32,D3D11_INPUT_PER_INSTANCE_DATA,1},
            {"INSTANCE",3,DXGI_FORMAT_R32G32B32A32_FLOAT,1,48,D3D11_INPUT_PER_INSTANCE_DATA,1},
        };
        if (FAILED(dev->CreateInputLayout(elements,UINT(std::size(elements)),kWaterPlanarVs,
                                          sizeof(kWaterPlanarVs),layout.put()))) return false;
        D3D11_RASTERIZER_DESC rs={};
        rs.FillMode=D3D11_FILL_SOLID; rs.CullMode=D3D11_CULL_NONE; rs.DepthClipEnable=TRUE;
        D3D11_DEPTH_STENCIL_DESC ds={};
        ds.DepthEnable=TRUE; ds.DepthFunc=D3D11_COMPARISON_LESS; ds.DepthWriteMask=D3D11_DEPTH_WRITE_MASK_ALL;
        if (FAILED(dev->CreateRasterizerState(&rs,raster.put())) ||
            FAILED(dev->CreateDepthStencilState(&ds,depthState.put()))) return false;
        D3D11_SAMPLER_DESC samp={};
        samp.AddressU=samp.AddressV=samp.AddressW=D3D11_TEXTURE_ADDRESS_WRAP;
        samp.Filter=D3D11_FILTER_ANISOTROPIC; samp.MaxAnisotropy=8; samp.MaxLOD=D3D11_FLOAT32_MAX;
        if (FAILED(dev->CreateSamplerState(&samp,colorSampler.put()))) return false;
        samp={};
        samp.AddressU=samp.AddressV=samp.AddressW=D3D11_TEXTURE_ADDRESS_BORDER;
        samp.Filter=D3D11_FILTER_COMPARISON_MIN_MAG_LINEAR_MIP_POINT;
        samp.ComparisonFunc=D3D11_COMPARISON_LESS_EQUAL; samp.MaxLOD=D3D11_FLOAT32_MAX;
        std::fill_n(samp.BorderColor,4,1.0f);
        if (FAILED(dev->CreateSamplerState(&samp,shadowSampler.put()))) return false;

        // Both light and calibration come from the isolated Live Oaks fixture.
        // Geometry uses the current replay's frame and view buffers.
        Lighting light={};
        if (!Read(path/L"live-oaks-light.bin",sizeof(light),data) || data.size()!=sizeof(light)) return false;
        memcpy(&light,data.data(),sizeof(light));
        light.plane=kWaterY; light.mirror=1; light.nearZ=.1f;
        const MergeConstants scale={{4.9f,5.05f,5.99f,0},kWaterY,{}};
        if (!Buffer(dev,&light,sizeof(light),D3D11_BIND_CONSTANT_BUFFER,lighting) ||
            !Buffer(dev,&scale,sizeof(scale),D3D11_BIND_CONSTANT_BUFFER,calibration)) return false;
        light.mirror=2;
        if (!Buffer(dev,&light,sizeof(light),D3D11_BIND_CONSTANT_BUFFER,shadowLighting)) return false;
        Com<ID3D11Texture2D> shadowTexture;
        if (!Depth(dev,kShadowSize,kShadowSize,true,shadowTexture,shadowTarget)) return false;
        D3D11_SHADER_RESOURCE_VIEW_DESC srv={};
        srv.Format=DXGI_FORMAT_R32_FLOAT; srv.ViewDimension=D3D11_SRV_DIMENSION_TEXTURE2D;
        srv.Texture2D.MipLevels=1;
        if (FAILED(dev->CreateShaderResourceView(shadowTexture.value,&srv,shadow.put()))) return false;
        auto* ctx=deferred.value;
        ctx->ClearDepthStencilView(shadowTarget.value,D3D11_CLEAR_DEPTH,1,0);
        ctx->OMSetRenderTargets(0,nullptr,shadowTarget.value);
        const D3D11_VIEWPORT vp={0,0,kShadowSize,kShadowSize,0,1};
        ctx->RSSetViewports(1,&vp);
        ctx->VSSetConstantBuffers(0,1,&shadowLighting.value);
        ctx->PSSetShaderResources(0,1,&albedo.value);
        ctx->PSSetSamplers(0,1,&colorSampler.value);
        DrawGeometry(ctx,true);
        Com<ID3D11CommandList> draw;
        if (FAILED(ctx->FinishCommandList(FALSE,draw.put()))) return false;
        immediate->ExecuteCommandList(draw.value,TRUE);
        useCull=InitCull(path,nt);
        ProxyLog(0,"Live Oaks planar: %s",useCull?"GPU water demand and instance culling":"full raster control");
        for (auto& timer:timestamps) MakeTimer(dev,timer);
        ProxyLog(0,"Live Oaks planar: loaded %zu batches and cached static shadow map",batches.size());
        return true;
    }

    bool Record(UINT w, UINT h, ID3D11Buffer* frame, ID3D11Buffer* view, ID3D11ShaderResourceView* depth) {
        if (w!=width || h!=height || !colorTarget.value) {
            commands.reset(); mirror.reset(); colorTarget.reset(); depthTarget.reset();
            Com<ID3D11Texture2D> color, depth;
            D3D11_TEXTURE2D_DESC d={};
            d.Width=w*2; d.Height=h*2;
            d.MipLevels=d.ArraySize=d.SampleDesc.Count=1;
            d.Format=DXGI_FORMAT_R16G16B16A16_FLOAT;
            d.BindFlags=D3D11_BIND_SHADER_RESOURCE|D3D11_BIND_RENDER_TARGET;
            if (FAILED(device->CreateTexture2D(&d,nullptr,color.put())) ||
                FAILED(device->CreateRenderTargetView(color.value,nullptr,colorTarget.put())) ||
                FAILED(device->CreateShaderResourceView(color.value,nullptr,mirror.put())) ||
                !Depth(device,w*2,h*2,false,depth,depthTarget)) return false;
            width=w; height=h;
            const CullDimensions size={w,h,UINT(batches.size()),kWaterY};
            if (demandCs.value && !Buffer(device,&size,sizeof(size),D3D11_BIND_CONSTANT_BUFFER,cullDimensions)) return false;
        }
        auto* ctx=deferred.value;
        const float zero[4]={};
        if (useCull) RecordCull(ctx,w,h,frame,view,depth);
        ctx->ClearRenderTargetView(colorTarget.value,zero);
        ctx->ClearDepthStencilView(depthTarget.value,D3D11_CLEAR_DEPTH,1,0);
        ctx->OMSetRenderTargets(1,&colorTarget.value,depthTarget.value);
        const D3D11_VIEWPORT vp={0,0,float(w*2),float(h*2),0,1};
        ctx->RSSetViewports(1,&vp);
        ID3D11Buffer* frameView[]={frame,view};
        ctx->VSSetConstantBuffers(0,1,&lighting.value);
        ctx->VSSetConstantBuffers(2,2,frameView);
        ctx->PSSetConstantBuffers(0,1,&lighting.value);
        ctx->PSSetConstantBuffers(2,2,frameView);
        ID3D11ShaderResourceView* srvs[]={albedo.value,shadow.value};
        ID3D11SamplerState* samplers[]={colorSampler.value,shadowSampler.value};
        ctx->PSSetShaderResources(0,2,srvs);
        ctx->PSSetSamplers(0,2,samplers);
        DrawGeometry(ctx,false);
        if (FAILED(ctx->FinishCommandList(FALSE,commands.put()))) return false;
        recordedFrame=frame;
        recordedView=view;
        recordedDepth=depth;
        return true;
    }
};

bool Enabled() {
    static const bool enabled=!AssetRoot().empty();
    return enabled;
}

Scene* Create(ID3D11Device* device, ID3D11DeviceContext* immediate) {
    auto scene=std::make_unique<Scene>();
    if (scene->Init(device,immediate,AssetRoot())) return scene.release();
    ProxyLog(0,"Live Oaks planar: scene initialization failed");
    return nullptr;
}

void Destroy(Scene*& scene) { delete scene; scene=nullptr; }

bool Render(Scene& scene, ID3D11DeviceContext* immediate, UINT width, UINT height,
            ID3D11Buffer* frame, ID3D11Buffer* view, ID3D11ShaderResourceView* depth) {
    if (!depth || !width || !height || width>4096 || height>4096 || !frame || !view) return false;
    if (!scene.commands.value || width!=scene.width || height!=scene.height ||
        frame!=scene.recordedFrame || view!=scene.recordedView || depth!=scene.recordedDepth) {
        if (!scene.Record(width,height,frame,view,depth)) return false;
    }
    auto& timer=scene.timestamps[scene.timerIndex++%scene.timestamps.size()];
    constexpr UINT flags=D3D11_ASYNC_GETDATA_DONOTFLUSH;
    if (timer.pending) {
        D3D11_QUERY_DATA_TIMESTAMP_DISJOINT d={};
        UINT64 a=0,b=0;
        if (immediate->GetData(timer.disjoint.value,&d,sizeof(d),flags)==S_OK &&
            immediate->GetData(timer.start.value,&a,sizeof(a),flags)==S_OK &&
            immediate->GetData(timer.end.value,&b,sizeof(b),flags)==S_OK) {
            timer.pending=false;
            if (!d.Disjoint && d.Frequency && b>=a) {
                scene.sumMs+=1000.0*double(b-a)/double(d.Frequency);
                if (++scene.measured==120) {
                    ProxyLog(0,"Live Oaks planar mirror: %.3f ms mean over %u frames",scene.sumMs/scene.measured,scene.measured);
                    scene.measured=0; scene.sumMs=0;
                }
            }
        }
    }
    const bool time=timer.disjoint.value && timer.start.value && timer.end.value && !timer.pending;
    if (time) { immediate->Begin(timer.disjoint.value); immediate->End(timer.start.value); }
    immediate->ExecuteCommandList(scene.commands.value,TRUE);
    if (time) {
        immediate->End(timer.end.value);
        immediate->End(timer.disjoint.value);
        timer.pending=true;
    }
    if (++scene.submitted==1) ProxyLog(0,"Live Oaks planar: submitted first water mirror %ux%u",width*2,height*2);
    return true;
}

ID3D11ShaderResourceView* Mirror(Scene& scene) { return scene.mirror.value; }
ID3D11PixelShader* Merge(Scene& scene) { return scene.merge.value; }
ID3D11Buffer* Calibration(Scene& scene) { return scene.calibration.value; }

}  // namespace water_planar
