#include "wet_age.h"

#include <math.h>
#include <string.h>

#include "config.h"

namespace wet_age {

namespace {

constexpr uint32_t kDirtWet = 44;    // bytes from g_dirtWetParams to the free place
constexpr float kDry = 0.004f;
constexpr float kOut = 0.01f;        // depth below which the tank counts as out of the water
constexpr double kForget = 20;       // seconds out of view
constexpr double kPause = 0.1;
constexpr double kEven = 0.3;        // seconds that a step of the depth is spread over, a little longer than they are apart
constexpr float kEntering = 0.2f;    // less wet than this, a new tank is taken to drive in: the first step is up to .15

constexpr uint32_t kMark = 7717;     // WAY_MARK of the shader
constexpr double kPartForget = 2;
constexpr float kDrag = 0.02f;       // wind, in gravities per metre per second
constexpr float kPushMost = 0.35f;

double Seconds() {
    static const double period = [] {
        LARGE_INTEGER f;
        QueryPerformanceFrequency(&f);
        return 1.0 / static_cast<double>(f.QuadPart);
    }();
    LARGE_INTEGER now;
    QueryPerformanceCounter(&now);
    return static_cast<double>(now.QuadPart) * period;
}

uint32_t Step(double v, double scale, uint32_t most) {
    v = v * scale + .5;
    return v > 0 ? (v < most ? static_cast<uint32_t>(v) : most) : 0;
}

uint32_t Slot(const void* shader) { return static_cast<uint32_t>((reinterpret_cast<uintptr_t>(shader) >> 4) * 0x9E3779B1u) >> 22; }

}  // namespace

bool FindPlace(const void* code, SIZE_T size, Place* place) {
    const uint8_t* p = static_cast<const uint8_t*>(code);
    if (size < 32 || memcmp(p, "DXBC", 4)) return false;
    uint32_t chunks = 0;
    memcpy(&chunks, p + 28, 4);
    for (uint32_t i = 0; i < chunks && 36ull + 4ull * i <= size; ++i) {
        uint32_t at = 0;
        memcpy(&at, p + 32 + 4 * i, 4);
        if (at > size || size - at < 8 + sizeof(*place) || memcmp(p + at, "WGWA", 4)) continue;
        memcpy(place, p + at + 8, sizeof(*place));
        for (const uint32_t way : place->way) {
            if (way & 3 || way >= place->size) return false;
        }
        return place->size <= 4096 && !(place->offset & 3) && place->offset >= kDirtWet && place->offset + 4 <= place->size &&
               place->world < place->size && place->world + 64 <= place->size;
    }
    return false;
}

uint32_t Clock::Tick(float depth, float level, double now) {
    m_ticked = nullptr;
    m_depth = depth;
    if (!(level > kDry) || !(level <= 1.5f) || !(depth >= 0) || !(depth <= 1.5f)) return 0;
    Tank* tank = nullptr;
    float nearest = 1;
    for (int i = 0; i < m_count;) {
        Tank& t = m_tanks[i];
        if (now - t.seen > kForget) {
            t = m_tanks[--m_count];
            continue;
        }
        // The game moves depth four times a second, in steps of up to a fifth of the height and from there straight to 0. Wetness
        // runs smoothly: it follows the water up within a second and dries slowly. So depth only decides between equally wet tanks.
        const float rise = level - t.level, gone = static_cast<float>(now - t.seen);
        const float allowed = fminf(rise > 0 && (depth > 0 || t.depth > 0) ? .05f + 2 * gone : .05f + .05f * gone, .35f);
        const float off = fabsf(rise) + .1f * fabsf(depth - t.depth);
        if (off < nearest && fabsf(rise) <= allowed) {
            nearest = off;
            tank = &t;
        }
        ++i;
    }
    const bool in = depth > kOut;
    if (!tank) {
        if (m_count == kMaxTanks) return 0;
        tank = &m_tanks[m_count++];
        const float shown = level < kEntering ? 0 : depth;
        *tank = {depth, level, shown, shown, now, depth > level ? depth : level, now, now, now, 0, 0, in, {}};
    }
    Tank& t = *tank;
    if (depth != t.depth) {
        t.from = t.shown;
        t.stepped = now;
    }
    t.shown = m_depth = t.from + (depth - t.from) * static_cast<float>(fmin((now - t.stepped) / kEven, 1));
    if (in) {
        if (depth >= t.high - .01f || !t.known) {
            t.high = depth > t.high || !t.known ? depth : t.high;
            t.highAt = now;
        }
        t.known = true;
        t.climb = now - t.highAt;
        t.since = 0;
        t.changed = now;
    } else if (depth != t.depth || level != t.level) {
        // The level stands still while a replay is paused, and so does the water.
        t.since += now - t.seen > kPause ? now - t.changed : fmin(now - t.changed, .5);
        t.changed = now;
    }
    t.depth = depth;
    t.level = level;
    t.seen = now;
    if (!t.known) return 0;
    m_ticked = tank;
    // At least one step of height, so that this is never the 0 of an unknown tank.
    const uint32_t high = Step(t.high, 63, 63);
    return Step(t.since, 1024, 0x3FFFF) | Step(t.climb, 16, 255) << 18 | (high ? high : 1) << 26;
}

bool Ways::Tick(const float (&world)[16], uint32_t clock, double now, Way* way) {
    const float *const x = world, *const y = world + 4, *const z = world + 8, *const place = world + 12;
    // Upright enough, and neither scaled nor garbage.
    const float size = y[0] * y[0] + y[1] * y[1] + y[2] * y[2];
    if (!(y[1] > .3f) || !(fabsf(size - 1) < .1f) || !(fabsf(place[0]) + fabsf(place[1]) + fabsf(place[2]) < 1e5f)) return false;
    Part* part = nullptr;
    float nearest = 1e9f;
    for (int i = 0; i < m_count;) {
        Part& p = m_parts[i];
        const float gone = static_cast<float>(now - p.seen);
        if (gone > kPartForget) {
            p = m_parts[--m_count];
            continue;
        }
        float off = 0, turned = 0;
        for (int k = 0; k < 3; ++k) {
            const float d = place[k] - p.world[12 + k] - p.speed[k] * gone;
            off += d * d;
            turned += fabsf(x[k] - p.world[k]) + fabsf(z[k] - p.world[8 + k]);
        }
        const float reach = .4f + 20 * fminf(gone, .15f);
        // Things on a hull sit close together and may only differ by how they point.
        if (off < reach * reach && off + .2f * turned < nearest) {
            nearest = off + .2f * turned;
            part = &p;
        }
        ++i;
    }
    const float gravity[2] = {-x[1] / y[1], -z[1] / y[1]};
    if (!part) {
        if (m_count == kMaxParts) return false;
        part = &m_parts[m_count++];
        *part = {};
        for (int k = 0; k < 2; ++k) {
            part->push[k] = part->old[k] = gravity[k];
            for (auto& sample : part->samples) sample[k] = gravity[k];
        }
        memcpy(part->world, world, sizeof(world));
        part->clock = clock;
        part->seen = part->changed = now;
    }
    Part& p = *part;
    const float dt = static_cast<float>(fmin(now - p.changed, .5));
    if (dt > 0 && (clock != p.clock || memcmp(p.world, world, sizeof(world)))) {
        p.changed = now;
        p.time += dt;
        const float soon = 1 - expf(-dt / .25f), late = 1 - expf(-dt / 4);
        for (int k = 0; k < 3; ++k) {
            const float speed = p.speed[k] + ((place[k] - p.world[12 + k]) / dt - p.speed[k]) * soon;
            p.jolt[k] += ((speed - p.speed[k]) / dt - p.jolt[k]) * soon;
            p.speed[k] = speed;
        }
        for (int k = 0; k < 2; ++k) {
            const float* const axis = k ? z : x;
            float pushed = 0;
            for (int i = 0; i < 3; ++i) pushed -= (p.jolt[i] / 9.81f + kDrag * p.speed[i]) * axis[i];
            p.push[k] += (gravity[k] + fmaxf(-kPushMost, fminf(pushed, kPushMost)) - p.push[k]) * soon;
            p.old[k] += (p.samples[7][k] - p.old[k]) * late;
        }
        while (p.time - p.sampled >= kStep) {
            memmove(p.samples[1], p.samples[0], sizeof(p.samples) - sizeof(p.samples[0]));
            memcpy(p.samples[0], p.push, sizeof(p.push));
            p.sampled += kStep;
        }
    }
    memcpy(p.world, world, sizeof(world));
    p.clock = clock;
    p.seen = now;

    way->age = static_cast<float>(p.time - p.sampled);
    float changes[2][8], push[2], level[2][2];
    for (int k = 0; k < 2; ++k) {
        float* const change = changes[k];
        // The last sample turns into the slow mean before it drops out, so nothing jumps.
        const float last = p.samples[7][k] + (p.old[k] - p.samples[7][k]) * static_cast<float>(way->age / kStep);
        for (int i = 0; i < 6; ++i) change[i] = p.samples[i + 1][k] - p.samples[i][k];
        change[6] = last - p.samples[6][k];
        change[7] = p.old[k] - last;
        push[k] = p.samples[0][k] - gravity[k];
        // The hull's x and z as level directions in the world.
        const float* const axis = k ? z : x;
        const float length = sqrtf(axis[0] * axis[0] + axis[2] * axis[2]);
        level[k][0] = axis[0] / length;
        level[k][1] = axis[2] / length;
    }
    for (int k = 0; k < 2; ++k) {
        way->push[k] = push[0] * level[0][k] + push[1] * level[1][k];
        float* const to = k ? way->z : way->x;
        for (int i = 0; i < 8; ++i) to[i] = changes[0][i] * level[0][k] + changes[1][i] * level[1][k];
    }
    return true;
}

PackedWay Pack(const Way& way) {
    const auto whole = [](float v, float scale, int most) {
        const int n = static_cast<int>(lrintf(v * scale));
        return static_cast<uint32_t>(n > most ? most : n < -most ? -most : n);
    };
    PackedWay packed;
    packed.words[0] = (whole(way.push[0], 16384, 32767) & 0xFFFF) | whole(way.push[1], 16384, 32767) << 16;
    packed.words[1] = whole(way.age, 65536, 65535) | kMark << 16;
    for (int i = 0; i < 8; ++i) {
        packed.words[2 + i / 4] |= (whole(way.x[i], 200, 127) & 0xFF) << i % 4 * 8;
        packed.words[4 + i / 4] |= (whole(way.z[i], 200, 127) & 0xFF) << i % 4 * 8;
    }
    return packed;
}

void Pass::RegisterVertexShader(const void* code, SIZE_T size, ID3D11VertexShader* shader) {
    Place place;
    if (!FindPlace(code, size, &place)) return;
    AcquireSRWLockExclusive(&m_lock);
    uint32_t slot = Slot(shader);
    while (m_shaders[slot].shader && m_shaders[slot].shader != shader) slot = (slot + 1) & (kSlots - 1);
    if (!m_shaders[slot].shader && m_count < static_cast<LONG>(kSlots / 2)) {
        shader->AddRef();
        m_shaders[slot].place = place;
        __atomic_store_n(&m_shaders[slot].shader, shader, __ATOMIC_RELEASE);
        if (InterlockedIncrement(&m_count) == 1) ProxyLog(1, "Wet tanks: following how long tanks are out of the water");
    }
    ReleaseSRWLockExclusive(&m_lock);
}

void Pass::Release() {
    for (Entry& e : m_shaders) {
        if (e.shader) e.shader->Release();
        e = {};
    }
    m_count = 0;
    m_place = nullptr;
    m_mapped = nullptr;
}

const Place* Pass::Find(ID3D11VertexShader* shader) const {
    if (!shader) return nullptr;
    for (uint32_t slot = Slot(shader);; slot = (slot + 1) & (kSlots - 1)) {
        ID3D11VertexShader* const at = __atomic_load_n(&m_shaders[slot].shader, __ATOMIC_ACQUIRE);
        if (at == shader) return &m_shaders[slot].place;
        if (!at) return nullptr;
    }
}

void Pass::MappedSlow(ID3D11Resource* resource, void* data) {
    D3D11_RESOURCE_DIMENSION dimension;
    resource->GetType(&dimension);
    if (dimension != D3D11_RESOURCE_DIMENSION_BUFFER) return;
    D3D11_BUFFER_DESC desc = {};
    static_cast<ID3D11Buffer*>(resource)->GetDesc(&desc);
    if (!(desc.BindFlags & D3D11_BIND_CONSTANT_BUFFER) || desc.ByteWidth != m_place->size) return;
    m_mapped = resource;
    m_data = static_cast<uint8_t*>(data);
}

void Pass::Write() {
    m_mapped = nullptr;
    uint8_t* const at = m_data + m_place->offset;
    float wet[2];  // g_dirtWetParams.zw
    memcpy(wet, at - kDirtWet + 8, sizeof(wet));
    const double now = wet[1] > kDry ? Seconds() : 0;
    const uint32_t clock = wet[1] > kDry ? m_clock.Tick(wet[0], wet[1], now) : 0;
    memcpy(at, &clock, sizeof(clock));
    // Wet lines and froth would jump with the game's steps.
    if (clock) {
        const float depth = m_clock.Depth();
        memcpy(at - kDirtWet + 8, &depth, sizeof(depth));
    }
    PackedWay none, *const tilt = clock ? m_clock.Tilt() : &none;
    if (clock && m_place->world) {
        float world[16];
        memcpy(world, m_data + m_place->world, sizeof(world));
        Way way;
        if (m_ways.Tick(world, clock, now, &way)) *tilt = Pack(way);
    }
    for (int i = 0; i < 6; ++i) memcpy(m_data + m_place->way[i], &tilt->words[i], 4);
}

}  // namespace wet_age
