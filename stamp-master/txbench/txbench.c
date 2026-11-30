/* =============================================================================
 *
 * txbench.c
 *
 * Task-pool microbenchmark with built-in verification (SwitchSTM, experiment E6).
 * See README.
 *
 * =============================================================================
 */

#include <assert.h>
#include <getopt.h>
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include "thread.h"
#include "timer.h"
#include "tm.h"

#ifdef SWITCH_STM
#define TXB_MAX_COR MAX_COR_PER_THREAD
#else
#define TXB_MAX_COR 1
#endif

#define CACHE_LINE   64
#define INIT_VALUE   1000L
#define MAX_PER_TASK 4096   /* upper bound on chain * (r + 2w) */

typedef struct {
    long r, w, logS, theta100, tasks, fails, chain, workNs, threads;
    int  expWork;
} params_t;

static params_t P = { 8, 8, 14, 0, 1000000, 0, 1, 0, 1, 0 };

/* ---- shared state, one cache line each where it is hot --------------------------- */
typedef struct { long v; char pad[CACHE_LINE - sizeof(long)]; } padded_long_t;

static long*           g_array;     /* S words */
static long            g_S;
static double*         g_cdf;       /* Zipf CDF over S slots, NULL for uniform */
static padded_long_t*  g_counter;   /* next task id */
static padded_long_t*  g_dup;       /* number of bits found already set */
static long*           g_done;      /* done bitmap, g_numWords words */
static long            g_numWords;
static padded_long_t*  g_attempts;  /* per-coroutine attempt count, outside transactions */
static volatile long   g_sink;      /* keeps the read loop alive */

/* ---- task-seeded xorshift64 ------------------------------------------------------- */
typedef struct { uint64_t s; } rng_t;

static inline uint64_t rng_next (rng_t* r)
{
    uint64_t x = r->s;
    x ^= x << 13;
    x ^= x >> 7;
    x ^= x << 17;
    r->s = x;
    return x;
}

static inline void rng_seed (rng_t* r, long task)
{
    r->s = ((uint64_t)task + 1) * 0x9E3779B97F4A7C15ULL;
    for (int i = 0; i < 4; i++) {
        (void)rng_next(r);
    }
}

static inline double rng_unit (rng_t* r)
{
    return (double)(rng_next(r) >> 11) * (1.0 / 9007199254740992.0);
}

static inline long sample_index (rng_t* r)
{
    if (g_cdf == NULL) {
        return (long)(rng_next(r) % (uint64_t)g_S);
    }
    double u = rng_unit(r);
    long lo = 0, hi = g_S - 1;
    while (lo < hi) {
        long mid = lo + (hi - lo) / 2;
        if (g_cdf[mid] > u) {
            hi = mid;
        } else {
            lo = mid + 1;
        }
    }
    return lo;
}

/*
 * Accesses of one task: for each chain step, r read indices followed by w (src, dst)
 * pairs with src != dst. In chain mode the first read of step k > 0 is the dst of the
 * last transfer of step k-1, so step k reads the value step k-1 wrote.
 */
static long task_accesses (long task, rng_t* r, long* idx)
{
    long n = 0;
    rng_seed(r, task);
    for (long k = 0; k < P.chain; k++) {
        for (long i = 0; i < P.r; i++) {
            idx[n++] = sample_index(r);
        }
        if (k > 0 && P.r > 0) {
            idx[n - P.r] = idx[n - P.r - 1];
        }
        for (long i = 0; i < P.w; i++) {
            long a = sample_index(r);
            long b = sample_index(r);
            while (b == a) {
                b = sample_index(r);
            }
            idx[n++] = a;
            idx[n++] = b;
        }
    }
    return n;
}

static inline uint64_t fnv_mix (uint64_t h, uint64_t v)
{
    for (int i = 0; i < 8; i++) {
        h ^= (v >> (8 * i)) & 0xFF;
        h *= 0x100000001B3ULL;
    }
    return h;
}

/* Hash over (task id, indices) of every generated access, from the task-seeded generator
 * alone: it does not depend on thread count or STM configuration. */
static uint64_t compute_access_hash (void)
{
    uint64_t h = 0xCBF29CE484222325ULL;
    long* idx = (long*)malloc(MAX_PER_TASK * sizeof(long));
    assert(idx);
    for (long t = 0; t < P.tasks; t++) {
        rng_t r;
        long n = task_accesses(t, &r, idx);
        h = fnv_mix(h, (uint64_t)t);
        for (long i = 0; i < n; i++) {
            h = fnv_mix(h, (uint64_t)idx[i]);
        }
    }
    free(idx);
    return h;
}

