// Mud, snow and sand clumps on track links and road wheels, drawn into the game's G-buffer right after the part they sit on:
// o0 = metal, gloss, 0, material id; o1 = normal, 1 - occlusion; o2 = albedo; o3 = velocity; o4 = emission.
// b0..b3 are the game's own buffers, still bound from the link or wheel draw. track_mud.cpp checks their layout first.

cbuffer Globals : register(b0) {
    float4 head;       // x..: the game's flags that pick the material id
    float4 world[4];   // links. For wheels world[0].x is the distance from a bone to its previous-frame copy
    float4 prevWorld[4];
    float4 unused0[108];
    float4 trackOffset;  // x = sideways position of this track
};
cbuffer PerFrame : register(b1) {
    float4 unused2[3], jitter;  // zw = one pixel
    float4 prevViewProj[4];
};
cbuffer PerView : register(b2) {
    float4 unused1[24];
    float4 viewProj[4];
};
cbuffer Bones : register(b3) { float4 bone[768]; };
cbuffer Mud : register(b13) {
    float4 colA;    // w = share of soil mixed into the deposit
    float4 colB;    // w = how much of the tile's colour detail shows
    float4 gloss;   // dry low, dry high, share of wet patches, wet
    float4 noiseP;  // z = patch frequency, w = tile repeats per metre
    float4 edge;    // w = relief of the tile in metres
    float4 misc;    // metal, wet darkening, 0, swell in metres (makes up for the volume lost by simplification)
    float4 tileMean;    // rgb of the first tile
    float4 tileHeight;  // height = alpha * x + y for the first tile, z and w for the soil tile
    float4 state;       // amount left, amount right, wet left, wet right
};
Texture2D tileA : register(t20);
Texture2D tileB : register(t21);
SamplerState wrap : register(s10);

struct VsIn {
    float3 pos : POSITION;
    float4 normalAo : NORMAL;
    float4 anchorBirth : ANCHOR;  // millimetres / 127, amount
    uint4 seedBone : SEED;  // z = 10 + millimetres past the end of the link or the outer face of the wheel, w = above the link
#ifdef LINK
    float3 dir : TEXCOORD7;
    float3 centre : TEXCOORD8;
#endif
};

struct VsOut {
    float4 pos : SV_Position;
    float3 local : LOCAL;
    float3 localNormal : NORMAL;
    float3 aoWetSeed : AO;
    float3 prevClip : VELOCITY;
    float3x3 rotation : ROTATION;
    float3 eye : EYE;
};

struct PsOut {
    float4 material : SV_Target0;
    float4 normal : SV_Target1;
    float4 albedo : SV_Target2;
    float4 velocity : SV_Target3;
    float4 emission : SV_Target4;
};

float3 cameraPosition() {
    const float3 a = viewProj[0].xyw, b = viewProj[1].xyw, c = viewProj[2].xyw, d = -viewProj[3].xyw;
    return float3(dot(d, cross(b, c)), dot(a, cross(d, c)), dot(a, cross(b, d))) / dot(a, cross(b, c));
}

// A chunk grows out of its anchor under the surface. The growth curve matches kGrowSpan and kBucketStart in track_mud_mesh.h.
float3 grown(VsIn i, float3 normal, float amount) {
    const float g = pow(saturate((amount - i.anchorBirth.w) / 0.25), 0.6);
    return i.pos + i.anchorBirth.xyz * 0.127 * (1 - g) + normal * (misc.w * g);
}

// Side skirts and fenders sit millimetres from the track, and mud reaches centimetres. Past the track it keeps its place in the picture,
// but takes the depth where the line of sight is no more than 3 mm out, so they cover it on any tank. Clumps keep their order.
// Moving a point away from the camera by the factor 1 + k takes k / (1 + k) of the depth that clip space has at the camera.
float pastTrack(float3 eye, float3 outward, float reach) {
    const float away = -dot(eye, outward);  // the camera is outside by this much
    return reach > 0 && away > 0 ? (reach - reach / (1 + reach / .003)) / away : 0;
}

