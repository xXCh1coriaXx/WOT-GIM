#pragma once
#include <d3d11.h>
#include <cstdint>
#include <cstring>

#include "config.h"

// Since the start. `direct` are those that found no free slot.
struct ConstantCounters {
    unsigned long long frames, discards, shadowed, bytes, direct;
};
extern ConstantCounters g_constantCounters;

// The mod reads some constants that the game has just written: where a track or its wheels are, and the camera. A mapped
// buffer is write-combined memory, where reading 8 bytes takes about a microsecond. For these buffers only, the game writes
// into plain memory instead, and the whole buffer is copied over before the driver's Unmap. All other maps stay
// as they are: a copy of everything cost the game more time than it saved. Immediate context only.
class ConstantShadow {
    static constexpr int kSlots = 4;  // at most: camera, wheel constants that wait, bones, one to spare
    struct Slot {
        ID3D11Resource* buffer;  // null: free. Not owned, it is mapped.
        void* real;
        UINT size;
        alignas(16) uint8_t plain[12288];  // the wheels' bones, the largest buffer that is read
    };
    Slot m_slots[kSlots] = {};
    int m_open = 0;
    bool m_off = false;
    DWORD m_nextLogMs = GetTickCount() + 10000;
    ConstantCounters m_logged = g_constantCounters;

    Slot* Find(const ID3D11Resource* buffer) {
        for (Slot& s : m_slots) {
            if (s.buffer == buffer) return &s;
        }
        return nullptr;
    }

public:
    ConstantShadow() = default;
    ConstantShadow(const ConstantShadow&) = delete;
    ConstantShadow& operator=(const ConstantShadow&) = delete;

    // After every successful Map. An address still open here is that of a buffer released while it was mapped.
    void Mapped(ID3D11Resource* buffer, bool discard) {
        g_constantCounters.discards += discard;
        if (!m_open) return;
        if (Slot* const s = Find(buffer)) {
            s->buffer = nullptr;
            --m_open;
        }
    }

    // The mod will read this buffer, just mapped with WRITE_DISCARD. Returns where the game writes: plain memory, or `real`.
    void* Open(ID3D11Resource* buffer, void* real, UINT size) {
        if (m_off || size > sizeof(Slot::plain)) return real;
        if (Slot* const s = m_open ? Find(buffer) : nullptr) return s->plain;  // two readers
        Slot* const s = Find(nullptr);
        if (!s) {
            ++g_constantCounters.direct;
            return real;
        }
        s->buffer = buffer;
        s->real = real;
        s->size = size;
        ++m_open;
        return s->plain;
    }

    // Before the driver's Unmap.
    void Close(ID3D11Resource* buffer) {
        if (!m_open || !buffer) return;
        Slot* const s = Find(buffer);
        if (!s) return;
        memcpy(s->real, s->plain, s->size);
        s->buffer = nullptr;
        --m_open;
        ++g_constantCounters.shadowed;
        g_constantCounters.bytes += s->size;
    }

    // The game can unmap unseen from now on. What is open still closes.
    void Disable() { m_off = true; }

    void EndFrame() {
        ++g_constantCounters.frames;
        const DWORD now = GetTickCount();
        if (GetProxyConfig().logLevel < 1 || static_cast<LONG>(now - m_nextLogMs) < 0) return;
        m_nextLogMs = now + 10000;
        const ConstantCounters& c = g_constantCounters;
        const double frames = static_cast<double>(c.frames - m_logged.frames);
        ProxyLog(1, "Constant buffers: per frame %.0f discards, %.1f shadowed, %.0f bytes copied, %.2f without a free slot",
                 static_cast<double>(c.discards - m_logged.discards) / frames, static_cast<double>(c.shadowed - m_logged.shadowed) / frames,
                 static_cast<double>(c.bytes - m_logged.bytes) / frames, static_cast<double>(c.direct - m_logged.direct) / frames);
        m_logged = c;
    }
};
// It is a member of the device. Aligned more strictly (64), releasing the device corrupted the heap.
static_assert(alignof(ConstantShadow) <= 16);
