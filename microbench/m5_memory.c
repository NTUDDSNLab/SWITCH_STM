/*
 * M5: memory per thread count and cmax, split into its parts (spec §6 E5): threads in
 * {1, 32, 128} x cmax in {1, 2, 5, 9, 16} (one binary per cmax). 128 threads on a smaller
 * machine is fine: this measures memory, not time (every thread runs pinned to MB_CPU).
 *
 * Built once per cmax (-DMAX_COR_PER_THREAD=<cmax> -DSCHEDULE_POLICY=5, the coroutine_t layout of
 * policies 4-6, -DEPOCH_GC as libstm) and linked against the REAL coroutine_array_create /
 * coroutine_array_newCo / coroutine_array_delete of tinySTM/src/switch_table.c, so it allocates
 * exactly what SwitchSTM allocates per thread: the main aco_t, cmax aco_t's with their save
 * stacks, cmax aco_share_stack_new(0) stacks (2 MB mmap + guard page each, one per coroutine
 * index) and the coroutine_t table. Every coroutine is resumed once so its stack pages are
 * touched like a running transaction would. Then every thread allocates, per coroutine, the
 * transaction descriptor and its read/write/pred sets exactly as libstm's int_stm_init_thread
 * does (m5_tx.c, built with libstm's own configuration; each coroutine has its own stm_tx).
 *
 * Per repetition: start t threads, let each do one small malloc/free (so glibc creates its
 * arena before the baseline), barrier, read /proc/self/statm and the heap counter (baseline),
 * every thread builds its array and resumes each coroutine, barrier, read again (coroutine
 * arrays), every thread allocates cmax descriptors + sets, barrier, read again (tx), barrier,
 * free everything. Heap = mallinfo2 uordblks + hblkhd (bytes allocated by malloc, arenas and
 * mmapped chunks, all arenas): a heap allocation below the mmap threshold lands in an arena
 * whose address space is reserved up front, so VSZ cannot attribute it.
 *
 * Rows (bench m5, param = cmax, KB in the median_ns/iqr_ns columns, cycles column 0), per t:
 *   measured over the coroutine arrays:
 *     vsz_kb_threads<t>          VSZ added (statm)
 *     rss_kb_threads<t>          RSS added (statm)
 *     sstack_rss_kb_threads<t>   resident pages of the share stacks (mincore over each mapping)
 *     cor_heap_kb_threads<t>     heap added: save stacks, coroutine_t table, aco_t's, share-stack
 *                                descriptors, the array itself, malloc overhead
 *   exact sizes of what was allocated (from the libaco/SwitchSTM structures):
 *     sstack_vsz_kb_threads<t>   share stacks reserved: sum of aco_share_stack_t.real_sz
 *     savestack_kb_threads<t>    save stacks: sum of aco_t.save_stack.sz
 *     coroutine_t_kb_threads<t>  t * cmax * sizeof(coroutine_t)
 *   transaction descriptor + r/w sets + pred sets:
 *     tx_heap_kb_threads<t>      heap added by the per-coroutine allocations (measured)
 *     tx_rss_kb_threads<t>       RSS added by them (measured; the sets are untouched at init)
 *     tx_calc_kb_threads<t>      COMPUTED: t * cmax * (sizeof(stm_tx_t) + RW_SET_SIZE *
 *                                (sizeof(r_entry_t) + sizeof(w_entry_t) + 2 * sizeof(pred_entry_t)))
 * stderr: '# m5 sizes ...' with the struct sizes the binary was built with.
 */
#include "mb_common.h"
#include <malloc.h>
#include <pthread.h>
#include <sys/mman.h>
#include "switch_table.h"
#include "m5_tx.h"

#ifndef SWITCH_STM
# error "build with -DSWITCH_STM"
#endif

#define M5_MAX_THREADS 128

static pthread_barrier_t bar;
static long base_vsz, base_rss, cor_vsz, cor_rss, tx_vsz, tx_rss;
static double base_heap, cor_heap, tx_heap;
static unsigned long sstack_resident, sstack_reserved, savestack_bytes;   /* summed by every thread */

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

/* Bytes malloc has handed out (all arenas, plus mmapped chunks). */
static double heap_bytes(void)
{
#if defined(__GLIBC__) && (__GLIBC__ > 2 || (__GLIBC__ == 2 && __GLIBC_MINOR__ >= 33))
    struct mallinfo2 m = mallinfo2();
#else
    struct mallinfo m = mallinfo();          /* int fields: fine below 2 GB */
#endif
    return (double)m.uordblks + (double)m.hblkhd;
}

static unsigned long resident_bytes(void *addr, size_t len)
{
    long pg = sysconf(_SC_PAGESIZE);
    size_t n = (len + pg - 1) / pg;
    unsigned char *vec = malloc(n);
    unsigned long res = 0;
    if (!vec || mincore(addr, len, vec) != 0) {
        perror("mincore");
        exit(2);
    }
    for (size_t i = 0; i < n; i++)
        res += vec[i] & 1;
    free(vec);
    return res * pg;
}

static void co_fn(void)
{
    for (;;)
        aco_yield();
}

