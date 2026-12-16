/*
 * File: full_ctx.S
 * Description: full_ctx_yield(ctx, from, to), see full_ctx.h. x86-64, System V.
 *
 * Every register loaded after acosw returns holds the value it had on entry (acosw has already
 * put the callee-saved ones and rsp back), so this is a full restore that changes nothing.
 */
#ifndef __x86_64__
# error "full_ctx.S is x86-64 only"
#endif
    .text
    .globl full_ctx_yield
    .type full_ctx_yield, @function
full_ctx_yield:                     /* rdi = ctx, rsi = from, rdx = to */
    movq %rax,   0(%rdi)
    movq %rdx,   8(%rdi)
    movq %rcx,  16(%rdi)
    movq %rbx,  24(%rdi)
    movq %rsp,  32(%rdi)
    movq %rbp,  40(%rdi)
    movq %rsi,  48(%rdi)
    movq %rdi,  56(%rdi)
    movq %r8,   64(%rdi)
    movq %r9,   72(%rdi)
    movq %r10,  80(%rdi)
    movq %r11,  88(%rdi)
    movq %r12,  96(%rdi)
    movq %r13, 104(%rdi)
    movq %r14, 112(%rdi)
    movq %r15, 120(%rdi)
    movq (%rsp), %rax               /* return address */
    movq %rax, 128(%rdi)
    pushfq
    popq 136(%rdi)
    fxsave 144(%rdi)

    pushq %rdi                      /* ctx waits on this coroutine's stack; aligns rsp for the call */
    movq %rsi, %rdi
    movq %rdx, %rsi
    call acosw@PLT
    popq %rax                       /* ctx */

    fxrstor 144(%rax)
    pushq 136(%rax)
    popfq
    movq   8(%rax), %rdx
    movq  16(%rax), %rcx
    movq  24(%rax), %rbx
    movq  32(%rax), %rsp            /* the value it already has: this coroutine's stack */
    movq  40(%rax), %rbp
    movq  48(%rax), %rsi
    movq  56(%rax), %rdi
    movq  64(%rax), %r8
    movq  72(%rax), %r9
    movq  80(%rax), %r10
    movq  88(%rax), %r11
    movq  96(%rax), %r12
    movq 104(%rax), %r13
    movq 112(%rax), %r14
    movq 120(%rax), %r15
    movq   0(%rax), %rax
    ret
    .size full_ctx_yield, .-full_ctx_yield
    .section .note.GNU-stack,"",@progbits
