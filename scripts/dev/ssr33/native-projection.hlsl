#ifndef SEED_ONLY
#define SEED_ONLY 1
#endif
#ifndef MAX_SHIFT
#define MAX_SHIFT 0
#endif
#define W 1280
#define H 720
#define N (W*H)
#define SW 2560
#define SH 1440
#define SN (SW*SH)
#ifndef TWO_SIDED
#define TWO_SIDED 0
#endif
#ifndef CONFIRM_CURRENT
#define CONFIRM_CURRENT 1
#endif

struct Camera {
    float4 corner[4];
    float4 eyeFar;
    float4 jitterScale;
    row_major float4x4 view;
};
cbuffer Params : register(b0) {
    Camera cur;
    Camera src;
    uint frame, mode, ageLimit, hasSource;
    float4 waterPlane;
    row_major float4x4 prevProjection;
#if defined(HYBRID) || defined(HIDDEN)
    Camera older;
    uint4 history;
#ifdef HIDDEN
    Camera views[32];
#endif
#endif
};
#ifdef SSR34_MOTION
bool usableHistory() {
    // Reject discontinuities on their first frame. No countdown assumption.
    return hasSource && distance(cur.eyeFar.xyz,src.eyeFar.xyz)<4 &&
           all(abs(cur.jitterScale.zw/src.jitterScale.zw-1)<.1) &&
           distance(cur.corner[0].xyz,src.corner[0].xyz)<.35;
}
#define hasSource usableHistory()
#endif
StructuredBuffer<float4> source : register(t0);
StructuredBuffer<float4> hits : register(t1);
StructuredBuffer<float4> resolved : register(t2);
StructuredBuffer<float4> receiver : register(t3);
StructuredBuffer<float4> environment : register(t4);
struct Observation {
    float depth;
    uint normal;
    uint hdr;
    uint valid;
};
#ifdef SSR34_SPLIT
StructuredBuffer<uint2> priorGeometry : register(t6);
StructuredBuffer<uint2> currentGeometry : register(t7);
StructuredBuffer<uint> priorHdr : register(t8);
#else
StructuredBuffer<Observation> oldNative : register(t6);
StructuredBuffer<Observation> newNative : register(t7);
#endif
#if defined(HYBRID) || defined(HIDDEN)
StructuredBuffer<Observation> olderNative : register(t8);
StructuredBuffer<float4> persistentHit : register(t9);
#endif
RWStructuredBuffer<uint> winners : register(u1);
RWStructuredBuffer<uint> seeds : register(u2);
RWStructuredBuffer<uint> currentWinners : register(u3);
RWByteAddressBuffer args : register(u4);
RWStructuredBuffer<float4> reflected : register(u5);
RWStructuredBuffer<float4> composite : register(u6);

