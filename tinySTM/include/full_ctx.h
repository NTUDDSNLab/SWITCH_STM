/*
 * File: full_ctx.h
 * Description: A coroutine yield that also saves and restores the CPU context Preemptive STM
 *              saves at a transaction switch (SWITCH_STM_FULL_CTX).
 *
 * full_ctx_t has the layout of exec_context_t in PreSTM's released code, github.com/HPDCS/PRESTO
 * (commit 6ebd1bce512702b793a4b0a2019a11b72cccf108, PRESTO_SERVER/TPCC/TpccServer/arch/jmp.h):
 * sixteen general-purpose registers, rip, the flags and an fxsave image, 656 bytes. The code
 * is ours (full_ctx.S); nothing of PRESTO is copied.
 */
#ifndef _FULL_CTX_H_
#define _FULL_CTX_H_

#ifndef __x86_64__
# error "full_ctx.h is x86-64 only"
#endif

#include "aco.h"

typedef struct full_ctx {
  unsigned long long gpr[16];   /* rax rdx rcx rbx rsp rbp rsi rdi r8 .. r15 */
  unsigned long long rip;
  unsigned long long flags;
  unsigned char fx[512] __attribute__((aligned(16)));   /* fxsave image */
} full_ctx_t;

/* Store the full context in ctx, switch with libaco's acosw(from, to), and when this coroutine
 * is resumed load the full context from ctx: one save and one restore per switch, as one
 * _set_jmp and one _long_jmp in PreSTM. */
void full_ctx_yield(full_ctx_t *ctx, aco_t *from, aco_t *to);

#endif /* _FULL_CTX_H_ */
