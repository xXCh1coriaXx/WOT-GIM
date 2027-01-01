// World of Tanks water surface (water_clipmap_instanced / water_flat) for every shader permutation the game ships:
// sharper waves and foam, clearer shallows and steadier reflections at a lower cost than the game's shader.
// build_proxy.py compiles it once per row of water_surface_variants.h and passes the switches (HAS_*) and the stock
// buffer slots (S_*, T_*), so the blob can replace the game's one directly.
#ifndef FOAM_BREAKUP
#define FOAM_BREAKUP 1.0     // how much the fine foam copy breaks up thin foam
#define FOAM_SHADING .35     // bubble shading inside foam
#define WIDEN .5             // highlight widening from the wave slope inside a pixel
#define RIPPLE_SCALE 4.3     // small ripples: size, speed and strength relative to the main waves
#define RIPPLE_SPEED 2.1
#define RIPPLE_STRENGTH .45
#define SHALLOW_CLARITY .45  // share of the map's absorption that acts at the shoreline
#define SLOPE_LIMIT .05      // longest reflection offset, in screens
// Only with WAKES, the option "New wake and foam":
#define WAKE_SLOPE 1.7       // steepness of tank wakes
#define WAKE_RINGS .7        // rings on tank wakes: slope, and turns each time the height halves
#define WAKE_RING_COUNT 7
#define FROTH .8             // froth around a tank
#define BUBBLE_CELL .09      // metres between bubbles, and how many of the places hold one where the water is stirred most
#define BUBBLE_SHARE .9
#define BUBBLE_TILT .9
#define BUBBLE_RIM .38
#define CHURNED float3(.066,.06,.046) // stirred-up mud and air below the froth
#endif
#define SLOT_S(n) register(S_##n)
#define SLOT_T(n) register(T_##n)

cbuffer C0 : register(b0) { float4 cb0[42]; };
cbuffer C1 : register(b1) { float4 cb1[49]; };
cbuffer C2 : register(b2) { float4 cb2[1]; };
cbuffer C3 : register(b3) { float4 cb3[66]; };
cbuffer C4 : register(b4) { float4 cb4[96]; };

SamplerState sPoint:SLOT_S(POINT),sLinear:SLOT_S(LINEAR),sWake:SLOT_S(WAKE),sScene:SLOT_S(SCENE),sReflection:SLOT_S(REFLECTION),
    sWaveA:SLOT_S(WAVEA),sWaveB:SLOT_S(WAVEB),sRamp:SLOT_S(RAMP),sSpray:SLOT_S(SPRAY),sBottom:SLOT_S(BOTTOM);
Texture2D tWaveA:SLOT_T(WAVEA),tWaveB:SLOT_T(WAVEB),tWake:SLOT_T(WAKE),tScene:SLOT_T(SCENE),tBottom:SLOT_T(BOTTOM),tRamp:SLOT_T(RAMP),
    tSpray:SLOT_T(SPRAY),tReflection:SLOT_T(REFLECTION),tDepth:SLOT_T(DEPTH),tUnder:SLOT_T(UNDER);
Texture3D tFog:SLOT_T(FOG);
#if HAS_DIRECTIONS
SamplerState sDirections:SLOT_S(DIRECTIONS);
Texture2D tDirections:SLOT_T(DIRECTIONS);
#endif
#if HAS_AMPLITUDES
SamplerState sAmplitudes:SLOT_S(AMPLITUDES);
Texture2D tAmplitudes:SLOT_T(AMPLITUDES);
#endif
#if HAS_SECOND
SamplerState sSecondA:SLOT_S(SECONDA),sSecondB:SLOT_S(SECONDB);
Texture2D tSecondA:SLOT_T(SECONDA),tSecondB:SLOT_T(SECONDB);
#endif
#if HAS_COAST
SamplerState sCoast:SLOT_S(COAST);
Texture2D tCoast:SLOT_T(COAST);
#endif
#if HAS_OUTLAND
SamplerState sTint:SLOT_S(TINT);
Texture2D tTint:SLOT_T(TINT);
#endif

static const float3 eye=cb3[65].xyz,sun=cb1[37].xyz,UP=float3(0,1,0);
static const float time=cb1[2].x;
static const float2 texScale=cb1[8].xy,inner=1-cb1[8].zw,texLimit=cb1[8].xy<1?(1-2*cb1[8].zw)*cb1[8].xy:1;
static const float2 size=cb0[25].zw-cb0[25].xy,centre=.5*(cb0[25].xy+cb0[25].zw);

