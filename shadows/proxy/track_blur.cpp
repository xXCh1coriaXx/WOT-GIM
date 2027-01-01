#include "track_blur.h"

#include "cinema.h"
#include "config.h"
#include "shader_override.h"
#include "track_blur_dxbc.h"
#include "track_mud_mesh.h"

#include <math.h>
#include <string.h>

namespace track_blur {
namespace {

using track_mud::Kind;

// Sizes and places as in track_mud.cpp, which checks them against each shader's reflection data.
constexpr UINT kViewSize = 1184, kFrameSize = 1136, kFrameTime = 32;
constexpr UINT kInstanceSlot = 9, kInstanceStride = 36, kLinkStride = 32, kWheelStride = 40, kHubSlot = 12;
constexpr UINT kMaxCapture = 8u << 20;
constexpr uint32_t kGradingGapMs = 1000;  // no finished picture for this long: nothing would use the motion
constexpr UINT kCell = 8;                 // CELL in track_blur.hlsl
constexpr UINT kCoverSlot = 3;            // g_revealage of gpu_particles/resolve_oit #4
constexpr float kLongest = .03f;          // half of the longest trail, as a share of the picture's height
constexpr float kLongestShutter = 1.0f / 80;  // seconds, at a strength of 100%
constexpr float kMostFrames = 40;         // that one exposure can last

struct Constants {
    float area[4];
    float size[2];
    float shutter, longest;
    float pace, unused[3];
};
static_assert(sizeof(Constants) == 48, "cbuffer Blur");

// The vertices of a wheel draw, read once on a thread of the system's pool. Whoever lets go last deletes it.
struct Job {
    volatile LONG owners = 1, done = 0;
    std::vector<uint8_t> vertices;
    std::vector<uint16_t> indices;
    float hubs[256][4] = {};  // per bone: the middle of its wheel, 1
    bool any = false;
    void Drop() {
        if (InterlockedDecrement(&owners) == 0) delete this;
    }
};

void CALLBACK FindHubs(PTP_CALLBACK_INSTANCE, void* context) {
    Job* job = static_cast<Job*>(context);
    const track_mud::Chassis chassis =
        track_mud::ReadChassis(job->vertices.data(), job->vertices.size() / kWheelStride, job->indices.data(), job->indices.size());
    for (const track_mud::Wheel& w : chassis.wheels) {
        const float hub[4] = {w.x, w.y, w.z, 1};
        std::memcpy(job->hubs[w.bone], hub, sizeof(hub));
        job->any = true;
    }
    InterlockedExchange(&job->done, 1);
    job->Drop();
}

// One wheel mesh of the game and where its wheels turn.
struct Wheels {
    enum Stage { New, CopyIndices, CopyVertices, Reading, Ready, None };
    ID3D11Buffer *vb = nullptr, *ib = nullptr;
    UINT vbOffset = 0, ibOffset = 0, start = 0, count = 0;
    INT base = 0;
    Stage stage = New;
    uint32_t usedFrame = 0;
    ID3D11Buffer* staging = nullptr;
    Job* job = nullptr;
    ID3D11Buffer* hubs = nullptr;
    void Release() {
        SafeRelease(vb);
        SafeRelease(ib);
        SafeRelease(staging);
        SafeRelease(hubs);
        if (job) job->Drop();
        *this = Wheels();
    }
};

DXGI_FORMAT ReadableDepth(DXGI_FORMAT format) {
    switch (format) {
        case DXGI_FORMAT_R32_TYPELESS: return DXGI_FORMAT_R32_FLOAT;
        case DXGI_FORMAT_R24G8_TYPELESS: return DXGI_FORMAT_R24_UNORM_X8_TYPELESS;
        case DXGI_FORMAT_R32G8X24_TYPELESS: return DXGI_FORMAT_R32_FLOAT_X8X24_TYPELESS;
        case DXGI_FORMAT_R16_TYPELESS: return DXGI_FORMAT_R16_UNORM;
        default: return DXGI_FORMAT_UNKNOWN;
    }
}

struct SavedTargets {
    ID3D11RenderTargetView* targets[D3D11_SIMULTANEOUS_RENDER_TARGET_COUNT] = {};
    ID3D11DepthStencilView* depth = nullptr;
    ID3D11BlendState* blend = nullptr;
    float factor[4] = {};
    UINT mask = 0, stencil = 0;
    ID3D11DepthStencilState* depthState = nullptr;
    ID3D11RasterizerState* raster = nullptr;
    ID3D11VertexShader* vs = nullptr;
    ID3D11PixelShader* ps = nullptr;
    ID3D11Buffer* hubs = nullptr;  // what the game has there

