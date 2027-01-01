#include "track_mud_mesh.h"

#include <algorithm>
#include <cmath>
#include <cstring>
#include <queue>

namespace track_mud {
namespace {

constexpr float kPi = 3.14159265f;
constexpr float kNoSurface = -9.0f;

struct V3 {
    float x, y, z;
};
V3 operator+(V3 a, V3 b) { return {a.x + b.x, a.y + b.y, a.z + b.z}; }
V3 operator-(V3 a, V3 b) { return {a.x - b.x, a.y - b.y, a.z - b.z}; }
V3 operator*(V3 a, float s) { return {a.x * s, a.y * s, a.z * s}; }
float Dot(V3 a, V3 b) { return a.x * b.x + a.y * b.y + a.z * b.z; }
V3 Cross(V3 a, V3 b) { return {a.y * b.z - a.z * b.y, a.z * b.x - a.x * b.z, a.x * b.y - a.y * b.x}; }
float Length(V3 a) { return std::sqrt(Dot(a, a)); }
float Clamp(float v, float lo, float hi) { return std::min(std::max(v, lo), hi); }

class Random {
public:
    explicit Random(uint64_t seed) : m_state(seed * 0x9E3779B97F4A7C15ull + 0x632BE59BD9B4E019ull) { Next(); }
    uint32_t Next() {  // PCG32
        const uint64_t old = m_state;
        m_state = old * 6364136223846793005ull + 1442695040888963407ull;
        const uint32_t x = static_cast<uint32_t>(((old >> 18) ^ old) >> 27), r = static_cast<uint32_t>(old >> 59);
        return (x >> r) | (x << ((32 - r) & 31));
    }
    float Unit() { return static_cast<float>(Next() >> 8) * (1.0f / 16777216.0f); }
    float In(float lo, float hi) { return lo + (hi - lo) * Unit(); }
    float Normal() { return std::sqrt(-2.0f * std::log(1.0f - Unit())) * std::cos(2.0f * kPi * Unit()); }
    int Poisson(float mean) {
        const float limit = std::exp(-mean);
        int k = 0;
        for (float p = Unit(); p > limit && k < 200; p *= Unit()) ++k;
        return k;
    }

private:
    uint64_t m_state;
};

// Trilinear value noise, -1..1.
class Noise {
public:
    Noise(Random& rng, float scale) : m_scale(scale) {
        for (float& v : m_grid) v = rng.In(-1, 1);
        m_offset = {rng.In(0, 16), rng.In(0, 16), rng.In(0, 16)};
    }
    float At(V3 p) const {
        const V3 q = p * m_scale + m_offset;
        const float fx = std::floor(q.x), fy = std::floor(q.y), fz = std::floor(q.z);
        const int x = static_cast<int>(fx), y = static_cast<int>(fy), z = static_cast<int>(fz);
        const float u = Smooth(q.x - fx), v = Smooth(q.y - fy), w = Smooth(q.z - fz);
        const auto g = [&](int a, int b, int c) {
            return m_grid[((x + a) & 15) << 8 | ((y + b) & 15) << 4 | ((z + c) & 15)];
        };
        const auto mix = [](float a, float b, float t) { return a + (b - a) * t; };
        return mix(mix(mix(g(0, 0, 0), g(1, 0, 0), u), mix(g(0, 1, 0), g(1, 1, 0), u), v),
                   mix(mix(g(0, 0, 1), g(1, 0, 1), u), mix(g(0, 1, 1), g(1, 1, 1), u), v), w);
    }

private:
    static float Smooth(float t) { return t * t * (3 - 2 * t); }
    float m_grid[4096];
    V3 m_offset;
    float m_scale;
};

// The look the user accepted. Index 0 hard, 1 medium, 2 soft ground: a chunk that would already be there on hard ground
// appears first, so the amount alone moves between the three. Sizes are the soft-ground ones.
struct Trait {  // how a material sticks and breaks
    float tile, jag, blend, ridge, fine;
    int facets;
    float recess, fill, over, edge, size, bridge, repeat;
};
constexpr Trait kTraits[] = {
    {.62f, .0060f, .0050f, .50f, .30f, 11, 1.0f, 1.0f, 1.0f, 1.0f, 1.0f, 1.0f, .24f},  // mud
    {.75f, .0066f, .0045f, .60f, .30f, 10, .90f, .90f, .80f, .80f, .90f, .50f, .20f},  // dry
    {.38f, .0048f, .0060f, .30f, .20f, 13, 1.0f, 1.0f, 1.0f, 1.0f, 1.0f, 1.0f, .22f},  // snow
    {.50f, .0036f, .0080f, .20f, .50f, 18, .62f, .50f, .20f, .22f, .62f, .10f, .22f},  // sand
};
constexpr float kRecess[3] = {.10f, .62f, .90f};   // chance of a chunk per cell between the bars
constexpr float kBridge[3] = {0.0f, .02f, .20f};   // chance on top of a bar
constexpr float kEdge[3] = {.35f, 1.5f, 2.8f};     // chunks per link end
constexpr float kInner[3] = {.10f, .55f, .95f};    // chance on the wheel side
constexpr float kWheelBare[3] = {1.02f, .54f, .33f};
constexpr float kWheelEdge[3] = {1.f, 6.f, 12.f};
constexpr float kWheelClean = .94f;                // rolling wears the rim outside this share of the radius clean
constexpr float kRound = .45f;                     // rounds the edges between a chunk's facets, in shares of its radius
constexpr float kFaceRound = .004f;                // and those along a bar's face, in metres
constexpr float kFill = 1.05f, kOver = .013f, kSize = 1.25f;
constexpr float kInnerLoose = .026f, kInnerTooth = .70f, kInnerCrust = .006f;
constexpr float kBeside = .020f;                   // how far deposits reach past the end of a link, before their roughness
constexpr float kWheelFill = 1.0f, kWheelOver = .026f, kWheelSize = 1.45f;

constexpr float kLinkTriangles[kLods] = {2000, 550, 120};       // per link
constexpr float kWheelTriangles[kLods] = {24000, 5000, 1000};   // per chassis
constexpr float kCrumb[kLods] = {3e-5f, 1.5e-4f, 8e-4f};        // loose pieces below this area (m2) are dropped

// Amount at which a chunk with acceptance number `roll` appears, or -1 when it never does.
float BirthOf(float roll, const float chance[3]) {
    const auto between = [&](float lo, float hi) { return hi > lo ? (roll - lo) / (hi - lo) : 0.0f; };
    if (roll > chance[2] || chance[2] <= 0) return -1;
    if (roll <= chance[0]) return .10f * between(0, chance[0]);
    if (roll <= chance[1]) return .10f + .40f * between(chance[0], chance[1]);
    return .56f + .19f * between(chance[1], chance[2]);  // stays away on medium ground, which settles at .55
}

// The larger of two distances with the edge between them rounded off over `reach`.
float RoundMax(float a, float b, float reach) {
    const float h = std::max(reach - std::fabs(a - b), 0.0f) / reach;
    return std::max(a, b) + h * h * reach * .25f;
}

struct Chunk {
    V3 centre, radii;
    float birth;
};

// Highest and lowest surface of a part over an x-z grid.
struct Heights {
    float x0 = 0, z0 = 0, cell = 0;
    int nx = 0, nz = 0;
    std::vector<float> high, low;

