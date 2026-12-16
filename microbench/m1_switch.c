/*
 * M1: cost of one switch-like primitive, in ns and TSC cycles per operation.
 *
 * Variants (CSV variant, param):
 *   call               0      call of an empty noinline function via a volatile pointer
 *   cas                0      one uncontended lock cmpxchg
 *   rand_call          0      one libc rand() (what policy 0 pays per decision)
 *   aco_private_stack  cmax   one coroutine switch round trip (main resumes co[i], which yields
 *                             straight back = 2 acosw context switches), round-robin over cmax
 *                             coroutines. Each coroutine owns a separate aco_share_stack_new(0)
 *                             (2 MB), exactly as coroutine_array_create/newCo do (one sstk per
 *                             coroutine index), so aco never copies a stack.
 *   aco_private_stack_fc  cmax (1|2)  the same round trip with the coroutine yielding through
 *                             full_ctx_yield (tinySTM/src/full_ctx.S, the file libstm links):
 *                             one save and one restore of PreSTM's context (656 bytes) more.
 *                             What SWITCH_STM_FULL_CTX adds to a switch.
 *   presto_ctx_switch  0      (only with MB_PRESTO: the Makefile could download PRESTO's jmp.S)
 *                             one round trip between two contexts with _set_jmp and _long_jmp of
 *                             Preemptive STM's released code = two of its transaction switches.
 *                             The reference of aco_private_stack_fc.
 *   aco_private_stack_depth / aco_shared_stack_depth   depth (0|4096|65536 bytes)
 *                             as above with 2 coroutines, each yielding from `depth` bytes of
 *                             live stack. "private": one stack each (no copy). "shared": both
 *                             coroutines on ONE aco_share_stack, so each switch saves/restores
 *                             `depth` bytes (libaco's stack-copy path; SwitchSTM does not use it).
 *   sched_yield        0      one sched_yield() syscall (nothing else runnable on the CPU)
 *   condvar_pingpong   0      one round trip A->B->A between two threads on two CPUs
 *                             (pthread mutex + condvar): two kernel wake-ups
 *   signal_self        0      pthread_kill(self, SIGUSR1) with a trivial handler: signal delivery
 *                             and sigreturn (the PRESTO-style preemption primitive)
 */
#include "mb_common.h"
#include <pthread.h>
#include <signal.h>
#include <string.h>
#include "aco.h"
#include "full_ctx.h"

static aco_t *main_co;

/* ---- call / cas / rand ---- */
static void nop_fn(void) { MB_COMPILER_BARRIER(); }
static void (*volatile fp)(void) = nop_fn;

static void bench_call(long n)
{
    for (long i = 0; i < n; i++)
        fp();
}

static volatile unsigned long cas_word;
static void bench_cas(long n)
{
    for (long i = 0; i < n; i++) {
        unsigned long e = cas_word;
        __atomic_compare_exchange_n(&cas_word, &e, e + 1, 0, __ATOMIC_SEQ_CST, __ATOMIC_SEQ_CST);
    }
}

static void bench_rand(long n)
{
    int s = 0;
    for (long i = 0; i < n; i++)
        s += rand();
    MB_SINK(s);
}

/* ---- libaco ---- */
static size_t co_depth;

static void __attribute__((noinline)) co_at_depth(size_t d)
{
    volatile char buf[d + 64];
    memset((void *)buf, 1, d + 64); /* make the frame real and its pages present */
    for (;;) {
        MB_SINK(buf[d]);
        aco_yield();
    }
}

static void co_body(void) { co_at_depth(co_depth); }

/* the yield of SWITCH_STM_FULL_CTX (stm_rollback); arg = this coroutine's context */
static void co_body_fc(void)
{
    full_ctx_t *ctx = aco_get_arg();
    for (;;)
        full_ctx_yield(ctx, aco_gtls_co, aco_gtls_co->main_co);
}

#define MAXCO 16
static aco_t *cos[MAXCO];
static full_ctx_t fcs[MAXCO];
static int ncos;

static void bench_resume(long n)
{
    int k = 0;
    for (long i = 0; i < n; i++) {
        aco_resume(cos[k]);
        if (++k == ncos)
            k = 0;
    }
}

/* shared == 0: one stack per coroutine; shared != 0: all coroutines on one stack.
 * fc != 0: the coroutines yield through full_ctx_yield. */
static void run_aco(const char *variant, long param, int count, int shared, size_t depth, int fc)
{
    co_depth = depth;
    ncos = count;
    aco_share_stack_t *sstk[MAXCO];
    for (int i = 0; i < count; i++) {
        sstk[i] = (shared && i) ? sstk[0] : aco_share_stack_new(0);
        cos[i] = aco_create(main_co, sstk[i], 0, fc ? co_body_fc : co_body, fc ? &fcs[i] : NULL);
    }
    mb_measure_emit("m1", variant, param, bench_resume);
    for (int i = 0; i < count; i++) {
        aco_destroy(cos[i]);
        if (!(shared && i))
            aco_share_stack_destroy(sstk[i]);
    }
}

/* ---- PRESTO's own context switch ---- */
#ifdef MB_PRESTO
/* PRESTO's context_switch(old, new), arch/ult.h: if (set_jmp(old) == 0) long_jmp(new, new->rax).
 * Its set_jmp macro pushes rdi before the call; full_ctx_t has the layout of its context. */
