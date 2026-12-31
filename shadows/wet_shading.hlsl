// Water on tanks. wet_shading.py compiles this and inserts it into the game's hull shaders, straight after
// the engine has blended the stickers in. v6 to v12 and the outputs are registers of that shader.
//
// WATER needs the occlusion map of painted tanks. The other hull shaders only get the sticker part.

#define METRES 2.42             // per repeat of the detail texture, twice
#define COLUMN 0.075            // metres; one drop runs down each at a time
#define DROP 0.0085             // metres, smallest radius of a running drop
#define RUN_DARKENS 0.5
#define RUN_TILT 1.1
#define BEAD 0.014              // metres between drops
#define BEAD_TILT 0.8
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
    float4 below : TEXCOORD8;           // x: how far below the wet line, as a share of the tank's height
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

float hash(float2 p) {
    p = frac(p * float2(.1031, .1130));
    p += dot(p, p.yx + 33.33);
    return frac((p.x + p.y) * p.x);
}

void addWater(Input i, inout Output o) {
    float wet = i.albedoWet.w;
    float3 N = normalize(i.N), px = ddx(i.world.xyz), py = ddy(i.world.xyz);
    float steep = saturate((.93 - abs(N.y)) * 5) * saturate(N.y * 4 + 1.6);
    float2 tiling = detailTiling.xy * .5, t = i.uv * tiling, tx = ddx(t), ty = ddy(t);
    // Two scalars only: the driver may run these on dry tanks too.
    float2 bend = fwidth(float2(i.N.y, i.N.x - i.N.z * .6));

    float bumps = 1 - FILM_FLATTENS * wet;
    float3 normal = i.normal.xyz * float3(bumps, bumps, 1);
    o.normal.xyz = normalize(normal);
    o.finish.x = lerp(i.finish.x, min(i.finish.x, FILM_GLOSS_LIMIT), wet * steep);

    // Water runs while the paint is well below the wet line, so streaks stop long before the paint is dry.
    // None on barrels and pipes.
    float run = saturate(i.below.x * 7 - .15) * saturate(2 - .6 * (bend.x + bend.y) / max(length(abs(px) + abs(py)), 1e-5));
    [branch] if (run <= 0) return;

    // Uphill in texture space, as the nearest of 8 directions so that a whole plate agrees.
    float area = tx.x * ty.y - tx.y * ty.x;
    float2 g = float2(px.y * ty.y - py.y * tx.y, py.y * tx.x - px.y * ty.x) * (area < 0 ? -1 : 1);
    g = round(g / (length(g) + 1e-12) * 1.3066);
    g /= max(length(g), 1);
    float2x2 flow = float2x2(g.y, -g.x, g.x, g.y) * METRES;
    float2 c = mul(flow, t), cx = mul(flow, tx), cy = mul(flow, ty);            // x across the streaks, y uphill
    float column = floor(c.x / COLUMN), k = hash(float2(column, 7)), r = hash(float2(column, 31));

    // Running water needs a source: a sharp drop in occlusion 5 to 60 cm uphill, or water draining at the waterline.
    float2 size, up = g / (tiling * METRES);                                    // one metre
    occlusion.GetDimensions(size.x, size.y);
    float texels = length(up * size), source = 0, reach = lerp(.4, 1.6, r), last = 0, slope = 0;
    float before = occlusion.SampleLevel(wrap, i.uv, log2(size.x) - 7).y;
    [unroll] for (int n = 0; n < 5; n++) {
        float d = .05 * pow(1.85, n) + .01 * k;
        float here = occlusion.SampleLevel(wrap, i.uv + up * d, log2(texels * d * .55)).y;
        float edge = before - here - EDGE_MIN - 2 * max(slope, 0) * (d - last); // soft shading is no edge
        source = max(source, saturate(edge * 14) * saturate(1.25 - d / reach));
        slope = (before - here) / (d - last);
        before = here;
        last = d;
    }
    source = max(source, .6 * saturate(1.2 - (i.world.y - waterLevel.x) / (.15 + .45 * r)));
    float amount = saturate(source * lerp(.25, 1.5, hash(float2(column, 53)))) * run * 1.3;
    amount = saturate((amount - .8 * hash(float2(column, 97))) * 3) * steep;

    // Each column has drops running down it, one after another. They slow down and speed up, leave a short tail that
    // fades behind them and each takes its own path, so no line stands still.
    float speed = lerp(.25, .7, k), every = lerp(.4, .9, r);
    float fall = c.y + frameTime.x * speed + .25 * speed * sin(frameTime.x * (1.7 + 1.6 * r) + k * 40);
    float turn = floor(fall / every + k), way = hash(float2(column, turn)), big = hash(float2(turn, column + 13));
    float above = frac(fall / every + k) * every;                               // metres above the lower end of the drop
    float pixel = sqrt(abs(area)) * METRES, radius = DROP * lerp(1, 2.2, big * big) * (.6 + .4 * run);
    float middle = lerp(.3, .7, way) + .1 * sin(c.y * 13 + way * 40) + .04 * sin(c.y * 31 + way * 90);
    float head = saturate(above / radius * .5), tail = exp2(-above / lerp(.08, .22, big));
    float halfWidth = radius * (above < 2 * radius ? sqrt(head * (2 - head)) : lerp(.35, 1, tail)) + 1e-4;
    float offset = (frac(c.x / COLUMN) - middle) * COLUMN / halfWidth;
    float soft = max(.6, pixel / halfWidth), shape = saturate((1 + soft * .5 - abs(offset)) / soft);
    float streak = shape * amount * tail * saturate(3 * halfWidth / pixel) * (way < .35 + .65 * run);

    // Drops that stand still, only where they are larger than a pixel.
    float2 cell = c / BEAD, id = floor(cell);
    float pick = hash(id + 17), spot = lerp(.18, .42, pick);
    float2 from = (cell - id - .5 - (.5 - spot) * (float2(hash(id + 3), hash(id + 41)) * 2 - 1)) / spot;
    float bead = saturate(6 * (1 - dot(from, from))) * saturate(1.6 - pixel * 400) * (pick < run * .7) * (1 - streak);

    // Tilt the normal across running water and around the drops, along the surface directions of c.
    float3 r1 = cross(py, N), r2 = cross(N, px);
    float det = dot(px, r1);
    float2 tilt = float2(clamp(offset, -1, 1), head - 1) * streak * RUN_TILT + from * bead * BEAD_TILT;
    tilt *= (det < 0 ? -1 : 1) / max(abs(det), 1e-9);
    float3 slant = r1 * dot(tilt, float2(cx.x, cx.y)) + r2 * dot(tilt, float2(cy.x, cy.y));
    slant /= max(1, length(slant) * 1.4);
    o.normal.xyz = normalize(normal + float3(dot(slant, i.T), dot(slant, i.B), 0));
    o.albedo.xyz *= 1 - RUN_DARKENS * (1 - .4 * wet) * streak;
    o.finish.x = lerp(o.finish.x, .97, max(streak, bead));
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
