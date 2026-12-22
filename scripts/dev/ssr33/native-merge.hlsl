#define W 1280
#define H 720
#define N (W*H)
struct Camera {
    float4 corner[4];
    float4 eyeFar;
    float4 jitterScale;
    row_major float4x4 view;
};
cbuffer Params : register(b0) {
    Camera cur; Camera src;
    uint frame, mode, ageLimit, hasSource; float4 waterPlane;
};
StructuredBuffer<float4> nativeCandidate : register(t0);
StructuredBuffer<float4> historyCandidate : register(t1);
StructuredBuffer<float4> resolved : register(t2);
StructuredBuffer<float4> receiver : register(t3);
StructuredBuffer<float4> environment : register(t4);
RWByteAddressBuffer args : register(u4);
RWStructuredBuffer<float4> reflected : register(u5);
RWStructuredBuffer<float4> composite : register(u6);
float3 ray(Camera c,uint2 p) {
    float2 uv=(float2(p)+.5)/float2(W,H)-c.jitterScale.xy;
    return lerp(lerp(c.corner[0].xyz,c.corner[1].xyz,uv.y),
                lerp(c.corner[2].xyz,c.corner[3].xyz,uv.y),uv.x);
}

[numthreads(256,1,1)] void validate(uint i:SV_DispatchThreadID) {}
[numthreads(256,1,1)] void choose(uint i:SV_DispatchThreadID) {}
[numthreads(256,1,1)] void update(uint i:SV_DispatchThreadID) {}
[numthreads(256,1,1)] void projectHistory(uint i:SV_DispatchThreadID) {}
[numthreads(256,1,1)] void resolveHistory(uint i:SV_DispatchThreadID) {}
[numthreads(256,1,1)] void compact(uint i:SV_DispatchThreadID) {}
[numthreads(1,1,1)] void dispatchArgs(uint3 id:SV_DispatchThreadID) {
    args.Store(0,0);args.Store(4,1);args.Store(8,1);
}
[numthreads(64,1,1)] void trace(uint i:SV_DispatchThreadID) {}
[numthreads(256,1,1)]
void compose(uint i:SV_DispatchThreadID) {
    if(i>=N)return;
    float4 s=resolved[i],r=receiver[i],h=historyCandidate[i],v=nativeCandidate[i];
    float alpha=saturate(s.w);
    if(v.w>0 && (h.w<=0 || v.w<=h.w+max(.1,h.w*.003)))h=v;
    if(mode==3 || alpha>=1)h=0;
    reflected[i]=h;
    float3 e=environment[i].xyz;
    float3 rgb=s.xyz*alpha+e*(1-alpha);
    if(h.w>0) {
        float3 incident=normalize(ray(cur,uint2(i%W,i/W)));
        float weight=1-alpha;
        if(r.w<0)weight=max(0,1-saturate((saturate(-incident.y)-.7)*10)-alpha);
        else {
            float3 n=normalize(r.xyz);
            float3 d=normalize(lerp(n,reflect(incident,n),saturate(environment[i].w*1.35)));
            weight=max(0,1-saturate((saturate(dot(d,n))-.7)*10)-alpha);
        }
        rgb+=weight*(h.xyz-e);
    }
    composite[i]=float4(rgb,s.w);
}