void presto_switch(full_ctx_t *old, full_ctx_t *new_);
__asm__(
    ".text\n"
    ".globl presto_switch\n"
    "presto_switch:\n"
    "    pushq %rsi\n"
    "    pushq %rdi\n"                 /* the slot the set_jmp macro pushes */
    "    movl $1, %eax\n"              /* saved rax: what _set_jmp returns when this context is resumed */
    "    call _set_jmp\n"
    "    addq $8, %rsp\n"
    "    popq %rdi\n"
    "    testq %rax, %rax\n"
    "    jnz 1f\n"
    "    movq (%rdi), %rsi\n"
    "    call _long_jmp\n"
    "1:  ret\n");

static full_ctx_t pmain, pother;
static char pstack[1 << 16] __attribute__((aligned(16)));

static void presto_other(void)
{
    for (;;)
        presto_switch(&pother, &pmain);
}

static void bench_presto(long n)
{
    for (long i = 0; i < n; i++)
        presto_switch(&pmain, &pother);
}

static void run_presto(void)
{
    __asm__ __volatile__("fxsave %0" : "=m"(pother.fx));   /* a valid image for the first fxrstor */
    pother.gpr[0] = 1;                                                   /* rax */
    /* rsp: 8 mod 16, so that after _long_jmp's pop and ret the entry is as after a call */
    pother.gpr[4] = (unsigned long long)(pstack + sizeof(pstack)) - 56;
    pother.rip = (unsigned long long)presto_other;
    pother.flags = 0x202;
    mb_measure_emit("m1", "presto_ctx_switch", 0, bench_presto);
}
#endif /* MB_PRESTO */

/* ---- kernel-level ---- */
static void bench_sched_yield(long n)
{
    for (long i = 0; i < n; i++)
        sched_yield();
}

static volatile sig_atomic_t sig_count;
static void on_sig(int s) { (void)s; sig_count++; }
static void bench_signal(long n)
{
    pthread_t self = pthread_self();
    for (long i = 0; i < n; i++)
        pthread_kill(self, SIGUSR1);
}

static pthread_mutex_t pp_mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t pp_cv = PTHREAD_COND_INITIALIZER;
static int pp_turn, pp_stop;

static void *pp_partner(void *arg)
{
    mb_pin((int)(long)arg);
    pthread_mutex_lock(&pp_mu);
    for (;;) {
        while (pp_turn != 1 && !pp_stop)
            pthread_cond_wait(&pp_cv, &pp_mu);
        if (pp_stop)
            break;
        pp_turn = 0;
        pthread_cond_signal(&pp_cv);
    }
    pthread_mutex_unlock(&pp_mu);
    return NULL;
}

static void bench_pingpong(long n)
{
    pthread_mutex_lock(&pp_mu);
    for (long i = 0; i < n; i++) {
        pp_turn = 1;
        pthread_cond_signal(&pp_cv);
        while (pp_turn != 0)
            pthread_cond_wait(&pp_cv, &pp_mu);
    }
    pthread_mutex_unlock(&pp_mu);
}

int main(void)
{
    mb_init();
    mb_measure_emit("m1", "call", 0, bench_call);
    mb_measure_emit("m1", "cas", 0, bench_cas);
    mb_measure_emit("m1", "rand_call", 0, bench_rand);

    aco_thread_init(NULL);
    main_co = aco_create(NULL, NULL, 0, NULL, NULL);
    static const int cmaxs[] = {1, 2, 5, 9, 16};
    for (unsigned i = 0; i < sizeof(cmaxs) / sizeof(cmaxs[0]); i++)
        run_aco("aco_private_stack", cmaxs[i], cmaxs[i], 0, 0, 0);
    for (int c = 1; c <= 2; c++)
        run_aco("aco_private_stack_fc", c, c, 0, 0, 1);
#ifdef MB_PRESTO
    run_presto();
#endif /* MB_PRESTO */
    static const size_t depths[] = {0, 4096, 65536};
    for (unsigned i = 0; i < 3; i++)
        run_aco("aco_private_stack_depth", (long)depths[i], 2, 0, depths[i], 0);
    for (unsigned i = 0; i < 3; i++)
        run_aco("aco_shared_stack_depth", (long)depths[i], 2, 1, depths[i], 0);

    mb_measure_emit("m1", "sched_yield", 0, bench_sched_yield);

    struct sigaction sa;
    memset(&sa, 0, sizeof(sa));
    sa.sa_handler = on_sig;
    sigaction(SIGUSR1, &sa, NULL);
    mb_measure_emit("m1", "signal_self", 0, bench_signal);

    int cpu2 = mb_env_int("MB_CPU2", mb_env_int("MB_CPU", 0) + 2);
    fprintf(stderr, "# condvar_pingpong partner cpu=%d\n", cpu2);
    pthread_t th;
    pthread_create(&th, NULL, pp_partner, (void *)(long)cpu2);
    mb_measure_emit("m1", "condvar_pingpong", 0, bench_pingpong);
    pthread_mutex_lock(&pp_mu);
    pp_stop = 1;
    pthread_cond_signal(&pp_cv);
    pthread_mutex_unlock(&pp_mu);
    pthread_join(th, NULL);
    return 0;
}
