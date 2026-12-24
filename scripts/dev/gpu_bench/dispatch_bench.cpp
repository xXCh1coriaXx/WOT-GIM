// dispatch_bench <frame dir> <pass> <baseline.dxbc> <variant.dxbc>...   GPU time and output difference of a compute
// pass saved by extract.py --dispatch. Variants may use another thread group size: the group count follows from it.
#define NOMINMAX
#include "../bench_adapter.h"
#include <d3d11.h>
#include <algorithm>
#include <fstream>
#include <sstream>
#include <string>
#include <vector>
#define CHECK(x)                                                                                             \
    do {                                                                                                     \
        HRESULT hr_ = (x);                                                                                   \
        if (FAILED(hr_)) {                                                                                   \
            printf("%s failed %08lx\n", #x, (unsigned long)hr_);                                             \
            exit(2);                                                                                         \
        }                                                                                                    \
    } while (0)
typedef std::vector<char> Bytes;

[[noreturn]] void fail(const std::string &why) {
    printf("%s\n", why.c_str());
    exit(4);
}

Bytes load(const std::string &p) {
    std::ifstream f(p, std::ios::binary);
    if (!f) {
        fail("missing " + p);
    }
    return Bytes(std::istreambuf_iterator<char>(f), {});
}

struct Format {
    const char *name;
    DXGI_FORMAT format;
    UINT bytes;
};
const Format kFormats[] = {
    {"R32G32B32A32_FLOAT", DXGI_FORMAT_R32G32B32A32_FLOAT, 16},
    {"R16G16B16A16_FLOAT", DXGI_FORMAT_R16G16B16A16_FLOAT, 8},
    {"R16G16B16A16_UNORM", DXGI_FORMAT_R16G16B16A16_UNORM, 8},
    {"R32G32_FLOAT", DXGI_FORMAT_R32G32_FLOAT, 8},
    {"R11G11B10_FLOAT", DXGI_FORMAT_R11G11B10_FLOAT, 4},
    {"R10G10B10A2_UNORM", DXGI_FORMAT_R10G10B10A2_UNORM, 4},
    {"R8G8B8A8_UNORM", DXGI_FORMAT_R8G8B8A8_UNORM, 4},
    {"B8G8R8A8_UNORM", DXGI_FORMAT_B8G8R8A8_UNORM, 4},
    {"R16G16_FLOAT", DXGI_FORMAT_R16G16_FLOAT, 4},
    {"R32_FLOAT", DXGI_FORMAT_R32_FLOAT, 4},
    {"R32_UINT", DXGI_FORMAT_R32_UINT, 4},
    {"R16_FLOAT", DXGI_FORMAT_R16_FLOAT, 2},
    {"R16_UNORM", DXGI_FORMAT_R16_UNORM, 2},
    {"R16_UINT", DXGI_FORMAT_R16_UINT, 2},
};

const Format &format(const std::string &name) {
    for (auto &f : kFormats) {
        if (name == f.name) {
            return f;
        }
    }
    fail("Unsupported format " + name);
}

// The thread group size: dcl_thread_group (opcode 155) in the shader's program chunk.
void groupSize(const Bytes &code, UINT size[3]) {
    auto u32 = [&](size_t at) {
        UINT v = 0;
        if (at + 4 > code.size()) {
            fail("Damaged shader");
        }
        memcpy(&v, &code[at], 4);
        return v;
    };
    if (code.size() < 32 || memcmp(code.data(), "DXBC", 4)) {
        fail("Not a compiled shader");
    }
    for (UINT i = 0; i < u32(28); ++i) {
        size_t at = u32(32 + 4 * i), end = at + 8 + u32(at + 4);
        if (memcmp(&code[at], "SHEX", 4) && memcmp(&code[at], "SHDR", 4)) {
            continue;
        }
        for (at += 16; at < end;) {
            UINT token = u32(at), opcode = token & 0x7ff, words = opcode == 53 ? u32(at + 4) : token >> 24 & 0x7f;
            if (opcode == 155) {
                for (int k = 0; k < 3; ++k) {
                    size[k] = u32(at + 4 + 4 * k);
                }
                return;
            }
            at += 4 * std::max(1u, words);
        }
    }
    fail("Not a compute shader");
}

struct Output {
    ID3D11Texture2D *start, *live, *staging;
    ID3D11UnorderedAccessView *view;
    UINT width, height, bytes;
    std::string file;
};

int main(int n, char **v) {
    if (n < 4) {
        puts("Usage: dispatch_bench <dir> <pass> <baseline.dxbc> <variant.dxbc> ...");
        return 1;
    }
    const std::string dir = v[1], pass = v[2];
    ID3D11Device *d;
    ID3D11DeviceContext *c;
    IDXGIAdapter1 *gpu = PickBenchAdapter();
    CHECK(D3D11CreateDevice(gpu, D3D_DRIVER_TYPE_UNKNOWN, 0, 0, 0, 0, D3D11_SDK_VERSION, &d, 0, &c));

    // Recreate the captured bindings.
    std::vector<Output> outputs;
    UINT threads[3] = {};
    std::ifstream manifest(dir + "/" + pass + ".txt");
    std::string line, kind;
    while (std::getline(manifest, line)) {
        std::istringstream s(line);
        UINT slot = 0, w = 0, h = 0, mips = 0, stride = 0;
        std::string file, name;
        s >> kind;
        if (kind == "threads") {
            s >> threads[0] >> threads[1] >> threads[2];
        } else if (kind == "cb") {
            s >> slot >> file;
            Bytes x = load(dir + "/" + file);
            x.resize((x.size() + 15) & ~size_t(15));
            D3D11_BUFFER_DESC z{(UINT)x.size(), D3D11_USAGE_DEFAULT, D3D11_BIND_CONSTANT_BUFFER, 0, 0, 0};
            D3D11_SUBRESOURCE_DATA data{x.data(), 0, 0};
            ID3D11Buffer *b;
            CHECK(d->CreateBuffer(&z, &data, &b));
            c->CSSetConstantBuffers(slot, 1, &b);
        } else if (kind == "sampler") {  // point or linear per axis, clamp or wrap: all that our compute passes use
            UINT min, mag, mip, clamp;
            s >> slot >> min >> mag >> mip >> clamp;
            D3D11_SAMPLER_DESC q{};
            q.Filter = D3D11_FILTER((min ? 0x10 : 0) | (mag ? 4 : 0) | (mip ? 1 : 0));
            q.AddressU = q.AddressV = q.AddressW = clamp ? D3D11_TEXTURE_ADDRESS_CLAMP : D3D11_TEXTURE_ADDRESS_WRAP;
            q.MaxAnisotropy = 1;
            q.ComparisonFunc = D3D11_COMPARISON_NEVER;
            q.MaxLOD = D3D11_FLOAT32_MAX;
            ID3D11SamplerState *o;
            CHECK(d->CreateSamplerState(&q, &o));
            c->CSSetSamplers(slot, 1, &o);
        } else if (kind == "buffer") {
            s >> slot >> file >> stride;
            Bytes x = load(dir + "/" + file);
            D3D11_BUFFER_DESC z{(UINT)x.size(), D3D11_USAGE_DEFAULT, D3D11_BIND_SHADER_RESOURCE, 0,
                                D3D11_RESOURCE_MISC_BUFFER_STRUCTURED, stride};
            D3D11_SUBRESOURCE_DATA data{x.data(), 0, 0};
            ID3D11Buffer *b;
            ID3D11ShaderResourceView *o;
            CHECK(d->CreateBuffer(&z, &data, &b));
            CHECK(d->CreateShaderResourceView(b, 0, &o));
            c->CSSetShaderResources(slot, 1, &o);
        } else if (kind == "tex" || kind == "uav") {  // only the bound mips are saved
            s >> slot >> file >> w >> h >> mips >> name;
            const Format &f = format(name);
            const bool output = kind == "uav";
            Bytes x = load(dir + "/" + file);
            D3D11_TEXTURE2D_DESC t{w, h, mips, 1, f.format, {1, 0}, D3D11_USAGE_DEFAULT, 0, 0, 0};
            t.BindFlags = output ? D3D11_BIND_UNORDERED_ACCESS : D3D11_BIND_SHADER_RESOURCE;
            std::vector<D3D11_SUBRESOURCE_DATA> data;
            size_t at = 0;
            for (UINT m = 0; m < mips; ++m) {
                const UINT row = std::max(1u, w >> m) * f.bytes;
                data.push_back({x.data() + at, row, 0});
                at += size_t(row) * std::max(1u, h >> m);
            }
            if (!s || !w || !h || !mips || (output && mips != 1) || at != x.size()) {
                fail("Bad texture: " + line);
            }
            ID3D11Texture2D *tex;
            CHECK(d->CreateTexture2D(&t, data.data(), &tex));
            if (output) {
                Output o{tex, 0, 0, 0, w, h, f.bytes, file};
                CHECK(d->CreateTexture2D(&t, 0, &o.live));
                CHECK(d->CreateUnorderedAccessView(o.live, 0, &o.view));
                t.Usage = D3D11_USAGE_STAGING;
                t.BindFlags = 0;
                t.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
                CHECK(d->CreateTexture2D(&t, 0, &o.staging));
                c->CSSetUnorderedAccessViews(slot, 1, &o.view, 0);
                outputs.push_back(o);
            } else {
                ID3D11ShaderResourceView *o;
                CHECK(d->CreateShaderResourceView(tex, 0, &o));
                c->CSSetShaderResources(slot, 1, &o);
            }
        } else {
            fail("Bad line: " + line);
        }
        if (!s) {
            fail("Bad line: " + line);
        }
    }
    if (outputs.empty() || !threads[0] || !threads[1] || !threads[2]) {
        fail("Missing or incomplete compute manifest");
    }

    struct Variant {
        ID3D11ComputeShader *cs;
        UINT groups[3];
        std::vector<Bytes> out;
        std::vector<double> ms;
    };
    std::vector<Variant> variants;
    for (int i = 3; i < n; ++i) {
        Bytes code = load(v[i]);
        Variant x{};
        UINT size[3] = {};
        groupSize(code, size);
        CHECK(d->CreateComputeShader(code.data(), code.size(), 0, &x.cs));
        for (int k = 0; k < 3; ++k) {
            // The captured count rounds the output size up to whole groups. Round the size itself, not that count.
            UINT extent = threads[k];
            if (k < 2) {
                const UINT edge = k ? outputs[0].height : outputs[0].width;
                UINT base[3];
                groupSize(load(v[3]), base);
                if (extent >= edge && extent - edge < base[k]) {
                    extent = edge;
                }
            }
            x.groups[k] = (extent + size[k] - 1) / size[k];
        }
        variants.push_back(x);
    }
    auto run = [&](const Variant &x) {
        c->CSSetShader(x.cs, 0, 0);
        c->Dispatch(x.groups[0], x.groups[1], x.groups[2]);
    };

    // One run per shader from the captured starting contents, read back outside the timestamp queries.
    for (auto &x : variants) {
        for (auto &o : outputs) {
            c->CopyResource(o.live, o.start);
        }
        run(x);
        for (auto &o : outputs) {
            c->CopyResource(o.staging, o.live);
            D3D11_MAPPED_SUBRESOURCE q;
            CHECK(c->Map(o.staging, 0, D3D11_MAP_READ, 0, &q));
            Bytes b(size_t(o.width) * o.height * o.bytes);
            for (UINT y = 0; y < o.height; ++y) {
                memcpy(&b[size_t(y) * o.width * o.bytes], (char *)q.pData + size_t(y) * q.RowPitch, o.width * o.bytes);
            }
            c->Unmap(o.staging, 0);
            x.out.push_back(b);
        }
    }

    auto query = [&](D3D11_QUERY type) {
        ID3D11Query *q;
        D3D11_QUERY_DESC a{type, 0};
        CHECK(d->CreateQuery(&a, &q));
        return q;
    };
    auto get = [&](ID3D11Query *q, auto value) {
        HRESULT hr;
        while ((hr = c->GetData(q, &value, sizeof value, 0)) == S_FALSE) {
            Sleep(0);
        }
        CHECK(hr);
        return value;
    };
    ID3D11Query *disjoint = query(D3D11_QUERY_TIMESTAMP_DISJOINT), *a = query(D3D11_QUERY_TIMESTAMP),
                *z = query(D3D11_QUERY_TIMESTAMP);
    // Rotate the starting variant each cycle. Discard warm-up and disjoint intervals, as in pass_bench.
    for (size_t cycle = 0; cycle < 90; ++cycle) {
        for (size_t k = 0; k < variants.size(); ++k) {
            Variant &x = variants[(cycle + k) % variants.size()];
            c->Begin(disjoint);
            run(x);
            c->End(a);
            for (int r = 0; r < 8; ++r) {
                run(x);
            }
            c->End(z);
            c->End(disjoint);
            c->Flush();
            auto f = get(disjoint, D3D11_QUERY_DATA_TIMESTAMP_DISJOINT{});
            UINT64 from = get(a, UINT64{}), to = get(z, UINT64{});
            if (cycle > 14 && !f.Disjoint && f.Frequency) {
                x.ms.push_back((to - from) * 125.0 / f.Frequency);
            }
        }
    }

    auto differ = [](const Bytes &p, const Bytes &q, UINT texel) {
        size_t count = 0;
        for (size_t i = 0; i < p.size(); i += texel) {
            count += memcmp(&p[i], &q[i], texel) != 0;
        }
        return count;
    };
    printf("%s %s  baseline vs capture, texels that differ:", dir.c_str(), pass.c_str());
    for (size_t k = 0; k < outputs.size(); ++k) {
        Bytes captured = load(dir + "/" + outputs[k].file + ".after");
        if (captured.size() != variants[0].out[k].size()) {
            fail("Capture size mismatch");
        }
        printf(" %zu", differ(captured, variants[0].out[k], outputs[k].bytes));
    }
    puts("");
    double base = 0;
    for (size_t i = 0; i < variants.size(); ++i) {
        auto &x = variants[i];
        if (x.ms.empty()) {
            fail("No valid GPU timestamps");
        }
        std::sort(x.ms.begin(), x.ms.end());
        const double median = x.ms[x.ms.size() / 2];
        base = i ? base : median;
        std::string name = v[i + 3];
        printf("   %-34s %.4f ms  %+6.1f%%  p10 %.4f p90 %.4f  groups %ux%ux%u  texels differ",
               name.substr(name.find_last_of("/\\") + 1).c_str(), median, 100 * (median / base - 1),
               x.ms[x.ms.size() / 10], x.ms[x.ms.size() * 9 / 10], x.groups[0], x.groups[1], x.groups[2]);
        for (size_t k = 0; k < outputs.size(); ++k) {
            printf(" %zu", differ(x.out[k], variants[0].out[k], outputs[k].bytes));
        }
        puts("");
    }
    return 0;
}
