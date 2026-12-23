#pragma once
#include <stddef.h>
#include <stdint.h>

// The game polls GetData(flags = 0) in a loop, and each such call flushes the command buffer.
// Remembers queries whose first poll already flushed, so retries can pass DONOTFLUSH.
class QueryPolls {
public:
    static constexpr size_t kCapacity = 32;
    static constexpr uint32_t kFlushEvery = 256;  // safety flush, so a wait can never hang

    bool MayFlush(const void* query) const {
        for (const Entry& e : m_entries) {
            if (e.query == query) return e.polls % kFlushEvery == 0;
        }
        return true;
    }
    void NotePending(const void* query) {
        Entry* freeEntry = nullptr;
        for (Entry& e : m_entries) {
            if (e.query == query) {
                ++e.polls;
                return;
            }
            if (!e.query && !freeEntry) freeEntry = &e;
        }
        if (!freeEntry) freeEntry = &m_entries[m_evict++ % kCapacity];
        *freeEntry = {query, 1};
    }
    void Forget(const void* query) {
        for (Entry& e : m_entries) {
            if (e.query == query) e = {};
        }
    }

private:
    struct Entry {
        const void* query = nullptr;
        uint32_t polls = 0;
    };
    Entry m_entries[kCapacity];
    size_t m_evict = 0;
};
