// Picks the GPU for the offline benches. The default adapter of a hybrid laptop can be its integrated chip.
// BENCH_GPU = part of the adapter name ("RTX 2070", "9070 XT"); unset = the hardware GPU with the most video memory.
#pragma once
#include <windows.h>
#include <dxgi.h>
#include <cstdio>
#include <cstdlib>
#include <cstring>

// The caller releases the adapter. Exits when no GPU matches, so a run never times the wrong one.
inline IDXGIAdapter1* PickBenchAdapter() {
    IDXGIFactory1* factory = nullptr;
    if (FAILED(CreateDXGIFactory1(__uuidof(IDXGIFactory1), reinterpret_cast<void**>(&factory)))) {
        std::fprintf(stderr, "No DXGI factory\n");
        std::exit(2);
    }
    const char* wanted = std::getenv("BENCH_GPU");
    IDXGIAdapter1 *best = nullptr, *adapter = nullptr;
    DXGI_ADAPTER_DESC1 chosen = {};
    for (UINT i = 0; SUCCEEDED(factory->EnumAdapters1(i, &adapter)); ++i) {
        DXGI_ADAPTER_DESC1 desc = {};
        char name[256] = {};
        const bool ok = SUCCEEDED(adapter->GetDesc1(&desc)) && !(desc.Flags & DXGI_ADAPTER_FLAG_SOFTWARE);
        WideCharToMultiByte(CP_UTF8, 0, desc.Description, -1, name, sizeof(name) - 1, nullptr, nullptr);
        if (ok && (!wanted || std::strstr(name, wanted)) &&
            (!best || desc.DedicatedVideoMemory > chosen.DedicatedVideoMemory)) {
            if (best) best->Release();
            best = adapter;
            chosen = desc;
        } else {
            adapter->Release();
        }
    }
    factory->Release();
    if (!best) {
        std::fprintf(stderr, "No hardware GPU matches BENCH_GPU=%s\n", wanted ? wanted : "(unset)");
        std::exit(2);
    }
    std::fprintf(stderr, "GPU: %ls (vendor %04x, device %04x)\n", chosen.Description, chosen.VendorId, chosen.DeviceId);
    return best;
}
