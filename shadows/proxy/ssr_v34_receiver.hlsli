// SSR v3.4 Receiver-driven water recovery (dynamic resolution, prior-depth validated, fast-tilt adaptive).
// Everything is read from resources resident at the native water merge.
cbuffer Cam : register(b7) {
    float4 corner[4];
    float4 eyeFar;           // xyz = eye position, w = farPlane
    float4 jitterScale;      // xy = jitter, zw = proj[0].x, proj[1].y
    row_major float4x4 view;
    row_major float4x4 prevProjection;
    float4 fullSize;         // xy = fullW, fullH; zw = 1/fullW, 1/fullH
    float4 halfSize;         // xy = halfW, halfH; zw = 1/halfW, 1/halfH
    float4 tileDims;         // xy = tileW, tileH; zw = coarseW, coarseH
    float4 historyGuard;     // x = historyValid (0 or 1), yzw = reserved
};

Texture2D<float4> ssrMap : register(t0);
Texture2D<float> halfDepth : register(t1);       // signed, negative = water, >= 0.9999 = sky
Texture2D<float> fullDepth : register(t2);
Texture2D<float4> normals : register(t3);
Texture2D<float3> previous : register(t4);       // half-res prior scene color
Texture2D<float2> tiles : register(t5);          // reciprocal nearest/farthest occluder (mip 0 = 32px full, mip 2 = 128px full)
Texture2D<float4> crossingMap : register(t6);
Texture2D<float3> lit : register(t7);            // this frame before water
Texture2D<float4> prevHits : register(t8);       // w: last frame's virtual hit depth (negative = direct SSR hit)
Texture2D<float4> directHits : register(t9);     // trace output: prev-frame UV, norm depth, confidence
Texture2D<float> prevHalfDepth : register(t10);  // last frame's signed half-res linear depth (validates prior geometry)
SamplerState clampSampler : register(s0);

#ifndef STRIDE
#define STRIDE 8.0
#endif
#ifndef TOP
#define TOP 280.0
#endif
#ifndef MAX_CROSS
#define MAX_CROSS 2
#endif
#ifndef FOOT
#define FOOT 1.2
#endif
#ifndef WIDEFOOT
#define WIDEFOOT 0.95
#endif
#ifndef UNDER
#define UNDER 0.4
#endif
#ifndef OWNFOOT
#define OWNFOOT 3.0
#endif
#ifndef DIRECTFOOT
#define DIRECTFOOT 0.95
#endif
#ifndef SCREENFOOT
#define SCREENFOOT 8.0
#endif
#ifndef FACING
#define FACING 0.005
#endif
#ifndef REACH
#define REACH 4
#endif
#ifndef BORDER
#define BORDER 8
#endif
#ifndef WIDE_TAPS
#define WIDE_TAPS 6
#endif
#ifndef SURVIVORS
#define SURVIVORS 1
#endif
#ifndef WIDE_FIRST_ONLY
#define WIDE_FIRST_ONLY 1
#endif
#ifndef ALPHA_SKIP
#define ALPHA_SKIP 0.96
#endif
#ifndef PRIOR_GEOM_RETRY
#define PRIOR_GEOM_RETRY 1
#endif
#ifndef ADAPTIVE_TILT_RESCUE
#define ADAPTIVE_TILT_RESCUE 1
#endif

float3 rayUv(float2 uv) {
    uv -= jitterScale.xy;
    return lerp(lerp(corner[0].xyz, corner[1].xyz, uv.y), lerp(corner[2].xyz, corner[3].xyz, uv.y), uv.x);
}
float3 homogeneous(float3 v) {
    return float3(v.x * jitterScale.z * 0.5 + v.z * (0.5 + jitterScale.x),
                  -v.y * jitterScale.w * 0.5 + v.z * (0.5 + jitterScale.y), v.z);
}
float occluder(int2 h) {
    int2 hi = clamp(h, int2(0, 0), int2(halfSize.xy) - 1);
    float z = halfDepth[hi];
    return z <= 0 || z >= 0.9999 ? 1e9 : z * eyeFar.w;
}
float raw(int2 p) {
    int2 pi = clamp(p, int2(0, 0), int2(fullSize.xy) - 1);
    float z = fullDepth[pi];
    return z <= 0 || z >= 0.9999 ? 1e9 : z * eyeFar.w;
}
float fade(int2 pixel) {
    float3 v = normalize(rayUv((pixel + 0.5) * halfSize.zw));
    return 1.0 - saturate((saturate(-v.y) - 0.7) * 10.0);
}