static void spin_ns (double ns)
{
    struct timespec t0, t1;
    clock_gettime(CLOCK_MONOTONIC, &t0);
    do {
        clock_gettime(CLOCK_MONOTONIC, &t1);
    } while ((double)(t1.tv_sec - t0.tv_sec) * 1e9 + (double)(t1.tv_nsec - t0.tv_nsec) < ns);
}

static __thread volatile long tl_sink;

/* =============================================================================
 * worker: runs once per thread, or once per coroutine under SWITCH_STM
 * =============================================================================
 */
static void
worker (void* argPtr)
{
    (void)argPtr;
    TM_THREAD_ENTER();

    long tid = thread_getId();
#ifdef SWITCH_STM
    /* Each coroutine of a thread runs this function and shares thread_getId(). */
    long slot = tid * TXB_MAX_COR + cur_cor->index;
#else
    long slot = tid;
#endif
    volatile long* attempts = &g_attempts[slot].v;
    long* idx = (long*)malloc(MAX_PER_TASK * sizeof(long));
    assert(idx);
    const long step = P.r + 2 * P.w;

    while (1) {
        long t;
        TM_BEGIN();
        t = (long)TM_SHARED_READ(g_counter->v);
        if (t < P.tasks) {
            TM_SHARED_WRITE(g_counter->v, t + 1);
        }
        TM_END();
        if (t >= P.tasks) {
            break;
        }

        rng_t rng;
        (void)task_accesses(t, &rng, idx);

        for (long k = 0; k < P.chain; k++) {
            const long* a = idx + k * step;
            long sum;
            TM_BEGIN();
            sum = 0;
            for (long i = 0; i < P.r; i++) {
                sum += (long)TM_SHARED_READ(g_array[a[i]]);
            }
            for (long j = 0; j < P.w; j++) {
                long s = a[P.r + 2 * j];
                long d = a[P.r + 2 * j + 1];
                long sv = (long)TM_SHARED_READ(g_array[s]);
                TM_SHARED_WRITE(g_array[s], sv - 1);
                long dv = (long)TM_SHARED_READ(g_array[d]);
                TM_SHARED_WRITE(g_array[d], dv + 1);
            }
            if (k == P.chain - 1) {
                long word = t % g_numWords;
                long mask = (long)(1UL << (t / g_numWords));
                long wv = (long)TM_SHARED_READ(g_done[word]);
                if (wv & mask) {
                    long dup = (long)TM_SHARED_READ(g_dup->v);
                    TM_SHARED_WRITE(g_dup->v, dup + 1);
                }
                TM_SHARED_WRITE(g_done[word], wv | mask);
            }
            if (*attempts < P.fails) {
                /* Forced abort after the whole footprint was touched. The count lives
                 * outside the transaction (per coroutine), so it survives the rollback. */
                *attempts = *attempts + 1;
                TM_RESTART();
            }
            TM_END();
            *attempts = 0;
            tl_sink = sum;
        }

        if (P.workNs > 0) {
            double ns = (double)P.workNs;
            if (P.expWork) {
                ns = -ns * log(1.0 - rng_unit(&rng));
            }
            spin_ns(ns);
        }
    }

    free(idx);
    TM_THREAD_EXIT();
}

/* =============================================================================
 * parseArgs
 * =============================================================================
 */
static void
usage (const char* app)
{
    fprintf(stderr,
            "Usage: %s [-r R] [-w W] [-s log2S] [-z THETA_x100] [-T TASKS] [-F K]\n"
            "          [-c CHAIN] [-u WORK_NS] [-e] -t THREADS\n", app);
    exit(1);
}

static void
parseArgs (int argc, char** argv)
{
    int c;
    opterr = 0;
    while ((c = getopt(argc, argv, "r:w:s:z:T:F:c:u:et:")) != -1) {
        switch (c) {
            case 'r': P.r = atol(optarg); break;
            case 'w': P.w = atol(optarg); break;
            case 's': P.logS = atol(optarg); break;
            case 'z': P.theta100 = atol(optarg); break;
            case 'T': P.tasks = atol(optarg); break;
            case 'F': P.fails = atol(optarg); break;
            case 'c': P.chain = atol(optarg); break;
            case 'u': P.workNs = atol(optarg); break;
            case 'e': P.expWork = 1; break;
            case 't': P.threads = atol(optarg); break;
            default: usage(argv[0]);
        }
    }
    if (optind < argc) {
        usage(argv[0]);
    }
    if (P.r < 0 || P.w < 0 || P.r + P.w < 1 || P.logS < 1 || P.logS > 30 ||
        P.theta100 < 0 || P.tasks < 1 || P.fails < 0 || P.chain < 1 ||
        P.workNs < 0 || P.threads < 1 ||
        P.chain * (P.r + 2 * P.w) > MAX_PER_TASK || (P.chain > 1 && P.r < 1)) {
        usage(argv[0]);
    }
}

