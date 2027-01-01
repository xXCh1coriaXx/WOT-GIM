// Water on tanks. wet_shading.py compiles this and inserts it into the game's hull shaders, straight after
// the engine has blended the stickers in. v7 to v12 and the outputs are registers of that shader.
//
// The game's own wet paint is the floor: its bumps break the glint of the sun into sparks, so they stay, and nothing that is
// added may be smoother or mirror more sky. Water shows as darker, richer and glossier paint low on the hull, as runs,
// drops and puddles.
// Places are metres in the tank's own space, from the patched vertex shaders: no seams, and nothing slides when it drives.

#define WATER_MAP_SIZE 1024.0
#define EDGE 70.0               // 1 / the share of the height over which wet turns to dry at the wet line
#define EDGE_RAGGED 0.040       // share of the height that splashes move the line by, in blots
#define SOAK_DARKENS 0.42       // paint that was under water, light paint less; the game's own darkening counts towards it
#define GAME_DARKENS 0.3
#define SOAK_RICH 0.4           // and a little richer in colour
#define FILLS 0.5               // share of the paint's own relief that water evens out
#define SOAK_DULLS 0.45         // share of the mirrored banks that upright soaked plates lose: on dark paint they look like moss
#define WHEEL_GLOSS 0.86
#define WHEEL_DARKENS 0.65
#define WHEEL_GLINT_GLOSS 0.60  // dull enough for a glint of the sun that does not blind

// Seconds since a place came out of the water.
// The phases overlap: streams form while the film still thins out, and run dry one after the other while trickles start.
#define STREAMS_START 0.35
#define STREAMS_FULL 1.25
#define STREAMS_FADE 1.7
#define STREAMS_END 4.8
#define TRICKLES_START 1.5
#define TRICKLES_FULL 3.6
#define TRICKLES_FADE 16.0
#define DRY_START 4.0
#define DRY_OPEN 1.6            // open plates are dry before the last seams are at DRY_ENDS: about 17 s halfway up, 25 s at the bottom
#define DRY_SUN 0.4             // and sooner in the sun
#define CLIMB_MOST 1.3
#define CLIMB_FORD 7.0
#define HIGH_AGE 5.0            // above the deepest waterline there was only spray

#define SHEET_ENDS 1.15         // the closed film is gone by then, sooner at the top and between its streaks
#define SHEET_DRAINS 0.55
#define SHEET_TEARS 0.7
#define SHEET_SPEED 1.50        // metres per second down the plate
#define SHEET_FADES 1.2         // seconds it takes at one place
#define SHEET_DARKENS 0.07      // clear water: the paint shows through
#define SHEET_LENS 0.65         // its thick edge gathers the light
#define SHEET_GLOSS 0.93
#define SHEET_FILLS 0.92        // share of the paint's own relief under it
#define FRONTS 0.50             // metres between the fronts
#define FRONT_TONGUE 0.15
#define FRONT_EDGE 0.050
#define FRONT_TAIL 0.11
#define FRONT_HEIGHT 0.0075
#define FRONT_SURGE 0.06        // each runs a little faster and slower in turn
#define POOL_DARKENS 0.35
#define POOL_GLOSS 0.94
#define POOL_HEIGHT 0.0008
#define SMOOTH 4.0              // blurs fast water: waves finer than the way it moves in a frame would flicker

// Streams and trickles, metres: at most one in each column, half its width, its tail, from one head to the next, and how far
// a head runs before it slows down again.
#define STREAM 0.080, 0.0130, 0.62, 0.80, 0.55
#define TRICKLE 0.070, 0.0048, 0.22, 0.40, 0.16
#ifdef TURRET
#define WAY_TOP 0.9             // metres: about where all water on it starts to run
#else
#define WAY_TOP 1.6
#endif
#define WAY_STEP 0.45           // seconds between the tilts that the proxy remembers (wet_age.h)
#define WAY_MARK 7717           // says that the proxy wrote them
#define ROUND 1.20              // slope at the edge of running water
#define RUN_DARKENS 0.30
#define USUAL_DARKENS .45      // more at the camera's usual distance, where the lens and the glints of a run are finer than a pixel
#define USUAL_WIDER 0.010       // and its head is this many metres wider, or nothing of thin ones would be left there
#define USUAL_LENS 3.0          // and its bright and dark edge are stronger there
#define USUAL_GLINTS 0.5         // a run narrower than a pixel shows this much of all its slopes across at once
#define USUAL_DIMS 0.25         // and the sun in it is less bright, or runs look like dashes of white paint
#define FAR_START 0.020         // metres per pixel: from about 20 m away water only darkens the paint and makes it glossy,
#define FAR_END 0.034           // unless the gunsight brings the tank close
#define RUN_LENS 0.95           // a run is a lens too: it gathers the sun on its far side
#define TRACK_DARKENS 0.20      // the wet path that running water leaves
#define RUN_GLOSS 0.90
#define BEAD 0.014              // metres between still drops, up close
#define BEAD_MAX 0.056          // and from afar, where they merge
#define BEAD_PIXELS 4.0         // about this many pixels between them: 3 to 8
#define BEAD_TILT 0.35          // flat: a steep drop looks like a blister in the paint
#define BEAD_ROUND 0.85         // its real slope, which finds the sun
#define LENS 0.40               // a drop is a lens: bright below, dark above
#define RIM 0.22                // and dark round its edge, which sends the light elsewhere

