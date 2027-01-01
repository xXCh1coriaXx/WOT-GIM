#include "track_mud.h"

#include "config.h"
#include "constant_shadow.h"
#include "shader_override.h"
#include "track_blur.h"
#include "track_mud_dxbc.h"
#include "track_mud_mesh.h"

#include <algorithm>
#include <math.h>
#include <stdio.h>
#include <string.h>
#include <wchar.h>

namespace track_mud {
namespace {

// The game's constant buffers. Checked against each shader's reflection data before it is used.
constexpr UINT kLinkGlobals = 1888, kWheelGlobals = 672, kBonesSize = 12288;
constexpr UINT kViewSize = 1184, kViewProjection = 384;
constexpr UINT kLinkWorld = 16, kLinkWorldPosition = 64, kLinkDissolve = 1580, kLinkDirt = 1712, kLinkOffset = 1872;
constexpr UINT kWheelDissolve = 428, kWheelDirt = 560;
constexpr UINT kInstanceSlot = 9, kInstanceStride = 36, kLinkStride = 32, kWheelStride = 40;

constexpr float kMatchDistance = 4.0f;       // metres between a draw and its vehicle's published position
constexpr float kLodPixels[kLods] = {110, 45, 18};  // pixels per metre above which each level is used
constexpr uint32_t kFadeInMs = 1500;         // a mesh that arrives late grows in
constexpr uint32_t kBandsWaitMs = 3000;      // links wait this long for their wheels, which decide where clumps get rolled flat
constexpr uint32_t kStaleMs = 2000, kExtrapolateMs = 200, kRollGapMs = 500, kReleaseMs = 15000, kOpenRetryMs = 1000, kRetryMs = 500;
constexpr uint32_t kReportMs = 1000, kStatusHoldMs = 5000;
constexpr uint32_t kMaxCapture = 8u << 20;

constexpr uint32_t kAlbedo = 2;  // its place in the game's G-buffer
constexpr uint32_t kTileMagic = 0x54544757u;  // "WGTT", written by shadows/track_mud_tiles.py
constexpr uint32_t kTileVersion = 2u, kTiles = 7u;
constexpr uint32_t kTileSize = 1024, kTileMips = 11, kTileHeights = 256 * 256, kTileBytes = 1398128;

struct TileHeader {
    float scale, bias;  // alpha to height
    float mean[3];
    float pad[3];
};

struct Look {
    float colA[4], colB[4], gloss[4], noise[4], edge[4], misc[4];
};
// One per tile: the map materials in the order of Material, then soil on snow maps, grass and stones. Fields as in track_mud.hlsl.
constexpr uint32_t kSnowSoilTile = 4, kGrassTile = 5, kRockTile = 6;
constexpr Look kLooks[] = {
    {{.235f, .200f, .160f, 0}, {.405f, .350f, .280f, .8f}, {.14f, .08f, .60f, .62f}, {330, 1.1f, 11, 4.2f}, {.75f, .60f, .38f, .010f}, {0, .25f, 0, .003f}},
    {{.270f, .220f, .165f, 0}, {.460f, .385f, .295f, .9f}, {.08f, .05f, .12f, .25f}, {380, 1.2f, 11, 5.0f}, {.75f, .45f, .40f, .009f}, {0, .10f, 0, .003f}},
    {{.620f, .670f, .740f, 0}, {.900f, .920f, .940f, .6f}, {.22f, .16f, .25f, .42f}, {420, .55f, 13, 4.5f}, {.40f, .22f, .55f, .005f}, {0, .04f, 0, .003f}},
    {{.270f, .215f, .155f, 0}, {.560f, .465f, .360f, .8f}, {.07f, .04f, .04f, .14f}, {700, 1.0f, 15, 4.5f}, {.70f, .50f, .28f, .006f}, {0, .04f, 0, .003f}},
    {{.200f, .160f, .115f, 0}, {.330f, .265f, .195f, 1}, {.22f, .16f, .30f, .42f}, {420, .55f, 13, 5.8f}, {.60f, .40f, .55f, .005f}, {0, .04f, 0, .003f}},
    {{.180f, .166f, .095f, 0}, {.300f, .282f, .152f, .60f}, {.13f, .08f, .15f, .30f}, {380, 1.2f, 11, 3.4f}, {.45f, .40f, .38f, .005f}, {0, .12f, 0, .003f}},
    {{.262f, .264f, .258f, 0}, {.425f, .428f, .416f, .60f}, {.10f, .05f, .06f, .20f}, {380, 1.2f, 11, 4.6f}, {.45f, .30f, .40f, .006f}, {0, .06f, 0, .003f}},
};
static_assert(sizeof(kLooks) / sizeof(kLooks[0]) == kTiles, "one look per tile");

struct Layer {
    Look look;
    float mean[4];    // w = tile
    float height[4];  // scale, bias
};
struct Constants {
    Layer layers[kGrounds];
    float cuts[2][4];  // where the shares end on the left and right side: soil, grass, sand, rock. Snow takes the rest.
    float state[4];
    float shape[4];  // swell and patch frequency of the map's own material
};
static_assert(sizeof(Constants) == 704, "cbuffer Mud");

// How a ground looks on this map.
Layer LayerOf(int ground, uint32_t material, const TileHeader* tiles, const float* tint) {
    const auto of = [](Material m) { return static_cast<uint32_t>(m); };
    const uint32_t soil = material == of(Material::Snow) ? kSnowSoilTile : material == of(Material::Mud) ? of(Material::Mud) : of(Material::Dry);
    const uint32_t byGround[kGrounds] = {soil, kGrassTile, of(Material::Sand), kRockTile, of(Material::Snow)};
    const uint32_t tile = byGround[ground];
    Layer layer = {kLooks[tile], {}, {tiles[tile].scale, tiles[tile].bias}};
    layer.mean[3] = static_cast<float>(tile);
    for (int k = 0; k < 3; ++k) {
        layer.mean[k] = tiles[tile].mean[k];
        if (tile != material) continue;  // the map's colour belongs to its own material
        layer.look.colA[k] *= tint[k];
        layer.look.colB[k] *= tint[k];
    }
    return layer;
}

uint64_t UnixMs() {
    FILETIME ft;
    GetSystemTimeAsFileTime(&ft);
    return (((static_cast<uint64_t>(ft.dwHighDateTime) << 32) | ft.dwLowDateTime) - 116444736000000000ull) / 10000ull;
}

float Clamp01(float v) { return v > 0 ? (v < 1 ? v : 1) : 0; }  // NaN becomes 0

// Constant buffer layout from a shader's RDEF chunk.
class Reflection {
public:
    Reflection(const void* code, SIZE_T size) {
        const uint8_t* p = static_cast<const uint8_t*>(code);
        if (size < 32 || memcmp(p, "DXBC", 4)) return;
        uint32_t chunks = 0;
        memcpy(&chunks, p + 28, 4);
        for (uint32_t i = 0; i < chunks && 36ull + 4ull * i <= size; ++i) {
            uint32_t at = 0, length = 0;
            memcpy(&at, p + 32 + 4 * i, 4);
            if (at > size || size - at < 8) return;
            memcpy(&length, p + at + 4, 4);
            if (memcmp(p + at, "RDEF", 4)) continue;
            if (length <= size - at - 8) {
                m_data = p + at + 8;
                m_size = length;
            }
            return;
        }
    }
    // Buffer `name` is `bytes` long and bound to `slot`.
    bool Buffer(const char* name, uint32_t bytes, uint32_t slot) const {
        const uint32_t cb = Find(name);
        if (!cb || U32(cb + 12) != bytes) return false;
        const uint32_t count = U32(8), at = U32(12);
        for (uint32_t i = 0; i < count && i < 256; ++i) {
            if (Is(U32(at + 32 * i), name) && U32(at + 32 * i + 4) == 0) return U32(at + 32 * i + 20) == slot;
        }
        return false;
    }
    bool Variable(const char* buffer, const char* name, uint32_t offset) const {
        const uint32_t cb = Find(buffer);
        if (!cb) return false;
        const uint32_t count = U32(cb + 4), at = U32(cb + 8), stride = Is(28, "RD11", 4) ? 40 : 24;
        for (uint32_t i = 0; i < count && i < 1024; ++i) {
            if (Is(U32(at + stride * i), name)) return U32(at + stride * i + 4) == offset;
        }
        return false;
    }

private:
    uint32_t U32(uint32_t at) const {
        uint32_t v = 0;
        if (m_size >= 4 && at <= m_size - 4) memcpy(&v, m_data + at, 4);
        return v;
    }
    bool Is(uint32_t at, const char* name) const { return Is(at, name, strlen(name) + 1); }
    bool Is(uint32_t at, const char* name, size_t n) const { return at < m_size && m_size - at >= n && !memcmp(m_data + at, name, n); }
    uint32_t Find(const char* name) const {
        const uint32_t count = U32(0), at = U32(4);
        for (uint32_t i = 0; i < count && i < 64; ++i) {
            if (Is(U32(at + 24 * i), name)) return at + 24 * i;
        }
        return 0;
    }
    const uint8_t* m_data = nullptr;
    uint32_t m_size = 0;
};

}  // namespace

Kind Identify(const void* code, SIZE_T size) {
    const Reflection r(code, size);
    // PerFrame marks the colour pass; shadow and depth-only versions do without it.
    if (!r.Buffer("PerFrame", 1136, 1) || !r.Buffer("PerView", 1184, 2) || !r.Variable("PerView", "g_jitteredViewProjMat", 384) ||
        !r.Variable("PerFrame", "g_TAAParams", 48) || !r.Variable("PerFrame", "g_reprojectionMat", 64)) {
        return Kind::None;
    }
    if (r.Buffer("$Globals", kLinkGlobals, 0) && r.Variable("$Globals", "g_world", 16) && r.Variable("$Globals", "g_prevWorld", 80) &&
        r.Variable("$Globals", "g_enableDissolve", kLinkDissolve) && r.Variable("$Globals", "g_dirtWetParams", kLinkDirt) &&
        r.Variable("$Globals", "g_physicalTracksPlaneOffset", kLinkOffset)) {
        return Kind::Link;
    }
    if (r.Buffer("$Globals", kWheelGlobals, 0) && r.Buffer("Bones", kBonesSize, 3) && r.Variable("$Globals", "g_prevWorldOffset", 16) &&
        r.Variable("$Globals", "g_enableDissolve", kWheelDissolve) && r.Variable("$Globals", "g_dirtWetParams", kWheelDirt)) {
        return Kind::Wheel;
    }
    return Kind::None;
}

namespace {

const D3D11_INPUT_ELEMENT_DESC kLinkLayout[] = {
    {"POSITION", 0, DXGI_FORMAT_R32G32B32_FLOAT, 0, 0, D3D11_INPUT_PER_VERTEX_DATA, 0},
    {"NORMAL", 0, DXGI_FORMAT_R8G8B8A8_UNORM, 0, 12, D3D11_INPUT_PER_VERTEX_DATA, 0},
    {"ANCHOR", 0, DXGI_FORMAT_R8G8B8A8_SNORM, 0, 16, D3D11_INPUT_PER_VERTEX_DATA, 0},
    {"SEED", 0, DXGI_FORMAT_R8G8B8A8_UINT, 0, 20, D3D11_INPUT_PER_VERTEX_DATA, 0},
    {"CLEAR", 0, DXGI_FORMAT_R8G8B8A8_UNORM, 0, 24, D3D11_INPUT_PER_VERTEX_DATA, 0},
    {"TEXCOORD", 7, DXGI_FORMAT_R32G32B32_FLOAT, kInstanceSlot, 0, D3D11_INPUT_PER_INSTANCE_DATA, 1},
    {"TEXCOORD", 8, DXGI_FORMAT_R32G32B32_FLOAT, kInstanceSlot, 12, D3D11_INPUT_PER_INSTANCE_DATA, 1},
};
constexpr UINT kWheelElements = 5;

struct Built {
    volatile LONG state = 0;  // 0 not asked for, 1 queued, 2 mesh waits for upload, 3 usable, 4 failed
    Mesh mesh;
    ID3D11Buffer* vb = nullptr;
    ID3D11Buffer* ib = nullptr;
    uint32_t firstUseMs = 0;
};

// A link or wheel mesh of the game, and what was built from it. Holds references, so a buffer's address stays unique.
// The game keeps link 0 at the front and lets every link slide by less than one place before they all jump back.
// This counts the jumps, so a deposit stays on its link while the track runs.
struct Roll {
    uint32_t track = 0;  // vehicle id and side
    uint32_t seenMs = 0;
    float link[4] = {};   // direction and centre of link 0: z, y
    float place[3] = {};  // of the track in the world
    UINT shift = 0;       // links that jumped back, below the number of links
};

struct Shape {
    Kind kind = Kind::None;
    ID3D11Buffer* vb = nullptr;
    ID3D11Buffer* ib = nullptr;
    UINT vbOffset = 0, ibOffset = 0, start = 0, count = 0;
    INT base = 0;
    float pitch = 0;
    uint32_t seenMs = 0;
    uint32_t vehicles[8] = {};  // some that use it
    uint32_t vehicleCount = 0;
    int failures = 0;
    enum Stage { New, CopyIndices, CopyVertices, CopyInstances, Reading, Ready, Unusable };
    volatile LONG stage = New;
    ID3D11Buffer* staging = nullptr;
    std::vector<uint16_t> indices;
    std::vector<uint8_t> vertices;
    UINT firstVertex = 0;
    Chassis chassis;
    int corner[4] = {};  // wheels nearest the four corners
    Bands bands;
    Built built[2];  // others', own
    std::vector<Roll> rolls;
    bool orphan = false;

