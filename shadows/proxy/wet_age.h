#pragma once

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#include <d3d11.h>
#include <stdint.h>

// Seconds since a tank left the water, and how it tilted lately, for the wet tank shader (wet_shading.hlsl).
//
// The game only tells its tank shaders how deep a tank stands now, how wet it still is and where each part is. This follows that
// from frame to frame and writes the rest into bytes of the same constants that these shaders leave unused.
// Nothing happens without the wet tank shaders: only their vertex shaders carry the chunk that names the place (wet_shading.py).
namespace wet_age {

struct Place {
    uint32_t size, offset;  // of the constants, and of the four bytes for the time in them
    uint32_t world;         // of the matrix, 0 in skinned shaders (turrets and guns)
    uint32_t way[6];        // of a PackedWay
};
bool FindPlace(const void* code, SIZE_T size, Place* place);

// Which way water is pushed on a tank, in metres sideways per metre down: along x and z of the world.
struct Way {
    float push[2];      // newest sample minus gravity now, which the shader knows better
    float age;          // of the newest sample in seconds
    float x[8], z[8];   // by how much each sample differs from the one after it, newest first
};
struct PackedWay {
    uint32_t words[6] = {};
};
PackedWay Pack(const Way& way);

// The tanks in view. They have no name here, but wetness changes little between two frames.
class Clock {
public:
    // depth and level: shares of the tank's height. Returns what the shader reads, 0 for a tank that came into view already wet.
    uint32_t Tick(float depth, float level, double now);
    // The depth that Tick got last, without the game's steps.
    float Depth() const { return m_depth; }
    // How the hull of the tank that Tick returned the time of tilted, for its turret and gun. Kept here, null if Tick returned 0.
    PackedWay* Tilt() { return m_ticked ? &m_ticked->way : nullptr; }

private:
    struct Tank {
        float depth, level;
        float shown, from;    // the depth without steps, and what it was when the last step came
        double stepped;
        float high;       // where the water stood highest
        double highAt;    // when it last stood there
        double seen, changed;
        double climb, since;  // the way out of the water, and the time after it
        bool known;
        PackedWay way;
    };
    static constexpr int kMaxTanks = 40;
    Tank* m_ticked = nullptr;   // until the next Tick
    float m_depth = 0;
    Tank m_tanks[kMaxTanks] = {};
    int m_count = 0;
};

// Hulls in view, each with its own past. They have no name here, but move little between two frames.
class Ways {
public:
    static constexpr double kStep = .45;  // WAY_STEP of the shader
    // world: the part's matrix, the last row is its place. clock: what Clock returned, which stands still in a paused replay.
    bool Tick(const float (&world)[16], uint32_t clock, double now, Way* way);

private:
    struct Part {
        float world[16];
        uint32_t clock;
        double seen, changed;
        double time, sampled;        // seconds that were not paused
        float speed[3], jolt[3];     // smoothed, metres per second and per second squared
        float push[2], old[2];       // smoothed: now, and over the last seconds
        float samples[8][2];
    };
    static constexpr int kMaxParts = 96;
    Part m_parts[kMaxParts] = {};
    int m_count = 0;
};

class Pass {
public:
    Pass() = default;
    Pass(const Pass&) = delete;
    Pass& operator=(const Pass&) = delete;

    void RegisterVertexShader(const void* code, SIZE_T size, ID3D11VertexShader* shader);  // any thread
    void Release();

    // The rest runs on the immediate context's thread.
    void BindShader(ID3D11VertexShader* shader) {
        m_place = __atomic_load_n(&m_count, __ATOMIC_ACQUIRE) ? Find(shader) : nullptr;
        m_mapped = nullptr;
    }
    void Mapped(ID3D11Resource* resource, void* data) {
        if (m_place) MappedSlow(resource, data);
    }
    void Unmapping(ID3D11Resource* resource) {
        if (m_mapped && resource == m_mapped) Write();
    }

private:
    const Place* Find(ID3D11VertexShader* shader) const;
    void MappedSlow(ID3D11Resource* resource, void* data);
    void Write();

    struct Entry {
        ID3D11VertexShader* shader;
        Place place;
    };
    static constexpr uint32_t kSlots = 1024;  // power of two, at most half of them used
    Entry m_shaders[kSlots] = {};
    LONG m_count = 0;
    SRWLOCK m_lock = SRWLOCK_INIT;
    const Place* m_place = nullptr;
    ID3D11Resource* m_mapped = nullptr;
    uint8_t* m_data = nullptr;
    Clock m_clock;
    Ways m_ways;
};

}  // namespace wet_age