#define GLINT_GLOSS 0.66        // of water that mirrors the sun: a pixel is wider than the glint
#define GLINT_SPREAD 0.20       // slopes this far from the one that mirrors the sun still show some of it
#define RIPPLES 0.95
#define SPARKLE 0.055           // metres between the sparks that run down with the water
#define STICKER_KEEPS 0.3       // share of the paint's finish a sticker takes over: with more, sparks eat its picture
#define STICKER_SHEDS 0.85      // stickers are smooth: water stays off most of them and the paint below cannot soak
#define WET_MIN 0.004

// Froth: thin and broken, near the waterline and for a moment after the tank comes out.
#define FROTH_HIGH 1.20         // metres above the lake at rest: the wake laps that high
#define FROTH_SIZE 0.80         // metres that the pattern covers before it repeats
#define FROTH_SLIDES 0.30       // metres per second, once out of the water
#define FROTH_ENDS 2.5          // seconds after a place came out
#define FROTH_SOFT 0.38
// At the camera's usual distance the same shreds are too fine to see: there they are larger, denser and stay longer.
#define USUAL_FROTH_SIZE 1.6
#define USUAL_FROTH_ENDS 6.0
#define USUAL_FROTH_MORE 0.31
#define FROTH_COVERS 0.72       // paint shows through the thickest
#define FROTH_WHITE 0.62
#define FROTH_GLOSS 0.38

cbuffer Globals : register(b0) {
    float4 dirtWet : packoffset(DIRT_WET);          // z: depth now, w: wet level, both as a share of the tank's height
    float4 waterLevel : packoffset(WATER_LEVEL);
    float4 wetAge : packoffset(WET_AGE);            // w: unused by the game, filled by the proxy (wet_age.cpp)
    float way0 : packoffset(WET_WAY0);              // the same
    float way1 : packoffset(WET_WAY1);
    float way2 : packoffset(WET_WAY2);
    float way3 : packoffset(WET_WAY3);
    float way4 : packoffset(WET_WAY4);
    float way5 : packoffset(WET_WAY5);
#ifdef TILING
    float4 detailTiling : packoffset(TILING);       // repeats of the detail texture
#endif
}
cbuffer PerFrame : register(b1) {
    float4 frameTime : packoffset(c2);
    float4 sunlight : packoffset(c37);              // direction the light travels in
}
cbuffer PerView : register(VIEW) { float4 camera : packoffset(c65); }
Texture2D waterMap : register(WATER_MAP);           // z: height of water, every value equally common, so 1 - z is a share of the area
SamplerState wrap : register(WRAP);
#ifdef OCCLUSION
Texture2D occlusion : register(OCCLUSION);
#endif

struct Input {
    float4 position : SV_Position;
    float2 uv : TEXCOORD0;
    float4 N : TEXCOORD1;               // w of these three: place on the tank, x to its right, y up, z ahead
    float4 T : TEXCOORD2;
    float4 B : TEXCOORD3;
    float4 world : TEXCOORD4;
    float4 motion : TEXCOORD5;          // w: how far the plate faces the tank's side
    float4 albedoWet : TEXCOORD6;       // with stickers; w: how wet this pixel is
    float4 finish : TEXCOORD7;          // x gloss, y metal
    float4 normal : TEXCOORD8;          // tangent space
    float4 below : TEXCOORD9;           // x: dirt texture, y: height as a share of the tank's
    float4 paintSticker : TEXCOORD10;   // w: sticker opacity
    float4 paintFinish : TEXCOORD11;    // finish without stickers
};
struct Output {
    float4 albedo : SV_Target0;
    float4 finish : SV_Target1;
    float4 normal : SV_Target2;
};

// A film of water that mirrors the sun into the camera: its normal is the direction halfway between them. The game then
// lights the glint itself and leaves it out in shadows.
float3 towardsSun(Input i) {
    return normalize(camera.xyz - i.world.xyz) - sunlight.xyz;
}
float3 onPaint(Input i, float3 way) {
    return float3(dot(way, i.T.xyz), dot(way, i.B.xyz), dot(way, i.N.xyz));
}

