#pragma once
#include <d3d11.h>
#include <cstring>

// One write-only staging buffer accounts for almost all observed Map stalls.
// Keep a byte-exact CPU image through partial writes. GPU writes invalidate it.
class StagingUpload {
    static constexpr UINT bytes = 32768;
    ID3D11Buffer* target = nullptr;
    ID3D11Buffer* scratch = nullptr;
    ID3D11Buffer* readback = nullptr;
    void* upload = nullptr;
    bool valid = false;
    LONG waits = 0;
    LONG stale = 0;
    alignas(16) BYTE image[bytes];

    bool prepare(ID3D11DeviceContext* ctx, ID3D11Resource* resource) {
        if (!eligible(resource)) return false;
        auto buffer = static_cast<ID3D11Buffer*>(resource);
        if (!scratch) {
            ID3D11Device* device = nullptr;
            ctx->GetDevice(&device);
            D3D11_BUFFER_DESC temp = {};
            temp.ByteWidth = bytes;
            temp.Usage = D3D11_USAGE_STAGING;
            temp.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
            HRESULT hr = device->CreateBuffer(&temp, nullptr, &readback);
            if (SUCCEEDED(hr)) {
                temp.Usage = D3D11_USAGE_DYNAMIC;
                temp.BindFlags = D3D11_BIND_VERTEX_BUFFER;
                temp.CPUAccessFlags = D3D11_CPU_ACCESS_WRITE;
                hr = device->CreateBuffer(&temp, nullptr, &scratch);
                if (FAILED(hr)) {
                    readback->Release();
                    readback = nullptr;
                }
            }
            device->Release();
            if (FAILED(hr)) return false;
        }
        buffer->AddRef();
        if (target) target->Release();
        target = buffer;
        valid = false;
        return true;
    }

public:
    StagingUpload() = default;
    StagingUpload(const StagingUpload&) = delete;
    StagingUpload& operator=(const StagingUpload&) = delete;
    ~StagingUpload() {
        if (target) target->Release();
        if (scratch) scratch->Release();
        if (readback) readback->Release();
    }

    // The only kind of buffer that is ever redirected.
    static bool eligible(ID3D11Resource* resource) {
        D3D11_RESOURCE_DIMENSION kind;
        resource->GetType(&kind);
        if (kind != D3D11_RESOURCE_DIMENSION_BUFFER) return false;
        D3D11_BUFFER_DESC desc;
        static_cast<ID3D11Buffer*>(resource)->GetDesc(&desc);
        return desc.ByteWidth == bytes && desc.Usage == D3D11_USAGE_STAGING && !desc.BindFlags &&
               desc.CPUAccessFlags == D3D11_CPU_ACCESS_WRITE && !desc.MiscFlags;
    }

    LONG readbacks() const { return waits; }
    LONG mismatches() const { return stale; }

    void invalidate(ID3D11Resource* dst = nullptr) {
        if (!dst || dst == target) valid = false;
    }

    // verify: read the buffer back even when the image should be exact, and count the times it was not. Slow.
    bool begin(ID3D11DeviceContext* ctx, ID3D11Resource* resource, D3D11_MAPPED_SUBRESOURCE* mapped, bool verify) {
        if (upload || !resource || (resource != target && !prepare(ctx, resource))) return false;
        D3D11_MAPPED_SUBRESOURCE m = {};
        if (!valid || verify) {
            ctx->CopyResource(readback, target);
            if (FAILED(ctx->Map(readback, 0, D3D11_MAP_READ, 0, &m))) return false;
            if (valid && memcmp(image, m.pData, bytes)) ++stale;
            memcpy(image, m.pData, bytes);
            ctx->Unmap(readback, 0);
            ++waits;
            valid = true;
        }
        if (FAILED(ctx->Map(scratch, 0, D3D11_MAP_WRITE_DISCARD, 0, &m))) return false;
        upload = m.pData;
        *mapped = {image, bytes, bytes};
        return true;
    }

    bool finish(ID3D11DeviceContext* ctx, ID3D11Resource* dst) {
        if (!upload || dst != target) return false;
        memcpy(upload, image, bytes);
        ctx->Unmap(scratch, 0);
        ctx->CopyResource(target, scratch);
        upload = nullptr;
        return true;
    }
};
