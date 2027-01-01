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
struct Layer {
    float4 colA;
    float4 colB;    // w = how much of the tile's colour detail shows
    float4 gloss;   // dry low, dry high, share of wet patches, wet
    float4 noiseP;  // w = tile repeats per metre
    float4 edge;    // w = relief of the tile in metres
    float4 misc;    // metal, wet darkening
    float4 mean;    // rgb of the tile, w = its number
    float4 height;  // height = alpha * x + y
};
cbuffer Mud : register(b13) {
    Layer layers[5];  // soil, grass, sand, rock, snow
    float4 cuts[2];   // left and right side: where the shares of the first four end, 0..1
    float4 state;     // amount left, amount right, wet left, wet right
    float4 shape;     // swell in metres (makes up for the volume lost by simplification), patch frequency
};
Texture2DArray tiles : register(t20);
SamplerState wrap : register(s10);

struct VsIn {
    float3 pos : POSITION;
    float4 normalAo : NORMAL;
    float4 anchorBirth : ANCHOR;  // millimetres / 127, amount
    uint4 seedBone : SEED;  // z = 10 + millimetres past the end of the link or the outer face of the wheel, w = above the link
    float4 clear : CLEAR;     // distance to bare metal at the amounts .1, .55 and 1, 1 = 3 cm; height above the metal, 64 + half millimetres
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
    float2 clear : CLEAR;  // distance to bare metal, 1 = 3 cm; height above the metal now, in metres
    float3 prevClip : VELOCITY;
    float3x3 rotation : ROTATION;
    float3 eye : EYE;
    nointerpolation uint right : SIDE;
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

// Distance to bare metal at this amount, 1 = 3 cm.
float clearance(VsIn i, float amount) {
    const float at = saturate((amount - .1) / .9) * 2;
    return dot(i.clear.xyz, saturate(1 - abs(at - float3(0, 1, 2))));
}

// A chunk grows out of its anchor under the surface, and gets thinner toward its edge. The growth curve matches kGrowSpan and
// kBucketStart in track_mud_mesh.h.
float growth(VsIn i, float amount) {
    return pow(saturate((amount - i.anchorBirth.w) / 0.25), 0.6) * lerp(.15, 1, smoothstep(0, .7, clearance(i, amount)));
}

float3 grown(VsIn i, float3 normal, float amount) {
    const float g = growth(i, amount);
    return i.pos + i.anchorBirth.xyz * 0.127 * (1 - g) + normal * (shape.x * g);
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

VsOut finish(VsIn i, float amount, float3 normal, float3 worldPos, float3 prevPos, float3x3 rotation, float wet, float3 outward, float3 at, uint right) {
    VsOut o;
    o.right = right;
    o.pos = worldPos.x * viewProj[0] + worldPos.y * viewProj[1] + worldPos.z * viewProj[2] + viewProj[3];
    o.prevClip = (prevPos.x * prevViewProj[0] + prevPos.y * prevViewProj[1] + prevPos.z * prevViewProj[2] + prevViewProj[3]).xyw;
    o.eye = worldPos - cameraPosition();
    const float side = i.pos.x > 0 ? 1 : -1;
    float cover = 0;
    if (i.seedBone.z) cover = pastTrack(o.eye, outward * side, i.seedBone.z * .001 - .010 + (at.x - i.pos.x) * side);
    if (i.seedBone.w) cover = max(cover, pastTrack(o.eye, rotation[1], i.seedBone.w * .001 - .010 + at.y - i.pos.y));
    if (cover > 0) o.pos.z = behindCover(o.pos, o.eye, cover);
    o.rotation = rotation;
    // Interpolated, the height is zero where the clump sinks into the metal, so the fade follows that line.
    const float g = growth(i, amount);
    o.clear = float2(clearance(i, amount), (i.clear.w * 255 - 64) * .0005 - length(i.anchorBirth.xyz) * .127 * (1 - g) + shape.x * g);
#ifdef LINK
    const float3 metal = -i.anchorBirth.xyz / max(length(i.anchorBirth.xyz), 1e-4);
#else
    const float3 metal = float3(i.anchorBirth.x ? -sign(i.anchorBirth.x) : side, 0, 0);  // out of the disc, on either face
#endif
    // Pressed flat, its sides lean back toward the metal's own direction.
    const float up = dot(normal, metal);
    o.localNormal = normalize((normal - metal * up) * g + metal * lerp(max(up, 0) + .4, up, g) + 1e-4);
    o.local = at;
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
    return finish(i, state.x, normal, w, pw, mul(link, body), state.z, body[0], p, 0);
}
#else
VsOut vs_wheel(VsIn i) {
    const bool right = i.pos.x > 0;
    const float3 normal = normalize(i.normalAo.xyz * 2 - 1);
    const float4 p = float4(grown(i, normal, right ? state.y : state.x), 1);
    const uint a = i.seedBone.y, b = a + int(world[0].x);
    const float3 w = float3(dot(bone[a], p), dot(bone[a + 1], p), dot(bone[a + 2], p));
    const float3 pw = float3(dot(bone[b], p), dot(bone[b + 1], p), dot(bone[b + 2], p));
    return finish(i, right ? state.y : state.x, normal, w, pw, transpose(float3x3(bone[a].xyz, bone[a + 1].xyz, bone[a + 2].xyz)), right ? state.w : state.z,
                  float3(bone[a].x, bone[a + 1].x, bone[a + 2].x), p.xyz, right);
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

// The deposit is a patchwork of the grounds it was picked up from. A noise value k falls into the share of one of them.
struct Pick {
    uint near, next;  // the ground here, and the one across the nearest border
    float border;     // distance to that border, 0..1
    bool above;       // whether `next` comes after `near`
    float k, snow;    // snow = where its share starts
};

Pick pick(float noise, float ao, uint right) {
    Pick o;
    const float4 cut = cuts[right];
    const float k = clamp(smoothstep(0, 1, noise - .03 + (ao - .6) * .35), .001, .999);
    o.near = dot(k > cut, 1);
    float low = o.near > 0 ? cut[o.near - 1] : -1, high = o.near < 4 ? cut[o.near] : 2;
    if (low < .002) low = -1;
    if (high > .998) high = 2;
    o.above = high - k < k - low;
    const float border = o.above ? high : low;
    o.next = min(o.above ? dot(cut < border + 1e-4, 1) : dot(cut < border - 1e-4, 1), 4);
    o.border = saturate(abs(k - border) * 5);
    o.k = k;
    o.snow = cut.w;
    return o;
}

// How much of `next` shows. Its clods end where the soil's own height says so, not along a soft line.
float share(Pick p, float detail) {
    const float s = .5 - .5 * p.border;
    return saturate(s + (p.above ? 1 : -1) * (detail - .5) * .6 * (1 - p.border));
}

float4 tile(Layer l, float2 uv, float2 gx, float2 gy) {
    const float4 c = tiles.SampleGrad(wrap, float3(uv, l.mean.w), gx, gy);
    return float4(c.rgb, saturate(c.a * l.height.x + l.height.y));
}

float4 triplanar(Layer l, float3 p, float3 dx, float3 dy, float3 w, float repeat) {
    p *= repeat;
    dx *= repeat;
    dy *= repeat;
    return tile(l, p.xy, dx.xy, dy.xy) * w.z + tile(l, p.yz, dx.yz, dy.yz) * w.x + tile(l, p.xz, dx.xz, dy.xz) * w.y;
}

struct Surface {
    float3 colour;
    float gloss, metal;
};

Surface surface(uint index, Pick at, float4 texel, float detail, float patches, float ao) {
    const Layer l = layers[index];
    const float high = texel.a - .5;
    const float t = saturate((patches - .5) * 2.2 + .5 + (ao - .6) * .7 + (detail - .5) * l.edge.x * .5 + high * .9);
    const float wetPatch = saturate((.55 - patches) * 4 + .2) * l.gloss.z * saturate(ao * 1.6);
    Surface s;
    s.colour = lerp(l.colA.rgb, l.colB.rgb, t) * lerp(1, .75 + .5 * detail, l.edge.y);
    s.colour *= lerp(1, clamp(texel.rgb / l.mean.rgb, .55, 1.45) * (1 + high * .3), l.colB.w);
    if (index == 4 && at.snow > .002) s.colour *= lerp(1, float3(.90, .84, .76), saturate(at.snow * 1.2 - at.k + .42));  // snow near dirt
    s.colour *= lerp(l.edge.z, 1, saturate(ao * 1.35)) * (1 - wetPatch * l.misc.y);
    s.gloss = lerp(lerp(l.gloss.x, l.gloss.y, t), l.gloss.w, wetPatch);
    s.metal = l.misc.x;
    return s;
}

// Mud thins out to a film where it meets the metal: its colour fades into the part below, along the tile's height, and is gone at the metal.
// The pixel shaders ask for the early depth test because clip alone turns it off, which doubled the cost of a close track. Clipped crumbs
// still write their depth, a few millimetres above the metal.
float hold(VsOut i, float detail) {
    const float h = saturate(min(i.clear.x * 1.8, i.clear.y / .020) + (detail - .5) * .5);
    clip(i.clear.y - .0004);
    return max(smoothstep(.1, 1, h), .35 * saturate(i.clear.y / .003 + (detail - .5) * .8));
}

PsOut output(VsOut i, Surface a, Surface b, float mix, float3 normal, float ao, float hold) {
    PsOut o;
    ao = lerp(1, ao, hold);  // no dark rim around a film
    const float wet = i.aoWetSeed.y;
    const float id = head.w != 0 ? (head.z != 0 ? 133 : 132) : (head.z != 0 ? 5 : 4);
    o.material = float4(lerp(a.metal, b.metal, mix), lerp(lerp(a.gloss, b.gloss, mix), .72, wet * .8), 0, id * .003922);
    o.normal = float4(normal * .5 + .5, 1 - saturate(ao * 1.1));
    o.albedo = float4(lerp(a.colour, b.colour, mix) * lerp(1, .55, wet), hold);  // blended by its alpha
    // The game's own shaders leave this at zero while g_writeGBufferVelocityBranch is off, as it is in battle. Its temporal filter reads it
    // all the same, and without it mud on a running track smears into fur.
    o.velocity = float4(i.pos.xy * jitter.zw - i.prevClip.xy / i.prevClip.z, 0, 0);
    o.emission = 0;
    return o;
}

// Close: parallax and slope from the tile's height.
[earlydepthstencil]
PsOut ps_near(VsOut i) {
    const float3 ln = normalize(i.localNormal), view = normalize(mul(i.rotation, i.eye));
    const float3 face = normalize(cross(ddx(i.local), ddy(i.local)) + 1e-12), a = abs(normalize(ln + face * (dot(face, ln) < 0 ? -1 : 1)));
    const float facing = saturate(-dot(ln, view));
    float3 p = i.local + i.aoWetSeed.z * 7;
    const float3 dx = ddx(p), dy = ddy(p);
    const float texel = length(fwidth(i.local)), close = saturate(1.5 - texel * 260);
    const Pick at = pick((noise2(p * 6.3 + 31) - .5) * 1.7 + .5, i.aoWetSeed.x, i.right);
    const Layer l = layers[at.near];
    const float repeat = l.noiseP.w, relief = l.edge.w * at.border;  // flat at a border, where the tile changes
    float3 u, v;  // the dominant plane
    if (a.x > a.y && a.x > a.z) { u = float3(0, 1, 0); v = float3(0, 0, 1); }
    else if (a.y > a.z) { u = float3(1, 0, 0); v = float3(0, 0, 1); }
    else { u = float3(1, 0, 0); v = float3(0, 1, 0); }
    const float2 gx = float2(dot(dx, u), dot(dx, v)) * repeat, gy = float2(dot(dy, u), dot(dy, v)) * repeat;
    p += (view + ln * facing) / max(facing, .35) * (.5 - tile(l, float2(dot(p, u), dot(p, v)) * repeat, gx, gy).a) * relief * 1.6 * close;
    float3 weight = a * a * a;
    weight /= dot(weight, 1);
    const float detail = triplanar(layers[0], p + .37, dx, dy, weight, layers[0].noiseP.w * 1.3).a, mix = share(at, detail);
    const float4 A = triplanar(l, p, dx, dy, weight, repeat);
    float4 B = A;
    [branch] if (mix > 0) B = triplanar(layers[at.next], p, dx, dy, weight, layers[at.next].noiseP.w);
    const float2 uv = float2(dot(p, u), dot(p, v)) * repeat;
    const float d = max(.0016, texel);
    const float2 slope = float2(tile(l, uv + float2(d * repeat, 0), gx, gy).a, tile(l, uv + float2(0, d * repeat), gx, gy).a) - tile(l, uv, gx, gy).a;
    float3 g = (u * slope.x + v * slope.y) * relief * 1.35 / d * saturate((max(a.x, max(a.y, a.z)) - .56) * 6);
    g -= ln * dot(g, ln);
    const float3 n = normalize(mul(normalize(ln - g), i.rotation));

    const float patches = noise2(p * shape.y), ao = i.aoWetSeed.x * saturate(1 + (lerp(A.a, B.a, mix) - .5) * 1.1 * close);
    return output(i, surface(at.near, at, A, detail, patches, ao), surface(at.next, at, B, detail, patches, ao), mix, n, ao, hold(i, lerp(A.a, B.a, mix)));
}

// Farther away: colour only.
[earlydepthstencil]
PsOut ps_far(VsOut i) {
    const float3 ln = normalize(i.localNormal), p = i.local + i.aoWetSeed.z * 7, a = abs(ln), dx = ddx(p), dy = ddy(p);
    const Pick at = pick((noise(p * 6.3 + 31) - .5) * 1.4 + .5, i.aoWetSeed.x, i.right);
    float3 weight = a * a * a;
    weight /= dot(weight, 1);
    const float4 A = triplanar(layers[at.near], p, dx, dy, weight, layers[at.near].noiseP.w);
    const float mix = share(at, A.a);
    float4 B = A;
    [branch] if (mix > 0) B = triplanar(layers[at.next], p, dx, dy, weight, layers[at.next].noiseP.w);
    const float patches = noise(p * shape.y) * .8 + .1, ao = i.aoWetSeed.x * saturate(1 + (lerp(A.a, B.a, mix) - .5) * .8);
    return output(i, surface(at.near, at, A, A.a, patches, ao), surface(at.next, at, B, B.a, patches, ao), mix, normalize(mul(ln, i.rotation)), ao, hold(i, lerp(A.a, B.a, mix)));
}
