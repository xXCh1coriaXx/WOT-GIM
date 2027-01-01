// Water on tanks. wet_shading.py compiles this and inserts it into the game's hull shaders, straight after
// the engine has blended the stickers in. v6 to v12 and the outputs are registers of that shader.
//
// WATER needs the occlusion map of painted tanks. The other hull shaders only get the sticker part.

#define METRES 2.42             // per repeat of the detail texture, twice
#define COLUMN 0.15             // metres; at most one wet track in each
#define TRACK 0.033             // metres, half the width of a track where it is widest
#define TRACK_GLOSS 0.80        // never more: brighter tracks sparkle
#define TRACK_DARKENS 0.30      // on wet paint, and once the paint around it is dry:
#define TRACK_DARKENS_DRY 0.42
#define TRACK_RICH 0.35         // wet paint is deeper in colour, not only darker: without this a track looks like a shadow
#define TRACK_PIECE 0.3         // metres: off the 8 directions a track is a row of pieces, each straight down
#define DROP_MIN 0.0032         // metres, half the width of a drop that runs down a track; four times as long
#define DROP_MAX 0.0075
#define DROP_TAIL 0.05          // metres from its lower end to where its tail has faded
#define DROP_TILT 0.7
#define DROP_GLINT 2.0          // times GLINT
#define TRACK_STAYS 0.08        // share of the tank's height above the wet line where tracks are still wet
#define LENS 0.55               // a drop is a lens: bright below, dark above
#define GLINT 0.10              // the sky in the upper part of a drop
#define BEAD 0.014              // metres between still drops, up close
#define BEAD_MAX 0.056          // and from afar, where they merge
#define BEAD_PIXELS 4.0         // about this many pixels between them: 3 to 8
#define BEAD_TILT 0.4           // flat: a steep drop looks like a blister in the paint
#define BEAD_TILT_SLOPED 0.12   // plates that face the sky are bright: a steep or mirror-like drop looks like a hole in them
#define BEAD_GLOSS_SLOPED 0.70
#define BEAD_SHADE 0.15         // most a drop darkens the paint, before LENS
#define STREAM_TILT 0.3         // the rounded rim of a stream of water
#define STREAM_DARKENS 0.18     // of LENS: clear water over paint, never white
#define STREAM_GLOSS 0.88
#define SHEET_LEVEL 0.50        // no streams below this wet level: half the tank's height was under water a few seconds ago
#define POOL_DARKENS 0.18
#define POOL_GLOSS 0.95
#define POOL_COVER -0.2         // puddles cover a quarter of a level plate at first
#define POOL_FLOOD 0.66         // above this wet level, in the first seconds out of deep water, a film covers all of it
#define DAMP_GLOSS 0.55         // between the puddles: a dull sheen and no mirror
#define DAMP_DARKENS 0.25       // half-dry paint has lost its shine but not its colour
#define STICKER_DARKENS 0.4     // as much as wet paint
#define STICKER_KEEPS 0.8       // share of the paint's finish a dry sticker takes over
#define FILM_FLATTENS 0.8       // the water film hides small bumps
#define FILM_GLOSS_LIMIT 0.70   // on steep faces: brighter than this sparkles
#define EDGE_MIN 0.02           // smallest occlusion step that counts as an edge water drips from
#define WET_MIN 0.004

cbuffer Globals : register(b0) {
    float4 detailTiling : packoffset(TILING);
    float4 dirtWet : packoffset(DIRT_WET);
    float4 waterLevel : packoffset(WATER_LEVEL);
}
cbuffer PerFrame : register(b1) { float4 frameTime : packoffset(c2); }

struct Input {
    float4 position : SV_Position;
    float2 uv : TEXCOORD0;
    float3 N : TEXCOORD1;
    float3 T : TEXCOORD2;
    float3 B : TEXCOORD3;
    float4 world : TEXCOORD4;
    float4 albedoWet : TEXCOORD5;       // with stickers; w: how wet this pixel is
    float4 finish : TEXCOORD6;          // x gloss, y metal
    float4 normal : TEXCOORD7;          // tangent space
    float4 below : TEXCOORD8;           // x: dirt texture; w: how far below the wet line, as a share of the height
    float4 paintSticker : TEXCOORD9;    // paint without stickers; w: sticker opacity
    float4 paintFinish : TEXCOORD10;
};
struct Output {
    float4 albedo : SV_Target0;
    float4 finish : SV_Target1;
    float4 normal : SV_Target2;
};