struct Ray {
    float3 start, dir, v;
    float depth, unit;
    float2 p0, dp, iz, rdp;
    float z0, z1, len;
};

bool begin(int2 pixel, float depth, out Ray r) {
    float3 v = rayUv((pixel + 0.5) * halfSize.zw);
    float len = length(v);
    r = (Ray)0;
    r.start = eyeFar.xyz + v * depth;
    r.v = v;
    r.depth = depth;
    r.unit = len;
    r.dir = v / len * float3(1, -1, 1);
    float3 a = homogeneous(mul(float4(r.start, 1), view).xyz);
    float3 b = homogeneous(mul(float4(r.dir, 0), view).xyz);
    float4 f0 = float4(a.xy, a.z - a.xy);
    float4 f1 = float4(b.xy, b.z - b.xy);
    float4 limit = f1 < 0 ? -f0 / f1 : 1e9;
    float range = min(700.0, min(min(limit.x, limit.y), min(limit.z, limit.w)));
    if (b.z < 0) range = min(range, (0.1 - a.z) / b.z);
    range *= 0.9999;
    if (range < 0.05 || a.z < 0.1) return false;
    float3 e = a + b * range;
    r.z0 = a.z;
    r.z1 = max(e.z, 0.001);
    r.p0 = a.xy / a.z * fullSize.xy;
    r.dp = e.xy / r.z1 * fullSize.xy - r.p0;
    r.iz = float2(rcp(r.z0), rcp(r.z1) - rcp(r.z0));
    r.rdp = rcp(abs(r.dp) < 1e-3 ? (r.dp >= 0 ? 1e-3 : -1e-3) : r.dp);
    r.len = max(abs(r.dp.x), abs(r.dp.y));
    return true;
}

float4 march(Ray r) {
    float count = clamp(ceil(r.len / STRIDE), 1.0, TOP), inv = rcp(count), k = 1.0;
    float2 edge = r.dp > 0 || abs(r.dp) < 1e-3;
    int2 maxTile0 = int2(tileDims.xy) - 1;
    int2 maxTile2 = int2(tileDims.zw) - 1;
    int2 maxHalf = int2(halfSize.xy) - 1;
    bool behind = false;
    float4 found = 0;
    uint n = 0;
    [loop] while (k <= count && n < MAX_CROSS) {
        float f0 = k * inv, w0 = r.iz.x + r.iz.y * f0;
        float2 p = r.p0 + r.dp * f0;
        int2 near2 = clamp(int2(floor(p * (1.0 / 32.0))), 0, maxTile0);
        int2 far2 = clamp(near2 >> 2, 0, maxTile2);
        float2 b2 = tiles.Load(int3(far2, 2)), b0 = tiles.Load(int3(near2, 0));
        float2 e2 = ((float2(far2) + edge) * 128.0 - r.p0) * r.rdp;
        float2 e0 = ((float2(near2) + edge) * 32.0 - r.p0) * r.rdp;
        float2 last = min(1.0, float2(min(e2.x, e2.y), min(e0.x, e0.y)));
        float2 wl = r.iz.x + r.iz.y * last;
        bool2 front = min(w0, wl) > float2(b2.x, b0.x);
        bool2 skip = front || (behind && max(w0, wl) < float2(b2.y, b0.y));
        [branch] if (any(skip)) {
            behind = skip.x ? !front.x : !front.y;
            k = max(k + 1.0, floor((skip.x ? last.x : last.y) * count) + 1.0);
        } else {
            float4 f = f0 + float4(0, 1, 2, 3) * inv;
            int4 hx = clamp(int4(r.p0.x + r.dp.x * f) >> 1, 0, maxHalf.x);
            int4 hy = clamp(int4(r.p0.y + r.dp.y * f) >> 1, 0, maxHalf.y);
            float4 d = float4(halfDepth[int2(hx.x, hy.x)], halfDepth[int2(hx.y, hy.y)],
                              halfDepth[int2(hx.z, hy.z)], halfDepth[int2(hx.w, hy.w)]);
            float4 z = d * eyeFar.w;
            bool4 now = d > 0 && d < 0.9999 && z * (r.iz.x + r.iz.y * f) <= 1.0 && f <= 1.0;
            bool4 enter = now && !bool4(behind, now.xyz) && rcp(r.iz.x + r.iz.y * (f - inv)) - z <= max(0.3, z * 0.2);
            [unroll] for (int i = 0; i < 4; i++) {
                if (enter[i] && n < MAX_CROSS) {
                    found = (n == uint4(0, 1, 2, 3)) ? f[i] : found;
                    n++;
                }
            }
            behind = now.w;
            k += 4.0;
        }
    }
    return found;
}

