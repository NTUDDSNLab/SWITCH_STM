/*
 * File: switch_cost.c
 * Description: Per-thread state, totals and the SWCOST record of the switch cost profile
 *              (switch_cost.h). Empty without SWITCH_STM_COST_PROFILE.
 */
#ifdef SWITCH_STM_COST_PROFILE
#include <stdio.h>
#include <time.h>
#include "switch_cost.h"

__thread swc_thread_t swc_tls;
unsigned long swc_total[SWC_NF];

static unsigned long swc_tsc0;
static struct timespec swc_time0;

void swc_init(void)
{
  clock_gettime(CLOCK_MONOTONIC, &swc_time0);
  swc_tsc0 = SWC_NOW();
}

void swc_thread_merge(void)
{
  for (int i = 0; i < SWC_NF; i++) {
    __atomic_fetch_add(&swc_total[i], swc_tls.sum[i], __ATOMIC_RELAXED);
    swc_tls.sum[i] = 0;
  }
}

void swc_print(void)
{
  static const char *const names[SWC_NF] = {"yields", "n", "big", "n_diff", "ctx_ticks",
                                            "wait_ticks", "decide_ticks", "pre_ticks", "pre_n"};
  /* what one clock read adds to an interval: the smallest of 1000 back-to-back intervals */
  unsigned long stamp = ~0UL;
  for (int i = 0; i < 1000; i++) {
    unsigned long a = SWC_NOW();
    unsigned long d = SWC_NOW() - a;
    if (d < stamp)
      stamp = d;
  }
  struct timespec t1;
  clock_gettime(CLOCK_MONOTONIC, &t1);
  unsigned long ticks = SWC_NOW() - swc_tsc0;
  double ns = (t1.tv_sec - swc_time0.tv_sec) * 1e9 + (t1.tv_nsec - swc_time0.tv_nsec);
  printf("SWCOST");
  for (int i = 0; i < SWC_NF; i++)
    printf(" %s=%lu", names[i], __atomic_load_n(&swc_total[i], __ATOMIC_RELAXED));
  printf(" stamp_ticks=%lu tsc_khz=%lu\n", stamp, ns > 0 ? (unsigned long)(ticks * 1e6 / ns) : 0UL);
}
#endif /* SWITCH_STM_COST_PROFILE */