    void Get(ID3D11DeviceContext* ctx) {
        ctx->OMGetRenderTargets(ARRAYSIZE(targets), targets, &depth);
        ctx->OMGetBlendState(&blend, factor, &mask);
        ctx->OMGetDepthStencilState(&depthState, &stencil);
        ctx->RSGetState(&raster);
        ctx->VSGetShader(&vs, nullptr, nullptr);
        ctx->PSGetShader(&ps, nullptr, nullptr);
        ctx->VSGetConstantBuffers(kHubSlot, 1, &hubs);
    }
    void Set(ID3D11DeviceContext* ctx) {
        UINT count = 0;
        for (UINT i = 0; i < ARRAYSIZE(targets); ++i) {
            if (targets[i]) count = i + 1;
        }
        ctx->OMSetRenderTargets(count, targets, depth);
        ctx->OMSetBlendState(blend, factor, mask);
        ctx->OMSetDepthStencilState(depthState, stencil);
        ctx->RSSetState(raster);
        ctx->VSSetShader(vs, nullptr, 0);
        ctx->PSSetShader(ps, nullptr, 0);
        ctx->VSSetConstantBuffers(kHubSlot, 1, &hubs);
        for (ID3D11RenderTargetView*& t : targets) SafeRelease(t);
        SafeRelease(depth);
        SafeRelease(blend);
        SafeRelease(depthState);
        SafeRelease(raster);
        SafeRelease(vs);
        SafeRelease(ps);
        SafeRelease(hubs);
    }
};

double Seconds() {
    LARGE_INTEGER now, rate;
    QueryPerformanceCounter(&now);
    QueryPerformanceFrequency(&rate);
    return static_cast<double>(now.QuadPart) / static_cast<double>(rate.QuadPart);
}

}  // namespace

struct State {
    explicit State(ID3D11Device* d) : device(d) {}

    ID3D11Device* device;
    bool broken = false, logged = false, loggedTime = false;
    ID3D11VertexShader *linkVs = nullptr, *wheelVs = nullptr, *linkClumpVs = nullptr, *wheelClumpVs = nullptr, *wholeVs = nullptr, *tileVs = nullptr;
    ID3D11PixelShader *movingPs = nullptr, *cellsPs = nullptr, *tilesPs = nullptr, *aroundPs = nullptr, *blurPs = nullptr;
    ID3D11InputLayout *linkLayout = nullptr, *wheelLayout = nullptr;
    ID3D11Buffer *constants = nullptr, *view = nullptr;
    ID3D11DepthStencilState *less = nullptr, *greater = nullptr, *noDepth = nullptr;

    struct Raster {
        ID3D11RasterizerState *game, *biased;
        INT bias;
    };
    Raster rasters[8] = {};
    UINT nextRaster = 0;

    // This frame's motion.
    bool fresh = false;  // drawn into and not used yet
    bool mud = false;    // the last redraw went well, so the mud on the same part may follow
    ID3D11Buffer* hubs = nullptr;  // of that part, null for links. Owned by `wheels`
    cinema::Target moved, depth;
    ID3D11Texture2D* scene = nullptr;  // the game's depth buffer
    ID3D11ShaderResourceView* sceneView = nullptr;
    ID3D11ShaderResourceView* cover = nullptr;  // of this frame's particles; the game's own
    bool floatDepth = false;
    D3D11_VIEWPORT area = {};

    cinema::Target picture, cells, tiles, around;
    UINT width = 0, height = 0;
    DXGI_FORMAT format = DXGI_FORMAT_UNKNOWN;
    float longest = 0;

    Wheels wheels[128];
    SavedTargets saved;

    // Seconds per frame, in the game's time where it can be read: a slowed down replay keeps its blur.
    struct Sample {
        ID3D11Buffer* staging = nullptr;
        uint32_t frame = 0;
        bool waiting = false;
    };
    Sample samples[4];
    UINT nextSample = 0;
    uint32_t gameFrame = 0, realFrame = 0;
    float gameTime = 0;
    double realTime = 0;
    float gameStep = 0, realStep = 0;
    uint32_t steps = 0;
    ID3D11Buffer* clocks[2] = {};  // the game's own clock in this frame and the last one, for the shaders
    UINT clock = 0;

    void Fail(const char* why) {
        broken = true;
        ProxyLog(0, "Track blur: off, %s", why);
    }