bool surface(int2 p, float z, out float3 pos, out float3 n) {
    float2 uv = (p + 0.5) * fullSize.zw;
    float3 r = rayUv(uv);
    pos = eyeFar.xyz + r * z;
    float3 g = normals[p].xyz * 2.0 - 1.0;
    float l = dot(g, g);
    bool shading = l >= 0.5;
    n = shading ? g * rsqrt(l) : 0;
    float4 q0 = fullDepth.Gather(clampSampler, p * fullSize.zw);
    float4 q1 = fullDepth.Gather(clampSampler, (p + 1) * fullSize.zw);
    float4 d = float4(q0.x, q1.z, q0.z, q1.x) * eyeFar.w;
    if (all(abs(d - z) <= max(0.12, z * 0.018))) {
        float3 ru = lerp(corner[2].xyz - corner[0].xyz, corner[3].xyz - corner[1].xyz, uv.y - jitterScale.y) * fullSize.z;
        float3 rv = lerp(corner[1].xyz - corner[0].xyz, corner[3].xyz - corner[2].xyz, uv.x - jitterScale.x) * fullSize.w;
        float3 cr = cross(r * (d.y - d.x) + ru * (d.y + d.x), r * (d.w - d.z) + rv * (d.w + d.z));
        float crLen2 = dot(cr, cr);
        if (crLen2 > 1e-12) {
            float3 c = cr * rsqrt(crLen2);
            if (!shading || abs(dot(c, n)) > 0.55) n = c;
        }
    }
    if (dot(n, n) < 0.5) return false;
    if (dot(n, -r) < 0) n = -n;
    return true;
}

bool kept(float3 v, float d) {
    if (historyGuard.x < 0.5) return false;
    float4 h = mul(float4(eyeFar.xyz + v * d, 1), prevProjection);
    float2 uv = h.xy / h.w * float2(0.5, -0.5) + 0.5;
    if (h.w <= 0.1 || any(uv < 0) || any(uv >= 1)) return false;
    float4 g = abs(prevHits.GatherAlpha(clampSampler, uv));
    return any(g > 0 && abs(g - h.w) <= max(0.2, h.w * 0.015));
}

bool land(Ray r, int2 p, float z, float foot, out float t, out float3 q) {
    float3 pos, n;
    t = 0; q = 0;
    if (z > 850.0 || z <= 0.1 || !surface(p, z, pos, n)) return false;
    float den = dot(r.dir, n);
    if (den >= -FACING) return false;
    t = dot(pos - r.start, n) / den;
    if (t < 0.05 || t > 700.0) return false;
    q = r.start + r.dir * t;
    float3 h = homogeneous(mul(float4(q, 1), view).xyz);
    if (h.z < 0.1) return false;
    float2 miss = h.xy / h.z * fullSize.xy - p - 0.5;
    if (any(abs(miss) > foot) || abs(h.z - z) > max(0.12, h.z * 0.015)) return false;
    if (miss.y > UNDER && !kept(r.v, r.depth + t / r.unit)) return false;
    return true;
}

static const int2 around[12] = {
    int2(0, -1), int2(0, 1), int2(-1, 0), int2(1, 0),
    int2(0, -2), int2(0, 2), int2(-1, -1), int2(1, 1),
    int2(1, -1), int2(-1, 1), int2(0, -3), int2(0, 3)
};

