// Water on tanks. wet_shading.py compiles this and inserts it into the game's hull shaders, straight after
// the engine has blended the stickers in. v7 to v12 and the outputs are registers of that shader.
//
// The game's own wet paint is the floor: its bumps break the glint of the sun into sparks, so they stay, and nothing that is
// added may be smoother or mirror more sky. Water shows as darker, richer and glossier paint low on the hull, as runs,
// drops and puddles.
// Places are metres in the tank's own space, from the patched vertex shaders: no seams, and nothing slides when it drives.

#define WATER_MAP_SIZE 1024.0
#define SHEET_LEVEL 0.60        // above this wet level water still pours off: half the tank was under water seconds ago
#define RUNS_LEVEL 0.40         // below this one no drop creeps any more
#define EDGE 70.0               // 1 / the share of the height over which wet turns to dry at the wet line
#define EDGE_RAGGED 0.040       // share of the height that splashes move the line by, in blots
#define SOAK_DARKENS 0.50       // paint that was under water, light paint less; the game's own darkening counts towards it
#define GAME_DARKENS 0.3
#define SOAK_RICH 0.4           // and a little richer in colour
#define RUN_DARKENS 0.18        // below running water, on top of that
#define SOAK_DULLS 0.45         // share of the mirrored banks that upright soaked plates lose: on dark paint they look like moss
#define RUN_GLOSS 0.88
#define RUN_GLINT 0.05          // light in the bulge of a run, on the side towards the top of the slope
#define WHEEL_GLOSS 0.86
#define WHEEL_DARKENS 0.65
#define GLINT_GLOSS 0.60        // dull enough for a glint of the sun that does not blind
#define THICK_DARKENS 0.17      // below water thicker than the bumps of the paint
#define THICK_GLOSS 0.89
#define THICK_FLATTENS 0.4
#define FALL_BULGE 25.0         // slope at the edge of falling water
#define POOL_DARKENS 0.35
#define POOL_GLOSS 0.94
#define SHEET_SPEED 0.80        // metres per second down the plate
#define SMOOTH 4.0              // blurs fast water: waves finer than the way it moves in a frame would flicker
#define SHEET_HEIGHT 0.0045     // metres
#define POOL_HEIGHT 0.0008
#define COLUMN 0.11             // metres; at most one row of creeping drops in each
#define TRACK 0.011             // metres, half the width of the track they leave
#define TRACK_DARKENS 0.35
#define DROP_MIN 0.0032         // metres, half the width of a drop that runs down a track; four times as long
#define DROP_MAX 0.0075
#define DROP_TAIL 0.05          // metres from its lower end to where its tail has faded
#define DROP_TILT 0.7
#define DROP_GLOSS 0.90
#define LENS 0.55               // a drop is a lens: bright below, dark above
#define RIM 0.30                // and dark round its edge, which sends the light elsewhere
#define GLINT 0.10              // the one bright spot in a drop, the colour of the light: a mirror would show the banks
#define BEAD 0.014              // metres between still drops, up close
#define BEAD_MAX 0.056          // and from afar, where they merge
#define BEAD_PIXELS 4.0         // about this many pixels between them: 3 to 8
#define BEAD_TILT 0.35          // flat: a steep drop looks like a blister in the paint
#define STICKER_KEEPS 0.3       // share of the paint's finish a sticker takes over: with more, sparks eat its picture
#define STICKER_SHEDS 0.85      // stickers are smooth: water stays off most of them and the paint below cannot soak
#define WET_MIN 0.004