float3 clipOf(float3 p){return p.x*cb3[24].xyw+p.y*cb3[25].xyw+p.z*cb3[26].xyw+cb3[27].xyw;}
float2 mapOf(float3 c){return c.xy/c.z*float2(.5,-.5)+.5;}
float3 worldAt(float2 ray,float2 uv){float4 p=ray.x*cb3[60]+ray.y*cb3[61]+rcp(abs(tDepth.SampleLevel(sPoint,uv,0).x))*cb3[62]+cb3[63];return p.xyz/p.w;}
float heightAt(float2 uv){float2 ray=uv/texScale-cb1[3].xy,p=ray.x*cb3[60].yw+ray.y*cb3[61].yw+rcp(abs(tDepth.SampleLevel(sPoint,uv,0).x))*cb3[62].yw+cb3[63].yw;return p.x/p.y;}
float smooth01(float x){return x*x*(3-2*x);}
float3 unpack(float2 n){n=n*2-1;return float3(n,sqrt(saturate(1-dot(n,n))));}

// One wave layer: two animation frames, read once or twice along the flow, turned about the vertical axis.
struct Layer {float2 turn,scroll,flow;float phase,mixing;};
float3 frames(Texture2D a,Texture2D b,SamplerState sa,SamplerState sb,float2 uv,float mixing){
    float3 n=unpack(a.Sample(sa,uv).wy);
    [branch] if(mixing>0)n=lerp(n,unpack(b.Sample(sb,uv).wy),mixing);
    return n;
}
float2 turned(float2 v,float2 t){return float2(dot(v,t),dot(v,float2(-t.y,t.x)));}
Layer layerOf(float2 turn,float2 scroll,float4 flow,float2 xz,float mixing){
    Layer l;l.turn=turn;l.scroll=scroll*time;l.mixing=saturate(mixing);l.flow=0;l.phase=0;
#if HAS_DIRECTIONS
    l.flow=turned((tDirections.Sample(sDirections,saturate((flow.xy*(xz-centre)+.5*size)/size)).wy*2-1)*flow.w,turn);l.phase=frac(flow.z*time);
#endif
    return l;
}
float3 wave(Texture2D a,Texture2D b,SamplerState sa,SamplerState sb,Layer l,float2 xz,float k,float larger=1){
    k*=larger;l.flow*=larger;
    float2 uv=turned(xz,l.turn)*k+l.scroll;
#if HAS_DIRECTIONS
    float other=frac(l.phase+.5),w=abs(l.phase-.5)*2;
    float3 n=lerp(frames(a,b,sa,sb,uv-l.flow*l.phase,l.mixing),frames(a,b,sa,sb,uv-l.flow*other,l.mixing),w);
#else
    float3 n=frames(a,b,sa,sb,uv,l.mixing);
#endif
    return normalize(float3(dot(float2(l.turn.x,-l.turn.y),n.xy),n.z,dot(l.turn.yx,n.xy)));
}
// Fades a layer to a flat, rougher surface as its texels get smaller than a pixel. It starts two mips early: the slope
// moves the reflection by many pixels, so waves shimmer well before their own texels alias. A faster fade calms the water
// further but irons distant waves flat. xyz: normal, w: roughness.
float4 settle(float3 n,float4 scale,float amplitude,float footprint,out float level){
    float tile=scale.z*scale.x*.00390625;
    level=.5*log2(footprint/(tile*tile));
    float faded=saturate((level+2)*.15);
    n=normalize(lerp(n,UP,faded));
    n.y/=max(scale.w,1e-5);
    return float4(normalize(amplitude*(n-UP)+UP),saturate(scale.w)*faded*amplitude);
}

