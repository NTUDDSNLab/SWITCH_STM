/*
 * mb_common.h: shared helpers of the switching-overhead microbenchmarks.
 *
 *  - mb_init(): pin to CPU $MB_CPU (default 0), calibrate the TSC against
 *    CLOCK_MONOTONIC over 200 ms (frequency printed on stderr as "# tsc_mhz=").
 *  - mb_reps(): 30 repetitions, or 5 when MB_QUICK=1.
 *  - mb_measure(): per-operation cycles of fn(n), n auto-scaled to ~MB_TARGET_MS.
 *  - mb_emit(): the CSV record
 *      MB,<bench>,<variant>,<param>,<median_ns>,<iqr_ns>,<median_cycles>
 *    (median/IQR over the repetitions; IQR = Q3 - Q1, linear interpolation).
 */
#ifndef MB_COMMON_H
#define MB_COMMON_H

#define _GNU_SOURCE
#include <sched.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
#include <x86intrin.h>

#define MB_COMPILER_BARRIER() __asm__ __volatile__("" ::: "memory")
/* Make a value "used" so the compiler cannot delete the computation producing it. */
#define MB_SINK(x) __asm__ __volatile__("" : : "g"(x) : "memory")

static double mb_tsc_mhz = 0.0;

/* Serialised TSC reads: lfence;rdtsc at the start, rdtscp;lfence at the end. */
static inline uint64_t mb_tsc_begin(void)
{
    unsigned lo, hi;
    __asm__ __volatile__("lfence\n\trdtsc" : "=a"(lo), "=d"(hi) : : "memory");
    return ((uint64_t)hi << 32) | lo;
}

static inline uint64_t mb_tsc_end(void)
{
    unsigned lo, hi, aux;
    __asm__ __volatile__("rdtscp\n\tlfence" : "=a"(lo), "=d"(hi), "=c"(aux) : : "memory");
    return ((uint64_t)hi << 32) | lo;
}

static inline int mb_quick(void)
{
    const char *q = getenv("MB_QUICK");
    return q && q[0] && q[0] != '0';
}

static inline int mb_reps(void) { return mb_quick() ? 5 : 30; }

static inline int mb_env_int(const char *name, int dflt)
{
    const char *s = getenv(name);
    return (s && *s) ? atoi(s) : dflt;
}

static inline void mb_pin(int cpu)
{
    cpu_set_t set;
    CPU_ZERO(&set);
    CPU_SET(cpu, &set);
    if (sched_setaffinity(0, sizeof(set), &set) != 0) {
        perror("sched_setaffinity");
        exit(2);
    }
}

static double mb_now_ns(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return ts.tv_sec * 1e9 + ts.tv_nsec;
}

static void mb_calibrate_tsc(void)
{
    double t0 = mb_now_ns();
    uint64_t c0 = mb_tsc_begin();
    while (mb_now_ns() - t0 < 200e6)
        ;
    uint64_t c1 = mb_tsc_end();
    double t1 = mb_now_ns();
    mb_tsc_mhz = (double)(c1 - c0) / (t1 - t0) * 1e3;
    fprintf(stderr, "# tsc_mhz=%.3f\n", mb_tsc_mhz);
}

static inline void mb_init(void)
{
    mb_pin(mb_env_int("MB_CPU", 0));
    mb_calibrate_tsc();
    setvbuf(stdout, NULL, _IOLBF, 0);
}

static int mb_cmp_double(const void *a, const void *b)
{
    double x = *(const double *)a, y = *(const double *)b;
    return (x > y) - (x < y);
}

static double mb_quantile(const double *sorted, int n, double q)
{
    double pos = q * (n - 1);
    int lo = (int)pos;
    double frac = pos - lo;
    return lo + 1 < n ? sorted[lo] * (1 - frac) + sorted[lo + 1] * frac : sorted[lo];
}

/* samples: per-operation cycles, one per repetition (destroyed: sorted in place). */
static void mb_emit(const char *bench, const char *variant, long param, double *samples, int n)
{
    qsort(samples, n, sizeof(double), mb_cmp_double);
    double med = mb_quantile(samples, n, 0.5);
    double iqr = mb_quantile(samples, n, 0.75) - mb_quantile(samples, n, 0.25);
    double ns_per_cycle = 1e3 / mb_tsc_mhz;
    printf("MB,%s,%s,%ld,%.3f,%.3f,%.2f\n", bench, variant, param, med * ns_per_cycle,
           iqr * ns_per_cycle, med);
}

/* Emit a non-time quantity (m5: KB) in the median/IQR columns; cycles column is 0. */
__attribute__((unused)) static void mb_emit_raw(const char *bench, const char *variant, long param, double *samples, int n)
{
    qsort(samples, n, sizeof(double), mb_cmp_double);
    printf("MB,%s,%s,%ld,%.3f,%.3f,0\n", bench, variant, param, mb_quantile(samples, n, 0.5),
           mb_quantile(samples, n, 0.75) - mb_quantile(samples, n, 0.25));
}

typedef void (*mb_fn)(long n);

/* Cycles per operation of one call fn(n). */
static inline double mb_time_once(mb_fn fn, long n)
{
    uint64_t t0 = mb_tsc_begin();
    fn(n);
    uint64_t t1 = mb_tsc_end();
    return (double)(t1 - t0) / (double)n;
}

/* Choose n so that fn(n) takes about MB_TARGET_MS (default 4 ms). */
__attribute__((unused)) static long mb_pick_n(mb_fn fn)
{
    double target_cyc = mb_env_int("MB_TARGET_MS", 4) * 1e-3 * mb_tsc_mhz * 1e6;
    long n = 64;
    for (int i = 0; i < 20; i++) {
        double per = mb_time_once(fn, n);
        double total = per * n;
        if (total >= 0.5 * target_cyc)
            return (long)(target_cyc / per) > 1 ? (long)(target_cyc / per) : 1;
        n *= 4;
    }
    return n;
}

__attribute__((unused)) static void mb_measure_emit(const char *bench, const char *variant, long param, mb_fn fn)
{
    int reps = mb_reps();
    double *s = (double *)malloc(sizeof(double) * reps);
    long n = mb_pick_n(fn);
    mb_time_once(fn, n); /* warm-up */
    for (int r = 0; r < reps; r++)
        s[r] = mb_time_once(fn, n);
    mb_emit(bench, variant, param, s, reps);
    free(s);
}

#endif /* MB_COMMON_H */
