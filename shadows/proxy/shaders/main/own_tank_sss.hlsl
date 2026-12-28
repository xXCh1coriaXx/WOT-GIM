// Full-resolution Own-Tank Screen-Space Shadows (SSS) for WOT G.I.M.
//
// Injected right after shadow/dynamic_shadows writes g_ssShadowMapSml (B8G8R8A8_UNORM, channel R =
// direct sun shadow, 0 = lit, 1 = shadowed) with D3D11_BLEND_OP_MAX on R only.
//
// Pipeline bindings during dynamic_shadows:
//   t0  = g_hierarchicalZMap (R32_FLOAT, abs(val) * g_farPlane = view-space depth in metres)
//   t1  = g_GBufferChannel0  (B8G8R8A8_UNORM, (round(a * 255) & 31) == 5 marks live tanks)
//   t2  = g_GBufferChannel1  (B8G8R8A8_UNORM, world normal = normalize(xyz * 2 - 1))
//   cb0 = OwnTankSSSParams   (bound by proxy)
//   cb1 = PerFrame           (already bound by game)
//   cb2 = PerView            (already bound by game, row-vector convention v * M)

struct ObbData
{
    float4 center; // xyz = world center, w = 0
    float4 axisX;  // xyz = unit world axis X, w = 1 / halfExtentX
    float4 axisY;  // xyz = unit world axis Y, w = 1 / halfExtentY
    float4 axisZ;  // xyz = unit world axis Z, w = 1 / halfExtentZ
};

cbuffer OwnTankSSSParams : register(b0)
{
    float4 g_screen;   // x = fullW, y = fullH, z = 1/fullW, w = 1/fullH
    uint4  g_cfg;      // x = mode (0 = close-range fallback, 1 = OBB), y = obbCount (0..3)
    ObbData g_obb[3];
};

cbuffer PerFrame : register(b1)
{
    float4 g_drrParams : packoffset(c8);
    float4 g_sunDir    : packoffset(c37); // direction FROM sun
};

cbuffer PerView : register(b2)
{
    row_major float4x4 g_viewMat         : packoffset(c0);
    row_major float4x4 g_invViewMat      : packoffset(c4);
    row_major float4x4 g_jitteredProjMat : packoffset(c28);
    float4 g_cameraPos                   : packoffset(c65);
    float4 g_farPlane                    : packoffset(c70);
};

Texture2D<float>  t_hiz : register(t0);
Texture2D<float4> t_gb0 : register(t1);
Texture2D<float4> t_gb1 : register(t2);

static const uint  kTankMatId        = 5u;
static const float kObbMaxDist       = 32.0;
static const float kObbFadeStart     = 24.0;
static const float kFallbackMaxDist  = 18.0;
static const float kFallbackFadeStart = 13.0;
static const float kFallbackMaxProjX = 2.5;

// Only the screen rectangle around the own-tank boxes: every pixel outside it would be discarded by the box
// test in main(). Whole screen without boxes, or when a corner is behind the camera.
float4 vs_main(uint id : SV_VertexID) : SV_Position
{
    const float2 whole = float2(id & 1, id >> 1);
    float2 at = whole;
    const uint boxes = g_cfg.x != 0u ? min(g_cfg.y, 3u) : 0u;
    if (boxes != 0u)
    {
        const float2 drr = (g_drrParams.x > 0.01 && g_drrParams.y > 0.01) ? saturate(g_drrParams.xy) : float2(1.0, 1.0);
        const float2 scale = float2(0.5, -0.5) * float2(g_jitteredProjMat[0].x, g_jitteredProjMat[1].y);
        const float2 offset = 0.5 + float2(0.5, -0.5) * g_jitteredProjMat[2].xy;
        float2 lo = 1e9;
        float2 hi = -1e9;
        float nearest = 1e9;
        [loop] for (uint k = 0u; k < boxes * 8u; ++k)
        {
            const ObbData box = g_obb[k >> 3];
            const float3 side = float3(k & 1u, (k >> 1) & 1u, (k >> 2) & 1u) * 2.0 - 1.0;
            const float3 corner = box.center.xyz + box.axisX.xyz * (side.x / box.axisX.w) +
                                  box.axisY.xyz * (side.y / box.axisY.w) + box.axisZ.xyz * (side.z / box.axisZ.w);
            const float3 v = mul(float4(corner, 1.0), g_viewMat).xyz;
            const float2 uv = v.xy * scale / max(v.z, 0.01) + offset;
            lo = min(lo, uv);
            hi = max(hi, uv);
            nearest = min(nearest, v.z);
        }
        if (nearest > 0.05)
        {
            const float2 margin = 2.0 * g_screen.zw;  // pixels
            lo = saturate(lo * drr - margin);
            hi = saturate(hi * drr + margin);
            at = lerp(lo, hi, whole);
        }
    }
    return float4(at * float2(2.0, -2.0) + float2(-1.0, 1.0), 0.0, 1.0);
}

