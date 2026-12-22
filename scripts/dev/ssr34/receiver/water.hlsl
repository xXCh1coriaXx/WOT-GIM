// Stock water surface shader 051129e047d46922 written out again with the same maths and less repeated work.
// Buffer and texture slots are the stock ones, so it can replace the bytecode alone.
cbuffer C0 : register(b0) { float4 cb0[42]; };
cbuffer C1 : register(b1) { float4 cb1[49]; };
cbuffer C2 : register(b2) { float4 cb2[1]; };
cbuffer C3 : register(b3) { float4 cb3[66]; };
cbuffer C4 : register(b4) { float4 cb4[96]; };
SamplerState sDepth:register(s0),sFog:register(s1),sRain:register(s2),sMask:register(s3),sScene:register(s4),sReflection:register(s5),
    sNormal0:register(s6),sNormal1:register(s7),sRamp:register(s8),sFoam:register(s9),sBottom:register(s10);
Texture2D tMask:register(t0),tNormal0:register(t1),tNormal1:register(t2),tRain:register(t3),tScene:register(t4),tBottom:register(t5),
    tRamp:register(t6),tFoam:register(t7),tReflection:register(t8),tDepth:register(t9),tShadow:register(t11);
Texture3D tFog:register(t10);

static const float3 eye=cb3[65].xyz,sun=cb1[37].xyz;
static const float2 texScale=cb1[8].xy,texLimit=cb1[8].xy<1?(1-2*cb1[8].zw)*cb1[8].xy:1;

float3 clipOf(float3 p){return p.x*cb3[24].xyw+p.y*cb3[25].xyw+p.z*cb3[26].xyw+cb3[27].xyw;}
float2 mapOf(float3 c){return c.xy/c.z*float2(.5,-.5)+.5;}
float4 depthBase(float2 ray){return ray.x*cb3[60]+ray.y*cb3[61]+cb3[63];}
float3 worldAt(float2 ray,float2 uv){float4 p=depthBase(ray)+rcp(abs(tDepth.SampleLevel(sDepth,uv,0).x))*cb3[62];return p.xyz/p.w;}
float smooth01(float x){return x*x*(3-2*x);}

float3 wave(float2 uv,float mixing){
    float3 a;a.xy=tNormal0.Sample(sNormal0,uv).wy*2-1;a.z=sqrt(1-dot(a.xy,a.xy));
    // The second map is not read while the animation rests on the first one.
    [branch] if(mixing>0){float3 b;b.xy=tNormal1.Sample(sNormal1,uv).wy*2-1;b.z=sqrt(1-dot(b.xy,b.xy));a=lerp(a,b,mixing);}
    // Rotated about the vertical axis. One normalisation serves both the blend and the rotation.
    return normalize(float3(dot(float2(cb0[38].x,-cb0[38].y),a.xy),a.z,dot(cb0[38].yx,a.xy)));
}

// Rain cover, three cascades. Clip positions are affine, so neighbours are offsets of the centre's.
struct Cover {float3 c0,c1;float2 u0,u1;};
Cover coverBase(float3 p){
    Cover c;
    c.c0=p.x*cb4[76].xyw+p.y*cb4[77].xyw+p.z*cb4[78].xyw+cb4[79].xyw;c.u0=p.x*cb4[72].xy+p.y*cb4[73].xy+p.z*cb4[74].xy+cb4[75].xy;
    c.c1=p.x*cb4[84].xyw+p.y*cb4[85].xyw+p.z*cb4[86].xyw+cb4[87].xyw;c.u1=p.x*cb4[80].xy+p.y*cb4[81].xy+p.z*cb4[82].xy+cb4[83].xy;
    return c;
}
bool inside(float3 c){return all(abs(c.xy)<=abs(c.z));}
float cover(Cover c,float3 p,float x,float z){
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
    return weight*tRain.SampleLevel(sRain,uv,0).x;
}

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
        float4 v=tFog.SampleLevel(sFog,float3(saturate(mapOf(clipOf(p))),saturate(log2(n*(len/cb1[17].y)/cb1[18].x+1)*cb1[18].y/n)),0);
        fog=float4(fog.rgb*v.a+v.rgb,fog.a*v.a);
    }
    return cb1[10].x!=0?float4(fog.rgb*cb1[9].w+cb1[9].xyz,fog.a*cb1[9].w):fog;
}

