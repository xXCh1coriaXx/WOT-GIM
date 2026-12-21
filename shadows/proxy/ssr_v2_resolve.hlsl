// Water misses have zero alpha. Negative X encodes an enclosed sample, negative Y a lower
// sample, and Y = -3 an empty miss. Decode these only with the matching v2.7 resolve.
// SSR v2.7 resolve (ssr.10 #2 slot). Same inputs and output as stock; pairs only with the v2.7 trace, which negates
// hit.z on water hits.
// - Water (exact planar hits): history clamped to the YCoCg min/max of the premultiplied centre + 4 neighbours,
//   alpha too. Holes are rare there and the tight box keeps flicker lowest.
// - Glossy solids (march hits toggle hit/miss on thin reeds under jitter): bounds from the straight colour of the
//   taps that hit, so holes do not drag history to black; holes filled from the valid neighbours; history alpha
//   clamped loosely (mean - ALPHA_FLOOR_SLACK to max + ALPHA_SLACK).
// - Fixed history keep, no sharpening. History that reprojects off screen is rejected.
// - Reprojection uses |hit.z|: the mirrored image's depth for water (exact for a plane), the hit depth for solids.
// Cost: one YCoCg transform per tap (YCoCg is linear, so the premultiplied water box is alpha * the straight one) and
// one set of bounds, chosen per pixel.
// SSR v3 offline candidate. Water trace stores signed virtual depth for direct
// samples and an explicit signed miss marker. Validated bilinear history uses
// the previous virtual hit and previous water receiver depths per contributing tap.
// Direct opacity comes from the current trace. Unsupported misses cannot keep history.
// Glossy solids retain the established resolve for eligible materials; ineligible receivers return zero.
cbuffer Globals : register(b0) {
    float4 historyScale : packoffset(c1);
    float2 sourceScale : packoffset(c3);
    float2 colorScale : packoffset(c4);
    float2 texel : packoffset(c6);
};
cbuffer PerFrame : register(b1) { float2 jitter : packoffset(c3); };
cbuffer PerView : register(b2) {
    row_major float4x4 previous : packoffset(c20);
    row_major float4x4 corners : packoffset(c36);
    float3 camera : packoffset(c65);
    float farPlane : packoffset(c70);
};
#ifndef HISTORY_KEEP
#define HISTORY_KEEP 0.85
#endif
#ifndef ALPHA_SLACK
#define ALPHA_SLACK 0.25
#endif
#ifndef ALPHA_FLOOR_SLACK
#define ALPHA_FLOOR_SLACK 0.1
#endif
SamplerState linearHistory : register(s0);
SamplerState pointHit : register(s1);
SamplerState pointColor : register(s2);
Texture2D<float4> hits : register(t0);
Texture2D<float4> colors : register(t1);
Texture2D<float4> history : register(t2);
Texture2D<float4> previousHits : register(t3);
Texture2D<float> depth : register(t4);
Texture2D<float> previousDepth : register(t5);

float2 reproject(float2 uv, float depth)
{
    uv -= jitter;
    float3 ray = lerp(lerp(corners[0].xyz, corners[1].xyz, uv.y), lerp(corners[2].xyz, corners[3].xyz, uv.y), uv.x);
    float4 clip = mul(float4(camera + ray * depth, 1), previous);
    return clip.xy / max(clip.w, 1e-5) * float2(0.5, -0.5) + 0.5;
}

float3 receiverRay(float2 uv) {
    float2 u = uv - jitter;
    return lerp(lerp(corners[0].xyz,corners[1].xyz,u.y),
                lerp(corners[2].xyz,corners[3].xyz,u.y),u.x);
}

float3 YCoCg(float3 c) { return float3(dot(c, float3(0.25, 0.5, 0.25)), dot(c, float3(0.5, 0, -0.5)), dot(c, float3(-0.25, 0.5, -0.25))); }
float3 RGB(float3 c) { return float3(c.x + c.y - c.z, c.x + c.z, c.x - c.y - c.z); }

float4 hitAt(float2 uv, float2 o) { return hits.SampleLevel(pointHit, saturate(uv + o * texel) * sourceScale, 0); }


