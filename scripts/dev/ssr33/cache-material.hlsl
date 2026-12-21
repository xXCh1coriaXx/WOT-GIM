// Experimental SM5 observation-only reflection cache. All geometry is reconstructed
// from source depth; planar reference is never bound.
#define W 1280
#define H 720
#define N (W*H)
#define SLOTS 2097152
#ifndef CELL
#define CELL 1.0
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
    uint frame, mode, ageLimit, hasSource; float4 waterPlane;
};
StructuredBuffer<float4> source : register(t0); // HDR rgb, positive source depth in metres
StructuredBuffer<float4> hits : register(t1);
StructuredBuffer<float4> resolved : register(t2);
StructuredBuffer<float4> receiver : register(t3); // normal xyz, signed depth metres
StructuredBuffer<float4> environment : register(t4);
StructuredBuffer<float4> previousReceiver : register(t5);
struct Surfel {
    float3 pos; float radius;
    float3 normal; uint stamp;
    float3 color; uint signature;
};
RWStructuredBuffer<Surfel> cache : register(u0);
RWStructuredBuffer<uint> winners : register(u1);
RWStructuredBuffer<uint> marks : register(u2);
RWStructuredBuffer<uint> queue : register(u3);
RWByteAddressBuffer args : register(u4); // dispatch xyz and ray count
RWStructuredBuffer<float4> reflected : register(u5);
RWStructuredBuffer<float4> composite : register(u6);
RWStructuredBuffer<uint> occupancy : register(u7);