// Re-find last frame's hit if still supported by current geometry OR validated against previous half-depth.
// The prior-depth branch closes SSR-019's still / slow-yaw / stop regressions where the reflected geometry
// sits at a grazing sub-texel boundary or just left the current screen, while camera-cut guards prevent smear.
bool again(int2 pixel, float depth, out float hitDepth, out float3 q, out int2 texel, out bool fromPrevGeom) {
    hitDepth = 0; q = 0; texel = 0; fromPrevGeom = false;
    if (historyGuard.x < 0.5) return false;
    float3 v = rayUv((pixel + 0.5) * halfSize.zw);
    float d = max(depth * 2.0, 50.0), g = 0;
    int2 halfLim = int2(halfSize.xy);
    [unroll] for (int i = 0; i < 2; i++) {
        float4 h = mul(float4(eyeFar.xyz + v * d, 1), prevProjection);
        int2 o = int2((h.xy / h.w * float2(0.5, -0.5) + 0.5) * halfSize.xy);
        if (h.w <= 0.1 || any(o < 0) || any(o >= halfLim)) return false;
        g = prevHits[o].w;
        if (g == 0) return false;
        d += abs(g) - h.w;
    }
    if (d <= depth) return false;
    q = eyeFar.xyz + v * d;
    q.y = 2.0 * (eyeFar.y + v.y * depth) - q.y;

    // 1) Try validating against current-frame full-res geometry first.
    float3 h = homogeneous(mul(float4(q, 1), view).xyz);
    float2 at = h.xy / max(h.z, 1e-4) * fullSize.xy;
    if (h.z >= 0.1 && all(at >= 1.0) && all(at < fullSize.xy - 1.0)) {
        float tol = max(0.12, h.z * 0.02), best = 1e9;
        [unroll] for (int j = 0; j < REACH + 1; j++) {
            int2 o = int2(at) + (j < REACH ? around[min(j, REACH - 1)] : int2(0, 0));
            float e = abs(raw(o) - h.z);
            if (e < best) { best = e; texel = o; }
        }
        if (best <= tol && halfDepth[texel >> 1] >= 0) {
            Ray r; float t;
            if (begin(pixel, depth, r) && land(r, texel, raw(texel), g < 0 ? DIRECTFOOT : OWNFOOT, t, q)) {
                hitDepth = depth + t / r.unit;
                return true;
            }
        }
    }

#if PRIOR_GEOM_RETRY
    // 2) Fallback: if current frame's surface plane missed narrowly (grazing / sub-pixel / off-top),
    // verify the reflected world point q actually existed in the previous frame's depth buffer and is NOT
    // occluded by a closer current-frame foreground surface.
    uint pw, ph;
    prevHalfDepth.GetDimensions(pw, ph);
    if (pw > 0 && ph > 0) {
        float4 phc = mul(float4(q, 1), prevProjection);
        float2 puv = phc.xy / max(phc.w, 1e-4) * float2(0.5, -0.5) + 0.5;
        if (phc.w > 0.1 && all(puv >= 0.0) && all(puv < 1.0)) {
            float4 pz = prevHalfDepth.GatherRed(clampSampler, puv) * eyeFar.w;
            bool4 pMatch = (pz > 0.1) & (pz < eyeFar.w * 0.999) & (abs(pz - phc.w) <= max(0.20, phc.w * 0.018));
            if (any(pMatch)) {
                // Ensure current frame does not have a solid foreground occluder significantly in front of q.
                bool occluded = false;
                if (h.z >= 0.1 && all(at >= 1.0) && all(at < fullSize.xy - 1.0)) {
                    float curZ = raw(int2(at));
                    if (curZ < h.z - max(0.25, h.z * 0.025)) occluded = true;
                }
                if (!occluded) {
                    hitDepth = d;
                    fromPrevGeom = true;
                    return true;
                }
            }
        }
    }
#endif
    return false;
}