// Subpixel radiance reconstruction at the *source* pixel. Accept only texels
// whose previous view depth agrees with the reconstructed reflected object.
// Preserve the center sample if no compatible source neighbourhood is available.
float3 sourceColor(float4 h,float3 ray,float receiver,uint pw,uint ph) {
    float3 fallback=clamp(colors.SampleLevel(pointColor,saturate(h.xy)*colorScale,0).rgb,0,100);
    if (pw == 0 || ph == 0) return fallback;
    if(receiver>=0)return fallback;
    bool sky=h.z<=-.9998;
    float3 p=camera+ray*(-h.z*farPlane);
    float level=camera.y-ray.y*receiver;
    p.y=2*level-p.y;
    float4 clip=mul(float4(p,1),previous);
    if(!sky&&clip.w<=0)return fallback;
    float2 coord=h.xy*float2(pw,ph)-.5;
    int2 cell=int2(floor(coord));
    float2 f=frac(coord);
    // Fetch the same four depths in one gather. Sample halfway inside the
    // requested footprint, and retain the original coordinate boundary checks.
    float2 gatherUV = (float2(cell) + 1.0) / float2(pw, ph);
    float4 depthTaps = previousDepth.GatherRed(pointHit, gatherUV);
    const float4 z = depthTaps.wzxy * farPlane;
    const bool4 matches = sky ? z >= farPlane * .9999
        : ((z > 0) & (abs(z - clip.w) < max(.18, clip.w * .007)));
    const int4 px = cell.x + int4(0, 1, 0, 1);
    const int4 py = cell.y + int4(0, 0, 1, 1);
    const bool4 valid = matches & (px >= 0) & (px < int(pw)) & (py >= 0) & (py < int(ph));
    const float4 weight = float4(1-f.x, f.x, 1-f.x, f.x) * float4(1-f.y, 1-f.y, f.y, f.y);
    float3 sum = 0;
    float support = 0;
    [unroll] for (int k = 0; k < 4; ++k) {
        if (!valid[k]) continue;
        sum += clamp(colors.Load(int3(px[k], py[k], 0)).rgb, 0, 100) * weight[k];
        support += weight[k];
    }
    return support>.1?sum/support:fallback;
}
float4 main(float4 position : SV_Position, float3 unused : TEXCOORD0, float2 uv : TEXCOORD1) : SV_Target
{
    float4 h[5];
    h[0] = hitAt(uv, 0);
    [branch] if (h[0].z == 0) return 0;
    bool borrowed = h[0].y < 0 && h[0].w == 0;
    bool gap = h[0].x < 0 && h[0].w == 0;
    if (gap) h[0].x = -1 - h[0].x;
    float3 fallback = 0; float4 gapSum = 0;
    // Not reflective here or around (z 0): exactly 0. Misses (z 1) go on, so their history alpha fades out through
    // ALPHA_SLACK instead of dropping to the cubemap at once.
    uint dw,dh; depth.GetDimensions(dw,dh);
    const float centerDepth=depth.SampleLevel(pointHit,saturate(uv),0);
    const bool water = dw>0 ? centerDepth<0 : h[0].z<0;
    const bool directWater = water && h[0].z < 0 && h[0].w > 0;
    // Ordinary solid receivers need neither donor color nor water bounds.
    // In particular a zero-opacity tap has no influence on any solid math.
    [branch] if (!water && !gap && !borrowed) {
        float4 t0 = 0, sum = 0;
        float3 lo = 1e9, hi = -1e9;
        float aHi = 0;
        [unroll] for (int i=0; i<5; ++i) {
            float2 offset=float2(i==3?1:(i==4?-1:0),i==1?1:(i==2?-1:0));
            float4 tap=i == 0 ? h[0] : hitAt(uv,offset);
            if(tap.w <= 0) continue;
            bool neighborWater=dw>0 ? depth.SampleLevel(pointHit,saturate(uv+offset*texel),0)<0 : tap.z<0;
            if(neighborWater) continue;
            float a=saturate(tap.w);
            float3 c=clamp(colors.SampleLevel(pointColor,saturate(tap.xy)*colorScale,0).rgb,0,100);
            float4 t=float4(c*a,a);
            float3 y=YCoCg(c);
            lo=min(lo,y);
            hi=max(hi,y);
            aHi=max(aHi,a);
            if(i==0)t0=t;else sum+=t;
        }
        if(t0.w+sum.w<=0) return 0;
        float4 current=lerp(t0,sum*.25,1-t0.w);
        float2 prevUV=reproject(uv,abs(h[0].z)*farPlane);
        if(any(prevUV!=saturate(prevUV))) return float4(current.rgb/max(current.w,1e-4),current.w);
        float4 old=clamp(history.SampleLevel(linearHistory,min(prevUV,1-historyScale.zw)*historyScale.xy,0),
            0,float4(100,100,100,1));
        old.w=clamp(old.w,(t0.w+sum.w)*.2-ALPHA_FLOOR_SLACK,aHi+ALPHA_SLACK);
        old.rgb=RGB(clamp(YCoCg(old.rgb),lo,hi))*old.w;
        float4 outPremul=lerp(current,old,HISTORY_KEEP);
        return float4(outPremul.rgb/max(outPremul.w,1e-4),outPremul.w);
    }
    [branch] if (water && h[0].w == 0 && !gap && !borrowed) return 0;
    // A direct water hit cannot be a tagged donor. Its only temporal input
    // is geometry-validated history, so skip the generic spatial/solid resolve.
    [branch] if (directWater) {
        uint pw,ph,cw,ch;
        previousDepth.GetDimensions(pw,ph);
        colors.GetDimensions(cw,ch);
        if (pw != cw || ph != ch || dw == 0 || dh == 0 || any(colorScale != 1)) pw = ph = 0;
        uint historyWidth,historyHeight;
        previousHits.GetDimensions(historyWidth,historyHeight);
        if ((pw == 0 || ph == 0) && (historyWidth == 0 || historyHeight == 0)) {
            float a = saturate(h[0].w);
            float3 color = clamp(colors.SampleLevel(pointColor,saturate(h[0].xy)*colorScale,0).rgb,0,100);
            return float4(color*a/max(a,1e-4),a);
        }
        float3 ray = receiverRay(uv);
        float receiver = centerDepth*farPlane;
        float3 c = sourceColor(h[0],ray,receiver,pw,ph);
        float a = saturate(h[0].w);
        float4 current = float4(c * a, a);
        float4 clip=mul(float4(camera+ray*(-h[0].z*farPlane),1),previous);
        float2 prevUV=clip.xy/max(clip.w,1e-5)*float2(.5,-.5)+.5;
        if (any(prevUV != saturate(prevUV))) return float4(current.rgb / max(a, 1e-4), a);
    const uint hw=historyWidth,hh=historyHeight;
    float4 verifiedHistory=0;
    if(hw>0&&hh>0&&all(historyScale.xy==1)&&all(sourceScale==1)&&all(prevUV>=0)&&all(prevUV<1)&&h[0].z>-.998) {
        float2 coord=prevUV*float2(hw,hh)-.5;
        int2 cell=int2(floor(coord));
        float2 fraction=frac(coord);
        const float2 tapUV = (float2(cell) + 1) / float2(hw,hh);
        uint dw,dh; previousDepth.GetDimensions(dw,dh);
        const bool sameSize = dw == hw && dh == hh;
        const float4 priorZ = previousHits.GatherBlue(pointHit,tapUV).wzxy;
        const float4 priorW = previousHits.GatherAlpha(pointHit,tapUV).wzxy;
        const float4 depthTaps = previousDepth.GatherRed(pointHit,tapUV).wzxy;
        const int4 px = cell.x + int4(0,1,0,1);
        const int4 py = cell.y + int4(0,0,1,1);
        const bool4 mask = (px >= 0) & (px < int(hw)) & (py >= 0) & (py < int(hh)) &
            (priorW > .1) & (priorZ < 0) &
            (abs(-priorZ * farPlane - clip.w) < max(.5, clip.w * .012));
        const float4 w = float4(1-fraction.x,fraction.x,1-fraction.x,fraction.x) *
                         float4(1-fraction.y,1-fraction.y,fraction.y,fraction.y);
        if (clip.w > 0) {
            [unroll] for (int k = 0; k < 4; ++k) {
                if (!mask[k]) continue;
                const int3 q = int3(px[k],py[k],0);
                if ((sameSize ? depthTaps[k] : previousDepth.Load(q)) >= 0) continue;
                float4 v=history.Load(q);
                if(v.w<=.1)continue;
                verifiedHistory+=float4(v.rgb*v.w,v.w)*w[k];
            }
        }
    }
    // History opacity is bounded by one, so verified alpha cannot exceed the
    // sum of contributing weights. Its threshold already implies support.
    if(verifiedHistory.w>.01) {
        // Preserve current direct confidence and history in straight colour space.
    h[1] = hitAt(uv, float2(0, 1));
    h[2] = hitAt(uv, float2(0, -1));
    h[3] = hitAt(uv, float2(1, 0));
    h[4] = hitAt(uv, float2(-1, 0));
        float3 low=YCoCg(current.rgb/max(current.w,1e-4));
        float3 high=low;
        [unroll] for(int k=1;k<5;++k) {
            if(h[k].w<=.1||h[k].z>=0||abs(h[k].z-h[0].z)*farPlane>max(.5,-h[0].z*farPlane*.015)) continue;
            float2 offset=float2(k==3?1:(k==4?-1:0),k==1?1:(k==2?-1:0));
            float2 neighborUV = saturate(uv + offset * texel);
            float neighborDepth = depth.SampleLevel(pointHit,neighborUV,0)*farPlane;
            float3 c=YCoCg(sourceColor(h[k],receiverRay(neighborUV),neighborDepth,pw,ph));
            low=min(low,c); high=max(high,c);
        }
        float3 bounded=RGB(clamp(YCoCg(verifiedHistory.rgb/max(verifiedHistory.w,1e-4)),low,high));
        current.rgb=lerp(current.rgb,bounded*current.w,.75);
    }
        return float4(current.rgb / max(a, 1e-4), a);
    }

    [branch] if (water) {
        float4 center=h[0];
        bool lower=center.y<0 && center.y>-2.5 && center.w==0;
        if(lower) center.y=-1-center.y;
        float3 fallback=clamp(colors.SampleLevel(pointColor,saturate(center.xy)*colorScale,0).rgb,0,100);
        bool receiverWater=dw>0 ? depth.SampleLevel(pointHit,saturate(uv),0)<0 : center.z<0;
        float a=receiverWater?saturate(center.w):0;
        float4 outPremul=float4(fallback*a,a);
        float2 prevUV=reproject(uv,abs(center.z)*farPlane);
        if(any(prevUV!=saturate(prevUV))) return float4(outPremul.rgb/max(outPremul.w,1e-4),outPremul.w);
        if(gap && max(fallback.x,max(fallback.y,fallback.z))<.3 && outPremul.w<.85)
            outPremul+=float4(fallback,1)*(.85-outPremul.w);
        if((gap||borrowed) && outPremul.w<.4998) {
            float4 donors=receiverWater&&(gap||lower)?float4(fallback,1):0;
            [unroll] for(int k=1;k<5;++k) {
                float2 offset=float2(k==3?1:(k==4?-1:0),k==1?1:(k==2?-1:0));
                float4 tap=hitAt(uv,offset);
                bool tagged=tap.x<0&&tap.w==0;
                bool lowerTap=tap.y<0&&tap.y>-2.5&&tap.w==0;
                if(!tagged&&!lowerTap) continue;
                bool sameReceiver=dw>0 ? depth.SampleLevel(pointHit,saturate(uv+offset*texel),0)<0 : tap.z<0;
                if(!sameReceiver) continue;
                if(tagged) tap.x=-1-tap.x;
                if(lowerTap) tap.y=-1-tap.y;
                float3 c=clamp(colors.SampleLevel(pointColor,saturate(tap.xy)*colorScale,0).rgb,0,100);
                donors+=float4(c,1);
            }
            float3 donor=donors.rgb/max(donors.w,1);
            float peak=max(donor.x,max(donor.y,donor.z));
            donor*=.3/max(.3,peak);
            float fill=(1-smoothstep(.3,1.1,peak))*saturate(donors.w*.5);
            outPremul+=float4(donor,1)*((.85-outPremul.w)*fill);
        }
        return float4(outPremul.rgb/max(outPremul.w,1e-4),outPremul.w);
    }

    h[1] = hitAt(uv, float2(0, 1));
    h[2] = hitAt(uv, float2(0, -1));
    h[3] = hitAt(uv, float2(1, 0));
    h[4] = hitAt(uv, float2(-1, 0));
    float neighbours = saturate(h[1].w) + saturate(h[2].w) + saturate(h[3].w) + saturate(h[4].w);
    float4 t0 = 0, sum = 0;
    float3 lo = 1e9, hi = -1e9;
    float aLo = 1, aHi = 0;
    [unroll] for (int i = 0; i < 5; ++i)
    {
        float2 offset = float2(i==3?1:(i==4?-1:0),i==1?1:(i==2?-1:0));
        bool neighborWater=dw>0 ? depth.SampleLevel(pointHit,saturate(uv+offset*texel),0)<0 : h[i].z<0;
        float a = neighborWater==water ? saturate(h[i].w) : 0;
        bool tagged = i == 0 ? gap : h[i].x < 0 && h[i].w == 0;
        if (i != 0 && tagged) h[i].x = -1 - h[i].x;
        bool lower = h[i].y < 0 && h[i].y > -2.5 && h[i].w == 0;
        if (lower) h[i].y = -1 - h[i].y;
        float3 c = clamp(colors.SampleLevel(pointColor,saturate(h[i].xy)*colorScale,0).rgb,0,100);
        if (i == 0) fallback = c;
        if (neighborWater==water && (tagged || lower)) gapSum += float4(c,1);
        float4 t = float4(c * a, a);  // premultiplied; a miss is black
        // Water: the premultiplied box (alpha * YCoCg). Solids: the straight colour of the taps that hit.
        float3 y = YCoCg(c) * (water ? a : 1);
        bool valid = water || a > 0;
        lo = valid ? min(lo, y) : lo;
        hi = valid ? max(hi, y) : hi;
        aLo = min(aLo, a);
        aHi = max(aHi, a);
        if (i == 0) t0 = t; else sum += t;
    }
    // Solids: a hole takes the premultiplied mean of its neighbours (a hole among holes stays empty).
    float4 current = water ? t0 : lerp(t0, sum * 0.25, 1 - t0.w);

    float2 prevUV = reproject(uv, abs(h[0].z) * farPlane);
    [branch] if (any(prevUV != saturate(prevUV))) return float4(current.rgb / max(current.w, 1e-4), current.w);
    float4 old = clamp(history.SampleLevel(linearHistory, min(prevUV, 1 - historyScale.zw) * historyScale.xy, 0),
                       0, float4(100, 100, 100, 1));
    // Solids: the floor follows the mean of the five taps, not their minimum. One hole among hits (common on
    // reeds and at the screen sides) would otherwise let history alpha sink far below what the trace finds.
    old.w = water ? clamp(old.w, aLo, aHi) : clamp(old.w, (t0.w + sum.w) * 0.2 - ALPHA_FLOOR_SLACK, aHi + ALPHA_SLACK);
    // Unsupported water misses must not retain an unbounded old colour.
    // Preserve the usual resolve when a direct tap or a tagged donor is present.
    if (h[0].y < -2.5 && neighbours == 0 && gapSum.w == 0) old.w = 0;
    // Water clamps premultiplied history; solids clamp straight history and premultiply after. A solid with no
    // tap that hit (lo > hi) has nothing to bound the colour with: keep it (its alpha still fades).
    float3 oy = YCoCg(old.rgb) * (water ? old.w : 1);
    oy = lo.x <= hi.x ? clamp(oy, lo, hi) : oy;
    old.rgb = RGB(oy) * (water ? 1 : old.w);
    float4 outPremul = lerp(current, old, HISTORY_KEEP);
    if (water) outPremul = current;
    else if(t0.w+sum.w<=0) outPremul=0;

    if (gap && max(fallback.x, max(fallback.y, fallback.z)) < .3 && outPremul.w < .85)
        outPremul += float4(fallback, 1) * (.85 - outPremul.w);
    // Low-confidence misses only. Adjacent tagged samples describe enclosed gaps.
    [branch] if ((gap || borrowed) && outPremul.w < .4998)
    {
        float3 donor = gapSum.rgb;
        float count = gapSum.w;
        donor /= max(count, 1);
        float peak = max(donor.x, max(donor.y, donor.z));
        // Limit the reconstructed sample to the original donor brightness range while retaining hue.
        donor *= .3 / max(.3,peak);
        float fill = (1 - smoothstep(.3, 1.1, peak)) * saturate(count * .5);
        outPremul += float4(donor, 1) * ((.85 - outPremul.w) * fill);
    }
    return float4(outPremul.rgb / max(outPremul.w, 1e-4), outPremul.w);
}