float behindCover(float4 clip, float3 eye, float k) {
    k = min(k, .25 / length(eye));
    const float3 z = float3(viewProj[0].z, viewProj[1].z, viewProj[2].z), w = float3(viewProj[0].w, viewProj[1].w, viewProj[2].w);
    return clip.z - k / (1 + k) * (viewProj[3].z - viewProj[3].w * dot(z, w) / dot(w, w));
}

VsOut finish(VsIn i, float3 normal, float3 worldPos, float3 prevPos, float3x3 rotation, float wet, float3 outward, float3 at) {
    VsOut o;
    o.pos = worldPos.x * viewProj[0] + worldPos.y * viewProj[1] + worldPos.z * viewProj[2] + viewProj[3];
    o.prevClip = (prevPos.x * prevViewProj[0] + prevPos.y * prevViewProj[1] + prevPos.z * prevViewProj[2] + prevViewProj[3]).xyw;
    o.eye = worldPos - cameraPosition();
    const float side = i.pos.x > 0 ? 1 : -1;
    float cover = 0;
    if (i.seedBone.z) cover = pastTrack(o.eye, outward * side, i.seedBone.z * .001 - .010 + (at.x - i.pos.x) * side);
    if (i.seedBone.w) cover = max(cover, pastTrack(o.eye, rotation[1], i.seedBone.w * .001 - .010 + at.y - i.pos.y));
    if (cover > 0) o.pos.z = behindCover(o.pos, o.eye, cover);
    o.rotation = rotation;
    o.localNormal = normal;
    o.local = i.pos;  // the full-grown place, so the pattern does not swim while a chunk grows
    o.aoWetSeed = float3(i.normalAo.w, wet, i.seedBone.x / 255.0);
    return o;
}

#ifdef LINK
VsOut vs_link(VsIn i) {
    const float3 normal = normalize(i.normalAo.xyz * 2 - 1);
    const float3 p = grown(i, normal, state.x);
    const float len = length(i.dir.xy);
    const float2 t = i.dir.xy / len;
    const float2 yz = float2(p.y, p.z * len);
    const float3 q = float3(p.x + trackOffset.x, dot(float2(-t.x, -t.y), yz) + i.centre.y, dot(float2(t.y, -t.x), yz) + i.centre.x);
    const float3 w = q.x * world[0].xyz + q.y * world[1].xyz + q.z * world[2].xyz + world[3].xyz;
    // The game keeps no earlier place for a link. The track runs as far along the hull as its side of the tank moved forward.
    const float3 moved = trackOffset.x * (world[0].xyz - prevWorld[0].xyz) + world[3].xyz - prevWorld[3].xyz;
    const float2 was = q.yz + t.yx * (dot(moved, world[2].xyz) / dot(world[2].xyz, world[2].xyz));
    const float3 pw = q.x * prevWorld[0].xyz + was.x * prevWorld[1].xyz + was.y * prevWorld[2].xyz + prevWorld[3].xyz;
    const float3x3 link = {1, 0, 0, 0, -t.x, t.y, 0, -t.y, -t.x};
    const float3x3 body = {normalize(world[0].xyz), normalize(world[1].xyz), normalize(world[2].xyz)};
    return finish(i, normal, w, pw, mul(link, body), state.z, body[0], p);
}
#else
VsOut vs_wheel(VsIn i) {
    const bool right = i.pos.x > 0;
    const float3 normal = normalize(i.normalAo.xyz * 2 - 1);
    const float4 p = float4(grown(i, normal, right ? state.y : state.x), 1);
    const uint a = i.seedBone.y, b = a + int(world[0].x);
    const float3 w = float3(dot(bone[a], p), dot(bone[a + 1], p), dot(bone[a + 2], p));
    const float3 pw = float3(dot(bone[b], p), dot(bone[b + 1], p), dot(bone[b + 2], p));
    return finish(i, normal, w, pw, transpose(float3x3(bone[a].xyz, bone[a + 1].xyz, bone[a + 2].xyz)), right ? state.w : state.z,
                  float3(bone[a].x, bone[a + 1].x, bone[a + 2].x), p.xyz);
}
#endif

