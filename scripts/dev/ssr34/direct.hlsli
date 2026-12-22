// Depth, normals and signed receiver are already produced by the renderer.
// The previous HDR plane becomes readable only after the history transition.
#ifdef SSR34_TILES
StructuredBuffer<uint> priorMask : register(t5);
RWStructuredBuffer<uint> demand : register(u7);
uint maskIndex(uint j) {
    uint x=j%W,y=j/W;
    return 7200+((y/16)*80+x/16)*16+(y%16)/2;
}
uint maskBit(uint j) {return 1u<<(((j/W)&1)*16+(j%16));}
#else
StructuredBuffer<float4> priorReceiver : register(t5);
#endif
StructuredBuffer<float> priorDepth : register(t8);
StructuredBuffer<uint> priorNormal : register(t9);
StructuredBuffer<float> currentDepth : register(t10);
StructuredBuffer<uint> currentNormal : register(t11);
StructuredBuffer<uint> historyColor : register(t12);
cbuffer PriorPlane : register(b1) { float4 oldPlane; };
RWStructuredBuffer<uint> seedList : register(u0);

Observation directObservation(uint i,bool current) {
    Camera c=src;
    if(current)c=cur;
    float z=current?currentDepth[i]:priorDepth[i];
    uint j=(i/SW/2)*W+(i%SW)/2;
#ifdef SSR34_TILES
    uint address=maskIndex(j);
#ifdef SSR34_PLANES
    bool water=current ? receiver[j].w<0 : (priorMask[address]&maskBit(j))!=0;
#else
    bool water=((current?demand[address]:priorMask[address])&maskBit(j))!=0;
#endif
#else
    bool water=(current?receiver[j].w:priorReceiver[j].w)<0;
#endif
    bool controlled=ageLimit>2;
    float4 plane=current?waterPlane:oldPlane;
    if(controlled && water && plane.y!=0) {
        float t=(plane.x-c.eyeFar.y)/rayUv(c,nativeUv(i)).y;
        if(t>0 && z<t-max(.1,t*.003))water=false;
    }
    Observation o;
    o.depth=controlled?z:z*c.eyeFar.w;
    o.valid=z>0 && (controlled || z<.9999) && !water;
    o.normal=current?currentNormal[i]:priorNormal[i];
    o.hdr=current?0:historyColor[i];
    return o;
}

// Exactly one append per source, even if a later smaller seed takes priority.
// Capacity SN is sufficient since the sentinel changes only once per index.
void recordSeed(uint idx,uint i) {
#ifdef SSR34_TILES
    InterlockedMin(seeds[idx],i);
#else
    uint old;
    InterlockedMin(seeds[idx],i,old);
    if(old==0xffffffff){
        uint slot;
        args.InterlockedAdd(12,1,slot);
        seedList[slot]=idx;
    }
#endif
}
