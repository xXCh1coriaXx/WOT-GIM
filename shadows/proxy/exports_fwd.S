    .text
    .extern g_fwd_ptrs
    .extern resolve_d3d11_export

.macro FWD_THUNK name, idx
    .globl proxy_fwd_\name
    .def proxy_fwd_\name; .scl 2; .type 32; .endef
    .p2align 4
proxy_fwd_\name:
    leaq g_fwd_ptrs(%rip), %rax
    movq (\idx * 8)(%rax), %rax
    testq %rax, %rax
    jnz 1f

    /* Slow path: entry rsp % 16 == 8. Allocate 136 bytes -> rsp % 16 == 0.
       [0..31]   : 32B shadow space for resolve_d3d11_export
       [32..63]  : saved rcx, rdx, r8, r9
       [64..127] : saved xmm0..xmm3
    */
    subq $136, %rsp
    movq %rcx, 32(%rsp)
    movq %rdx, 40(%rsp)
    movq %r8,  48(%rsp)
    movq %r9,  56(%rsp)
    movdqu %xmm0, 64(%rsp)
    movdqu %xmm1, 80(%rsp)
    movdqu %xmm2, 96(%rsp)
    movdqu %xmm3, 112(%rsp)

    movl $\idx, %ecx
    call resolve_d3d11_export

    movdqu 112(%rsp), %xmm3
    movdqu 96(%rsp),  %xmm2
    movdqu 80(%rsp),  %xmm1
    movdqu 64(%rsp),  %xmm0
    movq 56(%rsp), %r9
    movq 48(%rsp), %r8
    movq 40(%rsp), %rdx
    movq 32(%rsp), %rcx
    addq $136, %rsp

1:
    testq %rax, %rax
    jz 2f
    jmp *%rax
2:
    movl $0x80004001, %eax    # E_NOTIMPL (unresolved export)
    ret
.endm

FWD_THUNK D3D11CreateDeviceForD3D12, 0
FWD_THUNK D3DKMTCloseAdapter, 1
FWD_THUNK D3DKMTDestroyAllocation, 2
FWD_THUNK D3DKMTDestroyContext, 3
FWD_THUNK D3DKMTDestroyDevice, 4
FWD_THUNK D3DKMTDestroySynchronizationObject, 5
FWD_THUNK D3DKMTPresent, 6
FWD_THUNK D3DKMTQueryAdapterInfo, 7
FWD_THUNK D3DKMTSetDisplayPrivateDriverFormat, 8
FWD_THUNK D3DKMTSignalSynchronizationObject, 9
FWD_THUNK D3DKMTUnlock, 10
FWD_THUNK D3DKMTWaitForSynchronizationObject, 11
FWD_THUNK EnableFeatureLevelUpgrade, 12
FWD_THUNK OpenAdapter10, 13
FWD_THUNK OpenAdapter10_2, 14
FWD_THUNK CreateDirect3D11DeviceFromDXGIDevice, 15
FWD_THUNK CreateDirect3D11SurfaceFromDXGISurface, 16
FWD_THUNK D3D11CoreCreateDevice, 17
FWD_THUNK D3D11CoreCreateLayeredDevice, 18
FWD_THUNK D3D11CoreGetLayeredDeviceSize, 19
FWD_THUNK D3D11CoreRegisterLayers, 20
FWD_THUNK D3D11On12CreateDevice, 21
FWD_THUNK D3DKMTCreateAllocation, 22
FWD_THUNK D3DKMTCreateContext, 23
FWD_THUNK D3DKMTCreateDevice, 24
FWD_THUNK D3DKMTCreateSynchronizationObject, 25
FWD_THUNK D3DKMTEscape, 26
FWD_THUNK D3DKMTGetContextSchedulingPriority, 27
FWD_THUNK D3DKMTGetDeviceState, 28
FWD_THUNK D3DKMTGetDisplayModeList, 29
FWD_THUNK D3DKMTGetMultisampleMethodList, 30
FWD_THUNK D3DKMTGetRuntimeData, 31
FWD_THUNK D3DKMTGetSharedPrimaryHandle, 32
FWD_THUNK D3DKMTLock, 33
FWD_THUNK D3DKMTOpenAdapterFromHdc, 34
FWD_THUNK D3DKMTOpenResource, 35
FWD_THUNK D3DKMTQueryAllocationResidency, 36
FWD_THUNK D3DKMTQueryResourceInfo, 37
FWD_THUNK D3DKMTRender, 38
FWD_THUNK D3DKMTSetAllocationPriority, 39
FWD_THUNK D3DKMTSetContextSchedulingPriority, 40
FWD_THUNK D3DKMTSetDisplayMode, 41
FWD_THUNK D3DKMTSetGammaRamp, 42
FWD_THUNK D3DKMTSetVidPnSourceOwner, 43
FWD_THUNK D3DKMTWaitForVerticalBlankEvent, 44
FWD_THUNK D3DPerformance_BeginEvent, 45
FWD_THUNK D3DPerformance_EndEvent, 46
FWD_THUNK D3DPerformance_GetStatus, 47
FWD_THUNK D3DPerformance_SetMarker, 48
