// Water on tanks. wet_shading.py compiles this and inserts it into the game's hull shaders, straight after
// the engine has blended the stickers in. v6 to v12 and the outputs are registers of that shader.
//
// WATER needs the occlusion map of painted tanks. The other hull shaders only get the sticker part.

#define METRES 2.42             // per repeat of the detail texture, twice
#define COLUMN 0.075            // metres; one drop runs down each at a time
#define DROP 0.0085             // metres, smallest radius of a running drop
#define RUN_TILT 1.1
#define LENS 0.75               // a drop is a lens: bright below, dark above, on average as bright as the paint
#define TRAIL 0.80              // of that behind a running drop
#define GLINT 0.10              // the sky in the upper part of a drop
#define BEAD 0.014              // metres between still drops, up close
#define BEAD_MAX 0.056          // and from afar, where they merge
#define BEAD_PIXELS 4.0         // about this many pixels between them: 3 to 8
#define BEAD_TILT 0.6
#define SHEET_TILT 0.16         // slope of the water that pours off while the tank climbs out
#define SHEET_LENS 0.45
#define SHEET_HEIGHT 1.2        // metres above the lake where it stops
#define SHEET_LEVEL 0.50        // no sheet below this wet level: half the tank's height was under water a few seconds ago
#define POOL_DARKENS 0.18
#define POOL_GLOSS 0.95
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
    float wet = i.albedoWet.w, up = normalize(i.N).y;
    float steep = saturate((.93 - abs(up)) * 5) * saturate(up * 4 + 1.6), level = saturate(up * 20 - 18.8);
    float2 place = i.uv * detailTiling.xy * (.5 * METRES), px = ddx(place), py = ddy(place);    // metres on the paint
    // Two scalars only: the driver may run these on dry tanks too.
    float2 bend = fwidth(float2(i.N.y, i.N.x - i.N.z * .6));

    float bumps = 1 - FILM_FLATTENS * wet;
    float3 normal = i.normal.xyz * float3(bumps, bumps, 1);
    o.finish.x = lerp(i.finish.x, min(i.finish.x, FILM_GLOSS_LIMIT), wet * steep);
    o.albedo.xyz *= 1 - DAMP_DARKENS * wet * (1 - wet);
    // No streaks on barrels, no drops on thin pipes, neither on undersides.
    float footprint = sqrt(max(dot(px, px), dot(py, py)) + 1e-10);              // of one pixel, in metres
    float curve = (bend.x + bend.y) / footprint;     // 1 / radius in metres
    float under = saturate(up * 4 + 1.6), smooth = saturate(2 - .45 * curve) * under;
    // Paint below the surface of the lake carries neither drops nor streaks.
    float lake = i.world.y - waterLevel.x;
    float film = saturate(i.below.w * 12) * saturate(lake * 20), still = film * saturate(2 - .045 * curve) * under;
    [branch] if (still <= 0) {
        o.normal.xyz = normalize(normal);
        return;
    }

    float pool = 0;
    [branch] if (level > 0) {
        // Water stays where the plate lies lower than its surroundings; dirt makes the outline ragged.
        float2 size;
        occlusion.GetDimensions(size.x, size.y);
        float texels = round(log2(length(size / (detailTiling.xy * (.5 * METRES))) * .7));      // mip of one metre; whole mips cost less
        float broad = occlusion.SampleLevel(wrap, i.uv, texels - 1).y, near = occlusion.SampleLevel(wrap, i.uv, texels - 4).y;
        float ground = .55 - 1.5 * (broad - near) + .9 * (i.below.x - .5);
        float depth = saturate(i.below.w * 5) - ground;
        pool = saturate(depth * 5) * level * film;
        o.albedo.xyz *= 1 - POOL_DARKENS * saturate(depth * 5 + 1) * level * film;     // the paint around a pool is soaked
        o.finish.x = lerp(o.finish.x, POOL_GLOSS, pool);
        normal = lerp(normal, float3(0, 0, 1), pool);
    }

    // Uphill on the paint, as the nearest of 8 directions so that a whole plate agrees. T and B are one metre along u and -v.
    float2 g = float2(i.T.y, -i.B.y);
    g = steep > 0 ? sign(g) * (abs(g) > .414 * abs(g.yx)) : float2(0, 1);
    g *= g.x * g.y != 0 ? .7071 : 1;
    float2 c = float2(dot(place, float2(g.y, -g.x)), dot(place, g)), tilt = 0;  // x across the streaks, y uphill
    float lens = 0, glint = 0, water = 0;

    // Water runs while the paint is well below the wet line, so streaks stop long before the paint is dry.
    float run = saturate(i.below.w * 7 - .15) * smooth * steep * saturate(3.5 - footprint * 100);
    [branch] if (run > 0) {
        float column = floor(c.x / COLUMN);
        float3 own = hash(float2(column, 7));
        // About half of the columns carry drops after deep water, a third ten seconds later, few in the end.
        float busy = saturate((own.z - 1.1 + 1.3 * min(dirtWet.w, .5)) * 16);
        [branch] if (busy > 0) {
            float k = own.x, r = own.y;
            // Drops run down each column one after another. They leave a tail that fades behind them and each takes its own
            // path, so no line stands still.
            float speed = lerp(.25, .7, k), every = lerp(.4, .9, r);
            float turn = (c.y + frameTime.x * speed) / every + k;
            float2 drop = hash(float2(column, floor(turn))).xy;
            float way = drop.x, big = drop.y, above = frac(turn) * every;           // metres above the lower end of the drop
            float radius = DROP * lerp(1, 2.2, big * big) * (.6 + .4 * run), length1 = -1 / (.6 + .8 * big);
            float longest = exp2(above * length1 / .45) * saturate(4 - 4 * frac(turn)), widest = above < 2 * radius ? 1 : lerp(.45, 1, longest);
            float beside = (frac(c.x / COLUMN) - lerp(.3, .7, way) - .12 * sin(c.y * 17 + way * 40)) * COLUMN;
            // Fewer drops run as the paint dries. All limits are ramps: a drop never vanishes on its way.
            float supply = lerp(.25, 1.7, own.z) * run * 1.4, need = .6 * frac(k * 13 + r * 29);
            float share = busy * saturate((.35 + .65 * run - way) * 6);
            [branch] if (share * saturate((supply - need) * 3) * longest > .02 && abs(beside) < 1.3 * radius * widest + .5 * footprint) {
                // Running water needs a source: a sharp drop in occlusion 8 to 45 cm uphill, or water draining at the waterline.
                // A deep ledge collects more water than a seam, so its streaks are longer.
                float2 size;
                occlusion.GetDimensions(size.x, size.y);
                float2 climb = g / (detailTiling.xy * (.5 * METRES));               // one metre
                float texels = log2(length(climb * size) * 1.1), source = 0, strong = 0, last = 0, slope = 0;
                float before = occlusion.SampleLevel(wrap, i.uv, round(log2(size.x)) - 7).y;
                float reach = (.5 + r) * saturate(1.4 - up) * (.5 + .5 * run);
                float d = .08 + .02 * k;
                [unroll] for (int n = 0; n < 2; n++) {
                    float here = occlusion.SampleLevel(wrap, i.uv + climb * d, round(texels + log2(d))).y;
                    float edge = before - here - EDGE_MIN - 2 * max(slope, 0) * (d - last); // soft shading is no edge
                    float ledge = saturate(edge * 5), found = saturate(edge * 14) * saturate(2 - 2 * d / (reach * lerp(.12, 1.2, ledge)));
                    strong = max(strong, ledge * found);
                    source = max(source, found);
                    slope = (before - here) / (d - last);
                    before = here;
                    last = d;
                    d *= 4.5;
                }
                source = max(source, .6 * saturate(1.2 - lake / (.15 + .45 * r)));
                float amount = saturate((source * supply - need) * 3) * share;

                float head = saturate(above / radius * .5), tail = exp2(above * length1 / lerp(.06, .45, strong)) * saturate(4 - 4 * frac(turn));
                float halfWidth = radius * (above < 2 * radius ? sqrt(head * (2 - head)) : lerp(.45, 1, tail)) + 1e-4;
                float offset = beside / halfWidth, soft = max(.6, footprint / halfWidth);
                water = saturate((1 + soft * .5 - abs(offset)) / soft) * amount * tail * saturate(3 * halfWidth / footprint);
                offset = clamp(offset, -1, 1);
                // The head is bright below and dark above, the tail bright inside with a dark outline.
                float trail = saturate((above - 2.5 * radius) / max(footprint, .5 * radius) + .5);
                lens = water * lerp(max(1 - above / (1.25 * radius), -1), TRAIL * (1 - 2 * offset * offset), trail);
                glint = water * max(saturate(1 - abs(above / radius - 1.6) * 1.5), .3) * saturate(1 - 2 * abs(offset));
                tilt = float2(offset, head - 1) * water * RUN_TILT;
            }
        }

        // While the tank climbs out of deep water, a sheet of water pours off the paint just above the lake, in uneven
        // ropes. The game keeps no time since then, but its two levels tell: the depth falls below the wet level and
        // reaches 0. After that only drops and streaks are left. The game adds up to .07 to the depth of a moving tank,
        // so the sheet ends above that instead of stopping at once. A ford right after deep water looks the same to us.
        float pour = saturate((dirtWet.w - dirtWet.z - .04) * 8) * saturate((dirtWet.w - SHEET_LEVEL) * 14) * saturate((dirtWet.z - .1) * 8);
        pour *= saturate(1.5 - 1.5 * lake / SHEET_HEIGHT) * run * saturate(2 - footprint * 60) * (1 - water);
        [branch] if (pour > 0) {
            float time = frameTime.x;
            float3 gap = sin(c.x * float3(5.3, 11.9, 14.7) + float3(1, 0, 0));
            float2 rope = float2(c.x * 47 + 2.4 * gap.z + 1.1 * sin(c.y * 5 + time * 4), (c.y + time * .9) * 19 + 4 * gap.y + 2.5 * gap.x);
            float2 ripple = sin(rope);
            float thick = saturate(.55 * ripple.x + .45 * (gap.x + gap.y) + .45 * ripple.y - .25) * pour;
            tilt += float2(-cos(rope.x), .5 * ripple.y) * pour * SHEET_TILT;
            lens += (thick - .2 * pour) * SHEET_LENS;
            glint += .5 * thick * thick;
            water = max(water, thick);
        }

    }

    tilt = tilt.x * float2(g.y, -g.x) + tilt.y * g;                             // from here on along the paint's u and v

    // Still drops stay behind on wet paint, in a grid. From afar only larger ones show, so the grid grows with the
    // pixels: every patch changes size at a distance of its own and hides its drops while it does.
    // The grid ignores the way down, so the drops stay where they are when that changes.
    float fade = saturate(2.2 - footprint * BEAD_PIXELS / BEAD_MAX) * (1 - water) * (1 - pool);
    [branch] if (fade > 0) {
        float patch = frac(dot(floor(place / BEAD_MAX), float2(.7549, .5698)));
        // A third of the patches stay bare, others are crowded.
        float many = still * saturate(1.4 * frac(patch * 7.3) - .45);
        [branch] if (many > 0) {
            float scale = footprint * (BEAD_PIXELS / BEAD) * (.7 + .3 * patch), size = BEAD * (scale < 1 ? 1 : scale < 2 ? 2 : 4);
            float2 cell = place / size;
            float3 random = hash(floor(cell) + size * 1000);
            // A few large drops among many small ones, each with its own crooked outline.
            float spot = .16 + .32 * random.z * random.z * random.z;
            float2 from = (frac(cell) - .5 - (.5 - spot) * (random.xy * 2 - 1)) / spot;
            from.x += from.y * (random.x - .5);
            from.y += .5 * (random.y - .5) * from.x * from.x;
            float bead = saturate(4 * (1 - dot(from, from))) * saturate((many - frac(random.x * 7 + random.y * 5)) * 8)
                * fade * saturate(11 * min(abs(scale - 1), abs(scale * .5 - 1)));
            tilt += from * bead * BEAD_TILT;
            lens -= dot(from, g) * bead;
            from -= .45 * g;
            glint += bead * saturate(1 - 5 * dot(from, from));
            water = max(water, bead);
        }
    }

    // Tilt the normal across running water and around the drops.
    tilt *= min(1, .714 * rsqrt(dot(tilt, tilt) + 1e-6));
    o.normal.xyz = normalize(normal + float3(tilt.x, -tilt.y, 0));
    o.albedo.xyz = o.albedo.xyz * max(1 + LENS * lens, .5) + GLINT * glint;
    o.finish.x = lerp(o.finish.x, .97, water);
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
