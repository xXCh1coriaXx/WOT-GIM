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

void Load(const wchar_t* folder);
const Blob& Get(Id id);

template <typename Method, typename Shader>
HRESULT Create(ID3D11Device* device, Method method, Id id, const void* builtin, SIZE_T size, Shader** output) {
    const Blob& blob = Get(id);
    if (blob.data) {
        HRESULT hr = (device->*method)(blob.data, blob.size, nullptr, output);
        if (SUCCEEDED(hr)) {
            ProxyLog(0, "Shader override %s accepted", blob.name);
            return hr;
        }
        ProxyLog(0, "Shader override %s rejected (0x%08lx), using built-in", blob.name, hr);
    }
    return (device->*method)(builtin, size, nullptr, output);
}

}  // namespace shader_override

// Bind the exported name to the exact array used for fallback.
#define CREATE_PROXY_SHADER(device, method, symbol, output) \
    shader_override::Create(device, &ID3D11Device::method, shader_override::Id::symbol, symbol, sizeof(symbol), output)