    void MakePipeline() {
        const D3D11_INPUT_ELEMENT_DESC link[] = {
            {"POSITION", 0, DXGI_FORMAT_R32G32B32_FLOAT, 0, 0, D3D11_INPUT_PER_VERTEX_DATA, 0},
            {"TEXCOORD", 7, DXGI_FORMAT_R32G32B32_FLOAT, kInstanceSlot, 0, D3D11_INPUT_PER_INSTANCE_DATA, 1},
            {"TEXCOORD", 8, DXGI_FORMAT_R32G32B32_FLOAT, kInstanceSlot, 12, D3D11_INPUT_PER_INSTANCE_DATA, 1},
        };
        const D3D11_INPUT_ELEMENT_DESC wheel[] = {
            {"POSITION", 0, DXGI_FORMAT_R32G32B32_FLOAT, 0, 0, D3D11_INPUT_PER_VERTEX_DATA, 0},
            {"BLENDINDICES", 0, DXGI_FORMAT_R8G8B8A8_UINT, 0, 24, D3D11_INPUT_PER_VERTEX_DATA, 0},
            {"BLENDWEIGHT", 0, DXGI_FORMAT_R8G8B8A8_UNORM, 0, 28, D3D11_INPUT_PER_VERTEX_DATA, 0},
        };
        bool ok = SUCCEEDED(CREATE_PROXY_SHADER(device, CreateVertexShader, kTrackBlurLinkVs, &linkVs)) &&
                  SUCCEEDED(CREATE_PROXY_SHADER(device, CreateVertexShader, kTrackBlurWheelVs, &wheelVs)) &&
                  SUCCEEDED(CREATE_PROXY_SHADER(device, CreateVertexShader, kTrackBlurLinkClumpVs, &linkClumpVs)) &&
                  SUCCEEDED(CREATE_PROXY_SHADER(device, CreateVertexShader, kTrackBlurWheelClumpVs, &wheelClumpVs)) &&
                  SUCCEEDED(CREATE_PROXY_SHADER(device, CreateVertexShader, kTrackBlurVs, &wholeVs)) &&
                  SUCCEEDED(CREATE_PROXY_SHADER(device, CreateVertexShader, kTrackBlurTileVs, &tileVs)) &&
                  SUCCEEDED(CREATE_PROXY_SHADER(device, CreatePixelShader, kTrackBlurMovingPs, &movingPs)) &&
                  SUCCEEDED(CREATE_PROXY_SHADER(device, CreatePixelShader, kTrackBlurCellsPs, &cellsPs)) &&
                  SUCCEEDED(CREATE_PROXY_SHADER(device, CreatePixelShader, kTrackBlurTilesPs, &tilesPs)) &&
                  SUCCEEDED(CREATE_PROXY_SHADER(device, CreatePixelShader, kTrackBlurAroundPs, &aroundPs)) &&
                  SUCCEEDED(CREATE_PROXY_SHADER(device, CreatePixelShader, kTrackBlurPs, &blurPs)) &&
                  SUCCEEDED(device->CreateInputLayout(link, ARRAYSIZE(link), kTrackBlurLinkVs, sizeof(kTrackBlurLinkVs), &linkLayout)) &&
                  SUCCEEDED(device->CreateInputLayout(wheel, ARRAYSIZE(wheel), kTrackBlurWheelVs, sizeof(kTrackBlurWheelVs), &wheelLayout));
        D3D11_BUFFER_DESC cb = {sizeof(Constants), D3D11_USAGE_DEFAULT, D3D11_BIND_CONSTANT_BUFFER, 0, 0, 0};
        ok = ok && SUCCEEDED(device->CreateBuffer(&cb, nullptr, &constants));
        cb.ByteWidth = kViewSize;
        ok = ok && SUCCEEDED(device->CreateBuffer(&cb, nullptr, &view));
        cb.ByteWidth = kFrameSize;
        for (ID3D11Buffer*& b : clocks) ok = ok && SUCCEEDED(device->CreateBuffer(&cb, nullptr, &b));
        D3D11_DEPTH_STENCIL_DESC state = {};
        state.DepthFunc = D3D11_COMPARISON_ALWAYS;
        ok = ok && SUCCEEDED(device->CreateDepthStencilState(&state, &noDepth));
        state.DepthEnable = TRUE;
        state.DepthFunc = D3D11_COMPARISON_LESS_EQUAL;
        ok = ok && SUCCEEDED(device->CreateDepthStencilState(&state, &less));
        state.DepthFunc = D3D11_COMPARISON_GREATER_EQUAL;
        ok = ok && SUCCEEDED(device->CreateDepthStencilState(&state, &greater));
        if (!ok) Fail("its shaders cannot be made");
    }

    // The first track or wheel since the last blur.
    bool BeginFrame(ID3D11DeviceContext* ctx, ID3D11Texture2D* target, uint32_t frame) {
        if (target != scene) {
            D3D11_TEXTURE2D_DESC desc = {};
            target->GetDesc(&desc);
            const DXGI_FORMAT readable = ReadableDepth(desc.Format);
            // Other small targets can come by, so nothing is given up for good here.
            if (desc.SampleDesc.Count != 1 || desc.ArraySize != 1 || readable == DXGI_FORMAT_UNKNOWN || !(desc.BindFlags & D3D11_BIND_SHADER_RESOURCE)) {
                if (!logged) ProxyLog(1, "Track blur: this depth buffer cannot be read (format %d, bind %u)", desc.Format, desc.BindFlags);
                logged = true;
                return false;
            }
            SafeRelease(sceneView);
            SafeRelease(scene);
            moved.Release();
            depth.Release();
            D3D11_SHADER_RESOURCE_VIEW_DESC srv = {};
            srv.Format = readable;
            srv.ViewDimension = D3D11_SRV_DIMENSION_TEXTURE2D;
            srv.Texture2D.MipLevels = 1;
            if (FAILED(device->CreateShaderResourceView(target, &srv, &sceneView)) ||
                !moved.Create(device, desc.Width, desc.Height, DXGI_FORMAT_R16G16_FLOAT) ||
                !depth.Create(device, desc.Width, desc.Height, DXGI_FORMAT_R32_FLOAT)) {
                Fail("no memory for its targets");
                return false;
            }
            scene = target;
            scene->AddRef();
            floatDepth = readable != DXGI_FORMAT_R24_UNORM_X8_TYPELESS && readable != DXGI_FORMAT_R16_UNORM;
        }
        ID3D11Buffer* game[2] = {};
        ctx->VSGetConstantBuffers(1, 2, game);
        D3D11_BUFFER_DESC desc = {};
        if (game[1]) game[1]->GetDesc(&desc);
        const bool ok = desc.ByteWidth == kViewSize;
        if (ok) {
            ctx->CopyResource(view, game[1]);
            Time(ctx, game[0], frame);
            UINT one = 1;
            ctx->RSGetViewports(&one, &area);
            const float still[4] = {}, nowhere[4] = {-1, -1, -1, -1};
            ctx->ClearRenderTargetView(moved.rtv, still);
            ctx->ClearRenderTargetView(depth.rtv, nowhere);
            fresh = true;
        }
        SafeRelease(game[0]);
        SafeRelease(game[1]);
        return ok;
    }

