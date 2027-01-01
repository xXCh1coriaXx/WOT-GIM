// Motion blur for track links, road wheels and the mud on them, and nothing else (track_blur.cpp).
// 1. REDRAW: the same parts once more, right after the game drew them, into two targets of our own: how far each pixel moved
//    since the last frame, seen from this frame's camera, and its depth. Links count their way along the track and wheels their
//    spin, as seen by a camera that follows the tank: with the tank's own way added they would smear away from a hull that
//    stays sharp. The ground stays sharp too, so a link blurs no more than it moves over the ground: not at all lying on it.
// 2. ps_cells, ps_tiles, ps_around, ps_blur: the finished picture, blurred along that movement.

#ifdef REDRAW
#include "track_mud.hlsl"

cbuffer Hubs : register(b12) { float4 hub[256]; };  // per bone: the middle of its wheel, w = 1. All 0: no round wheel

struct Moving {
    float4 pos : SV_Position;
    float4 now : NOW;      // clip space
    float3 moved : MOVED;  // x, y, w
    float keep : SV_ClipDistance0;
};

Moving place(float4 clip, float3 moved, bool keep) {
    Moving o;
    if (!(dot(moved, moved) < 9)) moved = 0;  // over 3 m in a frame: placed anew, not driven
    o.pos = clip;
    o.now = clip;
    o.moved = moved.x * viewProj[0].xyw + moved.y * viewProj[1].xyw + moved.z * viewProj[2].xyw;
    o.keep = keep ? 1 : -1;
    return o;
}

float4 project(float3 w) { return w.x * viewProj[0] + w.y * viewProj[1] + w.z * viewProj[2] + viewProj[3]; }

#ifdef LINK
// q = a point of the link in the tank's space, t = the link's direction. The track runs backwards along its path as far as its
// side of the tank moved forward, as in vs_link of track_mud.hlsl.
float3 linkMoved(float3 q, float2 t) {
    const float3 x = world[0].xyz - prevWorld[0].xyz, y = world[1].xyz - prevWorld[1].xyz, z = world[2].xyz - prevWorld[2].xyz;
    const float3 origin = world[3].xyz - prevWorld[3].xyz;
    const float driven = dot(trackOffset.x * x + origin, world[2].xyz) / dot(world[2].xyz, world[2].xyz);
    const float3 overGround = q.x * x + q.y * y + q.z * z + origin - driven * (t.y * prevWorld[1].xyz + t.x * prevWorld[2].xyz);
    const float3 along = -driven * (t.y * world[1].xyz + t.x * world[2].xyz);
    return along * min(1, length(overGround) / max(length(along), 1e-6));
}

// The game's vertex shader has a second way to place links (trackOffset.y != 0). Those stay sharp.
float3 inTank(float3 p, float3 dir, float3 centre) {
    const float len = length(dir.xy);
    const float2 t = dir.xy / len, yz = float2(p.y, p.z * len);
    return float3(p.x + trackOffset.x, dot(float2(-t.x, -t.y), yz) + centre.y, dot(float2(t.y, -t.x), yz) + centre.x);
}

Moving vs_moving_link(float3 p : POSITION, float3 dir : TEXCOORD7, float3 centre : TEXCOORD8) {
    const float3 q = inTank(p, dir, centre);
    return place(project(q.x * world[0].xyz + q.y * world[1].xyz + q.z * world[2].xyz + world[3].xyz), linkMoved(q, normalize(dir.xy)), trackOffset.y == 0);
}

Moving vs_moving_clump(VsIn i) {
    const float3 p = grown(i, normalize(i.normalAo.xyz * 2 - 1), state.x);
    return place(vs_link(i).pos, linkMoved(inTank(p, i.dir, i.centre), normalize(i.dir.xy)), trackOffset.y == 0);
}
#else
// Along the rim, by the angle turned since the last frame. The straight way from there would cut through the wheel when it turns fast.
float3 spun(uint a, float3 p) {
    const uint b = a + int(world[0].x);
    const float3 arm = p - hub[a].xyz, axle = normalize(float3(bone[a].x, bone[a + 1].x, bone[a + 2].x));
    const float3 now = float3(bone[a].y, bone[a + 1].y, bone[a + 2].y), was = float3(bone[b].y, bone[b + 1].y, bone[b + 2].y);
    const float angle = atan2(dot(cross(was, now), axle), dot(was, now));
    return angle * cross(axle, float3(dot(bone[a].xyz, arm), dot(bone[a + 1].xyz, arm), dot(bone[a + 2].xyz, arm)));
}

float3 boned(uint a, float4 p) { return float3(dot(bone[a], p), dot(bone[a + 1], p), dot(bone[a + 2], p)); }

