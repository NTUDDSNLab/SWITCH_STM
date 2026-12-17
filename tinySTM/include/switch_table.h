#ifndef _SWITCH_TABLE_H_
#define _SWITCH_TABLE_H_

#ifdef __cplusplus
extern "C" {
#endif  // __cplusplus

#include <stdio.h>
#include <stdlib.h>
#include <stdbool.h>
#include <time.h>
#include "aco.h"
#include "param.h"

#ifdef DEBUG_COR
#include <assert.h>
#endif /* DEBUG_COR */

#ifdef SWITCH_STM
struct stm_tx;

#ifdef SWITCH_STM_FULL_CTX
# if SCHEDULE_POLICY < 4
#  error "SWITCH_STM_FULL_CTX needs SCHEDULE_POLICY >= 4"   /* policies 0-3 also yield in int_stm_prepare */
# endif
# include "full_ctx.h"
#endif /* SWITCH_STM_FULL_CTX */

typedef struct coroutine {
    aco_t* co;
    struct stm_tx* tx;
    int index;
#ifdef EPOCH_GC
    long gc;
#endif /* EPOCH_GC */
    int status;
    int abort_count;
    bool unswitchable;
#if SCHEDULE_POLICY >= 4 || defined(SWITCH_STM_DEBUG_STATS)
    int bypass;             /* consecutive decisions that passed over this live coroutine */
#endif /* SCHEDULE_POLICY >= 4 || SWITCH_STM_DEBUG_STATS */
#ifdef SWITCH_STM_TIME_PROFILE
    struct timespec last_resumed_time;
    unsigned long long acc_time;
#endif /* SWITCH_STM_TIME_PROFILE */
    void (*coro_func)(void);
    void *coro_arg;
#ifdef SWITCH_STM_FULL_CTX
    full_ctx_t fctx;        /* what the yield of an aborted transaction saves and restores */
#endif /* SWITCH_STM_FULL_CTX */
} coroutine_t;

typedef struct coroutine_array{
    coroutine_t* array;
    aco_share_stack_t** sstk;
    aco_t* main_co;
} coroutine_array_t;


/* ################################################################### *
 * Initialization
 * ################################################################### * */

coroutine_array_t* coroutine_array_create(void);

void coroutine_array_delete(coroutine_array_t* ca);

bool coroutine_array_newCo(coroutine_array_t* ca, void (*coro_func)(void), void* coro_arg);

coroutine_t* coroutine_array_get(coroutine_array_t* ca, int cor_index);

int coroutine_index_get(coroutine_t* c);

#if SCHEDULE_POLICY >= 4 || defined(SWITCH_STM_DEBUG_STATS)
/* Bypass bookkeeping after a decision, done in libstm's coroutine_t layout. */
void coroutine_note_decision(coroutine_array_t* ca, int chosen);
#endif /* SCHEDULE_POLICY >= 4 || SWITCH_STM_DEBUG_STATS */

#if SCHEDULE_POLICY >= 4
/* 1 iff some entry of tx's predicted read/write set is currently write-locked
 * (by another thread: a suspended coroutine owns no locks). 0 for tx == NULL.
 * Defined in stm.c, which sees struct stm_tx. */
int stm_tx_predicted_conflict(struct stm_tx *tx);

/* Decision of policies 4 (rndpc), 5 (lafpc), 6 (lafb), 7 (lafpcw), 8 (lafpcn);
 * switch_policy.c, inside libstm. */
int coroutine_policy_decide(coroutine_array_t* ca, int cur);

/* sizeof(coroutine_t) as compiled into libstm (layout guard in switcher_init). */
size_t coroutine_t_size(void);
#endif /* SCHEDULE_POLICY >= 4 */

#ifdef SWITCH_STM_DEBUG_STATS
/* ################################################################### *
 * Switcher debug counters (E2). Per thread, merged into globals at the
 * end of switcher_run, printed once at exit as one "SWDBG" line.
 * ################################################################### * */
extern __thread unsigned long switch_dbg_prechecks, switch_dbg_precheck_hits, switch_dbg_fallbacks;

void switch_dbg_on_decision(coroutine_array_t *ca, int chosen, int cur);

void switch_dbg_on_destroy(coroutine_array_t *ca);

void switch_dbg_thread_merge(void);

void switch_dbg_print(void);
#endif /* SWITCH_STM_DEBUG_STATS */

#endif /* SWITCH_STM */
#ifdef __cplusplus
} 
#endif // __cplusplus

#endif // _SWITCH_TABLE_H_