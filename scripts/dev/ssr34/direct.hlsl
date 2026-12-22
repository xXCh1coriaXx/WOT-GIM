#define SSR34_DIRECT 1
#define SSR34_MOTION 1
#define SSR34_SELECT 1
#define MOTION_POLICY 0
#define PROJECT_THREADS 64
#include "../ssr33/native-patch.hlsl"

// A source centered in a 16x16 tile can touch at most the eight adjacent
// tiles because the existing footprint is clamped to 12 pixels per side.
[numthreads(16,1,1)]
void expandTiles(uint2 xy:SV_DispatchThreadID) {
    uint occupied=0;
    [unroll] for(int dy=-1;dy<=1;dy++)
        [unroll] for(int dx=-1;dx<=1;dx++){
            int2 q=clamp(int2(xy)+int2(dx,dy),int2(0,0),int2(79,44));
            occupied|=demand[q.y*80+q.x];
        }
    demand[3600+xy.y*80+xy.x]=occupied;
}
