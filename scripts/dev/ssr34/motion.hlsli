// Reconstruct the physical source above the water, not the receiver's motion.
// The change mask lives in registers and is evaluated only for actual fills.
StructuredBuffer<uint> opaqueVelocity : register(t9);
float4 checkMotion(uint i,float4 hit) {
    if(!hasSource || hit.w<=0)return hit;
    float3 r=ray(cur,uint2(i%W,i/W));
    float3 q=cur.eyeFar.xyz+r*hit.w;
    q.y=2*(cur.eyeFar.y-r.y*receiver[i].w)-q.y;
    float2 uv,oldUV;float z,oldZ;
    if(!project(cur,q,uv,z) || !project(src,q,oldUV,oldZ))return hit;
    uint2 xy=uint2(uv*float2(SW,SH));
    uint index=xy.y*SW+xy.x;
    Observation now=observation(index,true);
    if(!now.valid)return hit; // unknown, preserve seed behavior
    bool conflict=abs(now.depth-z)>max(.2,z*.015);
#if MOTION_POLICY == 1
    return conflict?0:hit;
#elif MOTION_POLICY == 4 || MOTION_POLICY == 5
    // Prefer a supported central prior texel over a depth-ranked neighbor.
    // No blending or expansion of the seed footprint.
    uint2 px=uint2(oldUV*float2(SW,SH));
    Observation old=observation(px.y*SW+px.x,false);
#if MOTION_POLICY == 5
    // Do not change stationary samples, unsupported motion or silhouettes.
    float2 camera=(uv-oldUV-cur.jitterScale.xy+src.jitterScale.xy)*float2(SW,SH);
    if(all(abs(camera)<1) || conflict || !old.valid)return hit;
    if(ageLimit<=2) {
        uint bits=opaqueVelocity[index];
        float2 motion=float2(f16tof32(bits&65535),f16tof32(bits>>16));
        if(!all(isfinite(motion)) || any(abs(camera-motion*float2(SW,SH))>.5))return hit;
    }
    if(any(min(px,xy)<1) || any(max(px,xy)>=uint2(SW-1,SH-1)))return hit;
    [unroll] for(int k=0;k<4;k++){
        int offset=k==0?-1:k==1?1:k==2?-SW:SW;
        Observation c=observation(index+offset,true);
        Observation h=observation(px.y*SW+px.x+offset,false);
        if(!c.valid || !h.valid || abs(c.depth-now.depth)>max(.12,z*.008) ||
           abs(h.depth-old.depth)>max(.12,oldZ*.008))return hit;
    }
#endif
    float3 a=normal(now.normal),b=normal(old.normal);
    if(!conflict && old.valid && abs(old.depth-oldZ)<max(.12,oldZ*.008) &&
       (ageLimit>2 || (dot(a,a)>.5 && dot(b,b)>.5 && dot(normalize(a),normalize(b))>.9)))
        hit.xyz=clamp(radiance(old.hdr),0,100);
    return hit;
#else
    // Controlled fixtures lack object velocity. Do not invent a static label.
    if(ageLimit>2)return hit;
    uint packed=opaqueVelocity[index];
    float2 velocity=float2(f16tof32(packed&65535),f16tof32(packed>>16));
    if(!all(isfinite(velocity)))return hit;
    float2 center=nativeUv(index);
    float2 predicted;float d;
    if(!project(src,position(index,true),predicted,d))return hit;
    float2 measured=center-velocity-cur.jitterScale.xy+src.jitterScale.xy;
    bool changed=any(abs(measured-predicted)*float2(SW,SH)>2);
    if(!changed)return hit;
#if MOTION_POLICY == 2
    return conflict?0:hit;
#else
    // Transport radiance only with geometric support on both sides.
    float2 prior=oldUV+(measured-predicted);
    if(conflict || any(prior<0) || any(prior>=1))return hit;
    uint2 px=uint2(prior*float2(SW,SH));
    Observation old=observation(px.y*SW+px.x,false);
    float3 a=normal(now.normal),b=normal(old.normal);
    if(old.valid && abs(old.depth-oldZ)<max(.12,oldZ*.008) &&
       dot(a,a)>.5 && dot(b,b)>.5 && dot(normalize(a),normalize(b))>.9)
        hit.xyz=clamp(radiance(old.hdr),0,100);
    return hit;
#endif
#endif
}
