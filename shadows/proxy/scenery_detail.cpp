#include "scenery_detail.h"

#include "generated_manifest.h"

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#include <emmintrin.h>
#include <float.h>
#include <stddef.h>
#include <string.h>

namespace scenery_detail {
namespace {

constexpr uint32_t kMaxSite = 159;
constexpr uint32_t kSiteCount = 14;

struct Site {
    uint32_t rva;
    uint32_t n;
    uint8_t stock[kMaxSite];
    uint8_t patched[kMaxSite];
};

void PutU32(uint8_t* p, uint32_t v) { memcpy(p, &v, 4); }
void PutF32(uint8_t* p, float v) { memcpy(p, &v, 4); }

void Floats(Site& s, uint32_t rva, const float* stock, const float* patched, uint32_t count) {
    s.rva = rva;
    s.n = count * 4;
    for (uint32_t i = 0; i < count; ++i) {
        PutF32(s.stock + 4 * i, stock[i]);
        PutF32(s.patched + 4 * i, patched[i]);
    }
}

void Bytes(Site& s, uint32_t rva, const uint8_t* stock, uint32_t n) {
    s.rva = rva;
    s.n = n;
    memcpy(s.stock, stock, n);
    memcpy(s.patched, stock, n);
}

// movss xmm6, [rip+disp] at RVA_ASM_RADIUS_LOAD; its stock target holds 2.0.
constexpr uint8_t kRadiusLoad[8] = {0xF3, 0x0F, 0x10, 0x35,
    static_cast<uint8_t>(static_cast<uint32_t>(kAsmRadiusStockDisp) >> 0), static_cast<uint8_t>(static_cast<uint32_t>(kAsmRadiusStockDisp) >> 8), static_cast<uint8_t>(static_cast<uint32_t>(kAsmRadiusStockDisp) >> 16), static_cast<uint8_t>(static_cast<uint32_t>(kAsmRadiusStockDisp) >> 24)};

// The index build (RVA_ASM_INDEX_FILL lies in its row fill).
constexpr uint32_t kRvaClear = RVA_ASM_INDEX_FILL - 0x8C0;  // arguments of the memset of the whole index
constexpr uint32_t kRvaRect = RVA_ASM_INDEX_FILL - 0x50;    // fills one node's square on its mip and all finer ones
constexpr uint32_t kRvaEnd = RVA_ASM_INDEX_FILL + 0x23F;    // after the last node
constexpr uint32_t kBeginStub = 35, kEndStub = 52;          // offsets of the other two calls in the fill loop's bytes

constexpr uint8_t kClearStock[12] = {
    0x4C, 0x63, 0x81, 0x2C, 0x02, 0x00, 0x00, 0x33, 0xD2, 0x49, 0x8B, 0xCD};
constexpr uint8_t kRectStock[159] = {
    0x44, 0x8B, 0x8B, 0x28, 0x02, 0x00, 0x00, 0x41, 0x8B, 0xCA, 0x41, 0xD3, 0xF9, 0x41, 0x8B, 0xF7,
    0xD3, 0xFE, 0x41, 0x8B, 0xC1, 0x0F, 0xAF, 0xC6, 0x45, 0x8B, 0xDC, 0x41, 0xD3, 0xFB, 0x41, 0x8B,
    0xFE, 0xD3, 0xFF, 0x49, 0x8B, 0xCD, 0x48, 0x63, 0xD0, 0x48, 0xC1, 0xE2, 0x04, 0x49, 0x03, 0x10,
    0x4C, 0x8B, 0x45, 0x80, 0x49, 0xD3, 0xF8, 0x3B, 0xF7, 0x7F, 0x49, 0x49, 0x63, 0xC3, 0x4D, 0x63,
    0xD9, 0x49, 0xC1, 0xE3, 0x04, 0x2B, 0xFE, 0x44, 0x8D, 0x4F, 0x01, 0x0F, 0x1F, 0x44, 0x00, 0x00,
    0x49, 0x3B, 0xC0, 0x7F, 0x26, 0x48, 0x8B, 0xF0, 0x49, 0x8B, 0xC8, 0x48, 0x2B, 0xC8, 0x48, 0xC1,
    0xE6, 0x04, 0x48, 0x03, 0xF2, 0x48, 0xC1, 0xE1, 0x04, 0x48, 0x83, 0xC1, 0x07, 0x48, 0xC1, 0xE9,
    0x03, 0x48, 0x8D, 0x7E, 0x10, 0x0F, 0x11, 0x06, 0xF3, 0x48, 0xA5, 0x49, 0x03, 0xD3, 0x49, 0x83,
    0xE9, 0x01, 0x75, 0xCC, 0x4C, 0x8B, 0x44, 0x24, 0x38, 0x49, 0xFF, 0xCD, 0x49, 0x83, 0xE8, 0x08,
    0x41, 0x83, 0xEA, 0x01, 0x4C, 0x89, 0x44, 0x24, 0x38, 0x0F, 0x89, 0x61, 0xFF, 0xFF, 0xFF};
constexpr uint8_t kEndStock[9] = {
    0x44, 0x0F, 0x28, 0xBC, 0x24, 0x00, 0x01, 0x00, 0x00};
// The box/frustum test up to its first rip-relative load.
constexpr uint8_t kBoxTestStock[49] = {
    0x48, 0x8B, 0xC4, 0x48, 0x89, 0x58, 0x10, 0x48, 0x89, 0x68, 0x18, 0x48, 0x89, 0x70, 0x20, 0x57,
    0x41, 0x54, 0x41, 0x55, 0x41, 0x56, 0x41, 0x57, 0x48, 0x81, 0xEC, 0x70, 0x04, 0x00, 0x00, 0x0F,
    0x29, 0x70, 0xC8, 0x0F, 0x29, 0x78, 0xB8, 0x44, 0x0F, 0x29, 0x40, 0xA8, 0x44, 0x0F, 0x29, 0x48,
    0x98};
// The index upload up to its first rip-relative load.
constexpr uint8_t kUploadStock[24] = {
    0x48, 0x89, 0x5C, 0x24, 0x08, 0x4C, 0x89, 0x4C, 0x24, 0x20, 0x55, 0x56, 0x57, 0x41, 0x56, 0x41,
    0x57, 0x48, 0x81, 0xEC, 0xB0, 0x00, 0x00, 0x00};
// The walk over the root squares up to its first rip-relative load, and the search for the root of a grid cell.
constexpr uint8_t kWalkStock[64] = {
    0x48, 0x89, 0x6C, 0x24, 0x10, 0x48, 0x89, 0x74, 0x24, 0x18, 0x57, 0x41, 0x56, 0x41, 0x57, 0x48,
    0x83, 0xEC, 0x40, 0x48, 0x8B, 0x41, 0x08, 0x4D, 0x8B, 0xF1, 0x48, 0x2B, 0x01, 0x49, 0x8B, 0xE8,
    0x48, 0xC1, 0xF8, 0x03, 0x48, 0x8B, 0xF2, 0x83, 0xE8, 0x01, 0x48, 0x8B, 0xF9, 0x4C, 0x63, 0xF8,
    0x0F, 0x88, 0x2B, 0x01, 0x00, 0x00, 0x48, 0x89, 0x5C, 0x24, 0x60, 0x0F, 0x29, 0x74, 0x24, 0x30};
constexpr uint8_t kSearchStock[105] = {
    0x49, 0x8B, 0x06, 0x49, 0x8B, 0x4E, 0x08, 0x48, 0x3B, 0xC1, 0x74, 0x5D, 0xF3, 0x0F, 0x10, 0x55,
    0x84, 0xF3, 0x0F, 0x10, 0x6D, 0x80, 0xF3, 0x0F, 0x10, 0x5C, 0x24, 0x7C, 0xF3, 0x0F, 0x10, 0x44,
    0x24, 0x78, 0xF3, 0x0F, 0x10, 0x64, 0x24, 0x74, 0xF3, 0x0F, 0x10, 0x4C, 0x24, 0x70, 0x90, 0x48,
    0x8B, 0x18, 0x0F, 0x2E, 0x0B, 0x75, 0x1E, 0x0F, 0x2E, 0x63, 0x04, 0x75, 0x18, 0x0F, 0x2E, 0x43,
    0x08, 0x75, 0x12, 0x0F, 0x2E, 0x5B, 0x0C, 0x75, 0x0C, 0x0F, 0x2E, 0x6B, 0x10, 0x75, 0x06, 0x0F,
    0x2E, 0x53, 0x14, 0x74, 0x0B, 0x48, 0x83, 0xC0, 0x08, 0x48, 0x3B, 0xC1, 0x75, 0xD1, 0xEB, 0x09,
    0x48, 0x85, 0xDB, 0x0F, 0x85, 0xD1, 0x00, 0x00, 0x00};

template <typename T>
T Field(const void* obj, size_t offset) {
    T v;
    memcpy(&v, static_cast<const uint8_t*>(obj) + offset, sizeof(v));
    return v;
}

// What one CPU index table holds, so that the next build writes only the texels that changed.
// The table is its own record: a texel is unchanged when a node wrote it in the previous build too and the bytes match.
struct Table {
    uint8_t* dest;
    int width, levels;  // of mip 0; finest mip is 0
    int64_t size;
    uint8_t* memory;     // one allocation for the four arrays
    uint16_t* stamp;     // per texel: the last build whose node wrote it
    uint32_t* cells[2];  // texels written by nodes: [now] in this build, [!now] in the previous one
    uint8_t* dirty;      // per root square (one texel of the coarsest mip): changed since the last upload
    uint32_t offset[16];  // first texel of each mip
    uint32_t count[2];
    uint32_t repeated;  // texels of this build that the previous one wrote too
    uint32_t used;      // for replacing the oldest entry
    int now;
    uint16_t build;
    bool busy, fresh;  // between IndexBegin and IndexEnd; built but not uploaded yet
    const void* staging;
    const void* gpu;
    int uploads;
};
constexpr int kTables = 8;
constexpr uint32_t kMaxTexels = 1u << 20;
Table g_tables[kTables];
uint32_t g_clock;
SRWLOCK g_tablesLock = SRWLOCK_INIT;
Counters g_counters;

// One index build on this thread. Nodes arrive from the coarsest mip to the finest.
struct IndexBuild {
    Table* table;  // null: unexpected layout, work like the engine
    __m128i* mip[16];
    int width;
    const uint8_t* obj;
    size_t node;  // position in the node list, for the prefetches
};
thread_local IndexBuild t_index;

__m128i* Texels(const Table& t) { return reinterpret_cast<__m128i*>(t.dest); }

// The table's contents are unknown: the next build rewrites all of it.
void Forget(Table& t) {
    t.count[0] = t.count[1] = 0;
    t.build = static_cast<uint16_t>(t.build + 2);  // no stamp is "previous build" any more
    t.gpu = nullptr;
    const int roots = t.width >> t.levels;
    memset(t.dirty, 1, static_cast<size_t>(roots) * roots);
}

// The entry for this table, or a new one; null when the layout is unexpected or another thread is building it.
Table* ClaimTable(uint8_t* dest, int width, int levels, int64_t size) {
    if (levels < 0 || levels > 15 || width <= 0 || width > 1024 || width % (1 << levels) != 0) {
        return nullptr;
    }
    uint32_t texels = 0;
    uint32_t offset[16] = {};
    for (int i = 0; i <= levels; ++i) {
        offset[i] = texels;
        texels += static_cast<uint32_t>(width >> i) * static_cast<uint32_t>(width >> i);
    }
    if (texels > kMaxTexels || static_cast<int64_t>(texels) * 16 > size) {
        return nullptr;
    }
    AcquireSRWLockExclusive(&g_tablesLock);
    Table* t = nullptr;
    for (Table& it : g_tables) {
        if (it.dest == dest && it.memory) {
            t = &it;
            break;
        }
        if (!it.busy && (!t || it.used < t->used)) {
            t = &it;
        }
    }
    if (t && t->busy) {
        t = nullptr;
    }
    if (t && (t->dest != dest || !t->memory || t->width != width || t->levels != levels || t->size != size)) {
        if (t->memory) {
            VirtualFree(t->memory, 0, MEM_RELEASE);
        }
        *t = {};
        const size_t roots = static_cast<size_t>(width >> levels);
        t->memory = static_cast<uint8_t*>(
            VirtualAlloc(nullptr, texels * (2 * sizeof(uint32_t) + sizeof(uint16_t)) + roots * roots,
                         MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE));
        if (t->memory) {
            t->dest = dest;
            t->width = width;
            t->levels = levels;
            t->size = size;
            t->cells[0] = reinterpret_cast<uint32_t*>(t->memory);
            t->cells[1] = t->cells[0] + texels;
            t->stamp = reinterpret_cast<uint16_t*>(t->cells[1] + texels);
            t->dirty = reinterpret_cast<uint8_t*>(t->stamp + texels);
            memcpy(t->offset, offset, sizeof(offset));
            Forget(*t);
        } else {
            t = nullptr;
        }
    }
    if (t) {
        t->used = ++g_clock;
        t->busy = true;
    }
    ReleaseSRWLockExclusive(&g_tablesLock);
    return t;
}

void IndexBegin(const uint8_t* obj, uint8_t* dest) {
    const int levels = Field<int>(obj, 0x218);
    const int width = Field<int>(obj, 0x228);
    const int64_t size = Field<int>(obj, 0x22C);
    // No nodes: the engine returns right after the clear, without IndexEnd.
    const bool empty = Field<uint64_t>(obj, 0x1F0) == Field<uint64_t>(obj, 0x1F8);
    Table* t = ClaimTable(dest, width, levels, size);
    t_index.table = t;
    t_index.width = width;
    t_index.obj = obj;
    t_index.node = 0;
    if (!t) {
        uint8_t* at = dest;
        for (int i = 0; i <= levels && i < 16; ++i) {
            t_index.mip[i] = reinterpret_cast<__m128i*>(at);
            at += static_cast<int64_t>(width) * width / (1ll << (2 * i)) * 16;
        }
        memset(dest, 0, static_cast<size_t>(size));
        return;
    }
    if (t->build > 0xFFF0) {
        memset(t->stamp, 0, reinterpret_cast<uint8_t*>(t->dirty) - reinterpret_cast<uint8_t*>(t->stamp));
        t->build = 0;
        Forget(*t);
    }
    ++t->build;
    t->now ^= 1;
    t->count[t->now] = 0;
    t->repeated = 0;
    t->fresh = true;
    if (empty) {
        memset(dest, 0, static_cast<size_t>(size));
        Forget(*t);
        t->busy = false;
    } else if (!t->gpu) {  // bytes past the last mip
        const int64_t texels = t->offset[levels] + static_cast<int64_t>(width >> levels) * (width >> levels);
        memset(dest + texels * 16, 0, static_cast<size_t>(size - texels * 16));
    }
}

// Every node, its tile and its children's tiles are separate allocations, mostly out of cache.
void PrefetchNodes() {
    const uint8_t* const* list = Field<const uint8_t* const*>(t_index.obj, 0x1F0);
    const size_t count = static_cast<size_t>(Field<const uint8_t* const*>(t_index.obj, 0x1F8) - list);
    const size_t i = t_index.node++;
    const auto line = [](const uint8_t* p) { _mm_prefetch(reinterpret_cast<const char*>(p), _MM_HINT_T0); };
    if (i + 12 < count) {
        line(list[i + 12]);
        line(list[i + 12] + 64);
    }
    if (i + 7 < count) {
        const uint8_t* node = list[i + 7];
        if (const uint8_t* tile = Field<const uint8_t*>(node, 0x48)) {
            line(tile);
            line(tile + 0x80);
            line(tile + 0xCC);
        }
        for (size_t k = 0x28; k < 0x48; k += 8) {
            if (const uint8_t* child = Field<const uint8_t*>(node, k)) {
                line(child + 0x48);
            }
        }
    }
    if (i + 3 < count) {
        for (size_t k = 0x28; k < 0x48; k += 8) {
            if (const uint8_t* child = Field<const uint8_t*>(list[i + 3], k)) {
                if (const uint8_t* tile = Field<const uint8_t*>(child, 0x48)) {
                    line(tile + 0xE4);
                }
            }
        }
    }
}

void IndexRect(const void* texel, int level, int x0, int y0, int x1) {
    const __m128i value = _mm_loadu_si128(static_cast<const __m128i*>(texel));
    PrefetchNodes();
    Table* const t = t_index.table;
    if (!t) {
        for (; level >= 0; --level) {
            const int width = t_index.width >> level, first = x0 >> level, last = x1 >> level;
            __m128i* row = t_index.mip[level] + static_cast<ptrdiff_t>(y0 >> level) * width;
            for (int y = first; y <= last; ++y, row += width) {  // a square: the engine rejects anything else
                for (int x = first; x <= last; ++x) {
                    _mm_storeu_si128(row + x, value);
                }
            }
        }
        return;
    }
    const int width = t->width >> level, side = (x1 >> level) - (x0 >> level) + 1, toRoot = t->levels - level;
    for (int y = y0 >> level, endY = y + side; y < endY; ++y) {
        for (int x = x0 >> level, endX = x + side; x < endX; ++x) {
            const uint32_t at = t->offset[level] + static_cast<uint32_t>(y * width + x);
            const uint16_t last = t->stamp[at];
            __m128i* cell = Texels(*t) + at;
            const bool same = _mm_movemask_epi8(_mm_cmpeq_epi8(_mm_loadu_si128(cell), value)) == 0xFFFF;
            if (last != t->build) {
                t->stamp[at] = t->build;
                t->cells[t->now][t->count[t->now]++] = at;
                t->repeated += last == static_cast<uint16_t>(t->build - 1);
            }
            if (!same || last < t->build - 1) {
                _mm_storeu_si128(cell, value);
                t->dirty[(y >> toRoot) * (t->width >> t->levels) + (x >> toRoot)] = 1;
            }
        }
    }
}

// Every texel of one root square that no node wrote takes the coarser mip's texel (zero on the coarsest):
// what writing each node into all finer mips leaves there.
void RebuildSquare(const Table& t, int rootX, int rootY) {
    __m128i* const texels = Texels(t);
    for (int level = t.levels; level >= 0; --level) {
        const int width = t.width >> level, side = 1 << (t.levels - level);
        for (int y = rootY * side; y < (rootY + 1) * side; ++y) {
            const __m128i* coarse = level == t.levels ? nullptr : texels + t.offset[level + 1] + (y >> 1) * (width >> 1);
            const uint32_t row = t.offset[level] + static_cast<uint32_t>(y * width);
            for (int x = rootX * side; x < (rootX + 1) * side; ++x) {
                if (t.stamp[row + static_cast<uint32_t>(x)] != t.build) {
                    _mm_storeu_si128(texels + row + x, coarse ? _mm_loadu_si128(coarse + (x >> 1)) : _mm_setzero_si128());
                }
            }
        }
    }
}

void IndexEnd() {
    Table* const t = t_index.table;
    if (!t) {
        return;
    }
    const int roots = t->width >> t->levels;
    if (t->repeated != t->count[!t->now]) {  // a texel lost its node
        const uint32_t* cells = t->cells[!t->now];
        for (uint32_t i = 0; i < t->count[!t->now]; ++i) {
            if (t->stamp[cells[i]] != t->build) {
                int level = t->levels;
                while (cells[i] < t->offset[level]) {
                    --level;
                }
                const int at = static_cast<int>(cells[i] - t->offset[level]), width = t->width >> level;
                t->dirty[(at / width >> (t->levels - level)) * roots + (at % width >> (t->levels - level))] = 1;
            }
        }
    }
    for (int y = 0; y < roots; ++y) {
        for (int x = 0; x < roots; ++x) {
            if (t->dirty[y * roots + x]) {
                RebuildSquare(*t, x, y);
            }
        }
    }
    t->busy = false;
}

// The engine's std::function for an upload, replaced: its context calls entry 2 with the subresource and the
// memory to fill, and its caller would call entry 4 to destroy it (nothing to do here).
struct CopyRows {
    const void* const* calls;
    const uint8_t* src;
    size_t rowBytes, srcPitch;
    int rows;
};
struct Mapped {
    uint8_t* data;
    int bytes, pitch;
};
void* KeepCopy(const CopyRows* self, void* where) { return memcpy(where, self, sizeof(*self)); }
void DoCopy(const CopyRows* self, const void*, const Mapped* to) {
    for (int y = 0; y < self->rows; ++y) {
        memcpy(to->data + static_cast<ptrdiff_t>(y) * to->pitch, self->src + static_cast<size_t>(y) * self->srcPitch, self->rowBytes);
    }
}
const void* NoType(const CopyRows*) { return nullptr; }
void Destroy(CopyRows*, bool) {}
const void* const kCopyCalls[6] = {
    reinterpret_cast<const void*>(&KeepCopy), reinterpret_cast<const void*>(&KeepCopy), reinterpret_cast<const void*>(&DoCopy),
    reinterpret_cast<const void*>(&NoType), reinterpret_cast<const void*>(&Destroy), reinterpret_cast<const void*>(&NoType)};
struct alignas(16) Function {
    uint8_t space[0x38];
    void* target;
};
static_assert(sizeof(CopyRows) <= 0x38 && sizeof(Function) == 0x40);

struct Subresource {
    const void* texture;
    int mip, slice;
};
struct Box {
    int x0, y0, x1, y1;
};
using UpdateCall = void (*)(void* ctx, const Subresource*, const int* box, Function*, int mapType);
using CopyCall = void (*)(void* ctx, const void* from, const void* to);

// One mip of the table, or a part of it, into the staging texture (map type 1: keep the rest).
void UpdatePart(void* ctx, const void* staging, const uint8_t* mipData, int mip, int width, const Box& part, bool whole) {
    Function f = {};
    const CopyRows copy = {kCopyCalls, mipData + (static_cast<size_t>(part.y0) * width + part.x0) * 16,
                           static_cast<size_t>(part.x1 - part.x0) * 16, static_cast<size_t>(width) * 16, part.y1 - part.y0};
    memcpy(f.space, &copy, sizeof(copy));
    f.target = f.space;
    const Subresource to = {staging, mip, 0};
    const int box[6] = {part.x0, part.y0, 0, part.x1, part.y1, 1};
    const auto calls = Field<const UpdateCall*>(ctx, 0);
    calls[6](ctx, &to, whole ? nullptr : box, &f, 1);
}

constexpr int kMaxParts = 4;
constexpr int kFullEvery = 240;  // uploads; in case the driver or engine ever drops one

// Rectangles of root squares that cover everything dirty. 0: nothing; -1: take all of it.
int DirtyParts(const Table& t, Box* parts) {
    const int roots = t.width >> t.levels;
    const int slack = 24;  // squares worth copying to save a call
    int n = 0, area = 0;
    const auto size = [](const Box& b) { return (b.x1 - b.x0) * (b.y1 - b.y0); };
    for (int y = 0; y < roots; ++y) {
        const uint8_t* row = t.dirty + y * roots;
        Box b = {roots, y, 0, y + 1};
        for (int x = 0; x < roots; ++x) {
            if (row[x]) {
                b.x0 = x < b.x0 ? x : b.x0;
                b.x1 = x + 1;
            }
        }
        if (b.x1 == 0) {
            continue;
        }
        if (n > 0) {
            Box& last = parts[n - 1];
            const Box both = {last.x0 < b.x0 ? last.x0 : b.x0, last.y0, last.x1 > b.x1 ? last.x1 : b.x1, b.y1};
            if (n == kMaxParts || size(both) <= size(last) + size(b) + slack) {
                last = both;
                continue;
            }
        }
        parts[n++] = b;
    }
    for (int i = 0; i < n; ++i) {
        area += size(parts[i]);
    }
    return area * 4 > roots * roots * 3 ? -1 : n;
}

// Copies the CPU table to the index texture: all of it, only the changed rectangles, or nothing.
// ring: two engine textures (D3D wrapper at +8) and an int position, which the engine resets here.
void IndexUpload(const uint8_t* obj, void* ctx, uint8_t* ring, const uint8_t* src) {
    const int levels = Field<int>(obj, 0x218), width = Field<int>(obj, 0x228);
    const uint8_t* const* textures = reinterpret_cast<const uint8_t* const*>(ring);
    const void* staging = Field<const void*>(textures[Field<int>(ring, 0x10)], 8);
    const void* gpu = Field<const void*>(textures[1], 8);

    Table* t = nullptr;
    AcquireSRWLockExclusive(&g_tablesLock);
    for (Table& it : g_tables) {
        if (it.memory && it.dest == src && !it.busy) {
            t = &it;
        } else if (it.gpu == gpu) {
            it.gpu = nullptr;
        }
    }
    if (t && (!t->fresh || t->width != width || t->levels != levels)) {
        Forget(*t);  // uploaded without a build: the engine has just created and cleared this table
        t = nullptr;
    }
    if (t) {
        t->busy = true;
    }
    ReleaseSRWLockExclusive(&g_tablesLock);

    Box parts[kMaxParts];
    int n = -1;
    if (t) {
        const size_t roots = static_cast<size_t>(width >> levels);
        if (t->gpu == gpu && t->staging == staging && t->uploads < kFullEvery) {
            n = DirtyParts(*t, parts);
        }
        t->uploads = n < 0 ? 0 : t->uploads + 1;
        t->staging = staging;
        t->gpu = gpu;
        t->fresh = false;
        memset(t->dirty, 0, roots * roots);
        t->busy = false;
    }
    ++(n < 0 ? g_counters.full : n ? g_counters.partial : g_counters.skipped);
    if (n != 0) {
        const uint8_t* mipData = src;
        for (int mip = 0; mip <= levels; ++mip) {
            const int mipWidth = width >> mip, scale = levels - mip;
            if (n < 0) {
                UpdatePart(ctx, staging, mipData, mip, mipWidth, {0, 0, mipWidth, mipWidth}, true);
            }
            for (int i = 0; i < n; ++i) {
                const Box& b = parts[i];
                UpdatePart(ctx, staging, mipData, mip, mipWidth,
                           {b.x0 << scale, b.y0 << scale, b.x1 << scale, b.y1 << scale}, false);
            }
            mipData += static_cast<size_t>(mipWidth) * mipWidth * 16;
        }
        const auto calls = Field<const CopyCall*>(ctx, 0);
        calls[1](ctx, staging, gpu);
    }
    const int zero = 0;
    memcpy(ring + 0x10, &zero, 4);
}

// Does the polygon (2D points, count at +0x28) overlap the box (min, max; 3D, z unused)? The engine's clip against
// the box's four sides with the same arithmetic, without clearing 1 KB of stack and a lazily built constant table.
bool ClipTest(const float* polygon, const float* box) {
    struct Point {
        float x, y;
    };
    constexpr float kPlanes[4][3] = {{1, 0, 0}, {0, 1, 0}, {-1, 0, 0}, {0, -1, 0}};
    Point buffers[2][64];
    const Point* points = reinterpret_cast<const Point*>(polygon);
    int count = Field<int>(polygon, 0x28);
    for (int i = 0; i < 4; ++i) {
        const float nx = kPlanes[i][0], ny = kPlanes[i][1], nz = kPlanes[i][2];
        const float* corner = i < 2 ? box : box + 3;
        const float limit = nx * corner[0] + ny * corner[1] + nz * corner[2];
        const auto inside = [&](int k) { return nx * points[k].x + ny * points[k].y - limit; };
        // The first point inside after one outside.
        int last = count - 1, k = 0;
        float before = inside(last), d = before;
        for (; k < count; last = k++, before = d) {
            d = inside(k);
            if (d >= 0.0f && !(before >= 0.0f)) {
                break;
            }
        }
        if (k >= count) {
            if (!(d >= 0.0f)) {
                return false;  // all outside
            }
            continue;  // all inside
        }
        Point* out = buffers[points == buffers[0]];
        const auto cut = [&](int from, int to, float dFrom, float dTo) {
            const float t = dTo / (dTo - dFrom), s = 1.0f - t;
            return Point{s * points[to].x + t * points[from].x, s * points[to].y + t * points[from].y};
        };
        out[0] = cut(last, k, before, d);
        int n = 1;
        do {
            last = k;
            before = d;
            k = k + 1 < count ? k + 1 : 0;
            out[n++] = points[last];
            d = inside(k);
        } while (d > 0.0f);
        out[n++] = cut(last, k, before, d);
        points = out;
        count = n;
    }
    return count > 0;
}

// A polygon's sides and its bounding box as lines (unit normals, inside is positive), to decide clear cases without the
// clip. Strictly convex with long enough sides, or not ok.
struct Footprint {
    float nx[12], ny[12], offset[12];
    float margin, reach;
    int lanes;  // 0: not ok, always clip
    float key[11];  // the polygon's bytes
};

void Prepare(Footprint& f, const float* polygon) {
    memcpy(f.key, polygon, sizeof(f.key));
    f.lanes = 0;
    const int count = Field<int>(polygon, 0x28);
    if (count < 3 || count > 5) {
        return;
    }
    float low[2] = {FLT_MAX, FLT_MAX}, high[2] = {-FLT_MAX, -FLT_MAX}, size = 0.0f;
    for (int i = 0; i < 2 * count; ++i) {
        const float v = polygon[i], magnitude = v < 0.0f ? -v : v;
        if (!(magnitude <= 1e6f)) {
            return;
        }
        low[i & 1] = v < low[i & 1] ? v : low[i & 1];
        high[i & 1] = v > high[i & 1] ? v : high[i & 1];
        size = magnitude > size ? magnitude : size;
    }
    // The clip's own rounding moves a point by about 1e-6 of the coordinates' size.
    f.margin = size * 1e-4f;
    f.reach = size * 4.0f;
    const float bounds[4][3] = {{1, 0, low[0]}, {0, 1, low[1]}, {-1, 0, -high[0]}, {0, -1, -high[1]}};
    float turn = 0.0f;
    for (int i = 0; i < 12; ++i) {
        if (i < 4 || i >= 4 + count) {
            const float* b = bounds[i & 3];
            f.nx[i] = b[0], f.ny[i] = b[1], f.offset[i] = b[2];
            continue;
        }
        const float* a = polygon + 2 * (i - 4);
        const float* b = polygon + 2 * ((i - 3) % count);
        const float dx = b[0] - a[0], dy = b[1] - a[1];
        const float length = _mm_cvtss_f32(_mm_sqrt_ss(_mm_set_ss(dx * dx + dy * dy)));
        if (!(length > f.margin)) {
            return;
        }
        if (i == 4) {
            const float* c = polygon + 4;
            turn = dx * (c[1] - a[1]) - dy * (c[0] - a[0]) < 0.0f ? -1.0f : 1.0f;
        }
        const float nx = -dy / length * turn, ny = dx / length * turn, offset = nx * a[0] + ny * a[1];
        for (int k = 2; k < count; ++k) {
            const float* c = polygon + 2 * ((i - 4 + k) % count);
            if (!(nx * c[0] + ny * c[1] - offset > f.margin)) {
                return;
            }
        }
        f.nx[i] = nx, f.ny[i] = ny, f.offset[i] = offset;
    }
    f.lanes = count > 4 ? 12 : 8;
}

// The clip's answer. A box that is apart from the polygon by more than the margin can leave no point inside all four
// sides, and one that lies inside the polygon by more than that always does; anything closer is clipped.
bool Overlaps(const Footprint& f, const float* polygon, const float* box) {
    const float cx = (box[0] + box[3]) * 0.5f, cy = (box[1] + box[4]) * 0.5f;
    const float hx = (box[3] - box[0]) * 0.5f, hy = (box[4] - box[1]) * 0.5f;
    const float z = box[2] * 0.0f + box[5] * 0.0f;  // the clip multiplies these by zero: only NaN and infinity matter
    if (!(hx > f.margin && hy > f.margin && hx < f.reach && hy < f.reach && cx < f.reach && cx > -f.reach && cy < f.reach &&
          cy > -f.reach && z == 0.0f)) {
        return ClipTest(polygon, box);
    }
    const __m128 x = _mm_set1_ps(cx), y = _mm_set1_ps(cy), w = _mm_set1_ps(hx), h = _mm_set1_ps(hy);
    const __m128 margin = _mm_set1_ps(f.margin), sign = _mm_set1_ps(-0.0f);
    int inside = 0xF;
    for (int i = 0; i < f.lanes; i += 4) {
        const __m128 nx = _mm_loadu_ps(f.nx + i), ny = _mm_loadu_ps(f.ny + i);
        const __m128 distance = _mm_sub_ps(_mm_add_ps(_mm_mul_ps(nx, x), _mm_mul_ps(ny, y)), _mm_loadu_ps(f.offset + i));
        const __m128 radius = _mm_add_ps(_mm_mul_ps(_mm_andnot_ps(sign, nx), w), _mm_mul_ps(_mm_andnot_ps(sign, ny), h));
        if (_mm_movemask_ps(_mm_cmplt_ps(_mm_add_ps(_mm_add_ps(distance, radius), margin), _mm_setzero_ps()))) {
            return false;
        }
        inside &= _mm_movemask_ps(_mm_cmpgt_ps(_mm_sub_ps(distance, radius), margin));
    }
    return (f.lanes != 0 && inside == 0xF) || ClipTest(polygon, box);
}

// The footprint of this polygon; the engine tests many boxes in a row against the same one.
const Footprint& FootprintOf(const float* polygon) {
    static thread_local Footprint f;  // all zero: no points, always clip
    const auto same = [&](size_t at) {
        return _mm_cmpeq_epi32(_mm_loadu_si128(reinterpret_cast<const __m128i*>(polygon + at)),
                               _mm_loadu_si128(reinterpret_cast<const __m128i*>(f.key + at)));
    };
    if (_mm_movemask_epi8(_mm_and_si128(_mm_and_si128(same(0), same(4)), same(7))) != 0xFFFF) {
        Prepare(f, polygon);
    }
    return f;
}

bool BoxTest(const float* polygon, const float* box) { return Overlaps(FootprintOf(polygon), polygon, box); }

// The engine's per-frame walk over its quadtree, children before parents, with the same checks in the same order, but
// fetching the nodes ahead: they are separate allocations, mostly out of cache.
struct Node {
    float min[3], max[3];
    uint32_t visited;
    uint32_t pad;
    Node* parent;
    Node* child[4];
    void* tiles[2];
    uint8_t level;
};
static_assert(offsetof(Node, child) == 0x28 && offsetof(Node, level) == 0x58);
struct Walk {
    const float* polygon;
    const Footprint footprint;
    const float* focus;
    const float* ranges;  // squared, per level
    const uint32_t* frame;
    void (*remove)(Node* node, int);  // the engine's: frees the node's tiles and children and unlinks it
};
uint8_t* g_image;

void Prefetch(const Node* node) {
    _mm_prefetch(reinterpret_cast<const char*>(node), _MM_HINT_T0);
    _mm_prefetch(reinterpret_cast<const char*>(&node->level), _MM_HINT_T0);
}

// Fetches the whole tree level by level, so that the cache misses overlap.
void PrefetchTree(Node* const* const* list) {
    constexpr size_t kMax = 4096, kAhead = 16;  // nodes past kMax are just not fetched
    const Node* queue[kMax];
    size_t end = 0, fetched = 0;
    const auto add = [&](const Node* node) {
        if (end < kMax) {
            queue[end++] = node;
        }
    };
    for (Node* const* root = list[0]; root != list[1]; ++root) {
        add(*root);
    }
    for (size_t i = 0; i < end; ++i) {
        for (; fetched < end && fetched <= i + kAhead; ++fetched) {
            Prefetch(queue[fetched]);
        }
        for (const Node* child : queue[i]->child) {
            if (child) {
                add(child);
            }
        }
    }
}

void Visit(const Walk& w, Node* node) {
    for (Node* const& child : node->child) {
        if (child) {
            Visit(w, child);
        }
    }
    if (node->visited == *w.frame) {
        return;
    }
    node->visited = *w.frame;
    const float x = (node->min[0] + node->max[0]) * 0.5f - w.focus[0], y = (node->max[1] + node->min[1]) * 0.5f - w.focus[1];
    if (!(x * x + y * y >= w.ranges[node->level]) && Overlaps(w.footprint, w.polygon, node->min)) {
        if (node->parent) {
            node->parent->visited = *w.frame;
        }
    } else {
        w.remove(node, 1);
    }
}

void WalkRoots(Node* const* const* list, const float* polygon, const float* focus, const float* ranges) {
    // The engine's own operands: mov eax, [rip+frame] and call remove, past the bytes that the patch replaces.
    const uint8_t* const code = g_image + RVA_ASM_ROOT_WALK;
    const Walk w = {polygon, FootprintOf(polygon), focus, ranges, reinterpret_cast<const uint32_t*>(code + 0xCD + Field<int32_t>(code, 0xC9)),
                    reinterpret_cast<void (*)(Node*, int)>(reinterpret_cast<uintptr_t>(code + 0x14D + Field<int32_t>(code, 0x149)))};
    PrefetchTree(list);
    for (int i = static_cast<int>(list[1] - list[0]) - 1; i >= 0; --i) {
        Visit(w, list[0][i]);  // removing a root moves the last one into its place
    }
}

// The root with this box, or null. The engine compares every root for every grid cell; boxes are unique, as it only
// adds one when this finds nothing, so remembering where each was last time gives the same answer.
Node* FindRoot(const float* box, Node* const* const* list) {
    struct Grid {
        float size;  // of a root: the near and the distant index each keep their own places
        uint32_t places[1024];
    };
    static thread_local Grid grids[2];
    const auto matches = [box](const Node* node) {
        const float* other = node->min;
        for (int i = 0; i < 6; ++i) {
            if (box[i] < other[i] || box[i] > other[i]) {
                return false;
            }
        }
        return true;
    };
    // Roots are squares on a grid at most 32 wide, so a cell's place in it is unique.
    const float size = box[3] - box[0], scale = 1.0f / size;
    Grid& grid = grids[grids[0].size != size && grids[0].size != 0.0f];
    grid.size = size;
    const auto cell = [scale](float v) { return static_cast<uint32_t>(_mm_cvttss_si32(_mm_set_ss(v * scale + 1024.25f))) & 31; };
    const uint32_t row = cell(box[1]) << 5, column = cell(box[0]);
    uint32_t& place = grid.places[row | column];
    const size_t count = static_cast<size_t>(list[1] - list[0]);
    const uint32_t ahead = grid.places[row | ((column + 3) & 31)];  // the engine goes along x
    if (ahead < count) {
        Prefetch(list[0][ahead]);
    }
    if (place < count && matches(list[0][place])) {
        return list[0][place];
    }
    for (size_t i = 0; i < count; ++i) {
        if (matches(list[0][i])) {
            place = static_cast<uint32_t>(i);
            return list[0][i];
        }
    }
    place = static_cast<uint32_t>(count);  // where the engine adds the new one
    return nullptr;
}

// mov rax, target; call rax
void PutCall(uint8_t* p, uintptr_t target) {
    p[0] = 0x48;
    p[1] = 0xB8;
    memcpy(p + 2, &target, 8);
    p[10] = 0xFF;
    p[11] = 0xD0;
}

// mov rax, target; jmp rax
void PutTailCall(uint8_t* p, uintptr_t target) {
    PutCall(p, target);
    p[11] = 0xE0;
}

void PutJump(uint8_t* p, uint32_t from, uint32_t to) {
    p[0] = 0xE9;
    PutU32(p + 1, to - (from + 5));
}

void BuildSites(Site* s) {
    memset(s, 0, sizeof(Site) * kSiteCount);
    // Highest-quality preset, +0x00: near root 20 m, near half-width 70 -> 310, near grid 8 -> 32 (index span 640 m).
    const uint8_t preset[12] = {20, 0, 0, 0, 70, 0, 0, 0, 8, 0, 0, 0};
    Bytes(s[0], RVA_PATCH_E_ASM, preset, sizeof(preset));
    PutU32(s[0].patched + 4, 310);
    PutU32(s[0].patched + 8, 32);
    // +0x1c: distant levels 2 -> 3 (+0x1d unchanged).
    const uint8_t levels[2] = {2, 0xFF};
    Bytes(s[1], RVA_PATCH_E_ASM + 0x1c, levels, sizeof(levels));
    s[1].patched[0] = 3;
    // Split rings, squared metres: a node splits while the focus is nearer than table[level + 1].
    const float nearStock[5] = {FLT_MAX, 32.0f * 32.0f, 24.0f * 24.0f, 8.0f * 8.0f, 4.0f * 4.0f};
    const float nearWide[5] = {FLT_MAX, 128.0f * 128.0f, 64.0f * 64.0f, 16.0f * 16.0f, 4.0f * 4.0f};
    Floats(s[2], RVA_ASM_SPLIT_TABLES[0], nearStock, nearWide, 5);
    // Distant table; its 4th slot is alignment padding (no references) that level 3 now reads.
    // The recursion stops at the preset's level count before it reads past that.
    const float farStock[4] = {FLT_MAX, 800.0f * 800.0f, 300.0f * 300.0f, 0.0f};
    const float farWide[4] = {FLT_MAX, 1600.0f * 1600.0f, 800.0f * 800.0f, 400.0f * 400.0f};
    Floats(s[3], RVA_ASM_SPLIT_TABLES[1], farStock, farWide, 4);
    // Atlas: mov ecx, 0x1800 (width) -> 0x4000; mov dword [rsi+0xc8], 0x1000 (height) -> 0x3000 (16384x12288, 3072 tiles).
    const uint8_t width[5] = {0xB9, 0x00, 0x18, 0x00, 0x00};
    Bytes(s[4], RVA_ASM_ATLAS_SIZE[0], width, sizeof(width));
    s[4].patched[2] = 0x40;
    const uint8_t height[10] = {0xC7, 0x86, 0xC8, 0x00, 0x00, 0x00, 0x00, 0x10, 0x00, 0x00};
    Bytes(s[5], RVA_ASM_ATLAS_SIZE[1], height, sizeof(height));
    s[5].patched[7] = 0x30;
    // Near radius = half-width x lerp(2.0, 1.0, camera value): load the engine's 1.0 instead.
    Bytes(s[6], RVA_ASM_RADIUS_LOAD, kRadiusLoad, sizeof(kRadiusLoad));
    PutU32(s[6].patched + 4, RVA_ASM_ONE_CONST - (RVA_ASM_RADIUS_LOAD + 8));
    // The wider index has 16x the stock texels, rebuilt on the CPU while the main thread waits. The engine clears it
    // and then writes each node into its own mip and every finer one. Three jumps hand that to
    // IndexBegin/IndexRect/IndexEnd, which write only what differs from the previous build (same bytes).
    // The engine's fill loop is dead afterwards and holds the code that makes the calls.
    Bytes(s[7], kRvaRect, kRectStock, sizeof(kRectStock));
    uint8_t* const code = s[7].patched;
    memset(code, 0xCC, sizeof(kRectStock));
    // mov [rsp+0x20], esi (last x); lea rcx, [rsp+0x70] (texel); edx = level, r8d = first x, r9d = first y
    const uint8_t rectArgs[18] = {0x89, 0x74, 0x24, 0x20, 0x48, 0x8D, 0x4C, 0x24, 0x70,
                                  0x44, 0x89, 0xD2, 0x45, 0x89, 0xE0, 0x45, 0x89, 0xF9};
    memcpy(code, rectArgs, sizeof(rectArgs));
    PutCall(code + 18, reinterpret_cast<uintptr_t>(&IndexRect));
    PutJump(code + 30, kRvaRect + 30, kRvaRect + sizeof(kRectStock));
    PutCall(code + kBeginStub, reinterpret_cast<uintptr_t>(&IndexBegin));  // rcx, rdx: still the two arguments
    PutJump(code + kBeginStub + 12, kRvaRect + kBeginStub + 12, kRvaClear + sizeof(kClearStock) + 5);  // past call memset
    PutCall(code + kEndStub, reinterpret_cast<uintptr_t>(&IndexEnd));
    memcpy(code + kEndStub + 12, kEndStock, sizeof(kEndStock));
    PutJump(code + kEndStub + 21, kRvaRect + kEndStub + 21, kRvaEnd + sizeof(kEndStock));
    Bytes(s[8], kRvaClear, kClearStock, sizeof(kClearStock));
    memset(s[8].patched, 0x90, sizeof(kClearStock));
    PutJump(s[8].patched, kRvaClear, kRvaRect + kBeginStub);
    Bytes(s[9], kRvaEnd, kEndStock, sizeof(kEndStock));
    memset(s[9].patched, 0x90, sizeof(kEndStock));
    PutJump(s[9].patched, kRvaEnd, kRvaRect + kEndStub);

    // The box/frustum test and the walk run for every node, and the upload copies the index twice: replaced whole.
    Bytes(s[10], RVA_ASM_BOX_TEST, kBoxTestStock, sizeof(kBoxTestStock));
    PutTailCall(s[10].patched, reinterpret_cast<uintptr_t>(&BoxTest));
    Bytes(s[11], RVA_ASM_INDEX_UPLOAD, kUploadStock, sizeof(kUploadStock));
    PutTailCall(s[11].patched, reinterpret_cast<uintptr_t>(&IndexUpload));
    Bytes(s[12], RVA_ASM_ROOT_WALK, kWalkStock, sizeof(kWalkStock));
    PutTailCall(s[12].patched, reinterpret_cast<uintptr_t>(&WalkRoots));
    Bytes(s[13], RVA_ASM_ROOT_SEARCH, kSearchStock, sizeof(kSearchStock));
    // lea rcx, [rsp+0x70] (box); mov rdx, r14 (list); call; mov rbx, rax; test rax, rax; jne found; jmp add
    const uint8_t args[8] = {0x48, 0x8D, 0x4C, 0x24, 0x70, 0x4C, 0x89, 0xF2};
    memset(s[13].patched, 0xCC, sizeof(kSearchStock));
    memcpy(s[13].patched, args, sizeof(args));
    PutCall(s[13].patched + 8, reinterpret_cast<uintptr_t>(&FindRoot));
    const uint8_t result[8] = {0x48, 0x89, 0xC3, 0x48, 0x85, 0xC0, 0x0F, 0x85};
    memcpy(s[13].patched + 20, result, sizeof(result));
    PutU32(s[13].patched + 28, 0x13A - 32);
    PutJump(s[13].patched + 32, 32, sizeof(kSearchStock));
}

bool FloatAt(const uint8_t* base, uint32_t rva, float want) {
    float v = 0.0f;
    memcpy(&v, base + rva, 4);
    return v == want;
}

// Stock when some site needs writing, AlreadyApplied when none does.
Result Verify(const uint8_t* base, const Site* s) {
    int32_t stockDisp = 0;
    memcpy(&stockDisp, kRadiusLoad + 4, 4);
    if (!FloatAt(base, RVA_ASM_ONE_CONST, 1.0f) ||
        !FloatAt(base, static_cast<uint32_t>(RVA_ASM_RADIUS_LOAD + 8 + stockDisp), 2.0f)) {
        return Result::Mismatch;
    }
    const uint8_t* const walk = base + RVA_ASM_ROOT_WALK;
    if (walk[0xC7] != 0x8B || walk[0xC8] != 0x05 || walk[0x148] != 0xE8) {
        return Result::Mismatch;
    }
    bool pending = false;
    for (uint32_t i = 0; i < kSiteCount; ++i) {
        const uint8_t* p = base + s[i].rva;
        if (memcmp(p, s[i].stock, s[i].n) == 0) {
            pending = true;
        } else if (memcmp(p, s[i].patched, s[i].n) != 0) {
            return Result::Mismatch;
        }
    }
    return pending ? Result::Stock : Result::AlreadyApplied;
}

bool IsExecutable(DWORD protect) {
    return (protect & (PAGE_EXECUTE | PAGE_EXECUTE_READ | PAGE_EXECUTE_READWRITE | PAGE_EXECUTE_WRITECOPY)) != 0;
}

}  // namespace

const Counters& UploadCounters() { return g_counters; }

Result Check(const uint8_t* base) {
    Site s[kSiteCount];
    BuildSites(s);
    return Verify(base, s);
}

Result Apply(uint8_t* base) {
    Site s[kSiteCount];
    BuildSites(s);
    const Result state = Verify(base, s);
    if (state != Result::Stock) {
        return state;
    }
    // Unprotect every site first, so a failure leaves the image untouched.
    DWORD old[kSiteCount] = {};
    bool exec[kSiteCount] = {};
    uint32_t opened = 0;
    for (; opened < kSiteCount; ++opened) {
        MEMORY_BASIC_INFORMATION mbi = {};
        uint8_t* p = base + s[opened].rva;
        if (!VirtualQuery(p, &mbi, sizeof(mbi))) {
            break;
        }
        exec[opened] = IsExecutable(mbi.Protect);
        if (!VirtualProtect(p, s[opened].n, exec[opened] ? PAGE_EXECUTE_READWRITE : PAGE_READWRITE, &old[opened])) {
            break;
        }
    }
    const bool ok = opened == kSiteCount;
    if (ok) {
        g_image = base;
        for (uint32_t i = 0; i < kSiteCount; ++i) {
            memcpy(base + s[i].rva, s[i].patched, s[i].n);
        }
    }
    // Sites share pages: restore in reverse so each page ends on its first, original protection.
    for (uint32_t i = opened; i-- > 0;) {
        uint8_t* p = base + s[i].rva;
        DWORD dummy = 0;
        VirtualProtect(p, s[i].n, old[i], &dummy);
        if (ok && exec[i]) {
            FlushInstructionCache(GetCurrentProcess(), p, s[i].n);
        }
    }
    return ok ? Result::Applied : Result::ProtectFailed;
}

}  // namespace scenery_detail