    void Time(ID3D11DeviceContext* ctx, ID3D11Buffer* perFrame, uint32_t frame) {
        const double now = Seconds();
        auto smooth = [](float& step, double span, uint32_t frames) {
            if (!frames || frames > 1000) return;
            const float s = static_cast<float>(span / frames);
            if (!(s > 1e-5f && s < .25f)) return;  // paused, rewound or stuck: the last pace holds
            // A single stutter must not shorten the trails of the frames after it.
            const float most = step * .5f, off = s - step;
            step = step > 0 ? step + (off > most ? most : off < -most ? -most : off) * .15f : s;
        };
        if (realTime > 0) smooth(realStep, now - realTime, frame - realFrame);
        realTime = now;
        realFrame = frame;

        // In the order they were written, without waiting for the card.
        for (UINT i = 0; i < ARRAYSIZE(samples); ++i) {
            Sample& s = samples[(nextSample + i) % ARRAYSIZE(samples)];
            if (!s.waiting) continue;
            D3D11_MAPPED_SUBRESOURCE mapped = {};
            const HRESULT hr = ctx->Map(s.staging, 0, D3D11_MAP_READ, D3D11_MAP_FLAG_DO_NOT_WAIT, &mapped);
            if (hr == DXGI_ERROR_WAS_STILL_DRAWING) break;
            s.waiting = false;
            if (FAILED(hr)) continue;
            float t = 0;
            memcpy(&t, static_cast<const uint8_t*>(mapped.pData) + kFrameTime, sizeof(t));
            ctx->Unmap(s.staging, 0);
            if (gameFrame) smooth(gameStep, static_cast<double>(t) - gameTime, s.frame - gameFrame);
            gameTime = t;
            gameFrame = s.frame;
            if (++steps == 120 && !loggedTime) {
                loggedTime = true;
                ProxyLog(1, "Track blur: %.2f ms per frame in the game's time, %.2f ms in real time", gameStep * 1e3f, realStep * 1e3f);
            }
        }
        D3D11_BUFFER_DESC desc = {};
        if (perFrame) perFrame->GetDesc(&desc);
        Sample& s = samples[nextSample];
        if (desc.ByteWidth != kFrameSize) return;
        clock ^= 1;
        ctx->CopyResource(clocks[clock], perFrame);
        if (s.waiting) return;
        if (!s.staging) {
            const D3D11_BUFFER_DESC staging = {kFrameSize, D3D11_USAGE_STAGING, 0, D3D11_CPU_ACCESS_READ, 0, 0};
            if (FAILED(device->CreateBuffer(&staging, nullptr, &s.staging))) return;
        }
        ctx->CopyResource(s.staging, perFrame);
        s.frame = frame;
        s.waiting = true;
        nextSample = (nextSample + 1) % ARRAYSIZE(samples);
    }

    bool CopyRange(ID3D11DeviceContext* ctx, Wheels& w, ID3D11Buffer* from, uint64_t offset, uint64_t bytes) {
        D3D11_BUFFER_DESC desc = {};
        from->GetDesc(&desc);
        if (!bytes || bytes > kMaxCapture || offset + bytes > desc.ByteWidth) return false;
        const D3D11_BUFFER_DESC staging = {static_cast<UINT>(bytes), D3D11_USAGE_STAGING, 0, D3D11_CPU_ACCESS_READ, 0, 0};
        SafeRelease(w.staging);
        if (FAILED(device->CreateBuffer(&staging, nullptr, &w.staging))) return false;
        const D3D11_BOX box = {static_cast<UINT>(offset), 0, 0, static_cast<UINT>(offset + bytes), 1, 1};
        ctx->CopySubresourceRegion(w.staging, 0, 0, 0, 0, from, 0, &box);
        return true;
    }

    // The middle of each wheel, by bone: null until that is known, or when there are no wheels (gun barrels use the same shader).
    ID3D11Buffer* Hubs(ID3D11DeviceContext* ctx, ID3D11Buffer* vb, UINT vbOffset, ID3D11Buffer* ib, UINT ibOffset, UINT start, UINT count,
                             INT base, uint32_t frame) {
        Wheels *w = nullptr, *oldest = &wheels[0];
        for (Wheels& each : wheels) {
            if (each.vb == vb && each.ib == ib && each.vbOffset == vbOffset && each.ibOffset == ibOffset && each.start == start &&
                each.count == count && each.base == base) {
                w = &each;
                break;
            }
            if (!each.vb ? oldest->vb != nullptr : oldest->vb && frame - each.usedFrame > frame - oldest->usedFrame) oldest = &each;
        }
        if (!w) {
            if (oldest->vb && frame - oldest->usedFrame < 2) return nullptr;  // all in use: throwing one out each time would leave none ready
            w = oldest;
            w->Release();
            vb->AddRef();
            ib->AddRef();
            w->vb = vb;
            w->ib = ib;
            w->vbOffset = vbOffset;
            w->ibOffset = ibOffset;
            w->start = start;
            w->count = count;
            w->base = base;
        }
        w->usedFrame = frame;
        if (w->stage < Wheels::Ready && !Read(ctx, *w)) {
            w->stage = Wheels::None;
            SafeRelease(w->staging);
            if (w->job) w->job->Drop();
            w->job = nullptr;
        }
        return w->hubs;
    }