// Tank wakes: a height and foam field in three cascades. Clip positions are affine, so neighbours are offsets of the centre's.
struct Field {float3 c0,c1;float2 u0,u1;};
Field fieldAt(float3 p){
    Field c;
    c.c0=p.x*cb4[76].xyw+p.y*cb4[77].xyw+p.z*cb4[78].xyw+cb4[79].xyw;c.u0=p.x*cb4[72].xy+p.y*cb4[73].xy+p.z*cb4[74].xy+cb4[75].xy;
    c.c1=p.x*cb4[84].xyw+p.y*cb4[85].xyw+p.z*cb4[86].xyw+cb4[87].xyw;c.u1=p.x*cb4[80].xy+p.y*cb4[81].xy+p.z*cb4[82].xy+cb4[83].xy;
    return c;
}
bool inside(float3 c){return all(abs(c.xy)<=abs(c.z));}
float2 wake(Field c,float3 p,float x,float z){
    float2 uv=c.u0+x*cb4[72].xy+z*cb4[74].xy;float weight=1;
    [branch] if(!inside(c.c0+x*cb4[76].xyw+z*cb4[78].xyw)){
        uv=c.u1+x*cb4[80].xy+z*cb4[82].xy;
        [branch] if(!inside(c.c1+x*cb4[84].xyw+z*cb4[86].xyw)){
            p+=float3(x,0,z);
            float3 a=p.x*cb4[92].xyw+p.y*cb4[93].xyw+p.z*cb4[94].xyw+cb4[95].xyw,e=eye.x*cb4[92].xyw+eye.y*cb4[93].xyw+eye.z*cb4[94].xyw+cb4[95].xyw;
            if(!inside(a))return 0;
            a.xy/=a.z;
            if(!(dot(e.xy/e.z,a.xy)>0)){float2 f=saturate((abs(a.xy)-.8)*5.263158);weight=1-max(f.x,f.y);}
            uv=p.x*cb4[88].xy+p.y*cb4[89].xy+p.z*cb4[90].xy+cb4[91].xy;
        }
    }
    return weight*tWake.SampleLevel(sWake,uv,0).xy;
}

#if WAKES
// Smooth value noise, 0 to 1.
float noise(float2 p){
    float2 c=floor(p),f=p-c;f*=f*(3-2*f);
    float4 a=frac((c.x+float4(0,1,0,1))*.1031),b=frac((c.y+float4(0,0,1,1))*.1031),d=(a+b)*(a+33.33)+a*(b+33.33),h=frac((a+b+2*d)*(a+d));
    return lerp(lerp(h.x,h.y,f.x),lerp(h.z,h.w,f.x),f.y);
}
// Froth of churned water, drawn out along the wake: closed where there is much of it, breaking up into ever thinner threads.
// x: cover, y: brightness. Each size leaves before it gets smaller than a pixel.
float2 froth(float2 xz,float2 along,float amount,float pixel){
    xz+=.10*sin(xz.yx*2.3+time*float2(.28,.23))+.025*sin(xz.yx*11+float2(1,3)+time*.35);
    float wide=(noise(xz*2.7)-.5)*1.5;
    float2 to=along*.08;
    float lace=abs(noise((xz-to)*8+wide)+noise((xz+to)*8+wide)-1)*1.7;
    float fine=abs(noise(xz*27+lace*2)-.5)*2,grain=noise(xz*70)-.5;
    float2 seen=saturate(1.6-pixel*float2(22,60));
    lace=lerp(.5,lace,seen.x)*.62+lerp(.45,fine,seen.x)*.38;
    float a=saturate(amount*1.15+wide*.45-.1);
    float cover=smoothstep(-.35,.45,a*.92-lace)*saturate(a*3);
    return float2(cover*lerp(.45,1,a),lerp(.16,.52,saturate(.3+.55*a+grain*.8*seen.y-.6*lace)));
}
// Bubbles in churned water, one in each cell at most. It comes up as a pale spot, floats as a small dome for a second or two and
// pops. Then the next one comes up somewhere else in the cell. xy: lean of the domes, z: their rims, w: pale spots below.
float4 bubblesIn(float2 xz,float cell,float dense,float pixel){
    float2 at=xz/cell,c=floor(at);
    float turn=dot(c,float2(.7549,.5698)),pace=frac(turn*7.3)*.5+.35;
    turn=turn*3.1+time*pace;
    float life=frac(turn);
    float3 own=frac(float3(c.xyx+floor(turn)*float3(3,7,5))*float3(.1031,.1030,.0973));
    own+=dot(own,own.yzx+33.33);own=frac((own.xxy+own.yzz)*own.zyx);
    float there=saturate((dense-own.z)*6);
    [branch] if(there<=0)return 0;
    float pop=saturate(life*12-11),floats=smoothstep(.22,.34,life);
    float size=cell*lerp(.10,.27,frac(own.z*17)*frac(own.x*13))*min(.4+life*2,1)*(1+.6*pop);
    there*=saturate(2.4-pixel/size)*(1-pop);
    float2 from=(at-c-.5-.21*(own.xy*2-1))*cell;
    float off=length(from)/size,soft=max(pixel/size,.12);
    float dome=saturate((1-off)/soft+.5)*floats*there,rim=saturate(1.1-abs(off-.84)/max(.2,soft*.6))*floats*there;
    // One side of the rim mirrors the sun, and the far side gathers what goes through.
    rim*=.15+.85*abs(dot(from/max(length(from),1e-5),float2(.6,.8)));rim*=rim;
    return float4(from/size*off*dome,rim,saturate(1.3-off)*(1-floats)*saturate(life*6)*there);
}
#endif

