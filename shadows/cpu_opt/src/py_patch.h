#pragma once
#include <stdint.h>

// Patches the client's python27.dll in memory. Call only before Python has run: no other thread may be inside it.
// Both change nothing and return false unless the whole code section is the known, unmodified one.
// `py` is the module base. Call them together: the first patch changes the code the check covers.
struct PyPatchResult {
    bool known = false;  // the expected code, with every interpreter hook empty
    int refCalls = 0;    // removed calls of the empty reference count hooks
    bool cache = false;  // larger method cache in place
};
PyPatchResult PatchPython(uint8_t* py, bool refCalls, bool cache);
