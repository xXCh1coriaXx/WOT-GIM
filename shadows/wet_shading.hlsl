// Water on tanks. wet_shading.py compiles this and inserts it into the game's hull shaders, straight after
// the engine has blended the stickers in. v6 to v12 and the outputs are registers of that shader.
//
// WATER needs the occlusion map of painted tanks. The other hull shaders only get the sticker part.

#define PATTERN_ACROSS 0.5      // streak pattern repeats, relative to the dirt texture
#define PATTERN_ALONG 0.035     // the same along the streak: long and thin
#define FLOW_SPEED 0.008
#define DROP_HEIGHT 0.007       // metres
#define STREAK_TILT 0.75
#define WATER_DARKENS 0.4
#define STICKER_DARKENS 0.45    // as much as wet paint
#define STICKER_KEEPS 0.8       // share of the paint's finish a dry sticker takes over
#define FILM_FLATTENS 0.85      // the water film hides small bumps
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
    float4 dirtHere : TEXCOORD8;        // the game's own read of the dirt texture
    float4 paintSticker : TEXCOORD9;    // paint without stickers; w: sticker opacity
    float4 paintFinish : TEXCOORD10;
};
struct Output {
    float4 albedo : SV_Target0;
    float4 finish : SV_Target1;
    float4 normal : SV_Target2;
};

#ifdef WATER
Texture2D dirt : register(DIRT);
Texture2D occlusion : register(OCCLUSION);
SamplerState wrap : register(WRAP);

float hash(float2 p) {
    p = frac(p * float2(.1031, .1130));
    p += dot(p, p.yx + 33.33);
    return frac((p.x + p.y) * p.x);
}

float streak(float2 at, float2 dx, float2 dy, float threshold) {
    return smoothstep(threshold, threshold + .38, dirt.SampleGrad(wrap, at, dx, dy).z);
}

void addWater(Input i, inout Output o) {
    float wet = i.albedoWet.w;
    float3 N = normalize(i.N), px = ddx(i.world.xyz), py = ddy(i.world.xyz);
    float steep = saturate((.93 - abs(N.y)) * 5) * saturate(N.y * 4 + 1.6), top = saturate((N.y - .55) * 4);
    float2 size;
    occlusion.GetDimensions(size.x, size.y);

    // Uphill in texture space, as the nearest of 8 directions so that a whole plate agrees.
    float2 tiling = detailTiling.xy * .5, t = i.uv * tiling, tx = ddx(t), ty = ddy(t);
    float area = tx.x * ty.y - tx.y * ty.x;
    float2 g = float2(px.y * ty.y - py.y * tx.y, py.y * tx.x - px.y * ty.x) * (area < 0 ? -1 : 1);
    g = round(g / (length(g) + 1e-12) * 1.3066);
    g /= max(length(g), 1);
    float2x2 flow = float2x2(g.y, -g.x, g.x, g.y);
    float2 c = mul(flow, t), cx = mul(flow, tx), cy = mul(flow, ty);
    c.x += sin(c.y * 17 + c.x * 5) * .006 + sin(c.y * 41 + c.x * 9) * .003;     // paths bend a little
    float column = floor(c.x * PATTERN_ACROSS * 32), k = hash(float2(column, 7)), r = hash(float2(column, 31));

    // A streak needs a source: a sharp drop in occlusion 5 to 60 cm uphill, or water draining at the waterline.
    float2 up = g / (tiling * 2.42);                                            // one metre
    float texels = length(up * size), source = 0, reach = lerp(.3, 1.4, r * r), last = 0, slope = 0;
    float before = occlusion.SampleLevel(wrap, i.uv, log2(size.x) - 7).y;
    [unroll] for (int n = 0; n < 5; n++) {
        float d = .05 * pow(1.85, n) + .01 * k;
        float here = occlusion.SampleLevel(wrap, i.uv + up * d, log2(texels * d * .3)).y;
        float edge = before - here - EDGE_MIN - 2 * max(slope, 0) * (d - last); // soft shading is no edge
        source = max(source, saturate(edge * 9) * saturate(1.25 - d / reach));
        slope = (before - here) / (d - last);
        before = here;
        last = d;
    }
    source = max(source, .6 * saturate(1.2 - (i.world.y - waterLevel.x) / (.15 + .45 * r)));

    // None on barrels and pipes. Two scalars only: the driver may run these on dry tanks too.
    float2 bend = fwidth(float2(i.N.y, i.N.x - i.N.z * .6));
    float flat = saturate(2 - .6 * (bend.x + bend.y) / max(length(abs(px) + abs(py)), 1e-5));
    float keep = saturate(source * lerp(.25, 1.5, hash(float2(column, 53)))) * flat;

    // Fade before the pattern gets smaller than a pixel.
    float pixel = sqrt(abs(area)), streakFade = saturate(1.8 - pixel * 130), dropFade = saturate(1.7 - pixel * 330);
    float2 s = float2(PATTERN_ACROSS, PATTERN_ALONG);
    float2 at = c * s + float2(0, frameTime.x * lerp(.6, 1.6, k) * FLOW_SPEED + k);
    float base = lerp(.9, .05, saturate(wet * 1.2)), threshold = base + .32 * (1 - keep), live = steep * saturate(keep * 5);
    float a = streak(at, cx * s, cy * s, threshold) * live, a2 = streak(at + float2(.006, 0), cx * s, cy * s, threshold) * live;
    float d = saturate((i.dirtHere.z - base - .05) / .38), drops = top * flat * dropFade;
    float water = max(a * streakFade, d * d * (3 - 2 * d) * drops);

    // Tilt the normal by the drops' height and across the streaks.
    float3 r1 = cross(py, N), r2 = cross(N, px);
    float det = dot(px, r1);
    float3 tilt = sign(det) * 6 * d * (1 - d) / .38 * drops * DROP_HEIGHT
                * (ddx_fine(i.dirtHere.z) * r1 + ddy_fine(i.dirtHere.z) * r2) / max(abs(det), 1e-9);
    float3 across = cross(N, float3(0, 1, 0));
    across *= (dot(px, across) * cx.x + dot(py, across) * cy.x < 0 ? -1 : 1) / max(length(across), .05);
    tilt += across * (a2 - a) * streakFade * STREAK_TILT;
    tilt /= max(1, length(tilt) * 1.4);
    float bumps = 1 - FILM_FLATTENS * wet;
    o.normal.xyz = normalize(i.normal.xyz * float3(bumps, bumps, 1) - float3(dot(tilt, i.T), dot(tilt, i.B), 0));
    o.albedo.xyz = i.albedoWet.xyz * (1 - WATER_DARKENS * water);
    float film = lerp(i.finish.x, min(i.finish.x, FILM_GLOSS_LIMIT), wet * steep);
    o.finish.x = lerp(film, .97, max(water, keep * steep * wet * .4));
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
