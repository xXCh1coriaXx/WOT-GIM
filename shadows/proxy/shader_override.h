#pragma once

#include "config.h"
#include <d3d11.h>

template <typename T>
void SafeRelease(T*& p) {
    if (p) {
        p->Release();
        p = nullptr;
    }
}

namespace shader_override {

enum class Id {
#define SHADER(symbol) symbol,
#include "shader_symbols.inc"
#undef SHADER
};

struct Blob {
    const char* name;
    unsigned char* data;
    DWORD size;
    ~Blob();
};

struct Code {
    Id id;
    const void* data;
    SIZE_T size;
};

constexpr UINT kNvidia = 0x10de;
constexpr UINT kAmd = 0x1002;
constexpr UINT kIntel = 0x8086;
UINT CardVendor(ID3D11Device* device);  // PCI vendor ID, 0 if unknown
Code ForCard(ID3D11Device* device, const Code& main);  // the version for this card's brand, or main itself (shaders/README.md)

void Load(const wchar_t* folder);
const Blob& Get(Id id);

template <typename Method, typename Shader>
HRESULT Create(ID3D11Device* device, Method method, const Code& main, Shader** output) {
    const Code code = ForCard(device, main);
    const Blob& blob = Get(code.id);
    if (blob.data) {
        HRESULT hr = (device->*method)(blob.data, blob.size, nullptr, output);
        if (SUCCEEDED(hr)) {
            ProxyLog(0, "Shader override %s accepted", blob.name);
            return hr;
        }
        ProxyLog(0, "Shader override %s rejected (0x%08lx), using built-in", blob.name, hr);
    }
    HRESULT hr = (device->*method)(code.data, code.size, nullptr, output);
    if (FAILED(hr) && code.id != main.id) {
        ProxyLog(0, "Shader %s rejected (0x%08lx), using the main version", blob.name, hr);
        hr = (device->*method)(main.data, main.size, nullptr, output);
    }
    return hr;
}

}  // namespace shader_override

// Bind the exported name to the exact array used for fallback.
#define PROXY_SHADER(symbol) shader_override::Code{shader_override::Id::symbol, symbol, sizeof(symbol)}
#define CREATE_PROXY_SHADER(device, method, symbol, output) \
    shader_override::Create(device, &ID3D11Device::method, PROXY_SHADER(symbol), output)
