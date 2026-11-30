/*
 * m5_tx.c: the per-coroutine transaction state of M5, built with libstm's own configuration:
 * the active 'DEFINES +=' lines of tinySTM/Makefile (CM=CM_SUICIDE, DESIGN=WRITE_BACK_ETL,
 * IRREVOCABLE_ENABLED, EPOCH_GC, TM_STATISTICS3, ...) plus -DSWITCH_STM, as simulate_switch_stm
 * builds it (microbench/Makefile, STM_DEFINES). It includes the real tinySTM/src/stm_internal.h,
 * so sizeof(stm_tx_t), RW_SET_SIZE and the set entry types are those libstm is compiled with.
 *
 * Under SWITCH_STM, tls_get_tx() is cur_cor->tx (tinySTM/src/tls.h), so every coroutine runs its
 * own int_stm_init_thread() on its first TM_THREAD_ENTER and gets its own descriptor and sets.
 * m5_tx_new() makes exactly the allocations int_stm_init_thread makes
 * (tinySTM/src/stm_internal.h), with the same allocator (xmalloc_aligned, cache-line aligned):
 *   - descriptor: xmalloc_aligned(sizeof(stm_tx_t))                                 l. 1872
 *   - read set:  r_set.size = RW_SET_SIZE; stm_allocate_rs_entries(tx, 0)          l. 1879-1880
 *                -> xmalloc_aligned(RW_SET_SIZE * sizeof(r_entry_t))                l. 1049
 *   - write set: w_set.size = RW_SET_SIZE; stm_allocate_ws_entries(tx, 0)          l. 1883-1890
 *                -> xmalloc_aligned(RW_SET_SIZE * sizeof(w_entry_t))                l. 1082
 *                (CM_MODULAR or CONFLICT_TRACKING also write every entry's tx)      l. 1087-1091
 *   - SHRINK_ENABLE pred sets, if that flag is on                                  l. 1896-1905
 *   - SWITCH_STM pred sets: 2 x xmalloc_aligned(RW_SET_SIZE * sizeof(pred_entry_t)) l. 1906-1915
 * (The allocators are replicated, not called: stm_allocate_ws_entries references gc_free, which
 * would pull in libstm's GC.) EPOCH_GC's gc_init_thread only takes a slot of a static array.
 * The descriptor is written in full, as int_stm_init_thread initialises its fields and the
 * first sigsetjmp fills env; the sets are not touched, as at init (they fill as transactions
 * run, so their resident share is workload-dependent).
 */
#include <string.h>
#include "stm_internal.h"
#include "m5_tx.h"

#ifndef SWITCH_STM
# error "build with libstm's DEFINES plus -DSWITCH_STM (microbench/Makefile)"
#endif

void *m5_tx_new(void)
{
    stm_tx_t *tx = (stm_tx_t *)xmalloc_aligned(sizeof(stm_tx_t));
    memset(tx, 0, sizeof(*tx));
    tx->r_set.size = RW_SET_SIZE;
    tx->r_set.entries = (r_entry_t *)xmalloc_aligned(tx->r_set.size * sizeof(r_entry_t));
    tx->w_set.size = RW_SET_SIZE;
    tx->w_set.entries = (w_entry_t *)xmalloc_aligned(tx->w_set.size * sizeof(w_entry_t));
#if CM == CM_MODULAR || defined(CONFLICT_TRACKING)
    for (unsigned int i = 0; i < tx->w_set.size; i++)
        tx->w_set.entries[i].tx = tx;
#endif
#ifdef SHRINK_ENABLE
# error "M5 models the SwitchSTM build: SWITCH_STM and SHRINK_ENABLE share the pred_*_set fields"
#endif
    tx->pred_r_set.size = RW_SET_SIZE;
    tx->pred_r_set.entries = (pred_entry_t *)xmalloc_aligned(tx->pred_r_set.size * sizeof(pred_entry_t));
    tx->pred_w_set.size = RW_SET_SIZE;
    tx->pred_w_set.entries = (pred_entry_t *)xmalloc_aligned(tx->pred_w_set.size * sizeof(pred_entry_t));
    return tx;
}

void m5_tx_free(void *p)
{
    stm_tx_t *tx = (stm_tx_t *)p;
    free(tx->r_set.entries);
    free(tx->w_set.entries);
    free(tx->pred_r_set.entries);
    free(tx->pred_w_set.entries);
    free(tx);
}

void m5_tx_sizes(m5_tx_sizes_t *s)
{
    s->descriptor = sizeof(stm_tx_t);
    s->rw_set_size = RW_SET_SIZE;
    s->r_entry = sizeof(r_entry_t);
    s->w_entry = sizeof(w_entry_t);
    s->pred_entry = sizeof(pred_entry_t);
    s->n_pred_sets = 2;
    /* computed bytes per coroutine: the formula of microbench/README.md (M5) */
    s->per_coroutine = s->descriptor
                       + s->rw_set_size * (s->r_entry + s->w_entry + s->n_pred_sets * s->pred_entry);
}