float hash(float3 p) {
    p = frac(p * float3(.1031, .11369, .13787));
    p += dot(p, p.yzx + 19.19);
    return frac((p.x + p.y) * p.z);
}

float noise(float3 p) {
    const float3 i = floor(p);
    float3 f = frac(p);
    f = f * f * (3 - 2 * f);
    return lerp(lerp(lerp(hash(i), hash(i + float3(1, 0, 0)), f.x), lerp(hash(i + float3(0, 1, 0)), hash(i + float3(1, 1, 0)), f.x), f.y),
                lerp(lerp(hash(i + float3(0, 0, 1)), hash(i + float3(1, 0, 1)), f.x), lerp(hash(i + float3(0, 1, 1)), hash(i + 1), f.x), f.y), f.z);
}

float noise2(float3 p) { return noise(p) * .68 + noise(p * 2.7) * .32; }

float4 heightA(float4 c) { return float4(c.rgb, saturate(c.a * tileHeight.x + tileHeight.y)); }
float4 heightB(float4 c) { return float4(c.rgb, saturate(c.a * tileHeight.z + tileHeight.w)); }

float4 triplanar(Texture2D t, float3 q, float3 w) {
    return t.Sample(wrap, q.xy) * w.z + t.Sample(wrap, q.yz) * w.x + t.Sample(wrap, q.xz) * w.y;
}

float gradHeight(float2 uv, float2 gx, float2 gy) { return heightA(tileA.SampleGrad(wrap, uv, gx, gy)).a; }

PsOut output(VsOut i, float3 colour, float3 normal, float ao, float t, float wetPatch) {
    PsOut o;
    const float wet = i.aoWetSeed.y;
    const float id = head.w != 0 ? (head.z != 0 ? 133 : 132) : (head.z != 0 ? 5 : 4);
    o.material = float4(misc.x, lerp(lerp(lerp(gloss.x, gloss.y, t), gloss.w, wetPatch), .72, wet * .8), 0, id * .003922);
    o.normal = float4(normal * .5 + .5, 1 - saturate(ao * 1.1));
    o.albedo = float4(colour * (1 - wetPatch * misc.y) * lerp(1, .55, wet), 0);
    // The game's own shaders leave this at zero while g_writeGBufferVelocityBranch is off, as it is in battle. Its temporal filter reads it
    // all the same, and without it mud on a running track smears into fur.
    o.velocity = float4(i.pos.xy * jitter.zw - i.prevClip.xy / i.prevClip.z, 0, 0);
    o.emission = 0;
    return o;
}