bool refine(Ray r, float near, float inv, out int2 c, out float s) {
    c = 0; s = 0;
    float4 f = clamp(near + float4(-1.5, -0.5, 0.5, 1.5) * inv, 0.0, 1.0);
    float4 z = rcp(r.iz.x + r.iz.y * f);
    float4 px = r.p0.x + r.dp.x * f, py = r.p0.y + r.dp.y * f;
    bool4 now = z >= float4(raw(int2(px.x, py.x)), raw(int2(px.y, py.y)), raw(int2(px.z, py.z)), raw(int2(px.w, py.w)));
    if (!any(now)) return false;
    float hi = now.x ? f.x : now.y ? f.y : now.z ? f.z : f.w;
    float lo = now.x ? max(0.0, f.x - inv) : now.y ? f.x : now.z ? f.y : f.z;
    [unroll] for (int i = 0; i < 3; i++) {
        float mid = (lo + hi) * 0.5;
        if (rcp(r.iz.x + r.iz.y * mid) >= raw(int2(r.p0 + r.dp * mid))) hi = mid; else lo = mid;
    }
    c = int2(r.p0 + r.dp * hi);
    s = raw(c);
    return rcp(r.iz.x + r.iz.y * hi) - s <= max(0.3, s * 0.1);
}

float4 screened(Ray r, float4 found) {
    float inv = STRIDE / max(r.len, STRIDE);
    float4 good = 0;
    uint n = 0;
    [loop] for (int i = 0; i < MAX_CROSS && found[i] > 0; i++) {
        int2 c; float s;
        if (!refine(r, found[i], inv, c, s)) continue;
        float3 pos, m;
        if (s > 850.0 || s <= 0.1) continue;
        if (surface(c, s, pos, m)) {
            float den = dot(r.dir, m), t = dot(pos - r.start, m) / den;
            float3 h = homogeneous(mul(float4(r.start + r.dir * t, 1), view).xyz);
            if (abs(den) < FACING || t < 0.05 || h.z < 0.1 || any(abs(h.xy / h.z * fullSize.xy - c - 0.5) > SCREENFOOT)) continue;
        }
        good = (n == uint4(0, 1, 2, 3)) ? found[i] : good;
        n++;
    }
    return good;
}

bool tryCandidate(Ray r, float fHint, float inv, bool allowWide, out float along, out float3 q, out int2 c) {
    along = 0; q = 0; c = 0;
    float s;
    if (!refine(r, fHint, inv, c, s)) return false;
    bool hit = land(r, c, s, FOOT, along, q);
    [branch] if (!hit && allowWide && SURVIVORS > 0) {
        uint open = 0;
        [unroll] for (int j = 0; j < WIDE_TAPS; j++) {
            int2 o = c + around[j];
            float2 u = (o + 0.5 - WIDEFOOT - r.p0) * r.rdp;
            float2 w = (o + 0.5 + WIDEFOOT - r.p0) * r.rdp;
            float2 lo2 = min(u, w), hi2 = max(u, w);
            float from = max(0.0, max(lo2.x, lo2.y)), to = min(1.0, min(hi2.x, hi2.y));
            float wa = r.iz.x + r.iz.y * from, wb = r.iz.x + r.iz.y * to, oz = raw(o), tol = max(0.12, oz * 0.0155);
            if (from <= to && min(wa, wb) * (oz - tol) <= 1.0 && max(wa, wb) * (oz + tol) >= 1.0) open |= 1u << j;
        }
        [loop] for (uint tries = 0; tries < SURVIVORS && open && !hit; tries++) {
            int2 o = c + around[firstbitlow(open)];
            open &= open - 1;
            hit = land(r, o, raw(o), WIDEFOOT, along, q);
            if (hit) c = o;
        }
    }
    return hit && halfDepth[c >> 1] >= 0;
}

