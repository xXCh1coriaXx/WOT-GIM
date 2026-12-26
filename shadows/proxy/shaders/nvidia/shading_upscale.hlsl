// auxiliary/bilateral_upsample #27 (the half-size shading of corners and contact shadows, brought to full size by depth),
// with each block of four half-size pixels read by one gather per channel. See shading_upscale.cpp.
cbuffer PerPass : register(b0) { float2 shadingScale : packoffset(c2); };
cbuffer PerScreen : register(b1) { float2 depthScale : packoffset(c8); };
cbuffer Blur : register(b2) { float4 targetSize; };  // zw = 1 / size
SamplerState depthPoint : register(s0);
SamplerState shadingPoint : register(s1);
Texture2D<float3> shading : register(t0);
Texture2D<float> depth : register(t1);
Texture2D<float> halfDepth : register(t2);  // ours: t1 from its second mip on

float4 main(float4 position : SV_Position, float3 unused : TEXCOORD0, float2 screen : TEXCOORD1) : SV_Target {
    float2 uv = saturate(screen);
    float here = abs(depth.SampleLevel(depthPoint, uv * depthScale, 0));
    float4 around, x, y, z;  // up left, up right, down left, down right
    [branch] if (all(shadingScale == 1) && all(depthScale == 1)) {
        around = halfDepth.GatherRed(depthPoint, uv).wzxy;
        x = shading.GatherRed(shadingPoint, uv).wzxy;
        y = shading.GatherGreen(shadingPoint, uv).wzxy;
        z = shading.GatherBlue(shadingPoint, uv).wzxy;
    } else {
        [unroll] for (int i = 0; i < 4; ++i) {
            float2 at = saturate(screen + targetSize.zw * float2(i & 1 ? 1 : -1, i & 2 ? 1 : -1));
            around[i] = depth.SampleLevel(depthPoint, at * depthScale, 1);
            float3 s = shading.SampleLevel(shadingPoint, at * shadingScale, 0);
            x[i] = s.x;
            y[i] = s.y;
            z[i] = s.z;
        }
    }
    // The order of the game's sums, so that they round the same.
    float4 weight = 1 / (abs(here - abs(around)) + 1e-7);
    return float4(float3(dot(weight * x, 1), dot(weight * y, 1), dot(weight * z, 1)) / dot(weight, 1), sqrt(min(here * 4, 1)));
}