#ifdef CHASSIS
// Wheels and tracks are dark, small and always moving: no drops or runs to see there, only soaked and glistening.
void addWater(Input i, inout Output o) {
    float left = max(dirtWet.z, dirtWet.w * saturate(dirtWet.w * DRAIN_SLOPE + DRAIN_START));
    float below = left * (WET_REACH + WET_RAGGED * i.below.x) - i.below.y;
    [branch] if (below <= -.5 / EDGE) return;
    float gone = saturate((.9 - dirtWet.z / dirtWet.w) * 6);
    // The dirt texture keeps some places wet for longer.
    float soaked = saturate(below * EDGE + .5) * saturate((.7 + .6 * i.below.x - (1.6 - 2.6 * dirtWet.w) * gone) * 2.5) * saturate((DRY_ENDS - (asuint(wetAge.w) & 0x3FFFF) / 1024.0) / DRY_FADE);
    // Wet rubber and steel are nearly black, with the sun on every rim that turns towards it.
    o.albedo.xyz *= 1 - WHEEL_DARKENS * soaked * (1 - i.albedoWet.w * .5);
    o.finish.x = max(o.finish.x, WHEEL_GLOSS * soaked);
    float3 halfway = onPaint(i, towardsSun(i));
    float glint = saturate(dot(i.normal.xyz, halfway) * 3.2 - .2 - 1.6 * dot(halfway, halfway)) * soaked;
    o.normal.xyz = lerp(o.normal.xyz, halfway * .55, glint);
    o.finish.x = lerp(o.finish.x, WHEEL_GLINT_GLOSS, glint);
}
#else
// Height and slope of the water map. One repeat covers size.x metres across the flow and size.y along it.
float3 water(float2 place, float2 size, float footprint) {
    float lod = max(0, log2(footprint * WATER_MAP_SIZE / size.x)), away = exp2(lod) * 2 / WATER_MAP_SIZE;
    float2 at = place / size;
    float here = waterMap.SampleLevel(wrap, at, lod).z;
    return float3(here, (float2(waterMap.SampleLevel(wrap, at + float2(away, 0), lod).z,
                                waterMap.SampleLevel(wrap, at + float2(0, away), lod).z) - here) / (away * size));
}

float3 hash(float2 p) {
    float3 q = frac(p.x * float3(.7549, .5698, .6711) + p.y * float3(.5497, .3279, .8566) + .1);
    return frac(q * q.yzx * 157.3 + q.zxy);
}

// Seconds since this height came out of the water: 0 at the waterline, and the most where the water stood highest.
float ageAt(float height) {
    uint clock = asuint(wetAge.w);      // 18 bits: since the tank left the water, 8: how long that took, 6: the greatest depth
    float since = (clock & 0x3FFFF) / 1024.0, climb = (clock >> 18 & 0xFF) / 16.0, high = (clock >> 26) / 63.0;
    if (!clock) {
        // No proxy: guess from the level, which the game dries from about .76 within 100 s.
        since = 100 * pow(saturate((.76 - dirtWet.w) * 1.333), 1.333) * saturate((.1 - dirtWet.z) * 33.4);
        climb = 1.5;
        high = dirtWet.w;
    }
    // Water from above still runs over what came out first, so a slow way out counts as a quick one, but standing in a ford does not.
    climb = min(climb, CLIMB_MOST) + max(climb - CLIMB_FORD, 0);
    return since + climb * saturate((height - dirtWet.z) / max(high - dirtWet.z, .02)) + HIGH_AGE * saturate((height - high) * 10);
}

// From 0 up close to 1 at the camera's usual distance.
float usual(float footprint) { return smoothstep(.005, .013, footprint); }

// How far sideways water gets on a metre of its way down the plate, and how that changed while the tank tilted, turned, sped up
// or braked. What ran by then keeps its way, so threads get a bend where their heads were.
struct Way {
    float now, start;       // start: seconds since the newest change was complete, negative while it goes on
    float4 newer, older;    // by how much each step back in time differs from the one after it
    bool bends;
    float still;            // turned(0)
};
float turned(Way way, float since) {
    // In steps: each change comes in evenly over one step and stays. So its sum grows as x * x / 2, then as x - 1 / 2.
    float4 a = (since - way.start) / WAY_STEP - float4(0, 1, 2, 3), b = a - 4, m = saturate(a), n = saturate(b);
    return WAY_STEP * (dot(m * (.5 * m - 1) + max(a, 0), way.newer) + dot(n * (.5 * n - 1) + max(b, 0), way.older));
}
float4 steps(float packed) {
    return (int4(asuint(packed) << uint4(24, 16, 8, 0)) >> 24) / 200.0;
}
// Metres sideways of water that ran by here `since` seconds ago, after it had come `down` metres at this pace.
float aside(Way way, float pace, float down, float since) {
    float x = way.now * down;
    [branch] if (way.bends) x += pace * (turned(way, since + down / pace) - turned(way, since));
    return x;
}
// The same for water that is here now.
float aside(Way way, float pace, float down) {
    float x = way.now * down;
    [branch] if (way.bends) x += pace * (turned(way, down / pace) - way.still);
    return x;
}

struct Runs {
    float2 lean;            // of the water's surface, across and up
    float water, track;
};

