#include "switch_table.h"
#ifdef SWITCH_STM
#ifdef STM_LATENCY_PROFILE
__thread unsigned long switch_resume_seq = 0;
#endif /* STM_LATENCY_PROFILE */
/* ################################################################### *
 * SWITCH_TABLE INITIALIZATION
 * ################################################################### * */
#if defined(SWITCH_STM_TIME_PROFILE) || defined(SWITCH_STM_METRIC_PROFILE)
__thread bool t_just_switched = false;
__thread unsigned long long breakdown_switch_tx_count = 0;
__thread unsigned long long breakdown_commit_after_switch_count = 0;
#endif

coroutine_array_t*
coroutine_array_create(void)
{   
    /* allocate memories */
    coroutine_array_t* ca = (coroutine_array_t*)malloc(sizeof(coroutine_array_t));

    /* allocate memories for each coroutine */
    ca->array = (coroutine_t*)malloc(sizeof(coroutine_t) * MAX_COR_PER_THREAD);
    
    /* initialize each coroutine */
    for (int i = 0; i < MAX_COR_PER_THREAD; i++) {
        ca->array[i].co = NULL;
        ca->array[i].tx = NULL;
        ca->array[i].index = i;
#ifdef EPOCH_GC
        ca->array[i].gc = 0;
#endif /* EPOCH_GC */
        ca->array[i].status = -1;
#if SCHEDULE_POLICY >= 4 || defined(SWITCH_STM_DEBUG_STATS)
        ca->array[i].bypass = 0;
#endif /* SCHEDULE_POLICY >= 4 || SWITCH_STM_DEBUG_STATS */
        ca->array[i].coro_arg = NULL;
        ca->array[i].coro_func = NULL;
    }
    /* initialize main_co */
    ca->main_co = aco_create(NULL, NULL, 0, NULL, NULL);
    
    /* initialize shared stack */
    ca->sstk = malloc(MAX_COR_PER_THREAD * sizeof(aco_share_stack_t*));
    for (int i = 0; i < MAX_COR_PER_THREAD ; i++) {
        ca->sstk[i] = aco_share_stack_new(0);
    }
    
    return ca; 
}

void coroutine_array_delete(coroutine_array_t* ca)
{
   /* Destory the coroutine array */
    for (int i = 0; i < MAX_COR_PER_THREAD; i++) {
        if (ca->array[i].co != NULL) {
            aco_destroy(ca->array[i].co);
            ca->array[i].co = NULL;
            ca->array[i].tx = NULL;
            ca->array[i].coro_arg = NULL;
            ca->array[i].coro_func = NULL;
        }
    }
    free(ca->array);
    ca->array = NULL; 

    /* Destroy main_co */
    aco_destroy(ca->main_co);
    ca->main_co = NULL;

    /* Destroy the sstk */
    for (int i = 0; i < MAX_COR_PER_THREAD ; i++) {
        aco_share_stack_destroy(ca->sstk[i]);
    }
    free(ca->sstk);
    ca->sstk = NULL;

    free(ca);
}

bool
coroutine_array_newCo(coroutine_array_t* ca, void (*coro_func)(void), void* coro_arg){

    /* Create the coroutine */
    for (int i = 0; i < MAX_COR_PER_THREAD; i++) {
        coroutine_t* cor = &(ca->array[i]);
            if (ca->array[i].status == -1){
            cor->co = aco_create(ca->main_co, ca->sstk[i], 0, coro_func, coro_arg);
            cor->tx = NULL;
            cor->abort_count = 0;
            cor->unswitchable = 0;
            cor->coro_func = coro_func;
            cor->coro_arg = coro_arg;
        }
        else{
            return false;
        }
    }
    return true;
}

coroutine_t*
coroutine_array_get(coroutine_array_t* ca, int cor_index)
{
    coroutine_t* cor = &(ca->array[cor_index]);
    return cor;
}

int coroutine_index_get(coroutine_t* c)
{
    return c->index;
}

#if SCHEDULE_POLICY >= 4
size_t coroutine_t_size(void)
{
    return sizeof(coroutine_t);
}
#endif /* SCHEDULE_POLICY >= 4 */

#if SCHEDULE_POLICY >= 4 || defined(SWITCH_STM_DEBUG_STATS)
#ifdef SWITCH_STM_DEBUG_STATS
static __thread unsigned long switch_dbg_max_bypass = 0;
#endif /* SWITCH_STM_DEBUG_STATS */

/* Called (through switcher_note_decision) right after every switcher_decide.
 * A live coroutine that was not chosen gets bypass + 1, the chosen one is reset to 0. */
void coroutine_note_decision(coroutine_array_t* ca, int chosen)
{
    for (int i = 0; i < MAX_COR_PER_THREAD; i++) {
        coroutine_t *c = &ca->array[i];
        if (i == chosen) {
            c->bypass = 0;
        } else if (c->co != NULL && c->co->is_end == 0) {
            c->bypass++;
#ifdef SWITCH_STM_DEBUG_STATS
            if ((unsigned long)c->bypass > switch_dbg_max_bypass)
                switch_dbg_max_bypass = (unsigned long)c->bypass;
#endif /* SWITCH_STM_DEBUG_STATS */
        }
    }
}
#endif /* SCHEDULE_POLICY >= 4 || SWITCH_STM_DEBUG_STATS */

#ifdef SWITCH_STM_DEBUG_STATS
/* ################################################################### *
 * SWITCHER DEBUG COUNTERS (E2)
 * ################################################################### * */
