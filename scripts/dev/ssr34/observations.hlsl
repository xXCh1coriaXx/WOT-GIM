#include "../ssr33/native-patch.hlsl"
StructuredBuffer<float> rawDepth : register(t10);
StructuredBuffer<uint> rawNormal : register(t11);
StructuredBuffer<uint> lateColor : register(t12);
#ifdef SSR34_SPLIT
RWStructuredBuffer<uint2> geometry : register(u0);
#else
RWStructuredBuffer<Observation> outputObs : register(u0);
#endif
[numthreads(256,1,1)]
void prepare(uint i:SV_DispatchThreadID) {
    float z=rawDepth[i];
    bool controlled=ageLimit>2;
    Observation o;
    o.depth=controlled?z:z*cur.eyeFar.w;
    o.normal=rawNormal[i];
    o.hdr=0;
    bool water=receiver[(i/SW/2)*W+(i%SW)/2].w<0;
    if(controlled && water && waterPlane.y!=0) {
        float t=(waterPlane.x-cur.eyeFar.y)/rayUv(cur,nativeUv(i)).y;
        if(t>0 && z<t-max(.1,t*.003))water=false;
    }
    o.valid=z>0 && (controlled || z<.9999) && !water;
#ifdef SSR34_SPLIT
    // Native linear depths are nonnegative. Preserve every magnitude bit.
    geometry[i]=uint2(asuint(o.depth)|(o.valid<<31),o.normal);
#else
    outputObs[i]=o;
#endif
}
#ifndef SSR34_SPLIT
[numthreads(256,1,1)]
void retain(uint i:SV_DispatchThreadID) {
    outputObs[i].hdr=lateColor[i];
}
#endif