    // One step per draw. False: this mesh stays sharp.
    bool Read(ID3D11DeviceContext* ctx, Wheels& w) {
        if (w.stage == Wheels::New) {
            w.stage = Wheels::CopyIndices;
            return CopyRange(ctx, w, w.ib, w.ibOffset + 2ull * w.start, 2ull * w.count);
        }
        if (w.stage == Wheels::Reading) {
            if (!__atomic_load_n(&w.job->done, __ATOMIC_ACQUIRE)) return true;
            const D3D11_BUFFER_DESC desc = {sizeof(w.job->hubs), D3D11_USAGE_IMMUTABLE, D3D11_BIND_CONSTANT_BUFFER, 0, 0, 0};
            const D3D11_SUBRESOURCE_DATA data = {w.job->hubs, 0, 0};
            if (!w.job->any || FAILED(device->CreateBuffer(&desc, &data, &w.hubs))) return false;
            w.stage = Wheels::Ready;
            w.job->Drop();
            w.job = nullptr;
            return true;
        }
        D3D11_MAPPED_SUBRESOURCE mapped = {};
        const HRESULT hr = ctx->Map(w.staging, 0, D3D11_MAP_READ, D3D11_MAP_FLAG_DO_NOT_WAIT, &mapped);
        if (hr == DXGI_ERROR_WAS_STILL_DRAWING) return true;
        if (FAILED(hr)) return false;
        if (w.stage == Wheels::CopyIndices) {
            w.job = new Job;
            const uint16_t* data = static_cast<const uint16_t*>(mapped.pData);
            w.job->indices.assign(data, data + w.count);
            ctx->Unmap(w.staging, 0);
            uint16_t low = 0xffff, high = 0;
            for (uint16_t i : w.job->indices) {
                low = i < low ? i : low;
                high = i > high ? i : high;
            }
            for (uint16_t& i : w.job->indices) i = static_cast<uint16_t>(i - low);
            const int64_t first = static_cast<int64_t>(w.base) + low;
            w.stage = Wheels::CopyVertices;
            return first >= 0 && CopyRange(ctx, w, w.vb, w.vbOffset + static_cast<uint64_t>(first) * kWheelStride, (high - low + 1ull) * kWheelStride);
        }
        D3D11_BUFFER_DESC desc = {};
        w.staging->GetDesc(&desc);
        const uint8_t* data = static_cast<const uint8_t*>(mapped.pData);
        w.job->vertices.assign(data, data + desc.ByteWidth);
        ctx->Unmap(w.staging, 0);
        SafeRelease(w.staging);
        w.stage = Wheels::Reading;
        InterlockedIncrement(&w.job->owners);
        if (TrySubmitThreadpoolCallback(FindHubs, w.job, nullptr)) return true;
        w.job->Drop();
        return false;
    }

    // Our shaders place the vertices like the game's, but not to the last bit. So the repeat is moved a little towards the viewer.
    // What that lets through is sorted out later against the finished depth buffer.
    ID3D11RasterizerState* Biased(ID3D11RasterizerState* game, bool reversed) {
        const INT bias = (reversed ? 1 : -1) * (reversed && floatDepth ? 1024 : 32);
        for (const Raster& r : rasters) {
            if (r.biased && r.game == game && r.bias == bias) return r.biased;
        }
        D3D11_RASTERIZER_DESC desc = {};
        desc.FillMode = D3D11_FILL_SOLID;
        desc.CullMode = D3D11_CULL_BACK;
        desc.DepthClipEnable = TRUE;
        if (game) game->GetDesc(&desc);
        desc.DepthBias += bias;
        desc.SlopeScaledDepthBias += reversed ? .25f : -.25f;
        ID3D11RasterizerState* biased = nullptr;
        if (FAILED(device->CreateRasterizerState(&desc, &biased))) return nullptr;
        Raster& r = rasters[nextRaster++ % ARRAYSIZE(rasters)];
        SafeRelease(r.game);
        SafeRelease(r.biased);
        if (game) game->AddRef();
        r = {game, biased, bias};
        return biased;
    }

    bool Begin(ID3D11DeviceContext* ctx, ID3D11VertexShader* vs) {
        saved.Get(ctx);
        D3D11_DEPTH_STENCIL_DESC desc = {};
        desc.DepthEnable = TRUE;
        desc.DepthFunc = D3D11_COMPARISON_LESS;
        if (saved.depthState) saved.depthState->GetDesc(&desc);
        const bool reversed = desc.DepthFunc == D3D11_COMPARISON_GREATER || desc.DepthFunc == D3D11_COMPARISON_GREATER_EQUAL;
        const bool usual = desc.DepthFunc == D3D11_COMPARISON_LESS || desc.DepthFunc == D3D11_COMPARISON_LESS_EQUAL;
        ID3D11RasterizerState* raster = desc.DepthEnable && (reversed || usual) ? Biased(saved.raster, reversed) : nullptr;
        if (!raster) {
            saved.Set(ctx);
            return false;
        }
        ID3D11RenderTargetView* targets[2] = {moved.rtv, depth.rtv};
        ctx->OMSetRenderTargets(2, targets, saved.depth);
        ctx->OMSetBlendState(nullptr, nullptr, 0xffffffffu);
        ctx->OMSetDepthStencilState(reversed ? greater : less, 0);
        ctx->RSSetState(raster);
        ctx->VSSetShader(vs, nullptr, 0);
        ctx->PSSetShader(movingPs, nullptr, 0);
        return true;
    }