/* Per thread; reset after each merge (switcher_run may run more than once per thread). */
static __thread unsigned long switch_dbg_resumes[MAX_COR_PER_THREAD];
static __thread unsigned long switch_dbg_unswitchable_excl;
static __thread unsigned long switch_dbg_destroyed_unfinished;
__thread unsigned long switch_dbg_prechecks = 0;
__thread unsigned long switch_dbg_precheck_hits = 0;
__thread unsigned long switch_dbg_fallbacks = 0;

/* Process-wide totals (max for max_bypass). */
static unsigned long g_switch_dbg_resumes[MAX_COR_PER_THREAD];
static unsigned long g_switch_dbg_unswitchable_excl;
static unsigned long g_switch_dbg_max_bypass;
static unsigned long g_switch_dbg_destroyed_unfinished;
static unsigned long g_switch_dbg_prechecks;
static unsigned long g_switch_dbg_precheck_hits;
static unsigned long g_switch_dbg_fallbacks;

/* Called right after switcher_note_decision(ca, chosen). max_bypass is updated in
 * coroutine_note_decision, not here.
 * NOTE: this function reads coroutine fields with libstm's coroutine_t layout. When it is
 * called from STAMP's thread.c built without EPOCH_GC, the inlined switcher_decide saw a
 * different layout, so unswitchable_excl then reflects the true runtime field values, not
 * the (misread) values the decision used. */
void switch_dbg_on_decision(coroutine_array_t *ca, int chosen, int cur)
{
    (void)cur;
    coroutine_t *ch = &ca->array[chosen];
    /* Count a resume only if the chosen coroutine is live: in the drain phase
     * rnd/seq may pick a finished coroutine, which is not resumed. */
    if (ch->co != NULL && ch->co->is_end == 0)
        switch_dbg_resumes[chosen]++;

    int excl = 0;
    for (int i = 0; i < MAX_COR_PER_THREAD; i++) {
        coroutine_t *c = &ca->array[i];
        if (c->co == NULL || c->co->is_end != 0)
            continue;
        /* A live coroutine excluded only because unswitchable == 1: under laf (2) it had
         * strictly fewer aborts than the chosen one, under maf (3) strictly more.
         * (The first live coroutine is always eligible, and it can never satisfy the
         * strict comparison against the chosen one, so it needs no special case.) */
        if (i != chosen && c->unswitchable == 1) {
            if ((SCHEDULE_POLICY == 2 && c->abort_count < ch->abort_count) ||
                (SCHEDULE_POLICY == 3 && c->abort_count > ch->abort_count))
                excl = 1;
        }
    }
    if (excl)
        switch_dbg_unswitchable_excl++;
}

void switch_dbg_on_destroy(coroutine_array_t *ca)
{
    for (int i = 0; i < MAX_COR_PER_THREAD; i++) {
        if (ca->array[i].co != NULL && ca->array[i].co->is_end == 0)
            switch_dbg_destroyed_unfinished++;
    }
}

void switch_dbg_thread_merge(void)
{
    for (int i = 0; i < MAX_COR_PER_THREAD; i++) {
        __atomic_fetch_add(&g_switch_dbg_resumes[i], switch_dbg_resumes[i], __ATOMIC_RELAXED);
        switch_dbg_resumes[i] = 0;
    }
    __atomic_fetch_add(&g_switch_dbg_unswitchable_excl, switch_dbg_unswitchable_excl, __ATOMIC_RELAXED);
    __atomic_fetch_add(&g_switch_dbg_destroyed_unfinished, switch_dbg_destroyed_unfinished, __ATOMIC_RELAXED);
    __atomic_fetch_add(&g_switch_dbg_prechecks, switch_dbg_prechecks, __ATOMIC_RELAXED);
    __atomic_fetch_add(&g_switch_dbg_precheck_hits, switch_dbg_precheck_hits, __ATOMIC_RELAXED);
    __atomic_fetch_add(&g_switch_dbg_fallbacks, switch_dbg_fallbacks, __ATOMIC_RELAXED);
    unsigned long cur = __atomic_load_n(&g_switch_dbg_max_bypass, __ATOMIC_RELAXED);
    while (switch_dbg_max_bypass > cur &&
           !__atomic_compare_exchange_n(&g_switch_dbg_max_bypass, &cur, switch_dbg_max_bypass,
                                        false, __ATOMIC_RELAXED, __ATOMIC_RELAXED))
        ;
    switch_dbg_unswitchable_excl = 0;
    switch_dbg_max_bypass = 0;
    switch_dbg_destroyed_unfinished = 0;
    switch_dbg_prechecks = 0;
    switch_dbg_precheck_hits = 0;
    switch_dbg_fallbacks = 0;
}

void switch_dbg_print(void)
{
    printf("SWDBG resumes=");
    for (int i = 0; i < MAX_COR_PER_THREAD; i++)
        printf(i ? ",%lu" : "%lu", __atomic_load_n(&g_switch_dbg_resumes[i], __ATOMIC_RELAXED));
    printf(" unswitchable_excl=%lu max_bypass=%lu destroyed_unfinished=%lu"
           " prechecks=%lu precheck_hits=%lu fallbacks=%lu\n",
           __atomic_load_n(&g_switch_dbg_unswitchable_excl, __ATOMIC_RELAXED),
           __atomic_load_n(&g_switch_dbg_max_bypass, __ATOMIC_RELAXED),
           __atomic_load_n(&g_switch_dbg_destroyed_unfinished, __ATOMIC_RELAXED),
           __atomic_load_n(&g_switch_dbg_prechecks, __ATOMIC_RELAXED),
           __atomic_load_n(&g_switch_dbg_precheck_hits, __ATOMIC_RELAXED),
           __atomic_load_n(&g_switch_dbg_fallbacks, __ATOMIC_RELAXED));
    fflush(stdout);
}
#endif /* SWITCH_STM_DEBUG_STATS */


#endif /* SWITCH_STM */
