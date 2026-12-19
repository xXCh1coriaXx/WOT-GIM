// SSR v2.5 pixel-projected reflections for the water plane (cs_5_0, half-res SSR grid), one dispatch.
// Water pixels record the water height for the next frame. Every solid pixel above the plane is mirrored across
// it, projected, and InterlockedMin's asuint(view depth of the mirrored point) into `nearest` (positive floats
// order like uints), so the closest mirrored surface wins. The trace rebuilds the mirrored point on its own ray
// from that depth. 0xFFFFFFFF = nothing projected. No size limit.
cbuffer PerFrame : register(b1) {
    float2 jitter : packoffset(c3);
};
cbuffer PerScreen : register(b2) { float4 screen; };  // xy = the half-res grid size (= depth size)
cbuffer PerView : register(b3) {
    row_major float4x4 view : packoffset(c0);
    row_major float4x4 projection : packoffset(c28);
    row_major float4x4 worldDirs : packoffset(c36);
    float3 camera : packoffset(c65);
    float farPlane : packoffset(c70);
};
Texture2D<float> depth : register(t0);
Texture2D<uint> levelIn : register(t1);  // 1x1: asuint(waterY + 4096) from the last frame, 0 = no water seen
RWTexture2D<uint> nearest : register(u0);
RWTexture2D<uint> levelOut : register(u1);

static const float kLevelBias = 4096.0;

float3 worldRay(float2 uv)
{
    uv -= jitter;
    return lerp(lerp(worldDirs[0].xyz, worldDirs[1].xyz, uv.y), lerp(worldDirs[2].xyz, worldDirs[3].xyz, uv.y), uv.x);
}

[numthreads(8, 8, 1)]
void project(uint3 id : SV_DispatchThreadID)
{
    const uint2 size = uint2(screen.xy);
    if (any(id.xy >= size)) return;
    const float z = depth.Load(int3(id.xy, 0));
    const float3 ray = worldRay((id.xy + 0.5) * screen.zw);
    [branch] if (z < 0)
    {
        if ((id.x & 15) == 0 && (id.y & 15) == 0)
            InterlockedMax(levelOut[uint2(0, 0)], asuint(camera.y + ray.y * (-z * farPlane) + kLevelBias));
        return;
    }
    const uint key = levelIn.Load(int3(0, 0, 0));
    if (key == 0 || z >= 0.9999) return;
    const float level = asfloat(key) - kLevelBias;
    float3 world = camera + ray * (z * farPlane);
    if (world.y <= level + 0.02) return;
    world.y = 2 * level - world.y;
    const float3 v = mul(float4(world, 1), view).xyz;
    if (v.z <= 0.1) return;
    const float2 uv = v.xy * float2(projection[0].x, -projection[1].y) * 0.5 / v.z + 0.5 + jitter;
    if (any(uv < 0) || any(uv >= 1)) return;
    InterlockedMin(nearest[uint2(uv * size)], asuint(v.z));
}