    bool EnsurePicture(UINT w, UINT h, DXGI_FORMAT f) {
        if (picture.texture && w == width && h == height && f == format) return true;
        picture.Release();
        cells.Release();
        tiles.Release();
        around.Release();
        width = w;
        height = h;
        format = f;
        longest = floorf(kLongest * static_cast<float>(h));
        if (longest < 4) longest = 4;
        const UINT across = static_cast<UINT>(ceilf(static_cast<float>(w) / longest)), down = static_cast<UINT>(ceilf(static_cast<float>(h) / longest));
        const UINT cellsAcross = (w + kCell - 1) / kCell, cellsDown = (h + kCell - 1) / kCell;
        const bool ok = picture.Create(device, w, h, f) && cells.Create(device, cellsAcross, cellsDown, DXGI_FORMAT_R16G16_FLOAT) &&
                        tiles.Create(device, across, down, DXGI_FORMAT_R16G16_FLOAT) &&
                        around.Create(device, across, down, DXGI_FORMAT_R16G16_FLOAT);
        if (!ok) Fail("the finished picture cannot be copied");
        return ok;
    }

    // The game lays its particles over the scene. What they cover it with stays readable until the next frame.
    void Cover(ID3D11DeviceContext* ctx) {
        SafeRelease(cover);
        ctx->PSGetShaderResources(kCoverSlot, 1, &cover);
        if (!cover) return;
        ID3D11Resource* resource = nullptr;
        cover->GetResource(&resource);
        D3D11_SHADER_RESOURCE_VIEW_DESC srv = {};
        cover->GetDesc(&srv);
        bool fits = false;
        if (srv.ViewDimension == D3D11_SRV_DIMENSION_TEXTURE2D) {
            D3D11_TEXTURE2D_DESC a = {}, b = {};
            static_cast<ID3D11Texture2D*>(resource)->GetDesc(&a);
            scene->GetDesc(&b);
            fits = a.Width == b.Width && a.Height == b.Height;
        }
        resource->Release();
        if (!fits) SafeRelease(cover);
    }

