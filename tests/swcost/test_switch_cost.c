/* Unit tests of the switch cost profile's state machine (tinySTM/src/switch_cost.h).
 * Built with -DSWC_TEST_CLOCK: the test sets the time. */
#include <pthread.h>
#include <stdio.h>
#include <string.h>
#include "switch_cost.h"

unsigned long swc_test_clock;

static int A_, B_;
#define A (&A_)
#define B (&B_)

static void at(unsigned long t) { swc_test_clock = t; }

static const char *const names[SWC_NF] = {"yields", "n", "big", "n_diff", "ctx", "wait",
                                          "decide", "pre", "pre_n"};

/* merges this thread's sums, then compares the process totals; 0 = equal */
static int expect(unsigned long yields, unsigned long n, unsigned long big, unsigned long n_diff,
                  unsigned long ctx, unsigned long wait, unsigned long decide, unsigned long pre,
                  unsigned long pre_n)
{
  unsigned long want[SWC_NF] = {yields, n, big, n_diff, ctx, wait, decide, pre, pre_n};
  int bad = 0;
  swc_thread_merge();
  for (int i = 0; i < SWC_NF; i++)
    if (swc_total[i] != want[i]) {
      printf("  %s: got %lu, want %lu\n", names[i], swc_total[i], want[i]);
      bad = 1;
    }
  return bad;
}

static void stage2_switch(void)
{
  at(100); swc_yield_enter(A);
  at(110); swc_sched_enter(0);
  at(125); swc_yield_return(A);
}

static int test_same_coroutine(void)
{
  at(100); swc_yield_enter(A);
  at(130); swc_sched_enter(0);
  at(150); swc_wait_done();
  at(155); unsigned long t0 = swc_pre_begin();
  at(165); swc_pre_end(t0);
  at(190); swc_decide_done();
  at(200); swc_yield_return(A);
  return expect(1, 1, 0, 0, 40, 20, 40, 10, 1);
}

static int test_other_coroutine(void)
{
  at(100); swc_yield_enter(A);
  at(130); swc_sched_enter(0);
  at(150); swc_wait_done();
  at(155); unsigned long t0 = swc_pre_begin();
  at(165); swc_pre_end(t0);
  at(190); swc_decide_done();
  at(200); swc_yield_return(B);
  return expect(1, 1, 0, 1, 40, 20, 40, 10, 1);
}

static int test_fresh_coroutine_is_dropped(void)
{
  at(100); swc_yield_enter(A);
  at(110); swc_sched_enter(0);
  at(120); swc_wait_done();
  at(130); swc_decide_done();
  /* the scheduler resumed B, which had not started; B runs until 5000, then aborts */
  at(5000); swc_yield_enter(B);
  at(5010); swc_sched_enter(0);
  at(5020); swc_wait_done();
  at(5030); swc_decide_done();
  at(5040); swc_yield_return(A);
  return expect(2, 1, 0, 1, 20, 10, 10, 0, 0);
}

static int test_finished_coroutine_is_dropped(void)
{
  at(100); swc_yield_enter(A);
  at(110); swc_sched_enter(0);
  at(120); swc_wait_done();
  at(130); swc_decide_done();
  at(9000); swc_sched_enter(1);     /* B, not started before, ran to its end */
  at(9010); swc_yield_return(A);    /* second stage resumes A: no switch is open */
  return expect(1, 0, 0, 0, 0, 0, 0, 0, 0);
}

static int test_stage2_switch_has_only_ctx(void)
{
  stage2_switch();
  return expect(1, 1, 0, 0, 25, 0, 0, 0, 0);
}

static int test_big_switch_is_counted_apart(void)
{
  at(0); swc_yield_enter(A);
  at(10); swc_sched_enter(0);
  at(10 + SWC_BIG_TICKS - 10); swc_wait_done(); swc_decide_done(); swc_yield_return(A);  /* 2^20 */
  at(0); swc_yield_enter(A);
  at(10); swc_sched_enter(0);
  at(10 + SWC_BIG_TICKS - 11); swc_wait_done(); swc_decide_done(); swc_yield_return(A);  /* 2^20 - 1 */
  return expect(2, 1, 1, 0, 10, SWC_BIG_TICKS - 11, 0, 0, 0);
}

static int test_precheck_outside_a_switch_is_ignored(void)
{
  at(50); unsigned long t0 = swc_pre_begin();
  at(60); swc_pre_end(t0);
  at(100); swc_yield_enter(A);
  at(110); swc_sched_enter(0);
  at(120); swc_yield_return(A);
  return expect(1, 1, 0, 0, 20, 0, 0, 0, 0);
}

static int test_merge_resets_thread_sums(void)
{
  stage2_switch();
  swc_thread_merge();
  return expect(1, 1, 0, 0, 25, 0, 0, 0, 0);
}

static void *one_switch(void *arg)
{
  (void)arg;
  stage2_switch();
  swc_thread_merge();
  return NULL;
}

static int test_two_threads_merge(void)
{
  for (int i = 0; i < 2; i++) {     /* one after the other: they share the test clock */
    pthread_t t;
    pthread_create(&t, NULL, one_switch, NULL);
    pthread_join(t, NULL);
  }
  return expect(2, 2, 0, 0, 50, 0, 0, 0, 0);
}

#define RUN(t) do { memset(swc_total, 0, sizeof(swc_total)); \
                    if (t()) { printf("FAIL %s\n", #t); rc = 1; } else printf("PASS %s\n", #t); } while (0)

int main(void)
{
  int rc = 0;
  RUN(test_same_coroutine);
  RUN(test_other_coroutine);
  RUN(test_fresh_coroutine_is_dropped);
  RUN(test_finished_coroutine_is_dropped);
  RUN(test_stage2_switch_has_only_ctx);
  RUN(test_big_switch_is_counted_apart);
  RUN(test_precheck_outside_a_switch_is_ignored);
  RUN(test_merge_resets_thread_sums);
  RUN(test_two_threads_merge);
  swc_init();
  swc_print();
  puts(rc ? "SOME FAILED" : "ALL PASS");
  return rc;
}
