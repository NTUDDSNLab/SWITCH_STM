/*
 * M5: memory of the coroutine arrays, per thread count and cmax.
 *
 * Built once per cmax (-DMAX_COR_PER_THREAD=<cmax>) and linked against the REAL
 * coroutine_array_create / coroutine_array_newCo / coroutine_array_delete of
 * tinySTM/src/switch_table.c, so it allocates exactly what SwitchSTM allocates per thread: the
 * main aco_t, cmax aco_t's, cmax aco_share_stack_new(0) stacks (2 MB mmap + guard page each,
 * one per coroutine index) and the coroutine_t table. Every coroutine is resumed once so its
 * stack pages are touched like a running transaction would. (Not included: the per-coroutine
 * stm_tx read/write sets that libstm allocates lazily; they are heap, tens of KB, and not a
 * function of the stack design.)
 *
 * Per repetition: start t threads, let each do one small malloc/free (so glibc creates its
 * arena before the baseline), barrier, read /proc/self/statm (baseline), every thread builds
 * its array and resumes each coroutine, barrier, read statm again, barrier, free everything.
 * Sample = after - baseline, in KB. Variants vsz_kb_threads<t> and rss_kb_threads<t>, param =
 * cmax; the value is in the median_ns/iqr_ns columns (KB), the cycles column is 0.
 */
#include "mb_common.h"
#include <pthread.h>
#include "switch_table.h"

#ifndef SWITCH_STM
# error "build with -DSWITCH_STM"
#endif

static pthread_barrier_t bar;
static long base_vsz, base_rss, after_vsz, after_rss;

static void read_statm(long *vsz_kb, long *rss_kb)
{
    FILE *f = fopen("/proc/self/statm", "r");
    long v = 0, r = 0;
    if (!f || fscanf(f, "%ld %ld", &v, &r) != 2) {
        perror("statm");
        exit(2);
    }
    fclose(f);
    long pg = sysconf(_SC_PAGESIZE) / 1024;
    *vsz_kb = v * pg;
    *rss_kb = r * pg;
}

static void co_fn(void)
{
    for (;;)
        aco_yield();
}

static void *worker(void *arg)
{
    int id = (int)(long)arg;
    free(malloc(64));
    aco_thread_init(NULL);
    pthread_barrier_wait(&bar);
    if (id == 0)
        read_statm(&base_vsz, &base_rss);
    pthread_barrier_wait(&bar);
    coroutine_array_t *ca = coroutine_array_create();
    if (!coroutine_array_newCo(ca, co_fn, NULL)) {
        fprintf(stderr, "newCo failed\n");
        exit(2);
    }
    for (int i = 0; i < MAX_COR_PER_THREAD; i++)
        aco_resume(ca->array[i].co);
    pthread_barrier_wait(&bar);
    if (id == 0)
        read_statm(&after_vsz, &after_rss);
    pthread_barrier_wait(&bar);
    coroutine_array_delete(ca);
    return NULL;
}

int main(void)
{
    mb_init();
    int reps = mb_reps();
    static const int ths[] = {1, 2, 4, 8, 16};
    for (unsigned k = 0; k < sizeof(ths) / sizeof(ths[0]); k++) {
        int t = ths[k];
        double *sv = malloc(sizeof(double) * reps), *sr = malloc(sizeof(double) * reps);
        for (int r = 0; r < reps; r++) {
            pthread_t th[16];
            pthread_barrier_init(&bar, NULL, t);
            for (long i = 0; i < t; i++)
                pthread_create(&th[i], NULL, worker, (void *)i);
            for (int i = 0; i < t; i++)
                pthread_join(th[i], NULL);
            pthread_barrier_destroy(&bar);
            sv[r] = (double)(after_vsz - base_vsz);
            sr[r] = (double)(after_rss - base_rss);
        }
        char name[48];
        snprintf(name, sizeof name, "vsz_kb_threads%d", t);
        mb_emit_raw("m5", name, MAX_COR_PER_THREAD, sv, reps);
        snprintf(name, sizeof name, "rss_kb_threads%d", t);
        mb_emit_raw("m5", name, MAX_COR_PER_THREAD, sr, reps);
        free(sv);
        free(sr);
    }
    return 0;
}