// Gun barrels and mantlets come with this vertex shader as well. Whatever is not on a round wheel is left out.
Moving vs_moving_wheel(float3 pos : POSITION, uint4 bones : BLENDINDICES, float4 weights : BLENDWEIGHT) {
    const float4 p = float4(pos, 1);
    const uint3 b = bones.zyx;
    const float3 w = float3(weights.z, weights.y, 1 - weights.y - weights.z);
    const uint most = w.x >= w.y && w.x >= w.z ? b.x : w.y >= w.z ? b.y : b.z;
    return place(project(boned(b.x, p) * w.x + boned(b.y, p) * w.y + boned(b.z, p) * w.z),
                 spun(b.x, pos) * w.x + spun(b.y, pos) * w.y + spun(b.z, pos) * w.z, hub[most].w > 0);
}

Moving vs_moving_clump(VsIn i) {
    const float3 p = grown(i, normalize(i.normalAo.xyz * 2 - 1), i.pos.x > 0 ? state.y : state.x);
    return place(vs_wheel(i).pos, spun(i.seedBone.y, p), true);
}
#endif

void ps_moving(Moving i, out float2 moved : SV_Target0, out float depth : SV_Target1) {
    moved = (i.moved.xy - i.now.xy / i.now.w * i.moved.z) / i.now.w * float2(.5, -.5);  // share of the picture
    depth = i.now.z / i.now.w;  // SV_Position has the depth bias in it
}

#else

cbuffer Blur : register(b0) {
    float4 area;     // the part of the game's targets that holds the picture: x, y, width, height
    float2 size;     // of the finished picture
    float shutter;   // frames that one exposure lasts
    float longest;   // of half a trail, in pixels. Also the size of a tile
    float pace;      // frames per second of the game's time, smoothed
};
cbuffer Now : register(b1) { float4 unused1[2]; float now; };  // the game's clock in this frame
cbuffer Was : register(b3) { float4 unused3[2]; float was; };  // and in the one before
cbuffer PerView : register(b2) {
    float4 unused[24];
    float4 viewProj[4];
};
Texture2D<float4> picture : register(t0);
Texture2D<float2> movedAt : register(t1);
Texture2D<float> depthAt : register(t2);   // of the redrawn parts, -1 elsewhere
Texture2D<float> sceneAt : register(t3);   // what the game's depth buffer holds in the end
Texture2D<float2> tiles : register(t4);    // the longest trail in each cell or tile, from the pass before
Texture2D<float2> coverAt : register(t5);   // x: optical depth of the particles over the picture. Unbound: none
static const float CELL = 8;               // pixels of the finished picture. kCell in track_blur.cpp

float4 vs_whole(uint id : SV_VertexID) : SV_Position { return float4(id == 1 ? 3 : -1, id == 2 ? -3 : 1, 0, 1); }

// One square per tile, for the tiles where something moves. The rest of the picture is not touched at all.
float4 vs_tile(uint id : SV_VertexID, uint tile : SV_InstanceID) : SV_Position {
    const uint across = uint(ceil(size.x / longest));
    const uint2 at = uint2(tile % across, tile / across);
    const float2 trail = tiles[at];
    if (dot(trail, trail) < .16) return float4(-2, -2, 0, 1);
    const float2 corner = min((at + float2(id & 1, id >> 1)) * longest / size, 1);
    return float4(corner.x * 2 - 1, 1 - corner.y * 2, 0, 1);
}

float metres(float depth) {
    const float3 z = float3(viewProj[0].z, viewProj[1].z, viewProj[2].z), w = float3(viewProj[0].w, viewProj[1].w, viewProj[2].w);
    const float a = dot(z, w) / dot(w, w);
    const float d = depth - a, m = (viewProj[3].z - viewProj[3].w * a) / (d == 0 ? 1e-20 : d);
    return m > 0 && m < 1e5 ? m : 1e5;  // the sky's depth can round to either side of the horizon
}

// Frames that this exposure lasts. After a stutter, one frame holds the way of many.
float exposed() {
    const float late = (now - was) * pace;
    if (late < 0) return 0;  // a replay jumped back: nothing moved from there to here
    return late > 1.5 ? shutter / late : shutter;
}

// Half of the trail in pixels, for a part that nothing was drawn over later.
bool moving(int2 at, out float2 trail) {
    trail = 0;
    const float depth = depthAt[at];
    if (depth < 0) return false;
    const float m = metres(depth);
    if (abs(metres(sceneAt[at]) - m) > .002 + m * .0005) return false;
    trail = movedAt[at] * size * (exposed() * .5);
    const float len = length(trail);
    // Close-ups: long trails are squeezed towards the limit, not cut off at it, so the faster part keeps the longer trail.
    if (len > longest * .5) trail *= longest * (1 - longest / (4 * len)) / len;
    return true;
}

