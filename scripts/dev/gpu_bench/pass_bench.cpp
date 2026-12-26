// pass_bench <frame dir> <pass> <baseline.dxbc> <variant.dxbc>...   GPU time and output difference of a
// fullscreen pass. A variant "<vs.dxbc>+<ps.dxbc>+<vertices>" also replaces the vertex shader and draws a strip
// without vertex buffers; its vertex shader gets the pixel shader's constant buffers.
#define NOMINMAX
#include "../bench_adapter.h"
#include <cmath>
#include <deque>
#include <d3d11.h>
#include <d3dcompiler.h>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <sstream>
#include <string>
#include <vector>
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

Bytes load(std::string p) {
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

DXGI_FORMAT fmt(std::string s) {
    if (s == "R32_FLOAT") {
        return DXGI_FORMAT_R32_FLOAT;
    }
    if (s == "R16_FLOAT") {
        return DXGI_FORMAT_R16_FLOAT;
    }
    if (s == "R16_UNORM") {
        return DXGI_FORMAT_R16_UNORM;
    }
    if (s == "R16G16_FLOAT") {
        return DXGI_FORMAT_R16G16_FLOAT;
    }
    if (s == "R32G32B32A32_FLOAT") {
        return DXGI_FORMAT_R32G32B32A32_FLOAT;
    }
    if (s == "BC3_UNORM") {
        return DXGI_FORMAT_BC3_UNORM;
    }
    if (s == "BC1_UNORM") {
        return DXGI_FORMAT_BC1_UNORM;
    }
    if (s == "B8G8R8A8_UNORM") {
        return DXGI_FORMAT_B8G8R8A8_UNORM;
    }
    if (s == "R16G16B16A16_FLOAT") {
        return DXGI_FORMAT_R16G16B16A16_FLOAT;
    }
    if (s == "R11G11B10_FLOAT") {
        return DXGI_FORMAT_R11G11B10_FLOAT;
    }
    if (s == "R10G10B10A2_UNORM") {
        return DXGI_FORMAT_R10G10B10A2_UNORM;
    }
    if (s == "R8G8B8A8_UNORM") {
        return DXGI_FORMAT_R8G8B8A8_UNORM;
    }
    if (s == "R8_UNORM") {
        return DXGI_FORMAT_R8_UNORM;
    }
    if (s == "A8_UNORM") {
        return DXGI_FORMAT_A8_UNORM;
    }
    if (s == "R32G32B32_FLOAT") {
        return DXGI_FORMAT_R32G32B32_FLOAT;
    }
    if (s == "R32G32_FLOAT") {
        return DXGI_FORMAT_R32G32_FLOAT;
    }
    if (s == "R32_UINT") {
        return DXGI_FORMAT_R32_UINT;
    }
    printf("format %s\n", s.c_str());
    exit(4);
}

void pitch(std::string s, unsigned w, unsigned h, unsigned &row, size_t &size) {
    if (s.size() >= 3 && s[0] == 'B' && s[1] == 'C') {
        unsigned b = s[2] == '1' ? 8 : 16;
        row = std::max(1u, (w + 3) / 4) * b;
        size = size_t(row) * std::max(1u, (h + 3) / 4);
        return;
    }
    unsigned b = s.find("R32G32B32A32") == 0 ? 16
                 : s.find("R16G16B16A16") == 0 || s.find("R32G32_") == 0 ? 8
                 : s.find("R16_") == 0 ? 2
                 : s == "R8_UNORM" || s == "A8_UNORM" ? 1 : 4;
    row = w * b;
    size = size_t(row) * h;
}

int main(int n, char **v) {
    if (n < 5) {
        puts("Usage: pass_bench <dir> <pass> <baseline.dxbc> <variant.dxbc> ...");
        return 1;
    }
    std::string dir = v[1], pass = v[2], base = dir + "/" + pass;
    D3D_FEATURE_LEVEL fl;
    CHECK(D3D11CreateDevice(PickBenchAdapter(), D3D_DRIVER_TYPE_UNKNOWN, 0, 0, 0, 0, D3D11_SDK_VERSION, &d, &fl, &c));
    const char *src = "Texture2D<float>t:register(t0);float4 vs(uint i:SV_VertexID):SV_Position{return "
                      "float4(float2((i<<1)&2,i&2)*float2(2,-2)+float2(-1,1),0,1);}float ps(float4 "
                      "p:SV_Position):SV_Depth{return t.Load(int3(p.xy,0));}";
    ID3DBlob *b1, *b2;
    CHECK(D3DCompile(src, strlen(src), 0, 0, 0, "vs", "vs_5_0", 0, 0, &b1, 0));
    CHECK(D3DCompile(src, strlen(src), 0, 0, 0, "ps", "ps_5_0", 0, 0, &b2, 0));
    ID3D11VertexShader *qvs;
    ID3D11PixelShader *qps;
    CHECK(d->CreateVertexShader(b1->GetBufferPointer(), b1->GetBufferSize(), 0, &qvs));
    CHECK(d->CreatePixelShader(b2->GetBufferPointer(), b2->GetBufferSize(), 0, &qps));
    D3D11_DEPTH_STENCIL_DESC dd{};
    dd.DepthEnable = 1;
    dd.DepthWriteMask = D3D11_DEPTH_WRITE_MASK_ALL;
    dd.DepthFunc = D3D11_COMPARISON_ALWAYS;
    ID3D11DepthStencilState *always, *off;
    CHECK(d->CreateDepthStencilState(&dd, &always));
    dd.DepthEnable = 0;
    CHECK(d->CreateDepthStencilState(&dd, &off));
    D3D11_RASTERIZER_DESC rd{};
    rd.FillMode = D3D11_FILL_SOLID;
    rd.CullMode = D3D11_CULL_NONE;
    rd.DepthClipEnable = 1;
    ID3D11RasterizerState *rs;
    CHECK(d->CreateRasterizerState(&rd, &rs));
    std::ifstream m(base + ".txt");
    std::string line, kind, stage, format;
    std::vector<D3D11_INPUT_ELEMENT_DESC> at;
    std::deque<std::string> names;
    UINT stride = 32, w = 0, h = 0, plain = 0;
    ID3D11Buffer *cb[2][14]{};
    ID3D11SamplerState *sm[2][16]{};
    ID3D11ShaderResourceView *sv[2][32]{};
    auto buf = [&](std::string f, UINT bind) {
        auto x = load(f);
        D3D11_BUFFER_DESC z{};
        z.ByteWidth = bind == D3D11_BIND_CONSTANT_BUFFER ? (UINT)(x.size() + 15) & ~15u : (UINT)x.size();
        x.resize(z.ByteWidth);
        z.BindFlags = bind;
        D3D11_SUBRESOURCE_DATA s{x.data()};
        ID3D11Buffer *o;
        CHECK(d->CreateBuffer(&z, &s, &o));
        return o;
    };
    c->RSSetState(rs);

    // Recreate the captured bindings before timing any draws.
    while (std::getline(m, line)) {
        std::istringstream s(line);
        if (!(s >> kind)) {
            continue;
        }
        if (kind == "cb") {
            int slot;
            std::string f;
            s >> stage >> slot >> f;
            if (!s || unsigned(slot) >= 14) {
                return 4;
            }
            cb[stage == "ps"][slot] = buf(dir + "/" + f, D3D11_BIND_CONSTANT_BUFFER);
        } else if (kind == "sampler") {
            int slot, mi, ma, mp, fn, a, b, e, cmp;
            float an;
            std::string bias, lo, hi;
            s >> stage >> slot >> mi >> ma >> mp >> fn >> a >> b >> e >> cmp >> an >> bias >> lo >> hi;
            if (!s || unsigned(slot) >= 16 || unsigned(a) >= 5 || unsigned(b) >= 5 || unsigned(e) >= 5 ||
                unsigned(cmp) >= 8) {
                return 4;
            }
            static const D3D11_TEXTURE_ADDRESS_MODE am[] = {
                D3D11_TEXTURE_ADDRESS_WRAP, D3D11_TEXTURE_ADDRESS_MIRROR, D3D11_TEXTURE_ADDRESS_MIRROR_ONCE,
                D3D11_TEXTURE_ADDRESS_CLAMP, D3D11_TEXTURE_ADDRESS_BORDER};
            D3D11_SAMPLER_DESC q{};
            q.Filter = mi == 4 || ma == 4
                           ? (fn == 1 ? D3D11_FILTER_COMPARISON_ANISOTROPIC : D3D11_FILTER_ANISOTROPIC)
                           : (D3D11_FILTER)((mi == 2 ? 0x10 : 0) | (ma == 2 ? 4 : 0) | (mp == 2 ? 1 : 0) |
                                            (fn == 1 ? 0x80 : 0));
            q.AddressU = am[a];
            q.AddressV = am[b];
            q.AddressW = am[e];
            // RenderDoc compare order: Never Always Less LessEqual Greater GreaterEqual Equal NotEqual
            static const D3D11_COMPARISON_FUNC cf[] = {
                D3D11_COMPARISON_NEVER,      D3D11_COMPARISON_ALWAYS,   D3D11_COMPARISON_LESS,
                D3D11_COMPARISON_LESS_EQUAL, D3D11_COMPARISON_GREATER,  D3D11_COMPARISON_GREATER_EQUAL,
                D3D11_COMPARISON_EQUAL,      D3D11_COMPARISON_NOT_EQUAL};
            q.ComparisonFunc = cf[cmp];
            q.MaxAnisotropy = std::max(1, (int)an);
            q.MipLODBias = atof(bias.c_str());
            q.MinLOD = atof(lo.c_str());
            q.MaxLOD = atof(hi.c_str());
            q.BorderColor[0] = q.BorderColor[1] = q.BorderColor[2] = q.BorderColor[3] = 0;
            CHECK(d->CreateSamplerState(&q, &sm[stage == "ps"][slot]));
        } else if (kind == "tex") {
            int slot;
            UINT tw, th, mips;
            std::string f, tf, vf;
            s >> stage >> slot >> f >> tw >> th >> mips >> tf >> vf;
            if (!s || unsigned(slot) >= 32 || !tw || !th || !mips || mips > 15) {
                return 4;
            }
            auto x = load(dir + "/" + f);
            bool depth = tf.find("TYPELESS") != std::string::npos;
            D3D11_TEXTURE2D_DESC t{};
            t.Width = tw;
            t.Height = th;
            t.MipLevels = mips;
            t.ArraySize = 1;
            t.SampleDesc.Count = 1;
            t.Format = fmt(vf);
            t.BindFlags = D3D11_BIND_SHADER_RESOURCE;
            std::vector<D3D11_SUBRESOURCE_DATA> sd;
            size_t at0 = 0;
            for (UINT i = 0; i < mips; ++i) {
                unsigned row;
                size_t sz;
                pitch(vf, std::max(1u, tw >> i), std::max(1u, th >> i), row, sz);
                if (at0 + sz > x.size()) {
                    printf("short %s\n", f.c_str());
                    return 5;
                }
                sd.push_back({x.data() + at0, row, 0});
                at0 += sz;
            }
            ID3D11Texture2D *tx;
            CHECK(d->CreateTexture2D(&t, sd.data(), &tx));
            ID3D11ShaderResourceView *o;
            CHECK(d->CreateShaderResourceView(tx, 0, &o));
            tx->Release();

            // Restore typeless depth via a depth-writing draw, as in the original benchmark.
            if (depth) {
                bool r16 = vf == "R16_UNORM";
                t.Format = r16 ? DXGI_FORMAT_R16_TYPELESS : DXGI_FORMAT_R32_TYPELESS;
                t.BindFlags |= D3D11_BIND_DEPTH_STENCIL;
                CHECK(d->CreateTexture2D(&t, 0, &tx));
                D3D11_DEPTH_STENCIL_VIEW_DESC vd{};
                vd.Format = r16 ? DXGI_FORMAT_D16_UNORM : DXGI_FORMAT_D32_FLOAT;
                vd.ViewDimension = D3D11_DSV_DIMENSION_TEXTURE2D;
                ID3D11DepthStencilView *dv;
                CHECK(d->CreateDepthStencilView(tx, &vd, &dv));
                c->ClearDepthStencilView(dv, D3D11_CLEAR_DEPTH, 1, 0);
                c->OMSetRenderTargets(0, 0, dv);
                c->OMSetDepthStencilState(always, 0);
                D3D11_VIEWPORT vp{0, 0, (float)tw, (float)th, 0, 1};
                c->RSSetViewports(1, &vp);
                c->IASetPrimitiveTopology(D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
                c->VSSetShader(qvs, 0, 0);
                c->PSSetShader(qps, 0, 0);
                c->PSSetShaderResources(0, 1, &o);
                c->Draw(3, 0);
                ID3D11ShaderResourceView *z = 0;
                c->PSSetShaderResources(0, 1, &z);
                c->OMSetRenderTargets(0, 0, 0);
                c->Flush();
                o->Release();
                D3D11_SHADER_RESOURCE_VIEW_DESC q{};
                q.Format = fmt(vf);
                q.ViewDimension = D3D11_SRV_DIMENSION_TEXTURE2D;
                q.Texture2D.MipLevels = 1;
                CHECK(d->CreateShaderResourceView(tx, &q, &o));
            }
            sv[stage == "ps"][slot] = o;
        } else if (kind == "vb") {
            int k;
            s >> k >> stride;
            if (!s || k != 0) {
                return 4;
            }
        } else if (kind == "attr") {
            names.emplace_back();
            auto *nm = &names.back();
            UINT k, off;
            std::string f;
            s >> *nm >> k >> off >> f;
            at.push_back({nm->c_str(), 0, fmt(f), k, off, D3D11_INPUT_PER_VERTEX_DATA, 0});
        } else if (kind == "ib") {
            int step, idx, bv, num;
            s >> step >> idx >> bv >> num;
            if (!s || step != 2 || idx || bv || num != 6) {
                return 4;
            }
        } else if (kind == "draw") {
            s >> plain;
            if (!s || !plain) {
                return 4;
            }
        } else if (kind == "out") {
            s >> w >> h >> format;
            if (!s) {
                return 4;
            }
        }
    }
    if (!w || !h || (at.empty() && !plain)) {
        puts("Missing or incomplete fullscreen manifest");
        return 4;
    }
    auto vsb = load(base + ".vs.dxbc");
    ID3D11VertexShader *vs;
    CHECK(d->CreateVertexShader(vsb.data(), vsb.size(), 0, &vs));
    ID3D11InputLayout *il = nullptr;
    ID3D11Buffer *vb = nullptr, *ib = nullptr;
    if (!plain) {
        CHECK(d->CreateInputLayout(at.data(), at.size(), vsb.data(), vsb.size(), &il));
        vb = buf(base + ".vb0", D3D11_BIND_VERTEX_BUFFER);
        ib = buf(base + ".ib", D3D11_BIND_INDEX_BUFFER);
    }
    D3D11_TEXTURE2D_DESC t{};
    t.Width = w;
    t.Height = h;
    t.MipLevels = t.ArraySize = 1;
    t.SampleDesc.Count = 1;
    t.Format = fmt(format);
    t.BindFlags = D3D11_BIND_RENDER_TARGET;
    const bool bgra = format == "B8G8R8A8_UNORM";  // other formats: only count pixels whose bytes differ
    unsigned row;
    size_t bytes;
    pitch(format, w, h, row, bytes);
    const unsigned bpp = row / w;
    ID3D11Texture2D *rt, *st;
    CHECK(d->CreateTexture2D(&t, 0, &rt));
    ID3D11RenderTargetView *rv;
    CHECK(d->CreateRenderTargetView(rt, 0, &rv));
    t.BindFlags = 0;
    t.Usage = D3D11_USAGE_STAGING;
    t.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
    CHECK(d->CreateTexture2D(&t, 0, &st));
    struct Variant {
        ID3D11VertexShader *vs;
        ID3D11PixelShader *ps;
        UINT strip;  // vertices, 0 = the captured draw
    };
    std::vector<Variant> ps;
    for (int i = 3; i < n; ++i) {
        std::string name = v[i];
        Variant a{vs, nullptr, 0};
        size_t first = name.find(".dxbc+"), last = name.rfind('+');
        if (first != std::string::npos && last > first + 5) {
            auto x = load(name.substr(0, first + 5));
            CHECK(d->CreateVertexShader(x.data(), x.size(), 0, &a.vs));
            a.strip = atoi(name.c_str() + last + 1);
            name = name.substr(first + 6, last - first - 6);
        }
        auto x = load(name);
        CHECK(d->CreatePixelShader(x.data(), x.size(), 0, &a.ps));
        ps.push_back(a);
    }
    D3D11_VIEWPORT vp{0, 0, (float)w, (float)h, 0, 1};
    UINT zero = 0;
    c->RSSetViewports(1, &vp);
    c->OMSetRenderTargets(1, &rv, 0);
    c->OMSetDepthStencilState(off, 0);
    c->IASetInputLayout(il);
    c->IASetVertexBuffers(0, 1, &vb, &stride, &zero);
    c->IASetIndexBuffer(ib, DXGI_FORMAT_R16_UINT, 0);
    c->IASetPrimitiveTopology(D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
    c->VSSetShader(vs, 0, 0);
    c->VSSetConstantBuffers(0, 14, cb[0]);
    c->PSSetConstantBuffers(0, 14, cb[1]);
    c->VSSetSamplers(0, 16, sm[0]);
    c->VSSetShaderResources(0, 32, sv[0]);
    c->PSSetSamplers(0, 16, sm[1]);
    c->PSSetShaderResources(0, 32, sv[1]);
    auto bind = [&](const Variant &a) {
        c->IASetInputLayout(a.strip ? nullptr : il);
        c->IASetPrimitiveTopology(a.strip ? D3D11_PRIMITIVE_TOPOLOGY_TRIANGLESTRIP
                                          : D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
        c->VSSetShader(a.vs, 0, 0);
        c->VSSetConstantBuffers(0, 14, cb[a.strip ? 1 : 0]);
        c->PSSetShader(a.ps, 0, 0);
    };
    auto draw = [&](const Variant &a) {
        if (a.strip || plain) {
            c->Draw(a.strip ? a.strip : plain, 0);
        } else {
            c->DrawIndexed(6, 0, 0);
        }
    };
    std::vector<std::vector<unsigned char>> img;
    float black[4]{};

    // Read back once per shader, outside the timestamp queries.
    for (auto &p : ps) {
        c->ClearRenderTargetView(rv, black);
        bind(p);
        draw(p);
        c->CopyResource(st, rt);
        D3D11_MAPPED_SUBRESOURCE q;
        CHECK(c->Map(st, 0, D3D11_MAP_READ, 0, &q));
        std::vector<unsigned char> o(bytes);
        for (UINT y = 0; y < h; ++y) {
            memcpy(&o[size_t(y) * row], (char *)q.pData + size_t(y) * q.RowPitch, row);
        }
        c->Unmap(st, 0);
        img.push_back(o);
    }

    // Rotate the starting variant each cycle. Discard warm-up and disjoint intervals.
    std::vector<std::vector<double>> tm(ps.size());
    for (int cycle = 0; cycle < 90; ++cycle) {
        for (size_t k = 0; k < ps.size(); ++k) {
            size_t i = (cycle + k) % ps.size();
            ID3D11Query *dj = query(D3D11_QUERY_TIMESTAMP_DISJOINT), *a = query(D3D11_QUERY_TIMESTAMP),
                        *z = query(D3D11_QUERY_TIMESTAMP);
            c->Begin(dj);
            bind(ps[i]);
            draw(ps[i]);
            c->End(a);
            for (int r = 0; r < 8; ++r) {
                draw(ps[i]);
            }
            c->End(z);
            c->End(dj);
            c->Flush();
            auto f = get<D3D11_QUERY_DATA_TIMESTAMP_DISJOINT>(dj);
            auto x = get<UINT64>(a), y = get<UINT64>(z);
            if (cycle > 14 && !f.Disjoint) {
                tm[i].push_back((y - x) * 125.0 / f.Frequency);
            }
            dj->Release();
            a->Release();
            z->Release();
        }
    }
    {
        auto g = load(base + ".out");
        if (g.size() != img[0].size()) {
            puts("Capture size mismatch");
            return 5;
        }
        if (!bgra) {
            size_t off = 0;
            for (size_t i = 0; i < g.size(); i += bpp) {
                off += memcmp(&g[i], &img[0][i], bpp) != 0;
            }
            printf("%s %s  baseline vs capture, pixels that differ: %zu of %zu\n", dir.c_str(), pass.c_str(), off, g.size() / bpp);
        }
        size_t df[4]{};
        for (size_t i = 0; bgra && i < g.size(); ++i) {
            df[i % 4] += abs((int)(unsigned char)g[i] - img[0][i]) > 1;
        }
        if (bgra) printf("%s %s  baseline vs capture, pixels off by >1 in BGRA: %zu %zu %zu %zu\n", dir.c_str(),
               pass.c_str(), df[0], df[1], df[2], df[3]);
    }

    // Report median GPU time and compare every output to the first variant.
    double b0 = 0;
    for (size_t i = 0; i < ps.size(); ++i) {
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
        size_t df = 0;
        int mx = 0, over = 0;
        for (size_t p = 0; p < img[i].size(); p += bpp) {
            if (!bgra) {
                df += memcmp(&img[i][p], &img[0][p], bpp) != 0;
                continue;
            }
            int q = 0;
            for (int k = 0; k < 4; ++k) {
                q = std::max(q, abs((int)img[i][p + k] - img[0][p + k]));
            }
            df += q > 0;
            over += q > 8;
            mx = std::max(mx, q);
        }
        std::string nm = v[i + 3];
        printf("   %-34s %.4f ms  %+6.1f%%  p10 %.4f p90 %.4f  px differ %zu (>8/255: %d) max %d\n",
               nm.substr(nm.find_last_of("/\\") + 1).c_str(), md, 100 * (md / b0 - 1), x[x.size() / 10],
               x[x.size() * 9 / 10], df, over, mx);
    }
    return 0;
}