    ~Shape() {
        SafeRelease(vb);
        SafeRelease(ib);
        SafeRelease(staging);
        for (Built& b : built) {
            SafeRelease(b.vb);
            SafeRelease(b.ib);
        }
    }
};

struct Job {
    enum Type { ReadWheels, Build, LoadTiles } type;
    Shape* shape;
    int own;
    uint32_t material;
};

}  // namespace

// What is known about the effect, for the log. Within a battle only a later entry replaces an earlier one.
enum class Status : uint8_t {
    None, NoMod, WrongData, Waiting, Stale, NoShader, NoDraw, NoTank, WrongPass, Building, NoMesh, Clean, Drawing, NoTextures, Failed
};
constexpr const char* kStatusNames[] = {  // read by track_mud_last_status in wotgim-core/src/status.rs
    "", "no-mod", "wrong-data", "waiting", "stale", "no-shader", "no-draw", "no-tank", "wrong-pass", "building", "no-mesh", "clean", "drawing",
    "no-textures", "failed"
};

struct State {
    ID3D11Device* device = nullptr;
    bool uploadHere = false;  // the device was made for one thread

    // Shared memory
    HANDLE mapping = nullptr;
    const volatile uint8_t* view = nullptr;
    // From now, not zero: half of all tick counts lie "before" zero, from 25 days after the start of Windows.
    uint32_t nextOpenMs = GetTickCount(), nextReadMs = nextOpenMs, freshMs = nextOpenMs;
    Shm shm = {};
    bool fresh = false;
    bool old = false;
    float ahead = 0;  // seconds since the mod's last positions, at most kExtrapolateMs: in a pause the tanks stop too
    Vehicle vehicles[kMaxVehicles] = {};
    float camera[4] = {};  // position and focal length of the view being drawn, 0 until seen
    uint32_t vehicleCount = 0;
    uint32_t session = 0;
    uint32_t material = 0;

    static constexpr size_t kMaxShapes = 512;
    std::vector<Shape*> shapes;
    bool full = false;
    uint32_t nextCaptureMs = GetTickCount();

    // Worker
    SRWLOCK lock = SRWLOCK_INIT;
    HANDLE wake = nullptr;
    HANDLE thread = nullptr;
    volatile LONG stop = 0;
    std::vector<Job> jobs;
    Shape* busy = nullptr;

    // Terrain tiles
    volatile LONG tileState = 0;  // 0 not asked for, 1 loading, 2 loaded, 3 missing
    uint32_t tileMaterial = 0;
    Tile tile;
    TileHeader tileHeaders[kTiles] = {};
    std::vector<uint8_t> tileData;
    ID3D11ShaderResourceView* tiles = nullptr;

    // Pipeline
    bool pipelineTried = false, pipelineReady = false;
    ID3D11VertexShader* vs[2] = {};
    ID3D11PixelShader* ps[2] = {};
    ID3D11InputLayout* layout[2] = {};
    ID3D11Buffer* constants = nullptr;
    ID3D11SamplerState* sampler = nullptr;
    struct Raster {
        ID3D11RasterizerState* game;
        ID3D11RasterizerState* culled;
    } raster[4] = {};
    uint32_t nextRaster = 0;
    struct Blend {
        ID3D11BlendState* game;
        ID3D11BlendState* faded;
    } blend[4] = {};
    uint32_t nextBlend = 0;