    float X(int i) const { return x0 + cell * static_cast<float>(i); }
    float Z(int j) const { return z0 + cell * static_cast<float>(j); }
    int I(float x) const { return std::clamp(static_cast<int>(std::lround((x - x0) / cell)), 0, nx - 1); }
    int J(float z) const { return std::clamp(static_cast<int>(std::lround((z - z0) / cell)), 0, nz - 1); }
    size_t At(int i, int j) const { return static_cast<size_t>(i) * nz + j; }
    size_t At(float x, float z) const { return At(I(x), J(z)); }
    bool Hit(size_t k) const { return high[k] > -5; }
};

Heights Rasterize(const std::vector<V3>& p, const std::vector<uint32_t>& tri, float cell, float pad = .04f) {
    V3 lo = {1e9f, 1e9f, 1e9f}, hi = {-1e9f, -1e9f, -1e9f};
    for (const uint32_t k : tri) {
        lo = {std::min(lo.x, p[k].x), 0, std::min(lo.z, p[k].z)};
        hi = {std::max(hi.x, p[k].x), 0, std::max(hi.z, p[k].z)};
    }
    Heights h;
    h.cell = cell;
    h.x0 = lo.x - pad;
    h.z0 = lo.z - pad;
    h.nx = static_cast<int>((hi.x - lo.x + 2 * pad) / cell) + 1;
    h.nz = static_cast<int>((hi.z - lo.z + 2 * pad) / cell) + 1;
    h.high.assign(static_cast<size_t>(h.nx) * h.nz, kNoSurface);
    h.low.assign(h.high.size(), -kNoSurface);
    for (size_t t = 0; t + 2 < tri.size(); t += 3) {
        const V3 a = p[tri[t]], b = p[tri[t + 1]], c = p[tri[t + 2]];
        const float d = (b.x - a.x) * (c.z - a.z) - (c.x - a.x) * (b.z - a.z);
        if (std::fabs(d) < 1e-9f) continue;
        const int i0 = std::max(static_cast<int>((std::min({a.x, b.x, c.x}) - h.x0) / cell), 0);
        const int i1 = std::min(static_cast<int>((std::max({a.x, b.x, c.x}) - h.x0) / cell) + 1, h.nx - 1);
        const int j0 = std::max(static_cast<int>((std::min({a.z, b.z, c.z}) - h.z0) / cell), 0);
        const int j1 = std::min(static_cast<int>((std::max({a.z, b.z, c.z}) - h.z0) / cell) + 1, h.nz - 1);
        for (int i = i0; i <= i1; ++i) {
            for (int j = j0; j <= j1; ++j) {
                const float x = h.X(i) - a.x, z = h.Z(j) - a.z;
                const float u = (x * (c.z - a.z) - (c.x - a.x) * z) / d, w = ((b.x - a.x) * z - x * (b.z - a.z)) / d;
                if (u < 0 || w < 0 || u + w > 1) continue;
                const float y = a.y + u * (b.y - a.y) + w * (c.y - a.y);
                float& top = h.high[h.At(i, j)];
                float& bottom = h.low[h.At(i, j)];
                top = std::max(top, y);
                bottom = std::min(bottom, y);
            }
        }
    }
    return h;
}

// Local maximum over a (2k+1) square.
std::vector<float> Spread(const Heights& h, const std::vector<float>& v, int k) {
    std::vector<float> a = v, b = v;
    for (int i = 0; i < h.nx; ++i)
        for (int j = 0; j < h.nz; ++j)
            for (int s = std::max(i - k, 0); s <= std::min(i + k, h.nx - 1); ++s)
                a[h.At(i, j)] = std::max(a[h.At(i, j)], v[h.At(s, j)]);
    b = a;
    for (int i = 0; i < h.nx; ++i)
        for (int j = 0; j < h.nz; ++j)
            for (int s = std::max(j - k, 0); s <= std::min(j + k, h.nz - 1); ++s)
                b[h.At(i, j)] = std::max(b[h.At(i, j)], a[h.At(i, s)]);
    return b;
}

struct Point {
    V3 pos, normal;
    float ao, birth;
    float clear[kClear] = {};
};

struct Surface {
    std::vector<Point> points;
    std::vector<int> tri;
};

struct Ground {  // what the chunks sit on
    const Heights& own;             // this part alone: the mesh may not poke into it, and grows out of it
    const std::vector<float>& high;  // with its neighbours
    const std::vector<float>& low;
    float bare;                     // surfaces above this stay clear
    float left, right, radius;      // nothing grows past these
    float front = 9;                // and nothing reaches higher than this
};

float TileHeight(const Tile& tile, float repeat, V3 p, V3 shift) {
    const float q[3] = {(p.x / repeat + shift.x) * 256, (p.y / repeat + shift.y) * 256, (p.z / repeat + shift.z) * 256};
    const auto plane = [&](float a, float b) {
        const float fa = std::floor(a), fb = std::floor(b);
        const int i = static_cast<int>(fa), j = static_cast<int>(fb);
        const float f = a - fa, g = b - fb;
        const auto at = [&](int s, int t) { return tile.height[((j + t) & 255) << 8 | ((i + s) & 255)]; };
        return (at(0, 0) * (1 - f) + at(1, 0) * f) * (1 - g) + (at(0, 1) * (1 - f) + at(1, 1) * f) * g;
    };
    return (plane(q[0], q[1]) + plane(q[1], q[2]) + plane(q[0], q[2])) * .57735f;
}

// Neighbouring chunks appear at very different amounts. The later one comes forward beside the earlier one, so the edge between them is
// a slope and not a cut, and no mud appears later than its chunk.
void SpreadBirth(Surface& s) {
    std::vector<float> sum(s.points.size());
    std::vector<int> count(s.points.size());
    for (int pass = 0; pass < 4; ++pass) {
        for (size_t i = 0; i < sum.size(); ++i) sum[i] = s.points[i].birth, count[i] = 1;
        for (size_t t = 0; t < s.tri.size(); ++t) {
            const int a = s.tri[t], b = s.tri[t % 3 == 2 ? t - 2 : t + 1];
            sum[a] += s.points[b].birth;
            sum[b] += s.points[a].birth;
            ++count[a];
            ++count[b];
        }
        for (size_t i = 0; i < sum.size(); ++i) s.points[i].birth = std::min(s.points[i].birth, sum[i] / static_cast<float>(count[i]));
    }
}

// How far each point is from metal that the mud leaves bare, at each amount of kClearAt.
void MeasureClear(std::vector<Point>& points, const Heights& part, float cell) {
    std::vector<int> bareUntil(part.high.size(), kClear);  // the first amount at which mud lies here
    const int spread = static_cast<int>(std::ceil(cell / part.cell / 2));
    for (const Point& p : points) {
        int level = 0;
        while (level < kClear && p.birth >= kClearAt[level] * .8f) ++level;  // mud that has only just appeared is too thin to count
        const int i = part.I(p.pos.x), j = part.J(p.pos.z);
        for (int a = std::max(i - spread, 0); a <= std::min(i + spread, part.nx - 1); ++a) {
            for (int b = std::max(j - spread, 0); b <= std::min(j + spread, part.nz - 1); ++b) {
                const size_t c = part.At(a, b);
                if (p.pos.y > part.high[c]) bareUntil[c] = std::min(bareUntil[c], level);
            }
        }
    }
    const float edge = (static_cast<float>(spread) + .5f) * part.cell;  // cells next to a point count as covered
    const int reach = static_cast<int>((kClearReach + edge) / part.cell);
    for (Point& p : points) {
        std::fill_n(p.clear, kClear, kClearReach);
        const int i = part.I(p.pos.x), j = part.J(p.pos.z);
        for (int a = std::max(i - reach, 0); a <= std::min(i + reach, part.nx - 1); ++a) {
            for (int b = std::max(j - reach, 0); b <= std::min(j + reach, part.nz - 1); ++b) {
                const size_t c = part.At(a, b);
                if (!part.Hit(c) || !bareUntil[c]) continue;
                const float d = Length({p.pos.x - part.X(a), (p.pos.y - part.high[c]) * .15f, p.pos.z - part.Z(b)});  // a thick edge fades as well
                for (int k = 0; k < bareUntil[c]; ++k) p.clear[k] = std::min(p.clear[k], std::max(d - edge * .5f, 0.f));
            }
        }
    }
}

// Meshes the chunks: a distance field on a grid, roughened with noise and the terrain tile, then surface nets.
Surface MeshChunks(const std::vector<Chunk>& chunks, Random& rng, const Ground& ground, const Trait& trait, const Tile& tile,
                   float cell) {
    Surface out;
    if (chunks.empty()) return out;
    V3 lo = {1e9f, 1e9f, 1e9f}, hi = {-1e9f, -1e9f, -1e9f};
    for (const Chunk& c : chunks) {
        const V3 a = c.centre - c.radii * 1.5f, b = c.centre + c.radii * 1.5f;
        lo = {std::min(lo.x, a.x), std::min(lo.y, a.y), std::min(lo.z, a.z)};
        hi = {std::max(hi.x, b.x), std::max(hi.y, b.y), std::max(hi.z, b.z)};
    }
    lo = lo - V3{2 * cell, 2 * cell, 2 * cell};
    hi = hi + V3{2 * cell, 2 * cell, 2 * cell};
    const int nx = static_cast<int>((hi.x - lo.x) / cell) + 2, ny = static_cast<int>((hi.y - lo.y) / cell) + 2,
              nz = static_cast<int>((hi.z - lo.z) / cell) + 2;
    const size_t total = static_cast<size_t>(nx) * ny * nz;
    if (nx < 4 || ny < 4 || nz < 4 || total > 6000000) return out;
    const auto at = [&](int i, int j, int k) { return (static_cast<size_t>(i) * ny + j) * nz + k; };
    const auto point = [&](int i, int j, int k) {
        return lo + V3{static_cast<float>(i), static_cast<float>(j), static_cast<float>(k)} * cell;
    };
    constexpr float kUnset = 1e9f;
    std::vector<float> field(total, .05f), birth(total, 0.0f), rough(total, kUnset);
    const Noise coarse(rng, 30), ridge(rng, 55), fine(rng, 95);
    const V3 shift = {rng.Unit(), rng.Unit(), rng.Unit()};
    for (const Chunk& c : chunks) {
        V3 facet[24];
        float cut[24];
        for (int f = 0; f < trait.facets; ++f) {
            V3 d = {rng.Normal(), rng.Normal(), rng.Normal()};
            facet[f] = d * (1 / std::max(Length(d), 1e-6f));
            cut[f] = rng.In(.72f, 1.08f);
        }
        const float smallest = std::min({c.radii.x, c.radii.y, c.radii.z});
        const float jag = std::min(trait.jag, smallest * .45f);
        const auto first = [&](float mid, float r, float o) { return std::max(static_cast<int>((mid - 1.6f * r - o) / cell), 0); };
        const auto last = [&](float mid, float r, float o, int n) {
            return std::min(static_cast<int>((mid + 1.6f * r - o) / cell) + 2, n);
        };
        for (int i = first(c.centre.x, c.radii.x, lo.x); i < last(c.centre.x, c.radii.x, lo.x, nx); ++i) {
            for (int j = first(c.centre.y, c.radii.y, lo.y); j < last(c.centre.y, c.radii.y, lo.y, ny); ++j) {
                for (int k = first(c.centre.z, c.radii.z, lo.z); k < last(c.centre.z, c.radii.z, lo.z, nz); ++k) {
                    const V3 p = point(i, j, k), d = p - c.centre;
                    const V3 q = {d.x / c.radii.x, d.y / c.radii.y, d.z / c.radii.z};
                    float w = Length(q) - 1.25f;
                    for (int f = 0; f < trait.facets; ++f) w = RoundMax(w, Dot(q, facet[f]) - cut[f], kRound);
                    const size_t n = at(i, j, k);
                    w *= smallest;
                    if (w - 2 * jag > field[n] + trait.blend) continue;  // too far away to change anything
                    if (rough[n] == kUnset) {
                        rough[n] = coarse.At(p) * .4f + (.5f - std::fabs(ridge.At(p))) * trait.ridge * .5f +
                                   fine.At(p) * trait.fine * .4f - TileHeight(tile, trait.repeat, p, shift) * trait.tile;
                    }
                    w += rough[n] * jag;
                    const float h = Clamp(.5f + .5f * (field[n] - w) / trait.blend, 0, 1);
                    field[n] = field[n] * (1 - h) + w * h - trait.blend * h * (1 - h);
                    birth[n] = birth[n] * (1 - h) + c.birth * h;
                }
            }
        }
    }

    // Cut off last: chunks that melt together swell.
    for (int i = 0; i < nx; ++i) {
        for (int j = 0; j < ny; ++j) {
            for (int k = 0; k < nz; ++k) {
                const size_t n = at(i, j, k);
                if (rough[n] == kUnset) continue;
                const V3 p = point(i, j, k);
                const float past = std::max({ground.left - p.x, p.x - ground.right, std::hypot(p.x, p.z) - ground.radius, p.y - ground.front});
                field[n] = std::max(field[n], past + std::max(rough[n] * trait.jag, -.005f));
            }
        }
    }

    // Occupancy for the ambient occlusion, as a summed volume with a clamped border.
    constexpr int kPad = 5;
    const int sx = nx + 2 * kPad + 1, sy = ny + 2 * kPad + 1, sz = nz + 2 * kPad + 1;
    std::vector<uint32_t> sums(static_cast<size_t>(sx) * sy * sz, 0);
    const auto sum = [&](int i, int j, int k) -> uint32_t& { return sums[(static_cast<size_t>(i) * sy + j) * sz + k]; };
    std::vector<size_t> column(static_cast<size_t>(nx) * nz);
    for (int i = 0; i < nx; ++i) {
        for (int k = 0; k < nz; ++k) {
            const size_t c = ground.own.At(lo.x + cell * static_cast<float>(i), lo.z + cell * static_cast<float>(k));
            column[static_cast<size_t>(i) * nz + k] = c;
            if (ground.high[c] <= ground.bare) continue;
            // a dark gap where the bar meets the deposit, and the face of the bar left clear
            for (int j = 0; j < ny; ++j) {
                float& f = field[at(i, j, k)];
                f = RoundMax(f, lo.y + cell * static_cast<float>(j) - (ground.high[c] - .004f), kFaceRound);
            }
        }
    }
    for (int i = 1; i < sx; ++i) {
        const int gi = std::clamp(i - 1 - kPad, 0, nx - 1);
        for (int j = 1; j < sy; ++j) {
            const int gj = std::clamp(j - 1 - kPad, 0, ny - 1);
            const float y = lo.y + cell * static_cast<float>(gj);
            uint32_t row = 0;
            for (int k = 1; k < sz; ++k) {
                const int gk = std::clamp(k - 1 - kPad, 0, nz - 1);
                const size_t c = column[static_cast<size_t>(gi) * nz + gk];
                row += field[at(gi, gj, gk)] < 0 || (y < ground.high[c] && y > ground.low[c]);
                sum(i, j, k) = row + sum(i - 1, j, k) + sum(i, j - 1, k) - sum(i - 1, j - 1, k);
            }
        }
    }
    const auto solid = [&](V3 p, int r) {
        const int i = std::clamp(static_cast<int>(std::lround((p.x - lo.x) / cell)), 0, nx - 1) + kPad;
        const int j = std::clamp(static_cast<int>(std::lround((p.y - lo.y) / cell)), 0, ny - 1) + kPad;
        const int k = std::clamp(static_cast<int>(std::lround((p.z - lo.z) / cell)), 0, nz - 1) + kPad;
        const int a = i - r, b = i + r + 1, c = j - r, d = j + r + 1, e = k - r, f = k + r + 1;
        const uint32_t n = sum(b, d, f) - sum(a, d, f) - sum(b, c, f) - sum(b, d, e) + sum(a, c, f) + sum(a, d, e) +
                           sum(b, c, e) - sum(a, c, e);
        const float w = static_cast<float>(2 * r + 1);
        return static_cast<float>(n) / (w * w * w);
    };
    const auto gradient = [&](int i, int j, int k) {
        const auto d = [&](int a, int b, int c, int A, int B, int C, int span) {
            return (field[at(A, B, C)] - field[at(a, b, c)]) / static_cast<float>(std::max(span, 1));
        };
        const int i0 = std::max(i - 1, 0), i1 = std::min(i + 1, nx - 1), j0 = std::max(j - 1, 0), j1 = std::min(j + 1, ny - 1),
                  k0 = std::max(k - 1, 0), k1 = std::min(k + 1, nz - 1);
        return V3{d(i0, j, k, i1, j, k, i1 - i0), d(i, j0, k, i, j1, k, j1 - j0), d(i, j, k0, i, j, k1, k1 - k0)};
    };

    std::vector<int> index(total, -1);
    std::vector<char> buried;
    for (int i = 0; i + 1 < nx; ++i) {
        for (int j = 0; j + 1 < ny; ++j) {
            for (int k = 0; k + 1 < nz; ++k) {
                float corner[8];
                int inside = 0;
                for (int c = 0; c < 8; ++c) {
                    corner[c] = field[at(i + (c & 1), j + (c >> 1 & 1), k + (c >> 2))];
                    inside += corner[c] < 0;
                }
                if (inside == 0 || inside == 8) continue;
                V3 mid = {0, 0, 0};
                int crossings = 0;
                for (int c = 0; c < 8; ++c) {
                    for (int axis = 0; axis < 3; ++axis) {
                        const int o = c | 1 << axis;
                        if (o == c || (corner[c] < 0) == (corner[o] < 0)) continue;
                        const float t = corner[c] / (corner[c] - corner[o]);
                        mid = mid + V3{(c & 1) + (axis == 0 ? t : 0), (c >> 1 & 1) + (axis == 1 ? t : 0),
                                       (c >> 2) + (axis == 2 ? t : 0)};
                        ++crossings;
                    }
                }
                Point p;
                p.pos = point(i, j, k) + mid * (cell / static_cast<float>(crossings));
                const V3 n = gradient(i, j, k) + gradient(i + 1, j + 1, k + 1);
                p.normal = n * (1 / std::max(Length(n), 1e-9f));
                p.ao = Clamp(1.12f - .75f * (solid(p.pos + p.normal * .012f, 2) + solid(p.pos + p.normal * .024f, 4)), .12f, 1);
                p.birth = birth[at(i, j, k)];
                for (int c = 1; c < 8; ++c)  // the solid corner decides, empty corners were never written
                    if (corner[c] < corner[0]) corner[0] = corner[c], p.birth = birth[at(i + (c & 1), j + (c >> 1 & 1), k + (c >> 2))];
                index[at(i, j, k)] = static_cast<int>(out.points.size());
                out.points.push_back(p);
                const size_t c = ground.own.At(p.pos.x, p.pos.z);
                buried.push_back(p.pos.y < ground.own.high[c] - .004f && p.pos.y > ground.own.low[c] + .004f);
            }
        }
    }
    const auto quad = [&](int a, int b, int c, int d, bool flip) {
        if (a < 0 || b < 0 || c < 0 || d < 0) return;
        if (flip) std::swap(b, d);
        if (!(buried[a] && buried[b] && buried[c])) out.tri.insert(out.tri.end(), {a, b, c});
        if (!(buried[a] && buried[c] && buried[d])) out.tri.insert(out.tri.end(), {a, c, d});
    };
    for (int i = 1; i + 1 < nx; ++i) {
        for (int j = 1; j + 1 < ny; ++j) {
            for (int k = 1; k + 1 < nz; ++k) {
                const bool s = field[at(i, j, k)] < 0;
                if (s != (field[at(i + 1, j, k)] < 0))
                    quad(index[at(i, j, k)], index[at(i, j - 1, k)], index[at(i, j - 1, k - 1)], index[at(i, j, k - 1)], !s);
                if (s != (field[at(i, j + 1, k)] < 0))
                    quad(index[at(i, j, k)], index[at(i, j, k - 1)], index[at(i - 1, j, k - 1)], index[at(i - 1, j, k)], !s);
                if (s != (field[at(i, j, k + 1)] < 0))
                    quad(index[at(i, j, k)], index[at(i - 1, j, k)], index[at(i - 1, j - 1, k)], index[at(i, j - 1, k)], !s);
            }
        }
    }
    SpreadBirth(out);
    MeasureClear(out.points, ground.own, cell);
    return out;
}

// Quadric edge collapse (Garland and Heckbert 1997). Normals, occlusion and birth are area-weighted averages.
struct Quadric {
    double q[10] = {};
    void Add(V3 n, double d, double w) {
        const double v[4] = {n.x, n.y, n.z, d};
        int k = 0;
        for (int i = 0; i < 4; ++i)
            for (int j = i; j < 4; ++j) q[k++] += w * v[i] * v[j];
    }
    void operator+=(const Quadric& o) {
        for (int i = 0; i < 10; ++i) q[i] += o.q[i];
    }
    double At(V3 p) const {
        const double x = p.x, y = p.y, z = p.z;
        return q[0] * x * x + 2 * q[1] * x * y + 2 * q[2] * x * z + 2 * q[3] * x + q[4] * y * y + 2 * q[5] * y * z +
               2 * q[6] * y + q[7] * z * z + 2 * q[8] * z + q[9];
    }
    bool Best(V3& p) const {
        const double a = q[0], b = q[1], c = q[2], d = q[4], e = q[5], f = q[7];
        const double A = d * f - e * e, B = c * e - b * f, C = b * e - c * d, det = a * A + b * B + c * C, tr = (a + d + f) / 3;
        if (std::fabs(det) < 1e-3 * tr * tr * tr) return false;
        const double x = -q[3], y = -q[6], z = -q[8];
        p = {static_cast<float>((A * x + B * y + C * z) / det),
             static_cast<float>((B * x + (a * f - c * c) * y + (b * c - a * e) * z) / det),
             static_cast<float>((C * x + (b * c - a * e) * y + (a * d - b * b) * z) / det)};
        return true;
    }
};

Surface Simplify(const Surface& in, size_t target, float crumb) {
    struct Edge {
        double cost;
        int a, b, stampA, stampB;
        V3 p;
        bool operator<(const Edge& o) const { return cost > o.cost; }
    };
    std::vector<Point> P = in.points;
    std::vector<int> tri = in.tri;
    const int nv = static_cast<int>(P.size()), nt = static_cast<int>(tri.size() / 3);
    std::vector<double> weight(nv, 1e-12);
    std::vector<Quadric> K(nv);
    std::vector<int> stamp(nv);
    std::vector<char> dead(nt), gone(nv);
    std::vector<std::vector<int>> faces(nv);
    const auto normal = [&](int t) { return Cross(P[tri[t * 3 + 1]].pos - P[tri[t * 3]].pos, P[tri[t * 3 + 2]].pos - P[tri[t * 3]].pos); };

    std::vector<int> root(nv);
    for (int i = 0; i < nv; ++i) root[i] = i;
    const auto find = [&](int a) {
        while (root[a] != a) a = root[a] = root[root[a]];
        return a;
    };
    for (int t = 0; t < nt; ++t) {
        root[find(tri[t * 3])] = find(tri[t * 3 + 1]);
        root[find(tri[t * 3])] = find(tri[t * 3 + 2]);
    }
    std::vector<float> area(nv);
    for (int t = 0; t < nt; ++t) area[find(tri[t * 3])] += Length(normal(t)) / 2;

    size_t live = 0;
    std::vector<std::pair<uint64_t, int>> edges;
    edges.reserve(tri.size());
    for (int t = 0; t < nt; ++t) {
        V3 n = normal(t);
        const float l = Length(n);
        if (area[find(tri[t * 3])] < crumb || l < 1e-12f) {
            dead[t] = 1;
            continue;
        }
        ++live;
        n = n * (1 / l);
        for (int k = 0; k < 3; ++k) {
            const int v = tri[t * 3 + k], u = tri[t * 3 + (k + 1) % 3];
            faces[v].push_back(t);
            K[v].Add(n, -Dot(n, P[v].pos), l / 2);
            weight[v] += l / 2;
            edges.push_back({static_cast<uint64_t>(std::min(u, v)) << 32 | static_cast<uint32_t>(std::max(u, v)), t});
        }
    }
    std::sort(edges.begin(), edges.end());
    std::priority_queue<Edge> heap;
    const auto push = [&](int a, int b) {
        Quadric q = K[a];
        q += K[b];
        const V3 mid = (P[a].pos + P[b].pos) * .5f, along = P[a].pos - P[b].pos;
        const float L = Dot(along, along);
        V3 p;
        if (!q.Best(p) || Dot(p - mid, p - mid) > L * .5f) {
            p = mid;
            double best = q.At(mid);
            for (const V3 o : {P[a].pos, P[b].pos})
                if (q.At(o) < best) best = q.At(o), p = o;
        }
        // Merging points that appear at different amounts, or fade differently, moves the visible edge: count that as distance too.
        const float wa = static_cast<float>(1 / weight[a]), wb = static_cast<float>(1 / weight[b]), late = (P[a].birth * wa - P[b].birth * wb) * .05f;
        double moved = late * late;
        for (int c = 0; c < kClear; ++c) {
            const float d = (P[a].clear[c] * wa - P[b].clear[c] * wb) * .2f;
            moved += d * d;
        }
        heap.push({std::max(q.At(p), 0.0) + L * 1e-6 * (weight[a] + weight[b]) + moved * weight[a] * weight[b] / (weight[a] + weight[b]), a, b, stamp[a], stamp[b], p});
    };
    std::vector<uint64_t> unique;
    for (size_t i = 0; i < edges.size();) {
        size_t j = i;
        while (j < edges.size() && edges[j].first == edges[i].first) ++j;
        const int a = static_cast<int>(edges[i].first >> 32), b = static_cast<int>(edges[i].first & 0xFFFFFFFF);
        unique.push_back(edges[i].first);
        if (j - i == 1) {  // keep open borders in place
            const V3 e = P[b].pos - P[a].pos;
            const V3 n = Cross(e, normal(edges[i].second));
            const float l = Length(n);
            if (l > 1e-14f) {
                const V3 u = n * (1 / l);
                K[a].Add(u, -Dot(u, P[a].pos), Dot(e, e) * 2);
                K[b].Add(u, -Dot(u, P[a].pos), Dot(e, e) * 2);
            }
        }
        i = j;
    }
    const auto scale = [](Point& p, float w) {
        p.normal = p.normal * w;
        p.ao *= w;
        p.birth *= w;
        for (float& c : p.clear) c *= w;
    };
    for (int i = 0; i < nv; ++i) scale(P[i], static_cast<float>(weight[i]));

    std::vector<int> na, nb, common, keep, around;
    const auto tidy = [](std::vector<int>& x) {
        std::sort(x.begin(), x.end());
        x.erase(std::unique(x.begin(), x.end()), x.end());
    };
    // The second pass only runs when the first gets stuck: it also collapses non-manifold edges and allows sharper turns.
    for (int pass = 0; pass < 2 && live > target; ++pass) {
        if (pass == 0) {
            for (const uint64_t e : unique) push(static_cast<int>(e >> 32), static_cast<int>(e & 0xFFFFFFFF));
        } else {
            for (int v = 0; v < nv; ++v) ++stamp[v];
            for (int t = 0; t < nt; ++t)
                for (int k = 0; k < 3 && !dead[t]; ++k)
                    if (tri[t * 3 + k] < tri[t * 3 + (k + 1) % 3]) push(tri[t * 3 + k], tri[t * 3 + (k + 1) % 3]);
        }
        while (live > target && !heap.empty()) {
            const Edge e = heap.top();
            heap.pop();
            const int a = e.a, b = e.b;
            if (gone[a] || gone[b] || stamp[a] != e.stampA || stamp[b] != e.stampB) continue;
            bool bad = false;
            int shared = 0;
            na.clear();
            nb.clear();
            for (const int v : {a, b}) {
                for (const int t : faces[v]) {
                    if (dead[t] || bad) continue;
                    const int* q = &tri[t * 3];
                    const bool ha = q[0] == a || q[1] == a || q[2] == a, hb = q[0] == b || q[1] == b || q[2] == b;
                    for (int k = 0; k < 3; ++k)
                        if (q[k] != v) (v == a ? na : nb).push_back(q[k]);
                    if (ha && hb) {
                        ++shared;
                        continue;
                    }
                    V3 o[3], m[3];
                    for (int k = 0; k < 3; ++k) {
                        o[k] = P[q[k]].pos;
                        m[k] = q[k] == v ? e.p : o[k];
                    }
                    const V3 n0 = Cross(o[1] - o[0], o[2] - o[0]), n1 = Cross(m[1] - m[0], m[2] - m[0]);
                    const float l0 = Length(n0), l1 = Length(n1);
                    bad = l1 < 1e-9f || Dot(n0, n1) < (pass ? -.1f : .15f) * l0 * l1;
                }
            }
            if (bad) continue;
            tidy(na);
            tidy(nb);
            common.clear();
            std::set_intersection(na.begin(), na.end(), nb.begin(), nb.end(), std::back_inserter(common));
            if (!pass && static_cast<int>(common.size()) > shared / 2) continue;
            P[a].pos = e.p;
            P[a].normal = P[a].normal + P[b].normal;
            P[a].ao += P[b].ao;
            P[a].birth += P[b].birth;
            for (int c = 0; c < kClear; ++c) P[a].clear[c] += P[b].clear[c];
            weight[a] += weight[b];
            K[a] += K[b];
            gone[b] = 1;
            ++stamp[a];
            for (const int t : faces[b]) {
                if (dead[t]) continue;
                int* q = &tri[t * 3];
                if (q[0] == a || q[1] == a || q[2] == a) {
                    dead[t] = 1;
                    --live;
                    continue;
                }
                for (int k = 0; k < 3; ++k)
                    if (q[k] == b) q[k] = a;
                faces[a].push_back(t);
            }
            keep.clear();
            around.clear();
            for (const int t : faces[a]) {
                if (dead[t]) continue;
                keep.push_back(t);
                for (int k = 0; k < 3; ++k)
                    if (tri[t * 3 + k] != a) around.push_back(tri[t * 3 + k]);
            }
            faces[a] = keep;
            tidy(around);
            for (const int v : around) push(a, v);
        }
    }
    Surface out;
    std::vector<int> id(nv, -1);
    for (int t = 0; t < nt; ++t) {
        if (dead[t]) continue;
        for (int k = 0; k < 3; ++k) {
            const int v = tri[t * 3 + k];
            if (id[v] < 0) {
                id[v] = static_cast<int>(out.points.size());
                Point p = P[v];
                scale(p, static_cast<float>(1 / weight[v]));
                p.normal = p.normal * (1 / std::max(Length(p.normal), 1e-9f));
                out.points.push_back(p);
            }
            out.tri.push_back(id[v]);
        }
    }
    return out;
}

// The part's own triangles, for asking whether a deposit can be seen past them.
class Occluder {
public:
    Occluder(const std::vector<V3>& p, const std::vector<uint32_t>& tri) {
        for (size_t t = 0; t + 2 < tri.size(); t += 3) {
            m_faces.push_back({p[tri[t]], p[tri[t + 1]] - p[tri[t]], p[tri[t + 2]] - p[tri[t]]});
        }
        if (!m_faces.empty()) Build(0, m_faces.size());
    }
    bool Hit(V3 o, V3 d) const {
        if (m_nodes.empty()) return false;
        const V3 inv = {1 / d.x, 1 / d.y, 1 / d.z};
        int stack[64], depth = 0;
        stack[depth++] = 0;
        while (depth) {
            const Node& n = m_nodes[stack[--depth]];
            const V3 a = {(n.lo.x - o.x) * inv.x, (n.lo.y - o.y) * inv.y, (n.lo.z - o.z) * inv.z};
            const V3 b = {(n.hi.x - o.x) * inv.x, (n.hi.y - o.y) * inv.y, (n.hi.z - o.z) * inv.z};
            const float near = std::max({std::min(a.x, b.x), std::min(a.y, b.y), std::min(a.z, b.z), 0.f});
            const float far = std::min({std::max(a.x, b.x), std::max(a.y, b.y), std::max(a.z, b.z), 1.f});
            if (near > far) continue;
            if (n.left >= 0) {
                stack[depth++] = n.left;
                stack[depth++] = n.right;
                continue;
            }
            for (size_t i = n.first; i < n.first + n.count; ++i) {
                const Face& f = m_faces[i];
                const V3 p = Cross(d, f.ac);
                const float det = Dot(f.ab, p);
                if (std::fabs(det) < 1e-12f) continue;
                const V3 s = o - f.a, q = Cross(s, f.ab);
                const float u = Dot(s, p) / det, v = Dot(d, q) / det, t = Dot(f.ac, q) / det;
                if (u >= 0 && v >= 0 && u + v <= 1 && t > 1e-5f && t < 1) return true;
            }
        }
        return false;
    }

private:
    struct Face {
        V3 a, ab, ac;
    };
    struct Node {
        V3 lo, hi;
        int left, right;
        size_t first, count;
    };
    int Build(size_t first, size_t count) {
        Node n = {{1e9f, 1e9f, 1e9f}, {-1e9f, -1e9f, -1e9f}, -1, -1, first, count};
        for (size_t i = first; i < first + count; ++i) {
            for (const V3 v : {m_faces[i].a, m_faces[i].a + m_faces[i].ab, m_faces[i].a + m_faces[i].ac}) {
                n.lo = {std::min(n.lo.x, v.x), std::min(n.lo.y, v.y), std::min(n.lo.z, v.z)};
                n.hi = {std::max(n.hi.x, v.x), std::max(n.hi.y, v.y), std::max(n.hi.z, v.z)};
            }
        }
        const int me = static_cast<int>(m_nodes.size());
        m_nodes.push_back(n);
        if (count <= 4) return me;
        const V3 size = n.hi - n.lo;
        const int axis = size.x >= size.y && size.x >= size.z ? 0 : size.y >= size.z ? 1 : 2;
        const auto key = [axis](const Face& f) {
            const V3 m = f.a * 3 + f.ab + f.ac;
            return axis == 0 ? m.x : axis == 1 ? m.y : m.z;
        };
        const auto begin = m_faces.begin() + static_cast<ptrdiff_t>(first);
        std::nth_element(begin, begin + static_cast<ptrdiff_t>(count / 2), begin + static_cast<ptrdiff_t>(count),
                         [&](const Face& a, const Face& b) { return key(a) < key(b); });
        const int left = Build(first, count / 2), right = Build(first + count / 2, count - count / 2);
        m_nodes[me].left = left;
        m_nodes[me].right = right;
        return me;
    }
    std::vector<Face> m_faces;
    std::vector<Node> m_nodes;
};

// Drops triangles the part itself hides from every direction.
void DropHidden(Surface& s, const Occluder& part) {
    constexpr int kRays = 64;
    constexpr float kSpot[5][2] = {{.333f, .333f}, {.06f, .06f}, {.88f, .06f}, {.06f, .88f}, {.33f, .33f}};
    std::vector<int> kept;
    for (size_t t = 0; t < s.tri.size(); t += 3) {
        const Point &pa = s.points[s.tri[t]], &pb = s.points[s.tri[t + 1]], &pc = s.points[s.tri[t + 2]];
        const V3 ab = pb.pos - pa.pos, ac = pc.pos - pa.pos;
        V3 n = Cross(ab, ac);
        const float l = Length(n);
        if (l < 1e-12f) continue;
        n = n * ((Dot(n, pa.normal + pb.normal + pc.normal) < 0 ? -1.f : 1.f) / l);
        V3 h = Cross(n, std::fabs(n.x) < .7f ? V3{1, 0, 0} : V3{0, 1, 0});
        h = h * (1 / Length(h));
        const V3 w = Cross(n, h);
        for (int r = 0; r < kRays; ++r) {
            const float up = 1 - (static_cast<float>(r) + .5f) / kRays, flat = std::sqrt(1 - up * up);
            const float a = static_cast<float>(r) * 2.399963f;
            const V3 d = n * up + h * (flat * std::cos(a)) + w * (flat * std::sin(a));
            const V3 o = pa.pos + ab * kSpot[r % 5][0] + ac * kSpot[r % 5][1] + n * 3e-4f;
            if (part.Hit(o, d)) continue;
            kept.insert(kept.end(), {s.tri[t], s.tri[t + 1], s.tri[t + 2]});
            break;
        }
    }
    std::vector<int> id(s.points.size(), -1);
    std::vector<Point> points;
    for (int& v : kept) {
        if (id[v] < 0) {
            id[v] = static_cast<int>(points.size());
            points.push_back(s.points[v]);
        }
        v = id[v];
    }
    s.points = std::move(points);
    s.tri = std::move(kept);
}

// Greedy order for vertex reuse (after Forsyth).
void OrderForCache(std::vector<int>& tri, int vertexCount) {
    const int nt = static_cast<int>(tri.size() / 3);
    std::vector<std::vector<int>> of(vertexCount);
    for (size_t i = 0; i < tri.size(); ++i) of[tri[i]].push_back(static_cast<int>(i / 3));
    std::vector<int> live(vertexCount), place(vertexCount, -1), cache, next, out;
    for (int i = 0; i < vertexCount; ++i) live[i] = static_cast<int>(of[i].size());
    std::vector<char> done(nt);
    const auto score = [&](int v) {
        if (!live[v]) return -1.0f;
        float s = 0;
        if (place[v] >= 0) s = place[v] < 3 ? .75f : std::pow(1 - static_cast<float>(place[v] - 3) / 29.f, 1.5f);
        return s + 2 / std::sqrt(static_cast<float>(live[v]));
    };
    int scan = 0;
    for (int c = 0; c < nt; ++c) {
        int best = -1;
        float bestScore = -10;
        for (const int v : cache) {
            for (const int t : of[v]) {
                if (done[t]) continue;
                const float s = score(tri[t * 3]) + score(tri[t * 3 + 1]) + score(tri[t * 3 + 2]);
                if (s > bestScore) bestScore = s, best = t;
            }
        }
        if (best < 0) {
            while (done[scan]) ++scan;
            best = scan;
        }
        done[best] = 1;
        next.clear();
        for (int k = 0; k < 3; ++k) {
            const int v = tri[best * 3 + k];
            --live[v];
            next.push_back(v);
            out.push_back(v);
        }
        for (const int v : cache) {
            place[v] = -1;
            if (v != next[0] && v != next[1] && v != next[2] && next.size() < 32) next.push_back(v);
        }
        std::swap(cache, next);
        for (int k = 0; k < static_cast<int>(cache.size()); ++k) place[cache[k]] = k;
    }
    tri = std::move(out);
}

// Point under the part's surface that a vertex grows out of.
V3 AnchorOf(V3 p, const Heights& h, float x0, float x1, float radius) {
    V3 q = {Clamp(p.x, x0, x1), p.y, p.z};
    if (radius > 0) {
        const float r = std::hypot(p.x, p.z);
        q = r > radius ? V3{p.x * radius / r, p.y, p.z * radius / r} : p;
    }
    const int ci = h.I(q.x), cj = h.J(q.z);
    int bi = -1, bj = -1, best = 1 << 30;
    for (int reach = 0; reach <= 14 && bi < 0; ++reach) {
        for (int i = std::max(ci - reach, 0); i <= std::min(ci + reach, h.nx - 1); ++i) {
            for (int j = std::max(cj - reach, 0); j <= std::min(cj + reach, h.nz - 1); ++j) {
                const int d = (i - ci) * (i - ci) + (j - cj) * (j - cj);
                if (d < best && h.Hit(h.At(i, j))) best = d, bi = i, bj = j;
            }
        }
    }
    if (bi < 0) return p;
    if (best > 0) q.x = h.X(bi), q.z = h.Z(bj);
    const float top = h.high[h.At(bi, bj)] - .003f, bottom = h.low[h.At(bi, bj)] + .003f;
    q.y = top > bottom ? Clamp(p.y, bottom, top) : (top + bottom) / 2;
    return q;
}

// Metres from the part's surface out to p, negative inside it.
float HeightOver(V3 p, V3 anchor, const Heights& h) {
    const float u = Clamp((p.x - h.x0) / h.cell, 0, static_cast<float>(h.nx) - 1.001f), w = Clamp((p.z - h.z0) / h.cell, 0, static_cast<float>(h.nz) - 1.001f);
    const int i = static_cast<int>(u), j = static_cast<int>(w);
    const float f = u - static_cast<float>(i), g = w - static_cast<float>(j);
    float high = 0, low = 0;
    for (int k = 0; k < 4; ++k) {
        const size_t c = h.At(i + (k & 1), j + (k >> 1));
        if (!h.Hit(c)) return Length(anchor - p) - .003f;  // past the part's edge
        const float share = (k & 1 ? f : 1 - f) * (k >> 1 ? g : 1 - g);
        high += h.high[c] * share;
        low += h.low[c] * share;
    }
    return std::max(p.y - high, low - p.y);
}

// Collects finished surfaces and writes them out with triangles sorted by when they appear.
struct Part {
    Surface surface;
    std::vector<V3> anchors;
    std::vector<float> heights;
    uint8_t bone = 0;
    float left = -9, right = 9, top = 9;  // beyond these is the room of a side skirt or a fender
};

bool Append(Mesh& mesh, Range& range, const std::vector<Part>& parts, uint8_t seed) {
    range.first = static_cast<uint32_t>(mesh.indices.size());
    std::vector<std::vector<int>> buckets(parts.size() * kBuckets);
    std::vector<size_t> base;
    size_t count = mesh.vertices.size();
    for (size_t n = 0; n < parts.size(); ++n) {
        const Surface& s = parts[n].surface;
        base.push_back(count);
        count += s.points.size();
        for (size_t t = 0; t < s.tri.size(); t += 3) {
            const float b = std::min({s.points[s.tri[t]].birth, s.points[s.tri[t + 1]].birth, s.points[s.tri[t + 2]].birth});
            int k = kBuckets - 1;
            while (k > 0 && b < kBucketStart[k] + 1.0f / 127) --k;  // birth is stored in steps of 1/127
            auto& bucket = buckets[n * kBuckets + k];
            bucket.insert(bucket.end(), {s.tri[t], s.tri[t + 1], s.tri[t + 2]});
        }
    }
    if (count > 65535) return false;
    for (int k = 0; k < kBuckets; ++k) {
        for (size_t n = 0; n < parts.size(); ++n) {
            auto& bucket = buckets[n * kBuckets + k];
            OrderForCache(bucket, static_cast<int>(parts[n].surface.points.size()));
            for (const int v : bucket) mesh.indices.push_back(static_cast<uint16_t>(base[n] + v));
        }
        range.upTo[k] = static_cast<uint32_t>(mesh.indices.size()) - range.first;
    }
    for (const Part& part : parts) {
        for (size_t i = 0; i < part.surface.points.size(); ++i) {
            const Point& p = part.surface.points[i];
            Vertex v = {};
            std::memcpy(v.pos, &p.pos, sizeof(v.pos));
            const float n[3] = {p.normal.x, p.normal.y, p.normal.z};
            const V3 d = part.anchors[i] - p.pos;
            const float a[3] = {d.x, d.y, d.z};
            for (int k = 0; k < 3; ++k) {
                v.normal[k] = static_cast<uint8_t>(Clamp((n[k] + 1) * 127.5f + .5f, 0, 255));
                v.anchor[k] = static_cast<int8_t>(std::lround(Clamp(a[k] * 1000, -127, 127)));
            }
            v.ao = static_cast<uint8_t>(Clamp(p.ao * 255 + .5f, 0, 255));
            v.birth = static_cast<int8_t>(std::lround(Clamp(p.birth, 0, .75f) * 127));
            v.seed = seed;
            v.bone = part.bone;
            for (int k = 0; k < kClear; ++k) v.clear[k] = static_cast<uint8_t>(Clamp(p.clear[k] / kClearReach * 255 + .5f, 0, 255));
            v.height = static_cast<uint8_t>(Clamp(part.heights[i] * 2000 + 64.5f, 0, 255));
            v.beside = static_cast<uint8_t>(Clamp(std::ceil(std::max(part.left - p.pos.x, p.pos.x - part.right) * 1000) + 10, 0, 255));
            v.above = static_cast<uint8_t>(Clamp(std::ceil((p.pos.y - part.top) * 1000) + 10, 0, 255));
            mesh.vertices.push_back(v);
        }
    }
    return true;
}

bool ReadPositions(const uint8_t* vertices, size_t count, size_t stride, const uint16_t* indices, size_t indexCount,
                   std::vector<V3>& pos, std::vector<uint32_t>& tri) {
    if (!vertices || !indices || count < 3 || indexCount < 3 || count > 200000 || indexCount > 1200000) return false;
    pos.resize(count);
    for (size_t i = 0; i < count; ++i) {
        std::memcpy(&pos[i], vertices + i * stride, 12);
        if (!std::isfinite(pos[i].x) || !std::isfinite(pos[i].y) || !std::isfinite(pos[i].z) || Length(pos[i]) > 30) return false;
    }
    tri.reserve(indexCount);
    for (size_t i = 0; i + 2 < indexCount; i += 3) {
        if (indices[i] >= count || indices[i + 1] >= count || indices[i + 2] >= count) return false;
        tri.insert(tri.end(), {indices[i], indices[i + 1], indices[i + 2]});
    }
    return true;
}

// Chunks between the bars and at the ends of a link, on the ground side.
std::vector<Chunk> OuterChunks(Random& rng, const Heights& h, const std::vector<float>& high, const std::vector<float>& low,
                               float pitch, float x0, float x1, float middle, float top, const Trait& t) {
    const float size = kSize * t.size, fill = kFill * t.fill, over = kOver * t.over, step = .040f * std::sqrt(size);
    const Noise patch(rng, 7);
    const float row = rng.Unit();
    std::vector<Chunk> out;
    for (float x = x0 + .012f; x < x1; x += step * 1.25f) {
        for (float z = middle - pitch / 2; z < middle + pitch / 2; z += step * .85f) {
            const float a = x + rng.In(-.5f, .5f) * step, b = z + rng.In(-.5f, .5f) * step, roll = rng.Unit();
            const float ground = high[h.At(a, b)];
            if (ground < -5) continue;
            const float room = top - ground;
            const bool bar = room < .012f;
            float weight = Clamp(1 + 1.1f * patch.At({a, 0, row}), .15f, 1.7f);
            weight *= bar ? t.bridge : t.recess * (std::fabs(a) > .55f * x1 ? 1.15f : .92f);
            float chance[3];
            for (int k = 0; k < 3; ++k) chance[k] = (bar ? kBridge : kRecess)[k] * weight;
            const float birth = BirthOf(roll, chance);
            if (birth < 0) continue;
            float y = bar ? top + rng.In(.004f, .012f + over) : ground + (room * fill + over) * rng.In(.45f, 1.15f);
            y = std::min(y, top + over + .006f);
            const float thick = std::max(y - ground, .008f);
            const float wide = step * Clamp(std::exp(-.1f + .5f * rng.Normal()), .4f, 2.6f);
            out.push_back({{a, ground + thick * .35f, b}, {wide, thick * .72f, step * rng.In(.5f, 1.05f)}, birth});
        }
    }
    const float chance[3] = {kEdge[0] / kEdge[2], kEdge[1] / kEdge[2], 1};
    for (const int side : {-1, 1}) {
        for (int n = rng.Poisson(kEdge[2] * t.edge); n > 0; --n) {
            const float z = middle + rng.In(-.5f, .5f) * pitch, roll = rng.Unit();
            const int j = h.J(z);
            int i = side < 0 ? 0 : h.nx - 1;
            while (i >= 0 && i < h.nx && high[h.At(i, j)] <= -5) i -= side;
            if (i < 0 || i >= h.nx) continue;
            const float r = .021f * size * Clamp(std::exp(-.05f + .4f * rng.Normal()), .45f, 1.9f);
            const float hi = high[h.At(i, j)], lo = low[h.At(i, j)];
            const float y = rng.In(lo - .2f * r, std::max(std::min(hi, top - .6f * r), lo));
            const float wide = std::min(r * rng.In(.8f, 1.3f), kBeside);
            const float x = h.X(i) + static_cast<float>(side) * (kBeside * rng.In(.3f, 1.2f) - wide);
            out.push_back({{x, y, z}, {wide, r * rng.In(.7f, 1.2f), r * rng.In(.8f, 1.5f)}, BirthOf(roll, chance)});
        }
    }
    return out;
}

// Chunks on the wheel side, in a frame flipped in y. Under the wheels only a thin crust survives.
std::vector<Chunk> InnerChunks(Random& rng, const Heights& h, const std::vector<float>& high, float pitch, float x0, float x1,
                               float middle, float base, const Bands& bands, const Trait& t) {
    const float step = .034f * std::sqrt(t.size);
    const std::vector<float> near = Spread(h, high, 7);  // the tallest point within 28 mm marks the foot of a guide tooth
    const Noise patch(rng, 8);
    const float row = rng.Unit();
    std::vector<Chunk> out;
    for (float x = x0 + .008f; x < x1; x += step * 1.1f) {
        for (float z = middle - pitch / 2; z < middle + pitch / 2; z += step * .9f) {
            const float a = x + rng.In(-.45f, .45f) * step, b = z + rng.In(-.45f, .45f) * step, roll = rng.Unit();
            const size_t c = h.At(a, b);
            const float ground = high[c];
            if (ground < -5 || ground > base + .03f) continue;  // a hole, or the tooth itself
            const float weight = t.recess * Clamp(1 + patch.At({a, 0, row}), .2f, 1.6f);
            const float chance[3] = {kInner[0] * weight, kInner[1] * weight, kInner[2] * weight};
            const float birth = BirthOf(roll, chance);
            if (birth < 0) continue;
            const bool rolled = std::any_of(bands.begin(), bands.end(),
                                            [&](const auto& r) { return a > r.first - .004f && a < r.second + .004f; });
            if (rolled) {  // fill hollows up to the rolling surface
                const float thick = std::max(base - ground, 0.f) * .8f + kInnerCrust * t.fill;
                if (thick < .002f) continue;
                out.push_back({{a, ground + thick * .2f, b},
                               {step * rng.In(.8f, 1.5f), std::max(thick * .8f, .0045f), step * rng.In(.8f, 1.4f)}, birth});
                continue;
            }
            const float tooth = std::max(std::min(near[c], base + .09f) - ground, 0.f);
            const float loose = kInnerLoose * rng.In(.4f, 1.5f) * (t.fill < .6f ? .5f : 1.f);  // sand does not hold
            const float wedge = tooth > .012f ? tooth * kInnerTooth * t.fill * rng.In(.5f, 1.1f) : 0;
            const float thick = std::max({loose, wedge, .005f});
            out.push_back({{a, ground + thick * .3f, b}, {step * rng.In(.6f, 1.4f), thick * .75f, step * rng.In(.6f, 1.2f)}, birth});
        }
    }
    return out;
}

float Percentile(std::vector<float> v, float share) {
    const size_t k = std::min(static_cast<size_t>(static_cast<float>(v.size()) * share), v.size() - 1);
    std::nth_element(v.begin(), v.begin() + static_cast<ptrdiff_t>(k), v.end());
    return v[k];
}

// Adds the links before and after, one pitch away.
std::vector<float> WithNeighbours(const Heights& h, const std::vector<float>& own, int shift, bool highest) {
    std::vector<float> out = own;
    for (int i = 0; i < h.nx; ++i) {
        for (int j = 0; j < h.nz; ++j) {
            for (const int s : {j - shift, j + shift}) {
                if (s < 0 || s >= h.nz) continue;
                float& v = out[h.At(i, j)];
                v = highest ? std::max(v, own[h.At(i, s)]) : std::min(v, own[h.At(i, s)]);
            }
        }
    }
    return out;
}


}  // namespace

Mesh BuildLink(const uint8_t* vertices, size_t vertexCount, const uint16_t* indices, size_t indexCount, float pitch,
               const Bands& bands, Material material, const Tile& tile, Quality quality, uint32_t seed) {
    Mesh mesh;
    std::vector<V3> pos;
    std::vector<uint32_t> tri;
    if (!(pitch > .03f && pitch < .6f) || tile.height.size() != 65536 ||
        !ReadPositions(vertices, vertexCount, 32, indices, indexCount, pos, tri))
        return mesh;
    const Trait& trait = kTraits[static_cast<uint32_t>(material)];
    const Heights h = Rasterize(pos, tri, .004f);
    if (h.high.size() > 400000) return mesh;  // not a track link
    std::vector<float> tops, faces;
    float x0 = 1e9f, x1 = -1e9f, zSum = 0;
    int rows = 0;
    for (int j = 0; j < h.nz; ++j) {
        bool any = false;
        for (int i = 0; i < h.nx; ++i) {
            const size_t k = h.At(i, j);
            if (!h.Hit(k)) continue;
            any = true;
            x0 = std::min(x0, h.X(i));
            x1 = std::max(x1, h.X(i));
            tops.push_back(h.high[k]);
            faces.push_back(-h.low[k]);
        }
        if (any) zSum += h.Z(j), ++rows;
    }
    if (tops.size() < 50 || rows == 0) return mesh;
    const float middle = zSum / static_cast<float>(rows), highest = *std::max_element(tops.begin(), tops.end()), top = Percentile(tops, .97f), base = Percentile(faces, .5f);
    const int shift = static_cast<int>(std::lround(pitch / h.cell));
    const std::vector<float> high = WithNeighbours(h, h.high, shift, true), low = WithNeighbours(h, h.low, shift, false);
    Heights under = h;  // the wheel side seen from the wheels
    for (size_t k = 0; k < h.high.size(); ++k) {
        under.high[k] = h.Hit(k) ? -h.low[k] : kNoSurface;
        under.low[k] = h.Hit(k) ? -h.high[k] : -kNoSurface;
    }
    const std::vector<float> underHigh = WithNeighbours(under, under.high, shift, true);

    const Occluder link(pos, tri);
    std::vector<Part> parts[kLods][kVariants];
    for (int v = 0; v < kVariants; ++v) {
        Random rng(static_cast<uint64_t>(seed) * 1000 + static_cast<uint64_t>(v));
        const float outerCell = quality.own ? .0065f : .008f, innerCell = quality.own ? .0065f : .009f;
        Surface outer = MeshChunks(OuterChunks(rng, h, high, low, pitch, x0, x1, middle, top, trait), rng,
                                   {h, high, low, kBridge[2] * trait.bridge < .2f ? top - .010f : 9.f, x0 - kBeside, x1 + kBeside, 9}, trait, tile, outerCell);
        Surface inner = MeshChunks(InnerChunks(rng, under, underHigh, pitch, x0, x1, middle, base, bands, trait), rng,
                                   {under, under.high, under.low, base + .03f, x0 - kBeside, x1 + kBeside, 9}, trait, tile, innerCell);
        const size_t outerPoints = outer.points.size();
        for (Point& p : inner.points) {
            p.pos.y = -p.pos.y;
            p.normal.y = -p.normal.y;
        }
        for (size_t t = 0; t < inner.tri.size(); t += 3) std::swap(inner.tri[t], inner.tri[t + 2]);
        for (const int k : inner.tri) outer.tri.push_back(k + static_cast<int>(outerPoints));
        outer.points.insert(outer.points.end(), inner.points.begin(), inner.points.end());
        Surface level = std::move(outer);
        for (int l = 0; l < kLods; ++l) {
            level = Simplify(level, static_cast<size_t>(kLinkTriangles[l] * (quality.own ? 1.f : .5f)), kCrumb[l]);
            Part part;
            part.surface = level;
            part.left = x0;
            part.right = x1;
            part.top = highest;
            DropHidden(part.surface, link);
            for (const Point& p : part.surface.points) {
                part.anchors.push_back(AnchorOf(p.pos, h, x0 + .006f, x1 - .006f, 0));
                part.heights.push_back(HeightOver(p.pos, part.anchors.back(), h));
            }
            parts[l][v].push_back(std::move(part));
        }
    }
    for (int l = 0; l < kLods; ++l)
        for (int v = 0; v < kVariants; ++v)
            if (!Append(mesh, mesh.ranges[l][v], parts[l][v], static_cast<uint8_t>(v * 37))) return Mesh{};
    return mesh;
}

Chassis ReadChassis(const uint8_t* vertices, size_t vertexCount, const uint16_t* indices, size_t indexCount) {
    Chassis out;
    std::vector<V3> pos;
    std::vector<uint32_t> tri;
    if (!ReadPositions(vertices, vertexCount, 40, indices, indexCount, pos, tri)) return out;
    std::vector<uint8_t> bone(vertexCount);
    for (size_t i = 0; i < vertexCount; ++i) {
        const uint8_t* v = vertices + i * 40;
        const int w[3] = {v[30], v[29], 255 - v[30] - v[29]};
        const int k = w[0] >= w[1] && w[0] >= w[2] ? 0 : w[1] >= w[2] ? 1 : 2;
        bone[i] = v[26 - k];
    }
    std::vector<std::vector<uint32_t>> own(256);
    float winding = 0;
    for (size_t t = 0; t < tri.size(); t += 3) {
        const uint8_t b = bone[tri[t]];
        if (bone[tri[t + 1]] != b || bone[tri[t + 2]] != b) continue;
        own[b].insert(own[b].end(), {tri[t], tri[t + 1], tri[t + 2]});
        const V3 n = Cross(pos[tri[t + 1]] - pos[tri[t]], pos[tri[t + 2]] - pos[tri[t]]);
        const uint8_t* packed = vertices + tri[t] * 40 + 12;
        winding += Dot(n, {packed[0] / 127.f - 1, packed[1] / 127.f - 1, packed[2] / 127.f - 1});
    }
    out.flipped = winding < 0;
    for (int b = 0; b < 256; ++b) {
        if (own[b].size() < 60) continue;
        V3 lo = {1e9f, 1e9f, 1e9f}, hi = {-1e9f, -1e9f, -1e9f};
        for (const uint32_t k : own[b]) {
            lo = {std::min(lo.x, pos[k].x), std::min(lo.y, pos[k].y), std::min(lo.z, pos[k].z)};
            hi = {std::max(hi.x, pos[k].x), std::max(hi.y, pos[k].y), std::max(hi.z, pos[k].z)};
        }
        const float dy = hi.y - lo.y, dz = hi.z - lo.z, r = std::max(dy, dz) / 2;
        if (r < .09f || r > 1.2f || std::fabs(dy - dz) > .2f * r) continue;
        Wheel w;
        w.bone = static_cast<uint8_t>(b);
        w.x = (lo.x + hi.x) / 2;
        w.y = (lo.y + hi.y) / 2;
        w.z = (lo.z + hi.z) / 2;
        w.radius = r;
        uint32_t sectors = 0;  // round means the rim is filled all the way
        for (const uint32_t k : own[b]) {
            const float y = pos[k].y - w.y, z = pos[k].z - w.z;
            if (std::hypot(y, z) > .88f * r) sectors |= 1u << std::clamp(static_cast<int>((std::atan2(z, y) + kPi) / (kPi / 4)), 0, 7);
        }
        if (sectors != 255) continue;
        w.triangles = own[b];
        out.wheels.push_back(std::move(w));
    }
    if (!out.wheels.empty()) {
        out.pos.resize(vertexCount * 3);
        std::memcpy(out.pos.data(), pos.data(), out.pos.size() * sizeof(float));
    }
    return out;
}

Bands WheelBands(const Chassis& chassis) {
    Bands out;
    for (const bool right : {false, true}) {
        std::vector<std::vector<float>> rims;
        float lo = 1e9f, hi = -1e9f;
        for (const Wheel& w : chassis.wheels) {
            if (w.radius <= .28f || (w.x > 0) != right) continue;
            std::vector<float> xs;
            for (const uint32_t k : w.triangles) {
                const float* p = &chassis.pos[k * 3];
                if (std::hypot(p[1] - w.y, p[2] - w.z) > .94f * w.radius) xs.push_back(p[0]);
            }
            if (xs.empty()) continue;
            std::sort(xs.begin(), xs.end());
            lo = std::min(lo, xs.front());
            hi = std::max(hi, xs.back());
            rims.push_back(std::move(xs));
        }
        const float middle = (lo + hi) / 2;
        for (const auto& xs : rims) {
            // twin wheels leave a gap for the guide teeth near the middle
            size_t gap = 0;
            float nearest = .5f;
            for (size_t i = 1; i < xs.size(); ++i) {
                const float off = std::fabs((xs[i] + xs[i - 1]) / 2 - middle);
                if (xs[i] - xs[i - 1] > .03f && off < nearest) nearest = off, gap = i;
            }
            const auto add = [&](float a, float b) {
                if (b - a < .005f) return;
                out.push_back({a - middle, b - middle});
                out.push_back({middle - b, middle - a});  // the same link serves both sides
            };
            if (gap) add(xs.front(), xs[gap - 1]), add(xs[gap], xs.back());
            else add(xs.front(), xs.back());
        }
    }
    std::sort(out.begin(), out.end());
    Bands merged;
    for (const auto& r : out) {
        if (!merged.empty() && r.first <= merged.back().second) merged.back().second = std::max(merged.back().second, r.second);
        else merged.push_back(r);
    }
    return merged;
}

namespace {

std::vector<Chunk> WheelChunks(Random& rng, const Heights& h, float radius, float cell, int face, const Trait& t) {
    const float size = kWheelSize * t.size, step = .046f * std::sqrt(size), bias = .55f * (1 - t.recess) + (face < 0 ? .06f : 0);
    const std::vector<float> rim = Spread(h, h.high, 9);
    const Noise broad(rng, 1 / (.42f * radius)), small(rng, 1 / (.16f * radius));
    std::vector<Chunk> out;
    for (float ring = step * .6f; ring < radius * kWheelClean; ring += step * .8f) {
        const int around = std::max(static_cast<int>(2 * kPi * ring / (step * 1.05f)), 1);
        const float phase = rng.Unit();
        for (int n = 0; n < around; ++n) {
            const float r = ring + rng.In(-.4f, .4f) * step;
            const float a = (static_cast<float>(n) + phase) * 2 * kPi / static_cast<float>(around) + rng.In(-.35f, .35f) * step / ring;
            const float y = r * std::cos(a), z = r * std::sin(a), roll = rng.Unit();
            const size_t c = h.At(y, z);
            const float ground = h.high[c];
            if (!h.Hit(c) || ground < -4) continue;
            const float room = std::min(rim[c] - ground, .09f), u = r / radius;
            const auto bump = [&](float mid, float width) { return std::exp(-(u - mid) * (u - mid) / (width * width)); };
            // packed against the rim lip and around the hub, in uneven patches
            const float pack = std::max(bump(.82f, .13f) * 1.08f, .5f * bump(.34f, .12f)) * (.45f + .55f * Clamp(room / .03f, 0, 1)) +
                               .55f * (broad.At({y, z, 0}) * .8f + small.At({y, z, 0}) * .4f);
            float chance[3];
            for (int k = 0; k < 3; ++k) chance[k] = Clamp((pack - kWheelBare[k] - bias) / .16f, 0, 1);
            const float birth = BirthOf(roll, chance);
            if (birth < 0) continue;
            float thick = std::max(room * kWheelFill * t.fill * rng.In(.35f, 1.1f), .006f) +
                          kWheelOver * t.over * rng.In(.3f, 1.f) * (.5f + .5f * chance[2]) * Clamp((1 - u) / .15f, .35f, 1);
            thick = std::min(thick, .055f);
            // Thinner than the grid it would come out as a torn shell. The rest of a thin chunk goes into the wheel.
            thick = std::max(thick, 1.2f * cell);
            const float deep = std::max(thick * .75f, 1.6f * cell);
            out.push_back({{y, ground + thick * 1.05f - deep, z}, {step * rng.In(.6f, 1.4f), deep, step * rng.In(.6f, 1.4f)}, birth});
        }
    }
    const float chance[3] = {kWheelEdge[0] / kWheelEdge[2], kWheelEdge[1] / kWheelEdge[2], 1};
    for (int n = rng.Poisson(kWheelEdge[2] * t.edge * radius / .4f); n > 0; --n) {
        const float a = rng.In(0, 2 * kPi), r = .020f * size * rng.In(.6f, 1.4f), roll = rng.Unit();
        const size_t c = h.At((radius - .02f) * std::cos(a), (radius - .02f) * std::sin(a));
        if (!h.Hit(c)) continue;
        const float d = radius * kWheelClean - r * rng.In(.1f, 1.2f);
        out.push_back({{d * std::cos(a), h.high[c] - r * rng.In(-.1f, .4f), d * std::sin(a)},
                       {r * rng.In(.7f, 1.3f), r * rng.In(.7f, 1.3f), r * rng.In(.7f, 1.3f)}, BirthOf(roll, chance)});
    }
    return out;
}

}  // namespace

Mesh BuildWheels(const Chassis& chassis, Material material, const Tile& tile, Quality quality, uint32_t seed) {
    Mesh mesh;
    if (chassis.wheels.empty() || tile.height.size() != 65536) return mesh;
    const Trait& trait = kTraits[static_cast<uint32_t>(material)];
    struct Side {
        Surface surface;
        Heights heights;
        const Wheel* wheel;
        float sign, area, outer;
        Occluder solid;
    };
    // Wheels are large, so their grid is too coarse for the finest noise, which would come out as spikes.
    Trait coarse = trait;
    coarse.jag *= .6f;
    coarse.ridge *= .6f;
    coarse.fine = 0;
    std::vector<Side> sides;
    float total = 0;
    for (const int face : {1, -1}) {
        for (size_t i = 0; i < chassis.wheels.size(); ++i) {
            const Wheel& w = chassis.wheels[i];
            const float sign = static_cast<float>(face) * (w.x > 0 ? 1.f : -1.f);
            // wheel space: x and z across the disc, y out of the face
            std::vector<V3> p(chassis.pos.size() / 3, V3{0, 0, 0});
            float outer = 0;  // the wheel's face away from the hull
            for (const uint32_t k : w.triangles) {
                p[k] = {chassis.pos[k * 3 + 1] - w.y, sign * chassis.pos[k * 3], chassis.pos[k * 3 + 2] - w.z};
                if (std::fabs(chassis.pos[k * 3]) > std::fabs(outer)) outer = chassis.pos[k * 3];
            }
            Random rng(static_cast<uint64_t>(seed) * 1000 + i + (face < 0 ? 500 : 0));
            Side s = {{}, Rasterize(p, w.triangles, .006f), &w, sign, 0, outer, Occluder(p, w.triangles)};
            if (s.heights.high.size() > 400000) continue;
            const float cell = (quality.own ? .0085f : .013f) * (face > 0 ? 1.f : 1.2f);
            s.surface = MeshChunks(WheelChunks(rng, s.heights, w.radius, cell, face, trait), rng,
                                   {s.heights, s.heights.high, s.heights.low, 9.f, -9, 9, w.radius * kWheelClean, face > 0 ? std::fabs(outer) + kBeside : 9}, coarse, tile, cell);
            for (size_t t = 0; t < s.surface.tri.size(); t += 3) {
                const auto at = [&](size_t k) { return s.surface.points[s.surface.tri[t + k]].pos; };
                s.area += Length(Cross(at(1) - at(0), at(2) - at(0)));
            }
            total += s.area;
            if (!s.surface.tri.empty()) sides.push_back(std::move(s));
        }
    }
    for (int l = 0; l < kLods; ++l) {
        std::vector<Part> parts;
        for (Side& s : sides) {
            const float goal = kWheelTriangles[l] * (quality.own ? 1.f : .5f) * s.area / total;
            s.surface = Simplify(s.surface, static_cast<size_t>(std::max(goal, 12.f)), kCrumb[l]);
            Part part;
            part.bone = s.wheel->bone;
            (s.wheel->x > 0 ? part.right : part.left) = s.outer;
            part.surface = s.surface;
            DropHidden(part.surface, s.solid);
            for (Point& p : part.surface.points) {
                const V3 a = AnchorOf(p.pos, s.heights, 0, 0, s.wheel->radius - .01f);
                const auto back = [&](V3 q) { return V3{s.sign * q.y, q.x + s.wheel->y, q.z + s.wheel->z}; };
                part.heights.push_back(HeightOver(p.pos, a, s.heights));
                part.anchors.push_back(back(a));
                p.pos = back(p.pos);
                p.normal = {s.sign * p.normal.y, p.normal.x, p.normal.z};
            }
            // swapping two axes mirrors the mesh, so winding depends on the side as well as on the game's own order
            if ((s.sign > 0) != chassis.flipped)
                for (size_t t = 0; t < part.surface.tri.size(); t += 3) std::swap(part.surface.tri[t], part.surface.tri[t + 2]);
            parts.push_back(std::move(part));
        }
        if (!Append(mesh, mesh.ranges[l][0], parts, static_cast<uint8_t>(seed * 53))) return Mesh{};
    }
    return mesh;
}

}  // namespace track_mud
