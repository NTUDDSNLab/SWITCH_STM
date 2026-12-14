/*
 * File: switch_cost.h
 * Description: In-situ cost of a coroutine switch (SWITCH_STM_COST_PROFILE), policies >= 4.
 *
 * One switch runs from just before aco_yield() in stm_rollback to the return of aco_yield()
 * on the same thread, in whichever coroutine the scheduler resumed. TSC reads at the
 * boundaries split it into the coroutine switch (out + in), the random wait and the decision;
 * the prechecks inside the decision are timed on their own. Per-thread sums, merged at the end
 * of switcher_run, printed once at exit:
 *
 *   SWCOST yields=<n> n=<n> big=<n> n_diff=<n> ctx_ticks=<n> wait_ticks=<n> decide_ticks=<n>
 *          pre_ticks=<n> pre_n=<n> stamp_ticks=<n> tsc_khz=<n>          (one line)
 *
 * Only a yield opens a switch and only the return of a yield closes it. If the scheduler gets
 * control back because a coroutine finished, or resumes one that has not started yet, the open
 * switch is dropped (yields - n - big), so a coroutine's run time never enters the sums.
 * switcher_run is compiled into STAMP too (lib/thread.c), so the per-thread state is exported
 * by libstm and both must be built with the flag.
 */
#ifndef _SWITCH_COST_H_
#define _SWITCH_COST_H_
#ifdef SWITCH_STM_COST_PROFILE

#include "param.h"

#if defined(SWITCH_STM) && SCHEDULE_POLICY < 4
# error "SWITCH_STM_COST_PROFILE needs SCHEDULE_POLICY >= 4"   /* policies 0-3 also yield in int_stm_prepare */
#endif

#ifdef SWC_TEST_CLOCK            /* tests/swcost sets the time */
extern unsigned long swc_test_clock;
# define SWC_NOW() swc_test_clock
#else
# include <x86intrin.h>
# define SWC_NOW() ((unsigned long)__rdtsc())
#endif

enum { SWC_YIELDS, SWC_N, SWC_BIG, SWC_NDIFF, SWC_CTX, SWC_WAIT, SWC_DECIDE, SWC_PRE, SWC_PRE_N, SWC_NF };
/* A switch this long (about 0.4 ms) had its thread descheduled in the middle: counted in
 * SWC_BIG, kept out of the sums. */
#define SWC_BIG_TICKS (1UL << 20)

enum { SWC_IDLE, SWC_YIELDED, SWC_SCHED };

typedef struct {
  int state;
  const void *who;               /* the coroutine that yielded */
  unsigned long last;            /* time of the previous boundary */
  unsigned long pend[SWC_NF];    /* the open switch: SWC_CTX .. SWC_PRE_N */
  unsigned long sum[SWC_NF];
} swc_thread_t;

extern __thread swc_thread_t swc_tls;
extern unsigned long swc_total[SWC_NF];   /* process totals, added to by swc_thread_merge */

void swc_init(void);
void swc_thread_merge(void);
void swc_print(void);

static inline void swc_lap(int part)
{
  unsigned long now = SWC_NOW();
  swc_tls.pend[part] += now - swc_tls.last;
  swc_tls.last = now;
}

/* Coroutine, just before aco_yield(). */
static inline void swc_yield_enter(const void *who)
{
  swc_thread_t *s = &swc_tls;
  s->sum[SWC_YIELDS]++;
  for (int i = SWC_CTX; i <= SWC_PRE_N; i++)
    s->pend[i] = 0;
  s->who = who;
  s->state = SWC_YIELDED;
  s->last = SWC_NOW();
}

/* Scheduler, after aco_resume() returns; ended = the coroutine's is_end. */
static inline void swc_sched_enter(int ended)
{
  if (swc_tls.state == SWC_YIELDED && !ended) {
    swc_lap(SWC_CTX);
    swc_tls.state = SWC_SCHED;
  } else {
    swc_tls.state = SWC_IDLE;
  }
}

/* Scheduler, after the random wait. */
static inline void swc_wait_done(void)
{
  if (swc_tls.state == SWC_SCHED)
    swc_lap(SWC_WAIT);
}

/* Scheduler, after the decision. */
static inline void swc_decide_done(void)
{
  if (swc_tls.state == SWC_SCHED)
    swc_lap(SWC_DECIDE);
}

static inline unsigned long swc_pre_begin(void)
{
  return SWC_NOW();
}

static inline void swc_pre_end(unsigned long t0)
{
  if (swc_tls.state == SWC_SCHED) {
    swc_tls.pend[SWC_PRE] += SWC_NOW() - t0;
    swc_tls.pend[SWC_PRE_N]++;
  }
}

/* Coroutine, just after aco_yield() returns. */
static inline void swc_yield_return(const void *who)
{
  swc_thread_t *s = &swc_tls;
  if (s->state == SWC_SCHED) {
    swc_lap(SWC_CTX);
    if (s->pend[SWC_CTX] + s->pend[SWC_WAIT] + s->pend[SWC_DECIDE] >= SWC_BIG_TICKS) {
      s->sum[SWC_BIG]++;
    } else {
      s->sum[SWC_N]++;
      for (int i = SWC_CTX; i <= SWC_PRE_N; i++)
        s->sum[i] += s->pend[i];
      if (who != s->who)
        s->sum[SWC_NDIFF]++;
    }
  }
  s->state = SWC_IDLE;
}

#endif /* SWITCH_STM_COST_PROFILE */
#endif /* _SWITCH_COST_H_ */
