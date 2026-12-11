// EU ssr.10 #8. Water has signed depth in its own R32F target. Preserve its
// sign for material selection and the stock history UV, depth and confidence layout.
cbuffer Globals : register(b0) {
    float2 depthScale : packoffset(c2);
    float4 params : packoffset(c5);
};
cbuffer PerFrame : register(b1) {
    float2 jitter : packoffset(c3);
    float2 scale : packoffset(c8);
};
cbuffer PerScreen : register(b2) { float4 screen; };
cbuffer PerView : register(b3) {
    row_major float4x4 view : packoffset(c0);
    row_major float4x4 previous : packoffset(c20);
    row_major float4x4 projection : packoffset(c28);
    row_major float4x4 worldDirs : packoffset(c36);
    row_major float4x4 viewDirs : packoffset(c40);
    float3 camera : packoffset(c65);
    float farPlane : packoffset(c70);
};
SamplerState pointClamp : register(s0);
SamplerState depthSampler : register(s1);
Texture2D<float> depth : register(t0);
Texture2D<float4> surface : register(t1);
Texture2D<float4> normals : register(t2);

float3 worldRay(float2 uv)
{
    uv -= jitter;
    return lerp(lerp(worldDirs[0].xyz, worldDirs[1].xyz, uv.y),
                lerp(worldDirs[2].xyz, worldDirs[3].xyz, uv.y), uv.x);
}

float distanceToSurface(float2 uv, float3 origin, out float z)
{
    z = abs(depth.SampleLevel(depthSampler, saturate(uv) * scale, 0));
    // View-space corners form an axis-aligned rectangle on the far plane.
    float2 xy = lerp(viewDirs[0].xy, viewDirs[1].zw, uv);
    float3 delta = origin - float3(xy, farPlane) * z;
    float d2 = dot(delta, delta);
    return d2 * rsqrt(max(d2, 1e-20));
}

float fade(float2 ndc)
{
    // Fade the last few percent on both the hit and the history projection.
    float a = saturate(max(abs(ndc.x), abs(ndc.y)));
    a *= a;
    a *= a;
    a *= a;
    return 1 - a * a;
}

float4 main(float4 position : SV_Position, float3 unused : TEXCOORD0, float2 uv : TEXCOORD1) : SV_Target
{
    float2 tc = saturate(uv) * scale;
    float gloss = surface.SampleLevel(pointClamp, tc, 0).y;
    float3 normal = normalize(normals.SampleLevel(pointClamp, tc, 0).xyz * 2 - 1);
    float z = depth.SampleLevel(depthSampler, saturate(uv) * depthScale, 0);
    if (z < 0) normal = float3(0, 1, 0);
    float3 offset = worldRay(uv) * (abs(z) * farPlane);
    float3 reflected = reflect(normalize(offset), normal);
    float3 dir = normalize(lerp(normal, reflected, z < 0 ? 1 : saturate(gloss * 1.35)));
    float weight = 1 - saturate((saturate(dot(dir, normal)) - 0.7) * 10);
    if (weight < 0.01) return float4(uv, 0, 0);

    float3 origin = mul(float4(camera + offset, 1), view).xyz;
    float3 ray = mul(dir, (float3x3)view);
    float2 proj = float2(projection[0].x, -projection[1].y) * 0.5;
    float3 next = origin + ray;
    float2 delta = next.xy * proj / max(next.z, 1e-5) + 0.5 - uv;
    float2 seed = uv + (dot(delta, delta) == 0 ? 0 : normalize(delta) * screen.zw * 4);
    float sampled;
    float t = distanceToSurface(seed, origin, sampled);
    float3 projectedOrigin = float3(origin.xy * proj, origin.z);
    float3 projectedRay = float3(ray.xy * proj, ray.z);
    float2 hit = 0;
    float rayZ = 0;
    // Project the ray, then use the sampled surface distance as the next estimate.
    [loop] for (int i = 0; i < 16; ++i)
    {
        float3 p = projectedOrigin + projectedRay * t;
        rayZ = p.z;
        float positiveZ = max(p.z, 1e-5);
        float2 projected = p.xy * rsqrt(positiveZ * positiveZ) + 0.5;
        hit = saturate(projected);
        if (any(hit != projected)) break;
        t = distanceToSurface(hit, origin, sampled);
    }
    float hitZ = sampled * farPlane;
    float confidence = (1 - saturate(abs(hitZ - rayZ) / params.z)) * fade(hit * 2 - 1);

    // Reuse the final tap unless the history lookup has a different viewport scale.
    float prevZ = hitZ;
    [branch] if (any(depthScale != scale))
        prevZ = abs(depth.SampleLevel(depthSampler, hit * depthScale, 0)) * farPlane;
    float4 clip = mul(float4(worldRay(hit) * prevZ + camera, 1), previous);
    float2 ndc = clip.xy / max(clip.w, 1e-5);
    float alpha = weight * min(confidence, fade(ndc));
    float3 result = alpha < 0.01 ? float3(uv, farPlane) : float3(saturate(ndc * float2(0.5, -0.5) + 0.5), prevZ);
    return float4(result.xy, result.z / farPlane, alpha);
}