float3 ray(Camera c,uint2 p) {
    float2 uv=(float2(p)+.5)/float2(W,H)-c.jitterScale.xy;
    return lerp(lerp(c.corner[0].xyz,c.corner[1].xyz,uv.y),
                lerp(c.corner[2].xyz,c.corner[3].xyz,uv.y),uv.x);
}
uint2 pix(uint i) {return uint2(i%W,i/W);}
float sourceDepth(uint i) {return max(previousReceiver[i].w,0);}
float3 sourcePoint(uint2 p) {return src.eyeFar.xyz + ray(src,p)*sourceDepth(p.y*W+p.x);}
bool project(Camera c,float3 p,out uint2 xy,out float z) {
    float3 v=mul(float4(p,1),c.view).xyz;
    z=v.z;
    float2 uv=v.xy/max(z,.0001)*c.jitterScale.zw*float2(.5,-.5)+.5+c.jitterScale.xy;
    xy=uint2(clamp(uv*float2(W,H),0,float2(W-1,H-1)));
    return z>.1 && all(uv>=0) && all(uv<1);
}
uint hash(int3 c) {
    uint3 u=asuint(c);
    uint h=(u.x*73856093u)^(u.y*19349663u)^(u.z*83492791u);
    h^=h>>16; h*=0x7feb352du; h^=h>>15;
    return h;
}
int3 cell(float3 p) {return int3(floor(p/CELL));}
uint baseSlot(int3 c) { return (hash(c)&(SLOTS/8-1))*8; }
bool reconstruct(uint i,out Surfel s) {
    uint2 p=pix(i); float z=sourceDepth(i);
    s=(Surfel)0;
    if(z<=.1 || z>850 || p.x==0 || p.y==0 || p.x>=W-1 || p.y>=H-1) return false;
    float4 d=float4(sourceDepth(i-1),sourceDepth(i+1),sourceDepth(i-W),sourceDepth(i+W));
    if(any(d<=0) || any(abs(d-z)>max(.12,z*.018))) return false;
    float3 dx=sourcePoint(p+uint2(1,0))-sourcePoint(p-uint2(1,0));
    float3 dy=sourcePoint(p+uint2(0,1))-sourcePoint(p-uint2(0,1));
    float3 n=cross(dx,dy); if(dot(n,n)<1e-10)return false;
    s.pos=sourcePoint(p); s.normal=normalize(n);
        if(dot(s.normal,src.eyeFar.xyz-s.pos)<0)s.normal=-s.normal;
    if(ageLimit<=2) {
        float3 shading=previousReceiver[i].xyz;
        if(dot(shading,shading)<.5 || abs(dot(normalize(shading),s.normal))<.55)return false;
    }
        s.radius=clamp(min(length(dx),length(dy))*.55,.025,.72);
    // Expand only across sampled depth-connected planar patches. Each scale checks
    // both opposing axes; discontinuities terminate the expansion.
    [unroll] for(int stepSize=2;stepSize<=32;stepSize*=2) {
        if(any(p<uint(stepSize)) || p.x>=W-stepSize || p.y>=H-stepSize)break;
        int2 pp=int2(p);
        uint2 a=uint2(pp+int2(stepSize,0)), b=uint2(pp-int2(stepSize,0));
        uint2 c=uint2(pp+int2(0,stepSize)), d=uint2(pp-int2(0,stepSize));
        float4 depths=float4(sourceDepth(a.y*W+a.x),sourceDepth(b.y*W+b.x),sourceDepth(c.y*W+c.x),sourceDepth(d.y*W+d.x));
        if(any(depths<=0) || any(abs(depths-z)>max(.25,z*.025*stepSize)))break;
        float3 pa=sourcePoint(a)-s.pos,pb=sourcePoint(b)-s.pos,pc=sourcePoint(c)-s.pos,pd=sourcePoint(d)-s.pos;
        float4 planeError=abs(float4(dot(pa,s.normal),dot(pb,s.normal),dot(pc,s.normal),dot(pd,s.normal)));
        if(any(planeError>max(.04,z*.0007)))break;
                // A larger disc needs support at diagonal corners and comparable
        // radiance; four axial taps alone can bridge holes in thin geometry.
        if(stepSize>8) {
            float3 centerColor=source[i].xyz;
            bool continuous=true;
            [unroll] for(int sy=-1;sy<=1;sy+=2) {
                [unroll] for(int sx=-1;sx<=1;sx+=2) {
                    uint2 corner=uint2(pp+int2(sx,sy)*stepSize);
                    uint ci=corner.y*W+corner.x;
                    float cz=sourceDepth(ci);
                    if(cz<=0 || abs(dot(sourcePoint(corner)-s.pos,s.normal))>max(.04,z*.0007)
                        || any(abs(source[ci].xyz-centerColor)>max(.1,abs(centerColor)*.15)))continuous=false;
                }
            }
            if(!continuous)break;
            if(any(abs(source[a.y*W+a.x].xyz-centerColor)>max(.1,abs(centerColor)*.15))
               || any(abs(source[b.y*W+b.x].xyz-centerColor)>max(.1,abs(centerColor)*.15))
               || any(abs(source[c.y*W+c.x].xyz-centerColor)>max(.1,abs(centerColor)*.15))
               || any(abs(source[d.y*W+d.x].xyz-centerColor)>max(.1,abs(centerColor)*.15)))break;
        }
        float span=min(min(length(pa),length(pb)),min(length(pc),length(pd)));
        s.radius=max(s.radius,min(span*.72,.72));
    }
    s.color=clamp(source[i].xyz,0,100);s.stamp=frame;
    s.signature=hash(cell(s.pos));
    return true;
}
[numthreads(256,1,1)]
void validate(uint i:SV_DispatchThreadID) {
    if(i>=N || !hasSource || mode!=0)return;
    float4 h=hits[i]; if(receiver[i].w>=0 || h.z>=0 || h.z<=-.9998 || h.w<=.01 || any(h.xy<0) || any(h.xy>=1))return;
    float3 r=ray(cur,pix(i));
    float3 p=cur.eyeFar.xyz+r*(-h.z*cur.eyeFar.w);
    float level=cur.eyeFar.y+r.y*(-receiver[i].w);
    p.y=2*level-p.y;
    uint2 xy;float z;
    if(!project(src,p,xy,z))return;
    uint2 uv=uint2(h.xy*float2(W,H));
    if(any(abs(int2(uv)-int2(xy))>2))return;
    uint k=uv.y*W+uv.x;
    if(sourceDepth(k)<=0 || abs(sourceDepth(k)-z)>max(.18,z*.007))return;
    InterlockedOr(marks[k],1);
}
[numthreads(256,1,1)]
void choose(uint i:SV_DispatchThreadID) {
    if(i>=N || !hasSource || mode==3 || (mode==0 && marks[i]==0))return;
    Surfel s;if(!reconstruct(i,s))return;
    float3 sub=frac(s.pos/CELL);
    uint3 b=uint3(sub*2);
    uint k=baseSlot(cell(s.pos))+b.x+2*b.y+4*b.z;
    // Stable winner per frame, independent of thread scheduling.
    float3 local=frac(s.pos/CELL*2)-.5; uint error=uint(saturate(dot(local,local))*2047); InterlockedMin(winners[k],(error<<20)|i);
}
[numthreads(256,1,1)]
void update(uint i:SV_DispatchThreadID) {
    if(i>=SLOTS)return;
    uint key=winners[i];if(key==0xffffffff)return;uint k=key&0xfffff;if(k>=N)return;
    Surfel s;    if(reconstruct(k,s)) {
        // Captured scenes lack object labels. Require current observed agreement
        // to insert dynamic-unknown surfaces; the controlled scene is static.
        if(ageLimit<=2) {
            uint2 uv;float z;
            if(!project(cur,s.pos,uv,z))return;
            float d=receiver[uv.y*W+uv.x].w;
            if(d<=0 || abs(d-z)>max(.18,z*.01))return;
        }
        cache[i]=s;
        InterlockedOr(occupancy[hash(int3(floor(s.pos/8)))&262143],1);
    }
}
bool waterIntersection(uint i,Surfel s,out float depth) {
    depth=0;
    float4 r=receiver[i];float4 ssr=resolved[i];
    if(r.w>=0 || ssr.w>=1)return false;
    float3 vr=ray(cur,pix(i));
    if(1-saturate((saturate(-normalize(vr).y)-.7)*10)<=ssr.w)return false;
    float3 start=cur.eyeFar.xyz-vr*r.w;
    float3 dir=reflect(normalize(vr),float3(0,1,0));
    float den=dot(dir,s.normal);
    if(den>-.03)return false;
    float t=dot(s.pos-start,s.normal)/den;
    if(t<.1 || t>700)return false;
    float3 p=start+dir*t;
    if(dot(p-s.pos,p-s.pos)>s.radius*s.radius)return false;
    uint2 uv;float z;
    if(project(cur,p,uv,z)) {
        float d=receiver[uv.y*W+uv.x].w;
        if(d>0 && z<d-max(.18,z*.012))return false;
    }
    depth=-r.w+t/length(vr);
    return true;
}
[numthreads(256,1,1)]
void projectHistory(uint idx:SV_DispatchThreadID) {
    if(mode==1 || mode==3 || frame==1 || waterPlane.y==0 || idx>=SLOTS)return;
    Surfel s=cache[idx];if(s.stamp==0 || frame-s.stamp>ageLimit)return;
    float3 p=s.pos;p.y=2*waterPlane.x-p.y;
    uint2 xy;float z;
    if(!project(cur,p,xy,z))return;
    // Conservative projected sphere bound, followed by exact disc intersection.
    float2 radius=ceil(s.radius/max(.1,z-s.radius)*abs(cur.jitterScale.zw)*float2(W,H));
    int2 radiusPixels=int2(min(radius+1,24));
    int2 lo=max(int2(xy)-radiusPixels,0),hi=min(int2(xy)+radiusPixels,int2(W-1,H-1));
    [loop] for(int y=lo.y;y<=hi.y;y++) {
        [loop] for(int x=lo.x;x<=hi.x;x++) {
            uint i=y*W+x;float depth;
            if(!waterIntersection(i,s,depth))continue;
            // Relative-depth ordering at ~0.6% intervals; exact intersection depth
            // is recomputed for the winning record, never inferred from the key.
            uint q=uint(clamp(log2(max(depth,.1))*120+400,0,2046));
            InterlockedMin(winners[i],(q<<21)|idx);
        }
    }
}
[numthreads(256,1,1)]
void resolveHistory(uint i:SV_DispatchThreadID) {
    if(i>=N)return;
    reflected[i]=0;
    if(mode==1 || mode==3 || winners[i]==0xffffffff)return;
    Surfel s=cache[winners[i]&0x1fffff];
    float d;if(waterIntersection(i,s,d))reflected[i]=float4(s.color,d);
}
[numthreads(256,1,1)]
void compact(uint i:SV_DispatchThreadID) {
    if(i>=N)return;
    if(frame==1 || reflected[i].w>0 || mode==0 || mode==3)return;
    float4 h=hits[i], r=receiver[i], s=resolved[i];
    // Water or an explicitly eligible solid hit/miss with valid normal.
    bool eligible=r.w<0 || (r.w>0 && h.z!=0 && dot(r.xyz,r.xyz)>.5);
    if(!eligible || s.w>=1)return; if(r.w>0 && environment[i].w<=.277)return; if(r.w<0 && (1-saturate((saturate(-normalize(ray(cur,pix(i))).y)-.7)*10))<=s.w)return;
    uint k;args.InterlockedAdd(12,1,k);queue[k]=i;
}
[numthreads(1,1,1)]
void dispatchArgs(uint3 id:SV_DispatchThreadID) {
    args.Store(0,(args.Load(12)+63)/64);args.Store(4,1);args.Store(8,1);
}
[numthreads(64,1,1)]
void trace(uint tid:SV_DispatchThreadID) {
    if(tid>=args.Load(12))return;
    uint i=queue[tid];float4 r=receiver[i];
    float3 viewRay=ray(cur,pix(i));
    float3 start=cur.eyeFar.xyz+viewRay*abs(r.w);
    float3 normal=r.w<0 ? float3(0,1,0):normalize(r.xyz);
        float3 dir=reflect(normalize(viewRay),normal);
    if(r.w>0)dir=normalize(lerp(normal,dir,saturate(environment[i].w*1.35)));
    if(dot(dir,normal)<=.001)return;
    start+=normal*.05;
    int3 c=cell(start);
    float3 signDir=sign(dir);
    float3 inv=1/max(abs(dir),.00001);
    float3 next=(float3(c)+step(0,dir))*CELL;
    float3 edge=abs(next-start)*inv;
    float3 delta=CELL*inv;
    float best=700;float3 color=0;
    float entry=0;
        [loop] for(uint j=0;j<1400 && entry<best;j++) {
        int3 coarse=int3(floor(float3(c)*CELL/8));
        if(occupancy[hash(coarse)&262143]==0) {
            float3 coarseNext=(float3(coarse)+step(0,dir))*8;
            float3 ce=abs(coarseNext-start)*inv;
            entry=min(ce.x,min(ce.y,ce.z))+.0005;
            if(entry>=best)break;
            c=cell(start+dir*entry);
            next=(float3(c)+step(0,dir))*CELL;
            edge=abs(next-start)*inv;
            continue;
        }
        uint slot=baseSlot(c);
        [unroll] for(uint k=0;k<8;k++) {
            Surfel s=cache[slot+k];
            if(s.stamp==0 || frame-s.stamp>ageLimit || s.signature!=hash(c) || any(cell(s.pos)!=c))continue;
            float den=dot(dir,s.normal);
            if(den>-.03)continue;
            float t=dot(s.pos-start,s.normal)/den;
            if(t<max(.1,entry-.01) || t>=best || t>min(edge.x,min(edge.y,edge.z))+.01)continue;
            float3 p=start+dir*t;
            if(dot(p-s.pos,p-s.pos)>s.radius*s.radius)continue;
            uint2 uv;float z;
            if(project(cur,p,uv,z)) {
                float d=receiver[uv.y*W+uv.x].w;
                // Current visible free space or conflicting surface invalidates a stale record.
                if(d>0 && z<d-max(.18,z*.012))continue;
            }
            best=t;color=s.color;
        }
        if(best<700)break;
        if(edge.x<=edge.y && edge.x<=edge.z){entry=edge.x;edge.x+=delta.x;c.x+=int(signDir.x);}
        else if(edge.y<=edge.z){entry=edge.y;edge.y+=delta.y;c.y+=int(signDir.y);}
        else {entry=edge.z;edge.z+=delta.z;c.z+=int(signDir.z);}
    }
    if(best<700)reflected[i]=float4(color,(abs(r.w)*length(viewRay)+best)/length(viewRay));
}
[numthreads(256,1,1)]
void compose(uint i:SV_DispatchThreadID) {
    if(i>=N)return;
    float4 s=resolved[i];float4 h=reflected[i];
    float alpha=saturate(s.w);
    float3 e=environment[i].xyz;
    float3 rgb=s.xyz*alpha+e*(1-alpha);
    if(h.w>0) {
        float weight=1-alpha;
        if(receiver[i].w<0)weight=max(0,1-saturate((saturate(-normalize(ray(cur,pix(i))).y)-.7)*10)-alpha);
        else {float3 n=normalize(receiver[i].xyz);float3 d=normalize(lerp(n,reflect(normalize(ray(cur,pix(i))),n),saturate(environment[i].w*1.35)));weight=max(0,1-saturate((saturate(dot(d,n))-.7)*10)-alpha);}
        rgb+=weight*(h.xyz-e);
    }
    composite[i]=float4(rgb,s.w);
}