    // Status: how far a draw has got in this battle, and what the log says
    struct Progress {
        bool bound, matched, inPass, ready, noMesh, drawn;
    } progress = {};
    bool broken = false;
    Status logged = Status::None, pending = Status::None;
    uint32_t pendingMs = 0;

    explicit State(ID3D11Device* d) : device(d) { device->AddRef(); }
    ~State() {
        ClearShapes();
        SafeRelease(tiles);
        for (int i = 0; i < 2; ++i) {
            SafeRelease(vs[i]);
            SafeRelease(ps[i]);
            SafeRelease(layout[i]);
        }
        for (Raster& r : raster) {
            SafeRelease(r.game);
            SafeRelease(r.culled);
        }
        for (Blend& b : blend) {
            SafeRelease(b.game);
            SafeRelease(b.faded);
        }
        SafeRelease(constants);
        SafeRelease(sampler);
        SafeRelease(device);
        if (view) UnmapViewOfFile(const_cast<uint8_t*>(view));
        if (mapping) CloseHandle(mapping);
        if (wake) CloseHandle(wake);
        if (thread) CloseHandle(thread);
    }

    // ---- worker ----
    void Queue(const Job& job, bool first = false) {
        AcquireSRWLockExclusive(&lock);
        jobs.insert(first ? jobs.begin() : jobs.end(), job);
        ReleaseSRWLockExclusive(&lock);
        SetEvent(wake);
    }

    void ClearShapes() {
        AcquireSRWLockExclusive(&lock);
        size_t kept = 0;
        for (const Job& job : jobs) {
            if (job.type == Job::LoadTiles) jobs[kept++] = job;
        }
        jobs.resize(kept);
        for (Shape* s : shapes) {
            if (s == busy) {
                s->orphan = true;  // the worker deletes it
            } else {
                delete s;
            }
        }
        shapes.clear();
        full = false;
        ReleaseSRWLockExclusive(&lock);
    }

    bool EnsureWorker() {
        if (thread) return true;
        if (!wake) wake = CreateEventW(nullptr, FALSE, FALSE, nullptr);
        if (!wake) return false;
        thread = CreateThread(nullptr, 0, WorkerMain, this, CREATE_SUSPENDED, nullptr);
        if (!thread) return false;
        SetThreadPriority(thread, THREAD_PRIORITY_LOWEST);
        ResumeThread(thread);
        return true;
    }

    static DWORD WINAPI WorkerMain(void* param) {
        State& s = *static_cast<State*>(param);
        while (WaitForSingleObject(s.wake, INFINITE) == WAIT_OBJECT_0 && !s.stop) {
            for (;;) {
                AcquireSRWLockExclusive(&s.lock);
                const bool any = !s.jobs.empty() && !s.stop;
                Job job = {};
                if (any) {
                    job = s.jobs.front();
                    s.jobs.erase(s.jobs.begin());
                    s.busy = job.shape;
                }
                ReleaseSRWLockExclusive(&s.lock);
                if (!any) break;
                s.Run(job);
                AcquireSRWLockExclusive(&s.lock);
                if (job.shape && job.shape->orphan) delete job.shape;
                s.busy = nullptr;
                ReleaseSRWLockExclusive(&s.lock);
            }
        }
        return 0;
    }

    void Run(const Job& job) {
        if (job.type == Job::LoadTiles) {
            const bool ok = LoadTiles(job.material);
            if (!ok) ProxyLog(0, "Track mud: ground textures missing or unreadable, run Apply again");
            InterlockedExchange(&tileState, ok ? 2 : 3);
            return;
        }
        Shape& shape = *job.shape;
        const size_t stride = shape.kind == Kind::Link ? kLinkStride : kWheelStride;
        if (job.type == Job::ReadWheels) {
            shape.chassis = ReadChassis(shape.vertices.data(), shape.vertices.size() / stride, shape.indices.data(), shape.indices.size());
            const bool usable = shape.chassis.wheels.size() >= 2;
            if (usable) {
                shape.bands = WheelBands(shape.chassis);
                for (int c = 0; c < 4; ++c) {
                    float best = -1e9f;
                    for (size_t i = 0; i < shape.chassis.wheels.size(); ++i) {
                        const Wheel& w = shape.chassis.wheels[i];
                        const float score = (c & 1 ? w.x : -w.x) * 10 + (c & 2 ? w.z : -w.z);  // the side first
                        if (score > best) {
                            best = score;
                            shape.corner[c] = static_cast<int>(i);
                        }
                    }
                }
            }
            std::vector<uint8_t>().swap(shape.vertices);
            if (!usable) {
                ProxyLog(2, "Track mud: no clumps for a wheel part of %u triangles with %u wheels", shape.count / 3, static_cast<unsigned>(shape.chassis.wheels.size()));
            }
            InterlockedExchange(&shape.stage, usable ? Shape::Ready : Shape::Unusable);
            return;
        }
        Built& built = shape.built[job.own];
        const Material m = static_cast<Material>(job.material);
        const Quality quality = {job.own != 0};
        const uint32_t seed = shape.count * 31u + static_cast<uint32_t>(shape.vertices.size() / stride);
        built.mesh = shape.kind == Kind::Link
            ? BuildLink(shape.vertices.data(), shape.vertices.size() / stride, shape.indices.data(), shape.indices.size(), shape.pitch, shape.bands, m, tile, quality, seed)
            : BuildWheels(shape.chassis, m, tile, quality, seed);
        LONG next = 4;
        if (!built.mesh.vertices.empty() && !built.mesh.indices.empty()) next = uploadHere ? 2 : (Upload(built) ? 3 : 4);
        InterlockedExchange(&built.state, next);
    }

    bool Upload(Built& built) {
        D3D11_BUFFER_DESC desc = {};
        desc.Usage = D3D11_USAGE_IMMUTABLE;
        desc.BindFlags = D3D11_BIND_VERTEX_BUFFER;
        desc.ByteWidth = static_cast<UINT>(built.mesh.vertices.size() * sizeof(Vertex));
        D3D11_SUBRESOURCE_DATA data = {built.mesh.vertices.data(), 0, 0};
        bool ok = SUCCEEDED(device->CreateBuffer(&desc, &data, &built.vb));
        desc.BindFlags = D3D11_BIND_INDEX_BUFFER;
        desc.ByteWidth = static_cast<UINT>(built.mesh.indices.size() * sizeof(uint16_t));
        data.pSysMem = built.mesh.indices.data();
        ok = ok && SUCCEEDED(device->CreateBuffer(&desc, &data, &built.ib));
        std::vector<Vertex>().swap(built.mesh.vertices);
        std::vector<uint16_t>().swap(built.mesh.indices);
        return ok;
    }

