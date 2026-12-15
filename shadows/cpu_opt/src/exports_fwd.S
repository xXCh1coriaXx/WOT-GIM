    .text
    .extern g_fwd_ptrs
    .extern resolve_version_export

.macro FWD_THUNK name, idx
    .globl proxy_fwd_\name
    .def proxy_fwd_\name; .scl 2; .type 32; .endef
    .p2align 4
proxy_fwd_\name:
    leaq g_fwd_ptrs(%rip), %rax
    movq (\idx * 8)(%rax), %rax
    testq %rax, %rax
    jnz 1f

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
    call resolve_version_export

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
    xorl %eax, %eax
    ret
.endm

FWD_THUNK GetFileVersionInfoA, 0
FWD_THUNK GetFileVersionInfoByHandle, 1
FWD_THUNK GetFileVersionInfoExA, 2
FWD_THUNK GetFileVersionInfoExW, 3
FWD_THUNK GetFileVersionInfoSizeA, 4
FWD_THUNK GetFileVersionInfoSizeExA, 5
FWD_THUNK GetFileVersionInfoSizeExW, 6
FWD_THUNK GetFileVersionInfoSizeW, 7
FWD_THUNK GetFileVersionInfoW, 8
FWD_THUNK VerFindFileA, 9
FWD_THUNK VerFindFileW, 10
FWD_THUNK VerInstallFileA, 11
FWD_THUNK VerInstallFileW, 12
FWD_THUNK VerLanguageNameA, 13
FWD_THUNK VerLanguageNameW, 14
FWD_THUNK VerQueryValueA, 15
FWD_THUNK VerQueryValueW, 16
