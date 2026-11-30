/*
 * M3: cost of the predicted-conflict check and of the pred-set copy.
 *
 * Replicates two loops of tinySTM/src/stm_internal.h (current lines):
 *   check: the "unswitchable" test in int_stm_prepare, lines 1357-1382 (SWITCH_STM, inside
 *          #if SCHEDULE_POLICY < 4, lines 1352-1412): scan pred_r_set, and if no entry is
 *          write-locked scan pred_w_set. The Shrink check at lines 1288-1340 has the same
 *          shape. Both loops are `for (i = nb; i > 0; i--, p++) if (LOCK_GET_WRITE(
 *          ATOMIC_LOAD(p->lock))) ...`.
 *   copy : the write-set -> pred_w_set copy in stm_rollback, lines 1448-1470
 *          (`w_pred->lock = w->lock` over w_set.entries; the xrealloc is not timed: it only
 *          happens when the write set grows).
 * Replicated, not included (stm_internal.h needs the whole libstm configuration): pred_entry_t
 * (lines 318-326), w_entry_t (lines 364-383; one cache line, as CM_SUICIDE), LOCK_GET_WRITE with
 * WRITE_MASK 0x01 (lines 225-239, CM != CM_MODULAR) and ATOMIC_LOAD as a plain volatile load
 * (atomic.h line 91, the non-SAFE libatomic_ops variant; identical code on x86).
 *
 * Variants: check_hot, check_cold, copy_hot, copy_cold; param N.
 *   check_*: pred_r_set and pred_w_set hold N entries each, no lock is write-locked (the full
 *            no-conflict scan, 2N lock loads). One op = one complete check.
 *   copy_* : N write-set entries are copied into pred_w_set. One op = one complete copy.
 *   hot : same arrays every iteration (cache-resident). Lock pointers are consecutive words.
 *   cold: the lock words are at random indices of an 8 MB array of stm_word_t, and a 64 MB
 *         sweep (read-modify-write, one word per cache line) precedes every timed call, so the
 *         sets and locks come from L3/DRAM. Only the call is timed; 2560/N calls per repetition,
 *         clamped to [5, 40].
 * N in {1, 4, 16, 64, 256, 1024, 4096} (spec §6 E5).
 */
#include "mb_common.h"

typedef uintptr_t stm_word_t;
#define WRITE_MASK 0x01
#define LOCK_GET_WRITE(l) ((l) & WRITE_MASK)
#define ATOMIC_LOAD(a) (*((volatile stm_word_t *)(a)))
#define CACHELINE_SIZE 64

typedef struct pred_entry {
    volatile stm_word_t *lock;
} pred_entry_t;

typedef struct w_entry {
    union {
        struct {
            volatile stm_word_t *addr;
            stm_word_t value;
            stm_word_t mask;
            stm_word_t version;
            volatile stm_word_t *lock;
            union {
                struct w_entry *next;
                stm_word_t no_drop;
            };
        };
        char padding[CACHELINE_SIZE];
    };
} w_entry_t;

#define LOCK_WORDS ((8u << 20) / sizeof(stm_word_t))
#define FLUSH_BYTES (64u << 20)
#define MAXN 4096

static volatile stm_word_t *locks;
static pred_entry_t *pred_r, *pred_w;
static w_entry_t *wset;
static unsigned nb;
static unsigned long chk_unswitchable;

static void __attribute__((noinline)) do_check(void)
{
    int unswitchable = 0;
    if (nb != 0) {
        pred_entry_t *r_pred = pred_r;
        for (int i = nb; i > 0; i--, r_pred++) {
            if (LOCK_GET_WRITE(ATOMIC_LOAD(r_pred->lock))) {
                unswitchable = 1;
                break;
            }
        }
    }
    if (unswitchable == 0) {
        if (nb != 0) {
            pred_entry_t *w_pred = pred_w;
            for (int i = nb; i > 0; i--, w_pred++) {
                if (LOCK_GET_WRITE(ATOMIC_LOAD(w_pred->lock))) {
                    unswitchable = 1;
                    break;
                }
            }
        }
    }
    chk_unswitchable += unswitchable;
}