    void Blur(ID3D11DeviceContext* ctx) {
        SavedTargets game;
        game.Get(ctx);
        D3D11_VIEWPORT viewports[D3D11_VIEWPORT_AND_SCISSORRECT_OBJECT_COUNT_PER_PIPELINE] = {};
        UINT viewportCount = ARRAYSIZE(viewports);
        ctx->RSGetViewports(&viewportCount, viewports);
        ID3D11Texture2D* target = nullptr;
        D3D11_RENDER_TARGET_VIEW_DESC targetView = {};
        D3D11_TEXTURE2D_DESC desc = {};
        if (game.targets[0]) {
            game.targets[0]->GetDesc(&targetView);
            ID3D11Resource* resource = nullptr;
            game.targets[0]->GetResource(&resource);
            if (targetView.ViewDimension == D3D11_RTV_DIMENSION_TEXTURE2D && targetView.Texture2D.MipSlice == 0) {
                target = static_cast<ID3D11Texture2D*>(resource);
                target->GetDesc(&desc);
            } else {
                SafeRelease(resource);
            }
        }
        const D3D11_VIEWPORT& whole = viewports[0];
        const UINT w = static_cast<UINT>(whole.Width), h = static_cast<UINT>(whole.Height);
        if (!target || desc.SampleDesc.Count != 1 || !viewportCount || whole.TopLeftX != 0 || whole.TopLeftY != 0 || w < 64 || h < 64 ||
            w > desc.Width || h > desc.Height || !EnsurePicture(w, h, targetView.Format)) {
            SafeRelease(target);
            game.Set(ctx);
            return;
        }

        const float step = gameStep > 0 ? gameStep : realStep > 0 ? realStep : 1.0f / 60;
        Constants c = {};
        c.area[0] = area.TopLeftX;
        c.area[1] = area.TopLeftY;
        c.area[2] = area.Width;
        c.area[3] = area.Height;
        c.size[0] = static_cast<float>(w);
        c.size[1] = static_cast<float>(h);
        c.shutter = static_cast<float>(GetProxyConfig().trackBlurStrength) * .1f * kLongestShutter / step;
        if (c.shutter > kMostFrames) c.shutter = kMostFrames;
        c.longest = longest;
        c.pace = 1 / step;
        ctx->UpdateSubresource(constants, 0, nullptr, &c, 0, 0);
        const D3D11_BOX box = {0, 0, 0, w, h, 1};
        ctx->CopySubresourceRegion(picture.texture, 0, 0, 0, 0, target, 0, &box);
        SafeRelease(target);

        ID3D11InputLayout* layout = nullptr;
        D3D11_PRIMITIVE_TOPOLOGY topology;
        ID3D11HullShader* hs = nullptr;
        ID3D11DomainShader* ds = nullptr;
        ID3D11GeometryShader* gs = nullptr;
        ID3D11ShaderResourceView* views[6] = {};
        ID3D11Buffer* buffers[4] = {};
        ctx->IAGetInputLayout(&layout);
        ctx->IAGetPrimitiveTopology(&topology);
        ctx->HSGetShader(&hs, nullptr, nullptr);
        ctx->DSGetShader(&ds, nullptr, nullptr);
        ctx->GSGetShader(&gs, nullptr, nullptr);
        ctx->PSGetShaderResources(0, ARRAYSIZE(views), views);
        ctx->PSGetConstantBuffers(0, ARRAYSIZE(buffers), buffers);

        ctx->IASetInputLayout(nullptr);
        ctx->IASetPrimitiveTopology(D3D11_PRIMITIVE_TOPOLOGY_TRIANGLELIST);
        ctx->VSSetShader(wholeVs, nullptr, 0);
        if (hs) ctx->HSSetShader(nullptr, nullptr, 0);
        if (ds) ctx->DSSetShader(nullptr, nullptr, 0);
        if (gs) ctx->GSSetShader(nullptr, nullptr, 0);
        ctx->OMSetBlendState(nullptr, nullptr, 0xffffffffu);
        ctx->OMSetDepthStencilState(noDepth, 0);
        ctx->RSSetState(nullptr);
        ID3D11Buffer* own[ARRAYSIZE(buffers)] = {constants, clocks[clock], view, clocks[clock ^ 1]};
        ctx->PSSetConstantBuffers(0, ARRAYSIZE(own), own);
        auto pass = [&](ID3D11PixelShader* shader, ID3D11RenderTargetView* to, ID3D11ShaderResourceView* small, float across, float down) {
            // The targets first: they may still be bound as inputs or the other way round.
            ID3D11ShaderResourceView* empty = nullptr;
            ctx->PSSetShaderResources(4, 1, &empty);
            ctx->OMSetRenderTargets(1, &to, nullptr);
            ID3D11ShaderResourceView* inputs[] = {picture.srv, moved.srv, depth.srv, sceneView, small, cover};
            ctx->PSSetShaderResources(0, ARRAYSIZE(inputs), inputs);
            ctx->PSSetShader(shader, nullptr, 0);
            const D3D11_VIEWPORT viewport = {0, 0, across, down, 0, 1};
            ctx->RSSetViewports(1, &viewport);
        };
        const float across = ceilf(c.size[0] / longest), down = ceilf(c.size[1] / longest);
        pass(cellsPs, cells.rtv, nullptr, static_cast<float>((w + kCell - 1) / kCell), static_cast<float>((h + kCell - 1) / kCell));
        ctx->Draw(3, 0);
        pass(tilesPs, tiles.rtv, cells.srv, across, down);
        ctx->Draw(3, 0);
        pass(aroundPs, around.rtv, tiles.srv, across, down);
        ctx->Draw(3, 0);
        pass(blurPs, game.targets[0], around.srv, c.size[0], c.size[1]);
        ID3D11Buffer* gameCb = nullptr;
        ID3D11ShaderResourceView* gameTiles = nullptr;
        ctx->VSGetConstantBuffers(0, 1, &gameCb);
        ctx->VSGetShaderResources(4, 1, &gameTiles);
        ctx->VSSetConstantBuffers(0, 1, &constants);
        ctx->VSSetShaderResources(4, 1, &around.srv);
        ctx->VSSetShader(tileVs, nullptr, 0);
        ctx->IASetPrimitiveTopology(D3D11_PRIMITIVE_TOPOLOGY_TRIANGLESTRIP);
        ctx->DrawInstanced(4, static_cast<UINT>(across * down), 0, 0);
        ctx->VSSetConstantBuffers(0, 1, &gameCb);
        ctx->VSSetShaderResources(4, 1, &gameTiles);
        SafeRelease(gameCb);
        SafeRelease(gameTiles);

        ID3D11ShaderResourceView* none[ARRAYSIZE(views)] = {};
        ctx->PSSetShaderResources(0, ARRAYSIZE(none), none);  // before the game's depth buffer goes back
        game.Set(ctx);
        ctx->RSSetViewports(viewportCount, viewports);
        ctx->IASetInputLayout(layout);
        ctx->IASetPrimitiveTopology(topology);
        if (hs) ctx->HSSetShader(hs, nullptr, 0);
        if (ds) ctx->DSSetShader(ds, nullptr, 0);
        if (gs) ctx->GSSetShader(gs, nullptr, 0);
        ctx->PSSetShaderResources(0, ARRAYSIZE(views), views);
        ctx->PSSetConstantBuffers(0, ARRAYSIZE(buffers), buffers);
        SafeRelease(layout);
        SafeRelease(hs);
        SafeRelease(ds);
        SafeRelease(gs);
        for (ID3D11ShaderResourceView*& v : views) SafeRelease(v);
        for (ID3D11Buffer*& b : buffers) SafeRelease(b);
        if (!logged) ProxyLog(1, "Track blur: first picture (%ux%u, scene %.0fx%.0f)", w, h, area.Width, area.Height);
        logged = true;
    }