float3 rayUv(Camera c,float2 uv) {
    uv-=c.jitterScale.xy;
    return lerp(lerp(c.corner[0].xyz,c.corner[1].xyz,uv.y),
                lerp(c.corner[2].xyz,c.corner[3].xyz,uv.y),uv.x);
}
float3 ray(Camera c,uint2 p) {return rayUv(c,(float2(p)+.5)/float2(W,H));}
float2 nativeUv(uint i) {return (float2(i%SW,i/SW)+.5)/float2(SW,SH);}
bool project(Camera c,float3 p,out float2 uv,out float z) {
    float3 v=mul(float4(p,1),c.view).xyz;
    z=v.z;
    uv=v.xy/max(z,.0001)*c.jitterScale.zw*float2(.5,-.5)+.5+c.jitterScale.xy;
    return z>.1 && all(uv>=0) && all(uv<1);
}
float3 normal(uint b) {
    return float3((b>>16)&255,(b>>8)&255,b&255)*(2.0/255)-1;
}
float3 radiance(uint h) {
    return float3(f16tof32((h&2047)<<4),f16tof32(((h>>11)&2047)<<4),f16tof32(((h>>22)&1023)<<5));
}
#ifdef SSR34_DIRECT
#include "../ssr34/direct.hlsli"
#endif
Observation observation(uint i,bool current) {
#ifdef SSR34_DIRECT
    return directObservation(i,current);
#elif defined(SSR34_SPLIT)
    uint2 g=current?currentGeometry[i]:priorGeometry[i];
    Observation o;
    o.depth=asfloat(g.x & 0x7fffffff);
    o.valid=g.x>>31;
    o.normal=g.y;
    o.hdr=current?0:priorHdr[i];
    return o;
#else
    if(current)return newNative[i];return oldNative[i];
#endif
}
float3 position(uint i,bool current) {
    Camera camera=src;if(current)camera=cur;
    return camera.eyeFar.xyz+rayUv(camera,nativeUv(i))*observation(i,current).depth;
}
#ifdef SSR34_SELECT
#include "../ssr34/demand.hlsli"
#endif
bool surface(uint i,bool current,out float3 p,out float3 n) {
    p=0;n=0;
    Observation s=observation(i,current);
    if(!s.valid || s.depth<=.1 || s.depth>850)return false;
    float3 g=normal(s.normal);
    bool shading=dot(g,g)>=.5;
    if(!shading && ageLimit<=2)return false;
    p=position(i,current);
    n=shading?normalize(g):0;
    uint x=i%SW,y=i/SW;
    // Prefer a geometrically reconstructed normal when both axes really
    // belong to the same local surface. Keep native normal at thin edges.
    if(x>0 && x<SW-1 && y>0 && y<SH-1) {
        Observation a=observation(i-1,current),b=observation(i+1,current),c=observation(i-SW,current),d=observation(i+SW,current);
        float4 depths=float4(a.depth,b.depth,c.depth,d.depth);
        if(a.valid&&b.valid&&c.valid&&d.valid&&all(abs(depths-s.depth)<=max(.12,s.depth*.018))) {
            float3 crossN=cross(position(i+1,current)-position(i-1,current),position(i+SW,current)-position(i-SW,current));
            if(dot(crossN,crossN)>1e-10) {
                float3 geom=normalize(crossN);
                if(!shading || abs(dot(geom,n))>.55)n=geom;
            }
        }
    }
    if(dot(n,n)<.5)return false;
    if(dot(n,(current?cur.eyeFar.xyz:src.eyeFar.xyz)-p)<0)n=-n;
    return true;
}
bool confirmed(float3 p,float3 n) {
    float2 uv;float z;
    if(!project(cur,p,uv,z))return CONFIRM_CURRENT==0;
    int2 xy=int2(uv*float2(SW,SH));
    bool match=false;
    float center=0;
    [unroll] for(int k=0;k<5;k++) {
        int2 off=int2(k==1?1:k==2?-1:0,k==3?1:k==4?-1:0);
        uint2 q=uint2(clamp(xy+off,int2(0,0),int2(SW-1,SH-1)));
        Observation s=observation(q.y*SW+q.x,true);
        if(k==0)center=s.valid?s.depth:0;
        if(!s.valid || s.depth<=0)continue;
        float3 gn=normal(s.normal);
        match=match || (abs(s.depth-z)<=max(.18,z*.01) && (ageLimit>2 || (dot(gn,gn)>.5 && abs(dot(normalize(gn),n))>.55)));
    }
    if(CONFIRM_CURRENT)return match;
    // Reject current free-space contradiction. Retain at most the preceding
    // frame for hidden observations in the exploratory variant.
    return !(center>0 && z<center-max(.18,z*.012));
}
bool planePoint(float2 uv,float3 p,float3 n,bool current,out float3 q) {
    Camera camera=src;if(current)camera=cur;
    float3 r=rayUv(camera,uv);
    float den=dot(r,n);
    q=0;
    if(abs(den)<.04)return false;
    float z=dot(p-camera.eyeFar.xyz,n)/den;
    if(z<=.1)return false;
    q=camera.eyeFar.xyz+r*z;
    return length(q-p)<max(.15,length(p-camera.eyeFar.xyz)*.008);
}
bool intersectWater(uint i,uint idx,float3 p,float3 n,bool current,out float depth) {
    depth=0;
#if defined(SSR34_TILES) && !defined(SSR34_PLANES)
    if(!(demand[maskIndex(i)+8]&maskBit(i)))return false;
#endif
    float4 r=receiver[i];float4 ssr=resolved[i];
    if(r.w>=0 || ssr.w>=1)return false;
    float3 vr=ray(cur,uint2(i%W,i/W));
    if(1-saturate((saturate(-normalize(vr).y)-.7)*10)<=ssr.w)return false;
    float3 start=cur.eyeFar.xyz-vr*r.w;
    float3 dir=reflect(normalize(vr),float3(0,1,0));
    float den=dot(dir,n);
    if(TWO_SIDED ? abs(den)<.03 : den>=-.03)return false;
    float t=dot(p-start,n)/den;
    if(t<.05 || t>700)return false;
    float3 q=start+dir*t;
    float2 uv;float z;
    Camera camera=src;if(current)camera=cur;if(!project(camera,q,uv,z))return false;
    float2 xy=uv*float2(SW,SH), center=float2(idx%SW,idx/SW)+.5;
    // Exact footprint: never invent coverage in another source texel.
    if(any(abs(xy-center)>.55))return false;
    if(abs(z-observation(idx,current).depth)>max(.12,z*.015))return false;
    if(!confirmed(q,n))return false;
    depth=-r.w+t/length(vr);
#ifdef PAIRED
    // Do not fill behind or in front of an already supported direct ray.
    float4 h=hits[i];
    if(h.w>.01 && h.z<0 && h.z>-.9998 &&
       abs(depth+h.z*cur.eyeFar.w)>max(.2,depth*.015))return false;
    if(hasSource) {
        float2 coord;float d;
        if(!project(src,q,coord,d))return false;
        uint2 cell=uint2(coord*float2(SW,SH));
        Observation proof=oldNative[cell.y*SW+cell.x];
        if(!proof.valid || abs(proof.depth-d)>max(.12,d*.008))return false;
    }
#endif
    return true;
}
bool previousColor(float3 p,float3 n,out float3 color) {
    color=0;
    float2 uv;float z;
    if(!project(src,p,uv,z))return false;
    int2 cell=int2(uv*float2(SW,SH));
    float best=max(.12,z*.008);
    bool found=false;
    [unroll] for(int k=0;k<5;k++) {
        int2 off=int2(k==1?1:k==2?-1:0,k==3?1:k==4?-1:0);
        int2 q=cell+off;
        if(any(q<0)||q.x>=SW||q.y>=SH)continue;
        Observation o=observation(q.y*SW+q.x,false);
        float3 gn=normal(o.normal);
        float err=abs(o.depth-z);
        if(o.valid&&err<best&&(ageLimit>2 || (dot(gn,gn)>.5&&abs(dot(normalize(gn),n))>.55))) {
            found=true;best=err;color=clamp(radiance(o.hdr),0,100);
        }
    }
    return found;
}
bool currentColor(float3 p,float3 n,uint idx,out float3 color) {
    if(hasSource) {
        if(previousColor(p,n,color))return true;
#ifdef HYBRID
        // Only a current intersection can request a second prior color.
        float2 coord;float depth;
        if(!history.x || !project(older,p,coord,depth))return false;
        uint2 cell=uint2(coord*float2(SW,SH));
        Observation o=olderNative[cell.y*SW+cell.x];
        float3 g=normal(o.normal);
        if(!o.valid || abs(o.depth-depth)>max(.1,depth*.005) ||
           (ageLimit<=2 && (dot(g,g)<.5 || abs(dot(normalize(g),n))<.85)))return false;
        color=clamp(radiance(o.hdr),0,100);
        return true;
#else
        return false;
#endif
    }
    color=0;
    float4 clip=mul(float4(p,1),prevProjection);
    if(clip.w<=.1)return false;
    float2 uv=clip.xy/clip.w*float2(.5,-.5)+.5;
    if(any(uv<0)||any(uv>=1))return false;
#if SEED_ONLY
    if(seeds[idx]==0xffffffff)return false;
#ifdef SEED_PATCH
    // Reuse only the validated direct sample's radiance, never a new HDR texel.
    uv=hits[seeds[idx]].xy;
#endif
#else
    if(seeds[idx]==0xffffffff && any(abs(uv-nativeUv(idx))*float2(W,H)>MAX_SHIFT))return false;
#endif
    uint2 xy=uint2(uv*float2(W,H));
    color=clamp(source[xy.y*W+xy.x].xyz,0,100);
    return true;
}
#ifndef SSR34_DIRECT
void recordSeed(uint idx,uint i) {InterlockedMin(seeds[idx],i);}
#endif
[numthreads(256,1,1)]
void validate(uint i:SV_DispatchThreadID) {
#ifdef SSR34_MOTION
    if(hasSource)return;
#endif
    if(mode==3 || i>=N)return;
    float4 h=hits[i];float4 r=receiver[i];
    if(r.w>=0 || h.z>=0 || h.z<=-.9998 || h.w<=.01 || any(h.xy<=0) || any(h.xy>=1))return;
    float3 vr=ray(cur,uint2(i%W,i/W));
    float3 p=cur.eyeFar.xyz + vr*(-h.z*cur.eyeFar.w);
    float level=cur.eyeFar.y-vr.y*r.w;
    p.y=2*level-p.y;
    float4 previous=mul(float4(p,1),prevProjection);
    if(previous.w<=.1)return;
    float2 puv=previous.xy/previous.w*float2(.5,-.5)+.5;
    if(any(abs(puv-h.xy)*float2(W,H)>2))return;
    float2 uv;float z;
    if(!project(cur,p,uv,z))return;
    int2 cell=int2(uv*float2(SW,SH));
    float best=max(.18,z*.01);uint winner=0xffffffff;
    [unroll] for(int sy=-1;sy<=1;sy++) {
        [unroll] for(int sx=-1;sx<=1;sx++) {
            int2 q=cell+int2(sx,sy);
            if(any(q<0)||q.x>=SW||q.y>=SH)continue;
            uint idx=q.y*SW+q.x;
            Observation ob=observation(idx,true);
            float err=abs(ob.depth-z);
            if(ob.valid && err<best){best=err;winner=idx;}
        }
    }
    if(winner==0xffffffff)return;
    recordSeed(winner,i);
#ifdef SEED_PATCH
    if(hasSource)return;
    Observation anchor=observation(winner,true);
    float3 a=normal(anchor.normal);
    if(dot(a,a)<.5)return;
    // Transfer support over a small coherent patch, keeping exact ray tests.
    [loop] for(int y=-2;y<=2;y++) {
        [loop] for(int x=-2;x<=2;x++) {
            int2 q=int2(winner%SW,winner/SW)+int2(x,y);
            if(any(q<0)||q.x>=SW||q.y>=SH)continue;
            uint idx=q.y*SW+q.x;
            Observation o=observation(idx,true);
            float3 b=normal(o.normal);
            if(!o.valid || abs(o.depth-anchor.depth)>max(.06,z*.003) ||
               dot(b,b)<.5 || dot(normalize(a),normalize(b))<.9)continue;
            float4 clip=mul(float4(position(idx,true),1),prevProjection);
            if(clip.w<=.1)continue;
            float2 projected=clip.xy/clip.w*float2(.5,-.5)+.5;
            if(all(abs(projected-h.xy)*float2(W,H)<=1))recordSeed(idx,i);
        }
    }
#endif
}
#ifdef HIDDEN
#include "lost-surfaces.hlsli"
#else
[numthreads(256,1,1)]
void choose(uint i:SV_DispatchThreadID) {}
[numthreads(256,1,1)]
void update(uint i:SV_DispatchThreadID) {}
#endif
#ifndef PROJECT_THREADS
#define PROJECT_THREADS 256
#endif
#ifdef SSR34_COUNT
RWStructuredBuffer<uint> attempts : register(u0);
#endif
[numthreads(PROJECT_THREADS,1,1)]
void projectHistory(uint3 dispatchId:SV_DispatchThreadID) {
    // Split the two source planes across Y to stay within D3D11's group limit at 64 threads.
    uint tid=dispatchId.x+dispatchId.y*SN;
    if(mode==3 || waterPlane.y==0 || tid>=2*SN)return;
#ifdef SSR34_PLANES
#ifdef SSR34_PRIOR
    if(!hasSource)return;
    const bool current=false;
#else
    const bool current=true;
#endif
    uint idx=tid;
#else
#ifdef SSR34_TILES
    if(!hasSource)tid+=SN;
#endif
    bool current=tid>=SN;
    uint idx=tid%SN;
#ifdef SSR34_TILES
    // Each wave visits adjacent rows of one 8x8 block, preserving source identity.
    uint block=idx/64;
    idx=(block/(SW/8)*8+(idx%64)/8)*SW+(block%(SW/8))*8+idx%8;
    if(!current && !hasSource)return;
#elif defined(SSR34_DIRECT)
    if(!hasSource){
        if(tid>=args.Load(12))return;
        idx=seedList[tid];
        current=true;
    }
#else
    if(!current && !hasSource)return;
#endif
#endif
#ifdef SSR34_SELECT
    if(!needed(idx,current))return;
#endif
    float3 p,n;
    if(!surface(idx,current,p,n))return;
    if(!confirmed(p,n))return;
    float3 color;
    if(current && !currentColor(p,n,idx,color))return;
    float3 reflectedPoint=p;reflectedPoint.y=2*waterPlane.x-p.y;
    float2 center;float z;
    if(!project(cur,reflectedPoint,center,z))return;
    float2 lo=center*float2(W,H),hi=lo;
    float2 uv=nativeUv(idx);
    [unroll] for(int sy=-1;sy<=1;sy+=2) {
        [unroll] for(int sx=-1;sx<=1;sx+=2) {
            float3 q;
            if(planePoint(uv+float2(sx,sy)*.55/float2(SW,SH),p,n,current,q)) {
                q.y=2*waterPlane.x-q.y;
                float2 c;float zz;
                if(project(cur,q,c,zz)){lo=min(lo,c*float2(W,H));hi=max(hi,c*float2(W,H));}
            }
        }
    }
    int2 a=max(int2(floor(max(lo-1,center*float2(W,H)-12))),0);
    int2 b=min(int2(ceil(min(hi+1,center*float2(W,H)+12))),int2(W-1,H-1));
    [loop] for(int y=a.y;y<=b.y;y++) {
        [loop] for(int x=a.x;x<=b.x;x++) {
            uint i=y*W+x;float depth;
            if(!intersectWater(i,idx,p,n,current,depth))continue;
            uint key=uint(clamp(log2(max(.1,depth))*60+220,0,1022));
#ifdef SSR34_COUNT
            InterlockedAdd(attempts[i+(current?N:0)],1);
#endif
            if(current)InterlockedMin(currentWinners[i],(key<<22)|idx);
            else InterlockedMin(winners[i],(key<<22)|idx);
        }
    }
}
#if MOTION_POLICY > 0
#include "../ssr34/motion.hlsli"
#endif
[numthreads(256,1,1)]
void resolveHistory(uint i:SV_DispatchThreadID) {
    if(i>=N)return;
#ifndef SSR34_DIRECT
    reflected[i]=0;
    if(mode==3)return;
#endif
    float4 best=0;
    if(winners[i]!=0xffffffff) {
        uint idx=winners[i]&0x3fffff;
        float3 p,n;float d;
        if(surface(idx,false,p,n) && intersectWater(i,idx,p,n,false,d))
            best=float4(clamp(radiance(observation(idx,false).hdr),0,100),d);
    }
    if(currentWinners[i]!=0xffffffff) {
        uint idx=currentWinners[i]&0x3fffff;
        float3 p,n;float d;
        if(surface(idx,true,p,n)&&intersectWater(i,idx,p,n,true,d)) {
            float3 vr=ray(cur,uint2(i%W,i/W));
            float3 q=cur.eyeFar.xyz+vr*d;
            float level=cur.eyeFar.y-vr.y*receiver[i].w;
            q.y=2*level-q.y;
            float3 color;
            if(currentColor(q,n,idx,color) && (best.w==0 || d<=best.w+max(.1,best.w*.003)))
                best=float4(color,d);
        }
    }
#if MOTION_POLICY > 0
    best=checkMotion(i,best);
#endif
#ifdef SSR34_DIRECT
    if(mode==3)best=0;
    float4 s=resolved[i];
    float alpha=saturate(s.w);
    float3 e=environment[i].xyz;
    float3 rgb=s.xyz*alpha+e*(1-alpha);
    if(best.w>0) {
        float weight=max(0,1-saturate((saturate(-normalize(ray(cur,uint2(i%W,i/W))).y)-.7)*10)-alpha);
        rgb+=weight*(best.xyz-e);
    }
    composite[i]=float4(rgb,s.w);
#endif
    reflected[i]=best;
}
#ifndef HIDDEN
[numthreads(256,1,1)]
void compact(uint i:SV_DispatchThreadID) {}
#endif
[numthreads(1,1,1)]
void dispatchArgs(uint3 i:SV_DispatchThreadID) {
#ifdef SSR34_TILES
    args.Store(0,SN/PROJECT_THREADS);args.Store(4,hasSource?2:1);args.Store(8,1);
#elif defined(SSR34_DIRECT)
    args.Store(0,hasSource?SN/PROJECT_THREADS:(args.Load(12)+PROJECT_THREADS-1)/PROJECT_THREADS);
    args.Store(4,hasSource?2:1);args.Store(8,1);
#else
    args.Store(0,0);args.Store(4,1);args.Store(8,1);
#endif
}
[numthreads(64,1,1)]
void trace(uint i:SV_DispatchThreadID) {}
[numthreads(256,1,1)]
void compose(uint i:SV_DispatchThreadID) {
    if(i>=N)return;
#ifdef HYBRID
    float4 s=resolved[i],r=receiver[i],h=persistentHit[i],v=reflected[i];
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
#else
    float4 s=resolved[i];float4 h=reflected[i];
#ifdef HIDDEN
    float confidence=1;
    if(mode!=3 && h.w==0 && hiddenWinners[i]!=0xffffffff) {
        Lost item=lost[hiddenWinners[i]&2097151];
        float d;
        if(hiddenHit(i,item,d)) {
            h=float4(clamp(radiance(item.hdr),0,100),d);
            reflected[i]=h;
            confidence=history.y/100.0;
            if(history.w==1 && frame-item.stamp>2)
                confidence*=1-.15*(frame-item.stamp-2);
        }
    }
#endif
    float alpha=saturate(s.w);
    float3 e=environment[i].xyz;
    float3 rgb=s.xyz*alpha+e*(1-alpha);
    if(h.w>0) {
        float weight=max(0,1-saturate((saturate(-normalize(ray(cur,uint2(i%W,i/W))).y)-.7)*10)-alpha);
#ifdef HIDDEN
        if(history.z && hasSource)confidence*=temporalWeight(i,h.xyz,h.w);
        weight*=confidence;
#endif
        rgb+=weight*(h.xyz-e);
    }
    composite[i]=float4(rgb,s.w);
#endif
}