float4 main(float4 pos:TEXCOORD0,float4 unused:TEXCOORD1,float4 pixel:SV_Position):SV_Target{
    float2 uv=pixel.xy*cb2[0].zw;
    float3 p=pos.xyz,toEye=eye-p;
    float dist2=dot(toEye,toEye),dist=sqrt(dist2);
    float3 V=toEye*rsqrt(dist2);
    float k=rcp(cb0[31].x)*rcp(cb0[31].z),screen=max(cb2[0].x,cb2[0].y),focal=max(cb3[8].x,cb3[9].y);

    // Three wave scales, faded with distance.
    float2 cell=k*p.xz,dx=ddx(cell),dy=ddy(cell);
    float spread=log2(max(dot(dx,dx),dot(dy,dy)));
    float3 fade=clamp(spread+float3(16,14,13.3561438),0,16)*float3(1,.5,.5)+float3(0,1,2);
    float2 q=float2(dot(p.xz,cb0[38].xy),dot(p.xz,float2(-cb0[38].y,cb0[38].x))),scroll=cb0[36].xy*cb1[2].x;
    float mixing=saturate(cb0[41].x);
    float3 N=lerp(wave(q*k+scroll,mixing),wave(q*(k*.5)+scroll,mixing),fade.x/18);
    N=lerp(N,wave(q*(k*.4)+scroll,mixing),fade.y/9);
    N=lerp(N,float3(0,1,0),fade.z/9);
    float2 size=cb0[25].zw-cb0[25].xy;
    float mask=tMask.Sample(sMask,saturate((cb0[28].xy*(p.xz-.5*(cb0[25].xy+cb0[25].zw))+.5*size)/size)).x;

    float facing=saturate(dot(normalize(cross(ddx(p),ddy(p))),V)),tile=cb0[31].z*cb0[31].x*.00390625,reach=2*dist/(focal*screen);
    float lod=.5*log2(max(reach*reach/(facing*tile*tile),1)),flat=min(lod*.25,1);
    float rough=saturate(cb0[31].w)*min(lod*.2,1);
    N=normalize(lerp(N,float3(0,1,0),flat*flat));
    N.y/=max(cb0[31].w,1e-5);
    N=normalize(mask*(N-float3(0,1,0))+float3(0,1,0))*mask;

    float3 low=p-float3(0,pos.w,0);
    Cover base=coverBase(low);
    [branch] if(abs(cover(base,low,0,0))>=1e-5){
        float r=max(length(eye-low)/focal/(screen*.125)*2,.1);
        float3 n=normalize(float3(cover(base,low,-r,0)-cover(base,low,r,0),cover(base,low,0,-r)-cover(base,low,0,r),r));
        float slope=dot(n.xy,n.xy);
        N+=float3(n.x,n.z*(slope<.1?slope:1),n.y);
    }
    N=normalize(N+float3(0,1e-5,0));
    rough=saturate(rough*mask);

    float3 clip=clipOf(low);
    float2 lowMap=mapOf(clip),inner=1-cb1[8].zw;
    float2 ray=uv/texScale-cb1[3].xy;
    float3 bed=worldAt(ray,uv),gap=p-bed;
    float depth=length(gap),shore=smooth01(saturate(depth*rcp(cb0[39].y)));
    float shadow=tShadow.SampleLevel(sFog,min(lowMap,inner)*texScale,0).y;
    float3 light=cb1[21].y*cb1[34].xyz;
    float NL=dot(-sun,N),NV=dot(V,N);
    float3 ambient=max(float3(dot(cb1[46].wyz,N),dot(cb1[47].wyz,N),dot(cb1[48].wyz,N))+float3(cb1[46].x,cb1[47].x,cb1[48].x),1e-4);
    float3 diffuse=ambient*N.y+shadow*(saturate((NL+.3)*.7692308)*light);
    float fresnel=1-abs(NV);fresnel=fresnel*(fresnel*fresnel*fresnel*fresnel)*.98+.02;
    float clarity=min(exp2(-(depth+gap.y)*cb0[37].w*1.442695),1);

    // Refracted bed position. Rejected when it would come from above the water.
    float2 shift=N.xz*texScale*.25;
    float2 bent=clamp(saturate(mapOf(clipOf(bed-float3(shift.x,0,shift.y)*depth)))*texScale,0,texLimit);
    float3 floor=worldAt(bent/texScale-cb1[3].xy,bent);
    if(p.y<floor.y){bent=uv;floor=bed;}
    float3 down=floor-p;
    float down2=dot(down,down),path=sqrt(down2);

    float3 refraction=0;
    // Below this the bed adds less than the target format can hold.
    [branch] if(clarity>1e-5){
        float2 along=bent-uv;float along2=dot(along,along);
        along=along2==0?0:along*rsqrt(along2);
        float4 split=clamp(depth*texScale.xxyy*float4(6,6,18,18)/length(bed-eye)*along.xyxy*cb2[0].zwzw+bent.xyxy,0,texLimit.xyxy);
        float4 rays=split/texScale.xyxy-cb1[3].xyxy;
        float2 a=rays.x*cb3[60].yw+rays.y*cb3[61].yw+rcp(abs(tDepth.SampleLevel(sDepth,split.xy,0).x))*cb3[62].yw+cb3[63].yw;
        float2 b=rays.z*cb3[60].yw+rays.w*cb3[61].yw+rcp(abs(tDepth.SampleLevel(sDepth,split.zw,0).x))*cb3[62].yw+cb3[63].yw;
        split=float4(p.y<a.x/a.y?bent:split.xy,p.y<b.x/b.y?bent:split.zw);
        float2 red=tScene.SampleLevel(sScene,bent,0).xw,green=tScene.SampleLevel(sScene,split.xy,0).yw,blue=tScene.SampleLevel(sScene,split.zw,0).zw;
        refraction=float3(red.x,green.x,blue.x)/max(float3(red.y,green.y,blue.y),1e-5);
        float4 fog=fogAt(floor,floor-eye);
        if(fog.a>=.01)refraction=(refraction-fog.rgb)/fog.a;
        refraction*=smooth01(min(path,1))*(tShadow.SampleLevel(sFog,bent,0).x*12.566371-1)+1;
        refraction*=exp2(log2(tRamp.SampleLevel(sRamp,float2(saturate((path-down.y)/cb0[39].x),.5),0).xyz)*2.2);
        float4 bottom=tBottom.SampleLevel(sBottom,bent,0);
        refraction=lerp(refraction,diffuse*bottom.xyz,bottom.w)*clarity;
    }
    float VS=dot(V,sun),phase=.2775/exp2(1.5*log2(1.7225001-1.7*VS))+(VS*VS+1);
    float extinct=(down.y*rsqrt(down2)-1)*cb0[37].w;
    float scatter=(exp2(path*extinct*1.442695)-1)/extinct*phase;
    refraction+=scatter*(saturate(-sun.y)*light*(shadow*.75+.25))*cb0[37].xyz*cb0[37].w;

    float2 foamMap=float2(clip.x,clip.y*.5)/clip.z*float2(.5,-.5)+.5;
    float foam=0,above=smooth01(min(saturate(V.y)*5,1));
    [branch] if(foamMap.y<=.999)foam=tFoam.SampleLevel(sFoam,min(inner,foamMap)*texScale,0).y;
    float cap=foam*above;

    float gloss=1-.7*rough;gloss=.75*sqrt(gloss*sqrt(gloss));
    if(cap>.01)gloss=.1;
    float3 H=normalize(V-sun);
    float NH=saturate(dot(N,H)),LH=dot(-sun,H),lit=saturate(NL);
    float a2=1-gloss;a2*=a2;a2*=a2;
    float a4=a2*a2,t=(NH*a4-NH)*NH+1,kv=a2*.5;
    float spec=a4/(t*t*3.1415925)*(.25/((abs(NV)*(1-kv)+kv)*(lit*(1-kv)+kv)))*(exp2(LH*(LH*-5.55473-6.98316))*.9800256+.0199744);
    float3 shine=shadow*clamp(light*(lit*spec),0,200000);

    // The reflection is read off the wave slope, nearer the centre when that lands on something in front of the water.
    float level=2*lerp(rough,1,saturate(cap*50));
    float2 slope=(N.x*cb3[0].xz+N.z*cb3[2].xz)*sqrt(max(min(cb3[8].x,cb3[9].y),1))*10/(p.x*cb3[0].z+p.y*cb3[1].z+p.z*cb3[2].z+cb3[3].z);
    float2 at=clamp(uv+slope,0,texLimit);
    float3 hit=eye-worldAt(at-cb1[3].xy,saturate(at)*texScale);
    [branch] if(dot(hit,hit)<dist2){
        at=clamp(uv-.5*slope,0,texLimit);
        hit=eye-worldAt(at-cb1[3].xy,saturate(at)*texScale);
        if(dot(hit,hit)<dist2)at=uv;
    }
    float3 reflection=tReflection.SampleLevel(sReflection,at,level).xyz;
    float open=1-above*foam;open*=open;open*=open;
    float3 color=lerp(refraction,reflection,fresnel*open)+shine;
    color=lerp(refraction,lerp(color,diffuse+shine,cap),shore);
    float4 haze=fogAt(p,-toEye);
    return float4(clamp(color*haze.a+haze.rgb,0,100),0);
}