    void Release() {
        IUnknown* all[] = {linkVs, wheelVs, linkClumpVs, wheelClumpVs, wholeVs, tileVs, movingPs, cellsPs, tilesPs, aroundPs, blurPs, linkLayout,
                           wheelLayout, constants, view, clocks[0], clocks[1], less, greater, noDepth, scene, sceneView, cover};
        for (IUnknown* each : all) SafeRelease(each);
        for (cinema::Target* t : {&moved, &depth, &picture, &cells, &tiles, &around}) t->Release();
        for (Raster& r : rasters) {
            SafeRelease(r.game);
            SafeRelease(r.biased);
        }
        for (Wheels& w : wheels) w.Release();
        for (Sample& s : samples) SafeRelease(s.staging);
    }
};

void Pass::RegisterVertexShader(const void* code, SIZE_T size, ID3D11VertexShader* shader) {
    const Kind kind = track_mud::Identify(code, size);
    if (kind == Kind::None) return;
    AcquireSRWLockExclusive(&m_lock);
    const LONG n = m_shaderCount;
    bool known = false;
    for (LONG i = 0; i < n; ++i) known |= m_shaders[i].shader == shader;
    if (!known && n < kMaxShaders) {
        shader->AddRef();
        m_shaders[n] = {shader, kind};
        InterlockedExchange(&m_shaderCount, n + 1);
    }
    ReleaseSRWLockExclusive(&m_lock);
}

void Pass::Release() {
    if (m_state) {
        m_state->Release();
        delete m_state;
        m_state = nullptr;
    }
    for (LONG i = 0; i < m_shaderCount; ++i) m_shaders[i].shader->Release();
    m_shaderCount = 0;
    m_kind = Kind::None;
}

void Pass::AfterDrawSlow(ID3D11DeviceContext* ctx, UINT indexCount, UINT instances, UINT start, INT base, UINT startInstance) {
    if (m_state) m_state->mud = false;
    const bool link = m_kind == Kind::Link;
    if (!m_gradingMs || GetTickCount() - m_gradingMs > kGradingGapMs || !indexCount || indexCount % 3 || !instances || (!link && instances != 1)) return;
    if (!m_state || m_state->broken) return;
    State& state = *m_state;

    // The colour pass has a third target. Shadows and the like do not.
    ID3D11RenderTargetView* targets[3] = {};
    ID3D11DepthStencilView* depth = nullptr;
    ID3D11HullShader* hs = nullptr;
    ctx->OMGetRenderTargets(3, targets, &depth);
    ctx->HSGetShader(&hs, nullptr, nullptr);
    bool ok = targets[2] && depth && !hs;
    for (ID3D11RenderTargetView*& t : targets) SafeRelease(t);
    SafeRelease(hs);
    if (ok) {
        ID3D11Resource* resource = nullptr;
        depth->GetResource(&resource);
        D3D11_RESOURCE_DIMENSION dimension = D3D11_RESOURCE_DIMENSION_UNKNOWN;
        resource->GetType(&dimension);
        ID3D11Texture2D* texture = static_cast<ID3D11Texture2D*>(resource);
        ok = dimension == D3D11_RESOURCE_DIMENSION_TEXTURE2D && (state.fresh ? texture == state.scene : state.BeginFrame(ctx, texture, m_frame));
        resource->Release();
    }
    SafeRelease(depth);
    if (!ok) return;

    ID3D11Buffer *vb = nullptr, *ib = nullptr, *instanceVb = nullptr;
    UINT vbStride = 0, vbOffset = 0, ibOffset = 0, instanceStride = 0, instanceOffset = 0;
    DXGI_FORMAT format = DXGI_FORMAT_UNKNOWN;
    ctx->IAGetVertexBuffers(0, 1, &vb, &vbStride, &vbOffset);
    ctx->IAGetIndexBuffer(&ib, &format, &ibOffset);
    if (link) ctx->IAGetVertexBuffers(kInstanceSlot, 1, &instanceVb, &instanceStride, &instanceOffset);
    ok = vb && ib && vbStride == (link ? kLinkStride : kWheelStride) && format == DXGI_FORMAT_R16_UINT &&
         (!link || (instanceVb && instanceStride == kInstanceStride));
    ID3D11Buffer* hubs = ok && !link ? state.Hubs(ctx, vb, vbOffset, ib, ibOffset, start, indexCount, base, m_frame) : nullptr;
    if (ok && (link || hubs) && state.Begin(ctx, link ? state.linkVs : state.wheelVs)) {
        ID3D11InputLayout* layout = nullptr;
        ctx->IAGetInputLayout(&layout);
        ctx->IASetInputLayout(link ? state.linkLayout : state.wheelLayout);
        if (hubs) ctx->VSSetConstantBuffers(kHubSlot, 1, &hubs);
        ctx->DrawIndexedInstanced(indexCount, instances, start, base, startInstance);
        ctx->IASetInputLayout(layout);
        SafeRelease(layout);
        state.saved.Set(ctx);
        state.mud = true;
        state.hubs = hubs;
    }
    SafeRelease(vb);
    SafeRelease(ib);
    SafeRelease(instanceVb);
}

bool Pass::BeginMud(ID3D11DeviceContext* ctx) {
    if (!m_state || !m_state->mud || !m_state->Begin(ctx, m_kind == Kind::Link ? m_state->linkClumpVs : m_state->wheelClumpVs)) return false;
    if (m_state->hubs) ctx->VSSetConstantBuffers(kHubSlot, 1, &m_state->hubs);
    return true;
}

void Pass::EndMud(ID3D11DeviceContext* ctx) { m_state->saved.Set(ctx); }

void Pass::BeforeParticles(ID3D11DeviceContext* ctx) {
    if (m_state && m_state->fresh && !m_state->broken) m_state->Cover(ctx);
}

void Pass::AfterGrading(ID3D11Device* device, ID3D11DeviceContext* ctx) {
    const uint32_t now = GetTickCount();
    m_gradingMs = now ? now : 1;
    ++m_frame;
    if (!m_state) {
        m_state = new State(device);
        m_state->MakePipeline();  // ahead of the first tank in battle
    }
    if (!m_state->fresh) return;
    m_state->fresh = false;
    if (!m_state->broken) m_state->Blur(ctx);
    SafeRelease(m_state->cover);
}

}  // namespace track_blur
