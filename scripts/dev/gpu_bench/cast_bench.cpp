// Compare the captured vehicle-shadow order with fill-first pairs.
#define NOMINMAX
#include "../bench_adapter.h"
#include <cmath>
#include <deque>
#include <d3d11.h>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <sstream>
#include <string>
#include <vector>
#include <map>
#include <algorithm>
#define CHECK(x)                                                                                             \
    do {                                                                                                     \
        HRESULT hr_ = (x);                                                                                   \
        if (FAILED(hr_)) {                                                                                   \
            printf("%s failed %08lx\n", #x, (unsigned long)hr_);                                             \
            exit(2);                                                                                         \
        }                                                                                                    \
    } while (0)
typedef std::vector<char> Bytes;
typedef std::string S;

Bytes load(S p) {
    std::ifstream f(p, std::ios::binary | std::ios::ate);
    if (!f) {
        printf("missing %s\n", p.c_str());
        exit(3);
    }
    Bytes b((size_t)f.tellg());
    f.seekg(0);
    if (!f.read(b.data(), b.size())) {
        printf("Short read: %s\n", p.c_str());
        exit(3);
    }
    return b;
}
// All resources belong to this single, short-lived replay process.
ID3D11Device *d;
ID3D11DeviceContext *c;
S dir;

ID3D11Query *query(D3D11_QUERY t) {
    ID3D11Query *q;
    D3D11_QUERY_DESC a{t, 0};
    CHECK(d->CreateQuery(&a, &q));
    return q;
}

template <class T> T get(ID3D11Query *q) {
    T v{};
    HRESULT hr;
    while ((hr = c->GetData(q, &v, sizeof v, 0)) == S_FALSE) {
        Sleep(0);
    }
    CHECK(hr);
    return v;
}

DXGI_FORMAT fmt(S s) {
    static std::map<S, DXGI_FORMAT> m{{"R32_FLOAT", DXGI_FORMAT_R32_FLOAT},
                                      {"R16_FLOAT", DXGI_FORMAT_R16_FLOAT},
                                      {"R32G32_FLOAT", DXGI_FORMAT_R32G32_FLOAT},
                                      {"R32G32B32_FLOAT", DXGI_FORMAT_R32G32B32_FLOAT},
                                      {"R32G32B32A32_FLOAT", DXGI_FORMAT_R32G32B32A32_FLOAT},
                                      {"R16G16_FLOAT", DXGI_FORMAT_R16G16_FLOAT},
                                      {"R16G16B16A16_FLOAT", DXGI_FORMAT_R16G16B16A16_FLOAT},
                                      {"R32_UINT", DXGI_FORMAT_R32_UINT},
                                      {"R16G16_SNORM", DXGI_FORMAT_R16G16_SNORM},
                                      {"R16G16_UNORM", DXGI_FORMAT_R16G16_UNORM},
                                      {"R16G16B16A16_SNORM", DXGI_FORMAT_R16G16B16A16_SNORM},
                                      {"R16G16B16A16_UNORM", DXGI_FORMAT_R16G16B16A16_UNORM},
                                      {"B8G8R8A8_UNORM", DXGI_FORMAT_B8G8R8A8_UNORM},
                                      {"R8G8B8A8_UNORM", DXGI_FORMAT_R8G8B8A8_UNORM},
                                      {"R8G8B8A8_UINT", DXGI_FORMAT_R8G8B8A8_UINT},
                                      {"R8G8B8A8_SNORM", DXGI_FORMAT_R8G8B8A8_SNORM},
                                      {"BC1_UNORM", DXGI_FORMAT_BC1_UNORM},
                                      {"BC2_UNORM", DXGI_FORMAT_BC2_UNORM},
                                      {"BC3_UNORM", DXGI_FORMAT_BC3_UNORM},
                                      {"BC4_UNORM", DXGI_FORMAT_BC4_UNORM},
                                      {"BC5_UNORM", DXGI_FORMAT_BC5_UNORM},
                                      {"BC7_UNORM", DXGI_FORMAT_BC7_UNORM},
                                      {"BC1_SRGB", DXGI_FORMAT_BC1_UNORM_SRGB},
                                      {"BC3_SRGB", DXGI_FORMAT_BC3_UNORM_SRGB},
                                      {"BC7_SRGB", DXGI_FORMAT_BC7_UNORM_SRGB},
                                      {"R8_UNORM", DXGI_FORMAT_R8_UNORM},
                                      {"R16_UNORM", DXGI_FORMAT_R16_UNORM}};
    auto i = m.find(s);
    if (i == m.end()) {
        printf("format %s\n", s.c_str());
        exit(4);
    }
    return i->second;
}

void pitch(S s, unsigned w, unsigned h, unsigned &row, size_t &size) {
    if (s.size() >= 3 && s[0] == 'B' && s[1] == 'C') {
        unsigned b = s[2] == '1' || s[2] == '4' ? 8 : 16;
        row = std::max(1u, (w + 3) / 4) * b;
        size = size_t(row) * std::max(1u, (h + 3) / 4);
        return;
    }
    unsigned b = s.find("R32G32B32A32") == 0   ? 16
                 : s.find("R16G16B16A16") == 0 ? 8
                 : s.find("R16_") == 0         ? 2
                 : s.find("R8_") == 0          ? 1
                                               : 4;
    row = w * b;
    size = size_t(row) * h;
}
std::map<S, ID3D11Buffer *> bufs;
std::map<S, ID3D11DeviceChild *> objs;
ID3D11Buffer *buffer(S f, UINT bind) {
    S k = f + std::to_string(bind);
    auto &o = bufs[k];
    if (o) {
        return o;
    }
    auto x = load(dir + "/" + f);
    if (bind == D3D11_BIND_CONSTANT_BUFFER) {
        x.resize((x.size() + 15) & ~size_t(15));
    }
    D3D11_BUFFER_DESC z{};
    z.ByteWidth = (UINT)x.size();
    z.BindFlags = bind;
    D3D11_SUBRESOURCE_DATA s{x.data()};
    CHECK(d->CreateBuffer(&z, &s, &o));
    return o;
}

struct Draw {
    int event, indexed, n, inst, io, bv, vo, insto;
    D3D11_PRIMITIVE_TOPOLOGY topo;
    D3D11_RASTERIZER_DESC rs{};
    D3D11_VIEWPORT vp{};
    D3D11_RECT sc{};
    ID3D11RasterizerState *rst = 0;
    ID3D11DepthStencilState *dst = 0;
    ID3D11VertexShader *vs = nullptr;
    ID3D11PixelShader *ps = nullptr;
    ID3D11InputLayout *il = 0;
    S vsf;
    ID3D11Buffer *cb[2][14]{};
    ID3D11SamplerState *sm[2][16]{};
    ID3D11ShaderResourceView *sv[2][16]{};
    ID3D11Buffer *vb[16]{};
    UINT off[16]{}, stride[16]{};
    ID3D11Buffer *ib = 0;
    UINT ibo = 0, ibs = 0;
    bool pairFront = false;
    std::vector<D3D11_INPUT_ELEMENT_DESC> at;
};

int main(int n, char **v) {
    const bool legacy_slots = n == 3 && std::strcmp(v[2], "--legacy-four-slots") == 0;
    if (n != 2 && !legacy_slots) {
        puts("Usage: cast_bench <dir> [--legacy-four-slots]");
        return 1;
    }
    const UINT vertex_slots = legacy_slots ? 4 : 16;
    printf("Vertex bindings: %s (%u slots)\n", legacy_slots ? "legacy reproduction" : "captured", vertex_slots);
    dir = v[1];
    D3D_FEATURE_LEVEL fl;
    CHECK(D3D11CreateDevice(PickBenchAdapter(), D3D_DRIVER_TYPE_UNKNOWN, 0, 0, 0, 0, D3D11_SDK_VERSION, &d, &fl, &c));
    std::ifstream m(dir + "/cast.txt");
    S line, kind, stage;
    std::vector<Draw> ds;
    std::deque<S> names;

    // Recreate the captured bindings before timing any draws.
    while (std::getline(m, line)) {
        std::istringstream s(line);
        if (!(s >> kind)) {
            continue;
        }
        if (kind == "draw") {
            ds.emplace_back();
            auto &q = ds.back();
            S t;
            s >> q.event >> q.indexed >> q.n >> q.inst >> q.io >> q.bv >> q.vo >> q.insto >> t;
            q.topo = t == "TriangleList"    ? D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST
                     : t == "TriangleStrip" ? D3D11_PRIMITIVE_TOPOLOGY_TRIANGLESTRIP
                                            : D3D11_PRIMITIVE_TOPOLOGY_UNDEFINED;
            if (!q.topo) {
                printf("topology %s\n", t.c_str());
                return 4;
            }
            continue;
        }
        if (ds.empty()) {
            return 4;
        }
        auto &q = ds.back();
        if (kind == "rs") {
            S cu, fi;
            int sci, dc;
            s >> cu >> q.rs.FrontCounterClockwise >> q.rs.DepthBias >> q.rs.DepthBiasClamp >>
                q.rs.SlopeScaledDepthBias >> dc >> sci >> fi;
            q.rs.DepthClipEnable = dc;
            q.rs.ScissorEnable = sci;
            q.rs.FillMode = D3D11_FILL_SOLID;
            q.rs.CullMode = cu == "Front"  ? D3D11_CULL_FRONT
                            : cu == "Back" ? D3D11_CULL_BACK
                                           : D3D11_CULL_NONE;
            CHECK(d->CreateRasterizerState(&q.rs, &q.rst));
        } else if (kind == "vp") {
            float x, y, w, h;
            s >> q.vp.TopLeftX >> q.vp.TopLeftY >> q.vp.Width >> q.vp.Height >> q.vp.MinDepth >>
                q.vp.MaxDepth >> x >> y >> w >> h;
            q.sc = {(LONG)x, (LONG)y, (LONG)(x + w), (LONG)(y + h)};
        } else if (kind == "ds") {
            int e, w, st;
            S f;
            s >> e >> w >> f >> st;
            D3D11_DEPTH_STENCIL_DESC z{};
            z.DepthEnable = e;
            z.DepthWriteMask = w ? D3D11_DEPTH_WRITE_MASK_ALL : D3D11_DEPTH_WRITE_MASK_ZERO;
            z.DepthFunc = f == "LessEqual" ? D3D11_COMPARISON_LESS_EQUAL
                          : f == "Less"    ? D3D11_COMPARISON_LESS
                                           : D3D11_COMPARISON_ALWAYS;
            CHECK(d->CreateDepthStencilState(&z, &q.dst));
        } else if (kind == "sh") {
            S f;
            s >> stage >> f;
            if (stage == "vs") {
                q.vsf = f;
            }
            auto &o = objs[f];
            if (!o) {
                auto b = load(dir + "/" + f);
                if (stage == "vs") {
                    ID3D11VertexShader *p;
                    CHECK(d->CreateVertexShader(b.data(), b.size(), 0, &p));
                    o = p;
                } else {
                    ID3D11PixelShader *p;
                    CHECK(d->CreatePixelShader(b.data(), b.size(), 0, &p));
                    o = p;
                }
            }
            if (stage == "vs") {
                q.vs = (ID3D11VertexShader *)o;
            } else {
                q.ps = (ID3D11PixelShader *)o;
            }
        } else if (kind == "cb") {
            int slot;
            S f;
            s >> stage >> slot >> f;
            if (!s || unsigned(slot) >= 8) {
                return 4;
            }
            q.cb[stage == "ps"][slot] = buffer(f, D3D11_BIND_CONSTANT_BUFFER);
        } else if (kind == "sampler") {
            auto &o = objs["s" + line.substr(line.find(' ', 11))];
            int slot, mi, ma, mp, fn, a, b, e, cmp;
            float an;
            S bias, lo, hi;
            s >> stage >> slot >> mi >> ma >> mp >> fn >> a >> b >> e >> cmp >> an >> bias >> lo >> hi;
            if (!s || unsigned(slot) >= 8 || unsigned(a) >= 5 || unsigned(b) >= 5 || unsigned(e) >= 5) {
                return 4;
            }
            if (!o) {
                static const D3D11_TEXTURE_ADDRESS_MODE am[] = {
                    D3D11_TEXTURE_ADDRESS_WRAP, D3D11_TEXTURE_ADDRESS_MIRROR,
                    D3D11_TEXTURE_ADDRESS_MIRROR_ONCE, D3D11_TEXTURE_ADDRESS_CLAMP,
                    D3D11_TEXTURE_ADDRESS_BORDER};
                D3D11_SAMPLER_DESC z{};
                z.Filter = mi == 4 || ma == 4
                               ? D3D11_FILTER_ANISOTROPIC
                               : (D3D11_FILTER)((mi == 2 ? 0x10 : 0) | (ma == 2 ? 4 : 0) | (mp == 2 ? 1 : 0));
                z.AddressU = am[a];
                z.AddressV = am[b];
                z.AddressW = am[e];
                z.MaxAnisotropy = std::max(1, (int)an);
                z.MipLODBias = atof(bias.c_str());
                z.ComparisonFunc = D3D11_COMPARISON_NEVER;
                z.MinLOD = atof(lo.c_str());
                z.MaxLOD = atof(hi.c_str());
                ID3D11SamplerState *p;
                CHECK(d->CreateSamplerState(&z, &p));
                o = p;
            }
            q.sm[stage == "ps"][slot] = (ID3D11SamplerState *)o;
        } else if (kind == "tex") {
            int slot;
            UINT w, h, mips, arr, fm, nm;
            S f, tf, vf;
            s >> stage >> slot >> f >> w >> h >> mips >> arr >> tf >> vf >> fm >> nm;
            if (!s || unsigned(slot) >= 8 || !arr || arr > 2048 || !mips || mips > 15) {
                return 4;
            }
            auto &o = objs[f];
            if (!o) {
                auto x = load(dir + "/" + f);
                D3D11_TEXTURE2D_DESC t{};
                t.Width = w;
                t.Height = h;
                t.MipLevels = mips;
                t.ArraySize = arr;
                t.SampleDesc.Count = 1;
                t.Format = fmt(vf);
                t.BindFlags = D3D11_BIND_SHADER_RESOURCE;
                std::vector<D3D11_SUBRESOURCE_DATA> sd;
                size_t a0 = 0;
                for (UINT k = 0; k < arr; ++k) {
                    for (UINT i = 0; i < mips; ++i) {
                        unsigned row;
                        size_t sz;
                        pitch(vf, std::max(1u, w >> i), std::max(1u, h >> i), row, sz);
                        if (a0 + sz > x.size()) {
                            printf("short %s\n", f.c_str());
                            return 5;
                        }
                        sd.push_back({x.data() + a0, row, 0});
                        a0 += sz;
                    }
                }
                ID3D11Texture2D *tx;
                CHECK(d->CreateTexture2D(&t, sd.data(), &tx));
                ID3D11ShaderResourceView *p;
                CHECK(d->CreateShaderResourceView(tx, 0, &p));
                o = p;
            }
            q.sv[stage == "ps"][slot] = (ID3D11ShaderResourceView *)o;
        } else if (kind == "sbuf") {
            printf("shader buffer: %s\n", line.c_str());
            return 6;
        } else if (kind == "ib") {
            S f;
            s >> f >> q.ibo >> q.ibs;
            q.ib = buffer(f, D3D11_BIND_INDEX_BUFFER);
        } else if (kind == "vb") {
            int k;
            S f;
            s >> k >> f;
            if (!s || unsigned(k) >= 16) {
                return 4;
            }
            s >> q.off[k] >> q.stride[k];
            q.vb[k] = buffer(f, D3D11_BIND_VERTEX_BUFFER);
        } else if (kind == "attr") {
            names.emplace_back();
            auto *nm = &names.back();
            UINT i, sl, o, pi, r;
            S f;
            s >> *nm >> i >> sl >> o >> f >> pi >> r;
            q.at.push_back({nm->c_str(), i, fmt(f), sl, o,
                            pi ? D3D11_INPUT_PER_INSTANCE_DATA : D3D11_INPUT_PER_VERTEX_DATA, pi ? r : 0});
        } else if (kind == "go") {
            auto b = load(dir + "/" + q.vsf);
            CHECK(d->CreateInputLayout(q.at.data(), q.at.size(), b.data(), b.size(), &q.il));
            // A front-culled caster immediately followed by its biased back-culled fill.
            if (ds.size() > 1) {
                auto &p = ds[ds.size() - 2];
                if (p.rs.CullMode == D3D11_CULL_FRONT && q.rs.CullMode == D3D11_CULL_BACK && p.n == q.n &&
                    p.io == q.io && p.ib == q.ib && q.rs.DepthBias - p.rs.DepthBias > 2000) {
                    p.pairFront = true;
                }
            }
        }
    }
    if (ds.empty() || !ds.back().il) {
        puts("Missing or incomplete cast.txt");
        return 4;
    }
    D3D11_TEXTURE2D_DESC t{};
    t.Width = 6144;
    t.Height = 9216;
    t.MipLevels = t.ArraySize = 1;
    t.SampleDesc.Count = 1;
    t.Format = DXGI_FORMAT_R32_TYPELESS;
    t.BindFlags = D3D11_BIND_DEPTH_STENCIL | D3D11_BIND_SHADER_RESOURCE;
    ID3D11Texture2D *at, *st;
    CHECK(d->CreateTexture2D(&t, 0, &at));
    D3D11_DEPTH_STENCIL_VIEW_DESC vd{};
    vd.Format = DXGI_FORMAT_D32_FLOAT;
    vd.ViewDimension = D3D11_DSV_DIMENSION_TEXTURE2D;
    ID3D11DepthStencilView *dv;
    CHECK(d->CreateDepthStencilView(at, &vd, &dv));
    t.BindFlags = 0;
    t.Usage = D3D11_USAGE_STAGING;
    t.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
    CHECK(d->CreateTexture2D(&t, 0, &st));

    const std::vector<S> var{"capture", "fillfirst"};
    // Reverse only the recognized pairs. Keep the same draw count and state changes.
    auto run = [&](const S &k) {
        c->ClearDepthStencilView(dv, D3D11_CLEAR_DEPTH, 1, 0);
        c->OMSetRenderTargets(0, 0, dv);
        bool ff = k == "fillfirst";
        for (size_t di = 0; di < ds.size(); ++di) {
            size_t dj = di;
            if (ff) {
                if (ds[di].pairFront) {
                    dj = di + 1;
                } else if (di && ds[di - 1].pairFront) {
                    dj = di - 1;
                }
            }
            auto &q = ds[dj];
            c->RSSetState(q.rst);
            c->RSSetViewports(1, &q.vp);
            c->RSSetScissorRects(1, &q.sc);
            c->OMSetDepthStencilState(q.dst, 0);
            c->IASetInputLayout(q.il);
            c->IASetPrimitiveTopology(q.topo);
            c->IASetVertexBuffers(0, vertex_slots, q.vb, q.stride, q.off);
            c->IASetIndexBuffer(q.ib, q.ibs == 4 ? DXGI_FORMAT_R32_UINT : DXGI_FORMAT_R16_UINT, q.ibo);
            c->VSSetShader(q.vs, 0, 0);
            c->PSSetShader(q.ps, 0, 0);
            c->VSSetConstantBuffers(0, 8, q.cb[0]);
            c->PSSetConstantBuffers(0, 8, q.cb[1]);
            c->VSSetShaderResources(0, 8, q.sv[0]);
            c->PSSetShaderResources(0, 8, q.sv[1]);
            c->PSSetSamplers(0, 8, q.sm[1]);
            c->VSSetSamplers(0, 8, q.sm[0]);
            if (q.indexed) {
                if (q.inst > 0) {
                    c->DrawIndexedInstanced(q.n, q.inst, q.io, q.bv, q.insto);
                } else {
                    c->DrawIndexed(q.n, q.io, q.bv);
                }
            } else {
                if (q.inst > 0) {
                    c->DrawInstanced(q.n, q.inst, q.vo, q.insto);
                } else {
                    c->Draw(q.n, q.vo);
                }
            }
        }
    };
    // Read back the D32 atlas outside the timing loop.
    std::vector<std::vector<float>> shot;
    for (auto &k : var) {
        run(k);
        c->OMSetRenderTargets(0, 0, 0);
        c->CopyResource(st, at);
        D3D11_MAPPED_SUBRESOURCE q;
        CHECK(c->Map(st, 0, D3D11_MAP_READ, 0, &q));
        std::vector<float> o(6144u * 9216u);
        for (UINT y = 0; y < 9216; ++y) {
            memcpy(&o[size_t(y) * 6144], (char *)q.pData + size_t(y) * q.RowPitch, 6144 * 4);
        }
        c->Unmap(st, 0);
        shot.push_back(o);
    }
    auto g = load(dir + "/atlas");
    if (g.size() != shot[0].size() * sizeof(float)) {
        puts("Atlas size mismatch");
        return 5;
    }
    const float *gf = (float *)g.data();
    size_t bad = 0, used = 0;
    for (size_t i = 0; i < shot[0].size(); ++i) {
        bad += gf[i] != shot[0][i];
        used += gf[i] < 1;
    }
    int pf = 0;
    for (auto &q : ds) {
        pf += q.pairFront;
    }
    printf("%s draws %zu pairs %d  replay vs game atlas: %zu texels differ (%zu occupied)\n", dir.c_str(),
           ds.size(), pf, bad, used);

    // Rotate the starting variant each cycle. Discard warm-up and disjoint intervals.
    std::vector<std::vector<double>> tm(var.size());
    for (int cycle = 0; cycle < 60; ++cycle) {
        for (size_t k = 0; k < var.size(); ++k) {
            size_t i = (cycle + k) % var.size();
            ID3D11Query *dj = query(D3D11_QUERY_TIMESTAMP_DISJOINT), *a = query(D3D11_QUERY_TIMESTAMP),
                        *z = query(D3D11_QUERY_TIMESTAMP);
            c->Begin(dj);
            run(var[i]);
            c->End(a);
            for (int r = 0; r < 4; ++r) {
                run(var[i]);
            }
            c->End(z);
            c->End(dj);
            c->Flush();
            auto f = get<D3D11_QUERY_DATA_TIMESTAMP_DISJOINT>(dj);
            auto x = get<UINT64>(a), y = get<UINT64>(z);
            if (cycle > 11 && !f.Disjoint) {
                tm[i].push_back((y - x) * 250.0 / f.Frequency);
            }
            dj->Release();
            a->Release();
            z->Release();
        }
    }

    // Report median GPU time and compare every output to the first variant.
    double b0 = 0;
    for (size_t i = 0; i < var.size(); ++i) {
        auto &x = tm[i];
        if (x.empty()) {
            puts("No valid GPU timestamps");
            return 6;
        }
        std::sort(x.begin(), x.end());
        double md = x[x.size() / 2];
        if (!i) {
            b0 = md;
        }
        size_t df[3]{};
        float mx[3]{};
        for (size_t p = 0; p < shot[i].size(); ++p) {
            float e = fabsf(shot[i][p] - shot[0][p]);
            if (e > 0) {
                int tl = p < 6144u * 6144u ? 0 : p % 6144 < 3072 ? 1 : 2;
                df[tl]++;
                mx[tl] = std::max(mx[tl], e);
            }
        }
        printf("   %-14s %.4f ms %+6.1f%%  p10 %.4f p90 %.4f  texels changed near %zu mid %zu far %zu  max "
               "%.2g %.2g %.2g\n",
               var[i].c_str(), md, 100 * (md / b0 - 1), x[x.size() / 10], x[x.size() * 9 / 10], df[0], df[1],
               df[2], mx[0], mx[1], mx[2]);
    }
    return 0;
}
