// Stock-only fixture diagnostic. The full-frame counter run is independent.
#define main archived_fixture_main
#include "../../../../wot-unified-v1/scratch/ssr31/ssr_eval.cpp"
#undef main

template<class T>
static T readQuery(Gpu& g, ID3D11Query* q) {
    T value{};
    HRESULT hr;
    while ((hr = g.ctx->GetData(q, &value, sizeof(value), 0)) == S_FALSE)
        Sleep(0);
    Check(hr, "timestamp read");
    return value;
}

int main(int argc, char** argv) {
    if (argc < 4) return 2;
    Gpu g;
    g.Init();
    Ptr<IDXGIDevice> device;
    Ptr<IDXGIAdapter> adapter;
    Check(g.dev->QueryInterface(__uuidof(IDXGIDevice), (void**)device.put()), "dxgi");
    Check(device->GetAdapter(adapter.put()), "adapter");
    DXGI_ADAPTER_DESC desc{};
    Check(adapter->GetDesc(&desc), "description");
    if (!wcsstr(desc.Description, L"9070 XT")) return 3;
    auto trace = g.LoadPs(argv[1]);
    auto resolve = g.LoadPs(argv[2]);
    constexpr UINT w = 1280, h = 720;
    auto hits = MakeTarget(g, w, h);
    auto result = MakeTarget(g, w, h);
    auto history = MakeTarget(g, w, h), copy = MakeTarget(g, w, h);
    D3D11_TEXTURE2D_DESC ds = {w,h,1,1,DXGI_FORMAT_D24_UNORM_S8_UINT,{1,0},
        D3D11_USAGE_DEFAULT,D3D11_BIND_DEPTH_STENCIL,0,0};
    Check(g.dev->CreateTexture2D(&ds, nullptr, hits.dsTex.put()), "mask");
    Check(g.dev->CreateDepthStencilView(hits.dsTex.get(), nullptr, hits.dsv.put()), "mask view");
    constexpr int batch = 8;
    Ptr<ID3D11Query> disjoint, stamp[batch][5];
    D3D11_QUERY_DESC q = {D3D11_QUERY_TIMESTAMP_DISJOINT,0};
    Check(g.dev->CreateQuery(&q, disjoint.put()), "disjoint");
    q.Query = D3D11_QUERY_TIMESTAMP;
    for (auto& row : stamp)
        for (auto& t : row) Check(g.dev->CreateQuery(&q, t.put()), "timestamp");
    const float clear[] = {0,0,1,0}, zero[4] = {};
    g.ctx->ClearRenderTargetView(history.rtv.get(), zero);
    for (int i = 3; i < argc; ++i) {
        Fixture fx;
        fx.Load(g, argv[i]);
        auto& t = fx.tex;
        if (t.at("depth").w != w || t.at("depth").h != h) return 4;
        ID3D11ShaderResourceView* ts[] = {t.at("depth").srv.get(), t.at("gb0").srv.get(), t.at("gb1").srv.get()};
        ID3D11ShaderResourceView* rs[] = {hits.srv.get(), t.at("color").srv.get(), history.srv.get()};
        ID3D11SamplerState* sm[] = {fx.Sampler(g,"trace_s0"), fx.Sampler(g,"trace_s1"), g.point.get()};
        ID3D11SamplerState* rm[] = {fx.Sampler(g,"resolve_s0"), fx.Sampler(g,"resolve_s1"), fx.Sampler(g,"resolve_s2")};
        ID3D11Buffer* tc[] = {fx.traceCb[0].get(),fx.traceCb[1].get(),fx.traceCb[2].get(),fx.traceCb[3].get()};
        ID3D11Buffer* rc[] = {fx.resolveCb[0].get(),fx.resolveCb[1].get(),fx.resolveCb[2].get()};
        for (int k = -40; k < 80; k += batch) {
            g.ctx->Begin(disjoint.get());
            for (auto& row : stamp) {
                g.ctx->End(row[0].get());
                g.ctx->ClearDepthStencilView(hits.dsv.get(), D3D11_CLEAR_STENCIL, 1, 0);
                Draw(g,g.skyPs.get(),hits,nullptr,0,ts,1,sm,g.markSky.get());
                g.ctx->End(row[1].get());
                g.ctx->ClearRenderTargetView(hits.rtv.get(),clear);
                Draw(g,trace.get(),hits,tc,fx.traceCbs,ts,3,sm,g.skipSky.get());
                g.ctx->End(row[2].get());
                g.ctx->ClearRenderTargetView(result.rtv.get(),zero);
                Draw(g,resolve.get(),result,rc,fx.resolveCbs,rs,3,rm,g.skipSky.get(),hits.dsv.get());
                g.ctx->End(row[3].get());
                // Keep the input frozen across repeated observations.
                g.ctx->CopyResource(copy.tex.get(),result.tex.get());
                g.ctx->End(row[4].get());
            }
            g.ctx->End(disjoint.get());
            auto clock = readQuery<D3D11_QUERY_DATA_TIMESTAMP_DISJOINT>(g,disjoint.get());
            if (clock.Disjoint || !clock.Frequency) return 5;
            for (auto& row : stamp) {
                UINT64 times[5];
                for (int j=0;j<5;++j) times[j]=readQuery<UINT64>(g,row[j].get());
                if (k < 0) continue;
                std::printf("%s", fx.name.c_str());
                for (int j=1;j<=4;++j)
                    std::printf(",%.8f", (times[j]-times[j-1])*1000.0/clock.Frequency);
                std::puts("");
            }
        }
        std::swap(history,copy);
    }
}
