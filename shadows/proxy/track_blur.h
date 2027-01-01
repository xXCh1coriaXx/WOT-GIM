#pragma once

#include "track_mud.h"

// Motion blur for track links, road wheels and the mud on them, and nothing else.
// The game writes no motion for them, so each of their colour draws is repeated into two targets of our own: motion and depth.
// The blur itself runs on the finished picture, after anti-aliasing and upscaling of any kind and before the HUD.
// The camera's movement is left out: only what moves in the world gets blurred.
namespace track_blur {

struct State;

class Pass {
public:
    Pass() = default;
    Pass(const Pass&) = delete;
    Pass& operator=(const Pass&) = delete;

    void RegisterVertexShader(const void* code, SIZE_T size, ID3D11VertexShader* shader);  // any thread
    void Release();

    // The rest runs on the immediate context's thread.
    void BindShader(ID3D11VertexShader* shader) {
        m_kind = track_mud::Kind::None;
        const LONG n = __atomic_load_n(&m_shaderCount, __ATOMIC_ACQUIRE);
        for (LONG i = 0; i < n; ++i) {
            if (m_shaders[i].shader == shader) m_kind = m_shaders[i].kind;
        }
    }
    void AfterDraw(ID3D11DeviceContext* ctx, UINT indexCount, UINT instances, UINT start, INT base, UINT startInstance) {
        if (m_kind != track_mud::Kind::None) AfterDrawSlow(ctx, indexCount, instances, start, base, startInstance);
    }
    // For the mud's own draws, with everything but the shaders and targets still bound. True: draw once more, then call EndMud.
    bool BeginMud(ID3D11DeviceContext* ctx);
    void EndMud(ID3D11DeviceContext* ctx);
    // The game is about to lay its particles over the scene.
    void BeforeParticles(ID3D11DeviceContext* ctx);
    // The game has written the finished picture to the first target.
    void AfterGrading(ID3D11Device* device, ID3D11DeviceContext* ctx);

private:
    void AfterDrawSlow(ID3D11DeviceContext* ctx, UINT indexCount, UINT instances, UINT start, INT base, UINT startInstance);

    static constexpr LONG kMaxShaders = 8;
    struct Shader {
        ID3D11VertexShader* shader;
        track_mud::Kind kind;
    };
    SRWLOCK m_lock = SRWLOCK_INIT;
    volatile LONG m_shaderCount = 0;
    Shader m_shaders[kMaxShaders] = {};

    State* m_state = nullptr;
    track_mud::Kind m_kind = track_mud::Kind::None;
    uint32_t m_gradingMs = 0;  // when the game last wrote a finished picture; 0 = not yet
    uint32_t m_frame = 0;
};

}  // namespace track_blur