// Height, distance, zone and volumetric fog at p. rgb adds, a scales.
float4 fogAt(float3 p,float3 d){
    float4 box=saturate((p.xzxz-cb1[15])*cb1[14]);
    float zone=max(max(box.x,box.y),max(box.z,box.w))*saturate((cb1[16].z-p.y*.001)*cb1[16].w);
    zone=cb1[12].w!=0?zone:0;
    float d2=dot(d,d),inv=rsqrt(d2),len=d2*inv,h=(abs(d.y)>.001?d.y:.001)*cb1[11].y;
    float g=(1-exp2(-h))*cb3[64].x/h;
    float2 clear=min(exp2(-max(len-float2(cb1[11].z,cb1[16].x),0)*g),1);
    float2 amount=1-clear;amount=zone*(1-amount)+amount;
    float glow=exp2(max(cb1[13].w,.0001)*log2(saturate(dot(d*inv,-sun))));
    float4 fog=float4((cb1[12].xyz*amount.x+amount.y*glow*cb1[13].xyz)*cb1[16].y,1-amount.x*cb1[16].y);
    [branch] if(asuint(cb1[17].w)!=0){
        float n=float(asuint(cb1[17].z));
        float4 v=tFog.SampleLevel(sLinear,float3(saturate(mapOf(clipOf(p))),saturate(log2(n*(len/cb1[17].y)/cb1[18].x+1)*cb1[18].y/n)),0);
        fog=float4(fog.rgb*v.a+v.rgb,fog.a*v.a);
    }
    return cb1[10].x!=0?float4(fog.rgb*cb1[9].w+cb1[9].xyz,fog.a*cb1[9].w):fog;
}

#if HAS_COAST
// Shore foam: a tiling pattern carried by the flow and cut by the map's own foam mask.
float coastFoam(float3 low,out float bubbles){
    bubbles=1;
    float2 q=saturate((abs(low.x*cb0[17].xz+low.y*cb0[18].xz+low.z*cb0[19].xz+cb0[20].xz)-.5)*-20);
    float edge=smooth01(q.x)*smooth01(q.y),mask=0;
    float2 map=saturate(((low.xz-centre)*float2(1,-1)+.5*size)/size),uv=low.xz*cb0[27].y+cb0[26].xy*time;
#if HAS_AMPLITUDES
    mask=tAmplitudes.Sample(sAmplitudes,map).w;
#endif
#if HAS_DIRECTIONS
    float2 flow=(tDirections.Sample(sDirections,map).wy*2-1)*cb0[26].w;
    float phase=frac(cb0[26].z*time),other=frac(phase+.5),w=abs(phase-.5)*2;
    float2 ua=uv-flow*phase,ub=uv-flow*other,ax=ddx(ua),ay=ddy(ua),bx=ddx(ub),by=ddy(ub);
#else
    float2 dx=ddx(uv),dy=ddy(uv);
#endif
    // The pattern never exceeds 1, so without mask there is no foam and nothing to read.
    [branch] if(edge*mask*cb0[27].x<1e-4)return 0;
#if HAS_DIRECTIONS
    float foam=lerp(tCoast.SampleGrad(sCoast,ua,ax,ay).w,tCoast.SampleGrad(sCoast,ub,bx,by).w,w);
#else
    float foam=tCoast.SampleGrad(sCoast,uv,dx,dy).w;
#endif
    // A finer copy of the same pattern breaks the blurry patches into lace. It averages out with distance through its mips.
    const float fine=3.7;
#if HAS_DIRECTIONS
    float detail=lerp(tCoast.SampleGrad(sCoast,ua.yx*fine+.37,ax.yx*fine,ay.yx*fine).w,tCoast.SampleGrad(sCoast,ub.yx*fine+.37,bx.yx*fine,by.yx*fine).w,w);
#else
    float detail=tCoast.SampleGrad(sCoast,uv.yx*fine+.37,dx.yx*fine,dy.yx*fine).w;
#endif
    float mean=tCoast.SampleLevel(sCoast,uv,10).w,body=saturate((foam+mask-1)*cb0[27].x),ratio=detail/max(mean,.01);
    // Same average cover as the plain pattern: the lace multiplies thin foam and leaves solid foam alone.
    float lace=lerp(1+(ratio-1)*FOAM_BREAKUP,1,body*body);
    bubbles=lerp(1,clamp(ratio,.6,1.5),FOAM_SHADING);
    return saturate(body*max(lace,0))*edge;
}
#endif

