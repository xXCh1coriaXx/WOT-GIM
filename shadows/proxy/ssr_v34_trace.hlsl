// SSR v3.4 Trace (ssr.10 #8 slot): exact bilinear viewDirs fixed-point march (params.y iterations)
// with matte/sky early-out, convergence early-exit, close-miss midpoint refinement, outer-2% edgeFade64,
// and water self-hit rejection for clean water_merge recovery.
cbuffer Globals : register(b0) {
    float2 depthScale : packoffset(c2);
    float4 params : packoffset(c5);
};
cbuffer PerFrame : register(b1) {
    float2 jitter : packoffset(c3);
    float2 scale : packoffset(c8);
};
cbuffer PerScreen : register(b2) {
    float4 screen;  // xy = halfW, halfH; zw = 1/halfW, 1/halfH
};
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

float3 worldRay(float2 uv) {
    uv -= jitter;
    return lerp(lerp(worldDirs[0].xyz, worldDirs[1].xyz, uv.y),
                lerp(worldDirs[2].xyz, worldDirs[3].xyz, uv.y), uv.x);
}

float distanceToSurface(float2 uv, float3 origin, out float z) {
    z = abs(depth.SampleLevel(depthSampler, saturate(uv) * scale, 0));
    float4 vRow = lerp(viewDirs[0], viewDirs[1], uv.y);
    float2 xy = lerp(vRow.xy, vRow.zw, uv.x);
    float3 delta = origin - float3(xy, farPlane) * z;
    float d2 = dot(delta, delta);
    return d2 * rsqrt(max(d2, 1e-20));
}

float edgeFade32(float2 ndc) {
    // 1 - a^32: eliminates stock's ~18% border cutoff while smoothly fading the outer ~3.5% edge.
    float a = saturate(max(abs(ndc.x), abs(ndc.y)));
    a *= a; a *= a; a *= a; a *= a;
    return 1.0 - a * a;
}

float4 main(float4 position : SV_Position, float3 unused : TEXCOORD0, float2 uv : TEXCOORD1) : SV_Target {
    float2 satUV = saturate(uv);
    float z = depth.SampleLevel(depthSampler, satUV * depthScale, 0);
    [branch] if (z >= 0.9999) return float4(uv, 0, 0);

    bool isWater = z < 0;
    float3 normal;
    float k;
    [branch] if (isWater) {
        normal = float3(0, 1, 0);
        k = 1.0;
    } else {
        float2 tc = satUV * scale;
        float gloss = surface.SampleLevel(pointClamp, tc, 0).y;
        // Matte surfaces: weight is identically 0 for gloss <= 0.277; exit immediately.
        [branch] if (gloss <= 0.277) return float4(uv, 0, 0);
        float3 rawN = normals.SampleLevel(pointClamp, tc, 0).xyz * 2.0 - 1.0;
        float nLen2 = dot(rawN, rawN);
        [branch] if (nLen2 < 1e-4) return float4(uv, 0, 0);
        normal = rawN * rsqrt(nLen2);
        k = saturate(gloss * 1.35);
    }

    float3 rayDir = worldRay(uv);
    float rLen2 = dot(rayDir, rayDir);
    [branch] if (rLen2 < 1e-12) return float4(uv, 0, 0);
    float3 offset = rayDir * (abs(z) * farPlane);
    float3 reflected = reflect(rayDir * rsqrt(rLen2), normal);
    float3 mixDir = lerp(normal, reflected, k);
    float mLen2 = dot(mixDir, mixDir);
    float3 dir = isWater ? reflected : (mLen2 > 1e-12 ? mixDir * rsqrt(mLen2) : normal);
    float weight = 1.0 - saturate((saturate(dot(dir, normal)) - 0.7) * 10.0);
    [branch] if (weight < 0.01) return float4(uv, 0, 0);

    float3 origin = mul(float4(camera + offset, 1), view).xyz;
    float3 ray = mul(dir, (float3x3)view);
    float2 proj = float2(projection[0].x, -projection[1].y) * 0.5;
    float3 next = origin + ray;
    float2 delta = next.xy * proj / max(next.z, 1e-5) + 0.5 - uv;
    float2 seed = uv + (dot(delta, delta) == 0 ? 0 : normalize(delta) * screen.zw * 4.0);
    float sampled;
    float t = distanceToSurface(seed, origin, sampled);
    float prevT = t;
    float3 projectedOrigin = float3(origin.xy * proj, origin.z);
    float3 projectedRay = float3(ray.xy * proj, ray.z);
    float2 hit = -1.0;
    float rayZ = 0.0;
    float2 eps = screen.zw * 0.1;
    int iters = clamp(int(params.y), 8, 24);

    // Exact stock iteration count (params.y = 12) with convergence early-exit (do NOT abort on transient edge clamp).
    [loop] for (int i = 0; i < iters; ++i) {
        float3 p = projectedOrigin + projectedRay * t;
        rayZ = p.z;
        float posZ = max(p.z, 1e-5);
        float2 clamped = saturate(p.xy * rsqrt(posZ * posZ) + 0.5);
        bool converged = all(abs(clamped - hit) < eps);
        hit = clamped;
        if (converged) break;
        prevT = t;
        t = distanceToSurface(hit, origin, sampled);
    }

    float hitZ = sampled * farPlane;
    float err = abs(hitZ - rayZ);
    // Close-miss midpoint refinement: rescues thin battleship masts/cliffs/tanks on slight overshoot.
    [branch] if (err > params.z && err < params.z * 3.0) {
        float midT = 0.5 * (prevT + t);
        float3 mp = projectedOrigin + projectedRay * midT;
        if (mp.z > 1e-4) {
            float2 muv = saturate(mp.xy / mp.z + 0.5);
            float ms = abs(depth.SampleLevel(depthSampler, muv * scale, 0));
            float merr = abs(ms * farPlane - mp.z);
            if (merr < err) {
                hit = muv;
                sampled = ms;
                hitZ = ms * farPlane;
                rayZ = mp.z;
                err = merr;
            }
        }
    }

    float confidence = (1.0 - saturate(err / params.z)) * edgeFade32(hit * 2.0 - 1.0);
    [branch] if (confidence <= 0.0) return float4(uv, 1, 0);

    float rawD = depth.SampleLevel(depthSampler, hit * depthScale, 0);
    // Reject water-on-water self-reflections so water_merge recovers true geometry cleanly.
    if (isWater && rawD < 0.0) return float4(uv, 1, 0);
    float prevNormZ = abs(rawD);
    // Reject false sky hits (ray overshot geometry into skybox): lets clean IBL/water sky cubemap show through.
    if (prevNormZ >= 0.9999) return float4(uv, 1, 0);

    float4 clip = mul(float4(worldRay(hit) * (prevNormZ * farPlane) + camera, 1), previous);
    if (clip.w <= 1e-4) return float4(uv, 1, 0);
    float2 ndc = clip.xy / clip.w;
    float alpha = weight * min(confidence, edgeFade32(ndc));
    return alpha < 0.01 ? float4(uv, 1, 0) : float4(saturate(ndc * float2(0.5, -0.5) + 0.5), prevNormZ, alpha);
}
