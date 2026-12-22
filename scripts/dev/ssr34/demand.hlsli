// One flag per 16x16 destination tile. Retain every possible source of a
// partial or missing reflection, including sources outside receiver tiles.
#ifdef SSR34_TILES
groupshared uint masks[16];
#else
RWStructuredBuffer<uint> demand : register(u7);
#endif
groupshared uint anyWater;
[numthreads(16,16,1)]
void classify(uint2 xy:SV_DispatchThreadID,uint2 tile:SV_GroupID,uint lane:SV_GroupIndex) {
#ifdef SSR34_TILES
    if(lane<16)masks[lane]=0;
#endif
    if(!lane)anyWater=0;
    GroupMemoryBarrierWithGroupSync();
    uint i=xy.y*W+xy.x;
#ifdef SSR34_TILES
    if(receiver[i].w<0){
        InterlockedOr(masks[lane/32],1u<<(lane%32));
        if(resolved[i].w<1){
#ifndef SSR34_PLANES
            InterlockedOr(masks[8+lane/32],1u<<(lane%32));
#endif
            InterlockedOr(anyWater,1);
        }
    }
#else
    if(receiver[i].w<0 && resolved[i].w<1)InterlockedOr(anyWater,1);
#endif
    GroupMemoryBarrierWithGroupSync();
#ifdef SSR34_TILES
    if(lane<16)demand[7200+(tile.y*80+tile.x)*16+lane]=masks[lane];
#endif
    if(!lane)demand[tile.y*(W/16)+tile.x]=anyWater;
}
bool needed(uint idx,bool current) {
#if !defined(SSR34_DIRECT) || defined(SSR34_TILES)
    if(!hasSource && seeds[idx]==0xffffffff)return false;
#endif
    float3 p=position(idx,current);
    p.y=2*waterPlane.x-p.y;
    float2 uv;float z;
    if(!project(cur,p,uv,z))return false;
#ifdef SSR34_DIRECT
    uint2 tile=min(uint2(uv*float2(W,H))/16,uint2(79,44));
    return demand[3600+tile.y*80+tile.x]!=0;
#else
    // Seed bounds are floor(center-12)..ceil(center+12). Include one
    // extra pixel per side for rounding, then scan the overlapping tiles.
    int2 c=int2(uv*float2(W,H));
    int2 a=max(c-13,0)/16,b=min(c+14,int2(W-1,H-1))/16;
    [loop] for(int y=a.y;y<=b.y;y++)
        [loop] for(int x=a.x;x<=b.x;x++)
            if(demand[y*(W/16)+x])return true;
    return false;
#endif
}
