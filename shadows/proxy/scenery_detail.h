#pragma once

#include <stdint.h>

// "Sharper building shadows": scenery shadow detail that falls off more slowly with distance.
// In-memory edits to the BW::ASM setup of WorldOfTanks.exe (docs/findings/asm/):
// the highest Shadow Quality preset gets a 640 m near index (grid 32, sharp out to 310 m) and a
// third distant level, the near/distant split rings widen, the tile atlas grows to 16384x12288
// (3072 tiles) and the near rings stop doubling with the camera value. All or nothing: every site
// must hold stock or already-patched bytes before anything is written. The larger index is updated by this DLL:
// same bytes as the engine's own build and upload, but only what changed since the previous frame is written.
namespace scenery_detail {

// Check: Stock (something to write), AlreadyApplied or Mismatch. Apply: Applied, AlreadyApplied,
// Mismatch (nothing written) or ProtectFailed (nothing written).
enum class Result { Stock, Applied, AlreadyApplied, Mismatch, ProtectFailed };

// base = the loaded image of WorldOfTanks.exe.
Result Check(const uint8_t* base);
Result Apply(uint8_t* base);

// Index uploads so far, by how much was copied.
struct Counters {
    uint32_t full, partial, skipped;
};
const Counters& UploadCounters();

}  // namespace scenery_detail
