/*
 * switcher_stubs.h: a self-contained coroutine array for exercising the switch
 * policies without libstm (used by test_switcher_decide.c and microbench M2).
 *
 * Include it in exactly one translation unit, compiled with -DSWITCH_STM and the
 * same SCHEDULE_POLICY / MAX_COR_PER_THREAD / EPOCH_GC as the policy code it is
 * linked against. It provides:
 *   - the thread-local globals cur_cor / cor_array (normally defined in stm.c);
 *   - stub_make_array / stub_set to build and edit the array;
 *   - a stub stm_tx_predicted_conflict() that returns the per-index conflict flag.
 * Coroutines are never run: co points to a zeroed aco_t whose is_end is set by hand.
 */
#ifndef _SWITCHER_STUBS_H_
#define _SWITCHER_STUBS_H_

#include <stdio.h>
#include <stdlib.h>
#include "switch_table.h"

/* Opaque in libstm's public headers; here it only carries the conflict oracle. */
struct stm_tx {
    int conflict;
};

__thread coroutine_t *cur_cor = NULL;
__thread coroutine_array_t *cor_array = NULL;
/* Other globals that switcher.h declares extern (defined in stm.c / STAMP). */
long switch_numThread = 1;
bool thread_barrier_exist = false;
unsigned int switching_count = 0;

static struct stm_tx stub_tx[MAX_COR_PER_THREAD];

/* Conflict oracle: 1 iff the stub flag of this coroutine's tx is set. */
int stm_tx_predicted_conflict(struct stm_tx *tx)
{
    if (tx == NULL)
        return 0;
    return tx->conflict != 0;
}

/* MAX_COR_PER_THREAD coroutines; the first n are live, the rest ended.
 * All abort counts, bypass counts and conflict flags start at 0.
 * Also sets the globals cor_array and cur_cor (= index 0). */
static coroutine_array_t *stub_make_array(int n)
{
    coroutine_array_t *ca = (coroutine_array_t *)calloc(1, sizeof(coroutine_array_t));
    ca->array = (coroutine_t *)calloc(MAX_COR_PER_THREAD, sizeof(coroutine_t));
    for (int i = 0; i < MAX_COR_PER_THREAD; i++) {
        coroutine_t *c = &ca->array[i];
        c->co = (aco_t *)calloc(1, sizeof(aco_t));
        c->co->is_end = (i < n) ? 0 : 1;
        stub_tx[i].conflict = 0;
        c->tx = &stub_tx[i];
        c->index = i;
        c->status = 0;
        c->abort_count = 0;
        c->unswitchable = 0;
#if SCHEDULE_POLICY >= 4 || defined(SWITCH_STM_DEBUG_STATS)
        c->bypass = 0;
#endif
    }
    cor_array = ca;
    cur_cor = &ca->array[0];
    return ca;
}

static void stub_set(coroutine_array_t *ca, int i, int abort_count, int is_end, int conflict)
{
    coroutine_t *c = &ca->array[i];
    c->abort_count = abort_count;
    c->co->is_end = (char)is_end;
    ((struct stm_tx *)c->tx)->conflict = conflict;
}

static void stub_free_array(coroutine_array_t *ca)
{
    for (int i = 0; i < MAX_COR_PER_THREAD; i++)
        free(ca->array[i].co);
    free(ca->array);
    free(ca);
    if (cor_array == ca) {
        cor_array = NULL;
        cur_cor = NULL;
    }
}

#endif /* _SWITCHER_STUBS_H_ */