/* =============================================================================
 * main
 * =============================================================================
 */
MAIN(argc, argv)
{
    GOTO_REAL();

    parseArgs(argc, (char** const)argv);
    long numThread = P.threads;
    SIM_GET_NUM_CPU(numThread);
    TM_STARTUP(numThread);
    thread_startup(numThread);

    g_S = 1L << P.logS;
    g_numWords = (P.tasks + 63) / 64;
    g_array = (long*)aligned_alloc(CACHE_LINE, (size_t)g_S * sizeof(long));
    g_counter = (padded_long_t*)aligned_alloc(CACHE_LINE, sizeof(padded_long_t));
    g_dup = (padded_long_t*)aligned_alloc(CACHE_LINE, sizeof(padded_long_t));
    g_done = (long*)aligned_alloc(CACHE_LINE, (size_t)(g_numWords + 8) * sizeof(long));
    g_attempts = (padded_long_t*)aligned_alloc(CACHE_LINE,
                     (size_t)(numThread * TXB_MAX_COR) * sizeof(padded_long_t));
    assert(g_array && g_counter && g_dup && g_done && g_attempts);
    for (long i = 0; i < g_S; i++) {
        g_array[i] = INIT_VALUE;
    }
    g_counter->v = 0;
    g_dup->v = 0;
    memset(g_done, 0, (size_t)(g_numWords + 8) * sizeof(long));
    memset(g_attempts, 0, (size_t)(numThread * TXB_MAX_COR) * sizeof(padded_long_t));

    if (P.theta100 > 0) {
        double theta = (double)P.theta100 / 100.0;
        g_cdf = (double*)malloc((size_t)g_S * sizeof(double));
        assert(g_cdf);
        double total = 0.0;
        for (long i = 0; i < g_S; i++) {
            total += pow((double)(i + 1), -theta);
            g_cdf[i] = total;
        }
        for (long i = 0; i < g_S; i++) {
            g_cdf[i] /= total;
        }
        g_cdf[g_S - 1] = 1.0;
    }

    printf("txbench: r=%ld w=%ld S=2^%ld theta=%.2f tasks=%ld fails=%ld chain=%ld "
           "work_ns=%ld exp=%d threads=%ld\n",
           P.r, P.w, P.logS, (double)P.theta100 / 100.0, P.tasks, P.fails, P.chain,
           P.workNs, P.expWork, numThread);

    uint64_t hash = compute_access_hash();
    long expectedSum = g_S * INIT_VALUE;

    TIMER_T startTime;
    TIMER_READ(startTime);
    GOTO_SIM();
    thread_start(worker, NULL);
    GOTO_REAL();
    TIMER_T stopTime;
    TIMER_READ(stopTime);
    printf("Time = %.6f\n", TIMER_DIFF_SECONDS(startTime, stopTime));

    /* Verification (sequential, after the parallel region). */
    char reason[160] = "";
    long sum = 0;
    for (long i = 0; i < g_S; i++) {
        sum += g_array[i];
    }
    long setBits = 0;
    for (long t = 0; t < P.tasks; t++) {
        setBits += (g_done[t % g_numWords] >> (t / g_numWords)) & 1;
    }
    long extraBits = 0;
    for (long wd = 0; wd < g_numWords; wd++) {
        extraBits += __builtin_popcountl((unsigned long)g_done[wd]);
    }
    extraBits -= setBits;
    if (sum != expectedSum) {
        snprintf(reason, sizeof(reason), "sum %ld != %ld", sum, expectedSum);
    } else if (g_counter->v != P.tasks) {
        snprintf(reason, sizeof(reason), "task counter %ld != %ld", g_counter->v, P.tasks);
    } else if (setBits != P.tasks || extraBits != 0) {
        snprintf(reason, sizeof(reason), "done bitmap has %ld of %ld bits set (%ld stray)",
                 setBits, P.tasks, extraBits);
    } else if (g_dup->v != 0) {
        snprintf(reason, sizeof(reason), "dup %ld != 0", g_dup->v);
    }
    if (reason[0] == '\0') {
        puts("txbench verify: PASS");
    } else {
        printf("txbench verify: FAIL %s\n", reason);
    }
    printf("access_hash=0x%016llx\n", (unsigned long long)hash);

    TM_SHUTDOWN();
    GOTO_SIM();
    thread_shutdown();

    MAIN_RETURN(reason[0] == '\0' ? 0 : 1);
}