#if HAS_FLAT
float4 main(float4 pixel:SV_Position,float3 pos:TEXCOORD0):SV_Target{
    float3 low=pos;
#else
float4 main(float4 pos:TEXCOORD0,float4 unused:TEXCOORD1,float4 pixel:SV_Position):SV_Target{
    float3 low=pos.xyz-float3(0,pos.w,0);
#endif
    float2 uv=pixel.xy*cb2[0].zw;
    float3 p=pos.xyz,toEye=eye-p;
    float dist2=dot(toEye,toEye),dist=sqrt(dist2);
    float3 V=toEye*rsqrt(dist2);
    float k=rcp(cb0[31].x)*rcp(cb0[31].z),screen=max(cb2[0].x,cb2[0].y),focal=max(cb3[8].x,cb3[9].y);

    // Waves.
    float2 amplitude=1;
#if HAS_AMPLITUDES
    amplitude.x=tAmplitudes.Sample(sAmplitudes,saturate((cb0[28].xy*(p.xz-centre)+.5*size)/size)).x;
#endif
    float facing=saturate(dot(normalize(cross(ddx(p.zxy),ddy(p.zxy)).yzx),V)),reach=2*dist/(focal*screen),footprint=reach*reach/facing,level;
    Layer one=layerOf(cb0[38].xy,cb0[36].xy,cb0[28],p.xz,cb0[41].x);
#if HAS_SECOND
    float3 n1=wave(tWaveA,tWaveB,sWaveA,sWaveB,one,p.xz,k);
    float4 first=settle(n1,cb0[31],amplitude.x,footprint,level);
    Layer two=layerOf(cb0[38].zw,cb0[36].zw,cb0[30],p.xz,cb0[41].y);
#if HAS_AMPLITUDES
    amplitude.y=tAmplitudes.Sample(sAmplitudes,saturate((cb0[30].xy*(p.xz-centre)+.5*size)/size)).y;
#endif
    float level2;
    float4 second=settle(wave(tSecondA,tSecondB,sSecondA,sSecondB,two,p.xz,rcp(cb0[29].x)*rcp(cb0[29].z)),cb0[29],amplitude.y,footprint,level2);
    float3 N=normalize(first.xyz*amplitude.x+second.xyz*amplitude.y+float3(0,1e-5,0));
    float rough=saturate(first.w+second.w);
    float strength=max(amplitude.x*saturate(cb0[31].w),amplitude.y*saturate(cb0[29].w));
#else
    float2 cell=k*p.xz,cx=ddx(cell),cy=ddy(cell);
    float spread=log2(max(dot(cx,cx),dot(cy,cy)));
    float3 fade=clamp(spread+float3(16,14,13.3561438),0,16)*float3(1,.5,.5)+float3(0,1,2);
    float3 n1=lerp(wave(tWaveA,tWaveB,sWaveA,sWaveB,one,p.xz,k),wave(tWaveA,tWaveB,sWaveA,sWaveB,one,p.xz,k,.5),fade.x/18);
    n1=lerp(n1,wave(tWaveA,tWaveB,sWaveA,sWaveB,one,p.xz,k,.4),fade.y/9);
    n1=lerp(n1,UP,fade.z/9);
    float4 first=settle(n1,cb0[31],amplitude.x,footprint,level);
    float3 N=first.xyz;
    float rough=saturate(first.w),strength=amplitude.x*saturate(cb0[31].w);
#endif
    // Small ripples from the same wave texture, gone before they get smaller than a pixel.
    float ripple=strength*saturate(.35-(level+log2(RIPPLE_SCALE))*.5);
    {
        float2 r=turned(p.xz,normalize(float2(.8,.6)))*k*RIPPLE_SCALE+one.scroll*RIPPLE_SPEED,rx=ddx(r),ry=ddy(r);
        [branch] if(ripple>.01){
            float2 a=tWaveA.SampleGrad(sWaveA,r,rx,ry).wy,b=tWaveB.SampleGrad(sWaveB,r,rx,ry).wy;
            a=lerp(a,b,one.mixing)*2-1;
            N=normalize(N+float3(a.x*.8-a.y*.6,0,a.x*.6+a.y*.8)*(ripple*RIPPLE_STRENGTH));
        }
    }

#if !HAS_SECOND
    // The stock shader adds a wake to a single wave layer before it normalises the sum.
    N=N*amplitude.x+float3(0,1e-5,0);
#endif

    // Tank wakes bend the surface and leave foam.
    Field base=fieldAt(low);
    float2 trail=wake(base,low,0,0);
#if WAKES
    float pixelSize=sqrt(footprint),churn=0,crest=0;float2 along=0;float4 air=0;
#endif
    [branch] if(abs(trail.x)>=1e-5){
        float r=max(length(eye-low)/focal/(screen*.125)*2,.1);
#if WAKES
        float2 n=float2(wake(base,low,-r,0).x-wake(base,low,r,0).x,wake(base,low,0,-r).x-wake(base,low,0,r).x);
        float steep=length(n)/r,high=abs(trail.x);
        float2 outward=n/max(length(n),1e-6);
        along=float2(-outward.y,outward.x)*saturate(steep*8);
        churn=smooth01(saturate(high*5-.1))*(.72+.28*saturate(steep*2.5));
        crest=smoothstep(.2,.6,steep)*saturate(high*5-.5);
        // Rings run outward over the flank of the wake, evenly spaced as it falls off.
        float seen=saturate(steep*9)*saturate(high*14-.15)*saturate(1.5-pixelSize*9);
        n=n*WAKE_SLOPE+outward*(r*WAKE_RINGS*seen*cos(log2(high+.01)*WAKE_RING_COUNT+time*3+dot(N.xz,float2(5,4))+.5*sin(dot(low.xz,float2(1.7,1.1)))));
        float3 m=normalize(float3(n,r));
        float slope=dot(m.xy,m.xy);
        N+=float3(m.x,m.z*(slope<.1?slope:1),m.y);
        // Bubbles in loose groups, small ones and a few larger ones, gone before they get smaller than a pixel.
        [branch] if(churn>.05&&pixelSize<BUBBLE_CELL*.3){
            float2 drift=low.xz+.10*sin(low.zx*2.3+time*float2(.28,.23));
            float dense=saturate(churn*1.4)*BUBBLE_SHARE*smooth01(saturate(noise(drift*2.1+7)*2.4-.45));
            air=bubblesIn(drift,BUBBLE_CELL,dense,pixelSize)+bubblesIn(drift.yx+.37,BUBBLE_CELL*1.7,dense*.5,pixelSize).yxzw;
            N.xz+=air.xy*(BUBBLE_TILT*length(N));
        }
#else
        float3 n=normalize(float3(wake(base,low,-r,0).x-wake(base,low,r,0).x,wake(base,low,0,-r).x-wake(base,low,0,r).x,r));
        float slope=dot(n.xy,n.xy);
        N+=float3(n.x,n.z*(slope<.1?slope:1),n.y);
#endif
    }
    N=normalize(N);

    // Bed under the pixel, shadow and light.
    float3 clip=clipOf(low);
    float2 lowMap=mapOf(clip),ray=uv/texScale-cb1[3].xy;
    float3 bed=worldAt(ray,uv),gap=p-bed;
    float depth=length(gap),shore=smooth01(saturate(depth*rcp(cb0[39].y)));
    float shadow=tUnder.SampleLevel(sLinear,min(lowMap,inner)*texScale,0).y;
    float3 light=cb1[21].y*cb1[34].xyz;
    float NL=dot(-sun,N),NV=dot(V,N);
    float3 ambient=max(float3(dot(cb1[46].wyz,N),dot(cb1[47].wyz,N),dot(cb1[48].wyz,N))+float3(cb1[46].x,cb1[47].x,cb1[48].x),1e-4);
    float3 diffuse=ambient*N.y+shadow*(saturate((NL+.3)*.7692308)*light);
    float fresnel=1-abs(NV);fresnel=fresnel*(fresnel*fresnel*fresnel*fresnel)*.98+.02;

    // Foam: shore pattern, tank trails, then spray particles.
    float above=smooth01(min(saturate(V.y)*5,1)),foam=0,bubbles=1;
#if HAS_COAST
    float reachIn=smooth01(saturate(depth*rcp(cb0[39].y+.3)));
    foam=saturate(coastFoam(low,bubbles)*reachIn+trail.y*above*reachIn);
#endif
    float2 sprayMap=float2(clip.x,clip.y*.5)/clip.z*float2(.5,-.5)+.5;
    [branch] if(sprayMap.y<=.999)foam+=above*tSpray.SampleLevel(sSpray,min(inner,sprayMap)*texScale,0).y;

    float dull=1;
#if WAKES
    // Churned water around a tank: froth on top, most in the shallows and along the tracks, where the wake is highest.
    float cloud=churn*above;
    [branch] if(cloud>.01){
        float2 f=froth(low.xz,along,crest*.35+churn*.15,pixelSize);
        f.x*=above*smooth01(saturate(depth*9));
        bubbles=lerp(bubbles,f.y,f.x/max(f.x+foam,1e-3));
        foam=max(foam,f.x*FROTH);
        shore=max(shore,f.x*.8);
        dull=1-f.x*.9;
        // Rims of bubbles catch the light; froth hides most of them.
        float rim=saturate(air.z)*BUBBLE_RIM*above*(1-foam*.8);
        bubbles=lerp(bubbles,.5,rim/max(rim+foam,1e-3));
        foam=max(foam,rim);
    }
#endif

    // Refracted bed position. Rejected when it would come from above the water.
    float2 shift=N.xz*texScale*.25;
    float2 bent=clamp(saturate(mapOf(clipOf(bed-float3(shift.x,0,shift.y)*depth)))*texScale,0,texLimit);
    float3 floor=worldAt(bent/texScale-cb1[3].xy,bent);
    if(p.y<floor.y){bent=uv;floor=bed;}
    float3 down=floor-p;
    float down2=dot(down,down),path=sqrt(down2),travel=depth+gap.y;
    // Clearer over the first part of the depth, the map's own absorption below it.
    travel*=lerp(SHALLOW_CLARITY,1,smooth01(saturate(travel*cb0[37].w*.7)));
    float clarity=min(exp2(-travel*cb0[37].w*1.442695),1);

    float3 refraction=0;
    // Below this the bed adds less than the target format can hold.
    [branch] if(clarity>1e-5){
        float3 seen;
#if HAS_SPLIT
        float2 along=bent-uv;float along2=dot(along,along);
        along=along2==0?0:along*rsqrt(along2);
        float4 split=clamp(depth*texScale.xxyy*float4(6,6,18,18)/length(bed-eye)*along.xyxy*cb2[0].zwzw+bent.xyxy,0,texLimit.xyxy);
        split=float4(p.y<heightAt(split.xy)?bent:split.xy,p.y<heightAt(split.zw)?bent:split.zw);
        float2 red=tScene.SampleLevel(sScene,bent,0).xw,green=tScene.SampleLevel(sScene,split.xy,0).yw,blue=tScene.SampleLevel(sScene,split.zw,0).zw;
        seen=float3(red.x,green.x,blue.x)/max(float3(red.y,green.y,blue.y),1e-5);
#else
        float4 one4=tScene.SampleLevel(sScene,bent,0);seen=one4.xyz/max(one4.w,1e-5);
#endif
        float4 fog=fogAt(floor,floor-eye);
        if(fog.a>=.01)seen=(seen-fog.rgb)/fog.a;
        seen*=smooth01(min(path,1))*(tUnder.SampleLevel(sLinear,bent,0).x*12.566371-1)+1;
        seen*=exp2(log2(tRamp.SampleLevel(sRamp,float2(saturate((path-down.y)/cb0[39].x),.5),0).xyz)*2.2);
        float4 bottom=tBottom.SampleLevel(sBottom,bent,0);
        refraction=lerp(seen,diffuse*bottom.xyz,bottom.w)*clarity;
    }
    float VS=dot(V,sun),phase=.2775/exp2(1.5*log2(1.7225001-1.7*VS))+(VS*VS+1);
    float extinct=(down.y*rsqrt(down2)-1)*cb0[37].w;
    float scatter=(exp2(path*extinct*1.442695)-1)/extinct*phase;
    refraction+=scatter*(saturate(-sun.y)*light*(shadow*.75+.25))*cb0[37].xyz*cb0[37].w;

#if WAKES
    // Air and mud stirred up below the froth.
    refraction=lerp(refraction,diffuse*CHURNED,cloud*.1*saturate(depth*1.5));
    refraction+=diffuse*(saturate(air.w)*.05*above);
#endif

    // Sun glint.
    float gloss=1-.7*rough;gloss=.75*sqrt(gloss*sqrt(gloss));
    gloss=lerp(gloss,.1,saturate(foam*8));
    float3 H=normalize(V-sun);
    float NH=saturate(dot(N,H)),LH=dot(-sun,H),lit=saturate(NL);
    float a2=1-gloss;a2*=a2;a2*=a2;
    float kv=a2*.5,a4=a2*a2;
    // Wave slopes inside one pixel widen the highlight, so glints do not sparkle on and off.
    float3 Nx=ddx(N),Ny=ddy(N);
    a4=saturate(a4+min(WIDEN*(dot(Nx,Nx)+dot(Ny,Ny)),.18));
    float t=(NH*a4-NH)*NH+1;
    float spec=a4/(t*t*3.1415925)*(.25/((abs(NV)*(1-kv)+kv)*(lit*(1-kv)+kv)))*(exp2(LH*(LH*-5.55473-6.98316))*.9800256+.0199744);
    float3 shine=shadow*clamp(light*(lit*spec),0,200000);

    // The reflection is read off the wave slope, nearer the centre when that lands on something in front of the water.
    float calm=2*lerp(rough,1,saturate(foam*50));
    float bend=sqrt(max(min(cb3[8].x,cb3[9].y),1))*10/(p.x*cb3[0].z+p.y*cb3[1].z+p.z*cb3[2].z+cb3[3].z);
    float2 slope=(N.x*cb3[0].xz+N.z*cb3[2].xz)*bend;
    float cap=rcp(max(length(slope)/SLOPE_LIMIT,1));
    slope*=cap;bend*=cap*screen;
    // Waves spread neighbouring pixels over the half-size reflection, so read the mip that covers most of that spread.
    // Three levels sharper than a full average (TAA does the rest), and only mips 0 to 3 are filled.
    float blur=clamp(.5*log2(bend*bend*max(dot(Nx,Nx),dot(Ny,Ny)))-4.4,calm,3);
    float2 at=clamp(uv+slope,0,texLimit);
    float3 hit=eye-worldAt(at-cb1[3].xy,saturate(at)*texScale);
    [branch] if(dot(hit,hit)<dist2){
        at=clamp(uv-.5*slope,0,texLimit);
        hit=eye-worldAt(at-cb1[3].xy,saturate(at)*texScale);
        if(dot(hit,hit)<dist2){at=uv;blur=calm;}
    }
    float3 reflection=tReflection.SampleLevel(sReflection,at,blur).xyz;
    float open=1-foam;open*=open;open*=open;
    float3 color=lerp(refraction,reflection,fresnel*open)+shine;
    color=lerp(refraction,lerp(color,diffuse*bubbles+shine*dull,foam),shore);
    float4 haze=fogAt(p,-toEye);
    color=clamp(color*haze.a+haze.rgb,0,100);
#if HAS_OUTLAND
    float4 tint=tTint.Sample(sTint,(p.xz+abs(cb0[40].xy))/(cb0[40].zw-cb0[40].xy));
    color=lerp(color,tint.rgb,tint.a);
#endif
    return float4(color,0);
}
