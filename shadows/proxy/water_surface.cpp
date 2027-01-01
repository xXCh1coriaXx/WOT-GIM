#include "water_surface.h"

#include <stdlib.h>

#include "config.h"
#include "water_surface_dxbc.h"

namespace water_surface {
namespace {

const uint64_t kStock[] = {
#define WATER_SURFACE(hash, switches) hash##ull,
#include "water_surface_variants.h"
#undef WATER_SURFACE
};
constexpr int kCount = static_cast<int>(sizeof(kStock) / sizeof(kStock[0]));
static_assert(sizeof(kWaterSurfaceOffsets) / sizeof(kWaterSurfaceOffsets[0]) == kCount + 1, "one blob per stock shader");
static_assert(sizeof(kWaterWakesOffsets) == sizeof(kWaterSurfaceOffsets), "one blob per stock shader");

unsigned char* g_blobs = nullptr;

// Each set of blobs, with and without the new wakes, is one LZMS stream (96 near-identical shaders: 2.9 MB down to
// about 50 KB). Only the set in use is unpacked.
BOOL CALLBACK Unpack(PINIT_ONCE, PVOID, PVOID*) {
    using CreateFn = BOOL(WINAPI*)(DWORD, void*, void**);
    using DecompressFn = BOOL(WINAPI*)(void*, const void*, SIZE_T, void*, SIZE_T, SIZE_T*);
    using CloseFn = BOOL(WINAPI*)(void*);
    constexpr DWORD kLzms = 5;  // COMPRESS_ALGORITHM_LZMS
    const bool wakes = GetProxyConfig().waterWakes;
    const SIZE_T size = (wakes ? kWaterWakesOffsets : kWaterSurfaceOffsets)[kCount];
    const void* packed = wakes ? kWaterWakesPacked : kWaterSurfacePacked;
    const SIZE_T packedSize = wakes ? sizeof(kWaterWakesPacked) : sizeof(kWaterSurfacePacked);
    HMODULE cabinet = LoadLibraryExW(L"cabinet.dll", nullptr, LOAD_LIBRARY_SEARCH_SYSTEM32);
    if (cabinet) {
        const auto create = reinterpret_cast<CreateFn>(reinterpret_cast<void*>(GetProcAddress(cabinet, "CreateDecompressor")));
        const auto unpack = reinterpret_cast<DecompressFn>(reinterpret_cast<void*>(GetProcAddress(cabinet, "Decompress")));
        const auto close = reinterpret_cast<CloseFn>(reinterpret_cast<void*>(GetProcAddress(cabinet, "CloseDecompressor")));
        void* handle = nullptr;
        if (create && unpack && close && create(kLzms, nullptr, &handle)) {
            auto* out = static_cast<unsigned char*>(malloc(size));
            SIZE_T written = 0;
            if (out && unpack(handle, packed, packedSize, out, size, &written) && written == size) {
                g_blobs = out;
            } else {
                free(out);
            }
            close(handle);
        }
        FreeLibrary(cabinet);
    }
    if (!g_blobs) ProxyLog(0, "Water surface off, keeping the game's water: could not unpack the shaders");
    return TRUE;
}

}  // namespace

bool Replace(ID3D11Device* device, uint64_t hash, ID3D11PixelShader** shader) {
    int i = 0;
    while (i < kCount && kStock[i] != hash) ++i;
    if (i == kCount) return false;
    static INIT_ONCE once = INIT_ONCE_STATIC_INIT;
    InitOnceExecuteOnce(&once, Unpack, nullptr, nullptr);
    if (!g_blobs) return false;
    ID3D11PixelShader* ours = nullptr;
    const bool wakes = GetProxyConfig().waterWakes;
    const unsigned int* offsets = wakes ? kWaterWakesOffsets : kWaterSurfaceOffsets;
    const uint32_t start = offsets[i];
    if (FAILED(device->CreatePixelShader(g_blobs + start, offsets[i + 1] - start, nullptr, &ours))) {
        ProxyLog(0, "Water surface %016llx failed, keeping the game's shader", static_cast<unsigned long long>(hash));
        return false;
    }
    (*shader)->Release();
    *shader = ours;
    ProxyLog(2, "Water surface %016llx replaced%s", static_cast<unsigned long long>(hash), wakes ? ", new wakes" : "");
    return true;
}

}  // namespace water_surface