    bool LoadTiles(uint32_t mat) {
        wchar_t path[MAX_PATH] = {};
        const DWORD n = GetEnvironmentVariableW(L"WOTGIM_TRACK_MUD_TILES", path, MAX_PATH);
        if ((!n || n >= MAX_PATH) && !GetSiblingPath(L"eu_shadow_track_mud.bin", path, MAX_PATH)) return false;
        HANDLE file = CreateFileW(path, GENERIC_READ, FILE_SHARE_READ, nullptr, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
        if (file == INVALID_HANDLE_VALUE) return false;
        auto read = [&](uint64_t at, void* to, uint32_t bytes) {
            LARGE_INTEGER pos;
            pos.QuadPart = static_cast<LONGLONG>(at);
            DWORD got = 0;
            return SetFilePointerEx(file, pos, nullptr, FILE_BEGIN) && ReadFile(file, to, bytes, &got, nullptr) && got == bytes;
        };
        uint32_t head[4] = {};
        bool ok = read(0, head, sizeof(head)) && head[0] == kTileMagic && head[1] == kTileVersion && head[2] == kTiles &&
                  head[3] == kTileHeights + kTileBytes && read(16, tileHeaders, sizeof(tileHeaders));
        const uint64_t base = 16 + sizeof(tileHeaders);
        std::vector<int8_t> heights(kTileHeights);
        ok = ok && read(base + static_cast<uint64_t>(mat) * head[3], heights.data(), kTileHeights);
        if (ok) {
            tile.height.resize(kTileHeights);
            for (uint32_t i = 0; i < kTileHeights; ++i) tile.height[i] = heights[i] / 32.0f;
        }
        if (ok) tileData.resize(kTiles * kTileBytes);
        for (uint32_t i = 0; i < kTiles && ok; ++i) {
            ok = read(base + static_cast<uint64_t>(i) * head[3] + kTileHeights, tileData.data() + i * kTileBytes, kTileBytes);
        }
        CloseHandle(file);
        return ok && (uploadHere || UploadTiles());
    }

    bool UploadTiles() {
        D3D11_TEXTURE2D_DESC desc = {kTileSize, kTileSize, kTileMips, kTiles, DXGI_FORMAT_BC3_UNORM, {1, 0}, D3D11_USAGE_IMMUTABLE, D3D11_BIND_SHADER_RESOURCE, 0, 0};
        if (tileData.size() != kTiles * kTileBytes) return false;
        D3D11_SUBRESOURCE_DATA mips[kTiles * kTileMips] = {};
        uint32_t at = 0;
        for (uint32_t i = 0; i < kTiles * kTileMips; ++i) {
            const uint32_t size = kTileSize >> i % kTileMips, blocks = size > 4 ? size / 4 : 1;
            mips[i] = {tileData.data() + at, blocks * 16, 0};
            at += blocks * blocks * 16;
        }
        ID3D11Texture2D* texture = nullptr;
        const bool ok = at == tileData.size() && SUCCEEDED(device->CreateTexture2D(&desc, mips, &texture)) &&
                        SUCCEEDED(device->CreateShaderResourceView(texture, nullptr, &tiles));
        SafeRelease(texture);
        std::vector<uint8_t>().swap(tileData);
        return ok;
    }

    // ---- shared memory ----
    // Refreshes the vehicle table, at most every few milliseconds. False: leave the game's picture alone.
    bool Read(uint32_t now) {
        if (static_cast<int32_t>(now - nextReadMs) < 0) return fresh;
        nextReadMs = now + 4;
        if (!view) {
            if (static_cast<int32_t>(now - nextOpenMs) < 0) return fresh = false;
            nextOpenMs = now + kOpenRetryMs;
            wchar_t name[128] = {};
            const DWORD n = GetEnvironmentVariableW(L"WOTGIM_TRACK_MUD_SHM", name, 128);
            if (!n || n >= 128) swprintf(name, 128, L"Local\\WotGimTrackMud_%lu", static_cast<unsigned long>(GetCurrentProcessId()));
            mapping = OpenFileMappingW(FILE_MAP_READ, FALSE, name);
            if (mapping) view = static_cast<const volatile uint8_t*>(MapViewOfFile(mapping, FILE_MAP_READ, 0, 0, sizeof(Shm)));
            if (!view) {
                if (mapping) CloseHandle(mapping);
                mapping = nullptr;
                return fresh = false;
            }
            ProxyLog(1, "Track mud: mapped shared memory (%ls)", name);
        }
        // Through words and memcpy because of strict aliasing, as in own_tank_sss.cpp.
        constexpr size_t kWords = sizeof(Shm) / 4;
        static_assert(kWords < 1024, "stack");
        uint32_t words[kWords];
        const volatile uint32_t* source = reinterpret_cast<const volatile uint32_t*>(view);
        for (int attempt = 0; attempt < 4; ++attempt) {
            const uint32_t before = source[3];
            if (before == shm.seq && shm.magic) break;  // nothing new
            if (before & 1u) {
                YieldProcessor();
                continue;
            }
            asm volatile("" ::: "memory");
            for (size_t i = 0; i < kWords; ++i) words[i] = source[i];
            asm volatile("" ::: "memory");
            if (source[3] == before) {
                memcpy(&shm, words, sizeof(shm));
                break;
            }
        }
        const uint64_t unixNow = UnixMs();
        const int64_t age = static_cast<int64_t>(unixNow - shm.timestampMs);
        fresh = shm.magic == kShmMagic && shm.version == kShmVersion && shm.pid == GetCurrentProcessId() && (shm.flags & kFlagActive) && tileState != 3 &&
                shm.material < static_cast<uint32_t>(Material::Count);
        old = age >= static_cast<int64_t>(kStaleMs);  // a paused replay stops the mod but not the picture
        if (!fresh) {
            // Left the battle: keep the meshes for a while.
            if (!shapes.empty() && now - freshMs > kReleaseMs) ClearShapes();
            return false;
        }
        freshMs = now;
        if (shm.session != session || shm.material != material) {
            ClearShapes();
            session = shm.session;
            material = shm.material;
            progress = {};
            pending = Status::None;
            if (logged > Status::Waiting) logged = Status::Waiting;
        }
        ahead = age < 0 ? 0 : static_cast<float>(age < static_cast<int64_t>(kExtrapolateMs) ? age : kExtrapolateMs) * .001f;
        vehicleCount = shm.vehicleCount < kMaxVehicles ? shm.vehicleCount : kMaxVehicles;
        memcpy(vehicles, shm.vehicles, vehicleCount * sizeof(Vehicle));
        return true;
    }

    Status Evaluate(bool anyShader) const {
        if (!view) return Status::NoMod;
        if (shm.magic != kShmMagic || shm.version != kShmVersion || shm.pid != GetCurrentProcessId()) return Status::WrongData;
        if (!(shm.flags & kFlagActive)) return Status::Waiting;
        if (broken) return Status::Failed;
        if (tileState == 3) return Status::NoTextures;
        if (shm.material >= static_cast<uint32_t>(Material::Count)) return Status::WrongData;
        if (progress.drawn) return Status::Drawing;
        if (old) return Status::Stale;
        if (!anyShader) return Status::NoShader;
        if (!progress.bound) return Status::NoDraw;
        if (!progress.matched) return Status::NoTank;
        if (!progress.inPass) return Status::WrongPass;
        if (progress.ready) return Status::Clean;
        return progress.noMesh ? Status::NoMesh : Status::Building;
    }

    // Once a second. Anything but the last three may just be on its way, so it has to last.
    void Report(uint32_t now, bool anyShader) {
        const Status status = Evaluate(anyShader);
        if (status != pending) {
            pending = status;
            pendingMs = now;
        }
        if (status <= logged || (status < Status::Drawing && now - pendingMs < kStatusHoldMs)) return;
        logged = status;
        ProxyLog(0, "Track mud status: %s", kStatusNames[static_cast<size_t>(status)]);
    }

    const Vehicle* Nearest(const float at[3]) const {
        const Vehicle* best = nullptr;
        float bestSq = kMatchDistance * kMatchDistance;
        for (uint32_t i = 0; i < vehicleCount; ++i) {
            // Anywhere between the last known place and the one it should have reached: a pause can come at any time.
            float to[3], along = 0, length = 0, sq = 0;
            for (int k = 0; k < 3; ++k) {
                to[k] = at[k] - vehicles[i].position[k];
                const float move = vehicles[i].velocity[k] * ahead;
                along += to[k] * move;
                length += move * move;
            }
            const float part = length > 0 ? Clamp01(along / length) : 0;
            for (int k = 0; k < 3; ++k) {
                const float d = to[k] - vehicles[i].velocity[k] * ahead * part;
                sq += d * d;
            }
            if (sq < bestSq) {
                bestSq = sq;
                best = &vehicles[i];
            }
        }
        return best;
    }

    // ---- capture ----
    Shape* Find(Kind kind, ID3D11Buffer* vb, UINT vbOffset, ID3D11Buffer* ib, UINT ibOffset, UINT start, UINT count, INT base) {
        for (Shape* s : shapes) {
            if (s->vb == vb && s->ib == ib && s->start == start && s->count == count && s->base == base && s->vbOffset == vbOffset &&
                s->ibOffset == ibOffset && s->kind == kind) {
                return s;
            }
        }
        if (shapes.size() >= kMaxShapes) {
            if (!full) ProxyLog(1, "Track mud: over %u different parts this battle, further ones stay stock", static_cast<unsigned>(kMaxShapes));
            full = true;
            return nullptr;
        }
        Shape* s = new Shape;
        s->kind = kind;
        s->vb = vb;
        s->ib = ib;
        vb->AddRef();
        ib->AddRef();
        s->vbOffset = vbOffset;
        s->ibOffset = ibOffset;
        s->start = start;
        s->count = count;
        s->base = base;
        s->seenMs = GetTickCount();
        shapes.push_back(s);
        return s;
    }

    bool CopyRange(ID3D11DeviceContext* ctx, Shape& s, ID3D11Buffer* from, uint64_t offset, uint64_t bytes) {
        D3D11_BUFFER_DESC desc = {};
        from->GetDesc(&desc);
        if (!bytes || bytes > kMaxCapture || offset + bytes > desc.ByteWidth) return false;
        D3D11_BUFFER_DESC staging = {};
        staging.ByteWidth = static_cast<UINT>(bytes);
        staging.Usage = D3D11_USAGE_STAGING;
        staging.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
        SafeRelease(s.staging);
        if (FAILED(device->CreateBuffer(&staging, nullptr, &s.staging))) return false;
        const D3D11_BOX box = {static_cast<UINT>(offset), 0, 0, static_cast<UINT>(offset + bytes), 1, 1};
        ctx->CopySubresourceRegion(s.staging, 0, 0, 0, 0, from, 0, &box);
        return true;
    }

    // One small step at a time, so a battle's first frames do not pay for every tank at once.
    // `instances` is where this draw keeps its links' places, for the distance between two links.
    void Capture(ID3D11DeviceContext* ctx, Shape& s, uint32_t now, ID3D11Buffer* instanceVb, UINT instanceOffset, UINT instances) {
        if (s.stage >= Shape::Reading || static_cast<int32_t>(now - nextCaptureMs) < 0) return;
        // The distance between links needs several of them, so wait for a draw that has enough.
        if (s.stage == Shape::CopyVertices && s.kind == Kind::Link && instances < 8) return;
        bool ok = true;
        const UINT stride = s.kind == Kind::Link ? kLinkStride : kWheelStride;
        if (s.stage == Shape::New) {
            nextCaptureMs = now + 4;
            ok = CopyRange(ctx, s, s.ib, s.ibOffset + 2ull * s.start, 2ull * s.count);
            if (ok) s.stage = Shape::CopyIndices;
        } else {
            D3D11_MAPPED_SUBRESOURCE mapped = {};
            const HRESULT hr = ctx->Map(s.staging, 0, D3D11_MAP_READ, D3D11_MAP_FLAG_DO_NOT_WAIT, &mapped);
            if (hr == DXGI_ERROR_WAS_STILL_DRAWING) return;
            nextCaptureMs = now + 4;
            ok = SUCCEEDED(hr) && mapped.pData;
            if (ok && s.stage == Shape::CopyIndices) {
                const uint16_t* data = static_cast<const uint16_t*>(mapped.pData);
                s.indices.assign(data, data + s.count);
                ctx->Unmap(s.staging, 0);
                uint16_t low = 0xffff, high = 0;
                for (uint16_t i : s.indices) {
                    low = i < low ? i : low;
                    high = i > high ? i : high;
                }
                for (uint16_t& i : s.indices) i = static_cast<uint16_t>(i - low);
                const int64_t first = static_cast<int64_t>(s.base) + low;
                ok = first >= 0 && CopyRange(ctx, s, s.vb, s.vbOffset + static_cast<uint64_t>(first) * stride, (high - low + 1ull) * stride);
                if (ok) s.stage = Shape::CopyVertices;
            } else if (ok && s.stage == Shape::CopyVertices) {
                const uint8_t* data = static_cast<const uint8_t*>(mapped.pData);
                D3D11_BUFFER_DESC desc = {};
                s.staging->GetDesc(&desc);
                s.vertices.assign(data, data + desc.ByteWidth);
                ctx->Unmap(s.staging, 0);
                SafeRelease(s.staging);
                if (s.kind == Kind::Wheel) {
                    s.stage = Shape::Reading;
                    Queue({Job::ReadWheels, &s, 0, 0}, true);
                } else {
                    ok = CopyRange(ctx, s, instanceVb, instanceOffset, static_cast<uint64_t>(instances) * kInstanceStride);
                    if (ok) s.stage = Shape::CopyInstances;
                }
            } else if (ok) {
                const uint8_t* data = static_cast<const uint8_t*>(mapped.pData);
                D3D11_BUFFER_DESC desc = {};
                s.staging->GetDesc(&desc);
                std::vector<float> gaps;
                for (UINT at = kInstanceStride; at + kInstanceStride <= desc.ByteWidth; at += kInstanceStride) {
                    float a[2], b[2];
                    memcpy(a, data + at - kInstanceStride + 12, sizeof(a));
                    memcpy(b, data + at + 12, sizeof(b));
                    gaps.push_back(hypotf(b[0] - a[0], b[1] - a[1]));
                }
                ctx->Unmap(s.staging, 0);
                SafeRelease(s.staging);
                std::nth_element(gaps.begin(), gaps.begin() + gaps.size() / 2, gaps.end());
                s.pitch = gaps[gaps.size() / 2];
                s.stage = Shape::Ready;
            }
        }
        if (!ok) {
            ProxyLog(2, "Track mud: no clumps for a %s part of %u triangles, step %ld, %u links", s.kind == Kind::Link ? "track" : "wheel", s.count / 3, static_cast<long>(s.stage), instances);
            SafeRelease(s.staging);
            nextCaptureMs = now + kRetryMs;
            s.stage = ++s.failures < 3 ? Shape::New : Shape::Unusable;
        }
    }

    // Queues what the draw needs. Links first collect the wheels that roll over them.
    void Request(Shape& s, int own, uint32_t now) {
        Built& built = s.built[own];
        if (s.stage != Shape::Ready || built.state != 0) return;
        if (tileState == 0) {
            tileMaterial = material;
            tileState = 1;
            Queue({Job::LoadTiles, nullptr, 0, material});
        }
        if (tileState != 2 || tileMaterial != material) return;
        if (s.kind == Kind::Link && !s.built[1 - own].state) {
            if (now - s.seenMs < kBandsWaitMs) return;
            s.bands.clear();
            for (const Shape* w : shapes) {
                if (w->kind != Kind::Wheel || w->stage != Shape::Ready) continue;
                bool shared = false;
                for (uint32_t a = 0; a < s.vehicleCount; ++a) {
                    for (uint32_t b = 0; b < w->vehicleCount; ++b) shared |= s.vehicles[a] == w->vehicles[b];
                }
                if (shared) s.bands.insert(s.bands.end(), w->bands.begin(), w->bands.end());
            }
        }
        built.state = 1;
        Queue({Job::Build, &s, own, material}, own != 0);
    }

    // The mesh is shaped by the tile of the map's own material.
    void CheckTiles() {
        if (tileState < 2 || tileMaterial == material) return;
        AcquireSRWLockExclusive(&lock);
        const bool idle = !busy && jobs.empty();
        ReleaseSRWLockExclusive(&lock);
        if (!idle) return;
        SafeRelease(tiles);
        tileState = 0;
    }

    // ---- drawing ----
    // How many links jumped back on this track so far. `at` is where link 0 is stored.
    UINT Shift(ID3D11DeviceContext* ctx, Shape& s, uint32_t track, uint32_t now, const float place[3], const float forward[3],
               ID3D11Buffer* instanceVb, UINT at, UINT links) {
        Roll* roll = nullptr;
        for (Roll& r : s.rolls) {
            if (r.track == track) roll = &r;
        }
        if (!roll) {
            s.rolls.push_back({});
            roll = &s.rolls.back();
            roll->track = track;
            roll->seenMs = now - kRollGapMs;
        }
        roll->shift %= links;
        D3D11_BUFFER_DESC desc = {};
        instanceVb->GetDesc(&desc);
        D3D11_MAPPED_SUBRESOURCE mapped = {};
        // The game has just written the links here, so nothing waits. Without them the deposits keep their places.
        if (desc.Usage != D3D11_USAGE_DYNAMIC || static_cast<uint64_t>(at) + kInstanceStride > desc.ByteWidth ||
            FAILED(ctx->Map(instanceVb, 0, D3D11_MAP_WRITE_NO_OVERWRITE, 0, &mapped))) {
            return roll->shift;
        }
        float link[5];  // direction z, y, unused, centre z, y
        memcpy(link, static_cast<const uint8_t*>(mapped.pData) + at, sizeof(link));
        ctx->Unmap(instanceVb, 0);

        const float dir[2] = {link[0] + roll->link[0], link[1] + roll->link[1]};
        const float length = hypotf(dir[0], dir[1]);
        if (now - roll->seenMs < kRollGapMs && length > 0 && s.pitch > 0) {
            const float slid = ((link[3] - roll->link[2]) * dir[0] + (link[4] - roll->link[3]) * dir[1]) / length;
            float driven = 0;
            for (int k = 0; k < 3; ++k) driven += (place[k] - roll->place[k]) * forward[k];
            // Links run from the front over the top to the back, so driving forward moves them against their order.
            const float jumped = (-driven - slid) / s.pitch;
            if (fabsf(jumped) < 1000) {
                const long count = static_cast<long>(links);
                roll->shift = static_cast<UINT>(((static_cast<long>(roll->shift) + lroundf(jumped)) % count + count) % count);
            }
        }
        roll->seenMs = now;
        const float keep[4] = {link[0], link[1], link[3], link[4]};
        memcpy(roll->link, keep, sizeof(keep));
        memcpy(roll->place, place, sizeof(roll->place));
        return roll->shift;
    }

    // Camera position and focal length from the view-projection matrix, as in track_mud.hlsl.
    void SeeCamera(const uint8_t* data) {
        float m[4][4];
        memcpy(m, data + kViewProjection, sizeof(m));
        float row[4][3];
        for (int i = 0; i < 4; ++i) {
            const float sign = i == 3 ? -1.f : 1.f;
            row[i][0] = sign * m[i][0];
            row[i][1] = sign * m[i][1];
            row[i][2] = sign * m[i][3];
        }
        const auto det = [](const float* a, const float* b, const float* c) {
            return a[0] * (b[1] * c[2] - b[2] * c[1]) + a[1] * (b[2] * c[0] - b[0] * c[2]) + a[2] * (b[0] * c[1] - b[1] * c[0]);
        };
        const float whole = det(row[0], row[1], row[2]);
        const float focal = sqrtf(m[0][1] * m[0][1] + m[1][1] * m[1][1] + m[2][1] * m[2][1]);
        if (!(fabsf(whole) > 1e-6f) || !(focal > 0)) return;
        camera[0] = det(row[3], row[1], row[2]) / whole;
        camera[1] = det(row[0], row[3], row[2]) / whole;
        camera[2] = det(row[0], row[1], row[3]) / whole;
        camera[3] = focal;
    }

    bool EnsurePipeline() {
        if (pipelineTried) return pipelineReady;
        pipelineTried = true;
        D3D11_BUFFER_DESC cb = {sizeof(Constants), D3D11_USAGE_DYNAMIC, D3D11_BIND_CONSTANT_BUFFER, D3D11_CPU_ACCESS_WRITE, 0, 0};
        D3D11_SAMPLER_DESC sd = {};
        sd.Filter = D3D11_FILTER_MIN_MAG_MIP_LINEAR;
        sd.AddressU = sd.AddressV = sd.AddressW = D3D11_TEXTURE_ADDRESS_WRAP;
        sd.ComparisonFunc = D3D11_COMPARISON_NEVER;
        sd.MaxLOD = D3D11_FLOAT32_MAX;
        pipelineReady = SUCCEEDED(CREATE_PROXY_SHADER(device, CreateVertexShader, kTrackMudLinkVs, &vs[0])) &&
                        SUCCEEDED(CREATE_PROXY_SHADER(device, CreateVertexShader, kTrackMudWheelVs, &vs[1])) &&
                        SUCCEEDED(CREATE_PROXY_SHADER(device, CreatePixelShader, kTrackMudNearPs, &ps[0])) &&
                        SUCCEEDED(CREATE_PROXY_SHADER(device, CreatePixelShader, kTrackMudFarPs, &ps[1])) &&
                        SUCCEEDED(device->CreateInputLayout(kLinkLayout, ARRAYSIZE(kLinkLayout), kTrackMudLinkVs, sizeof(kTrackMudLinkVs), &layout[0])) &&
                        SUCCEEDED(device->CreateInputLayout(kLinkLayout, kWheelElements, kTrackMudWheelVs, sizeof(kTrackMudWheelVs), &layout[1])) &&
                        SUCCEEDED(device->CreateBuffer(&cb, nullptr, &constants)) && SUCCEEDED(device->CreateSamplerState(&sd, &sampler));
        ProxyLog(pipelineReady ? 1 : 0, "Track mud: pipeline %s", pipelineReady ? "ready" : "failed, effect off");
        return pipelineReady;
    }

    // The game's state with back faces removed: it draws tracks from both sides, the clumps are closed.
    ID3D11RasterizerState* Culled(ID3D11RasterizerState* game) {
        if (!game) return nullptr;
        for (const Raster& r : raster) {
            if (r.game == game) return r.culled;
        }
        D3D11_RASTERIZER_DESC desc = {};
        game->GetDesc(&desc);
        desc.CullMode = D3D11_CULL_BACK;
        ID3D11RasterizerState* culled = nullptr;
        if (FAILED(device->CreateRasterizerState(&desc, &culled))) return nullptr;
        Raster& r = raster[nextRaster++ % ARRAYSIZE(raster)];
        SafeRelease(r.game);
        SafeRelease(r.culled);
        game->AddRef();
        r = {game, culled};
        return culled;
    }

    // The game's state, null for the default one, but the colour fades into the part below by its alpha. The target's alpha stays 0.
    ID3D11BlendState* Faded(ID3D11BlendState* game) {
        for (const Blend& b : blend) {
            if (b.faded && b.game == game) return b.faded;
        }
        D3D11_BLEND_DESC desc = CD3D11_BLEND_DESC(D3D11_DEFAULT);
        if (game) game->GetDesc(&desc);
        if (!desc.IndependentBlendEnable) std::fill_n(desc.RenderTarget + 1, 7, desc.RenderTarget[0]);
        desc.IndependentBlendEnable = TRUE;
        desc.RenderTarget[kAlbedo] = {TRUE, D3D11_BLEND_SRC_ALPHA, D3D11_BLEND_INV_SRC_ALPHA, D3D11_BLEND_OP_ADD, D3D11_BLEND_ZERO, D3D11_BLEND_ZERO,
                                      D3D11_BLEND_OP_ADD, desc.RenderTarget[kAlbedo].RenderTargetWriteMask};
        ID3D11BlendState* faded = nullptr;
        if (FAILED(device->CreateBlendState(&desc, &faded))) return nullptr;
        Blend& b = blend[nextBlend++ % ARRAYSIZE(blend)];
        SafeRelease(b.game);
        SafeRelease(b.faded);
        if (game) game->AddRef();
        b = {game, faded};
        return faded;
    }
};

void Pass::RegisterVertexShader(const void* code, SIZE_T size, ID3D11VertexShader* shader) {
    const Kind kind = Identify(code, size);
    if (kind == Kind::None) return;
    AcquireSRWLockExclusive(&m_lock);
    const LONG n = m_shaderCount;
    bool known = false;
    for (LONG i = 0; i < n; ++i) known |= m_shaders[i].shader == shader;
    const bool added = !known && n < kMaxShaders;
    if (added) {
        shader->AddRef();
        m_shaders[n] = {shader, kind};
        InterlockedExchange(&m_shaderCount, n + 1);
    }
    ReleaseSRWLockExclusive(&m_lock);
    if (added) ProxyLog(1, "Track mud: %s vertex shader found (%ld)", kind == Kind::Link ? "track" : "wheel", static_cast<long>(n + 1));
    else if (!known) ProxyLog(1, "Track mud: too many vertex shaders, parts drawn with this one stay stock");
}

void Pass::Release() {
    if (m_state) {
        InterlockedExchange(&m_state->stop, 1);
        if (m_state->wake) SetEvent(m_state->wake);
        // A mesh takes about a second at most. If the worker is stuck, its memory is left to it.
        if (!m_state->thread || WaitForSingleObject(m_state->thread, 5000) == WAIT_OBJECT_0) {
            m_state->lock = SRWLOCK_INIT;  // at process exit the thread may have ended while holding it
            m_state->busy = nullptr;
            delete m_state;
        }
        m_state = nullptr;
    }
    for (LONG i = 0; i < m_shaderCount; ++i) m_shaders[i].shader->Release();
    m_shaderCount = 0;
    m_kind = Kind::None;
    m_vehicle = nullptr;
    m_mapped = nullptr;
    m_view = nullptr;
    SafeRelease(m_viewBuffer);
    SafeRelease(m_held);
}

void Pass::BindShader(ID3D11Device* device, ID3D11DeviceContext* ctx, ID3D11VertexShader* shader) {
    Flush(ctx);
    m_kind = Kind::None;
    m_vehicle = nullptr;
    m_mapped = nullptr;
    m_dissolving = false;
    m_newWheels = false;
    const LONG n = __atomic_load_n(&m_shaderCount, __ATOMIC_ACQUIRE);
    Kind kind = Kind::None;
    for (LONG i = 0; i < n; ++i) {
        if (m_shaders[i].shader == shader) kind = m_shaders[i].kind;
    }
    if (kind == Kind::None) {
        // Without a known shader the reason still has to reach the log.
        if ((++m_binds & 63) == 0) Report(device, GetTickCount());
        return;
    }
    const uint32_t now = GetTickCount();
    Report(device, now);
    if (!m_state->Read(now)) return;
    m_state->progress.bound = true;
    m_kind = kind;
}

void Pass::Report(ID3D11Device* device, uint32_t now) {
    if (!m_state) {
        m_state = new State(device);
        m_state->uploadHere = (device->GetCreationFlags() & D3D11_CREATE_DEVICE_SINGLETHREADED) != 0;
        m_state->EnsurePipeline();  // ahead of the first tank in battle; a failure is acted on there
    }
    if (static_cast<int32_t>(now - m_nextReportMs) < 0) return;
    m_nextReportMs = now + kReportMs;
    m_state->Read(now);
    m_state->Report(now, m_shaderCount > 0);
}

void* Pass::MappedSlow(ID3D11Resource* resource, void* data) {
    const auto open = [&](UINT size) { return static_cast<uint8_t*>(m_constants ? m_constants->Open(resource, data, size) : data); };
    if (resource == m_viewBuffer) {
        m_view = resource;
        return m_viewData = open(kViewSize);
    }
    D3D11_RESOURCE_DIMENSION dimension;
    resource->GetType(&dimension);
    if (dimension != D3D11_RESOURCE_DIMENSION_BUFFER) return data;
    D3D11_BUFFER_DESC desc = {};
    static_cast<ID3D11Buffer*>(resource)->GetDesc(&desc);
    if (!(desc.BindFlags & D3D11_BIND_CONSTANT_BUFFER)) return data;
    m_bones = m_kind == Kind::Wheel && desc.ByteWidth == kBonesSize;
    if (!m_bones && desc.ByteWidth != (m_kind == Kind::Link ? kLinkGlobals : kWheelGlobals)) return data;
    m_mapped = resource;
    m_data = open(desc.ByteWidth);
    m_vehicle = nullptr;
    m_newWheels = false;
    return m_data;
}

namespace {

void ScaleDirt(uint8_t* at, float amount) {
    float v[2];
    memcpy(v, at, sizeof(v));
    v[0] *= amount;
    v[1] *= amount;
    memcpy(at, v, sizeof(v));
}

float ReadFloat(const uint8_t* at) {
    float v;
    memcpy(&v, at, sizeof(v));
    return v;
}

}  // namespace

bool Pass::UnmappingSlow(ID3D11DeviceContext* ctx, ID3D11Resource* resource) {
    if (resource == m_view) {
        m_view = nullptr;
        m_state->SeeCamera(m_viewData);
        return false;
    }
    uint8_t* const data = m_data;
    m_mapped = nullptr;
    if (m_kind == Kind::Link) {
        float at[3];
        memcpy(at, data + kLinkWorldPosition, sizeof(at));
        m_vehicle = m_state->Nearest(at);
        if (!m_vehicle) return false;
        m_state->progress.matched = true;
        const float offset = ReadFloat(data + kLinkOffset);
        m_side = offset < 0 ? 0 : 1;
        float axes[2][3];  // sideways and forward
        memcpy(axes[0], data + kLinkWorld, sizeof(axes[0]));
        memcpy(axes[1], data + kLinkWorld + 32, sizeof(axes[1]));
        const float length = sqrtf(axes[1][0] * axes[1][0] + axes[1][1] * axes[1][1] + axes[1][2] * axes[1][2]);
        for (int k = 0; k < 3; ++k) {
            m_place[k] = at[k] + axes[0][k] * offset;
            m_forward[k] = length > 0 ? axes[1][k] / length : 0;
        }
        ScaleDirt(data + kLinkDirt, Clamp01(m_vehicle->links[m_side]));
        if (ReadFloat(data + kLinkDissolve) != 0) m_vehicle = nullptr;
        return false;
    }
    if (!m_bones) {
        FlushSlow(ctx);  // only one buffer waits at a time
        m_held = resource;
        m_held->AddRef();
        m_heldData = data;
        return true;
    }

    // Wheels: the bones hold no vehicle position, so take the middle of the four corner wheels.
    ID3D11Buffer *vb = nullptr, *ib = nullptr;
    UINT stride = 0, offset = 0;
    DXGI_FORMAT format;
    ctx->IAGetVertexBuffers(0, 1, &vb, &stride, &offset);
    ctx->IAGetIndexBuffer(&ib, &format, &offset);
    m_newWheels = !m_dissolving;
    for (const Shape* s : m_state->shapes) {
        if (s->kind != Kind::Wheel || s->vb != vb || s->ib != ib || s->stage != Shape::Ready) continue;
        m_newWheels = false;
        float middle[3] = {};
        for (int c : s->corner) {
            const Wheel& w = s->chassis.wheels[static_cast<size_t>(c)];
            if (w.bone + 2 >= static_cast<int>(kBonesSize / 16)) continue;
            float m[12];
            memcpy(m, data + w.bone * 16, sizeof(m));
            for (int k = 0; k < 3; ++k) middle[k] += .25f * (m[k * 4] * w.x + m[k * 4 + 1] * w.y + m[k * 4 + 2] * w.z + m[k * 4 + 3]);
        }
        m_vehicle = m_state->Nearest(middle);
        if (m_vehicle) break;
    }
    SafeRelease(vb);
    SafeRelease(ib);
    if (m_vehicle) m_state->progress.matched = true;
    if (m_held && m_vehicle) {
        ScaleDirt(m_heldData + kWheelDirt, Clamp01(.5f * (m_vehicle->wheels[0] + m_vehicle->wheels[1])));
        m_dissolving = ReadFloat(m_heldData + kWheelDissolve) != 0;
    }
    if (m_dissolving) m_vehicle = nullptr;
    FlushSlow(ctx);
    return false;
}

void Pass::FlushSlow(ID3D11DeviceContext* ctx) {
    if (!m_held) return;
    if (m_constants) m_constants->Close(m_held);
    ctx->Unmap(m_held, 0);
    m_held->Release();
    m_held = nullptr;
}

void Pass::AfterDrawSlow(ID3D11DeviceContext* ctx, UINT indexCount, UINT instances, UINT start, INT base, UINT startInstance, track_blur::Pass* blur) {
    State& state = *m_state;
    const Vehicle none = {};
    const Vehicle& vehicle = m_vehicle ? *m_vehicle : none;
    const bool link = m_kind == Kind::Link;
    const UINT stride = link ? kLinkStride : kWheelStride;
    if (!indexCount || indexCount % 3 || !instances || (!link && instances != 1)) return;

    // Slot 3 (velocity) can be empty.
    ID3D11RenderTargetView* targets[3] = {};
    ctx->OMGetRenderTargets(3, targets, nullptr);
    const bool gbuffer = targets[2] != nullptr;
    for (ID3D11RenderTargetView*& t : targets) SafeRelease(t);
    if (!gbuffer) return;
    if (!state.EnsurePipeline() || !state.EnsureWorker()) {
        state.broken = true;
        return;
    }

    ID3D11Buffer *vb = nullptr, *ib = nullptr, *instanceVb = nullptr;
    UINT vbStride = 0, vbOffset = 0, ibOffset = 0, instanceStride = 0, instanceOffset = 0;
    DXGI_FORMAT format = DXGI_FORMAT_UNKNOWN;
    ctx->IAGetVertexBuffers(0, 1, &vb, &vbStride, &vbOffset);
    ctx->IAGetIndexBuffer(&ib, &format, &ibOffset);
    if (link) ctx->IAGetVertexBuffers(kInstanceSlot, 1, &instanceVb, &instanceStride, &instanceOffset);

    const uint32_t now = GetTickCount();
    const int own = m_vehicle && m_vehicle->flags & kVehicleOwn ? 1 : 0;
    Built* built = nullptr;
    Shape* shape = nullptr;
    if (vb && ib && vbStride == stride && format == DXGI_FORMAT_R16_UINT && (!link || (instanceVb && instanceStride == kInstanceStride))) {
        state.CheckTiles();
        shape = state.Find(m_kind, vb, vbOffset, ib, ibOffset, start, indexCount, base);
        if (shape) {
            state.Capture(ctx, *shape, now, instanceVb, instanceOffset + startInstance * kInstanceStride, instances);
            if (m_vehicle) {
                bool listed = false;
                for (uint32_t i = 0; i < shape->vehicleCount; ++i) listed |= shape->vehicles[i] == m_vehicle->id;
                if (!listed && shape->vehicleCount < ARRAYSIZE(shape->vehicles)) shape->vehicles[shape->vehicleCount++] = m_vehicle->id;
                state.Request(*shape, own, now);
                built = &shape->built[own];
                state.progress.inPass = true;
                state.progress.noMesh |= shape->stage == Shape::Unusable;
            }
        }
    }
    if (built && built->state == 2) built->state = state.Upload(*built) ? 3 : 4;
    if (built) {
        state.progress.ready |= built->state == 3;
        state.progress.noMesh |= built->state == 4;
    }
    if (state.uploadHere && state.tileState == 2 && !state.tiles && !state.UploadTiles()) state.tileState = 3;

    float amounts[2];
    for (int i = 0; i < 2; ++i) amounts[i] = Clamp01(link ? vehicle.links[m_side] : vehicle.wheels[i]);
    float most = amounts[0] > amounts[1] ? amounts[0] : amounts[1];
    int level = -1;
    if (built && built->state == 3 && state.tileState == 2 && state.tileMaterial == state.material && most > .002f) {
        D3D11_VIEWPORT viewport = {};
        UINT one = 1;
        ctx->RSGetViewports(&one, &viewport);
        ID3D11Buffer* view = nullptr;
        ctx->VSGetConstantBuffers(2, 1, &view);
        if (view != m_viewBuffer) {
            // Not read yet: the mod's camera has to do until the game writes this buffer again.
            state.camera[3] = 0;
            SafeRelease(m_viewBuffer);
            D3D11_BUFFER_DESC desc = {};
            if (view) view->GetDesc(&desc);
            if (desc.ByteWidth == kViewSize) {
                m_viewBuffer = view;
                m_viewBuffer->AddRef();
            }
        }
        SafeRelease(view);
        float sq = 0;
        const bool seen = state.camera[3] > 0;  // the mod's camera stands still in a pause
        const float* camera = seen ? state.camera : state.shm.camera;
        for (int k = 0; k < 3; ++k) sq += (vehicle.position[k] - camera[k]) * (vehicle.position[k] - camera[k]);
        const float pixels = viewport.Height * .5f * (seen ? state.camera[3] : state.shm.focal) / sqrtf(sq > 1 ? sq : 1);
        for (int l = 0; l < kLods && level < 0; ++l) {
            if (pixels > kLodPixels[l]) level = l;
        }
        if (level == 0 && !own) level = 1;
    }
    if (level >= 0) {
        if (!built->firstUseMs) built->firstUseMs = now ? now : 1;
        const uint32_t since = now - built->firstUseMs;
        const float fade = since < kFadeInMs ? static_cast<float>(since) / kFadeInMs : 1;
        most *= fade;
        int bucket = 0;
        while (bucket + 1 < kBuckets && most > kBucketStart[bucket + 1]) ++bucket;

        Constants c = {};
        for (int k = 0; k < kGrounds; ++k) c.layers[k] = LayerOf(k, state.material, state.tileHeaders, state.shm.tint);
        for (int i = 0; i < 2; ++i) {
            const int side = link ? m_side : i;
            c.state[i] = amounts[i] * fade;
            c.state[2 + i] = Clamp01(vehicle.wet[side]);
            float sum = 0;
            for (int k = 0; k < kSnow; ++k) c.cuts[i][k] = Clamp01(sum += Clamp01(vehicle.mix[side][k]));
        }
        c.shape[0] = kLooks[state.material].misc[3];
        c.shape[1] = kLooks[state.material].noise[2];

        ID3D11RasterizerState* gameRaster = nullptr;
        ctx->RSGetState(&gameRaster);
        ID3D11RasterizerState* culled = state.Culled(gameRaster);
        ID3D11BlendState* gameBlend = nullptr;
        FLOAT blendFactor[4];
        UINT sampleMask = 0;
        ctx->OMGetBlendState(&gameBlend, blendFactor, &sampleMask);
        ID3D11BlendState* faded = state.Faded(gameBlend);
        D3D11_MAPPED_SUBRESOURCE mapped = {};
        if (culled && faded && SUCCEEDED(ctx->Map(state.constants, 0, D3D11_MAP_WRITE_DISCARD, 0, &mapped))) {
            memcpy(mapped.pData, &c, sizeof(c));
            ctx->Unmap(state.constants, 0);

            ID3D11VertexShader* gameVs = nullptr;
            ID3D11PixelShader* gamePs = nullptr;
            ID3D11InputLayout* gameLayout = nullptr;
            ID3D11Buffer *gameVsCb = nullptr, *gamePsCb = nullptr;
            ID3D11ShaderResourceView* gameTiles = nullptr;
            ID3D11SamplerState* gameSampler = nullptr;
            ctx->VSGetShader(&gameVs, nullptr, nullptr);
            ctx->PSGetShader(&gamePs, nullptr, nullptr);
            ctx->IAGetInputLayout(&gameLayout);
            ctx->VSGetConstantBuffers(13, 1, &gameVsCb);
            ctx->PSGetConstantBuffers(13, 1, &gamePsCb);
            ctx->PSGetShaderResources(20, 1, &gameTiles);
            ctx->PSGetSamplers(10, 1, &gameSampler);

            const int part = link ? 0 : 1;
            const UINT ownStride = sizeof(Vertex), zero = 0;
            ctx->IASetInputLayout(state.layout[part]);
            ctx->IASetVertexBuffers(0, 1, &built->vb, &ownStride, &zero);
            ctx->IASetIndexBuffer(built->ib, DXGI_FORMAT_R16_UINT, 0);
            ctx->VSSetShader(state.vs[part], nullptr, 0);
            ctx->PSSetShader(state.ps[level ? 1 : 0], nullptr, 0);
            ctx->VSSetConstantBuffers(13, 1, &state.constants);
            ctx->PSSetConstantBuffers(13, 1, &state.constants);
            ctx->PSSetShaderResources(20, 1, &state.tiles);
            ctx->PSSetSamplers(10, 1, &state.sampler);
            ctx->RSSetState(culled);
            ctx->OMSetBlendState(faded, blendFactor, sampleMask);
            // Every nth link shares a deposit: one draw per deposit that steps over n instances at a time.
            // Counting starts at the link that was first when the track was first seen, so there are up to two runs.
            const UINT batch = own ? kVariants : kVariants / 2, first = instanceOffset + kInstanceStride * startInstance;
            const UINT shift = link ? state.Shift(ctx, *shape, vehicle.id * 2 + static_cast<UINT>(m_side), now, m_place, m_forward, instanceVb, first, instances) : 0;
            const auto draw = [&] {
                if (link) {
                    const bool closed = instances % batch == 0;  // the deposits repeat without a seam
                    const UINT runs[2][3] = {{0, closed ? instances : shift, instances - shift}, {shift, closed ? 0 : instances - shift, 0}};
                    for (const auto& [from, links, id] : runs) {
                        for (UINT k = 0; k < batch && k < links; ++k) {
                            const Range& r = built->mesh.ranges[level][((id + k) % batch * (kVariants / batch) + static_cast<UINT>(m_side) * (kVariants / 2)) % kVariants];
                            if (!r.upTo[bucket]) continue;
                            const UINT step = kInstanceStride * batch, at = first + kInstanceStride * (from + k);
                            ctx->IASetVertexBuffers(kInstanceSlot, 1, &instanceVb, &step, &at);
                            ctx->DrawIndexedInstanced(r.upTo[bucket], (links + batch - 1 - k) / batch, r.first, 0, 0);
                            state.progress.drawn = true;
                        }
                    }
                    ctx->IASetVertexBuffers(kInstanceSlot, 1, &instanceVb, &instanceStride, &instanceOffset);
                } else {
                    const Range& r = built->mesh.ranges[level][0];
                    if (r.upTo[bucket]) {
                        ctx->DrawIndexed(r.upTo[bucket], r.first, 0);
                        state.progress.drawn = true;
                    }
                }
            };
            draw();
            if (blur && level < 2 && blur->BeginMud(ctx)) {
                draw();
                blur->EndMud(ctx);
            }

            ctx->OMSetBlendState(gameBlend, blendFactor, sampleMask);
            ctx->RSSetState(gameRaster);
            ctx->PSSetSamplers(10, 1, &gameSampler);
            ctx->PSSetShaderResources(20, 1, &gameTiles);
            ctx->PSSetConstantBuffers(13, 1, &gamePsCb);
            ctx->VSSetConstantBuffers(13, 1, &gameVsCb);
            ctx->PSSetShader(gamePs, nullptr, 0);
            ctx->VSSetShader(gameVs, nullptr, 0);
            ctx->IASetIndexBuffer(ib, format, ibOffset);
            ctx->IASetVertexBuffers(0, 1, &vb, &vbStride, &vbOffset);
            ctx->IASetInputLayout(gameLayout);
            SafeRelease(gameVs);
            SafeRelease(gamePs);
            SafeRelease(gameLayout);
            SafeRelease(gameVsCb);
            SafeRelease(gamePsCb);
            SafeRelease(gameTiles);
            SafeRelease(gameSampler);
        }
        SafeRelease(gameRaster);
        SafeRelease(gameBlend);
    }
    SafeRelease(vb);
    SafeRelease(ib);
    SafeRelease(instanceVb);
}

}  // namespace track_mud
