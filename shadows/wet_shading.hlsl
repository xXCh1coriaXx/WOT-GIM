// Water on tanks. wet_shading.py compiles this and inserts it into the game's hull shaders, straight after
// the engine has blended the stickers in. v6 to v12 and the outputs are registers of that shader.
//
// WATER needs the occlusion map of painted tanks. The other hull shaders only get the sticker part.

#define METRES 2.42             // per repeat of the detail texture, twice
#define COLUMN 0.075            // metres; one drop runs down each at a time
#define DRY_COLUMNS 0.45        // share of the columns that never carry a drop
#define DROP 0.0085             // metres, smallest radius of a running drop
#define RUN_TILT 1.1
#define LENS 0.75               // a drop is a lens: bright below, dark above, on average as bright as the paint
#define GLINT 0.10              // the sky in the upper part of a drop
#define BEAD 0.014              // metres between still drops, up close
#define BEAD_MAX 0.056          // and from afar, where they merge
#define BEAD_PIXELS 4.0         // about this many pixels between them: 3 to 8
#define BEAD_TILT 0.6
#define WAVE_TILT 0.02          // slope of the ripples in the running film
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
    float3 q = frac(p.xyx * float3(.1031, .1030, .0973));
    q += dot(q, q.yxz + 33.33);
    return frac((q.xxy + q.yzz) * q.zyx);
}

