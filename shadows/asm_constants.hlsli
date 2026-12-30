// Shared physical constants for the soft scenery shadow filter (asm_soft.hlsl and AMD proxy shader).
// Inlined by shadows/asm_kernel.py and shadows/proxy/build_proxy.py so D3DCompile needs no include path.
#ifndef NEAR_SOFTNESS
#define NEAR_SOFTNESS 0.5      // share of the sun's real penumbra close to the caster
#endif
#ifndef FAR_SOFTNESS
#define FAR_SOFTNESS 1.0       // and SOFTNESS_RAMP metres or more behind it
#endif
#define SOFTNESS_RAMP 60.0
#define SUN_RADIUS 0.00465     // tangent of the sun's angular radius
#define DEPTH_RANGE 6000.0     // metres in one unit of shadow depth
#define FINEST_TEXEL (2.5 / 240.0)
#define CONTACT_GAP 0.35       // blockers nearer than this (metres) are the surface itself
#define MAX_SLOPE 3.0          // steepest receiver the wide filter follows
#define SMALL_RADIUS 1.5       // texels reached by the 4x4 filter, the sharpest one
#ifndef CERTAIN
#define CERTAIN 1.5            // blocker weight that gives the full blur; less fades in
#endif
#define LARGE_RADIUS 3.25      // and by the 8x8 one
#ifndef LEVEL_EASE
#define LEVEL_EASE 0.6         // share of a quadtree level spent fading to the next
#endif
#define TILE_TEXELS 256.0      // stock texels per atlas tile