// Water that runs down in threads which wander, part and join, each with a round head and a tail that thins out.
// place: across the plate and up. busy: share of the columns that carry one. pace: metres per second of a middling one.
//
// A head falls until the drag of the paint holds its weight, so thick ones are fast and run nearly evenly. Thin ones stick,
// gather water, let go, speed up from rest and get caught again.
Runs thread(float2 place, Way way, float cell, float column, float radius, float tail, float every, float stride, float busy, float pace, float footprint) {
    Runs runs = (Runs)0;
    float3 own = hash(float2(cell, column * 100));
    busy = saturate((busy - own.z) * 3);
    [branch] if (busy > 0) {
        float heavy = frac(own.x * 7.3 + own.y);
        heavy *= heavy;             // a few thick ones among many thin ones
        pace *= lerp(.45, 2, heavy);
        stride *= lerp(.6, 1.4, own.y);
        float turns = frameTime.x * pace / stride + own.y * 7, sticks = .7 * (1 - heavy), loose = saturate((frac(turns) - sticks) / (1 - sticks));
        float fallen = lerp(loose * loose * (2 - loose), loose, .8 * heavy), behind = (frac(turns) - fallen) * stride;     // an even run
        float turn = (place.y + (floor(turns) + fallen) * stride) / every + own.y * 7;
        float knot = place.y / (column * lerp(1.5, 3, own.y)) + own.x * 9;
        float2 at = frac((floor(knot) + float2(0, 1)) * .7549 + own.y);
        at = frac(at * at * 97.3) - .5;
        float middle = place.x - (cell + .5 + .3 * (own.x - .5) + .26 * lerp(at.x, at.y, smoothstep(0, 1, frac(knot)))) * column;
        // Two threads that join on their way down, one ahead of the other.
        float apart = column * .13 * saturate(1.6 * sin(place.y / column * .55 + own.x * 40) - .3);
        float blur = .6 * footprint, reach = 2.3 * radius + 2 * USUAL_WIDER * usual(footprint) + blur, down = WAY_TOP - place.y;
        float off = middle - aside(way, pace, down, (behind + frac(turn) * every) / pace);
        float side = off < 0 ? -1 : 1;
        float ahead = (off > 0) * .4 * saturate(apart / radius);
        turn += ahead;
        float above = frac(turn) * every;       // metres above the lower end of the head
        [branch] if (way.bends && ahead > 0) off = middle - aside(way, pace, down, (behind + above) / pace);
        float beside = abs(abs(off) - apart);
        [branch] if (beside < reach) {
            side *= abs(off) < apart ? -1 : 1;
            radius = radius * lerp(.75, 1.35, heavy) + USUAL_WIDER * usual(footprint);
            float2 each = frac(floor(turn) * float2(.5698, .3279) + own.x * 7);
            float size = radius * lerp(.7, 1.15, each.x);
            // Held back it is round, on its way it is long.
            float runsFree = loose * (1 - loose) * 4;
            float thin = saturate(1 - above / (tail * lerp(.25, 1, each.y) * lerp(.7, 1.15, runsFree))), head = saturate(1 - above / (size * lerp(4, 6, runsFree)));
            float width = size * (.45 + .35 * thin + lerp(.68, .5, runsFree) * head) * (1 + .18 * sin(place.y * .45 / size + own.y * 30));
            float end = saturate(above / (1.4 * size));
            width *= sqrt(end * (2 - end));     // round below
            float u = beside / max(width, blur);
            busy *= saturate(width / blur);
            // Softer below when fast: the game's smoothing would keep every step of a hard edge.
            runs.water = saturate((1 - u * u) * 1.5) * sqrt(thin) * saturate(above / max(.7 * size, .02 * pace)) * busy;
            runs.lean = float2(side * min(u, 1), lerp(.3 * sin(above * .9 / size + own.x * 50), clamp(above / (1.5 * size) - 1, -1, 1), head)) * ROUND * runs.water;
            runs.track = saturate(1.3 - 1.3 * u * u) * busy * (1 - above / every);
        }
    }
    return runs;
}

Runs running(float2 place, Way way, float column, float radius, float tail, float every, float stride, float busy, float pace, float up, float footprint) {
    // Steeper plates are faster, in three fixed speeds: one that changed smoothly would shift every head at once. Water hides
    // where the speed changes.
    pace *= up > .75 ? .35 : up > .45 ? .7 : 1;
    busy *= saturate(abs(up - .75) * 60) * saturate(abs(up - .45) * 60);
    float across = (place.x - aside(way, pace, WAY_TOP - place.y)) / column, cell = floor(across);
    Runs runs = thread(place, way, cell, column, radius, tail, every, stride, busy, pace, footprint);
    // Bends differ with the pace, and lead into the next column.
    [branch] if (way.bends) {
        Runs next = thread(place, way, cell + (across - cell < .5 ? -1 : 1), column, radius, tail, every, stride, busy, pace, footprint);
        if (next.water > runs.water) { runs.water = next.water; runs.lean = next.lean; }
        runs.track = max(runs.track, next.track);
    }
    return runs;
}

// Lower edge of one front, metres below its mean: wide round tongues with cusps between them.
float tongues(float x, float front) {
    float3 own = hash(float2(front, 3));
    x = x * lerp(1.1, 1.9, own.x) + own.y * 9;
    float round = sin(3.14 * (x + .22 * sin(x * 2.3 + own.z * 6)));
    return FRONT_TONGUE * (.65 + .35 * sin(x * 1.3 + own.z * 9)) * sqrt(round * round + .04) + .05 * sin(x * 1.7 + own.z * 20)
        + FRONT_SURGE * sin(frameTime.x * lerp(3, 7, own.z) + own.y * 20);
}

