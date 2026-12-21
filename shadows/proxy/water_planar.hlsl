cbuffer View : register(b0) {
    float4 sun;
    float4 sunColor;
    float4 ambient;
    float plane, mirror, nearZ, unusedFar;
    float4 shadowAxes[3];
};
cbuffer EngineFrame : register(b2) { float2 jitter : packoffset(c3); };
cbuffer EngineView : register(b3) {
    row_major float4x4 view : packoffset(c0);
    row_major float4x4 projection : packoffset(c28);
    float4 corners[4] : packoffset(c36);
    float3 camera : packoffset(c65);
    float farPlane : packoffset(c70);
};
cbuffer Material : register(b1) { uint sliceIndex, alphaTest; uint instanceOffset, unused; };
Texture2DArray albedo : register(t0);
Texture2D<float> shadowMap : register(t1);
SamplerState linearWrap : register(s0);
SamplerComparisonState shadowCompare : register(s1);
struct Vertex {float3 p:POSITION;float2 uv:TEXCOORD0;float4 a:INSTANCE0;float4 b:INSTANCE1;float4 c:INSTANCE2;float4 d:INSTANCE3;};
struct Varying {
    float4 p:SV_Position;
    float3 world:TEXCOORD0;
    float2 uv:TEXCOORD1;
    float vz:TEXCOORD2;
    float clipY:SV_ClipDistance0;
};
#ifdef INDIRECT_PLANAR
struct Transform { float4 a,b,c,d; };
StructuredBuffer<Transform> transforms : register(t2);
StructuredBuffer<uint> visibleInstances : register(t3);
struct CompactVertex {float3 p:POSITION;float2 uv:TEXCOORD0;uint instance:SV_InstanceID;};
Varying vs_main(CompactVertex compact) {
    Transform transform=transforms[visibleInstances[instanceOffset+compact.instance]];
    Vertex i;
    i.p=compact.p; i.uv=compact.uv;
    i.a=transform.a; i.b=transform.b; i.c=transform.c; i.d=transform.d;
#else
Varying vs_main(Vertex i) {
#endif
    Varying o;
    float3 world=i.p.x*i.a.xyz+i.p.y*i.b.xyz+i.p.z*i.c.xyz+i.d.xyz;
    o.world=world; o.uv=i.uv;
    o.clipY=(mirror>0.5&&mirror<1.5)?world.y-plane:1;
    if(mirror>1.5) {
        float4 w=float4(world,1);
        o.p=float4(dot(w,shadowAxes[0]),dot(w,shadowAxes[1]),dot(w,shadowAxes[2]),1);
        o.vz=0;
        return o;
    }
    if(mirror>0.5)world.y=2*plane-world.y;
    float3 v=mul(float4(world,1),view).xyz;
    o.vz=v.z;
    o.p=float4(v.x*projection[0].x+2*jitter.x*v.z,v.y*projection[1].y-2*jitter.y*v.z,
             (v.z-nearZ)*farPlane/(farPlane-nearZ),v.z);
    return o;
}
float4 shade(Varying i, uint alphaTest) {
    float4 material=albedo.Sample(linearWrap,float3(i.uv,sliceIndex));
    if(alphaTest && material.a<0.42) discard;
    float3 normal=normalize(cross(ddx(i.world),ddy(i.world)));
    float3 c=camera.xyz;if(mirror>0.5)c.y=2*plane-c.y;
    normal*=dot(normal,c-i.world)<0?-1:1;
    float n=dot(normal,normalize(-sun.xyz));
    n=alphaTest?abs(n):saturate(n);
    float4 w=float4(i.world,1);
    float3 suv=float3(dot(w,shadowAxes[0])*.5+.5,-dot(w,shadowAxes[1])*.5+.5,dot(w,shadowAxes[2]));
    // Approximate slope-aware bias and a compact PCF footprint at 8192 squared.
    float bias=(.12+.32*(1-n)) / 2500;
#ifdef GATHER_SHADOW
    float2 coord=suv.xy*8192-.5;
    float2 cell=floor(coord);
    float2 f=frac(coord);
#ifdef QUANTIZED_SHADOW
    f=round(f*256)/256;
#endif
    float3 g=float3(1-f.x,1,f.x);
    float2 uv=cell/8192;
    float compare=suv.z-bias;
    float4 a=shadowMap.GatherCmpRed(shadowCompare,uv,compare).wzxy;
    float4 b=shadowMap.GatherCmpRed(shadowCompare,uv+float2(2,0)/8192,compare).wzxy;
    float4 tapsC=shadowMap.GatherCmpRed(shadowCompare,uv+float2(0,2)/8192,compare).wzxy;
    float4 d=shadowMap.GatherCmpRed(shadowCompare,uv+float2(2,2)/8192,compare).wzxy;
    float4 scan0=float4(a.x,a.y,b.x,b.y);
    float4 scan1=float4(a.z,a.w,b.z,b.w);
    float4 scan2=float4(tapsC.x,tapsC.y,d.x,d.y);
    float4 scan3=float4(tapsC.z,tapsC.w,d.z,d.w);
    float4 xWeights=float4(g.x,g.y,g.y,g.z);
    float4 sum=scan0*(1-f.y)+scan1+scan2+scan3*f.y;
    float visibility=dot(sum,xWeights)/9;
#else
    float visibility=0;
    [unroll] for(int sy=-1;sy<=1;sy++) [unroll] for(int sx=-1;sx<=1;sx++)
        visibility+=shadowMap.SampleCmpLevelZero(shadowCompare,suv.xy+float2(sx,sy)/8192,suv.z-bias)/9;
#endif
    float3 light=ambient.rgb*.30+sunColor.rgb*(.10+.90*n)*visibility;
    return float4(material.rgb*light, max(i.vz,.001));
}
float4 ps_main(Varying i):SV_Target { return shade(i, alphaTest); }
[earlydepthstencil]
float4 opaque_ps(Varying i):SV_Target { return shade(i, 0); }
void shadow_ps(Varying i) {
    if(alphaTest && albedo.Sample(linearWrap,float3(i.uv,sliceIndex)).a<.42) discard;
}
