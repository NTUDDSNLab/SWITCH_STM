/*
 * full_ctx_yield (tinySTM/src/full_ctx.S): the layout of full_ctx_t, what a yield stores, and
 * that every register is back when it returns.
 *
 * acosw is a stand-in here: it overwrites every general-purpose register but rsp, XMM0, XMM15
 * and the carry flag. fc_probe loads a pattern into the registers, sets the carry flag, yields
 * and stores what the registers hold afterwards.
 */
#include <stddef.h>
#include <stdio.h>
#include <string.h>
#include "full_ctx.h"

__asm__(
    ".text\n"
    ".globl acosw\n"
    "acosw:\n"
    "    movq $0xdead, %rax\n    movq %rax, %rcx\n    movq %rax, %rdx\n    movq %rax, %rbx\n"
    "    movq %rax, %rbp\n    movq %rax, %rsi\n    movq %rax, %rdi\n    movq %rax, %r8\n"
    "    movq %rax, %r9\n    movq %rax, %r10\n    movq %rax, %r11\n    movq %rax, %r12\n"
    "    movq %rax, %r13\n    movq %rax, %r14\n    movq %rax, %r15\n"
    "    pxor %xmm0, %xmm0\n    pxor %xmm15, %xmm15\n"
    "    clc\n"
    "    ret\n"
    ".globl fc_probe\n"
    "fc_probe:\n"                                  /* rdi = ctx, rsi = out[17] */
    "    pushq %rbx\n    pushq %rbp\n    pushq %r12\n    pushq %r13\n    pushq %r14\n    pushq %r15\n"
    "    subq $8, %rsp\n"
    "    movq %rsi, %r15\n"                        /* out: r15 is part of the pattern */
    "    movq $0x5555555555555555, %rax\n    movq %rax, %xmm0\n"
    "    movq $0x7777777777777777, %rax\n    movq %rax, %xmm15\n"
    "    movq $0xa0, %rax\n    movq $0xa1, %rcx\n    movq $0xa2, %rbx\n    movq $0xa3, %rbp\n"
    "    movq $0xa4, %r8\n    movq $0xa5, %r9\n    movq $0xa6, %r10\n    movq $0xa7, %r11\n"
    "    movq $0xa8, %r12\n    movq $0xa9, %r13\n    movq $0xaa, %r14\n"
    "    movq $0xab, %rsi\n    movq $0xac, %rdx\n"
    "    stc\n"
    "    call full_ctx_yield\n"
    "    pushfq\n    popq 0(%r15)\n"
    "    movq %rax, 8(%r15)\n    movq %rcx, 16(%r15)\n    movq %rbx, 24(%r15)\n    movq %rbp, 32(%r15)\n"
    "    movq %r8, 40(%r15)\n    movq %r9, 48(%r15)\n    movq %r10, 56(%r15)\n    movq %r11, 64(%r15)\n"
    "    movq %r12, 72(%r15)\n    movq %r13, 80(%r15)\n    movq %r14, 88(%r15)\n"
    "    movq %rsi, 96(%r15)\n    movq %rdx, 104(%r15)\n    movq %rdi, 112(%r15)\n"
    "    movq %xmm0, 120(%r15)\n    movq %xmm15, 128(%r15)\n"
    "    addq $8, %rsp\n"
    "    popq %r15\n    popq %r14\n    popq %r13\n    popq %r12\n    popq %rbp\n    popq %rbx\n"
    "    ret\n"
    ".section .note.GNU-stack,\"\",@progbits\n");

void fc_probe(full_ctx_t *ctx, unsigned long long *out);

static int fails;
#define CHECK(cond) do { if (!(cond)) { printf("FAIL %s\n", #cond); fails++; } } while (0)

int main(void)
{
  typedef unsigned long long u64;
  CHECK(sizeof(full_ctx_t) == 656);
  CHECK(_Alignof(full_ctx_t) == 16);
  CHECK(offsetof(full_ctx_t, rip) == 128);
  CHECK(offsetof(full_ctx_t, flags) == 136);
  CHECK(offsetof(full_ctx_t, fx) == 144);

  static full_ctx_t ctx;
  u64 out[17];
  fc_probe(&ctx, out);

  /* every register is back, the caller-saved ones and the carry flag included:
   * rax rcx rbx rbp r8 r9 r10 r11 r12 r13 r14 rsi rdx */
  static const u64 want[] = {0xa0, 0xa1, 0xa2, 0xa3, 0xa4, 0xa5, 0xa6, 0xa7, 0xa8, 0xa9, 0xaa, 0xab, 0xac};
  for (int i = 0; i < 13; i++)
    if (out[1 + i] != want[i]) {
      printf("FAIL register %d: %llx\n", i, out[1 + i]);
      fails++;
    }
  CHECK(out[0] & 1);
  CHECK(out[14] == (u64)&ctx);                        /* rdi */
  CHECK(out[15] == 0x5555555555555555ULL);            /* xmm0 */
  CHECK(out[16] == 0x7777777777777777ULL);            /* xmm15 */

  /* and the context holds them: rax rdx rcx rbx rsp rbp rsi rdi r8 .. r15, rip, flags, fxsave */
  CHECK(ctx.gpr[0] == 0xa0 && ctx.gpr[1] == 0xac && ctx.gpr[2] == 0xa1 && ctx.gpr[3] == 0xa2);
  CHECK(ctx.gpr[4] != 0 && ctx.gpr[5] == 0xa3 && ctx.gpr[6] == 0xab);
  CHECK(ctx.gpr[7] == (u64)&ctx);
  for (int i = 0; i < 7; i++)
    CHECK(ctx.gpr[8 + i] == 0xa4 + (u64)i);           /* r8 .. r14 */
  CHECK(ctx.gpr[15] == (u64)out);
  CHECK(ctx.rip != 0);
  CHECK(ctx.flags & 1);
  u64 x0, x15;
  memcpy(&x0, ctx.fx + 160, 8);                       /* XMM0 in an fxsave image */
  memcpy(&x15, ctx.fx + 160 + 15 * 16, 8);
  CHECK(x0 == 0x5555555555555555ULL && x15 == 0x7777777777777777ULL);

  if (fails)
    return 1;
  printf("PASS full_ctx_yield\n");
  return 0;
}
