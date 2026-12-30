// Draws only the 32x32 blocks that hold a marked tile instead of the whole screen. Replay contact shadows, RTX 2070:
// 13 % less GPU time for the pass on average, 1 % on the heaviest close-up, the same picture (docs/findings/gpu).
#define REPLAY_BLOCKS
#include "../main/own_tank_sss.hlsl"
