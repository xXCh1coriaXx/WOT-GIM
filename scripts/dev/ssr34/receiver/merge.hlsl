#include "receiver.hlsli"
// Issued right after the crossings, so it runs beside the draws of the cube maps.
RWTexture2D<float4> hitOut : register(u0);
[numthreads(8,8,1)]
void receivers(uint3 id:SV_DispatchThreadID) { hitOut[id.xy]=seek(id.xy); }
Texture2D<float4> hitMap : register(t10);
float4 main(float4 p:SV_Position) : SV_Target { return blended(int2(p.xy),hitMap[int2(p.xy)]); }
// Reciprocal depth of the nearest and farthest occluder per 16x16 half-resolution tile. Water and sky are infinitely far.
RWTexture2D<float2> tileOut : register(u0);
groupshared float2 bounds[64];
float2 widen(float2 a,float2 b) { return float2(max(a.x,b.x),min(a.y,b.y)); }
[numthreads(8,8,1)]
void tile(uint3 group:SV_GroupID,uint3 id:SV_GroupThreadID,uint lane:SV_GroupIndex) {
    int2 b=group.xy*16+id.xy*2;
    float2 z=float2(0,1e9);
    [unroll] for(int y=0;y<2;y++)[unroll] for(int x=0;x<2;x++)z=widen(z,1/occluder(b+int2(x,y)));
    bounds[lane]=z;
    GroupMemoryBarrierWithGroupSync();
    if(lane<8){[unroll] for(int i=1;i<8;i++)bounds[lane]=widen(bounds[lane],bounds[lane+8*i]);}
    GroupMemoryBarrierWithGroupSync();
    if(!lane){[unroll] for(int i=1;i<8;i++)bounds[0]=widen(bounds[0],bounds[i]);tileOut[group.xy]=bounds[0];}
}
// The same bounds per 4x4 tiles. Its input view holds mip 0 only.
[numthreads(4,4,1)]
void coarse(uint3 id:SV_DispatchThreadID) {
    float2 z=float2(0,1e9);
    [unroll] for(int y=0;y<4;y++)[unroll] for(int x=0;x<4;x++) {
        int2 p=id.xy*4+int2(x,y);
        if(all(p<int2(80,45)))z=widen(z,tiles[p]);
    }
    tileOut[id.xy]=z;
}
RWTexture2D<unorm float4> crossingOut : register(u0);
[numthreads(8,8,1)]
void packet(uint3 id:SV_DispatchThreadID) {
    int2 b=id.xy*2;float4 found=0;
    // The first open water pixel of the block represents it.
    float4 z=float4(halfDepth[b],halfDepth[b+int2(1,1)],halfDepth[b+int2(1,0)],halfDepth[b+int2(0,1)]);
    [branch] if(any(z<0)) {
        float4 a=float4(ssrMap[b].w,ssrMap[b+int2(1,1)].w,ssrMap[b+int2(1,0)].w,ssrMap[b+int2(0,1)].w);
        bool4 open=z<0&&a<1;
        int i=open.x?0:open.y?1:open.z?2:3;
        int2 p=b+(i==0?int2(0,0):i==1?int2(1,1):i==2?int2(1,0):int2(0,1));
        Ray r;
        [branch] if(any(open)&&fade(p)>a[i]&&begin(p,-z[i]*eyeFar.w,r)) {
            found=screened(r,march(r));
        }
    }
    crossingOut[id.xy]=found;
}