#ifdef WATER
Texture2D occlusion : register(OCCLUSION);
SamplerState wrap : register(WRAP);

float3 hash(float2 p) {
    float3 q = frac(p.x * float3(.7549, .5698, .6711) + p.y * float3(.5497, .3279, .8566) + .1);
    return frac(q * q.yzx * 157.3 + q.zxy);
}

void addWater(Input i, inout Output o) {
    float wet = i.albedoWet.w;
    float2 place = i.uv * detailTiling.xy * (.5 * METRES), px = ddx(place), py = ddy(place);    // metres on the paint
    // Two scalars only: the driver may run these on dry tanks too. They have to come before the first way out.
    float2 bend = fwidth(float2(i.N.y, i.N.x - i.N.z * .6));
    [branch] if (wet <= 0 && i.below.w <= -TRACK_STAYS) return;       // dry paint well above the wet line, most of a drying tank

    float up = normalize(i.N).y;
    float steep = saturate((.93 - abs(up)) * 5) * saturate(up * 4 + 1.6), level = saturate(up * 20 - 18.8);

    float bumps = 1 - FILM_FLATTENS * wet;
    float3 normal = i.normal.xyz * float3(bumps, bumps, 1);
    o.finish.x = lerp(i.finish.x, min(i.finish.x, lerp(DAMP_GLOSS, FILM_GLOSS_LIMIT, steep)), wet);
    o.albedo.xyz *= 1 - DAMP_DARKENS * wet * (1 - wet);
    // No streaks on barrels, no drops on thin pipes, neither on undersides.
    float footprint = sqrt(max(dot(px, px), dot(py, py)) + 1e-10);              // of one pixel, in metres
    float curve = (bend.x + bend.y) / footprint;     // 1 / radius in metres
    float under = saturate(up * 4 + 1.6), smooth = saturate(2 - .45 * curve) * under;
    // Paint below the surface of the lake carries neither drops nor streaks.
    float lake = i.world.y - waterLevel.x;
    float film = saturate(i.below.w * 12) * saturate(lake * 20), still = film * saturate(2 - .045 * curve) * under;
    // Runs leave tracks that dry last, but only after deep water: shallow fords leave the paint above them alone.
    float track = saturate((i.below.w + TRACK_STAYS * saturate(dirtWet.w * 6 - 1.2)) * 12) * saturate(lake * 20)
        * smooth * steep * saturate(3.5 - footprint * 100);
    [branch] if (max(still, track) <= 0) {
        o.normal.xyz = normalize(normal);
        return;
    }

    float pool = 0;
    [branch] if (level > 0) {
        // Water stays in puddles where the plate lies lower than its surroundings. They drain as the plate tilts.
        float2 size;
        occlusion.GetDimensions(size.x, size.y);
        float texels = round(log2(length(size / (detailTiling.xy * (.5 * METRES))) * .7));      // mip of one metre; whole mips cost less
        float broad = occlusion.SampleLevel(wrap, i.uv, texels - 1).y, near = occlusion.SampleLevel(wrap, i.uv, texels - 4).y;
        // Hollows a few hand widths across, seams and the foot of fittings, which the occlusion map shows darker than
        // their surroundings, and dirt for a ragged outline.
        float2 dent = place * 9;
        float ground = .5 * sin(dent.x + .8 * dent.y) * sin(dent.y * 1.2 - .45 * dent.x + 3 * i.below.x)
            - 3 * max(broad - near, -.04) + .4 * (i.below.x - .5);
        // The puddles shrink as the plate dries.
        float brim = POOL_COVER - .25 * saturate(1.8 - dirtWet.w * 3) + 2 * saturate((dirtWet.w - POOL_FLOOD) * 10);
        pool = saturate((brim - ground) * 10) * level * film;
        o.albedo.xyz *= 1 - POOL_DARKENS * saturate((brim - ground) * 10 + 1) * level * film;     // the paint around a pool is soaked
        o.finish.x = lerp(o.finish.x, POOL_GLOSS, pool);
        normal = lerp(normal, float3(0, 0, 1), pool);
    }

    float2 g = float2(0, 1), c = 0, tilt = 0;
    float lens = 0, glint = 0, water = 0, shine = .97, wash = 0;

    [branch] if (track > 0) {
        // Uphill on the paint. T and B are one metre along u and -v. Columns follow the nearest of 8 directions so that a
        // whole plate agrees; turning the whole pattern by the exact angle would sweep it across the plate.
        float2 uphill = float2(i.T.y, -i.B.y) + 1e-6;
        g = sign(uphill) * (abs(uphill) > .414 * abs(uphill.yx));
        g *= g.x * g.y != 0 ? .7071 : 1;
        c = float2(dot(place, float2(g.y, -g.x)), dot(place, g));       // x across the streaks, y uphill
        // How far the real way down leans off the columns: at most .414. Tracks fade before the columns switch.
        float lean = dot(uphill, float2(g.y, -g.x)) / dot(uphill, g);
        track *= saturate((.4 - abs(lean)) * 12);
        // Water runs while the paint is well below the wet line, so it stops long before the paint is dry.
        float run = track * saturate(i.below.w * 7 - .15);
        float column = floor(c.x / COLUMN);
        float3 own = hash(float2(column, 7));
        // Half of the columns carry water after deep water, in uneven groups, and few in the end.
        float busy = saturate((own.z + .3 * sin(column * .9) - 1.52 + 2.45 * min(dirtWet.w, .5)) * 12);
        [branch] if (busy > 0) {
            float k = own.x, r = own.y;
            // Each column has one path that all its water follows, in gentle bends.
            float knot = c.y / lerp(.16, .36, r) + k * 9;
            float2 at = frac((floor(knot) + float2(0, 1)) * .7549 + r);
            at = frac(at * at * 97.3) - .5;
            // Off the 8 directions it is a row of pieces. Each turns about its own middle, so it runs straight down
            // and moves little while the tank rocks. Their ends run out in tips.
            float piece = frac(c.y / TRACK_PIECE + r) - .5;
            float beside = (frac(c.x / COLUMN) - .52 - .1 * k - .2 * lerp(at.x, at.y, smoothstep(0, 1, frac(knot)))) * COLUMN
                - lean * piece * TRACK_PIECE;
            // The track swells and narrows.
            float swell = sin(c.y * 5.3 + k * 20), width = TRACK * (.74 + .26 * sin(c.y * 8 + r * 30 + 1.3 * swell));
            float band = 1.4 - 1.4 * beside * beside / (width * width) - 1.4 * saturate(abs(lean) * 8) * saturate(abs(piece) * 10 - 4);
            [branch] if (band > 0) {
                float source = 0;
                [branch] if (k > .4) {
                    // Water left on an open plate, in pieces: a smooth side was under water too and has no edges to drip from.
                    source = saturate(.8 + 1.1 * sin(c.y * 3.1 + r * 40));
                } else {
                    // Edges and seams feed water: the paint 15 to 45 cm uphill is darker in the occlusion map. The blurry mip
                    // makes the track fade in and out; how far it reaches differs from one column to the next.
                    float2 size;
                    occlusion.GetDimensions(size.x, size.y);
                    float2 climb = g / (detailTiling.xy * (.5 * METRES)) * lerp(.15, .45, r) * saturate(1.4 - up);
                    float edge = occlusion.SampleLevel(wrap, i.uv, round(log2(size.x)) - 7).y
                        - occlusion.SampleLevel(wrap, i.uv + climb, round(log2(length(climb * size)))).y;
                    source = saturate(edge * 8 - .1);
                }
                // At the lake all of it drains.
                source = max(source, .6 * saturate(1.2 - lake / (.15 + .45 * r))) * busy;

                // Both ends run out in a tip.
                band = saturate(band - 1.4 * (1 - source));
                band *= band * track;
                wash = saturate(band * 3);
                // Wet paint is richer in colour and a little darker. Less on light paint, where dark lines would look drawn on.
                float shade = (saturate(1.25 - 2 * o.albedo.y) * .75 + .25) * band;
                o.albedo.xyz *= 1 - shade * (lerp(TRACK_DARKENS_DRY, TRACK_DARKENS, wet) + TRACK_RICH * (1 - o.albedo.xyz / max(o.albedo.y, .01)));
                // The water in it lies in patches: uneven gloss and a slight bulge show it on dark paint, in reflections.
                float patchy = saturate(.6 + .8 * sin(c.y * 23 + k * 40 + 2 * swell));
                o.finish.x = lerp(o.finish.x, max(o.finish.x, TRACK_GLOSS - .2 * patchy), band);
                normal.xy *= 1 - .7 * band;
                tilt.x = beside / width * .25 * (1 - patchy) * band;

                // Short drops creep down the track and stop now and then. Most are small; some places are empty. Steeper
                // plates are faster, in three fixed speeds: a speed that changed smoothly would shift every drop at once.
                // Drops hide where the speed changes.
                float pace = up > .82 ? .5 : up > .55 ? .8 : 1.2, hide = saturate(abs(up - .82) * 30) * saturate(abs(up - .55) * 30);
                float runs = saturate(source * run * 2) * hide;
                [branch] if (runs > 0) {     // most of a drying track carries no drops
                    float every = lerp(.1, .24, r), clock = frameTime.x * pace * lerp(.3, .7, k) + k * 9;
                    float turn = c.y / every + floor(clock) + smoothstep(0, 1, saturate(frac(clock) * 1.7 - .35));
                    float2 each = frac(floor(turn) * float2(.5698, .3279) + k * 7);
                    float big = each.x * each.x;
                    float above = (frac(turn) - .3) * every;     // metres above its lower end
                    float radius = lerp(DROP_MIN, DROP_MAX, big * big);
                    radius = max(radius, min(.6 * footprint, DROP_MAX));
                    float2 from = float2(beside, above - radius) / (radius * float2(1, above < radius ? 1 : 3));
                    float soft = max(.5, footprint / radius), drop = saturate((1 - dot(from, from)) / soft + .3);
                    float tail = saturate(1.3 - 2 * abs(from.x)) * saturate(above / radius) * saturate(1 - above / DROP_TAIL) * .5;
                    drop *= runs * (each.y > .3);
                    water = max(drop, tail * runs * (each.y > .3));
                    lens = -from.y * drop * .5;
                    glint = DROP_GLINT * drop * saturate(1 - 1.6 * dot(from - float2(0, -.4), from - float2(0, -.4)));
                    tilt += clamp(from, -1, 1) * DROP_TILT * drop;
                }
            }
        }

        // After deep water the hull sheds what it carried: a few uneven, broken streams with bare paint between
        // them, strongest low down. The game keeps no time since then, but its two levels tell: the depth falls below
        // the wet level, which then dries from .76 to .5 in 14 seconds. So the streams thin out to trickles after the
        // tank has left the water. A ford stays below that level; one right after deep water looks the same to us.
        [branch] if (dirtWet.w > SHEET_LEVEL) {     // the same for the whole tank: skips the rest cheaply
            // Share of the tank's height above the lake, or above the hull's lower edge on land: the wet line the other way round
            float above = (dirtWet.w + saturate(dirtWet.w * 1.8 - .396)) * (1.2 + .25 * i.below.x) - i.below.w - dirtWet.z;
            float pour = saturate((dirtWet.w - dirtWet.z - .04) * 8) * saturate((dirtWet.w - SHEET_LEVEL) * 5);
            pour *= saturate(1.1 - 2 * above) * run * saturate(2 - footprint * 60) * (1 - water);
            [branch] if (pour > 0) {
                // Clear ropes of water of uneven width, in groups with bare paint between them. They sway as they fall.
                // As the hull drains only the thickest are left, in pieces: trickles. Water has no colour: it shows
                // as darker, glossier paint and by its rounded rims, which bend the reflections.
                float fall = c.y + frameTime.x * 1.1;
                float2 gap = sin(c.x * float2(5.3, 11.9) + float2(1, 0));
                float sway = 1.2 * sin(fall * 7 + c.x * 3 + 2 * gap.x);
                float2 rope = sin(c.x * 41 + 2.4 * gap.y + sway + float2(0, 1.5708));  // y: the slope of x
                float thick = saturate((.6 * rope.x + .15 * gap.y + .6 * gap.x + .12 * sway - 1.1 + 1.5 * pour) * 1.4);
                tilt.x += rope.y * 4 * thick * (1 - thick) * STREAM_TILT;
                lens -= STREAM_DARKENS * thick;
                water = max(water, thick);
                shine = lerp(shine, STREAM_GLOSS, thick);
            }
        }
    }

    tilt = tilt.x * float2(g.y, -g.x) + tilt.y * g;                             // from here on along the paint's u and v

    // Still drops stay behind on wet paint, in a grid. From afar only larger ones show, so the grid grows with the
    // pixels: every patch changes size at a distance of its own and hides its drops while it does.
    // The grid ignores the way down, so the drops stay where they are when that changes.
    float fade = saturate(2.2 - footprint * BEAD_PIXELS / BEAD_MAX) * (1 - water) * (1 - pool) * (1 - wash);
    [branch] if (fade > 0) {
        float patch = frac(dot(floor(place / BEAD_MAX), float2(.7549, .5698)));
        // A third of the patches stay bare, others are crowded.
        float many = still * saturate(1.4 * frac(patch * 7.3) - .45);
        [branch] if (many > 0) {
            float scale = footprint * (BEAD_PIXELS / BEAD) * (.7 + .3 * patch), size = BEAD * (scale < 1 ? 1 : scale < 2 ? 2 : 4);
            float2 cell = place / size;
            float3 random = hash(floor(cell) + size * 1000);
            // A few large drops among many small ones, each with its own crooked outline. Steep plates hold fewer large ones.
            float spot = .14 + .36 * random.z * random.z * random.z * saturate(.7 + up);
            float2 from = (frac(cell) - .5 - (.5 - spot) * (random.xy * 2 - 1)) / spot;
            from.x += 1.4 * from.y * (random.x - .5);
            float bead = saturate(4 * (1 - dot(from, from))) * saturate((many - frac(random.x * 7 + random.y * 5)) * 8)
                * fade * saturate(11 * min(abs(scale - 1), abs(scale * .5 - 1)));
            float sky = saturate(up * 4 - .4);
            float2 uphill = float2(i.T.y, -i.B.y);      // short on a flat plate: the drops sag less there
            tilt += from * bead * lerp(BEAD_TILT, BEAD_TILT_SLOPED, sky);
            lens += max(-.7 * dot(from, uphill), -BEAD_SHADE) * bead;
            shine = lerp(shine, BEAD_GLOSS_SLOPED, sky * bead);
            from -= .5 * uphill;        // a small highlight instead of a bump
            glint += bead * saturate(1.3 - 8 * dot(from, from));
            water = max(water, bead);
        }
    }

    // Tilt the normal across running water and around the drops.
    tilt *= min(1, .714 * rsqrt(dot(tilt, tilt) + 1e-6));
    o.normal.xyz = normalize(normal + float3(tilt.x, -tilt.y, 0));
    o.albedo.xyz = o.albedo.xyz * (1 + LENS * lens) + GLINT * glint;
    o.finish.x = lerp(o.finish.x, shine, water);
}
#endif

Output main(Input i) {
    // The game gives stickers a fixed dull finish and never wets them, so they seem to float above the hull.
    // Give them the finish of the paint below and darken them like it.
    float sticker = i.paintSticker.w;
    [branch] if (sticker > .002) {
        i.albedoWet.xyz -= (i.albedoWet.xyz - i.paintSticker.xyz * (1 - sticker)) * STICKER_DARKENS * i.albedoWet.w;
        i.finish.xy = lerp(i.finish.xy, i.paintFinish.xy, sticker * lerp(STICKER_KEEPS, 1, saturate(i.albedoWet.w * 1.5)));
    }
    Output o;
    o.albedo = i.albedoWet;
    o.finish = i.finish;
    o.normal = i.normal;
#ifdef WATER
    [branch] if (dirtWet.w > WET_MIN) addWater(i, o);
#endif
    return o;
}