bool trace(int2 pixel, float depth, out float hitDepth, out float3 q, out int2 texel) {
    hitDepth = 0; q = 0; texel = 0;
    int2 block = pixel >> 1;
    float4 found = crossingMap[block];
    bool checkedNeigh = false;
    int2 maxBlock = max(int2(0, 0), (int2(halfSize.xy) >> 1) - 1);
    int dy = (pixel.y & 1) ? 1 : -1;
#if ADAPTIVE_TILT_RESCUE
    [branch] if (found.x <= 0) {
        found = crossingMap[clamp(block + int2(0, dy), 0, maxBlock)];
        checkedNeigh = true;
    }
#endif
    bool matched = false;
    Ray r = (Ray)0;
    [branch] if (found.x > 0 && begin(pixel, depth, r)) {
        float inv = STRIDE / max(r.len, STRIDE);
        int2 c = 0; float along = 0.0;
        [loop] for (int candidate = 0; candidate < MAX_CROSS + 1; candidate++) {
            float hint = 0.0;
            if (candidate < MAX_CROSS) {
                hint = (candidate == 0) ? found.x : (candidate == 1) ? found.y : (candidate == 2) ? found.z : found.w;
            } else {
#if ADAPTIVE_TILT_RESCUE
                if (checkedNeigh) break;
                float nHint = crossingMap[clamp(block + int2(0, dy), 0, maxBlock)].x;
                if (nHint <= 0 || abs(nHint - found.x) <= inv * 0.5) break;
                hint = nHint;
#else
                break;
#endif
            }
            if (hint <= 0) {
                if (candidate < MAX_CROSS && !checkedNeigh) { candidate = MAX_CROSS - 1; continue; }
                break;
            }
            bool allowWide = (WIDE_FIRST_ONLY == 0) || (candidate == 0);
            if (tryCandidate(r, hint, inv, allowWide, along, q, c)) {
                hitDepth = depth + along / r.unit;
                texel = c;
                matched = true;
                break;
            }
        }
    }
    return matched;
}

bool hitColour(float3 q, int2 texel, bool fromPrevGeom, out float3 c) {
    float4 h = mul(float4(q, 1), prevProjection);
    float2 uv = h.xy / max(h.w, 1e-4) * float2(0.5, -0.5) + 0.5;
    c = 0;
    bool seen = h.w > 0.1 && all(uv >= 0.0) && all(uv < 1.0);
    if (fromPrevGeom && !seen) return false;
    if (!seen && (any(texel < BORDER) || any(texel >= int2(fullSize.xy) - BORDER))) return false;
    c = clamp(seen ? previous[clamp(int2(uv * halfSize.xy), 0, int2(halfSize.xy) - 1)] : lit[texel], 0, 100);
    return true;
}

float directDepth(int2 pixel, float depth) {
    float4 d = directHits[pixel];
    if (d.w <= 0 || d.z <= -1) return 0;
    float3 v = rayUv((pixel + 0.5) * halfSize.zw);
    float len = length(v);
    float4 a = mul(float4(eyeFar.xyz + v * depth, 1), prevProjection);
    float4 b = mul(float4(v / len * float3(1, -1, 1), 0), prevProjection);
    float2 c = d.xy * float2(2, -2) + float2(-1, 1);
    float2 up = c * a.w - a.xy, down = b.xy - c * b.w;
    float2 move = abs(b.xy * a.w - a.xy * b.w) * float2(16, 9);
    float t = move.x > move.y ? up.x / down.x : up.y / down.y;
    return t > 0 && t < 700.0 ? depth + t / len : 0;
}

float4 seek(int2 pixel) {
    float4 hit = 0;
    if (any(pixel >= int2(halfSize.xy))) return 0;
    float depth = halfDepth[pixel];
    [branch] if (depth < 0) {
        depth *= -eyeFar.w;
        float alpha = ssrMap[pixel].w;
        [branch] if (alpha < ALPHA_SKIP && fade(pixel) > saturate(alpha) + 0.02) {
            float d; float3 q, c; int2 texel; bool fromPrev = false;
            bool ok = again(pixel, depth, d, q, texel, fromPrev);
            [branch] if (!ok) { fromPrev = false; ok = trace(pixel, depth, d, q, texel); }
            [branch] if (ok && hitColour(q, texel, fromPrev, c)) hit = float4(c, d);
        }
        [branch] if (hit.w == 0) hit.w = -directDepth(pixel, depth);
    }
    return hit;
}

float4 blended(int2 pixel, float4 hit) {
    float4 s = ssrMap[pixel];
    [branch] if (hit.w > 0) {
        float a = saturate(s.w), w = fade(pixel) - a;
        s = float4((s.xyz * a + hit.xyz * w) / (a + w), a + w);
    }
    return s;
}