int2 texel(float2 pixel) { return int2(area.xy + clamp(pixel / size, 0, .99999) * area.zw); }

float2 longer(float2 a, float2 b) { return dot(a, a) >= dot(b, b) ? a : b; }

// The search takes two steps, cells and then tiles: many small loops keep the card far busier than a few long ones.
float2 ps_cells(float4 pos : SV_Position) : SV_Target {
    const float2 corner = floor(pos.xy) * CELL;
    float2 most = 0, trail;
    // Every second pixel both ways is enough to find the longest trail.
    for (int i = 0; i < 16; ++i) {
        if (moving(texel(corner + float2(i & 3, i >> 2) * 2 + .5), trail)) most = longer(most, trail);
    }
    return most;
}

float2 ps_tiles(float4 pos : SV_Position) : SV_Target {
    const float2 corner = floor(pos.xy) * longest;
    const int2 from = int2(corner / CELL), to = int2(min(corner + longest, size - 1) / CELL);
    float2 most = 0;
    [loop] for (int y = from.y; y <= to.y; ++y) {
        [loop] for (int x = from.x; x <= to.x; ++x) most = longer(most, tiles[int2(x, y)]);
    }
    return most;
}

float2 ps_around(float4 pos : SV_Position) : SV_Target {
    float2 most = 0;
    for (int y = -1; y <= 1; ++y) {
        for (int x = -1; x <= 1; ++x) most = longer(most, tiles[max(int2(pos.xy) + int2(x, y), 0)]);
    }
    return most;
}

// How much of the exposure a part with this trail spends `far` pixels away along `dir`.
float reach(float2 trail, float2 dir, float far) { return saturate(abs(dot(trail, dir)) - far + .5); }

// Share of the picture's light that gets through spray, smoke and dust.
float through(int2 at) { return exp(-coverAt[at].x); }

float4 ps_blur(float4 pos : SV_Position) : SV_Target {
    const float2 cell = floor(pos.xy);
    const float3 noise = frac(52.9829189 * frac(float3(dot(cell, float2(.06711056, .00583715)), dot(cell + 47, float2(.00583715, .06711056)),
                                                       dot(cell, float2(.04711056, -.03583715)))));
    // The tiles' borders are frayed, or they would show as straight lines in the blur.
    const float2 around = tiles[int2(clamp(pos.xy + (noise.yz - .5) * (longest * .5), 0, size - 1) / longest)];
    const float4 own = picture[int2(pos.xy)];
    if (dot(around, around) < .16) return own;
    float2 trail;
    const int2 here = texel(pos.xy);
    const bool mine = moving(here, trail);
    const float depth = metres(sceneAt[here]);
    const float clear = through(here);
    const float len = length(trail), most = length(around);
    const float2 second = len > .5 ? trail : around;
    // A moving part mostly follows its own trail. Only what is slow next to something fast has to look out for that.
    const bool follow = len > .5 && noise.y * most < len * 2;

    // Each sample stands for one moment: which colour was at this pixel then?
    const int count = clamp(int(most * .75), 6, 32);
    const float3 base = own.rgb * own.rgb;  // about linear light
    float3 sum = 0;
    float whole = 0;
    [loop] for (int i = 0; i < count; ++i) {
        const float2 along = follow || (i & 1) ? second : around;
        const float2 step = along * ((i + noise.x) * (2.0 / count) - 1);
        const float2 at = pos.xy + step;
        if (any(at < 0) || any(at >= size)) continue;
        const int2 there = texel(at);
        float2 other;
        const bool moves = moving(there, other);
        if (!mine && !moves) continue;
        const float far = length(step);
        const float2 dir = normalize(along);
        const float ahead = depth - metres(sceneAt[there]);  // metres that the other pixel is in front
        float share;
        if (!mine) {
            share = reach(other, dir, far) * saturate((ahead - .02) * 20);
        } else if (moves) {
            share = lerp(reach(trail, dir, far), reach(other, dir, far), saturate(.5 + ahead * 5));
        } else {
            share = reach(trail, dir, far) * saturate((-ahead - .02) * 20);  // moved away: what lies behind shows
        }
        // Spray has its own way: only pixels that show as much of it as this one lend their colour.
        share *= saturate(1.2 - abs(through(there) - clear) * 5);
        const float3 c = picture[int2(at)].rgb;
        sum += c * c * share;
        whole += share;
    }
    // Beside a moving part the pixel keeps its own colour for the moments when nothing covers it. So nothing but tracks and wheels
    // ever spreads, and never over something in front of them. On the part itself, samples that hit something in front say nothing.
    const float3 mixed = mine ? (sum + base * .5) / (whole + .5) : base + (sum - base * whole) / count;
    return float4(sqrt(max(mixed, 0)), own.a);
}
#endif
