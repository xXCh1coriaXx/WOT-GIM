#include "shader_override.h"

#include <dxgi.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

namespace shader_override {

struct VendorShader {
    UINT vendor;
    const char* brand;
    Id main;
    Code code;
};
#include "vendor_shaders.h"  // made by build_proxy.py from shaders/nvidia and shaders/amd

Blob::~Blob() { free(data); }

namespace {

constexpr GUID kIID_IDXGIDevice = {0x54ec77fa, 0x1377, 0x44e6, {0x8c, 0x32, 0x88, 0xfd, 0x5f, 0x44, 0xc8, 0x4c}};

Blob entries[] = {
#define SHADER(symbol) {#symbol, nullptr, 0},
#include "shader_symbols.inc"
#undef SHADER
};

void Read(Blob& entry, const wchar_t* folder) {
    wchar_t path[MAX_PATH];
    if (_snwprintf_s(path, MAX_PATH, _TRUNCATE, L"%ls\\%hs.dxbc", folder, entry.name) < 0) {
        ProxyLog(0, "Shader override %s path too long, using built-in", entry.name);
        return;
    }
    HANDLE file = CreateFileW(path, GENERIC_READ, FILE_SHARE_READ, nullptr, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (file == INVALID_HANDLE_VALUE) {
        ProxyLog(0, "Shader override %s missing or unreadable, using built-in", entry.name);
        return;
    }
    LARGE_INTEGER size = {};
    DWORD count = 0;
    unsigned char* bytes = nullptr;
    if (GetFileSizeEx(file, &size) && size.QuadPart >= 32 && size.QuadPart <= 4 * 1024 * 1024) {
        bytes = static_cast<unsigned char*>(malloc(size.LowPart));
        if (bytes && !ReadFile(file, bytes, size.LowPart, &count, nullptr)) count = 0;
    }
    CloseHandle(file);
    // Check the DXBC container length before handing bytecode to D3D11.
    DWORD declared = 0;
    if (count >= 32) memcpy(&declared, bytes + 24, sizeof(declared));
    if (count < 32 || count != size.LowPart || declared != count || memcmp(bytes, "DXBC", 4)) {
        free(bytes);
        ProxyLog(0, "Shader override %s damaged, using built-in", entry.name);
        return;
    }
    entry.data = bytes;
    entry.size = count;
    // FNV-1a 64, as in the Frame Inspector.
    unsigned long long hash = 0xcbf29ce484222325ull;
    for (DWORD i = 0; i < count; ++i) hash = (hash ^ bytes[i]) * 0x100000001b3ull;
    ProxyLog(0, "Shader override %s loaded hash=%016llx", entry.name, hash);
}

}  // namespace

// Called only by the proxy's InitOnce callback. Shader creation never reopens files.
void Load(const wchar_t* folder) {
    for (auto& entry : entries) Read(entry, folder);
}

UINT CardVendor(ID3D11Device* device) {
    IDXGIDevice* dxgi = nullptr;
    IDXGIAdapter* adapter = nullptr;
    DXGI_ADAPTER_DESC desc = {};
    const bool found = SUCCEEDED(device->QueryInterface(kIID_IDXGIDevice, reinterpret_cast<void**>(&dxgi))) &&
                       SUCCEEDED(dxgi->GetAdapter(&adapter)) && SUCCEEDED(adapter->GetDesc(&desc));
    SafeRelease(adapter);
    SafeRelease(dxgi);
    return found ? desc.VendorId : 0;
}

Code ForCard(ID3D11Device* device, const Code& main) {
    for (const VendorShader& v : kVendorShaders) {
        if (!v.code.data || v.main != main.id || v.vendor != CardVendor(device)) continue;
        ProxyLog(1, "Shader %s: %s version", Get(main.id).name, v.brand);
        return v.code;
    }
    return main;
}

const Blob& Get(Id id) {
    return entries[static_cast<unsigned>(id)];
}

}  // namespace shader_override
