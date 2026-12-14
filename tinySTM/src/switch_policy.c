/*
 * File: switch_policy.c
 * Description: Switch decisions of the policies 4 (rndpc), 5 (lafpc), 6 (lafb), 7 (lafpcw)
 *              and 8 (lafpcn).
 *
 * Compiled inside libstm, so it reads coroutine_t in libstm's layout (the caller's
 * layout is checked in switcher_init). The switcher checks each candidate's predicted
 * read/write set (stm_tx_predicted_conflict) before resuming it.
 *   rndpc: random live candidate other than the current one; scan the candidates
 *          cyclically from a random one and take the first without a predicted
 *          conflict; if all conflict, a random candidate; if none, the current one.
 *   lafpc: live coroutines (current included) by increasing abort_count, ties by
 *          index; the first without a predicted conflict; if all conflict, the first.
 *   lafb:  lafpc, but once a live coroutine has bypass >= SWITCH_BYPASS_LIMIT, the
 *          live coroutine with the largest bypass (lowest index on ties) is chosen
 *          without a precheck.
 *   lafpcw: lafpc without switcher_run's random wait before every decision (switcher.h);
 *          the same wait is taken here instead, only when all candidates conflict.
 *   lafpcn: lafpc with no random wait at all (the control of lafpcw).
 * Live = co != NULL && co->is_end == 0. Decision state is per thread.
 */
#include <stdint.h>
#include <pthread.h>
#include "switch_table.h"
#ifdef SWITCH_STM_COST_PROFILE
#include "switch_cost.h"
#endif /* SWITCH_STM_COST_PROFILE */

#if defined(SWITCH_STM) && SCHEDULE_POLICY >= 4

#if SCHEDULE_POLICY > 8
# error "SCHEDULE_POLICY > 8 is not defined"
#endif

/* ################################################################### *
 * Per-thread decision state: xorshift32 generator
 * ################################################################### */
static __thread uint32_t sp_rng = 0;      /* 0 = not seeded yet */
static unsigned int sp_seed_counter = 0;  /* distinguishes threads with equal pthread_self bits */

static inline uint32_t sp_rand(void)
{
  uint32_t x = sp_rng;
  if (x == 0) {
    unsigned int c = __atomic_add_fetch(&sp_seed_counter, 1, __ATOMIC_RELAXED);
    uint64_t self = (uint64_t)(uintptr_t)pthread_self();
    x = (uint32_t)(self ^ (self >> 32)) * 2654435761u ^ c * 0x9E3779B9u;
    if (x == 0)
      x = 0x6b8b4567u;
  }
  x ^= x << 13;
  x ^= x >> 17;
  x ^= x << 5;
  sp_rng = x;
  return x;
}

static inline int sp_live(coroutine_t *c)
{
  return c->co != NULL && c->co->is_end == 0;
}

static inline int sp_conflict(coroutine_t *c)
{
#ifdef SWITCH_STM_COST_PROFILE
  unsigned long swc_t0 = swc_pre_begin();
#endif /* SWITCH_STM_COST_PROFILE */
  int hit = stm_tx_predicted_conflict(c->tx);
#ifdef SWITCH_STM_COST_PROFILE
  swc_pre_end(swc_t0);
#endif /* SWITCH_STM_COST_PROFILE */
#ifdef SWITCH_STM_DEBUG_STATS
  switch_dbg_prechecks++;
  if (hit)
    switch_dbg_precheck_hits++;
#endif /* SWITCH_STM_DEBUG_STATS */
  return hit;
}

#if SCHEDULE_POLICY == 4
static int rndpc_decide(coroutine_array_t *ca, int cur)
{
  int cand[MAX_COR_PER_THREAD];
  int n = 0;
  for (int i = 0; i < MAX_COR_PER_THREAD; i++)
    if (i != cur && sp_live(&ca->array[i]))
      cand[n++] = i;
  if (n == 0)
    return cur;
  int start = (int)(sp_rand() % (uint32_t)n);
  for (int k = 0; k < n; k++) {
    int i = cand[(start + k) % n];
    if (!sp_conflict(&ca->array[i]))
      return i;
  }
#ifdef SWITCH_STM_DEBUG_STATS
  switch_dbg_fallbacks++;
#endif /* SWITCH_STM_DEBUG_STATS */
  return cand[sp_rand() % (uint32_t)n];
}
#endif /* SCHEDULE_POLICY == 4 */

#if SCHEDULE_POLICY == 7
extern long switch_numThread;

/* lafpcw: switcher_run's random wait (switcher.h), verbatim */
static inline void sp_rnd_wait(void)
{
  volatile unsigned int rnd_wait = rand() % switch_numThread;
  for (int i = 0; i < rnd_wait; i++) {
    // do nothing but wait
  }
}
#endif /* SCHEDULE_POLICY == 7 */

#if SCHEDULE_POLICY >= 5
static int lafpc_decide(coroutine_array_t *ca, int cur)
{
  /* live coroutines sorted by (abort_count, index): insertion sort, cmax is small */
  int order[MAX_COR_PER_THREAD];
  int n = 0;
  for (int i = 0; i < MAX_COR_PER_THREAD; i++) {
    coroutine_t *c = &ca->array[i];
    if (!sp_live(c))
      continue;
    int j = n++;
    while (j > 0 && ca->array[order[j - 1]].abort_count > c->abort_count) {
      order[j] = order[j - 1];
      j--;
    }
    order[j] = i;
  }
  if (n == 0)
    return cur;
  for (int k = 0; k < n; k++)
    if (!sp_conflict(&ca->array[order[k]]))
      return order[k];
#ifdef SWITCH_STM_DEBUG_STATS
  switch_dbg_fallbacks++;
#endif /* SWITCH_STM_DEBUG_STATS */
#if SCHEDULE_POLICY == 7
  sp_rnd_wait();
#endif /* SCHEDULE_POLICY == 7 */
  return order[0];
}
#endif /* SCHEDULE_POLICY >= 5 */

#if SCHEDULE_POLICY == 6
static int lafb_decide(coroutine_array_t *ca, int cur)
{
  int best = -1;
  for (int i = 0; i < MAX_COR_PER_THREAD; i++) {
    coroutine_t *c = &ca->array[i];
    if (sp_live(c) && (best < 0 || c->bypass > ca->array[best].bypass))
      best = i;
  }
  if (best >= 0 && ca->array[best].bypass >= SWITCH_BYPASS_LIMIT)
    return best;
  return lafpc_decide(ca, cur);
}
#endif /* SCHEDULE_POLICY == 6 */

int coroutine_policy_decide(coroutine_array_t *ca, int cur)
{
#if SCHEDULE_POLICY == 4
  return rndpc_decide(ca, cur);
#elif SCHEDULE_POLICY == 6
  return lafb_decide(ca, cur);
#else
  return lafpc_decide(ca, cur);   /* 5, 7, 8 */
#endif
}

#endif /* SWITCH_STM && SCHEDULE_POLICY >= 4 */
