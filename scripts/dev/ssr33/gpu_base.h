// SSR evaluation harness (D3D11, RX 9070 XT). Runs one trace + resolve pixel-shader pair over a sequence of
// exported fixtures (scripts/export.py), optionally chaining its own resolve output as the next frame's history,
// dumps the raw outputs and times each pass with GPU timestamps.
//
// ssr_eval <out_dir> <trace.{dxbc|hlsl}> <resolve.{dxbc|hlsl}> <reps> <chain 0|1> <fixture_dir>...
// Writes <out_dir>/<fixture>_hits.bin and _res.bin (RGBA16F rows), prints one JSON line per fixture.
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <d3d11.h>
#include <d3dcompiler.h>
#include <dxgi.h>
#include <algorithm>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <map>
#include <sstream>
#include <string>
#include <vector>

namespace fs = std::filesystem;

static void Check(HRESULT hr, const char* what) {
    if (FAILED(hr)) { std::fprintf(stderr, "FATAL %s 0x%08lx\n", what, (unsigned long)hr); std::exit(1); }
}

template <typename T> struct Ptr {
    T* p = nullptr;
    Ptr() = default;
    Ptr(const Ptr&) = delete;
    Ptr(Ptr&& o) noexcept : p(o.p) { o.p = nullptr; }
    Ptr& operator=(Ptr&& o) noexcept { if (this != &o) { reset(); p = o.p; o.p = nullptr; } return *this; }
    ~Ptr() { reset(); }
    void reset() { if (p) { p->Release(); p = nullptr; } }
    T** put() { reset(); return &p; }
    T* operator->() const { return p; }
    T* get() const { return p; }
};

static std::vector<char> ReadAll(const fs::path& path) {
    std::ifstream f(path, std::ios::binary);
    if (!f) { std::fprintf(stderr, "FATAL cannot open %s\n", path.string().c_str()); std::exit(1); }
    return std::vector<char>(std::istreambuf_iterator<char>(f), {});
}

static DXGI_FORMAT Format(const std::string& name, UINT* bpp) {
    if (name == "R32_UINT") { *bpp = 4; return DXGI_FORMAT_R32_UINT; }
    if (name == "R32_FLOAT") { *bpp = 4; return DXGI_FORMAT_R32_FLOAT; }
    if (name == "B8G8R8A8_UNORM") { *bpp = 4; return DXGI_FORMAT_B8G8R8A8_UNORM; }
    if (name == "R8G8B8A8_UNORM") { *bpp = 4; return DXGI_FORMAT_R8G8B8A8_UNORM; }
    if (name == "R11G11B10_FLOAT") { *bpp = 4; return DXGI_FORMAT_R11G11B10_FLOAT; }
    if (name == "R16G16B16A16_FLOAT") { *bpp = 8; return DXGI_FORMAT_R16G16B16A16_FLOAT; }
    std::fprintf(stderr, "FATAL format %s\n", name.c_str());
    std::exit(1);
}

struct Gpu {
    Ptr<ID3D11Device> dev;
    Ptr<ID3D11DeviceContext> ctx;
    Ptr<ID3D11VertexShader> vs;
    Ptr<ID3D11SamplerState> point, linear;
    Ptr<ID3D11PixelShader> skyPs;  // marks sky in stencil: the game's trace has a depth test that skips the sky
    Ptr<ID3D11DepthStencilState> markSky, skipSky;
    decltype(&D3DCompile) compile = nullptr;

