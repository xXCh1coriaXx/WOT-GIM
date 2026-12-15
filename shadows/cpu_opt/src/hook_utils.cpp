#include "hook_utils.h"
#include <string.h>

bool HookModuleIAT(HMODULE mod, const char* targetDll, const char* funcName, void* hookFunc, void** outOrig) {
    if (!mod || !targetDll || !funcName || !hookFunc) return false;
    auto* base = reinterpret_cast<uint8_t*>(mod);
    auto* dos = reinterpret_cast<IMAGE_DOS_HEADER*>(base);
    if (dos->e_magic != IMAGE_DOS_SIGNATURE) return false;
    auto* nt = reinterpret_cast<IMAGE_NT_HEADERS64*>(base + dos->e_lfanew);
    if (nt->Signature != IMAGE_NT_SIGNATURE) return false;

    const IMAGE_DATA_DIRECTORY& dir = nt->OptionalHeader.DataDirectory[IMAGE_DIRECTORY_ENTRY_IMPORT];
    if (dir.VirtualAddress == 0 || dir.Size == 0) return false;

    auto* imp = reinterpret_cast<IMAGE_IMPORT_DESCRIPTOR*>(base + dir.VirtualAddress);
    for (; imp->Name != 0; ++imp) {
        const char* dll = reinterpret_cast<const char*>(base + imp->Name);
        if (_stricmp(dll, targetDll) != 0) continue;

        auto* origThunk = reinterpret_cast<IMAGE_THUNK_DATA64*>(
            base + (imp->OriginalFirstThunk ? imp->OriginalFirstThunk : imp->FirstThunk));
        auto* iatThunk = reinterpret_cast<IMAGE_THUNK_DATA64*>(base + imp->FirstThunk);

        for (; origThunk->u1.AddressOfData != 0; ++origThunk, ++iatThunk) {
            if (IMAGE_SNAP_BY_ORDINAL64(origThunk->u1.Ordinal)) continue;
            auto* byName = reinterpret_cast<IMAGE_IMPORT_BY_NAME*>(base + origThunk->u1.AddressOfData);
            if (strcmp(byName->Name, funcName) != 0) continue;

            DWORD oldProt = 0;
            if (!VirtualProtect(&iatThunk->u1.Function, sizeof(ULONGLONG), PAGE_READWRITE, &oldProt)) {
                return false;
            }
            if (outOrig) *outOrig = reinterpret_cast<void*>(iatThunk->u1.Function);
            iatThunk->u1.Function = reinterpret_cast<ULONGLONG>(hookFunc);
            VirtualProtect(&iatThunk->u1.Function, sizeof(ULONGLONG), oldProt, &oldProt);
            return true;
        }
    }
    return false;
}

bool HookVtableSlot(void* obj, size_t slotIdx, void* hookFunc, void** outOrig) {
    if (!obj || !hookFunc) return false;
    void** vtable = *reinterpret_cast<void***>(obj);
    if (!vtable) return false;
    if (vtable[slotIdx] == hookFunc) return true;

    DWORD oldProt = 0;
    if (!VirtualProtect(&vtable[slotIdx], sizeof(void*), PAGE_READWRITE, &oldProt)) {
        return false;
    }
    if (outOrig) *outOrig = vtable[slotIdx];
    vtable[slotIdx] = hookFunc;
    VirtualProtect(&vtable[slotIdx], sizeof(void*), oldProt, &oldProt);
    return true;
}

bool PatchMemoryBytes(void* addr, const void* expected, const void* replacement, size_t len) {
    if (!addr || !replacement || len == 0) return false;
    if (expected && memcmp(addr, expected, len) != 0) {
        return false;
    }
    DWORD oldProt = 0;
    if (!VirtualProtect(addr, len, PAGE_EXECUTE_READWRITE, &oldProt)) {
        return false;
    }
    memcpy(addr, replacement, len);
    VirtualProtect(addr, len, oldProt, &oldProt);
    FlushInstructionCache(GetCurrentProcess(), addr, len);
    return true;
}

bool InstallDetour64(void* target, void* detour, size_t stolenLen, void** outTrampoline) {
    if (!target || !detour || stolenLen < 14 || !outTrampoline) return false;

    // Allocate executable trampoline near or anywhere in 64-bit space (uses abs jmp)
    uint8_t* tramp = static_cast<uint8_t*>(
        VirtualAlloc(nullptr, stolenLen + 14, MEM_COMMIT | MEM_RESERVE, PAGE_EXECUTE_READWRITE));
    if (!tramp) return false;

    memcpy(tramp, target, stolenLen);
    // Append FF 25 00 00 00 00 <addr64> back to target + stolenLen
    tramp[stolenLen + 0] = 0xFF;
    tramp[stolenLen + 1] = 0x25;
    *reinterpret_cast<uint32_t*>(tramp + stolenLen + 2) = 0;
    *reinterpret_cast<uint64_t*>(tramp + stolenLen + 6) = reinterpret_cast<uint64_t>(target) + stolenLen;

    uint8_t jmp[14];
    jmp[0] = 0xFF;
    jmp[1] = 0x25;
    *reinterpret_cast<uint32_t*>(jmp + 2) = 0;
    *reinterpret_cast<uint64_t*>(jmp + 6) = reinterpret_cast<uint64_t>(detour);

    DWORD oldProt = 0;
    if (!VirtualProtect(target, stolenLen, PAGE_EXECUTE_READWRITE, &oldProt)) {
        VirtualFree(tramp, 0, MEM_RELEASE);
        return false;
    }
    memcpy(target, jmp, 14);
    for (size_t i = 14; i < stolenLen; ++i) {
        static_cast<uint8_t*>(target)[i] = 0x90;
    }
    VirtualProtect(target, stolenLen, oldProt, &oldProt);
    FlushInstructionCache(GetCurrentProcess(), target, stolenLen);
    FlushInstructionCache(GetCurrentProcess(), tramp, stolenLen + 14);

    *outTrampoline = tramp;
    return true;
}
