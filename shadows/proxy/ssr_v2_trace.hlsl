// Water misses have zero alpha. Negative X encodes an enclosed sample, negative Y a lower
// sample, and Y = -3 an empty miss. Decode these only with the matching v2.7 resolve.
// SSR v2.7 trace (ssr.10 #8 slot): water reads the pixel-projected reflection (t3, from ssr_v2_ppr.hlsl); glossy
// solids march in growing steps. Output: (previous-frame UV, normalised hit depth, alpha); the depth is negated on
// water hits so the v2.7 resolve can tell them apart (never pair it with the stock resolve).
// Screen sides: no fade on current hits; a point that was off screen in the previous frame takes the border colour
// and fades over EDGE_PX; water extends a projected reflection up to KEY_EXT_PX inward and the sky up to SKY_EXT_PX
// past the side, both fading, so reflections blend into the engine cubemap instead of dropping out.
#ifndef STRIDE0
#define STRIDE0 2.0
#endif
#ifndef GROWTH
#define GROWTH 1.6
#endif
#ifndef BISECT
#define BISECT 3
#endif
#ifndef SOLID_STEPS
#define SOLID_STEPS 8
#endif
#ifndef EDGE_PX
#define EDGE_PX 24.0
#endif
#ifndef SKY_EXT_PX
#define SKY_EXT_PX 96.0
#endif
#ifndef KEY_EXT_PX
#define KEY_EXT_PX 32
#endif
cbuffer Globals : register(b0) {
    float2 depthScale : packoffset(c2);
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
    float3 camera : packoffset(c65);
    float farPlane : packoffset(c70);
};
SamplerState pointClamp : register(s0);
SamplerState depthSampler : register(s1);
Texture2D<float> depth : register(t0);
Texture2D<float4> surface : register(t1);
Texture2D<float4> normals : register(t2);
Texture2D<uint> planar : register(t3);  // v2.7 ppr keys: asuint(view depth of the nearest mirrored point), ~0 = none

float3 worldRay(float2 uv)
{
    uv -= jitter;
    return lerp(lerp(worldDirs[0].xyz, worldDirs[1].xyz, uv.y), lerp(worldDirs[2].xyz, worldDirs[3].xyz, uv.y), uv.x);
}

// World point -> previous-frame (UV, normalised depth, alpha). The colour comes from the previous frame, so a point
// that was off screen there takes the colour at the nearest previous-frame border (as the reference does) and fades
// out over EDGE_PX half-res pixels outside it: a pan of a few pixels per frame keeps full strength at the screen
// sides, a camera jump fades to the engine cubemap instead of smearing. No fade on the current hit: a hit at the
// border is as good as one in the middle (the old outer-2% fade cost half the reflection there).
float4 previousHit(float3 world, float2 hitUV, float normZ, float alpha)
{
    float4 clip = mul(float4(world, 1), previous);
    float2 ndc = clip.xy / max(clip.w, 1e-5);
    float2 outside = max(abs(ndc) - 1, 0) * screen.xy * 0.5;
    alpha *= saturate(1 - length(outside) / EDGE_PX) * (clip.w > 1e-5 ? 1 : 0);
    return alpha < 0.01 ? float4(hitUV, 1, 0) : float4(saturate(ndc * float2(0.5, -0.5) + 0.5), normZ, alpha);
}