    void Init() {
        Ptr<IDXGIFactory1> factory;
        Check(CreateDXGIFactory1(__uuidof(IDXGIFactory1), reinterpret_cast<void**>(factory.put())), "factory");
        Ptr<IDXGIAdapter1> adapter;
        for (UINT i = 0; factory->EnumAdapters1(i, adapter.put()) != DXGI_ERROR_NOT_FOUND; ++i) {
            DXGI_ADAPTER_DESC1 d = {};
            adapter->GetDesc1(&d);
            if (!(d.Flags & DXGI_ADAPTER_FLAG_SOFTWARE)) break;
        }
        D3D_FEATURE_LEVEL fl = D3D_FEATURE_LEVEL_11_0;
        Check(D3D11CreateDevice(std::getenv("SSR_WARP")?nullptr:adapter.get(), std::getenv("SSR_WARP")?D3D_DRIVER_TYPE_WARP:D3D_DRIVER_TYPE_UNKNOWN, nullptr, 0, &fl, 1, D3D11_SDK_VERSION,
                                dev.put(), nullptr, ctx.put()), "device");
        compile = reinterpret_cast<decltype(&D3DCompile)>(GetProcAddress(LoadLibraryA("d3dcompiler_47.dll"), "D3DCompile"));
        const char* src =
            "struct V{float4 p:SV_Position;float3 u:TEXCOORD0;float2 v:TEXCOORD1;};"
            "V main(uint i:SV_VertexID){V o;o.v=float2((i<<1)&2,i&2);o.p=float4(o.v*float2(2,-2)+float2(-1,1),0,1);o.u=0;return o;}";
        auto blob = Compile(src, std::strlen(src), "main", "vs_5_0", "vs");
        Check(dev->CreateVertexShader(blob.data(), blob.size(), nullptr, vs.put()), "vs");
        D3D11_SAMPLER_DESC s = {};
        s.AddressU = s.AddressV = s.AddressW = D3D11_TEXTURE_ADDRESS_CLAMP;
        s.MaxLOD = D3D11_FLOAT32_MAX;
        s.Filter = D3D11_FILTER_MIN_MAG_MIP_POINT;
        Check(dev->CreateSamplerState(&s, point.put()), "point");
        s.Filter = D3D11_FILTER_MIN_MAG_MIP_LINEAR;
        Check(dev->CreateSamplerState(&s, linear.put()), "linear");
        const char* sky =
            "Texture2D<float> d:register(t0);void main(float4 p:SV_Position){if(abs(d.Load(int3(p.xy,0)))<0.9999)discard;}";
        auto skyCode = Compile(sky, std::strlen(sky), "main", "ps_5_0", "sky");
        Check(dev->CreatePixelShader(skyCode.data(), skyCode.size(), nullptr, skyPs.put()), "sky");
        D3D11_DEPTH_STENCIL_DESC ds = {};
        ds.StencilEnable = TRUE;
        ds.StencilReadMask = ds.StencilWriteMask = 0xff;
        ds.FrontFace = {D3D11_STENCIL_OP_KEEP, D3D11_STENCIL_OP_KEEP, D3D11_STENCIL_OP_REPLACE, D3D11_COMPARISON_ALWAYS};
        ds.BackFace = ds.FrontFace;
        Check(dev->CreateDepthStencilState(&ds, markSky.put()), "markSky");
        ds.StencilWriteMask = 0;
        ds.FrontFace = {D3D11_STENCIL_OP_KEEP, D3D11_STENCIL_OP_KEEP, D3D11_STENCIL_OP_KEEP, D3D11_COMPARISON_NOT_EQUAL};
        ds.BackFace = ds.FrontFace;
        Check(dev->CreateDepthStencilState(&ds, skipSky.put()), "skipSky");
    }

    std::vector<char> Compile(const char* src, size_t len, const char* entry, const char* target, const char* name) {
        Ptr<ID3DBlob> code, err;
        if (FAILED(compile(src, len, name, nullptr, D3D_COMPILE_STANDARD_FILE_INCLUDE, entry, target,
                           D3DCOMPILE_OPTIMIZATION_LEVEL3, 0, code.put(), err.put()))) {
            std::fprintf(stderr, "FATAL compile %s: %s\n", name, err.get() ? (char*)err->GetBufferPointer() : "?");
            std::exit(1);
        }
        auto* b = static_cast<const char*>(code->GetBufferPointer());
        return std::vector<char>(b, b + code->GetBufferSize());
    }

    Ptr<ID3D11ComputeShader> LoadCs(const fs::path& path, const char* entry) {
        std::vector<char> src = ReadAll(path);
        auto code = Compile(src.data(), src.size(), entry, "cs_5_0", path.string().c_str());
        Ptr<ID3D11ComputeShader> cs;
        Check(dev->CreateComputeShader(code.data(), code.size(), nullptr, cs.put()), entry);
        return cs;
    }

    Ptr<ID3D11PixelShader> LoadPs(const fs::path& path) {
        std::vector<char> code = ReadAll(path);
        if (path.extension() == ".hlsl") code = Compile(code.data(), code.size(), "main", "ps_5_0", path.string().c_str());
        Ptr<ID3D11PixelShader> ps;
        Check(dev->CreatePixelShader(code.data(), code.size(), nullptr, ps.put()), path.string().c_str());
        return ps;
    }
};
