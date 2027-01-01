#include "../src/key_hash.h"
#include <cassert>
#include <chrono>
#include <cstdio>
#include <memory>
#include <random>
#include <vector>

static std::mt19937 g_rng(5);

static void TestSameAsFnv() {
    assert(key_hash::Fnv1a(reinterpret_cast<const uint8_t*>("foobar"), 6) == 0x85944171f73967e8ull);  // published value
    auto memo = std::make_unique<key_hash::Memo>();
    std::vector<uint8_t> blob(700);
    std::vector<std::vector<uint8_t>> seen;
    for (int i = 0; i < 400000; ++i) {
        const int kind = g_rng() % 8;
        if (seen.empty() || kind == 0) {
            blob.assign(g_rng() % 700, static_cast<uint8_t>(g_rng() % 3));
            for (int k = g_rng() % 6; !blob.empty() && k; --k) blob[g_rng() % blob.size()] = static_cast<uint8_t>(g_rng());
        } else {
            blob = seen[g_rng() % seen.size()];
            if (kind == 1 && !blob.empty()) blob[g_rng() % blob.size()] ^= 1u << g_rng() % 8;  // one bit off a known one
            if (kind == 2 && !blob.empty()) blob.pop_back();
        }
        // At the end of a page-sized block, so a read past it would show under a checker, and never aligned alike.
        std::vector<uint8_t> moved(blob.size() + g_rng() % 16);
        std::copy(blob.begin(), blob.end(), moved.end() - blob.size());
        const uint8_t* p = moved.data() + moved.size() - blob.size();
        assert(memo->Hash(p, blob.size()) == key_hash::Fnv1a(p, blob.size()));
        if (seen.size() < 300) seen.push_back(blob);
        else seen[g_rng() % seen.size()] = blob;
    }

    // The blob is the game's memory, rewritten in place between two draws.
    uint8_t same[128]{};
    for (int i = 0; i < 10000; ++i) {
        same[g_rng() % sizeof(same)] = static_cast<uint8_t>(g_rng() % 2);
        assert(memo->Hash(same, sizeof(same)) == key_hash::Fnv1a(same, sizeof(same)));
    }
}

static void Bench() {
    using Clock = std::chrono::steady_clock;
    auto memo = std::make_unique<key_hash::Memo>();
    for (size_t size : {16, 32, 64, 96, 128, 192, 256, 480}) {
        for (size_t distinct : {8, 64, 200}) {
            std::vector<std::vector<uint8_t>> blobs(distinct, std::vector<uint8_t>(size));
            for (auto& b : blobs) for (int k = 0; k < 4; ++k) b[g_rng() % size] = static_cast<uint8_t>(g_rng());
            std::vector<uint16_t> order(4096);
            for (auto& o : order) o = static_cast<uint16_t>(g_rng() % distinct);
            uint64_t sum = 0;
            double ns[2];
            for (int way = 0; way < 2; ++way) {
                for (int warm = 1; warm >= 0; --warm) {
                    const auto start = Clock::now();
                    for (int round = 0; round < 50; ++round) {
                        for (uint16_t o : order) {
                            // The next blob waits for the last hash, as the game's look-up does.
                            const uint8_t* p = blobs[o].data() + (sum & 0);
                            sum += way ? memo->Hash(p, size) : key_hash::Fnv1a(p, size);
                        }
                    }
                    ns[way] = std::chrono::duration<double, std::nano>(Clock::now() - start).count() / (50 * order.size());
                }
            }
            std::printf("%3zu bytes, %3zu blobs: FNV %6.1f ns, kept %5.1f ns (%llx)\n", size, distinct, ns[0], ns[1],
                        static_cast<unsigned long long>(sum & 0xf));
        }
    }
}

int main(int argc, char**) {
    TestSameAsFnv();
    if (argc > 1) Bench();
}