float4 main(float4 position : SV_Position, float3 unused : TEXCOORD0, float2 uv : TEXCOORD1) : SV_Target
{
    float2 satUV = saturate(uv);
    float z = depth.SampleLevel(depthSampler, satUV * depthScale, 0);
    float3 rayDir = worldRay(uv);

    [branch] if (z < 0)
    {
        float3 dir = reflect(normalize(rayDir), float3(0, 1, 0));
        float weight = 1 - saturate((saturate(dir.y) - 0.7) * 10);
        [branch] if (weight < 0.01) return float4(uv, -1, 0);
        int2 p = int2(position.xy);
        uint key = planar.Load(int3(p, 0));
        // Mirrored points land sparsely where reflections stretch: take the nearest projected neighbour.
        [branch] if (key == 0xFFFFFFFF)
        {
            uint4 n = uint4(planar.Load(int3(p + int2(0, 1), 0)), planar.Load(int3(p + int2(0, -1), 0)),
                            planar.Load(int3(p + int2(1, 0), 0)), planar.Load(int3(p + int2(-1, 0), 0)));
            // Out-of-bounds loads return 0, which would win the min as depth 0: rotate 0 to the top (n - 1 wraps it
            // past ~0) so it never does.
            n -= 1;
            key = min(min(n.x, n.y), min(n.z, n.w)) + 1;
        }
        float ext = 1;
#if KEY_EXT_PX
        // Next to a screen side the mirrored surface can lie just off screen: extend the nearest projected
        // reflection inward along the row, fading with the distance it is stretched.
        int side = p.x < KEY_EXT_PX ? 1 : (p.x >= int(screen.x) - KEY_EXT_PX ? -1 : 0);
        [branch] if (key == 0xFFFFFFFF && side != 0)
        {
            [unroll] for (int e = 2; e <= KEY_EXT_PX && key == 0xFFFFFFFF; e *= 2)
            {
                key = planar.Load(int3(p.x + side * e, p.y, 0));
                ext = 1 - e / (KEY_EXT_PX * 2.0);
            }
        }
#endif
        [branch] if (key != 0xFFFFFFFF)
        {
            // The key is the view depth of the nearest mirrored point on this pixel's ray (a few on the 1-pixel gap
            // fill and the side extension: a neighbour's depth on this ray). Mirroring it back across the water
            // surface under this pixel gives the reflected point exactly, between source pixels too.
            float vz = asfloat(key);
            float3 mirrored = rayDir * vz;
            float level = camera.y + rayDir.y * (-z * farPlane);
            float3 world = float3(camera.x + mirrored.x, 2 * level - (camera.y + mirrored.y), camera.z + mirrored.z);
            // z = -(depth of the mirrored image along this pixel's ray): the resolve reprojects the reflection
            // exactly with it (a planar mirror's image is a fixed virtual point behind the water), and the sign
            // flags a water hit for the v2.7 resolve (the hit buffer has no other reader).
            // Fade on the source side while the reflected object still exists on screen.
            // Use this frame's projection so history and camera speed do not shift the boundary.
            float3 source = mul(world - camera, (float3x3)view);
            float sourceY = .5 + jitter.y - .5 * projection[1].y * source.y / max(source.z, 1e-4);
            float4 reflected = previousHit(world, uv, -vz / farPlane, weight * ext);
            reflected.w *= smoothstep(0, 24.0, sourceY * screen.y);
            if(reflected.w<=0) reflected.z=-1;
            return reflected;
        }
        // Nothing on screen above the water here: the sky at the reflection's vanishing point, if visible.
        float3 v = mul(dir, (float3x3)view);
        [branch] if (v.z > 1e-3)
        {
            float2 proj = float2(projection[0].x, -projection[1].y) * 0.5;
            float2 sky = v.xy * proj / v.z + 0.5 + jitter;
            // Past a screen side, the sky is extended from the nearest column (it varies mostly with height),
            // fading out over SKY_EXT_PX so the hand-over to the engine cubemap is smooth.
            float skyOut = max(-sky.x, sky.x - 1) * screen.x;
            sky.x = clamp(sky.x, 0.5 * screen.z, 1 - 0.5 * screen.z);
            // Use the nearest visible sky row for a short extension beyond the top edge.
            float top = sky.y * screen.y;
            sky.y = max(sky.y, .5 * screen.w);
            if (skyOut < SKY_EXT_PX && top > -4 && sky.y < 1 &&
                abs(depth.SampleLevel(pointClamp, sky * depthScale, 0)) >= 0.9999)
            {
                float4 r = previousHit(worldRay(sky) * farPlane + camera, sky, 1, weight * saturate(1 - skyOut / SKY_EXT_PX));
                if (r.w > 0) r.z = -1;
                r.w *= smoothstep(-4, 4, top);
                if(r.w<=0) r.z=-1;
                return r;
            }
        }
        // Reconstruct only fallback holes. A valid sky lookup above stays open.
        uint up = 0, down = 0;
        int dyUp = 0, dyDown = 0;
        [unroll] for (int d = 2; d <= 64; d *= 2)
        {
            uint a = planar.Load(int3(p.x, p.y - d, 0));
            int u = d;
            if (a == 0xFFFFFFFF && d < 64) { u = d + d/2; a = planar.Load(int3(p.x, p.y - u, 0)); }
            uint b = planar.Load(int3(p.x, p.y + d, 0));
            int l = d;
            if (b == 0xFFFFFFFF && d < 64) { l = d + d/2; b = planar.Load(int3(p.x, p.y + l, 0)); }
            if (!up && a && a != 0xFFFFFFFF) { up = a; dyUp = -u; }
            if (!down && b && b != 0xFFFFFFFF) { down = b; dyDown = l; }
        }
        // Only let a lower projection support this miss if it is behind the
        // water surface on the target ray. Reject foreground terrain before
        // it can also authorize an unrelated upper donor.
        [branch] if (down && asfloat(down) >= -z * farPlane)
        {
            float vz = asfloat(max(up, down));
            float2 donor = uv + float2(0, (up > down ? dyUp : dyDown) * screen.w);
            float3 mirrored = worldRay(donor) * vz;
            float level = camera.y + rayDir.y * (-z * farPlane);
            float3 world = camera + mirrored;
            world.y = 2 * level - world.y;
            float4 sampleUV = previousHit(world, uv, -vz / farPlane, weight);
            if (sampleUV.w > .99) {
                if (up) return float4(-1 - sampleUV.x, sampleUV.y, -1, 0);
                // Open above the shoreline. Offer a lower sample only after the normal resolve failed.
                return float4(sampleUV.x, -1 - sampleUV.y, -1, 0);
            }
        }
        return float4(uv.x, -3, -1, 0);
    }

    // Glossy solids.
    float2 tc = satUV * scale;
    float gloss = surface.SampleLevel(pointClamp, tc, 0).y;
    [branch] if (gloss <= 0.277) return float4(uv, 0, 0);
    float3 normal = normalize(normals.SampleLevel(pointClamp, tc, 0).xyz * 2 - 1);
    float k = saturate(gloss * 1.35);
    float3 reflected = reflect(normalize(rayDir), normal);
    float3 dir = normalize(lerp(normal, reflected, k));
    float weight = 1 - saturate((saturate(dot(dir, normal)) - 0.7) * 10);
    [branch] if (weight < 0.01) return float4(uv, 0, 0);
    float3 origin = mul(float4(camera + rayDir * (z * farPlane), 1), view).xyz;
    float3 ray = mul(dir, (float3x3)view);
    float2 proj = float2(projection[0].x, -projection[1].y) * 0.5;
    // Screen-space march with growing steps, thickness test and bisection. Miss -> cubemap.
    float len = farPlane;
    if (ray.z < -1e-4) len = min(len, (origin.z - 0.1) / -ray.z);
    float3 p1 = origin + ray * len;
    float2 uv1 = p1.xy * proj / max(p1.z, 1e-4) + 0.5;
    float2 d = uv1 - satUV;
    float tMax = 1;
    if (d.x > 1e-7) tMax = min(tMax, (1 - satUV.x) / d.x);
    if (d.x < -1e-7) tMax = min(tMax, -satUV.x / d.x);
    if (d.y > 1e-7) tMax = min(tMax, (1 - satUV.y) / d.y);
    if (d.y < -1e-7) tMax = min(tMax, -satUV.y / d.y);
    float inv0 = 1 / max(origin.z, 1e-4), invEnd = lerp(inv0, 1 / max(p1.z, 1e-4), tMax);
    float2 uvEnd = satUV + d * tMax;
    float pixels = length((uvEnd - satUV) * screen.xy);
    // Step i covers STRIDE0 * GROWTH^i pixels; the last step lands on the screen edge.
    float growthSum = (pow(GROWTH, SOLID_STEPS) - 1) / (GROWTH - 1);
    float stride = max(STRIDE0, pixels / growthSum) / max(pixels, 1);
    float s0 = 0, s = 0, z0 = origin.z, hitSz = 0;
    bool found = false;
    [loop] for (int i = 0; i < SOLID_STEPS && s < 1; ++i)
    {
        s = min(1, s + stride);
        stride *= GROWTH;
        float rz = 1 / lerp(inv0, invEnd, s);
        hitSz = abs(depth.SampleLevel(depthSampler, lerp(satUV, uvEnd, s) * scale, 0)) * farPlane;
        if (rz >= hitSz && hitSz < farPlane * 0.9999 && rz - hitSz < max(0.25, hitSz * 0.008) + abs(rz - z0)) { found = true; break; }
        s0 = s;
        z0 = rz;
    }
    [branch] if (!found) return float4(uv, 1, 0);
    // Bisection; the depth at the final hit is the last tap that moved `hi` (no extra dependent fetch).
    float lo = s0, hi = s;
    [unroll] for (int j = 0; j < BISECT; ++j)
    {
        float m = 0.5 * (lo + hi);
        float rz = 1 / lerp(inv0, invEnd, m);
        float sz = abs(depth.SampleLevel(depthSampler, lerp(satUV, uvEnd, m) * scale, 0)) * farPlane;
        if (rz >= sz) { hi = m; hitSz = sz; } else lo = m;
    }
    float2 hit = lerp(satUV, uvEnd, hi);
    float hitZ = hitSz / farPlane;
    // Backface: the hit surface must face the ray.
    float3 hitN = normalize(normals.SampleLevel(pointClamp, hit * scale, 0).xyz * 2 - 1);
    [branch] if (dot(hitN, dir) > 0.2) return float4(uv, 1, 0);
    return previousHit(worldRay(hit) * (hitZ * farPlane) + camera, hit, hitZ, weight);
}
