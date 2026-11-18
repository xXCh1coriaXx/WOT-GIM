// Shader-level reference for the filter injected by shadow_kernel.py.
// The EU effect supplies the receiver depth, tile bounds, and UV footprint.

Texture2D<float> ShadowAtlas : register(t2);
SamplerComparisonState ShadowComparison : register(s1);

float CompareShadow(float2 uv, float receiverDepth, float4 tileBounds)
{
    float2 boundedUV = clamp(uv, tileBounds.xy, tileBounds.zw);
    return ShadowAtlas.SampleCmpLevelZero(ShadowComparison, boundedUV, receiverDepth);
}

float CompactShadow3(float3 receiver, float2 kernelSize, float4 tileBounds)
{
    static const float2 taps[3] = {
        float2( 0.000000000,  0.650000000),
        float2(-0.562916512, -0.325000000),
        float2( 0.562916512, -0.325000000),
    };
    float visibility = CompareShadow(mad(kernelSize, taps[0], receiver.xy), receiver.z, tileBounds);
    [unroll]
    for (int i = 1; i < 3; ++i)
    {
        visibility += CompareShadow(mad(kernelSize, taps[i], receiver.xy), receiver.z, tileBounds);
    }
    return visibility * (1.0 / 3.0);
}

float CompactShadow9(float3 receiver, float2 kernelSize, float4 tileBounds)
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
    float center = CompareShadow(receiver.xy, receiver.z, tileBounds);
    float visibility = center + center;
    [unroll]
    for (int i = 0; i < 8; ++i)
    {
        visibility += CompareShadow(mad(kernelSize, ring[i], receiver.xy), receiver.z, tileBounds);
    }
    return 0.1 * visibility;
}
