// Reads the frame's constants from a constant buffer: 4% faster on an RTX 2070 with the copy that needs, same picture. No gain on an RX 9070 XT.
#define FRAME_IN_CONSTANT_BUFFER
#include "../main/fast_taa.hlsl"