static void __attribute__((noinline)) do_copy(void)
{
    pred_entry_t *w_pred = pred_w;
    w_entry_t *w = wset;
    for (unsigned i = 0; i < nb; i++, w_pred++, w++)
        w_pred->lock = w->lock;
}

static void hot_check(long n)
{
    for (long i = 0; i < n; i++) {
        do_check();
        MB_COMPILER_BARRIER();
    }
}

static void hot_copy(long n)
{
    for (long i = 0; i < n; i++) {
        do_copy();
        MB_COMPILER_BARRIER();
    }
}

static uint32_t rs = 88172645u;
static uint32_t xr(void)
{
    rs ^= rs << 13;
    rs ^= rs >> 17;
    rs ^= rs << 5;
    return rs;
}

static void setup(unsigned n, int cold)
{
    nb = n;
    for (unsigned i = 0; i < n; i++) {
        /* lock words are even (0): never write-locked */
        unsigned ri = cold ? xr() % LOCK_WORDS : i;
        unsigned wi = cold ? xr() % LOCK_WORDS : n + i;
        pred_r[i].lock = &locks[ri];
        pred_w[i].lock = &locks[wi];
        memset(&wset[i], 0, sizeof wset[i]);
        wset[i].lock = &locks[wi];
    }
}

static volatile unsigned long flush_sink;
static unsigned char *flush_buf;
static void flush(void)
{
    unsigned long s = 0;
    for (size_t i = 0; i < FLUSH_BYTES; i += 64) {
        flush_buf[i]++;
        s += flush_buf[i];
    }
    flush_sink = s;
}

static void emit_hot(const char *name, unsigned n, mb_fn fn)
{
    setup(n, 0);
    mb_measure_emit("m3", name, n, fn);
}

static void emit_cold(const char *name, unsigned n, void (*op)(void))
{
    setup(n, 1);
    /* more calls per repetition for small N: 2560/N, at least 5, at most 40 (each call is
     * preceded by a 64 MB sweep, so N = 1 would otherwise take 2560 sweeps per repetition) */
    int K = 2560 / (int)n;
    K = K < 5 ? 5 : (K > 40 ? 40 : K);
    int reps = mb_reps();
    double *s = (double *)malloc(sizeof(double) * reps);
    for (int r = -1; r < reps; r++) { /* r == -1 is a warm-up */
        uint64_t cyc = 0;
        for (int k = 0; k < K; k++) {
            flush();
            uint64_t t0 = mb_tsc_begin();
            op();
            cyc += mb_tsc_end() - t0;
        }
        if (r >= 0)
            s[r] = (double)cyc / K;
    }
    mb_emit("m3", name, n, s, reps);
    free(s);
}

int main(void)
{
    mb_init();
    locks = (volatile stm_word_t *)aligned_alloc(4096, LOCK_WORDS * sizeof(stm_word_t));
    memset((void *)locks, 0, LOCK_WORDS * sizeof(stm_word_t));
    pred_r = (pred_entry_t *)aligned_alloc(64, MAXN * sizeof(pred_entry_t));
    pred_w = (pred_entry_t *)aligned_alloc(64, MAXN * sizeof(pred_entry_t));
    wset = (w_entry_t *)aligned_alloc(64, MAXN * sizeof(w_entry_t));
    flush_buf = (unsigned char *)aligned_alloc(4096, FLUSH_BYTES);
    memset(flush_buf, 1, FLUSH_BYTES);
    /* spec §6 E5: N in {1, 4, 16, 64, 256, 1024, 4096} */
    static const unsigned ns[] = {1, 4, 16, 64, 256, 1024, 4096};
    for (unsigned i = 0; i < sizeof ns / sizeof ns[0]; i++) {
        emit_hot("check_hot", ns[i], hot_check);
        emit_cold("check_cold", ns[i], do_check);
        emit_hot("copy_hot", ns[i], hot_copy);
        emit_cold("copy_cold", ns[i], do_copy);
    }
    MB_SINK(chk_unswitchable);
    return 0;
}
