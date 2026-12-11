// EU ssao/ao stage 3. Keep the four stock horizons, tap offsets and temporal rotation.
// Depth precision matters most at short offsets, where a small Z error changes the angle most.
cbuffer Globals : register(b0) {
    float2 radius : packoffset(c1);
    float strength : packoffset(c2);
    bool halfRes : packoffset(c3);
    float sampleIndex : packoffset(c3.y);
};
cbuffer PerFrame : register(b1) { float2 scale : packoffset(c8); };
cbuffer PerScreen : register(b2) { float4 screen; };
cbuffer PerView : register(b3) {
    float projection : packoffset(c28);
    float4 corners[2] : packoffset(c40);
    float farPlane : packoffset(c70);
};
SamplerState pointClamp : register(s0);
SamplerState depthSampler : register(s1);
SamplerState noiseSampler : register(s2);
Texture2D<float> lowDepth : register(t0);
Texture2D<float4> noiseMap : register(t1);
Texture2D<float> exactDepth : register(t2);

float3 positionAt(float2 uv, float z)
{
    // A uniform span lets the compiler hoist the division out of all 16 taps.
    float2 span = (corners[1].zw - corners[0].xy) / scale;
    return float3(corners[0].xy + uv * span, farPlane) * z;
}

float3 localPosition(float2 uv)
{
    return positionAt(uv, abs(exactDepth.SampleLevel(pointClamp, uv, halfRes ? 1 : 0)));
}

float3 tangent(float3 center, float2 uv, float2 offset)
{
    float3 a = localPosition(uv + offset) - center;
    float3 b = center - localPosition(uv - offset);
    return dot(a,a) < dot(b,b) ? a : b;
}

float horizon(float2 direction, float jitter, float stepPixels, float2 uv,
              float3 center, float3 dx, float3 dy, float invRadius2, bool zoom)
{
    float2 dir = direction * screen.zw;
    float2 stride = dir * stepPixels;
    float2 start = uv + round(jitter * stride * screen.xy) * screen.zw;
    stride = round(stride * screen.xy) * screen.zw;
    float3 slope = stride.x * dx + stride.y * dy;
    // The stock tangent bias is tan(3 degrees).
    float t = 0.0524077788 - slope.z * rsqrt(max(dot(slope.xy, slope.xy), 1e-20));
    float high = t * rsqrt(1 + t * t);
    float ao = 0;
    [unroll] for (int i = 0; i < 4; ++i)
    {
        float2 at = i == 0 ? uv + round((dir + jitter * stride) * screen.xy) * screen.zw : start + i * stride;
        float z;
        [branch] if (zoom && i < 2) z = exactDepth.SampleLevel(depthSampler, at, 0);
        // A small outward bias reduces false occlusion from R16F depth rounding.
        else z = lowDepth.SampleLevel(depthSampler, at, 0) * 1.00012;
        float3 delta = positionAt(at, z) - center;
        float d2 = dot(delta, delta);
        // sin(elevation) directly from the squared distance used for falloff.
        float angle = -delta.z * rsqrt(max(d2, 1e-20));
        float falloff = saturate(1 - d2 * invRadius2);
        ao += falloff * max(angle - high, 0);
        if (falloff > 0) high = max(high, angle);
    }
    return ao;
}

float4 main(float4 pos : SV_Position, float3 unused : TEXCOORD0, float2 tex : TEXCOORD1) : SV_Target
{
    float pixels = radius.x * screen.x * scale.x;
    if (pixels < 1) return float4(1, 1, 0, 0);
    float2 uv = saturate(tex) * scale;
    float3 center = localPosition(uv);
    float3 dx = tangent(center, uv, float2(screen.z, 0));
    float3 dy = tangent(center, uv, float2(0, screen.w)) * (screen.z * screen.y);
    float r = max(center.z * (radius.x / projection), radius.y);
    float3 noise = noiseMap.SampleLevel(noiseSampler, uv * screen.xy / 3, 0).xyz;
    float jitter = saturate(noise.z * 0.9 + 0.1);
    float parity = frac((pos.x + pos.y) * 0.5) > 0 ? 1 : 0;
    float2 rot = parity == sampleIndex ? float2(0.707106, 0.707106) : float2(1, 0);
    float2 a = float2(noise.x * rot.x - noise.y * rot.y, dot(rot.yx, noise.xy));
    float2 b = float2(-a.y, a.x);
    bool zoom = abs(corners[0].y) < 0.4 * farPlane;
    float invRadius2 = rcp(r * r);
    float ao = horizon(b, jitter, pixels * 0.2, uv, center, dx, dy, invRadius2, zoom)
             + horizon(a, jitter, pixels * 0.2, uv, center, dx, dy, invRadius2, zoom)
             + horizon(-b, jitter, pixels * 0.2, uv, center, dx, dy, invRadius2, zoom)
             + horizon(-a, jitter, pixels * 0.2, uv, center, dx, dy, invRadius2, zoom);
    return float4(1 - ao * 0.25 / (strength * 1.8), 1, 0, 0);
}
