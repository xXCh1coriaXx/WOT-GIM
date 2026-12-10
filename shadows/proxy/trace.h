#pragma once

// Diagnostics-only frame tracer (ini Trace=1). It never changes rendering:
// it fingerprints pixel and vertex shaders and, after F10, logs the next TraceDraws
// immediate-context draws with their bound state, dumps each pixel shader's
// constant buffers once, and dumps the render targets of passes that read a
// depth texture (shadow receivers, lighting) plus the depth textures they read.
// GPU timestamps are collected only during the capture.
// Output: <win64>\shadow_trace\cap_<time>\ (see shadows/trace_analyze.py).

#include <d3d11.h>
#include <stdint.h>

void TraceInit(HMODULE selfModule, const wchar_t* iniPath);
bool TraceEnabled();
void TraceOnCreatePixelShader(const void* bytecode, SIZE_T length, ID3D11PixelShader* shader);
void TraceOnCreateVertexShader(const void* bytecode, SIZE_T length, ID3D11VertexShader* shader);
uint64_t ShaderBytecodeHash(const void* bytecode, SIZE_T length);  // FNV-1a 64
void TracePoll();
// Returns true when the caller must run TraceAfterDraw after submitting this draw.
bool TraceOnDraw(ID3D11DeviceContext* context, bool immediate, const char* kind, UINT count);
void TraceAfterDraw(ID3D11DeviceContext* context);
void TraceOnRenderTargetsChange(ID3D11DeviceContext* context, bool immediate);
void TraceOnContextBoundary(ID3D11DeviceContext* context);
void TraceOnContextDestroy(ID3D11DeviceContext* context);
void TraceOnExecuteCommandList(ID3D11DeviceContext* context);
