// sss_bench <inputs folder> <baseline.hlsl> <variant.hlsl>...   GPU time and output difference of the replay
// contact shadow pass (shadows/proxy/shaders/main/own_tank_sss.hlsl) on inputs saved from the game.
//
// <inputs folder> holds one folder per frame, "NN_WxH", with hiz.bin (R32F), gb0.bin and gb1.bin (BGRA8),
// cb0.bin (the proxy's constants), cb1.bin (PerFrame) and cb2.bin (PerView), rows packed. A proxy build that
// saves them is a few lines at the start of Pass::Flush; it is not part of the released proxy.
// Each variant file is compiled with entries vs_replay, cs_replay_tiles, cs_dilate_2x2 and replay_main and drawn as
// own_tank_sss.cpp draws it: one rectangle for main/, one per block of 2x2 tiles for a file that sets REPLAY_BLOCKS.
#define NOMINMAX
#include "../bench_adapter.h"
#include <algorithm>
#include <cmath>
#include <d3d11.h>
#include <d3dcompiler.h>
#include <filesystem>
#include <fstream>
#include <string>
#include <vector>

#define CHECK(x)                                                              \
    do {                                                                      \
        HRESULT hr_ = (x);                                                    \
        if (FAILED(hr_)) {                                                    \
            printf("%s failed %08lx\n", #x, static_cast<unsigned long>(hr_)); \
            exit(2);                                                          \
        }                                                                     \
    } while (0)

namespace fs = std::filesystem;
using Bytes = std::vector<char>;

static ID3D11Device* d;
static ID3D11DeviceContext* c;

static Bytes Load(const fs::path& p) {
    std::ifstream f(p, std::ios::binary | std::ios::ate);
    if (!f) {
        printf("missing %s\n", p.string().c_str());
        exit(3);
    }
    Bytes b(static_cast<size_t>(f.tellg()));
    f.seekg(0);
    f.read(b.data(), static_cast<std::streamsize>(b.size()));
    return b;
}

static ID3DBlob* Compile(const fs::path& file, const char* entry, const char* profile, bool needed) {
    ID3DBlob *code = nullptr, *errors = nullptr;
    const HRESULT hr = D3DCompileFromFile(file.wstring().c_str(), nullptr, D3D_COMPILE_STANDARD_FILE_INCLUDE, entry, profile,
                                          D3DCOMPILE_OPTIMIZATION_LEVEL3, 0, &code, &errors);
    if (FAILED(hr) && needed) {
        printf("%s %s: %s\n", file.string().c_str(), entry, errors ? static_cast<const char*>(errors->GetBufferPointer()) : "?");
        exit(4);
    }
    return SUCCEEDED(hr) ? code : nullptr;
}

struct Variant {
    std::string name;
    ID3D11VertexShader* vs = nullptr;
    ID3D11PixelShader* ps = nullptr;
    ID3D11ComputeShader *tiles = nullptr, *dilate = nullptr;
    bool blocks = false;
};

static Variant Build(const fs::path& file) {
    Variant v;
    v.name = file.stem().string();
    std::ifstream source(file);
    for (std::string line; std::getline(source, line);) v.blocks |= line.rfind("#define REPLAY_BLOCKS", 0) == 0;
    ID3DBlob* b = Compile(file, "vs_replay", "vs_5_0", true);
    CHECK(d->CreateVertexShader(b->GetBufferPointer(), b->GetBufferSize(), nullptr, &v.vs));
    b = Compile(file, "replay_main", "ps_5_0", true);
    CHECK(d->CreatePixelShader(b->GetBufferPointer(), b->GetBufferSize(), nullptr, &v.ps));
    b = Compile(file, "cs_replay_tiles", "cs_5_0", true);
    CHECK(d->CreateComputeShader(b->GetBufferPointer(), b->GetBufferSize(), nullptr, &v.tiles));
    b = Compile(file, "cs_dilate_2x2", "cs_5_0", true);
    CHECK(d->CreateComputeShader(b->GetBufferPointer(), b->GetBufferSize(), nullptr, &v.dilate));
    return v;
}

struct Frame {
    UINT w = 0, h = 0, tilesX = 0, tilesY = 0;
    ID3D11ShaderResourceView* in[3] = {};  // hiz, gb0, gb1
    ID3D11Buffer* cbs[3] = {};
    ID3D11Buffer *boundsInit = nullptr, *bounds = nullptr;
    ID3D11ShaderResourceView *boundsSrv = nullptr, *rawSrv = nullptr, *near16Srv = nullptr, *near32Srv = nullptr;
    ID3D11UnorderedAccessView *boundsUav = nullptr, *rawUav = nullptr, *near16Uav = nullptr, *near32Uav = nullptr;
    ID3D11Texture2D *target = nullptr, *staging = nullptr;
    ID3D11RenderTargetView* rtv = nullptr;
};

static void Tile(UINT w, UINT h, ID3D11ShaderResourceView** srv, ID3D11UnorderedAccessView** uav) {
    D3D11_TEXTURE2D_DESC t = {w, h, 1, 1, DXGI_FORMAT_R16G16_UNORM, {1, 0}, D3D11_USAGE_DEFAULT,
                              D3D11_BIND_SHADER_RESOURCE | D3D11_BIND_UNORDERED_ACCESS};
    ID3D11Texture2D* tex;
    CHECK(d->CreateTexture2D(&t, nullptr, &tex));
    CHECK(d->CreateShaderResourceView(tex, nullptr, srv));
    CHECK(d->CreateUnorderedAccessView(tex, nullptr, uav));
}

static Frame Open(const fs::path& folder) {
    Frame f;
    const std::string name = folder.filename().string();
    if (sscanf(name.c_str(), "%*d_%ux%u", &f.w, &f.h) != 2) {
        printf("bad frame folder %s\n", name.c_str());
        exit(3);
    }
    f.tilesX = (f.w + 15) / 16;
    f.tilesY = (f.h + 15) / 16;
    const char* files[3] = {"hiz.bin", "gb0.bin", "gb1.bin"};
    for (int i = 0; i < 3; ++i) {
        const Bytes data = Load(folder / files[i]);
        if (data.size() != size_t(f.w) * f.h * 4) {
            printf("%s has the wrong size\n", files[i]);
            exit(3);
        }
        D3D11_TEXTURE2D_DESC t = {f.w, f.h, 1, 1, i == 0 ? DXGI_FORMAT_R32_FLOAT : DXGI_FORMAT_B8G8R8A8_UNORM, {1, 0},
                                  D3D11_USAGE_IMMUTABLE, D3D11_BIND_SHADER_RESOURCE};
        const D3D11_SUBRESOURCE_DATA init = {data.data(), f.w * 4, 0};
        ID3D11Texture2D* tex;
        CHECK(d->CreateTexture2D(&t, &init, &tex));
        CHECK(d->CreateShaderResourceView(tex, nullptr, &f.in[i]));
    }
    for (int i = 0; i < 3; ++i) {
        Bytes data = Load(folder / ("cb" + std::to_string(i) + ".bin"));
        data.resize((data.size() + 15) / 16 * 16);
        const D3D11_BUFFER_DESC bd = {static_cast<UINT>(data.size()), D3D11_USAGE_IMMUTABLE, D3D11_BIND_CONSTANT_BUFFER};
        const D3D11_SUBRESOURCE_DATA init = {data.data()};
        CHECK(d->CreateBuffer(&bd, &init, &f.cbs[i]));
    }
    // As Pass::EnsureReplayBuffers makes them.
    const UINT uints = f.tilesX * f.tilesY * 2 + 1;
    std::vector<uint32_t> empty(uints);
    for (UINT i = 0; i < f.tilesX * f.tilesY; ++i) empty[2 * i] = 0x7f7fffffu;
    D3D11_BUFFER_DESC bd = {uints * 4, D3D11_USAGE_IMMUTABLE, D3D11_BIND_SHADER_RESOURCE, 0,
                            D3D11_RESOURCE_MISC_BUFFER_ALLOW_RAW_VIEWS};
    const D3D11_SUBRESOURCE_DATA init = {empty.data()};
    CHECK(d->CreateBuffer(&bd, &init, &f.boundsInit));
    bd.Usage = D3D11_USAGE_DEFAULT;
    bd.BindFlags = D3D11_BIND_SHADER_RESOURCE | D3D11_BIND_UNORDERED_ACCESS;
    CHECK(d->CreateBuffer(&bd, nullptr, &f.bounds));
    D3D11_SHADER_RESOURCE_VIEW_DESC sv = {DXGI_FORMAT_R32_TYPELESS, D3D11_SRV_DIMENSION_BUFFEREX};
    sv.BufferEx.NumElements = uints;
    sv.BufferEx.Flags = D3D11_BUFFEREX_SRV_FLAG_RAW;
    CHECK(d->CreateShaderResourceView(f.bounds, &sv, &f.boundsSrv));
    D3D11_UNORDERED_ACCESS_VIEW_DESC uv = {DXGI_FORMAT_R32_TYPELESS, D3D11_UAV_DIMENSION_BUFFER};
    uv.Buffer.NumElements = uints;
    uv.Buffer.Flags = D3D11_BUFFER_UAV_FLAG_RAW;
    CHECK(d->CreateUnorderedAccessView(f.bounds, &uv, &f.boundsUav));
    Tile(f.tilesX, f.tilesY, &f.rawSrv, &f.rawUav);
    Tile(f.tilesX, f.tilesY, &f.near16Srv, &f.near16Uav);
    Tile((f.tilesX + 1) / 2, (f.tilesY + 1) / 2, &f.near32Srv, &f.near32Uav);
    D3D11_TEXTURE2D_DESC t = {f.w, f.h, 1, 1, DXGI_FORMAT_B8G8R8A8_UNORM, {1, 0}, D3D11_USAGE_DEFAULT, D3D11_BIND_RENDER_TARGET};
    CHECK(d->CreateTexture2D(&t, nullptr, &f.target));
    CHECK(d->CreateRenderTargetView(f.target, nullptr, &f.rtv));
    t.Usage = D3D11_USAGE_STAGING;
    t.BindFlags = 0;
    t.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
    CHECK(d->CreateTexture2D(&t, nullptr, &f.staging));
    return f;
}

static ID3D11Query* Query(D3D11_QUERY type) {
    const D3D11_QUERY_DESC desc = {type};
    ID3D11Query* q;
    CHECK(d->CreateQuery(&desc, &q));
    return q;
}

template <class T> static T Get(ID3D11Query* q) {
    T value{};
    HRESULT hr;
    while ((hr = c->GetData(q, &value, sizeof value, 0)) == S_FALSE) Sleep(0);
    CHECK(hr);
    return value;
}

// The pass as Pass::Flush runs it. `middle` gets the time between the compute part and the draw.
static void Run(const Frame& f, const Variant& v, ID3D11Query* middle) {
    ID3D11ShaderResourceView* none[6] = {};
    ID3D11UnorderedAccessView* noUav[2] = {};
    const UINT keep[2] = {~0u, ~0u};
    c->PSSetShaderResources(3, 3, none);
    c->VSSetShaderResources(3, 1, none);
    c->CopyResource(f.bounds, f.boundsInit);
    c->CSSetShader(v.tiles, nullptr, 0);
    c->CSSetConstantBuffers(0, 3, f.cbs);
    c->CSSetShaderResources(0, 2, f.in);
    ID3D11UnorderedAccessView* first[2] = {f.boundsUav, f.rawUav};
    c->CSSetUnorderedAccessViews(0, 2, first, keep);
    c->Dispatch(f.tilesX, f.tilesY, 1);
    c->CSSetUnorderedAccessViews(0, 2, noUav, keep);
    c->CSSetShader(v.dilate, nullptr, 0);
    c->CSSetShaderResources(0, 1, &f.rawSrv);
    ID3D11UnorderedAccessView* second[2] = {f.near16Uav, f.near32Uav};
    c->CSSetUnorderedAccessViews(0, 2, second, keep);
    c->Dispatch((f.tilesX + 7) / 8, (f.tilesY + 7) / 8, 1);
    c->CSSetUnorderedAccessViews(0, 2, noUav, keep);
    c->CSSetShaderResources(0, 2, none);
    if (middle) c->End(middle);
    const D3D11_VIEWPORT vp = {0, 0, static_cast<float>(f.w), static_cast<float>(f.h), 0, 1};
    c->RSSetViewports(1, &vp);
    c->OMSetRenderTargets(1, &f.rtv, nullptr);
    ID3D11ShaderResourceView* srvs[6] = {f.in[0], f.in[1], f.in[2], f.boundsSrv, f.near16Srv, f.near32Srv};
    c->PSSetShaderResources(0, 6, srvs);
    c->PSSetConstantBuffers(0, 3, f.cbs);
    c->VSSetConstantBuffers(0, 3, f.cbs);
    c->PSSetShader(v.ps, nullptr, 0);
    c->VSSetShader(v.vs, nullptr, 0);
    c->VSSetShaderResources(3, 1, &f.boundsSrv);
    c->IASetPrimitiveTopology(D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
    c->Draw(6 * (v.blocks ? ((f.tilesX + 1) / 2) * ((f.tilesY + 1) / 2) : 1), 0);
    c->OMSetRenderTargets(0, nullptr, nullptr);
}

static Bytes Picture(const Frame& f, const Variant& v) {
    const float zero[4] = {};
    c->ClearRenderTargetView(f.rtv, zero);
    Run(f, v, nullptr);
    c->CopyResource(f.staging, f.target);
    D3D11_MAPPED_SUBRESOURCE m;
    CHECK(c->Map(f.staging, 0, D3D11_MAP_READ, 0, &m));
    Bytes out(size_t(f.w) * f.h * 4);
    for (UINT y = 0; y < f.h; ++y)
        memcpy(out.data() + size_t(y) * f.w * 4, static_cast<const char*>(m.pData) + size_t(y) * m.RowPitch, size_t(f.w) * 4);
    c->Unmap(f.staging, 0);
    return out;
}

static double Median(std::vector<double> v) {
    std::sort(v.begin(), v.end());
    return v.empty() ? 0 : v[v.size() / 2];
}

int main(int argc, char** argv) {
    if (argc < 3) {
        printf("usage: sss_bench <inputs folder> <baseline.hlsl> <variant.hlsl>...\n");
        return 1;
    }
    IDXGIAdapter1* adapter = PickBenchAdapter();
    CHECK(D3D11CreateDevice(adapter, D3D_DRIVER_TYPE_UNKNOWN, nullptr, 0, nullptr, 0, D3D11_SDK_VERSION, &d, nullptr, &c));
    std::vector<Variant> variants;
    for (int i = 2; i < argc; ++i) variants.push_back(Build(argv[i]));

    D3D11_BLEND_DESC bd = {};
    bd.RenderTarget[0] = {TRUE, D3D11_BLEND_ONE, D3D11_BLEND_ONE, D3D11_BLEND_OP_MAX,
                          D3D11_BLEND_ONE, D3D11_BLEND_ONE, D3D11_BLEND_OP_MAX, D3D11_COLOR_WRITE_ENABLE_ALL};
    ID3D11BlendState* blend;
    CHECK(d->CreateBlendState(&bd, &blend));
    D3D11_DEPTH_STENCIL_DESC dd = {};
    ID3D11DepthStencilState* noDepth;
    CHECK(d->CreateDepthStencilState(&dd, &noDepth));
    c->OMSetBlendState(blend, nullptr, 0xffffffffu);
    c->OMSetDepthStencilState(noDepth, 0);

    std::vector<fs::path> folders;
    for (const auto& entry : fs::recursive_directory_iterator(argv[1]))
        if (entry.is_directory() && fs::exists(entry.path() / "cb2.bin")) folders.push_back(entry.path());
    std::sort(folders.begin(), folders.end());
    if (folders.empty()) {
        printf("no saved frames under %s\n", argv[1]);
        return 3;
    }

    constexpr int kRounds = 9, kRuns = 20;
    ID3D11Query *disjoint = Query(D3D11_QUERY_TIMESTAMP_DISJOINT), *stamp[kRuns][3];
    for (auto& run : stamp)
        for (auto& q : run) q = Query(D3D11_QUERY_TIMESTAMP);
    const size_t n = variants.size();
    std::vector<double> sumCompute(n), sumDraw(n);
    std::vector<size_t> differing(n);
    size_t shadowed = 0;
    for (const fs::path& folder : folders) {
        const Frame f = Open(folder);
        const Bytes base = Picture(f, variants[0]);
        size_t lit = 0;
        for (size_t p = 0; p < base.size(); p += 4) lit += base[p + 2] != 0;
        shadowed += lit;
        std::vector<std::vector<double>> compute(n), draw(n);
        for (size_t i = 1; i < n; ++i) {
            const Bytes picture = Picture(f, variants[i]);
            for (size_t p = 0; p < base.size(); p += 4) differing[i] += memcmp(&picture[p], &base[p], 4) != 0;
        }
        for (int round = -1; round < kRounds; ++round) {  // round -1 warms up
            for (size_t step = 0; step < n; ++step) {
                const size_t i = round % 2 == 0 ? step : n - 1 - step;  // neither side always runs first
                c->Begin(disjoint);
                for (int r = 0; r < kRuns; ++r) {
                    c->End(stamp[r][0]);
                    Run(f, variants[i], stamp[r][1]);
                    c->End(stamp[r][2]);
                }
                c->End(disjoint);
                const auto rate = Get<D3D11_QUERY_DATA_TIMESTAMP_DISJOINT>(disjoint);
                for (int r = 0; r < kRuns; ++r) {
                    const UINT64 a = Get<UINT64>(stamp[r][0]), b = Get<UINT64>(stamp[r][1]), e = Get<UINT64>(stamp[r][2]);
                    if (round < 0 || rate.Disjoint) continue;
                    compute[i].push_back((b - a) * 1000.0 / rate.Frequency);
                    draw[i].push_back((e - b) * 1000.0 / rate.Frequency);
                }
            }
        }
        printf("%-28s shadowed %7zu px", folder.lexically_relative(argv[1]).string().c_str(), lit);
        for (size_t i = 0; i < n; ++i) {
            const double cs = Median(compute[i]), px = Median(draw[i]);
            sumCompute[i] += cs;
            sumDraw[i] += px;
            printf(" | %.3f+%.3f", cs, px);
        }
        printf("\n");
    }
    printf("\nmean over %zu frames (ms)\n", folders.size());
    for (size_t i = 0; i < n; ++i) {
        const double cs = sumCompute[i] / folders.size(), px = sumDraw[i] / folders.size();
        printf("%-24s tiles %.4f  draw %.4f  total %.4f  differing pixels %zu of %zu shadowed\n",
               variants[i].name.c_str(), cs, px, cs + px, differing[i], shadowed);
    }
    return 0;
}