float4 main(float4 position : SV_Position) : SV_Target
{
    const int2 pix = int2(position.xy);

    // 0) Dynamic resolution bounds & fallback FOV guard (0 texture fetches).
    const float2 drr = (g_drrParams.x > 0.01 && g_drrParams.y > 0.01)
                           ? saturate(g_drrParams.xy)
                           : float2(1.0, 1.0);
    const float2 usedSize = g_screen.xy * drr;
    if (float(pix.x) >= usedSize.x || float(pix.y) >= usedSize.y)
    {
        discard;
    }

    const float projX = g_jitteredProjMat[0].x;
    const float projY = g_jitteredProjMat[1].y;
    const float farPlane = g_farPlane.x;
    if (abs(projX) < 1e-5 || abs(projY) < 1e-5 || farPlane <= 1.0)
    {
        discard;
    }

    const bool useObb = (g_cfg.x != 0u);
    if (!useObb && projX >= kFallbackMaxProjX)
    {
        discard;
    }

    // 1) Material ID early-out: 1 L2-cached Load eliminates 90-98% of screen.
    const uint matId = (uint)round(t_gb0.Load(int3(pix, 0)).a * 255.0) & 31u;
    if (matId != kTankMatId)
    {
        discard;
    }

    // 2) Linear depth early-out: skip sky and beyond max distance.
    const float maxDist = useObb ? kObbMaxDist : kFallbackMaxDist;
    const float depth = abs(t_hiz.Load(int3(pix, 0))) * farPlane;
    if (depth <= 0.2 || depth >= maxDist)
    {
        discard;
    }

    // 3) Reconstruct view-space & world-space position, test own-tank OBBs before reading normals.
    const float2 invUsed = rcp(usedSize);
    const float2 uv = (float2(pix) + 0.5) * invUsed;
    const float2 projHalf = float2(projX * 0.5, -projY * 0.5);
    const float2 uvOffset = float2(0.5 + 0.5 * g_jitteredProjMat[2].x,
                                   0.5 - 0.5 * g_jitteredProjMat[2].y);

    const float3 P_vs = float3((uv - uvOffset) * (depth / projHalf), depth);
    const float3 W_ws = mul(float4(P_vs, 1.0), g_invViewMat).xyz;

    float obbFade = 1.0;
    if (useObb)
    {
        float minBoxDist = 1e9;
        const uint obbCount = min(g_cfg.y, 3u);
        [unroll] for (uint b = 0u; b < 3u; ++b)
        {
            if (b < obbCount)
            {
                const float3 d = W_ws - g_obb[b].center.xyz;
                const float3 q = abs(float3(
                    dot(d, g_obb[b].axisX.xyz) * g_obb[b].axisX.w,
                    dot(d, g_obb[b].axisY.xyz) * g_obb[b].axisY.w,
                    dot(d, g_obb[b].axisZ.xyz) * g_obb[b].axisZ.w));
                const float boxDist = max(q.x, max(q.y, q.z));
                minBoxDist = min(minBoxDist, boxDist);
            }
        }
        if (minBoxDist >= 1.0)
        {
            discard;
        }
        obbFade = 1.0 - smoothstep(0.92, 1.0, minBoxDist);
    }

    // 4) World normal & sun N.L check: skip shaded side of tank before raymarching.
    const float sunLen2 = dot(g_sunDir.xyz, g_sunDir.xyz);
    if (sunLen2 < 1e-8)
    {
        discard;
    }
    const float3 L_ws = -g_sunDir.xyz * rsqrt(sunLen2);

    const float3 encN = t_gb1.Load(int3(pix, 0)).xyz * 2.0 - 1.0;
    const float nLen2 = dot(encN, encN);
    if (nLen2 < 1e-6)
    {
        discard;
    }
    const float3 N_ws = encN * rsqrt(nLen2);
    const float NoL = dot(N_ws, L_ws);
    if (NoL <= 0.02)
    {
        discard;
    }

    // 5) Perspective-exact screen-space raymarch in (pixelXY, invZ) using integer Load.
    const float3 L_vs = mul(L_ws, (float3x3)g_viewMat);
    const float3 N_vs = mul(N_ws, (float3x3)g_viewMat);

    const float pixelSize = depth * 2.0 / max(abs(projX) * usedSize.x, 1.0);
    const float slopeFactor = saturate(1.0 - NoL);
    const float normalBias = pixelSize * (1.2 + 2.0 * slopeFactor) + 0.002;
    const float lightBias = pixelSize * 1.2 + 0.002;
    const float depthBias = max(pixelSize * (0.8 + 1.5 * slopeFactor), 0.003);

    const float3 startVS = P_vs + N_vs * normalBias + L_vs * lightBias;
    if (startVS.z <= 0.15)
    {
        discard;
    }

    const float rayLen = clamp(depth * 0.045, 0.14, 0.45);
    const float thickness = clamp(depth * 0.012, 0.035, 0.18);

    float maxT = rayLen;
    if (L_vs.z < -1e-4)
    {
        const float tNear = (0.15 - startVS.z) / L_vs.z;
        if (tNear <= 0.0)
        {
            discard;
        }
        maxT = min(maxT, tNear);
    }
    const float3 endVS = startVS + L_vs * maxT;

    const float startInvZ = rcp(startVS.z);
    const float endInvZ = rcp(endVS.z);
    const float2 startPix = (startVS.xy * (projHalf * startInvZ) + uvOffset) * usedSize;
    const float2 endPix = (endVS.xy * (projHalf * endInvZ) + uvOffset) * usedSize;

    const float2 deltaPix = endPix - startPix;
    const float deltaInvZ = endInvZ - startInvZ;

    // Fixed sample positions (no per-frame or per-pixel noise): thin parts like the machine-gun net
    // otherwise flip between hit and miss every frame and shimmer (measured on capture frame14561).
    const float jitter = 0.5;

    const int numSteps = (depth <= 6.0) ? 16 : 12;
    const float invSteps = rcp(float(numSteps));

    float occ = 0.0;
    [loop] for (int i = 0; i < numSteps; ++i)
    {
        const float lin = (float(i) + jitter) * invSteps;
        const float s = pow(lin, 1.4);
        const float2 sp = startPix + deltaPix * s;
        if (sp.x < 0.0 || sp.y < 0.0 || sp.x >= usedSize.x || sp.y >= usedSize.y)
        {
            break;
        }
        const int2 ip = int2(sp);
        if (ip.x == pix.x && ip.y == pix.y)
        {
            continue;
        }

        const float rayZ = rcp(startInvZ + deltaInvZ * s);
        const float sceneZ = abs(t_hiz.Load(int3(ip, 0))) * farPlane;
        const float diff = rayZ - sceneZ;
        if (diff > depthBias && diff < thickness)
        {
            // Verify occluder is also a live tank surface so grass/bushes never cast stripes on armor.
            const uint occMat = (uint)round(t_gb0.Load(int3(ip, 0)).a * 255.0) & 31u;
            if (occMat == kTankMatId)
            {
                const float endFade = 1.0 - smoothstep(0.7, 1.0, s);
                const float thickFade = 1.0 - smoothstep(thickness * 0.65, thickness, diff);
                // Soft union: one thin-strand hit gives 0.6, solid casters (several hits) still reach ~1.
                occ = 1.0 - (1.0 - occ) * (1.0 - 0.6 * endFade * thickFade);
                if (occ >= 0.99)
                {
                    break;
                }
            }
        }
    }

    if (occ <= 0.002)
    {
        discard;
    }

    const float termFade = smoothstep(0.02, 0.14, NoL);
    const float fadeStart = useObb ? kObbFadeStart : kFallbackFadeStart;
    const float distFade = 1.0 - smoothstep(fadeStart, maxDist, depth);
    const float shadow = saturate(occ * termFade * obbFade * distFade);
    if (shadow <= 0.002)
    {
        discard;
    }
    return float4(shadow, 0.0, 0.0, 0.0);
}

