// gpu_particles/resolve_oit #4 (blending smoke and dust over the screen), which leaves pixels without any alone.
// The blend is colour * (1 - alpha) + screen * alpha: no particles means alpha 1, so the screen stays as it is.
cbuffer Globals : register(b0) { float2 screenScale : packoffset(c8); };
cbuffer PerPass : register(b1) { float4 halfSize; };  // zw = 1 / size
SamplerState pointClamp : register(s0);
SamplerState linearClamp : register(s1);
Texture2D gbuffer : register(t0);
Texture2D<float> depth : register(t1);
Texture2D<float3> colour : register(t2);
Texture2D<float2> weight : register(t3);
Texture2D<uint> edges : register(t4);

float Depth(float2 uv) { return abs(depth.SampleLevel(pointClamp, uv, 0)); }

bool Edge(float2 uv) {
    [branch] if (!edges.Load(int3(int2(uv * halfSize.xy), 0))) return false;
    float z = Depth(uv);
    float mark = ceil(gbuffer.SampleLevel(pointClamp, uv, 0).w * 255);
    int kind = int(mark) & 7;
    float limit = z * (kind == 5 ? 0.005 : kind == 4 ? 0.05 : z < 0.01 ? 0.25 : 0.5);
    float2 d = (kind == 5 || kind == 4 ? 0.5 : 0.25) * halfSize.zw;
    bool edge = false;
    [unroll] for (int y = -1; y <= 1; ++y)
        [unroll] for (int x = -1; x <= 1; ++x)
            if (x || y) edge = edge || limit < abs(z - Depth(uv + d * float2(x, y)));
    return edge;
}

float4 main(float4 position : SV_Position, float2 screen : TEXCOORD0) : SV_Target {
    float2 uv = saturate(screen) * screenScale;
    float2 fine = weight.SampleLevel(linearClamp, uv, 0), coarse = weight.SampleLevel(linearClamp, uv, 1);
    if (fine.x == 0 && coarse.x == 0) discard;
    float3 sum = colour.SampleLevel(linearClamp, uv, 0);
    [branch] if (!Edge(uv)) {
        fine += coarse;
        sum += colour.SampleLevel(linearClamp, uv, 1);
    }
    return float4(sum / max(fine.y, 0.001), min(exp2(fine.x * -1.442695), 1));
}