// The closed film that pours off at first. It is smooth as glass but for a few fronts that slide down fast, thick at their
// round lower edge and thin behind it, and it tears from the top, where the streams then run on.
// drained: share of the wet height below this place. x: thickness, yz: lean, w: how much it gathers the light on the paint.
float4 sheet(float2 place, float age, float drained, float footprint) {
    float streaks = waterMap.SampleLevel(wrap, (place + float2(0, .5 * frameTime.x)) / float2(.55, 5), max(0, log2(footprint * SMOOTH * WATER_MAP_SIZE / .55))).z;
    float film = smoothstep(0, 1, saturate((SHEET_ENDS + .35 * SHEET_FADES + SHEET_TEARS * (streaks - .5) - SHEET_DRAINS * drained - age) / SHEET_FADES));
    [branch] if (film <= 0) return 0;
    float at = (place.y + SHEET_SPEED * frameTime.x) / FRONTS, front = floor(at + (FRONT_TONGUE + .05) / FRONTS);
    float above = (at - front) * FRONTS + tongues(place.x, front);
    if (above < 0) { front -= 1; above = (at - front) * FRONTS + tongues(place.x, front); }
    float aslant = (tongues(place.x + .01, front) - tongues(place.x, front)) * 100;
    float edge = max(FRONT_EDGE, 1.5 * footprint), rise = saturate(above / edge), tail = exp(-above / FRONT_TAIL);
    float high = rise * rise * (3 - 2 * rise) * tail, climbs = (6 * rise * (1 - rise) / edge - rise * rise * (3 - 2 * rise) / FRONT_TAIL) * tail;
    float calm = film * lerp(.55, 1.25, frac(front * .7549)) * saturate((2 - age) * .8);
    return float4(film * (.75 + .25 * high), -float2(aslant, 1) * climbs * FRONT_HEIGHT * calm, high * calm);
}

// Specks and shreds of froth, which gather in some places and leave others bare: three sizes of the same noise, turned and shifted.
float froths(float2 place, float amount, float footprint) {
    place += .010 * sin(place.yx * 11 + frameTime.x * float2(.9, 1.3));
    float lod = log2(footprint * WATER_MAP_SIZE / FROTH_SIZE);
    float fine = waterMap.SampleLevel(wrap, place.yx * (6.7 / FROTH_SIZE) + .37, max(0, lod + 2.75)).z;
    float2 turned = float2(.8 * place.x - .6 * place.y, .6 * place.x + .8 * place.y) / FROTH_SIZE;
    float broad = .40 * waterMap.SampleLevel(wrap, turned * .41, max(0, lod - 1.3)).z + .28 * waterMap.SampleLevel(wrap, turned * 2.3 + .19, max(0, lod + 1.2)).z;
    return smoothstep(0, FROTH_SOFT, amount + .03 - broad - .32 * fine) * (.5 + .5 * fine);
}

// Water that stays on level plates: puddles that shrink, with slow ripples while the tank still drips. x: depth, yz: slope.
float3 resting(float2 place, float cover, float pour, float footprint) {
    float time = frameTime.x;
    float depth = saturate((waterMap.SampleLevel(wrap, (place + .31) / 7, max(0, log2(footprint * WATER_MAP_SIZE / 7))).z - 1.3 + cover) * 3);
    [branch] if (depth <= 0) return 0;
    float3 ripple = water(place + float2(.045, .03) * time, 1.6, footprint * SMOOTH);
    return float3(depth, ripple.yz * (1 + 2 * pour) * POOL_HEIGHT);
}

