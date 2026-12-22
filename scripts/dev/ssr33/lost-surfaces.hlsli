// Keep only disappearing observations. Slots contain no map or reference data.
struct Lost {
    float3 pos;
    uint stamp;
    float3 n;
    uint hdr;
};
RWStructuredBuffer<Lost> lost : register(u0);
RWStructuredBuffer<uint> hiddenWinners : register(u7);

bool obscured(float3 p) {
    float2 uv;float z;
    if(!project(cur,p,uv,z))return z>.1;
    uint2 xy=uint2(uv*float2(SW,SH));
    Observation o=newNative[xy.y*SW+xy.x];
    return o.valid && o.depth>.1 && o.depth<z-max(.2,.015*z);
}
[numthreads(256,1,1)]
void choose(uint i:SV_DispatchThreadID) {
    if(mode==3 || !history.x || !waterPlane.y || i>=SN)return;
    Observation o=oldNative[i];
    if(!o.valid)return;
    float3 p=position(i,false);
    if(p.y<=waterPlane.x || !obscured(p))return;
    float2 uv;float z;
    if(!project(older,p,uv,z))return;
    uint2 xy=uint2(uv*float2(SW,SH));
    Observation proof=olderNative[xy.y*SW+xy.x];
    if(!proof.valid || abs(proof.depth-z)>max(.1,.005*z))return;
    if(ageLimit<=2) {
        float3 a=normal(o.normal),b=normal(proof.normal);
        if(dot(a,a)<.5 || dot(b,b)<.5 || dot(normalize(a),normalize(b))<.9)return;
        float3 c=radiance(o.hdr),d=radiance(proof.hdr);
        if(any(abs(c-d)>.12+.2*max(c,d)))return;
    }
    uint key=(i*2654435761u+frame*2246822519u)&2097151;
    InterlockedMin(winners[key],i);
}
[numthreads(256,1,1)]
void update(uint i:SV_DispatchThreadID) {
    if(i>=2097152 || mode==3)return;
    uint idx=winners[i];
    if(idx==0xffffffff)return;
    Lost item;
    if(!surface(idx,false,item.pos,item.n))return;
    item.hdr=oldNative[idx].hdr;
    item.stamp=frame-1;
    // Eight high bits encode adjacent native texels, ordered in raster
    // order skipping the center. A missing neighbor never contributes.
    if(history.w==2 && idx%SW>0 && idx%SW<SW-1 && idx>=SW && idx<SN-SW) {
        float3 c=radiance(item.hdr);
        [loop] for(int k=0;k<9;k++) {
            if(k==4)continue;
            uint j=idx+(k/3-1)*SW+(k%3-1);
            Observation adj=oldNative[j];
            if(!adj.valid || abs(adj.depth-oldNative[idx].depth)>max(.1,.005*adj.depth))continue;
            float3 p=position(j,false);
            if(abs(dot(item.n,p-item.pos))>max(.01,.0002*adj.depth))continue;
            if(any(abs(c-radiance(adj.hdr))>.08+.15*c))continue;
            float2 uv;float z;
            if(!project(older,p,uv,z))continue;
            uint2 xy=uint2(uv*float2(SW,SH));
            Observation proof=olderNative[xy.y*SW+xy.x];
            if(!proof.valid || abs(proof.depth-z)>max(.1,.005*z))continue;
            if(ageLimit<=2) {
                float3 a=normal(adj.normal),b=normal(proof.normal);
                if(dot(a,a)<.5 || dot(b,b)<.5 || dot(normalize(a),normalize(b))<.9 ||
                   abs(dot(normalize(a),item.n))<.8 || any(abs(c-radiance(proof.hdr))>.12+.2*c))continue;
            }
            item.stamp|=1u<<(24+k-(k>4?1:0));
        }
    }
    lost[i]=item;
}
bool hiddenHit(uint i,Lost item,out float depth) {
    depth=0;
    float4 r=receiver[i],h=hits[i];
    if(r.w>=0 || resolved[i].w>=1 || (h.z<0 && h.z>-.9998 && h.w>.01))return false;
    float3 v=ray(cur,uint2(i%W,i/W));
    if(1-saturate((saturate(-normalize(v).y)-.7)*10)<=resolved[i].w)return false;
    float3 start=cur.eyeFar.xyz-v*r.w;
    float3 dir=reflect(normalize(v),float3(0,1,0));
    float den=dot(dir,item.n);
    if(den>=-.03)return false;
    float t=dot(item.pos-start,item.n)/den;
    if(t<.05 || t>700)return false;
    float3 q=start+t*dir;
    Camera view=views[item.stamp%32];
    float2 center,uv;float z,d;
    if(!project(view,item.pos,center,z) || !project(view,q,uv,d))return false;
    int2 offset=int2(round((uv-center)*float2(SW,SH)));
    if(any(abs(offset)>1) || abs(z-d)>max(.12,z*.015))return false;
    int k=(offset.y+1)*3+offset.x+1;
    if(k!=4 && !(item.stamp & (1u<<(24+k-(k>4?1:0)))))return false;
    if(!obscured(q))return false;
    depth=-r.w+t/length(v);
    return true;
}
[numthreads(256,1,1)]
void compact(uint slot:SV_DispatchThreadID) {
    if(mode==3 || !waterPlane.y || slot>=2097152)return;
    Lost item=lost[slot];
    uint stamp=item.stamp&0xffffff;
    if(!stamp)return;
    uint age=frame-stamp;
    if(age>ageLimit) {
        float2 uv;float z;
        if(history.w!=1 || age>6 || project(cur,item.pos,uv,z)) {
            lost[slot].stamp=0;
            return;
        }
    }
    // Invalidate even on a single contradictory observation.
    if(!obscured(item.pos)){lost[slot].stamp=0;return;}
    float3 p=item.pos;p.y=2*waterPlane.x-p.y;
    float2 uv;float z;
    if(!project(cur,p,uv,z))return;
    int2 base=int2(uv*float2(W,H));
    [loop] for(int y=max(base.y-2,0);y<=min(base.y+2,H-1);y++) {
        [loop] for(int x=max(base.x-2,0);x<=min(base.x+2,W-1);x++) {
            uint i=y*W+x;
            if(reflected[i].w>0)continue;
            float depth;
            if(!hiddenHit(i,item,depth))continue;
            uint key=uint(clamp(log2(max(.1,depth))*120+440,0,2046));
            InterlockedMin(hiddenWinners[i],(key<<21)|slot);
        }
    }
}

StructuredBuffer<float4> priorHit : register(t5);

// Reproject a virtual hit, never a water receiver. A missing history sample
// can lower confidence but cannot create a reflection or move a hit.
float temporalWeight(uint i,inout float3 rgb,float depth) {
    float3 virtualPoint=cur.eyeFar.xyz+ray(cur,uint2(i%W,i/W))*depth;
    float2 uv;float z;
    if(!project(src,virtualPoint,uv,z))return .45;
    int2 cell=int2(uv*float2(W,H));
    float support=.45;
    [unroll] for(int j=0;j<5;j++) {
        int2 off=int2(j==1?1:j==2?-1:0,j==3?1:j==4?-1:0);
        int2 xy=cell+off;
        if(any(xy<0) || xy.x>=W || xy.y>=H)continue;
        float4 old=priorHit[xy.y*W+xy.x];
        if(old.w<=0 || abs(old.w-z)>max(.15,z*.01))continue;
        if(any(abs(old.xyz-rgb)>.2+.3*max(old.xyz,rgb)))continue;
        if(j==0) {
            rgb=lerp(rgb,old.xyz,.35);
            return 1;
        }
        support=.75;
    }
    return support;
}