cbuffer Globals : register(b0) {
    float4 dirtWet : packoffset(DIRT_WET);          // z: depth now, w: wet level, both as a share of the tank's height
    float4 waterLevel : packoffset(WATER_LEVEL);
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
    float soaked = saturate(below * EDGE + .5) * saturate((.7 + .6 * i.below.x - (1.6 - 2.6 * dirtWet.w) * gone) * 2.5);
    // Wet rubber and steel are nearly black, with the sun on every rim that turns towards it.
    o.albedo.xyz *= 1 - WHEEL_DARKENS * soaked * (1 - i.albedoWet.w * .5);
    o.finish.x = max(o.finish.x, WHEEL_GLOSS * soaked);
    float3 halfway = onPaint(i, towardsSun(i));
    float glint = saturate(dot(i.normal.xyz, halfway) * 3.2 - .2 - 1.6 * dot(halfway, halfway)) * soaked;
    o.normal.xyz = lerp(o.normal.xyz, halfway * .55, glint);
    o.finish.x = lerp(o.finish.x, GLINT_GLOSS, glint);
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

// Clear water that pours down a steep plate along the runs: waves of it travel down paths that stay. x of place runs across,
// y up. ridge: how strong the run is here, aside: a little beside it. x: thickness, yz: slope of its surface,
// w: its crests.
float4 falling(float2 place, float ridge, float aside, float pour, float footprint) {
    float time = frameTime.x;
    float wave = waterMap.SampleLevel(wrap, (place + float2(.03, SHEET_SPEED * time)) / float2(.9, 3.6), max(0, log2(footprint * SMOOTH * WATER_MAP_SIZE / .9))).z;
    float level = .45 * wave + .55 * pour - .80;
    float thick = saturate((ridge + level - .07) * 12) * saturate(pour * 8);
    [branch] if (thick <= 0) return 0;
    // Round at its edges, and uneven on top.
    float3 small = water(place + float2(.05 * ridge, SHEET_SPEED * .8 * time), float2(.45, 2.8), footprint * .5 * SMOOTH);
    return float4(thick, float2(clamp((aside - ridge) * FALL_BULGE, -3, 3) * (1.3 - thick), 0) + small.yz * SHEET_HEIGHT * thick, saturate(small.x * 3 - 1.6));
}

struct Drops {
    float2 tilt;    // across and up
    float water, track, shade, glint;
};

// Short drops creep down thin tracks and stop now and then. Most are small; some places are empty.
Drops creeping(float2 place, float busy, float up, float footprint) {
    Drops drops = (Drops)0;
    float column = floor(place.x / COLUMN);
    float3 own = hash(float2(column, 7));
    busy *= saturate((own.z + .5 * sin(column * 1.7) + .5 * busy - 1.12) * 12);
    [branch] if (busy > 0) {
        // Each column has one path that all its water follows, in gentle bends.
        float k = own.x, r = own.y, knot = place.y / lerp(.16, .36, r) + k * 9;
        float2 at = frac((floor(knot) + float2(0, 1)) * .7549 + r);
        at = frac(at * at * 97.3) - .5;
        float beside = (frac(place.x / COLUMN) - .5 - .8 * (k - .5) - .3 * lerp(at.x, at.y, smoothstep(0, 1, frac(knot)))) * COLUMN;
        float width = max(TRACK * (.74 + .26 * sin(place.y * 8 + r * 30)), .5 * footprint);
        float band = saturate(1.4 - 1.4 * beside * beside / (width * width));
        [branch] if (band > 0) {
            float piece = saturate(.6 + 1.1 * sin(place.y * 3.1 + r * 40));     // wet only here and there
            drops.track = band * piece * busy;
            // Steeper plates are faster, in three fixed speeds: a speed that changed smoothly would shift every drop at once.
            // Drops hide where the speed changes.
            float pace = up > .82 ? .5 : up > .55 ? .8 : 1.2, runs = piece * busy * saturate(abs(up - .82) * 30) * saturate(abs(up - .55) * 30);
            float every = lerp(.1, .24, r), clock = frameTime.x * pace * lerp(.3, .7, k) + k * 9;
            float turn = place.y / every + floor(clock) + smoothstep(0, 1, saturate(frac(clock) * 1.7 - .35));
            float2 each = frac(floor(turn) * float2(.5698, .3279) + k * 7);
            float big = each.x * each.x, above = (frac(turn) - .3) * every;     // metres above its lower end
            float radius = max(lerp(DROP_MIN, DROP_MAX, big * big), min(.6 * footprint, DROP_MAX));
            float2 from = float2(beside, above - radius) / (radius * float2(1, above < radius ? 1 : 3));
            float soft = max(.5, footprint / radius), drop = saturate((1 - dot(from, from)) / soft + .3);
            float tail = saturate(1.3 - 2 * abs(from.x)) * saturate(above / radius) * saturate(1 - above / DROP_TAIL) * .5;
            runs *= each.y > .3;
            drop *= runs;
            drops.water = max(drop, tail * runs);
            drops.shade = -from.y * drop * .5;
            drops.glint = 2 * drop * saturate(1 - 1.6 * dot(from - float2(0, -.4), from - float2(0, -.4)));
            drops.tilt = clamp(from, -1, 1) * DROP_TILT * drop;
        }
    }
    return drops;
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
    float up = N.y, facing = abs(i.motion.w), ahead = sqrt(saturate(1 - facing * facing - up * up));
    float level = saturate(up * 9 - 7.2), flat = saturate(2 - .045 * (bend.x + bend.y) / footprint);      // no drops on pipes
    float2 plan = float2(i.N.w, i.B.w), plate = float2(facing > ahead ? plan.y : plan.x, i.T.w);    // across the plate and up
    float2 uphill = float2(i.T.y, -i.B.y);      // on the paint, short on flat plates

    // How much water is left. It pours off in the first seconds out of deep water, then breaks up into runs, which dry last
    // low down. The game keeps no time: its depth falls below the wet level, which dries from .76 to .5 in 14 seconds.
    float gone = saturate((.9 - dirtWet.z / dirtWet.w) * 6), pour = saturate((dirtWet.w - SHEET_LEVEL) * 7) * gone;
    float dryness = saturate(1.6 - 2.6 * dirtWet.w) * gone;

    // Low parts were under water longest. High ones keep the game's own look and only carry drops.
    float height = i.below.y, low = saturate((.66 - height) * 5), bare = 1 - STICKER_SHEDS * i.paintSticker.w;
    // Splashes leave blots along the wet line.
    float2 waves = sin(float2(plan.x + plan.y, plate.y + .4 * plan.x) * float2(6.1, 8.3) + 2 * sin(float2(plate.y, plan.y) * float2(3.7, 4.9)));
    float blots = .5 + .25 * (waves.x + waves.y);
    float damp = saturate((below + (blots - .5) * EDGE_RAGGED) * EDGE + .5), wet = damp * max(i.albedoWet.w, saturate(below * WET_FADE) * low);

    // Only plates that lean back mirror the sky. Water on upright ones would mirror the banks, which looks like moss.
    float tilted = saturate(4 * up - 1.2) * saturate(1.3 - 1.6 * up);
    float fall = 0, glint = 0;      // falling water, and how much of it mirrors the sun
    float3 mirror = 0;
    Drops drops = (Drops)0;
    float run = 0, soaked = 0, hollow = 0, pool = 0, rim = 0;
    float2 slope = 0;               // of the water, across the plate and up
    [branch] if (low * damp > 0) {
        // Where the tank's own shape leads the water, from its occlusion map: darker places are hollows, seams and the foot
        // of fittings. What is darker uphill feeds a run.
        float fed = .2;
#ifdef OCCLUSION
        float2 metre = 1 / (detailTiling.xy * 1.21);     // one metre in texture coordinates
        float mip = log2(dot(metre, metre)) * .5 + 10.5;  // as if all were 2048 wide: asking costs as much as a sample
        float dark = occlusion.SampleLevel(wrap, i.uv + uphill * metre * .2, mip - 3).y - occlusion.SampleLevel(wrap, i.uv, mip - 4).y;
        hollow = saturate(dark * 5 - .1);
        fed = saturate(-dark * 6);
#endif
        float ridge = 0, steep = saturate(up * 3 + 2.2) * (1 - level);
        [branch] if (steep > 0) {
            // Runs: threads that wander, split and join below whatever leads water to them, and give way to what stands in
            // their path. They stay where they are and dry from their ends.
            float2 path = float2(plate.x + .2 * sin(plate.x * 3.1 + 1) + .008 * sin(plate.y * 5 + 5 * blots) + .003 * sin(plate.y * 17 + plate.x * 9) + .03 * hollow, plate.y) / float2(1.3, 24);
            float mips = max(0, log2(footprint * WATER_MAP_SIZE / 1.3));
            ridge = waterMap.SampleLevel(wrap, path, mips).z;
            run = saturate((ridge - 1.05 + .10 * pour + .6 * (blots - .5) + .35 * fed + .22 * saturate(below * 2) - .55 * dryness - .08) * 13) * steep;
            float aside = ridge;
            [branch] if (run > 0) aside = waterMap.SampleLevel(wrap, path + float2(.010, .0010), mips).z;
            rim = saturate((aside - ridge) * 5) * run;
            [branch] if (pour * run > 0) {
                float extra = .45 * fed + .4 * (blots - .5) - .4 * hollow;
                float4 flow = falling(plate, ridge + extra, aside + extra, pour * steep * lake, footprint);
                fall = flow.x;
                slope = flow.yz * tilted;
                // The sun on its edge, in the world. At the back of the tank across is mirrored, which nobody can tell.
                // Along its flow the water is so wavy that it meets the sun somewhere, so only the direction across counts.
                float3 across = float3(N.z, 0, -N.x);
                if (facing > ahead && i.motion.w > 0) across = -across;
                float3 halfway = towardsSun(i), surface = N - across * flow.y;
                float upright = 1.0001 - up * up, astray = dot(halfway, float3(-N.x * up, upright, -N.z * up)), meets = max(dot(surface, halfway), 0);
                float share = meets * meets * upright / ((1 + flow.y * flow.y * upright) * (dot(halfway, halfway) * upright - astray * astray) + 1e-4);
                share *= share; share *= share; share *= share;
                glint = fall * fall * flow.w * saturate(abs(flow.y) * 1.6 - .5) * flat * bare * share * saturate(-8 * dot(surface, sunlight.xyz));
                mirror = onPaint(i, halfway) * .55;
            }
        }
        // Drying leaves islands: open and level places first, hollows, the strongest runs and the lowest plates last.
        float holds = 1.1 * saturate(1 - height / .60) + .22 * ridge + .45 * (blots - .3) + .35 * hollow - .35 * saturate(up);
        soaked = damp * low * saturate((holds - 1.25 * dryness + .44) * 4);
        float keeps = damp * low;
        run *= keeps * (.35 + .65 * lake); rim *= keeps * lake; fall *= keeps; glint = saturate(glint * keeps); glint *= glint * (2.7 - 1.8 * glint);
        [branch] if (level > 0) {
            float3 here = resting(plan, .70 - .4 * dryness, pour, footprint) * level;
            pool = here.x * wet * low;
            slope += here.yz * pool;
        }
    }

    float2 tiltPaint = 0;
    // Drops need wet paint above the lake that is not under thick water.
    float many = wet * lake * bare * flat * saturate(up * 4 + 1.6) * (1 - fall) * (1 - pool);
    [branch] if (many > 0) {
        [branch] if (dirtWet.w > RUNS_LEVEL && dirtWet.w > dirtWet.z + .02) {
            float busy = many * saturate((.93 - up) * 5) * saturate(3.5 - footprint * 100) * saturate((dirtWet.w - RUNS_LEVEL) * 8);
            [branch] if (busy > 0) drops = creeping(plate, busy, up, footprint);
        }
#ifdef TILING
        // Still drops stay behind, in a grid. From afar only larger ones show, so the grid grows with the pixels: every patch
        // changes size at a distance of its own and hides its drops while it does. Whole patches stay bare, others are crowded.
        float patch = frac(dot(floor(paint / BEAD_MAX), float2(.7549, .5698)));
        many *= saturate(1.5 * frac(patch * 7.3) - .35) * saturate(2.2 - footprint * BEAD_PIXELS / BEAD_MAX) * (1 - drops.water);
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
            float bead = saturate(3 * (1 - far)) * saturate((many - frac(random.x * 7 + random.y * 5)) * 8)
                * saturate(11 * min(abs(scale - 1), abs(scale * .5 - 1)));
            tiltPaint = from * bead * BEAD_TILT;
            drops.shade -= (max(.7 * down, 0) * LENS + RIM * saturate(far * 1.6 - .6)) * bead;
            from -= .45 * uphill + .2;      // a small highlight instead of a bump
            drops.glint += bead * saturate(1.3 - 6 * dot(from, from)) * saturate(spot * size / footprint * .8 - .2);    // a drop of a few pixels is no white dot
            drops.water = max(drops.water, bead);
        }
#endif
    }

    // High up, where the sun sparkles in the game's wet paint, drops only add to it.
    drops.shade *= .25 + .75 * low; drops.track *= .2 + .8 * low; drops.glint *= 4 - 3 * low; tiltPaint *= .4 + .6 * low;

    // The light that paint scatters gets darker; bare metal only mirrors, and keeps it.
    float metal = o.finish.y, grey = dot(o.albedo.xyz, float3(.3, .6, .1)), pale = saturate(grey), game = GAME_DARKENS * i.albedoWet.w;
    float soak = saturate((1 - SOAK_DARKENS * (1 - .25 * pale) * soaked) * (1 + game + 1.43 * game * game));    // over 1 - game
    float3 shades = 1 - bare * (1 - .35 * pale) * float3(max(RUN_DARKENS * run, .40 * hollow * soaked), THICK_DARKENS * fall, POOL_DARKENS * pool);
    float shade = lerp(1, soak, bare) * shades.x * shades.y * shades.z * (1 - TRACK_DARKENS * drops.track * damp) * (1 + drops.shade * damp);
    o.albedo.xyz = max(0, lerp(grey, o.albedo.xyz, 1 + SOAK_RICH * soaked * (1 - run) * (1 - metal)))
        * lerp(shade, 1 - SOAK_DULLS * max(soaked, run) * (1 - level), metal)
        + (GLINT * drops.glint * damp + RUN_GLINT * rim * bare) * lerp(.5, 1, saturate(grey * 5));
    float gloss = lerp(lerp(o.finish.x, RUN_GLOSS, run * tilted), THICK_GLOSS, fall * tilted);
    o.finish.x = max(o.finish.x, lerp(lerp(gloss, POOL_GLOSS, pool), DROP_GLOSS, drops.water * damp * low));

    // On the paint: uphill and, on plates that are not level, at a right angle to it. Left and right may be swapped there.
    slope = (slope - drops.tilt) * lake;
    float2 tilt = up < .9 ? uphill * slope.y + float2(uphill.y, -uphill.x) * slope.x : slope;
    o.normal.xy = i.normal.xy * (1 - max(.95 * pool, THICK_FLATTENS * fall * tilted)) + float2(tiltPaint.x - tilt.x, tilt.y - tiltPaint.y) * damp;

    o.normal.xyz = lerp(o.normal.xyz, mirror, glint);
    o.finish.x = lerp(o.finish.x, GLINT_GLOSS, glint);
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
