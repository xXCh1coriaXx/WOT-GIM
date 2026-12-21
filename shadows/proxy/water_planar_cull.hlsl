Texture2D<float> signedDepth : register(t2);
RWByteAddressBuffer demand : register(u0);

groupshared uint minX, minY, maxX, maxY;
[numthreads(8,8,1)]
void reduceDemand(uint3 id : SV_DispatchThreadID, uint lane : SV_GroupIndex) {
    if (lane==0) { minX=0xffffffff; minY=0xffffffff; maxX=0; maxY=0; }
    GroupMemoryBarrierWithGroupSync();
    uint width,height;
    signedDepth.GetDimensions(width,height);
    if (id.x<width && id.y<height && signedDepth.Load(int3(id.xy,0))<0) {
        InterlockedMin(minX,id.x); InterlockedMin(minY,id.y);
        InterlockedMax(maxX,id.x+1); InterlockedMax(maxY,id.y+1);
    }
    GroupMemoryBarrierWithGroupSync();
    if (lane==0 && maxX!=0) {
        demand.InterlockedMin(0,minX); demand.InterlockedMin(4,minY);
        demand.InterlockedMax(8,maxX); demand.InterlockedMax(12,maxY);
    }
}

struct Batch {
    uint index, count, base, first, instances, sliceIndex, cutout;
};
struct Bounds { float4 lo, hi; };
StructuredBuffer<Batch> batches : register(t3);
StructuredBuffer<Bounds> bounds : register(t4);
ByteAddressBuffer receiverRect : register(t5);
RWByteAddressBuffer indirectArgs : register(u1);
RWStructuredBuffer<uint> visible : register(u2);
cbuffer Frame : register(b2) { float2 jitter : packoffset(c3); };
cbuffer View : register(b3) {
    row_major float4x4 view : packoffset(c0);
    row_major float4x4 projection : packoffset(c28);
};
cbuffer Cull : register(b4) { uint width,height,batchCount; float plane; };

float maxDot(Bounds b,float4 p) {
    return dot(p.xyz, float3(p.x>=0?b.hi.x:b.lo.x,p.y>=0?b.hi.y:b.lo.y,p.z>=0?b.hi.z:b.lo.z))+p.w;
}

[numthreads(64,1,1)]
void selectInstances(uint n : SV_DispatchThreadID) {
    if (n>=batchCount) return;
    const uint4 rect=receiverRect.Load4(0);
    const Batch b=batches[n];
    uint count=0;
    if (rect.z!=0) {
        const float2 minClip=float2((2.0*(float(rect.x)-1))/width-1,1-(2.0*(float(rect.w)+1))/height);
        const float2 maxClip=float2((2.0*(float(rect.z)+1))/width-1,1-(2.0*(float(rect.y)-1))/height);
        float4 z=float4(view[0].z,-view[1].z,view[2].z,view[3].z+2*plane*view[1].z);
        float4 x=float4(view[0].x,-view[1].x,view[2].x,view[3].x+2*plane*view[1].x)*projection[0].x+2*jitter.x*z;
        float4 y=float4(view[0].y,-view[1].y,view[2].y,view[3].y+2*plane*view[1].y)*projection[1].y-2*jitter.y*z;
        const float4 left=x-minClip.x*z, right=maxClip.x*z-x, bottom=y-minClip.y*z, top=maxClip.y*z-y;
        const float4 margin=.05*float4(dot(abs(left.xyz),1),dot(abs(right.xyz),1),
                                      dot(abs(bottom.xyz),1),dot(abs(top.xyz),1));
        for (uint i=0;i<b.instances;++i) {
            uint instance=b.first+i;
            Bounds box=bounds[instance];
            if (box.hi.y>=plane-.05 && all(float4(maxDot(box,left),maxDot(box,right),
                maxDot(box,bottom),maxDot(box,top))>=-margin)) {
                visible[b.first+count++]=instance;
            }
        }
    }
    indirectArgs.Store4(n*20,uint4(b.count,count,b.index,b.base));
    indirectArgs.Store(n*20+16,0);
}