// Replays only (own_tank_sss.cpp picks this shader): contact shadows cast by every live tank, on armour and on
// the ground beside it. A free camera next to the hull with a wide view gets few shadow-map texels per
// centimetre, and a replay can afford a ray that visits nearly every pixel. Drawn over the whole screen.
static const float kReplayMaxDist   = 40.0;
static const float kReplayFadeStart = 25.0;
static const float kReplaySteps     = 128.0;

float4 replay_main(float4 position : SV_Position) : SV_Target
{
    const int2 pix = int2(position.xy);
    const float2 drr = (g_drrParams.x > 0.01 && g_drrParams.y > 0.01) ? saturate(g_drrParams.xy) : float2(1.0, 1.0);
    const float2 usedSize = g_screen.xy * drr;
    const float2 proj = float2(g_jitteredProjMat[0].x, g_jitteredProjMat[1].y);
    const float farPlane = g_farPlane.x;
    const float depth = abs(t_hiz.Load(int3(pix, 0))) * farPlane;
    const float sunLen2 = dot(g_sunDir.xyz, g_sunDir.xyz);
    const float3 encN = t_gb1.Load(int3(pix, 0)).xyz * 2.0 - 1.0;
    if (any(float2(pix) >= usedSize) || any(abs(proj) < 1e-5) || farPlane <= 1.0 ||
        depth <= 0.1 || depth >= kReplayMaxDist || sunLen2 < 1e-8 || dot(encN, encN) < 1e-6)
    {
        discard;
    }
    const float3 L_ws = -g_sunDir.xyz * rsqrt(sunLen2);
    const float3 N_ws = normalize(encN);
    const float NoL = dot(N_ws, L_ws);
    if (NoL <= 0.0)  // no fade towards the terminator: on bumpy armour it leaves lit specks inside the shadow
    {
        discard;
    }

    const float2 projHalf = proj * float2(0.5, -0.5);
    const float2 uvOffset = 0.5 + float2(0.5, -0.5) * g_jitteredProjMat[2].xy;
    const float2 uv = (float2(pix) + 0.5) / usedSize;
    const float3 L_vs = mul(L_ws, (float3x3)g_viewMat);
    const float3 N_vs = mul(N_ws, (float3x3)g_viewMat);
    const float pixelSize = depth * 2.0 / (abs(proj.x) * usedSize.x);
    const float grazing = 1.0 - NoL;
    const float bias = pixelSize * (0.8 + 1.5 * grazing) + 0.001;
    const float3 start = float3((uv - uvOffset) * (depth / projHalf), depth) +
                         N_vs * (pixelSize * (1.2 + 2.0 * grazing) + 0.001) + L_vs * pixelSize;

    // Depth only shows the front of a caster: assume it is this thick (metres). Thicker shades lit armour behind it.
    const float thickness = clamp(depth * 0.012, 0.03, 0.10);
    // Contacts only: past this the shadow map has the detail, and a longer ray shades lit strips by mistake.
    float reach = clamp(depth * 0.08, 0.30, 0.60);
    if (L_vs.z < 0.0)
    {
        reach = min(reach, (0.05 - start.z) / L_vs.z);
    }
    if (reach <= 0.0)
    {
        discard;
    }
    const float3 end = start + L_vs * reach;
    const float startInvZ = rcp(start.z);
    const float deltaInvZ = rcp(end.z) - startInvZ;
    const float2 startPix = (start.xy * projHalf * startInvZ + uvOffset) * usedSize;
    const float2 deltaPix = (end.xy * projHalf * rcp(end.z) + uvOffset) * usedSize - startPix;

    // One sample per pixel for short rays; long ones start at a pixel per sample and widen.
    const float pixels = max(max(abs(deltaPix.x), abs(deltaPix.y)), 2.0);
    const float steps = min(ceil(pixels), kReplaySteps);
    const float spread = max(log(pixels) / log(steps), 1.0);

    float occ = 0.0;
    float lastZ = start.z;
    [loop] for (float i = 0.5; i < steps && occ < 0.99; i += 1.0)
    {
        const float s = pow(i / steps, spread);
        const float2 at = startPix + deltaPix * s;
        if (any(at < 0.0) || any(at >= usedSize))
        {
            break;
        }
        const float rayZ = rcp(startInvZ + deltaInvZ * s);
        const float nearZ = min(rayZ, lastZ);  // the stretch of ray since the previous sample
        const float farZ = max(rayZ, lastZ);
        lastZ = rayZ;
        const int3 ip = int3(at, 0);
        const float sceneZ = abs(t_hiz.Load(ip)) * farPlane;
        if (all(ip.xy == pix) || farZ - sceneZ <= bias || nearZ - sceneZ >= thickness)
        {
            continue;
        }
        // Read the material only for a depth hit: most samples are not one.
        [branch] if (((uint)round(t_gb0.Load(ip).a * 255.0) & 31u) != kTankMatId)
        {
            continue;
        }
        const float hit = smoothstep(bias, bias * 2.0, farZ - sceneZ) *
                          (1.0 - smoothstep(thickness * 0.6, thickness, nearZ - sceneZ)) *
                          (1.0 - smoothstep(0.6, 1.0, s));
        occ = 1.0 - (1.0 - occ) * (1.0 - 0.7 * hit);
    }

    const float shadow = occ * (1.0 - smoothstep(kReplayFadeStart, kReplayMaxDist, depth));
    if (shadow <= 0.002)
    {
        discard;
    }
    return float4(shadow, 0.0, 0.0, 0.0);
}
