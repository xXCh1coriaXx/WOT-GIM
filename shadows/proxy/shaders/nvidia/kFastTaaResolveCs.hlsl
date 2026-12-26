// Reads the frame's constants from a constant buffer: 6% faster on an RTX 2070, same picture. No gain on an RX 9070 XT.
#define FRAME_IN_CONSTANT_BUFFER
#include "../main/fast_taa.hlsl"