static void *worker(void *arg)
{
    int id = (int)(long)arg;
    void *tx[MAX_COR_PER_THREAD];
    free(malloc(64));
    aco_thread_init(NULL);
    pthread_barrier_wait(&bar);
    if (id == 0) {
        read_statm(&base_vsz, &base_rss);
        base_heap = heap_bytes();
    }
    pthread_barrier_wait(&bar);
    coroutine_array_t *ca = coroutine_array_create();
    if (!coroutine_array_newCo(ca, co_fn, NULL)) {
        fprintf(stderr, "newCo failed\n");
        exit(2);
    }
    unsigned long res = 0, rsv = 0, save = 0;
    for (int i = 0; i < MAX_COR_PER_THREAD; i++) {
        aco_resume(ca->array[i].co);
        res += resident_bytes(ca->sstk[i]->real_ptr, ca->sstk[i]->real_sz);
        rsv += ca->sstk[i]->real_sz;
        save += ca->array[i].co->save_stack.sz;
    }
    __atomic_fetch_add(&sstack_resident, res, __ATOMIC_RELAXED);
    __atomic_fetch_add(&sstack_reserved, rsv, __ATOMIC_RELAXED);
    __atomic_fetch_add(&savestack_bytes, save, __ATOMIC_RELAXED);
    pthread_barrier_wait(&bar);
    if (id == 0) {
        read_statm(&cor_vsz, &cor_rss);
        cor_heap = heap_bytes();
    }
    pthread_barrier_wait(&bar);
    for (int i = 0; i < MAX_COR_PER_THREAD; i++)
        tx[i] = m5_tx_new();
    pthread_barrier_wait(&bar);
    if (id == 0) {
        read_statm(&tx_vsz, &tx_rss);
        tx_heap = heap_bytes();
    }
    pthread_barrier_wait(&bar);
    for (int i = 0; i < MAX_COR_PER_THREAD; i++)
        m5_tx_free(tx[i]);
    coroutine_array_delete(ca);
    return NULL;
}

enum { V_VSZ, V_RSS, V_SSTACK_RSS, V_COR_HEAP, V_SSTACK_VSZ, V_SAVE, V_CORT, V_TX_HEAP, V_TX_RSS,
       V_TX_CALC, NV };
static const char *vname[NV] = {"vsz_kb", "rss_kb", "sstack_rss_kb", "cor_heap_kb", "sstack_vsz_kb",
                                "savestack_kb", "coroutine_t_kb", "tx_heap_kb", "tx_rss_kb",
                                "tx_calc_kb"};

int main(void)
{
    mb_init();
    int reps = mb_reps();
    m5_tx_sizes_t sz;
    m5_tx_sizes(&sz);
    fprintf(stderr, "# m5 sizes cmax=%d sizeof(coroutine_t)=%zu sizeof(aco_t)=%zu "
            "sizeof(aco_share_stack_t)=%zu sizeof(stm_tx_t)=%zu RW_SET_SIZE=%zu sizeof(r_entry_t)=%zu "
            "sizeof(w_entry_t)=%zu sizeof(pred_entry_t)=%zu tx_bytes_per_coroutine=%zu\n",
            MAX_COR_PER_THREAD, sizeof(coroutine_t), sizeof(aco_t), sizeof(aco_share_stack_t),
            sz.descriptor, sz.rw_set_size, sz.r_entry, sz.w_entry, sz.pred_entry, sz.per_coroutine);
    static const int ths[] = {1, 32, 128};
    static pthread_t th[M5_MAX_THREADS];
    double *s[NV];
    for (int v = 0; v < NV; v++)
        s[v] = malloc(sizeof(double) * reps);
    for (unsigned k = 0; k < sizeof(ths) / sizeof(ths[0]); k++) {
        int t = ths[k];
        for (int r = 0; r < reps; r++) {
            sstack_resident = sstack_reserved = savestack_bytes = 0;
            pthread_barrier_init(&bar, NULL, t);
            for (long i = 0; i < t; i++)
                if (pthread_create(&th[i], NULL, worker, (void *)i) != 0) {
                    perror("pthread_create");
                    exit(2);
                }
            for (int i = 0; i < t; i++)
                pthread_join(th[i], NULL);
            pthread_barrier_destroy(&bar);
            s[V_VSZ][r] = (double)(cor_vsz - base_vsz);
            s[V_RSS][r] = (double)(cor_rss - base_rss);
            s[V_SSTACK_RSS][r] = sstack_resident / 1024.0;
            s[V_COR_HEAP][r] = (cor_heap - base_heap) / 1024.0;
            s[V_SSTACK_VSZ][r] = sstack_reserved / 1024.0;
            s[V_SAVE][r] = savestack_bytes / 1024.0;
            s[V_CORT][r] = (double)t * MAX_COR_PER_THREAD * sizeof(coroutine_t) / 1024.0;
            s[V_TX_HEAP][r] = (tx_heap - cor_heap) / 1024.0;
            s[V_TX_RSS][r] = (double)(tx_rss - cor_rss);
            s[V_TX_CALC][r] = (double)t * MAX_COR_PER_THREAD * sz.per_coroutine / 1024.0;
        }
        for (int v = 0; v < NV; v++) {
            char name[48];
            snprintf(name, sizeof name, "%s_threads%d", vname[v], t);
            mb_emit_raw("m5", name, MAX_COR_PER_THREAD, s[v], reps);
        }
    }
    for (int v = 0; v < NV; v++)
        free(s[v]);
    return 0;
}