void addWater(Input i, inout Output o) {
    float wet = i.albedoWet.w;
    float3 N = normalize(i.N), px = ddx(i.world.xyz), py = ddy(i.world.xyz);
    float steep = saturate((.93 - abs(N.y)) * 5) * saturate(N.y * 4 + 1.6), level = saturate(N.y * 20 - 18.8);
    float2 tiling = detailTiling.xy * .5, t = i.uv * tiling, tx = ddx(t), ty = ddy(t);
    // Two scalars only: the driver may run these on dry tanks too.
    float2 bend = fwidth(float2(i.N.y, i.N.x - i.N.z * .6));

    float bumps = 1 - FILM_FLATTENS * wet;
    float3 normal = i.normal.xyz * float3(bumps, bumps, 1);
    o.normal.xyz = normalize(normal);
    o.finish.x = lerp(i.finish.x, min(i.finish.x, FILM_GLOSS_LIMIT), wet * steep);
    o.albedo.xyz *= 1 - DAMP_DARKENS * wet * (1 - wet);
    // No streaks on barrels, no drops on thin pipes, neither on undersides.
    float curve = (bend.x + bend.y) / max(length(abs(px) + abs(py)), 1e-5);     // 1 / radius in metres
    float under = saturate(N.y * 4 + 1.6), smooth = saturate(2 - .6 * curve) * under;
    float film = saturate(i.below.w * 12), still = film * saturate(2 - .06 * curve) * under;
    [branch] if (still <= 0) return;

    float2 size;
    occlusion.GetDimensions(size.x, size.y);
    float pool = 0;
    [branch] if (level > 0) {
        // Water stays where the plate lies lower than its surroundings; dirt makes the outline ragged.
        float texels = length(size / (tiling * METRES)) * .7;                   // of one metre
        float broad = occlusion.SampleLevel(wrap, i.uv, log2(texels * .5)).y, near = occlusion.SampleLevel(wrap, i.uv, log2(texels * .05)).y;
        float ground = .55 - 1.5 * (broad - near) + .9 * (i.below.x - .5);
        float depth = saturate(i.below.w * 5) - ground;
        pool = saturate(depth * 5) * level * film;
        o.albedo.xyz *= 1 - POOL_DARKENS * saturate(depth * 5 + 1) * level * film;     // the paint around a pool is soaked
        o.finish.x = lerp(o.finish.x, POOL_GLOSS, pool);
        normal = lerp(normal, float3(0, 0, 1), pool);
    }

    // Uphill in texture space, as the nearest of 8 directions so that a whole plate agrees.
    float area = tx.x * ty.y - tx.y * ty.x;
    float2 g = float2(px.y * ty.y - py.y * tx.y, py.y * tx.x - px.y * ty.x) * (area < 0 ? -1 : 1);
    g = steep > 0 ? round(g / (length(g) + 1e-12) * 1.3066) : float2(0, 1);
    g /= max(length(g), 1);
    float2x2 flow = float2x2(g.y, -g.x, g.x, g.y) * METRES;
    float2 c = mul(flow, t), cx = mul(flow, tx), cy = mul(flow, ty);            // x across the streaks, y uphill
    float across = length(float2(cx.x, cy.x)), along = length(float2(cx.y, cy.y));   // of one pixel, in metres
    float2 tilt = 0;
    float lens = 0, glint = 0, water = 0;

    // Water runs while the paint is well below the wet line, so streaks stop long before the paint is dry.
    float run = saturate(i.below.w * 7 - .15) * smooth * steep;
    [branch] if (run > 0) {
        float column = floor(c.x / COLUMN);
        float3 own = hash(float2(column, 7));
        float k = own.x, r = own.y;
        // Drops run down each column one after another. They slow down and speed up, leave a tail that fades behind
        // them and each takes its own path, so no line stands still.
        float speed = lerp(.25, .7, k), every = lerp(.4, .9, r);
        float fall = c.y + frameTime.x * speed + .25 * speed * sin(frameTime.x * (1.7 + 1.6 * r) + k * 40);
        float turn = fall / every + k;
        float2 drop = hash(float2(column, floor(turn))).xy;
        float way = drop.x, big = drop.y, above = frac(turn) * every;           // metres above the lower end of the drop
        float radius = DROP * lerp(1, 2.2, big * big) * (.6 + .4 * run);
        float beside = (frac(c.x / COLUMN) - lerp(.3, .7, way) - .12 * sin(c.y * 17 + way * 40)) * COLUMN;
        float supply = saturate(lerp(.25, 1.7, own.z)) * run * 1.4, need = .6 * frac(k * 13 + r * 29);
        [branch] if (own.z > DRY_COLUMNS && supply > need && way < .35 + .65 * run && abs(beside) < 1.3 * radius + .5 * across) {
            // Running water needs a source: a sharp drop in occlusion 6 to 80 cm uphill, or water draining at the waterline.
            // A deep ledge collects more water than a seam, so its streaks are longer.
            float2 up = g / (tiling * METRES);                                  // one metre
            float texels = length(up * size), source = 0, strong = 0, last = 0, slope = 0;
            float before = occlusion.SampleLevel(wrap, i.uv, log2(size.x) - 7).y;
            float reach = (.5 + r) * saturate(1.4 - N.y) * (.5 + .5 * run);
            float d = .06 + .01 * k;
            [unroll] for (int n = 0; n < 3; n++) {
                float here = occlusion.SampleLevel(wrap, i.uv + up * d, log2(texels * d * 1.1)).y;
                float edge = before - here - EDGE_MIN - 2 * max(slope, 0) * (d - last); // soft shading is no edge
                float ledge = saturate(edge * 5), found = saturate(edge * 14) * saturate(2 - 2 * d / (reach * lerp(.12, 1.2, ledge)));
                strong = max(strong, ledge * found);
                source = max(source, found);
                slope = (before - here) / (d - last);
                before = here;
                last = d;
                d *= 3.4;
            }
            source = max(source, .6 * saturate(1.2 - (i.world.y - waterLevel.x) / (.15 + .45 * r)));
            float amount = saturate((saturate(source * lerp(.25, 1.7, own.z)) * run * 1.4 - need) * 3);

            float head = saturate(above / radius * .5), tail = exp2(-above / (lerp(.06, .45, strong) * (.6 + .8 * big))) * saturate(4 - 4 * frac(turn));
            float halfWidth = radius * (above < 2 * radius ? sqrt(head * (2 - head)) : lerp(.35, 1, tail)) + 1e-4;
            float offset = beside / halfWidth, soft = max(.6, across / halfWidth);
            water = saturate((1 + soft * .5 - abs(offset)) / soft) * amount * tail * saturate(3 * halfWidth / across);
            offset = clamp(offset, -1, 1);
            // The head is bright below and dark above, the tail bright inside with a dark outline.
            float trail = saturate((above - 2.5 * radius) / max(along, .5 * radius) + .5);
            lens = water * lerp(max(1 - above / (1.25 * radius), -1), .9 - 1.8 * offset * offset, trail);
            glint = water * max(saturate(1 - abs(above / radius - 1.6) * 1.5), .3) * saturate(1 - 2 * abs(offset));
            tilt = float2(offset, head - 1) * water * RUN_TILT;
        }

        // Faint ripples roll down the film. They fade before they are finer than the pixels.
        {
            float2 wave = (c.y + frameTime.x * float2(.32, .24)) * float2(72, 131) + float2(1.5, -2) * sin(c.x * float2(9, 14));
            tilt.y += dot(cos(wave), saturate(2 - along * float2(60, 110))) * WAVE_TILT * run * (1 - water);
        }
    }

    // Still drops stay behind on wet paint, in a grid. From afar only larger ones show, so the grid grows with the
    // pixels: every patch changes size at a distance of its own and hides its drops while it does.
    // The grid ignores the way down, so the drops stay where they are when that changes.
    float footprint = max(length(cx), length(cy)), fade = saturate(2.2 - footprint * BEAD_PIXELS / BEAD_MAX);
    [branch] if (fade * (1 - water) * (1 - pool) > 0) {
        float2 place = t * METRES;
        float patch = frac(dot(floor(place / BEAD_MAX), float2(.7549, .5698)));
        float scale = clamp(log2(footprint * BEAD_PIXELS / BEAD) + .5 + .5 * patch, 0, 3), size2 = BEAD * exp2(min(floor(scale), 2));
        float2 cell = place / size2;
        float3 random = hash(floor(cell) + size2 * 1000);
        float spot = .16 + .3 * random.z * random.z * random.z;
        float2 from = (frac(cell) - .5 - (.5 - spot) * (random.xy * 2 - 1)) / spot;
        float bead = saturate(4 * (1 - dot(from, from))) * saturate((still * .9 * frac(patch * 7.3) - frac(random.x * 7 + random.y * 5)) * 8)
            * (1 - water) * (1 - pool) * fade * saturate(8 * min(abs(scale - 1), abs(scale - 2)));
        from = mul(flow, from) / METRES;
        tilt += from * bead * BEAD_TILT;
        lens -= from.y * bead;
        glint += bead * saturate(1 - 5 * dot(from - float2(0, .45), from - float2(0, .45)));
        water = max(water, bead);
    }

    // Tilt the normal across running water and around the drops, along the surface directions of c.
    float3 r1 = cross(py, N), r2 = cross(N, px);
    float det = dot(px, r1);
    tilt *= (det < 0 ? -1 : 1) / max(abs(det), 1e-9);
    float3 slant = r1 * dot(tilt, float2(cx.x, cx.y)) + r2 * dot(tilt, float2(cy.x, cy.y));
    slant /= max(1, length(slant) * 1.4);
    o.normal.xyz = normalize(normal + float3(dot(slant, i.T), dot(slant, i.B), 0));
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