// Close: parallax and slope from the tile's height.
PsOut ps_near(VsOut i) {
    const float3 ln = normalize(i.localNormal), view = normalize(mul(i.rotation, i.eye)), a = abs(ln);
    const float facing = saturate(-dot(ln, view)), repeat = noiseP.w;
    float3 p = i.local + i.aoWetSeed.z * 7;
    const float texel = length(fwidth(i.local)), close = saturate(1.5 - texel * 260);
    float3 u, v;  // the dominant plane
    if (a.x > a.y && a.x > a.z) { u = float3(0, 1, 0); v = float3(0, 0, 1); }
    else if (a.y > a.z) { u = float3(1, 0, 0); v = float3(0, 0, 1); }
    else { u = float3(1, 0, 0); v = float3(0, 1, 0); }
    const float2 gx = float2(dot(ddx(p), u), dot(ddx(p), v)) * repeat, gy = float2(dot(ddy(p), u), dot(ddy(p), v)) * repeat;
    p += (view + ln * facing) / max(facing, .35) * (.5 - gradHeight(float2(dot(p, u), dot(p, v)) * repeat, gx, gy)) * edge.w * 1.6 * close;
    float3 weight = a * a * a;
    weight /= dot(weight, 1);
    const float3 q = p * repeat;
    const float4 A = heightA(triplanar(tileA, q, weight)), B = heightB(triplanar(tileB, q * 1.3 + .37, weight));
    const float2 uv = float2(dot(p, u), dot(p, v)) * repeat;
    const float d = max(.0016, texel);
    const float2 slope = float2(gradHeight(uv + float2(d * repeat, 0), gx, gy), gradHeight(uv + float2(0, d * repeat), gx, gy)) - gradHeight(uv, gx, gy);
    float3 g = (u * slope.x + v * slope.y) * edge.w * 1.35 / d * saturate((max(a.x, max(a.y, a.z)) - .56) * 6);
    g -= ln * dot(g, ln);
    const float3 n = normalize(mul(normalize(ln - g), i.rotation));

    const float b = B.a, high = A.a - .5, patches = noise2(p * noiseP.z), ao = i.aoWetSeed.x * saturate(1 + high * 1.1 * close);
    const float t = saturate((patches - .5) * 2.2 + .5 + (ao - .6) * .7 + (b - .5) * edge.x * .5 + high * .9);
    float3 c = lerp(colA.rgb, colB.rgb, t) * lerp(1, .75 + .5 * b, edge.y);
    c *= lerp(1, clamp(A.rgb / tileMean.rgb, .4, 1.7) * (1 + high * .5), colB.w);
    float dirty = 0;
    if (colA.w > 0) {
        const float k = (noise2(p * noiseP.z * .55 + 31) - .5) * 1.7 + .5 + (ao - .6) * .35 + (b - .5) * .30;
        dirty = smoothstep(-.20, .12, colA.w * 1.1 - .05 - k);
        c = lerp(c * lerp(1, float3(.90, .84, .76), saturate(colA.w * 1.2 - k + .42)), B.rgb * float3(.84, .72, .58) * (1 + (b - .5) * .6), dirty);
    }
    c *= lerp(edge.z, 1, saturate(ao * 1.35));
    const float wetPatch = saturate(max(saturate((.55 - patches) * 4 + .2) * gloss.z, dirty * .35)) * saturate(ao * 1.6);
    return output(i, c, n, ao, t, wetPatch);
}

// Farther away: colour only.
PsOut ps_far(VsOut i) {
    const float3 ln = normalize(i.localNormal), p = i.local + i.aoWetSeed.z * 7, a = abs(ln);
    float3 weight = a * a * a;
    weight /= dot(weight, 1);
    const float4 A = heightA(triplanar(tileA, p * noiseP.w, weight));
    const float high = A.a - .5, patches = noise(p * noiseP.z) * .8 + .1, ao = i.aoWetSeed.x * saturate(1 + high * .8);
    const float t = saturate((patches - .5) * 2.2 + .5 + (ao - .6) * .7 + high * .9);
    float3 c = lerp(colA.rgb, colB.rgb, t) * lerp(1, .75 + .5 * A.a, edge.y);
    c *= lerp(1, clamp(A.rgb / tileMean.rgb, .4, 1.7) * (1 + high * .5), colB.w);
    float dirty = 0;
    if (colA.w > 0) {
        const float k = (noise(p * noiseP.z * .55 + 31) - .5) * 1.4 + .5 + (ao - .6) * .35 + high * .3;
        dirty = smoothstep(-.20, .12, colA.w * 1.1 - .05 - k);
        const float3 soil = tileB.Sample(wrap, (a.y > .6 ? p.xz : p.yz) * noiseP.w * 1.3).rgb;
        c = lerp(c * lerp(1, float3(.90, .84, .76), saturate(colA.w * 1.2 - k + .42)), soil * float3(.84, .72, .58), dirty);
    }
    c *= lerp(edge.z, 1, saturate(ao * 1.35));
    const float wetPatch = saturate(max(saturate((.55 - patches) * 4 + .2) * gloss.z, dirty * .35)) * saturate(ao * 1.6);
    return output(i, c, normalize(mul(ln, i.rotation)), ao, t, wetPatch);
}
