// Receiver-driven recovery: only water pixels whose direct SSR is partial or missing are traced.
// Everything is read from resources that exist at the native water merge.
cbuffer Cam : register(b7) {
    float4 corner[4];
    float4 eyeFar;
    float4 jitterScale;
    row_major float4x4 view;
    row_major float4x4 prevProjection;
};
Texture2D<float4> ssrMap : register(t0);
Texture2D<float> halfDepth : register(t1);    // signed, negative = water, 1 = sky
Texture2D<float> fullDepth : register(t2);
Texture2D<float4> normals : register(t3);
Texture2D<float3> previous : register(t4);    // the half-resolution scene that direct SSR samples
Texture2D<float2> tiles : register(t5);       // reciprocal nearest and farthest occluder, mip 0 = 32 px, mip 2 = 128 px
Texture2D<float4> crossingMap : register(t6);
Texture2D<float3> lit : register(t7);         // this frame before water
Texture2D<float4> prevHits : register(t8);     // w: last frame's virtual hit depth, negative for direct SSR hits
Texture2D<float4> directHits : register(t9);   // native trace: previous-frame position, depth, confidence
SamplerState clampSampler : register(s0);
#define FULL float2(2560,1440)
#define HALF float2(1280,720)
static const float STRIDE=4;            // full-resolution pixels per march sample
static const float TOP=720;             // most samples on one ray
// Landing tolerances in full-resolution pixels.
static const float FOOT=1.2;            // the refined texel
static const float WIDEFOOT=.95;        // its neighbours
static const float UNDER=.4;            // below the texel, unless the surface was reflected there before
static const float OWNFOOT=3;           // last frame's recovered hit
static const float DIRECTFOOT=.95;      // last frame's direct hit
static const float SCREENFOOT=8;        // the shared ray of a 2x2 block
static const float FACING=.005;
static const int REACH=8;               // neighbours searched for last frame's hit
static const int BORDER=8;              // no current-frame colour this close to the screen edge
static const uint SURVIVORS=2;          // plane tests per candidate after the exact cull

float3 rayUv(float2 uv) {
    uv-=jitterScale.xy;
    return lerp(lerp(corner[0].xyz,corner[1].xyz,uv.y),lerp(corner[2].xyz,corner[3].xyz,uv.y),uv.x);
}
float3 homogeneous(float3 v) {
    return float3(v.x*jitterScale.z*.5+v.z*(.5+jitterScale.x),-v.y*jitterScale.w*.5+v.z*(.5+jitterScale.y),v.z);
}
// Linear depth of an occluder, far away for water and sky.
float occluder(int2 h) {
    float z=halfDepth[h];
    return z<=0||z>=.9999?1e9:z*eyeFar.w;
}
// Full resolution without the water test. The accepted texel gets that once.
float raw(int2 p) {
    float z=fullDepth[p];
    return z<=0||z>=.9999?1e9:z*eyeFar.w;
}
float fade(int2 pixel) {
    float3 v=normalize(rayUv((pixel+.5)/HALF));
    return 1-saturate((saturate(-v.y)-.7)*10);
}

struct Ray { float3 start,dir,v; float depth,unit; float2 p0,dp,iz,rdp; float z0,z1,len; };
// Mirrored ray of a water pixel, clipped to the screen edges and the near plane.
bool begin(int2 pixel,float depth,out Ray r) {
    float3 v=rayUv((pixel+.5)/HALF);
    float len=length(v);r=(Ray)0;
    r.start=eyeFar.xyz+v*depth;r.v=v;r.depth=depth;r.unit=len;
    r.dir=v/len*float3(1,-1,1);
    float3 a=homogeneous(mul(float4(r.start,1),view).xyz),b=homogeneous(mul(float4(r.dir,0),view).xyz);
    float4 f0=float4(a.xy,a.z-a.xy),f1=float4(b.xy,b.z-b.xy);
    float4 limit=f1<0?-f0/f1:1e9;
    float range=min(700,min(min(limit.x,limit.y),min(limit.z,limit.w)));
    if(b.z<0)range=min(range,(.1-a.z)/b.z);
    range*=.9999;
    if(range<.05||a.z<.1)return false;
    float3 e=a+b*range;
    r.z0=a.z;r.z1=max(e.z,.001);
    r.p0=a.xy/a.z*FULL;r.dp=e.xy/r.z1*FULL-r.p0;
    r.iz=float2(1/r.z0,1/r.z1-1/r.z0);        // reciprocal depth is linear on screen
    r.rdp=1/(abs(r.dp)<1e-3?1e-3:r.dp);
    r.len=max(abs(r.dp.x),abs(r.dp.y));
    return true;
}

