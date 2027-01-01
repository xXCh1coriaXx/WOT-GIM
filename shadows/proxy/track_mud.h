#pragma once

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#include <d3d11.h>
#include <stddef.h>
#include <stdint.h>

// 3D mud, snow and sand on tank tracks and road wheels.
//
// After the game draws a track or a set of wheels into the G-buffer, this draws a second mesh with the clumps on top of it.
// The mesh is built once per tank type from the game's own shape (track_mud_mesh.cpp) on a low-priority thread.
// How much each vehicle carries comes from the in-game mod (mod_wotgim_track_mud.py) through shared memory
// `Local\WotGimTrackMud_<pid>` (env WOTGIM_TRACK_MUD_SHM in tests). Without fresh data nothing is changed or drawn.
// The game's painted-on track dirt is scaled by the same amount, so tracks start clean.
class ConstantShadow;

namespace track_blur {
class Pass;
}

namespace track_mud {

constexpr uint32_t kShmMagic = 0x4D544757u;  // "WGTM" little-endian
constexpr uint32_t kShmVersion = 2u;
constexpr uint32_t kMaxVehicles = 40u;
constexpr uint32_t kFlagActive = 1u;  // in a battle
constexpr uint32_t kVehicleOwn = 1u;

// What a deposit is made of. Neighbours in this order can blend into each other.
enum Ground { kSoil, kGrass, kSand, kRock, kSnow, kGrounds };

struct Vehicle {
    uint32_t id;
    uint32_t flags;
    float position[3];
    float velocity[3];  // metres per second of real time
    float links[2];     // amount on the left and right track, 0..1
    float wheels[2];
    float wet[2];
    float mix[2][kGrounds];  // shares of each ground on the left and right side, together 1
};
static_assert(sizeof(Vehicle) == 96, "Vehicle must be 96 bytes");

struct Shm {
    uint32_t magic, version, pid;
    uint32_t seq;  // odd while writing
    uint64_t timestampMs;  // Unix time
    uint32_t flags, vehicleCount;
    uint32_t session;   // changes with every battle
    uint32_t material;  // track_mud::Material
    float tint[3];      // the map's ground colour relative to the palette's
    float camera[3];
    float focal;  // 1 / tan(vertical field of view / 2)
    uint32_t pad[3];
    Vehicle vehicles[kMaxVehicles];
};
static_assert(sizeof(Shm) == 80 + 96 * kMaxVehicles, "Shm layout");
static_assert(offsetof(Shm, timestampMs) == 16 && offsetof(Shm, vehicles) == 80, "Shm layout");

enum class Kind : uint8_t { None, Link, Wheel };
Kind Identify(const void* code, SIZE_T size);  // a vertex shader of the track or wheel colour pass, or None

struct State;

class Pass {
public:
    Pass() = default;
    Pass(const Pass&) = delete;
    Pass& operator=(const Pass&) = delete;

    // Any thread. Keeps the vertex shaders of the track and wheel colour passes, recognised by their constant buffer layout.
    void RegisterVertexShader(const void* code, SIZE_T size, ID3D11VertexShader* shader);
    void Release();

    // The rest runs on the immediate context's thread.
    void UseConstants(ConstantShadow* constants) { m_constants = constants; }
    void BindShader(ID3D11Device* device, ID3D11DeviceContext* ctx, ID3D11VertexShader* shader);
    void Mapped(ID3D11Resource* resource, void* data) {
        if (resource == m_viewBuffer) {
            m_view = resource;
            m_viewData = static_cast<uint8_t*>(data);
        } else if (m_kind != Kind::None) {
            MappedSlow(resource, data);
        }
    }
    // True: the unmap is held back until the wheels' position is known.
    bool Unmapping(ID3D11DeviceContext* ctx, ID3D11Resource* resource) {
        return resource && (resource == m_mapped || resource == m_view) ? UnmappingSlow(ctx, resource) : false;
    }
    void BeforeMap(ID3D11DeviceContext* ctx, ID3D11Resource* resource) {
        if (m_held && m_held == resource) FlushSlow(ctx);
    }
    // Before anything that could use a held buffer.
    void Flush(ID3D11DeviceContext* ctx) {
        if (m_held) FlushSlow(ctx);
    }
    // blur: null when off.
    void AfterDraw(ID3D11DeviceContext* ctx, UINT indexCount, UINT instances, UINT start, INT base, UINT startInstance, track_blur::Pass* blur) {
        if (m_vehicle || m_newWheels) AfterDrawSlow(ctx, indexCount, instances, start, base, startInstance, blur);
    }

private:
    void MappedSlow(ID3D11Resource* resource, void* data);
    bool UnmappingSlow(ID3D11DeviceContext* ctx, ID3D11Resource* resource);
    void FlushSlow(ID3D11DeviceContext* ctx);
    void Report(ID3D11Device* device, uint32_t now);
    void AfterDrawSlow(ID3D11DeviceContext* ctx, UINT indexCount, UINT instances, UINT start, INT base, UINT startInstance, track_blur::Pass* blur);

    static constexpr LONG kMaxShaders = 8;
    struct Shader {
        ID3D11VertexShader* shader;
        Kind kind;
    };
    SRWLOCK m_lock = SRWLOCK_INIT;
    volatile LONG m_shaderCount = 0;
    Shader m_shaders[kMaxShaders] = {};

    State* m_state = nullptr;
    uint32_t m_binds = 0, m_nextReportMs = GetTickCount();
    Kind m_kind = Kind::None;
    ID3D11Resource* m_mapped = nullptr;  // the buffer being written, one of the two below
    uint8_t* m_data = nullptr;
    bool m_bones = false;
    // The camera constants of the track and wheel draws. The game writes them once per pass, under any shader.
    ID3D11Buffer* m_viewBuffer = nullptr;
    ID3D11Resource* m_view = nullptr;  // the same while it is being written
    uint8_t* m_viewData = nullptr;
    ID3D11Resource* m_held = nullptr;  // wheel constants whose unmap waits
    uint8_t* m_heldData = nullptr;
    ConstantShadow* m_constants = nullptr;  // owned by the device; null when off
    const Vehicle* m_vehicle = nullptr;  // whose track or wheels the next draws are
    int m_side = 0;
    float m_place[3] = {}, m_forward[3] = {};  // of that track in the world
    bool m_dissolving = false;
    bool m_newWheels = false;  // wheels not read yet, so their vehicle is unknown
};

}  // namespace track_mud