void addWater(Input i, inout Output o) {
    // Derivatives first: the driver may run these on dry tanks too, and they have to come before the first way out.
#ifdef TILING
    float2 paint = i.uv * detailTiling.xy * 1.21;       // metres on the paint
#endif
    float3 spanX = ddx(i.world.xyz), spanY = ddy(i.world.xyz);
    float3 placeX = ddx(float3(i.N.w, i.B.w, i.T.w)), placeY = ddy(float3(i.N.w, i.B.w, i.T.w));
    float2 bend = fwidth(float2(i.N.y, i.N.x - i.N.z * .6));
    // The wet line follows the depth, splashes over the turret, and falls as the tank dries. Level faces hold water for longer.
    float left = max(dirtWet.z, dirtWet.w * saturate(dirtWet.w * DRAIN_SLOPE + DRAIN_START));
    float deck = saturate(i.N.y * 6 - 5) * saturate((left - DECK_DRY) * DECK_FADE);
    left += saturate((left - SPLASH_START) * SPLASH_RISE);
    left += deck * saturate(DECK_LEVEL - left);
    float top = left * (WET_REACH + WET_RAGGED * i.below.x), below = top - i.below.y, lake = saturate((i.world.y - waterLevel.x) * 20);
    [branch] if (below <= -.5 * (EDGE_RAGGED + 1 / EDGE)) return;

    float3 N = normalize(i.N.xyz);
    float footprint = sqrt(length(spanX) * length(spanY)) * 1.7 + 1e-5;      // metres per pixel, on the soft side
    float close = 1 - smoothstep(FAR_START, FAR_END, footprint);
    float up = N.y, facing = abs(i.motion.w), ahead = sqrt(saturate(1 - facing * facing - up * up));
    float level = saturate(up * 9 - 7.2), flat = saturate(2 - .045 * (bend.x + bend.y) / footprint);      // no drops on pipes
    float2 plan = float2(i.N.w, i.B.w), plate = float2(facing > ahead ? plan.y : plan.x, i.T.w);    // across the plate and up
    float2 uphill = float2(i.T.y, -i.B.y);      // on the paint, short on flat plates
    // Out of the water it first pours off as a sheet, which tears into streams. What stays are trickles and drops.
    float age = ageAt(i.below.y), dryness = saturate((age - DRY_START) / (DRY_ENDS - DRY_START)), pour = saturate(1.3 - age);

    // Low parts were under water longest. High ones keep the game's own look and only carry drops.
    float height = i.below.y, low = saturate((.66 - height) * 5), bare = 1 - STICKER_SHEDS * i.paintSticker.w;
    // Splashes leave blots along the wet line.
    float2 waves = sin(float2(plan.x + plan.y, plate.y + .4 * plan.x) * float2(6.1, 8.3) + 2 * sin(float2(plate.y, plan.y) * float2(3.7, 4.9)));
    float blots = .5 + .25 * (waves.x + waves.y);
    float damp = saturate((below + (blots - .5) * EDGE_RAGGED) * EDGE + .5), wet = damp * max(i.albedoWet.w, saturate(below * WET_FADE) * low);

    // Only plates that lean back mirror the sky. Water on upright ones would mirror the banks, which looks like moss.
    // Running water reaches higher up the hull than soaked paint, and every slope that is not nearly level.
    float steep = saturate(up * 3 + 2.2) * saturate((.97 - up) * 12), reach = saturate((.85 - height) * 5);
    float soaked = 0, hollow = 0, source = 0, pool = 0, film = 0, thick = 0, run = 0, track = 0, bead = 0, lens = 0;
    float2 lean = 0;                // of the water's surface, across the plate and up
    [branch] if (reach * damp > 0) {
        // Hollows, seams and the foot of fittings hold water: the occlusion map is darker there than uphill of them.
#ifdef OCCLUSION
        [branch] if (close > 0) {
            float2 metre = 1 / (detailTiling.xy * 1.21);      // one metre in texture coordinates
            float mip = log2(dot(metre, metre)) * .5 + 10.5;  // as if all were 2048 wide: asking costs as much as a sample
            float dark = occlusion.SampleLevel(wrap, i.uv + uphill * metre * .2, mip - 3).y - occlusion.SampleLevel(wrap, i.uv, mip - 4).y;
            hollow = saturate(dark * 5 - .1) * close;
            source = saturate(-dark * 5 - .1);      // below one, where its water comes out again
        }
#endif
        // Drying leaves islands: open, sunny and level places go first, then the lowest plates, and hollows and seams last.
        float holds = .8 * saturate(1 - height / .60) + .11 + .45 * (blots - .3) + .65 * max(hollow, .6 * source) - .35 * saturate(up);
        float dries = dryness * (DRY_OPEN + DRY_SUN * saturate(-dot(N, sunlight.xyz)) * (1 - hollow));
        soaked = damp * low * saturate((holds - dries + .44) * 4);
        [branch] if (level > 0) {
            float3 here = resting(plan, .70 - .42 * dryness, pour, footprint) * level;
            pool = here.x * wet * low;
            lean -= here.yz * pool;
        }
    }

    float runs = damp * lake * bare * flat * steep * reach * close * (dryness < 1);
    [branch] if (runs > 0) {
        // Gravity along the plate, as steps on the screen, and how far across the plate water gets on a metre of its way down.
        // Lengths come from the place on the tank: places in the world are large numbers, whose differences are too coarse.
        float3 gram = float3(dot(placeX, placeX), dot(placeX, placeY), dot(placeY, placeY));
        float2 fall = float2(gram.z * spanX.y - gram.y * spanY.y, gram.x * spanY.y - gram.y * spanX.y);
        float2 downX = facing > ahead ? placeX.yz : placeX.xz, downY = facing > ahead ? placeY.yz : placeY.xz;
        float2 down = fall.x * downX + fall.y * downY;
        float slant = clamp(down.x / max(abs(down.y), 1e-20) * (down.y < 0 ? -1 : 1), -1, 1);
        // Driving pushes too. The proxy adds that, and what the hull's tilt was before, as level directions in the world: turrets point
        // elsewhere. Flatter plates turn water further.
        float2 sideways = normalize(float2(N.z, -N.x) + 1e-5), across = spanX.xz * downY.y - spanY.xz * downX.y;
        if (dot(across, sideways) * (downX.x * downY.y - downY.x * downX.y) < 0) sideways = -sideways;
        uint mark = asuint(way1);
        sideways *= (mark >> 16 == WAY_MARK) * max(facing, ahead) / (sqrt(facing * facing + ahead * ahead + 1e-5) * max(1 - up * up, .3));
        Way way;
        way.now = clamp(dot(sideways, (int2(asuint(way0) << uint2(16, 0)) >> 16) / 16384.0) - slant, -1.5, 1.5);
        way.start = (mark & 0xFFFF) / 65536.0 - WAY_STEP;
        way.newer = sideways.x * steps(way2) + sideways.y * steps(way4);
        way.older = sideways.x * steps(way3) + sideways.y * steps(way5);
        way.bends = dot(abs(way.newer) + abs(way.older), 1) > .02;
        way.still = turned(way, 0);
        [branch] if (age < SHEET_ENDS + .35 * SHEET_FADES + .5 * SHEET_TEARS) {
            float4 flow = sheet(float2(plate.x - aside(way, SHEET_SPEED, WAY_TOP - plate.y), plate.y), age, saturate(height / max(left, .1)), footprint) * runs;
            film = flow.x;
            thick = flow.w;
            lens = thick * SHEET_LENS;
            lean += flow.yz;
        }
        float streams = .9 * smoothstep(STREAMS_START, STREAMS_FULL, age) * (1 - smoothstep(STREAMS_FADE, STREAMS_END, age));
        float trickles = .85 * smoothstep(TRICKLES_START, TRICKLES_FULL, age) * (.25 + .75 * saturate(1 - (age - 4) / TRICKLES_FADE + source)) * (.8 + .8 * source) * (1 - dryness);
        [branch] if (streams > 0) {
            Runs big = running(plate, way, STREAM, streams * (.9 + .3 * source), .55, up, footprint);
            run = big.water * runs * (1 - .7 * film);
            lean += big.lean * runs * (1 - .7 * film);
            track = big.track * runs;
        }
        [branch] if (trickles > 0) {
            Runs fine = running(plate + .31, way, TRICKLE, trickles, .10, up, footprint);
            lean += fine.lean * runs * (1 - run);
            run = max(run, fine.water * runs);
            track = max(track, fine.track * runs);
        }
    }

    // Froth gathers in a ragged line along the water. What comes out takes some along, mostly on fronts, on streams and in hollows,
    // until it runs off.
    float froth = 0;
    [branch] if (reach * damp * close > 0 && age < USUAL_FROTH_ENDS) {
        float wide = smoothstep(.0035, .0085, footprint), afloat = saturate(dirtWet.z * 10), ragged = saturate(1 - (i.world.y - waterLevel.x) / (FROTH_HIGH * (.5 + blots)));
        float fresh = age / lerp(FROTH_ENDS, USUAL_FROTH_ENDS, wide);
        fresh = saturate(1 - fresh * fresh);
        float amount = fresh * max(afloat * (min(1.25 * ragged, .72) + .3 * hollow * saturate(ragged * 3)), (.48 * fresh * (.55 + .6 * blots) + .12 * thick + .30 * run + .25 * track + .35 * hollow) * low);
        [branch] if (amount > .05) {
            float2 from = up > .75 ? plan : float2(plate.x, plate.y * .7 + FROTH_SLIDES * age);
            [branch] if (wide < 1) froth = froths(from, amount, footprint) * (1 - wide);
            [branch] if (wide > 0) froth += froths(from / USUAL_FROTH_SIZE, amount + USUAL_FROTH_MORE * fresh, footprint / USUAL_FROTH_SIZE) * wide;
            froth *= close * lake * damp * flat * saturate(amount * 4);
        }
    }

    float2 tiltPaint = 0;
    // Drops need wet paint above the lake that is not under running water.
    float many = wet * lake * bare * flat * saturate(up * 4 + 1.6) * (1 - film) * (1 - pool) * (1 - run) * close * (dryness < 1);
    [branch] if (many > 0) {
#ifdef TILING
        // More of them in hollows, below them, and on ledges, where the relief of the paint leans up.
        many *= .85 + .5 * max(hollow, source) + .4 * saturate(dot(i.normal.xy, float2(i.T.y, i.B.y)) * 3 - .2);
        many *= saturate((1 - dryness) * (1.5 + 1.5 * max(hollow, source)));
        // Still drops stay behind, in a grid. From afar only larger ones show, so the grid grows with the pixels: every patch
        // changes size at a distance of its own and hides its drops while it does. Whole patches stay bare, others are crowded.
        float patch = frac(dot(floor(paint / BEAD_MAX), float2(.7549, .5698)));
        many *= saturate(1.5 * frac(patch * 7.3) - .35) * saturate(2.2 - footprint * BEAD_PIXELS / BEAD_MAX);
        [branch] if (many > 0) {
            float scale = footprint * (BEAD_PIXELS / BEAD) * (.7 + .3 * patch), size = BEAD * (scale < 1 ? 1 : scale < 2 ? 2 : 4);
            float2 cell = paint / size;
            float3 random = hash(floor(cell) + size * 1000);
            // A few larger drops among many small ones, each with its own crooked outline. Up close none is as large as a rivet.
            float spot = .09 + .17 * random.z * random.z * random.z;
            float2 from = (frac(cell) - .5 - (.5 - 1.5 * spot) * (random.xy * 2 - 1)) / spot;
            from.x += 1.2 * from.y * (random.x - .5);
            from -= uphill * dot(from, uphill) * (.5 + .25 * random.y);            // hangs: longer down the plate
            float far = dot(from, from), down = dot(from, uphill);
            bead = saturate(3 * (1 - far)) * saturate((many - frac(random.x * 7 + random.y * 5)) * 8)
                * saturate(11 * min(abs(scale - 1), abs(scale * .5 - 1)));
            tiltPaint = from * bead * BEAD_TILT;
            lens -= (max(.7 * down, 0) * LENS + RIM * saturate(far * 1.6 - .6)) * bead;
        }
#endif
    }

    // On the paint: uphill and, on plates that are not level, at a right angle to it. Left and right may be swapped there.
    lean *= lake;
    if (up < .9) lean = uphill * lean.y + float2(uphill.y, -uphill.x) * lean.x;
    [branch] if (run > 0) lens += RUN_LENS * (1 + USUAL_LENS * usual(footprint)) * run * dot(float2(-lean.x, lean.y), onPaint(i, -sunlight.xyz).xy);

    // High up, where the sun sparkles in the game's wet paint, drops only add to it.
    lens *= .25 + .75 * low;
    tiltPaint *= (.4 + .6 * low) * damp;

    // The light that paint scatters gets darker; bare metal only mirrors, and keeps it.
    float metal = o.finish.y, grey = dot(o.albedo.xyz, float3(.3, .6, .1)), pale = saturate(grey), game = GAME_DARKENS * i.albedoWet.w;
    float soak = saturate((1 - SOAK_DARKENS * (1 - .25 * pale) * soaked) * (1 + game + 1.43 * game * game));    // over 1 - game
    float3 shades = 1 - bare * (1 - .35 * pale) * float3(max((RUN_DARKENS + USUAL_DARKENS * usual(footprint)) * run, .40 * hollow * soaked), SHEET_DARKENS * film, POOL_DARKENS * pool);
    float shade = lerp(1, soak, bare) * shades.x * shades.y * shades.z * (1 - TRACK_DARKENS * track * (1 - run)) * (1 + lens * damp);
    o.albedo.xyz = max(0, lerp(grey, o.albedo.xyz, 1 + SOAK_RICH * soaked * (1 - metal)))
        * lerp(shade, 1 - SOAK_DULLS * max(soaked, run) * (1 - level), metal);
    bead *= damp;
    o.finish.x = max(o.finish.x, lerp(lerp(lerp(o.finish.x, SHEET_GLOSS, film), RUN_GLOSS, max(run, bead * low)), POOL_GLOSS, pool));

    o.albedo.xyz = lerp(o.albedo.xyz, FROTH_WHITE, froth * FROTH_COVERS);
    o.finish.xy = lerp(o.finish.xy, float2(FROTH_GLOSS, 0), froth * .8);

    float2 under = i.normal.xy * (1 - max(max(max(.95 * pool, SHEET_FILLS * film), .7 * run), FILLS * soaked)) + float2(lean.x, -lean.y);
    tiltPaint.y = -tiltPaint.y;
    o.normal.xy = under + tiltPaint;

    // Water mirrors the sun where its surface leans halfway from the sun to the camera. That slope is known, and so is the one the
    // water has here. The game then lights the glint itself: none in shadows, and in the colour of its sun.
    float water = max(max(film, saturate(2 * run)), max(bead * (.3 + .7 * low), pool)) * (1 - froth);
    [branch] if (water > 0) {
        float3 halfway = onPaint(i, towardsSun(i));
        float2 astray = (under + tiltPaint * (BEAD_ROUND / BEAD_TILT)) / max(i.normal.z, .2) - halfway.xy / max(halfway.z, .05);
        // Small ripples that no pixel shows travel along running water, so it has every slope along the way it runs.
        astray -= uphill * (dot(astray, uphill) / max(dot(uphill, uphill), .01) * RIPPLES * run);
        astray *= 1 - USUAL_GLINTS * run * usual(footprint);
        float glint = saturate(1 - dot(astray, astray) / (GLINT_SPREAD * GLINT_SPREAD * (1 + 4 * bead + 24 * max(run, thick))));
        float spark = sin((plate.y + .45 * frameTime.x) * (6.28 / SPARKLE) + 3 * sin(plate.y * 23 + plate.x * 31));
        glint *= 1 - run * saturate(1.5 - footprint * (3 / SPARKLE)) * (.45 - .45 * spark);
        glint *= glint * water * saturate(-5 * dot(N, sunlight.xyz)) * saturate(halfway.z * 4) * (1 - USUAL_DIMS * max(run, bead) * usual(footprint));
        o.normal.xyz = lerp(o.normal.xyz, normalize(halfway), glint);
        o.finish.x = lerp(o.finish.x, GLINT_GLOSS, glint);
    }
}
#endif

Output main(Input i) {
    // The game gives stickers a fixed dull finish and never wets them, so they seem to float above the hull.
    // Give them some of the finish of the paint below.
    float sticker = i.paintSticker.w;
    [branch] if (sticker > .002) i.finish.xy = lerp(i.finish.xy, i.paintFinish.xy, sticker * STICKER_KEEPS);
    Output o;
    o.albedo = i.albedoWet;
    o.finish = i.finish;
    o.normal = i.normal;
    [branch] if (dirtWet.w > WET_MIN) addWater(i, o);
    return o;
}