// One march per 2x2 receivers. Returns the screen fractions of its first four plausible crossings.
float4 march(Ray r) {
    float count=clamp(ceil(r.len/STRIDE),1,TOP),inv=1/count,k=1;
    float2 edge=r.dp>0||abs(r.dp)<1e-3;
    bool behind=false;float4 found=0;uint n=0;
    [loop] while(k<=count&&n<4) {
        float f0=k*inv,w0=r.iz.x+r.iz.y*f0;
        float2 p=r.p0+r.dp*f0,far2=floor(p/128),near2=floor(p/32);
        float2 b2=tiles.Load(int3(far2,2)),b0=tiles.Load(int3(near2,0));
        float2 e2=((far2+edge)*128-r.p0)*r.rdp,e0=((near2+edge)*32-r.p0)*r.rdp;
        float2 last=min(1,float2(min(e2.x,e2.y),min(e0.x,e0.y))),wl=r.iz.x+r.iz.y*last;
        // Skip a tile when the ray stays in front of everything in it, or was and stays behind everything.
        bool2 front=min(w0,wl)>float2(b2.x,b0.x),skip=front||(behind&&max(w0,wl)<float2(b2.y,b0.y));
        [branch] if(any(skip)) {
            behind=skip.x?!front.x:!front.y;
            k=max(k+1,floor((skip.x?last.x:last.y)*count)+1);
        } else {
            float4 f=f0+float4(0,1,2,3)*inv;
            int4 hx=int4(r.p0.x+r.dp.x*f)>>1,hy=int4(r.p0.y+r.dp.y*f)>>1;
            float4 d=float4(halfDepth[int2(hx.x,hy.x)],halfDepth[int2(hx.y,hy.y)],halfDepth[int2(hx.z,hy.z)],halfDepth[int2(hx.w,hy.w)]);
            float4 z=d*eyeFar.w;
            bool4 now=d>0&&d<.9999&&z*(r.iz.x+r.iz.y*f)<=1&&f<=1;
            // The previous sample was in front, so a real surface is not far behind it.
            bool4 enter=now&&!bool4(behind,now.xyz)&&1/(r.iz.x+r.iz.y*(f-inv))-z<=max(.3,z*.2);
            [unroll] for(int i=0;i<4;i++)if(enter[i]&&n<4){found=n==uint4(0,1,2,3)?f[i]:found;n++;}
            behind=now.w;k+=4;
        }
    }
    return found;
}

