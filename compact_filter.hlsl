// Shader-level reference for the filter injected by shadow_kernel.py.
// The EU effect supplies receiver coordinates, cascade transforms, and tile bounds.

Texture2D<float> ShadowAtlas : register(t2);
SamplerComparisonState ShadowComparison : register(s1);

struct ReceiverDerivatives
{
    float3 dx;
    float3 dy;
    bool usable;
};

ReceiverDerivatives MeasureReceiver(float3 viewRay, float cameraDepth, float farPlane)
{
    // Measure before discard and before neighboring pixels can choose different cascades.
    float4 positionDepth = float4(viewRay * cameraDepth, cameraDepth);
    float4 dx = ddx(positionDepth);
    float4 dy = ddy(positionDepth);

    ReceiverDerivatives result;
    result.dx = dx.xyz;
    result.dy = dy.xyz;
    result.usable = cameraDepth > 0.0 && cameraDepth < farPlane
        && max(abs(dx.w), abs(dy.w)) <= 0.025 * cameraDepth;
    return result;
}

float3 ProjectReceiverPlane(ReceiverDerivatives receiver, float3x3 cascade, float2 kernelSize)
{
    float3 x = mul(receiver.dx, cascade);
    float3 y = mul(receiver.dy, cascade);
    float xUV = max(abs(x.x), abs(x.y));
    float yUV = max(abs(y.x), abs(y.y));
    float3 normal = cross(x, y);
    if (!receiver.usable || !(abs(normal.z) > 0.01 * xUV * yUV))
        return 0.0;

    float2 slope = -normal.xy / normal.z;
    float cap = 0.35 * max(abs(x.z), abs(y.z))
        * min(1.0, max(abs(kernelSize.x), abs(kernelSize.y)) / max(xUV, yUV));
    if (!all(abs(slope) < 1e8) || !(cap < 1.0))
        return 0.0;
    return float3(slope, cap);
}

float CompareCenter(float3 receiver, float4 tileBounds)
{
    float2 boundedUV = clamp(receiver.xy, tileBounds.xy, tileBounds.zw);
    return ShadowAtlas.SampleCmpLevelZero(ShadowComparison, boundedUV, receiver.z);
}

float CompareOffset(float3 receiver, float2 uv, float4 tileBounds, float3 plane)
{
    float2 boundedUV = clamp(uv, tileBounds.xy, tileBounds.zw);
    float adjustment = clamp(dot(plane.xy, boundedUV - receiver.xy), -plane.z, plane.z);
    return ShadowAtlas.SampleCmpLevelZero(ShadowComparison, boundedUV, receiver.z + adjustment);
}

float PreserveCenter(float visibility, float center)
{
    return min(visibility, 0.4 + 0.6 * center);
}

float CompactShadow3(float3 receiver, float2 kernelSize, float4 tileBounds, float3 plane)
{
    const float2 offset = float2(0.459619408, 0.459619408);
    float center = CompareCenter(receiver, tileBounds);
    float visibility = center + center;
    visibility += CompareOffset(receiver, mad(kernelSize, offset, receiver.xy), tileBounds, plane);
    visibility += CompareOffset(receiver, mad(kernelSize, -offset, receiver.xy), tileBounds, plane);
    return PreserveCenter(visibility * 0.25, center);
}

float CompactShadow9(float3 receiver, float2 kernelSize, float4 tileBounds, float3 plane)
{
    static const float a = 0.970073509;
    static const float b = 0.401817604;
    static const float2 ring[8] = {
        float2( a,  b),
        float2( b,  a),
        float2(-b,  a),
        float2(-a,  b),
        float2(-a, -b),
        float2(-b, -a),
        float2( b, -a),
        float2( a, -b),
    };
    float center = CompareCenter(receiver, tileBounds);
    float visibility = center + center;
    [unroll]
    for (int i = 0; i < 8; ++i)
    {
        float2 uv = mad(kernelSize, ring[i], receiver.xy);
        visibility += CompareOffset(receiver, uv, tileBounds, plane);
    }
    return PreserveCenter(0.1 * visibility, center);
}