// Surface plane of a texel: depth differences where they agree with the shading normal, else the shading normal.
bool surface(int2 p,float z,out float3 pos,out float3 n) {
    float2 uv=(p+.5)/FULL;
    float3 r=rayUv(uv);
    pos=eyeFar.xyz+r*z;
    float3 g=normals[p].xyz*2-1;
    float l=dot(g,g);
    bool shading=l>=.5;
    n=shading?g/sqrt(l):0;
    // Left, up from the quad ending at p and right, down from the quad starting at it.
    float4 q0=fullDepth.Gather(clampSampler,p/FULL),q1=fullDepth.Gather(clampSampler,(p+1)/FULL);
    float4 d=float4(q0.x,q1.z,q0.z,q1.x)*eyeFar.w;
    if(all(abs(d-z)<=max(.12,z*.018))) {
        float3 ru=lerp(corner[2].xyz-corner[0].xyz,corner[3].xyz-corner[1].xyz,uv.y-jitterScale.y)/FULL.x;
        float3 rv=lerp(corner[1].xyz-corner[0].xyz,corner[3].xyz-corner[2].xyz,uv.x-jitterScale.x)/FULL.y;
        float3 c=normalize(cross(r*(d.y-d.x)+ru*(d.y+d.x),r*(d.w-d.z)+rv*(d.w+d.z)));
        if(!shading||abs(dot(c,n))>.55)n=c;
    }
    if(dot(n,n)<.5)return false;
    if(dot(n,-r)<0)n=-n;
    return true;
}
// Whether the previous frame reflected the same surface point here.
bool kept(float3 v,float d) {
    float4 h=mul(float4(eyeFar.xyz+v*d,1),prevProjection);
    float2 uv=h.xy/h.w*float2(.5,-.5)+.5;
    if(h.w<=.1||any(uv<0)||any(uv>=1))return false;
    float4 g=abs(prevHits.GatherAlpha(clampSampler,uv));
    return any(g>0&&abs(g-h.w)<=max(.2,h.w*.015));
}
// The exact plane intersection has to land on the texel that produced it.
bool land(Ray r,int2 p,float z,float foot,out float t,out float3 q) {
    float3 pos,n;t=0;q=0;
    if(z>850||z<=.1||!surface(p,z,pos,n))return false;
    float den=dot(r.dir,n);
    if(den>=-FACING)return false;
    t=dot(pos-r.start,n)/den;
    if(t<.05||t>700)return false;
    q=r.start+r.dir*t;
    float3 h=homogeneous(mul(float4(q,1),view).xyz);
    if(h.z<.1)return false;
    float2 miss=h.xy/h.z*FULL-p-.5;
    if(any(abs(miss)>foot)||abs(h.z-z)>max(.12,h.z*.015))return false;
    // Just under the lowest visible row the surface may already have ended. Keep it only where it was reflected before.
    if(miss.y>UNDER&&!kept(r.v,r.depth+t/r.unit))return false;
    return true;
}
static const int2 around[12]={int2(0,-1),int2(0,1),int2(-1,0),int2(1,0),int2(0,-2),int2(0,2),int2(-1,-1),int2(1,1),int2(1,-1),int2(-1,1),int2(0,-3),int2(0,3)};
// Finds last frame's hit for this pixel again if its surface is still visible.
bool again(int2 pixel,float depth,out float hitDepth,out float3 q,out int2 texel) {
    hitDepth=0;q=0;texel=0;
    float3 v=rayUv((pixel+.5)/HALF);
    float d=max(depth*2,50),g=0;
    [unroll] for(int i=0;i<2;i++) {
        float4 h=mul(float4(eyeFar.xyz+v*d,1),prevProjection);
        int2 o=int2((h.xy/h.w*float2(.5,-.5)+.5)*HALF);
        if(h.w<=.1||any(o<0)||any(o>=int2(HALF)))return false;
        g=prevHits[o].w;
        if(g==0)return false;
        d+=abs(g)-h.w;
    }
    if(d<=depth)return false;
    q=eyeFar.xyz+v*d;
    q.y=2*(eyeFar.y+v.y*depth)-q.y;
    float3 h=homogeneous(mul(float4(q,1),view).xyz);
    float2 at=h.xy/h.z*FULL;
    if(h.z<.1||any(at<1)||any(at>=FULL-1))return false;
    float tol=max(.12,h.z*.02),best=1e9;
    [unroll] for(int j=0;j<REACH+1;j++) {
        int2 o=int2(at)+(j<REACH?around[min(j,REACH-1)]:int2(0,0));
        float e=abs(raw(o)-h.z);
        if(e<best){best=e;texel=o;}
    }
    if(best>tol||halfDepth[texel>>1]<0)return false;
    Ray r;float t;
    if(!begin(pixel,depth,r)||!land(r,texel,raw(texel),g<0?DIRECTFOOT:OWNFOOT,t,q))return false;
    hitDepth=depth+t/r.unit;
    return true;
}
// A ray's own crossing lies within a stride or so of the shared one. Bisects it and rejects silhouettes.
bool refine(Ray r,float near,float inv,out int2 c,out float s) {
    c=0;s=0;
    float4 f=clamp(near+float4(-1.5,-.5,.5,1.5)*inv,0,1);
    float4 z=1/(r.iz.x+r.iz.y*f),px=r.p0.x+r.dp.x*f,py=r.p0.y+r.dp.y*f;
    bool4 now=z>=float4(raw(int2(px.x,py.x)),raw(int2(px.y,py.y)),raw(int2(px.z,py.z)),raw(int2(px.w,py.w)));
    if(!any(now))return false;
    float hi=now.x?f.x:now.y?f.y:now.z?f.z:f.w,lo=now.x?max(0,f.x-inv):now.y?f.x:now.z?f.y:f.z;
    [unroll] for(int i=0;i<3;i++) {
        float mid=(lo+hi)*.5;
        if(1/(r.iz.x+r.iz.y*mid)>=raw(int2(r.p0+r.dp*mid)))hi=mid;else lo=mid;
    }
    c=int2(r.p0+r.dp*hi);
    s=raw(c);
    return 1/(r.iz.x+r.iz.y*hi)-s<=max(.3,s*.1);
}
// Drops shared crossings whose surface plane the block's ray misses by far.
float4 screened(Ray r,float4 found) {
    float inv=STRIDE/max(r.len,STRIDE);float4 good=0;uint n=0;
    [loop] for(int i=0;i<4&&found[i]>0;i++) {
        int2 c;float s;
        if(!refine(r,found[i],inv,c,s))continue;
        float3 pos,m;
        if(s>850||s<=.1)continue;
        if(surface(c,s,pos,m)) {
            float den=dot(r.dir,m),t=dot(pos-r.start,m)/den;
            float3 h=homogeneous(mul(float4(r.start+r.dir*t,1),view).xyz);
            if(abs(den)<FACING||t<.05||h.z<.1||any(abs(h.xy/h.z*FULL-c-.5)>SCREENFOOT))continue;
        }
        good=n==uint4(0,1,2,3)?found[i]:good;n++;
    }
    return good;
}
// Refines the shared crossings for one pixel. Returns the virtual depth of the hit.
bool trace(int2 pixel,float depth,out float hitDepth,out float3 q,out int2 texel) {
    hitDepth=0;q=0;texel=0;
    float4 found=crossingMap[pixel>>1];
    [branch] if(found.x<=0)return false;
    Ray r;
    if(!begin(pixel,depth,r))return false;
    float inv=STRIDE/max(r.len,STRIDE);
    [loop] for(int candidate=0;candidate<4&&found[candidate]>0;candidate++) {
        int2 c;float s,along;
        if(!refine(r,found[candidate],inv,c,s))continue;
        bool hit=land(r,c,s,FOOT,along,q);
        [branch] if(!hit) {
            // The landing point lies on the ray's own screen line, so only neighbours the line passes at a matching depth can pass.
            uint open=0;
            [unroll] for(int j=0;j<12;j++) {
                int2 o=c+around[j];
                float2 u=(o+.5-WIDEFOOT-r.p0)*r.rdp,w=(o+.5+WIDEFOOT-r.p0)*r.rdp,lo2=min(u,w),hi2=max(u,w);
                float from=max(0,max(lo2.x,lo2.y)),to=min(1,min(hi2.x,hi2.y));
                float wa=r.iz.x+r.iz.y*from,wb=r.iz.x+r.iz.y*to,oz=raw(o),tol=max(.12,oz*.0155);
                if(from<=to&&min(wa,wb)*(oz-tol)<=1&&max(wa,wb)*(oz+tol)>=1)open|=1u<<j;
            }
            [loop] for(uint tries=0;tries<SURVIVORS&&open&&!hit;tries++) {
                int2 o=c+around[firstbitlow(open)];
                open&=open-1;
                hit=land(r,o,raw(o),WIDEFOOT,along,q);
                if(hit)c=o;
            }
        }
        if(hit&&halfDepth[c>>1]>=0){hitDepth=depth+along/r.unit;texel=c;return true;}
    }
    return false;
}
bool hitColour(float3 q,int2 texel,out float3 c) {
    float4 h=mul(float4(q,1),prevProjection);
    float2 uv=h.xy/h.w*float2(.5,-.5)+.5;
    c=0;
    // Surfaces the previous camera could not see take this frame's lit scene.
    bool seen=h.w>.1&&all(uv>=0)&&all(uv<1);
    if(!seen&&(any(texel<BORDER)||any(texel>=int2(FULL)-BORDER)))return false;
    c=clamp(seen?previous[int2(uv*HALF)]:lit[texel],0,100);
    return true;
}
// Virtual depth of a direct hit: where the mirrored ray crosses its stored screen position.
float directDepth(int2 pixel,float depth) {
    float4 d=directHits[pixel];
    if(d.w<=0||d.z<=-1)return 0;
    float3 v=rayUv((pixel+.5)/HALF);float len=length(v);
    float4 a=mul(float4(eyeFar.xyz+v*depth,1),prevProjection),b=mul(float4(v/len*float3(1,-1,1),0),prevProjection);
    float2 c=d.xy*float2(2,-2)+float2(-1,1),up=c*a.w-a.xy,down=b.xy-c*b.w;
    // The axis the ray travels along on screen is the well conditioned one.
    float2 move=abs(b.xy*a.w-a.xy*b.w)*float2(16,9);
    float t=move.x>move.y?up.x/down.x:up.y/down.y;
    return t>0&&t<700?depth+t/len:0;
}
// Colour of the reflected surface and its virtual depth. Without a hit the depth is that of the direct one, negated.
float4 seek(int2 pixel) {
    float4 hit=0;
    float depth=halfDepth[pixel];
    [branch] if(depth<0) {
        depth*=-eyeFar.w;
        float alpha=ssrMap[pixel].w;
        [branch] if(alpha<1&&fade(pixel)>saturate(alpha)) {
            float d;float3 q,c;int2 texel;
            bool ok=again(pixel,depth,d,q,texel);
            [branch] if(!ok)ok=trace(pixel,depth,d,q,texel);
            [branch] if(ok&&hitColour(q,texel,c))hit=float4(c,d);
        }
        [branch] if(hit.w==0)hit.w=-directDepth(pixel,depth);
    }
    return hit;
}
// rgb and blend weight for SrcAlpha/InvSrcAlpha over the cube map. This is the seed's exact blend.
float4 blended(int2 pixel,float4 hit) {
    float4 s=ssrMap[pixel];
    [branch] if(hit.w>0) {
        float a=saturate(s.w),w=fade(pixel)-a;
        s=float4((s.xyz*a+hit.xyz*w)/(a+w),a+w);
    }
    return s;
}
