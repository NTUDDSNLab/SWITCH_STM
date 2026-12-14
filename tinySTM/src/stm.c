/*
 * File:
 *   stm.c
 * Author(s):
 *   Pascal Felber <pascal.felber@unine.ch>
 *   Patrick Marlier <patrick.marlier@unine.ch>
 * Description:
 *   STM functions.
 *
 * Copyright (c) 2007-2014.
 *
 * This program is free software; you can redistribute it and/or
 * modify it under the terms of the GNU General Public License
 * as published by the Free Software Foundation, version 2
 * of the License.
 *
 * This program is distributed in the hope that it will be useful,
 * but WITHOUT ANY WARRANTY; without even the implied warranty of
 * MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
 * GNU General Public License for more details.
 *
 * This program has a dual license and can also be distributed
 * under the terms of the MIT license.
 */

#include <stdbool.h>
#include <assert.h>
#include <signal.h>
#include <stdio.h>
#include <string.h>

#include <pthread.h>
#include <sched.h>

#include "stm.h"
#include "stm_internal.h"

#include "utils.h"
#include "atomic.h"
#include "gc.h"

#ifdef SWITCH_STM
#include "switch_table.h"
#include "switcher.h"
bool thread_barrier_exist = false;
unsigned int switching_count = 0;

#endif /* SWITCH_STM*/

#if defined(SWITCH_STM_TIME_PROFILE) || defined(SWITCH_STM_METRIC_PROFILE)
__thread struct timespec run_tx_start_time, run_tx_end_time;
__thread struct timespec switch_start_time, switch_end_time;
__thread struct timespec stage_start_time, stage_end_time;
__thread struct timespec profiling_start_time;

/* Global accumulators for profiling aggregation */
unsigned long long global_commit_time = 0;
unsigned long long global_abort_time = 0;
unsigned long long global_wait_time = 0;
unsigned long long global_switch_time = 0;
unsigned long long global_other_time = 0;
// PSCR Globals
unsigned long long global_switch_tx_count = 0;
unsigned long long global_commit_after_switch_count = 0;

int active_profiling_threads = 0;
#endif

/* ################################################################### *
 * DEFINES
 * ################################################################### */

/* Indexes are defined in stm_internal.h  */
static const char *design_names[] = {
  /* 0 */ "WRITE-BACK (ETL)",
  /* 1 */ "WRITE-BACK (CTL)",
  /* 2 */ "WRITE-THROUGH",
  /* 3 */ "WRITE-MODULAR"
};

static const char *cm_names[] = {
  /* 0 */ "SUICIDE",
  /* 1 */ "DELAY",
  /* 2 */ "BACKOFF",
  /* 3 */ "MODULAR"
};

/* Global variables */
global_t _tinystm =
    { .nb_specific = 0
    , .initialized = 0
#ifdef IRREVOCABLE_ENABLED
    , .irrevocable = 0
#endif /* IRREVOCABLE_ENABLED */
#ifdef SHRINK_ENABLE
    , .wait_count = 0
    , .owned_thread_id = (pthread_t)NULL
#endif /* SHRINK_ENABLE */
    };

/* ################################################################### *
 * TYPES
 * ################################################################### */


/*
 * Transaction nesting is supported in a minimalist way (flat nesting):
 * - When a transaction is started in the context of another
 *   transaction, we simply increment a nesting counter but do not
 *   actually start a new transaction.
 * - The environment to be used for setjmp/longjmp is only returned when
 *   no transaction is active so that it is not overwritten by nested
 *   transactions. This allows for composability as the caller does not
 *   need to know whether it executes inside another transaction.
 * - The commit of a nested transaction simply decrements the nesting
 *   counter. Only the commit of the top-level transaction will actually
 *   carry through updates to shared memory.
 * - An abort of a nested transaction will rollback the top-level
 *   transaction and reset the nesting counter. The call to longjmp will
 *   restart execution before the top-level transaction.
 * Using nested transactions without setjmp/longjmp is not recommended
 * as one would need to explicitly jump back outside of the top-level
 * transaction upon abort of a nested transaction. This breaks
 * composability.
 */

/*
 * Reading from the previous version of locked addresses is implemented
 * by peeking into the write set of the transaction that owns the
 * lock. Each transaction has a unique identifier, updated even upon
 * retry. A special "commit" bit of this identifier is set upon commit,
 * right before writing the values from the redo log to shared memory. A
 * transaction can read a locked address if the identifier of the owner
 * does not change between before and after reading the value and
 * version, and it does not have the commit bit set.
 */

/* ################################################################### *
 * THREAD-LOCAL
 * ################################################################### */

#if defined(TLS_POSIX) || defined(TLS_DARWIN)
/* TODO this may lead to false sharing. */
/* TODO this could be renamed with tinystm prefix */
pthread_key_t thread_tx;
pthread_key_t thread_gc;
#elif defined(TLS_COMPILER)

#ifdef SWITCH_STM
__thread coroutine_array_t * cor_array = NULL;
__thread coroutine_t * cur_cor = NULL;
long switch_numThread;
#ifdef SWITCH_STM_TIME_PROFILE
__thread unsigned long run_tx_time_sum = 0;
__thread unsigned long switch_time_sum = 0;
__thread unsigned long stage1_time_sum = 0;
__thread unsigned long stage2_time_sum = 0;
__thread unsigned long do_switch_count = 0;
__thread unsigned long no_switch_count = 0;
#endif /* SWITCH_STM_TIME_PROFILE */



#else  /* !SWITCH_STM */
__thread stm_tx_t* thread_tx = NULL;
__thread long thread_gc = 0;
#endif /* !SWITCH_STM */

#if defined(SWITCH_STM_TIME_PROFILE) || defined(SWITCH_STM_METRIC_PROFILE)
__thread unsigned long long breakdown_commit_time = 0;
__thread unsigned long long breakdown_abort_time = 0;
__thread unsigned long long breakdown_wait_time = 0;
__thread unsigned long long breakdown_switch_time = 0;
// PSCR Thread-Locals
extern __thread unsigned long long breakdown_switch_tx_count;
extern __thread unsigned long long breakdown_commit_after_switch_count;
extern __thread bool t_just_switched;

#endif /* SWITCH_STM_TIME_PROFILE || SWITCH_STM_METRIC_PROFILE */

#ifdef CONTENTION_INTENSITY
__thread float contention_intensity = 0;
#endif /* CONTENTION_INTENSITY */

#ifdef TM_STATISTICS3
__thread long num_aborted = 0;
__thread long num_committed = 0;
#endif /* TM_STATISTICS3 */
#endif /* defined(TLS_COMPILER) */

/* ################################################################### *
 * STATIC
 * ################################################################### */

#if CM == CM_MODULAR
/*
 * Kill other.
 */
static int
cm_aggressive(struct stm_tx *me, struct stm_tx *other, int conflict)
{
  return KILL_OTHER;
}

/*
 * Kill self.
 */
static int
cm_suicide(struct stm_tx *me, struct stm_tx *other, int conflict)
{
    return KILL_SELF;
}

/*
 * Kill self and wait before restart.
 */
static int
cm_delay(struct stm_tx *me, struct stm_tx *other, int conflict)
{
  return KILL_SELF | DELAY_RESTART;
}

/*
 * Oldest transaction has priority.
 */
static int
cm_timestamp(struct stm_tx *me, struct stm_tx *other, int conflict)
{
  if (me->timestamp < other->timestamp)
    return KILL_OTHER;
  if (me->timestamp == other->timestamp && (uintptr_t)me < (uintptr_t)other)
    return KILL_OTHER;
  return KILL_SELF | DELAY_RESTART;
}

/*
 * Transaction with more work done has priority.
 */
static int
cm_karma(struct stm_tx *me, struct stm_tx *other, int conflict)
{
  unsigned int me_work, other_work;

  me_work = (me->w_set.nb_entries << 1) + me->r_set.nb_entries;
  other_work = (other->w_set.nb_entries << 1) + other->r_set.nb_entries;

  if (me_work > other_work)
    return KILL_OTHER;
  if (me_work == other_work && (uintptr_t)me < (uintptr_t)other)
    return KILL_OTHER;
  return KILL_SELF;
}

/*
 * Transaction with more work done has priority.
 * delay the killed transaction for a period of exponention of difference of priority
 */
#ifdef CM_POLKA
static int
cm_polka(struct stm_tx *me, struct stm_tx *other, int conflict)
{
  /* Abort too many times, kill any enemies encountered */
  if (me->polka_abort_count >= CM_POLKA_MAX_ABORT_TIME){
    other->enemy_tx = me;
    other->polka_backoff = 1<<4;
    return KILL_OTHER; 
  }

  /* same enemy encountered, increase waiting time */
  if (me->enemy_tx == other){
    if(me->polka_backoff < MAX_BACKOFF){
      me->polka_backoff = (me->polka_backoff)<<1;
    }
    return KILL_SELF;
  }

  /* enemy was killed by me, kill enemy again */
  if (other->enemy_tx == me){
    if(other->polka_backoff < MAX_BACKOFF){
      other->polka_backoff = (other->polka_backoff)<<1;
    }
    return KILL_OTHER;
  }

  unsigned int me_work, other_work;

  me_work = (me->w_set.nb_entries << 1) + me->r_set.nb_entries;
  other_work = (other->w_set.nb_entries << 1) + other->r_set.nb_entries;


  /* me work more than enemy, kill other and set the polka_backoff */
  if (me_work > other_work){
      other->enemy_tx = me;
      other->polka_backoff = (me_work - other_work)<<4;
    return KILL_OTHER;
  }

  /* enemy has done more work than me , kill myself and set the polka_backoff */
  me->enemy_tx = other;
  me->polka_backoff = (other_work - me_work)<<4;
  return KILL_SELF;
}
#endif /* CM_POLKA */

struct {
  const char *name;
  int (*f)(stm_tx_t *, stm_tx_t *, int);
} cms[] = {
  { "aggressive", cm_aggressive },
  { "suicide", cm_suicide },
  { "delay", cm_delay },
  { "timestamp", cm_timestamp },
  { "karma", cm_karma },
#ifdef CM_POLKA
  { "polka", cm_polka },
#endif /* CM_POLKA */
  { NULL, NULL }
};
#endif /* CM == CM_MODULAR */

#ifdef SIGNAL_HANDLER
/*
 * Catch signal (to emulate non-faulting load).
 */
static void
signal_catcher(int sig)
{
  sigset_t block_signal;
  stm_tx_t *tx = tls_get_tx();

  /* A fault might only occur upon a load concurrent with a free (read-after-free) */
  PRINT_DEBUG("Caught signal: %d\n", sig);

  /* TODO: TX_KILLED should be also allowed */
  if (tx == NULL || tx->attr.no_retry || GET_STATUS(tx->status) != TX_ACTIVE) {
    /* There is not much we can do: execution will restart at faulty load */
    fprintf(stderr, "Error: invalid memory accessed and no longjmp destination\n");
    exit(1);
  }

  /* Unblock the signal since there is no return to signal handler */
  sigemptyset(&block_signal);
  sigaddset(&block_signal, sig);
  pthread_sigmask(SIG_UNBLOCK, &block_signal, NULL);

  /* Will cause a longjmp */
  stm_rollback(tx, STM_ABORT_SIGNAL);
}
#endif /* SIGNAL_HANDLER */

/* ################################################################### *
 * STM FUNCTIONS
 * ################################################################### */
/* Global profiling summary printer */
#if defined(SWITCH_STM_TIME_PROFILE) || defined(SWITCH_STM_METRIC_PROFILE)
void stm_profiling_print_summary(void) {
    if (global_commit_time > 0 || global_abort_time > 0 || global_other_time > 0 || global_switch_tx_count > 0) {
        printf("DEBUG: PSCR Summary called\n");
        printf("-----------<< PROFILE >>-----------\n");
        printf("Total Commit Time: %llu ms\n", global_commit_time / 1000000);
        printf("Total Abort Time:  %llu ms\n", global_abort_time / 1000000);
        printf("Total Wait Time:   %llu ms\n", global_wait_time / 1000000);
        printf("Total Switch Time: %llu ms\n", global_switch_time / 1000000);
        printf("Total Other Time:  %llu ms\n", global_other_time / 1000000);
        
        printf("Total Switch Count: %llu\n", global_switch_tx_count);
        printf("Total Commit After Switch: %llu\n", global_commit_after_switch_count);
        double pscr = 0;
        if (global_switch_tx_count > 0) {
             pscr = (double)global_commit_after_switch_count / (double)global_switch_tx_count;
        }
        printf("PSCR: %f\n", pscr);
    }
}
#endif

/*
 * Called once (from main) to initialize STM infrastructure.
 */
#ifdef STM_LATENCY_PROFILE
/* Per-thread L/A/W/S histograms. Each thread's set is allocated on first use and
 * linked into a global list (under a mutex); it is never freed, so coroutines that
 * call stm_exit_thread several times cannot double count. The atexit handler (run
 * once, registered in stm_init) merges the list after all threads are done. */
typedef struct stm_lat_set {
  lat_hist_t *h[4];
  struct stm_lat_set *next;
} stm_lat_set_t;
static stm_lat_set_t *stm_lat_sets = NULL;
static pthread_mutex_t stm_lat_mutex = PTHREAD_MUTEX_INITIALIZER;
static __thread stm_lat_set_t *stm_lat_mine = NULL;

lat_hist_t **
stm_lat_thread_hists(void)
{
  if (unlikely(stm_lat_mine == NULL)) {
    stm_lat_set_t *s = (stm_lat_set_t *)xmalloc(sizeof(stm_lat_set_t));
    for (int i = 0; i < 4; i++)
      s->h[i] = (lat_hist_t *)calloc(1, lat_hist_sizeof());
    pthread_mutex_lock(&stm_lat_mutex);
    s->next = stm_lat_sets;
    stm_lat_sets = s;
    pthread_mutex_unlock(&stm_lat_mutex);
    stm_lat_mine = s;
  }
  return stm_lat_mine->h;
}

static void
stm_lat_print_summary(void)
{
  static const char *names[4] = { "L", "A", "W", "S" };
  lat_hist_t *tot[4];
  for (int i = 0; i < 4; i++)
    tot[i] = (lat_hist_t *)calloc(1, lat_hist_sizeof());
  pthread_mutex_lock(&stm_lat_mutex);
  for (stm_lat_set_t *s = stm_lat_sets; s != NULL; s = s->next)
    for (int i = 0; i < 4; i++)
      lat_hist_merge(tot[i], s->h[i]);
  pthread_mutex_unlock(&stm_lat_mutex);
  for (int i = 0; i < 4; i++) {
    lat_hist_print(stdout, names[i], tot[i]);
    free(tot[i]);
  }
  fflush(stdout);
}
#endif /* STM_LATENCY_PROFILE */

_CALLCONV void
#if defined(SHRINK_ENABLE) || defined(ATS_ENABLE)
stm_init(long numThread)
#else  /* !SHRINK_ENABLE || ATS_ENABLE */
stm_init(void)
#endif /* !SHRINK_ENABLE || ATS_ENABLE */
{
#if CM == CM_MODULAR
  char *s;
#endif /* CM == CM_MODULAR */
#ifdef SIGNAL_HANDLER
  struct sigaction act;
#endif /* SIGNAL_HANDLER */

  PRINT_DEBUG("==> stm_init()\n");

  if (_tinystm.initialized)
    return;

  stm_print_config();

  PRINT_DEBUG("\tsizeof(word)=%d\n", (int)sizeof(stm_word_t));

  PRINT_DEBUG("\tVERSION_MAX=0x%lx\n", (unsigned long)VERSION_MAX);

  COMPILE_TIME_ASSERT(sizeof(stm_word_t) == sizeof(void *));
  COMPILE_TIME_ASSERT(sizeof(stm_word_t) == sizeof(atomic_t));

#ifdef EPOCH_GC
  gc_init(stm_get_clock);
#endif /* EPOCH_GC */

#if CM == CM_MODULAR
  s = getenv(VR_THRESHOLD);
  if (s != NULL)
    _tinystm.vr_threshold = (int)strtol(s, NULL, 10);
  else
    _tinystm.vr_threshold = VR_THRESHOLD_DEFAULT;
  PRINT_DEBUG("\tVR_THRESHOLD=%d\n", _tinystm.vr_threshold);
#endif /* CM == CM_MODULAR */

  /* Set locks and clock but should be already to 0 */
  memset((void *)_tinystm.locks, 0, LOCK_ARRAY_SIZE * sizeof(stm_word_t));
  CLOCK = 0;

  stm_quiesce_init();
#ifdef ATS_ENABLE
  _tinystm.global_numThread = numThread;
#endif /* ATS_ENABLE */
#ifdef SHRINK_ENABLE
  _tinystm.global_numThread = numThread;
  stm_shrink_mutex_init();
 #endif /* SHRINK_ENABLE*/
  tls_init();

#ifdef SIGNAL_HANDLER
  if (getenv(NO_SIGNAL_HANDLER) == NULL) {
    /* Catch signals for non-faulting load */
    act.sa_handler = signal_catcher;
    act.sa_flags = 0;
    sigemptyset(&act.sa_mask);
    if (sigaction(SIGBUS, &act, NULL) < 0 || sigaction(SIGSEGV, &act, NULL) < 0) {
      perror("sigaction");
      exit(1);
    }
  }
#endif /* SIGNAL_HANDLER */
  _tinystm.initialized = 1;
#ifdef STM_THROUGHPUT_SAMPLE
  tput_init();
#endif /* STM_THROUGHPUT_SAMPLE */

#if defined(SWITCH_STM_TIME_PROFILE) || defined(SWITCH_STM_METRIC_PROFILE)
  atexit(stm_profiling_print_summary);
#endif
#if defined(SWITCH_STM) && defined(SWITCH_STM_DEBUG_STATS)
  atexit(switch_dbg_print);
#endif /* SWITCH_STM && SWITCH_STM_DEBUG_STATS */
#if defined(SWITCH_STM) && defined(SWITCH_STM_COST_PROFILE)
  swc_init();
  atexit(swc_print);
#endif /* SWITCH_STM && SWITCH_STM_COST_PROFILE */
#ifdef STM_LATENCY_PROFILE
  atexit(stm_lat_print_summary);
#endif /* STM_LATENCY_PROFILE */

#ifdef CM_POLKA
  if(stm_set_parameter("cm_policy", "polka") == 0) {
    printf("WARNING! CAN'T SET CM POLICY TO DECIDED\n");
  }
#endif /* CM_POLKA */

#if defined(SWITCH_STM) && CM == CM_MODULAR
  if(stm_set_parameter("cm_policy", "suicide") == 0) {
    printf("WARNING! CAN'T SET CM POLICY TO DECIDED\n");
  }
#endif /* SWITCH_STM */

}

/*
 * Called once (from main) to clean up STM infrastructure.
 */
_CALLCONV void
stm_exit(void)
{
  PRINT_DEBUG("==> stm_exit()\n");

  if (!_tinystm.initialized)
    return;

  tls_exit();
#ifdef SHRINK_ENABLE
  stm_shrink_mutex_exit();
#endif /* SHRINK_ENABLE */

  stm_quiesce_exit();

#ifdef STM_THROUGHPUT_SAMPLE
  tput_finish(stdout);
#endif /* STM_THROUGHPUT_SAMPLE */

#ifdef EPOCH_GC
  gc_exit();
#endif /* EPOCH_GC */

  _tinystm.initialized = 0;
}

/*
 * Called by the CURRENT thread to initialize thread-local STM data.
 */

#ifdef SWITCH_STM
#ifdef SWITCH_STM
void switch_worker(void){
    return;
}
#endif
#endif

#if defined(SWITCH_STM) && SCHEDULE_POLICY >= 4
/*
 * Switcher-side conflict precheck of a pending coroutine's transaction (policies >= 4):
 * 1 iff an entry of its predicted read or write set is write-locked. The pending
 * coroutine is suspended in stm_rollback and owns no locks, so the owner is another
 * thread. A transaction that has not aborted yet has empty predicted sets.
 */
int stm_tx_predicted_conflict(struct stm_tx *tx)
{
  if (tx == NULL)
    return 0;
  pred_entry_t *p = tx->pred_r_set.entries;
  for (unsigned int i = 0; i < tx->pred_r_set.nb_entries; i++, p++) {
    if (LOCK_GET_WRITE(ATOMIC_LOAD(p->lock)))
      return 1;
  }
  p = tx->pred_w_set.entries;
  for (unsigned int i = 0; i < tx->pred_w_set.nb_entries; i++, p++) {
    if (LOCK_GET_WRITE(ATOMIC_LOAD(p->lock)))
      return 1;
  }
  return 0;
}
#endif /* SWITCH_STM && SCHEDULE_POLICY >= 4 */

_CALLCONV struct stm_tx *
stm_init_thread(void)
{
#ifdef SWITCH_STM
  if (cur_cor == NULL) {
    // Pass address of cor_array pointer, and valid function pointer
    switcher_init(&cor_array, switch_worker);
    if (cor_array) {
         cur_cor = coroutine_array_get(cor_array, 0);
    }
  }
#endif /* SWITCH_STM */
  stm_tx_t *tx = int_stm_init_thread();
  return tx;
}

/*
 * Called by the CURRENT thread to cleanup thread-local STM data.
 */
_CALLCONV void
stm_exit_thread(void)
{
  TX_GET;
#if defined(SWITCH_STM_TIME_PROFILE) || defined(SWITCH_STM_METRIC_PROFILE)
//   printf("Thread %p: Commit Time: %llu, Abort Time: %llu, Wait Time: %llu, Switch Time: %llu\n", (void*)pthread_self(), breakdown_commit_time, breakdown_abort_time, breakdown_wait_time, breakdown_switch_time);
#endif
  int_stm_exit_thread(tx);
}

_CALLCONV void
stm_exit_thread_tx(stm_tx_t *tx)
{
  int_stm_exit_thread(tx);
}

/*
 * Called by the CURRENT thread to start a transaction.
 */
_CALLCONV sigjmp_buf *
stm_start(stm_tx_attr_t attr)
{
  TX_GET;
#ifdef SWITCH_STM
  if(cur_cor == NULL){
      //If cur_cor is NULL, it means this thread is just created (main thread)
      //So we need to switch to the switcher logic (which runs coroutines)
      switcher_run(&cor_array);
      // Logic after return?
  }
#endif 
  return int_stm_start(tx, attr);
}

_CALLCONV sigjmp_buf *
stm_start_tx(stm_tx_t *tx, stm_tx_attr_t attr)
{
  return int_stm_start(tx, attr);
}

/*
 * Called by the CURRENT thread to commit a transaction.
 */
_CALLCONV int
stm_commit(void)
{
  TX_GET;
  int ret = int_stm_commit(tx);
#if defined(SWITCH_STM_TIME_PROFILE) || defined(SWITCH_STM_METRIC_PROFILE)
#ifdef SWITCH_STM
  if (ret == 1 && t_just_switched) {
       breakdown_commit_after_switch_count++;
       t_just_switched = false;
  }
#endif
#endif
  return ret;
}

_CALLCONV int
stm_commit_tx(stm_tx_t *tx)
{
  return int_stm_commit(tx);
}

/*
 * Called by the CURRENT thread to abort a transaction.
 */
_CALLCONV void
stm_abort(int reason)
{
  TX_GET;
  stm_rollback(tx, reason | STM_ABORT_EXPLICIT);
}

_CALLCONV void
stm_abort_tx(stm_tx_t *tx, int reason)
{
  stm_rollback(tx, reason | STM_ABORT_EXPLICIT);
}

/*
 * Called by the CURRENT thread to load a word-sized value.
 */
_CALLCONV ALIGNED stm_word_t
stm_load(volatile stm_word_t *addr)
{
  TX_GET;
  return int_stm_load(tx, addr);
}

_CALLCONV stm_word_t
stm_load_tx(stm_tx_t *tx, volatile stm_word_t *addr)
{
  return int_stm_load(tx, addr);
}

/*
 * Called by the CURRENT thread to store a word-sized value.
 */
_CALLCONV ALIGNED void
stm_store(volatile stm_word_t *addr, stm_word_t value)
{
  TX_GET;
  int_stm_store(tx, addr, value);
}

_CALLCONV void
stm_store_tx(stm_tx_t *tx, volatile stm_word_t *addr, stm_word_t value)
{
  int_stm_store(tx, addr, value);
}

/*
 * Called by the CURRENT thread to store part of a word-sized value.
 */
_CALLCONV ALIGNED void
stm_store2(volatile stm_word_t *addr, stm_word_t value, stm_word_t mask)
{
  TX_GET;
  int_stm_store2(tx, addr, value, mask);
}

_CALLCONV void
stm_store2_tx(stm_tx_t *tx, volatile stm_word_t *addr, stm_word_t value, stm_word_t mask)
{
  int_stm_store2(tx, addr, value, mask);
}

/*
 * Called by the CURRENT thread to inquire about the status of a transaction.
 */
_CALLCONV int
stm_active(void)
{
  TX_GET;
  return int_stm_active(tx);
}

_CALLCONV int
stm_active_tx(stm_tx_t *tx)
{
  return int_stm_active(tx);
}

/*
 * Called by the CURRENT thread to inquire about the status of a transaction.
 */
_CALLCONV int
stm_aborted(void)
{
  TX_GET;
  return int_stm_aborted(tx);
}

_CALLCONV int
stm_aborted_tx(stm_tx_t *tx)
{
  return int_stm_aborted(tx);
}

/*
 * Called by the CURRENT thread to inquire about the status of a transaction.
 */
_CALLCONV int
stm_irrevocable(void)
{
  TX_GET;
  return int_stm_irrevocable(tx);
}

_CALLCONV int
stm_irrevocable_tx(stm_tx_t *tx)
{
  return int_stm_irrevocable(tx);
}

/*
 * Called by the CURRENT thread to inquire about the status of a transaction.
 */
_CALLCONV int
stm_killed(void)
{
  TX_GET;
  return int_stm_killed(tx);
}

_CALLCONV int
stm_killed_tx(stm_tx_t *tx)
{
  return int_stm_killed(tx);
}

/*
 * Called by the CURRENT thread to obtain an environment for setjmp/longjmp.
 */
_CALLCONV sigjmp_buf *
stm_get_env(void)
{
  TX_GET;
  return int_stm_get_env(tx);
}

_CALLCONV sigjmp_buf *
stm_get_env_tx(stm_tx_t *tx)
{
  return int_stm_get_env(tx);
}

/*
 * Get transaction attributes.
 */
_CALLCONV stm_tx_attr_t
stm_get_attributes(void)
{
  TX_GET;
  assert (tx != NULL);
  return tx->attr;
}

/*
 * Get transaction attributes from a specifc transaction.
 */
_CALLCONV stm_tx_attr_t
stm_get_attributes_tx(struct stm_tx *tx)
{
  assert (tx != NULL);
  return tx->attr;
}

/*
 * Return statistics about a thread/transaction.
 */
_CALLCONV int
stm_get_stats(const char *name, void *val)
{
  TX_GET;
  return int_stm_get_stats(tx, name, val);
}

_CALLCONV int
stm_get_stats_tx(stm_tx_t *tx, const char *name, void *val)
{
  return int_stm_get_stats(tx, name, val);
}

/*
 * Return STM parameters.
 */
_CALLCONV int
stm_get_parameter(const char *name, void *val)
{
  if (strcmp("contention_manager", name) == 0) {
    *(const char **)val = cm_names[CM];
    return 1;
  }
  if (strcmp("design", name) == 0) {
    *(const char **)val = design_names[DESIGN];
    return 1;
  }
  if (strcmp("initial_rw_set_size", name) == 0) {
    *(int *)val = RW_SET_SIZE;
    return 1;
  }
#if CM == CM_BACKOFF
  if (strcmp("min_backoff", name) == 0) {
    *(unsigned long *)val = MIN_BACKOFF;
    return 1;
  }
  if (strcmp("max_backoff", name) == 0) {
    *(unsigned long *)val = MAX_BACKOFF;
    return 1;
  }
#endif /* CM == CM_BACKOFF */
#if CM == CM_MODULAR
  if (strcmp("vr_threshold", name) == 0) {
    *(int *)val = _tinystm.vr_threshold;
    return 1;
  }
  if (strcmp("cm_policy", name) == 0){
    *(const char **)val = _tinystm.cm_policy;
    return 1;
  }
#endif /* CM == CM_MODULAR */
#ifdef COMPILE_FLAGS
  if (strcmp("compile_flags", name) == 0) {
    *(const char **)val = XSTR(COMPILE_FLAGS);
    return 1;
  }
#endif /* COMPILE_FLAGS */
  return 0;
}

/*
 * Set STM parameters.
 */
_CALLCONV int
stm_set_parameter(const char *name, void *val)
{
#if CM == CM_MODULAR
  int i;
  if (strcmp("cm_policy", name) == 0) {
    for (i = 0; cms[i].name != NULL; i++) {
      if (strcasecmp(cms[i].name, (const char *)val) == 0) {
        _tinystm.contention_manager = cms[i].f;
        _tinystm.cm_policy = cms[i].name;
        return 1;
      }
    }
    return 0;
  }
  if (strcmp("cm_function", name) == 0) {
    _tinystm.contention_manager = (int (*)(stm_tx_t *, stm_tx_t *, int))val;
    return 1;
  }
  if (strcmp("vr_threshold", name) == 0) {
    _tinystm.vr_threshold = *(int *)val;
    return 1;
  }
#endif /* CM == CM_MODULAR */
  return 0;
}

/*
 * Create transaction-specific data (return -1 on error).
 */
_CALLCONV int
stm_create_specific(void)
{
  if (_tinystm.nb_specific >= MAX_SPECIFIC) {
    fprintf(stderr, "Error: maximum number of specific slots reached\n");
    return -1;
  }
  return _tinystm.nb_specific++;
}

/*
 * Store transaction-specific data.
 */
_CALLCONV void
stm_set_specific(int key, void *data)
{
  TX_GET;
  int_stm_set_specific(tx, key, data);
}

/*
 * Store transaction-specific data to a specifc transaction.
 */
_CALLCONV void
stm_set_specific_tx(stm_tx_t *tx, int key, void *data)
{
  int_stm_set_specific(tx, key, data);
}


/*
 * Fetch transaction-specific data.
 */
_CALLCONV void *
stm_get_specific(int key)
{
  TX_GET;
  return int_stm_get_specific(tx, key);
}

/*
 * Fetch transaction-specific data from a specific transaction.
 */
_CALLCONV void *
stm_get_specific_tx(stm_tx_t *tx, int key)
{
  return int_stm_get_specific(tx, key);
}

/*
 * Register callbacks for an external module (must be called before creating transactions).
 */
_CALLCONV int
stm_register(void (*on_thread_init)(void *arg),
             void (*on_thread_exit)(void *arg),
             void (*on_start)(void *arg),
             void (*on_precommit)(void *arg),
             void (*on_commit)(void *arg),
             void (*on_abort)(void *arg),
             void *arg)
{
  if ((on_thread_init != NULL && _tinystm.nb_init_cb >= MAX_CB) ||
      (on_thread_exit != NULL && _tinystm.nb_exit_cb >= MAX_CB) ||
      (on_start != NULL && _tinystm.nb_start_cb >= MAX_CB) ||
      (on_precommit != NULL && _tinystm.nb_precommit_cb >= MAX_CB) ||
      (on_commit != NULL && _tinystm.nb_commit_cb >= MAX_CB) ||
      (on_abort != NULL && _tinystm.nb_abort_cb >= MAX_CB)) {
    fprintf(stderr, "Error: maximum number of modules reached\n");
    return 0;
  }
  /* New callback */
  if (on_thread_init != NULL) {
    _tinystm.init_cb[_tinystm.nb_init_cb].f = on_thread_init;
    _tinystm.init_cb[_tinystm.nb_init_cb++].arg = arg;
  }
  /* Delete callback */
  if (on_thread_exit != NULL) {
    _tinystm.exit_cb[_tinystm.nb_exit_cb].f = on_thread_exit;
    _tinystm.exit_cb[_tinystm.nb_exit_cb++].arg = arg;
  }
  /* Start callback */
  if (on_start != NULL) {
    _tinystm.start_cb[_tinystm.nb_start_cb].f = on_start;
    _tinystm.start_cb[_tinystm.nb_start_cb++].arg = arg;
  }
  /* Pre-commit callback */
  if (on_precommit != NULL) {
    _tinystm.precommit_cb[_tinystm.nb_precommit_cb].f = on_precommit;
    _tinystm.precommit_cb[_tinystm.nb_precommit_cb++].arg = arg;
  }
  /* Commit callback */
  if (on_commit != NULL) {
    _tinystm.commit_cb[_tinystm.nb_commit_cb].f = on_commit;
    _tinystm.commit_cb[_tinystm.nb_commit_cb++].arg = arg;
  }
  /* Abort callback */
  if (on_abort != NULL) {
    _tinystm.abort_cb[_tinystm.nb_abort_cb].f = on_abort;
    _tinystm.abort_cb[_tinystm.nb_abort_cb++].arg = arg;
  }

  return 1;
}

/*
 * Called by the CURRENT thread to load a word-sized value in a unit transaction.
 */
_CALLCONV stm_word_t
stm_unit_load(volatile stm_word_t *addr, stm_word_t *timestamp)
{
#ifdef UNIT_TX
  volatile stm_word_t *lock;
  stm_word_t l, l2, value;

  PRINT_DEBUG2("==> stm_unit_load(a=%p)\n", addr);

  /* Get reference to lock */
  lock = GET_LOCK(addr);

  /* Read lock, value, lock */
 restart:
  l = ATOMIC_LOAD_ACQ(lock);
 restart_no_load:
  if (LOCK_GET_OWNED(l)) {
    /* Locked: wait until lock is free */
#ifdef WAIT_YIELD
    sched_yield();
#endif /* WAIT_YIELD */
    goto restart;
  }
  /* Not locked */
  value = ATOMIC_LOAD_ACQ(addr);
  l2 = ATOMIC_LOAD_ACQ(lock);
  if (l != l2) {
    l = l2;
    goto restart_no_load;
  }

  if (timestamp != NULL)
    *timestamp = LOCK_GET_TIMESTAMP(l);

  return value;
#else /* ! UNIT_TX */
  fprintf(stderr, "Unit transaction is not enabled\n");
  exit(-1);
  return 1;
#endif /* ! UNIT_TX */
}

/*
 * Store a word-sized value in a unit transaction.
 */
static INLINE int
stm_unit_write(volatile stm_word_t *addr, stm_word_t value, stm_word_t mask, stm_word_t *timestamp)
{
#ifdef UNIT_TX
  volatile stm_word_t *lock;
  stm_word_t l;

  PRINT_DEBUG2("==> stm_unit_write(a=%p,d=%p-%lu,m=0x%lx)\n",
               addr, (void *)value, (unsigned long)value, (unsigned long)mask);

  /* Get reference to lock */
  lock = GET_LOCK(addr);

  /* Try to acquire lock */
 restart:
  l = ATOMIC_LOAD_ACQ(lock);
  if (LOCK_GET_OWNED(l)) {
    /* Locked: wait until lock is free */
#ifdef WAIT_YIELD
    sched_yield();
#endif /* WAIT_YIELD */
    goto restart;
  }
  /* Not locked */
  if (timestamp != NULL && LOCK_GET_TIMESTAMP(l) > *timestamp) {
    /* Return current timestamp */
    *timestamp = LOCK_GET_TIMESTAMP(l);
    return 0;
  }
  /* TODO: would need to store thread ID to be able to kill it (for wait freedom) */
  if (ATOMIC_CAS_FULL(lock, l, LOCK_UNIT) == 0)
    goto restart;
  ATOMIC_STORE(addr, value);
  /* Update timestamp with newer value (may exceed VERSION_MAX by up to MAX_THREADS) */
  l = FETCH_INC_CLOCK + 1;
  if (timestamp != NULL)
    *timestamp = l;
  /* Make sure that lock release becomes visible */
  ATOMIC_STORE_REL(lock, LOCK_SET_TIMESTAMP(l));
  if (unlikely(l >= VERSION_MAX)) {
    /* Block all transactions and reset clock (current thread is not in active transaction) */
    stm_quiesce_barrier(NULL, rollover_clock, NULL);
  }
  return 1;
#else /* ! UNIT_TX */
  fprintf(stderr, "Unit transaction is not enabled\n");
  exit(-1);
  return 1;
#endif /* ! UNIT_TX */
}

/*
 * Called by the CURRENT thread to store a word-sized value in a unit transaction.
 */
_CALLCONV int
stm_unit_store(volatile stm_word_t *addr, stm_word_t value, stm_word_t *timestamp)
{
  return stm_unit_write(addr, value, ~(stm_word_t)0, timestamp);
}

/*
 * Called by the CURRENT thread to store part of a word-sized value in a unit transaction.
 */
_CALLCONV int
stm_unit_store2(volatile stm_word_t *addr, stm_word_t value, stm_word_t mask, stm_word_t *timestamp)
{
  return stm_unit_write(addr, value, mask, timestamp);
}

/*
 * Enable or disable extensions and set upper bound on snapshot.
 */
static INLINE void
int_stm_set_extension(stm_tx_t *tx, int enable, stm_word_t *timestamp)
{
#ifdef UNIT_TX
  tx->attr.no_extend = !enable;
  if (timestamp != NULL && *timestamp < tx->end)
    tx->end = *timestamp;
#else /* ! UNIT_TX */
  fprintf(stderr, "Unit transaction is not enabled\n");
  exit(-1);
#endif /* ! UNIT_TX */
}

_CALLCONV void
stm_set_extension(int enable, stm_word_t *timestamp)
{
  TX_GET;
  int_stm_set_extension(tx, enable, timestamp);
}

_CALLCONV void
stm_set_extension_tx(stm_tx_t *tx, int enable, stm_word_t *timestamp)
{
  int_stm_set_extension(tx, enable, timestamp);
}

/*
 * Get curent value of global clock.
 */
_CALLCONV stm_word_t
stm_get_clock(void)
{
  return GET_CLOCK;
}

/*
 * Get current transaction descriptor.
 */
_CALLCONV stm_tx_t *
stm_current_tx(void)
{
  return tls_get_tx();
}

/* ################################################################### *
 * UNDOCUMENTED STM FUNCTIONS (USE WITH CARE!)
 * ################################################################### */

#ifdef CONFLICT_TRACKING
/*
 * Get thread identifier of other transaction.
 */
_CALLCONV int
stm_get_thread_id(stm_tx_t *tx, pthread_t *id)
{
  *id = tx->thread_id;
  return 1;
}

/*
 * Set global conflict callback.
 */
_CALLCONV int
stm_set_conflict_cb(void (*on_conflict)(stm_tx_t *tx1, stm_tx_t *tx2))
{
  _tinystm.conflict_cb = on_conflict;
  return 1;
}
#endif /* CONFLICT_TRACKING */

/*
 * Set the CURRENT transaction as irrevocable.
 */
static INLINE int
int_stm_set_irrevocable(stm_tx_t *tx, int serial)
{
#ifdef IRREVOCABLE_ENABLED
# if CM == CM_MODULAR
  stm_word_t t;
# endif /* CM == CM_MODULAR */

  if (!IS_ACTIVE(tx->status) && serial != -1) {
    /* Request irrevocability outside of a transaction or in abort handler (for next execution) */
    tx->irrevocable = 1 + (serial ? 0x08 : 0);
    return 0;
  }

  /* Are we already in irrevocable mode? */
  if ((tx->irrevocable & 0x07) == 3) {
    return 1;
  }

  if (tx->irrevocable == 0) {
    /* Acquire irrevocability for the first time */
    tx->irrevocable = 1 + (serial ? 0x08 : 0);
    /* Try acquiring global lock */
    if (_tinystm.irrevocable == 1 || ATOMIC_CAS_FULL(&_tinystm.irrevocable, 0, 1) == 0) {
      /* Transaction will acquire irrevocability after rollback */
      stm_rollback(tx, STM_ABORT_IRREVOCABLE);
      return 0;
    }
    /* Success: remember we have the lock */
    tx->irrevocable++;
    /* Try validating transaction */
#if DESIGN == WRITE_BACK_ETL
    if (!stm_wbetl_validate(tx)) {
      stm_rollback(tx, STM_ABORT_VALIDATE);
      return 0;
    }
#elif DESIGN == WRITE_BACK_CTL
    if (!stm_wbctl_validate(tx)) {
      stm_rollback(tx, STM_ABORT_VALIDATE);
      return 0;
    }
#elif DESIGN == WRITE_THROUGH
    if (!stm_wt_validate(tx)) {
      stm_rollback(tx, STM_ABORT_VALIDATE);
      return 0;
    }
#elif DESIGN == MODULAR
    if ((tx->attr.id == WRITE_BACK_CTL && stm_wbctl_validate(tx))
       || (tx->attr.id == WRITE_THROUGH && stm_wt_validate(tx))
       || (tx->attr.id != WRITE_BACK_CTL && tx->attr.id != WRITE_THROUGH && stm_wbetl_validate(tx))) {
      stm_rollback(tx, STM_ABORT_VALIDATE);
      return 0;
    }
#endif /* DESIGN == MODULAR */

# if CM == CM_MODULAR
   /* We might still abort if we cannot set status (e.g., we are being killed) */
    t = tx->status;
    if (GET_STATUS(t) != TX_ACTIVE || ATOMIC_CAS_FULL(&tx->status, t, t + (TX_IRREVOCABLE - TX_ACTIVE)) == 0) {
      stm_rollback(tx, STM_ABORT_KILLED);
      return 0;
    }
# endif /* CM == CM_MODULAR */
    if (serial && tx->w_set.nb_entries != 0) {
      /* TODO: or commit the transaction when we have the irrevocability. */
      /* Don't mix transactional and direct accesses => restart with direct accesses */
      stm_rollback(tx, STM_ABORT_IRREVOCABLE);
      return 0;
    }
  } else if ((tx->irrevocable & 0x07) == 1) {
    /* Acquire irrevocability after restart (no need to validate) */
    while (_tinystm.irrevocable == 1 || ATOMIC_CAS_FULL(&_tinystm.irrevocable, 0, 1) == 0)
      ;
    /* Success: remember we have the lock */
    tx->irrevocable++;
  }
  assert((tx->irrevocable & 0x07) == 2);

  /* Are we in serial irrevocable mode? */
  if ((tx->irrevocable & 0x08) != 0) {
    /* Stop all other threads */
    if (stm_quiesce(tx, 1) != 0) {
      /* Another thread is quiescing and we are active (trying to acquire irrevocability) */
      assert(serial != -1);
      stm_rollback(tx, STM_ABORT_IRREVOCABLE);
      return 0;
    }
  }

  /* We are in irrevocable mode */
  tx->irrevocable++;

#else /* ! IRREVOCABLE_ENABLED */
  fprintf(stderr, "Irrevocability is not supported in this configuration\n");
  exit(-1);
#endif /* ! IRREVOCABLE_ENABLED */
  return 1;
}

_CALLCONV NOINLINE int
stm_set_irrevocable(int serial)
{
  TX_GET;
  return int_stm_set_irrevocable(tx, serial);
}

_CALLCONV NOINLINE int
stm_set_irrevocable_tx(stm_tx_t *tx, int serial)
{
  return int_stm_set_irrevocable(tx, serial);
}

/*
 * Increment the value of global clock (Only for TinySTM developers).
 */
void
stm_inc_clock(void)
{
  FETCH_INC_CLOCK;
}

#if defined(SWITCH_STM_TIME_PROFILE) || defined(SWITCH_STM_METRIC_PROFILE)
void stm_profiling_thread_init(void) {
    clock_gettime(CLOCK_MONOTONIC, &profiling_start_time);
    breakdown_commit_time = 0;
    breakdown_abort_time = 0;
    breakdown_wait_time = 0;
    breakdown_switch_time = 0;
#ifdef SWITCH_STM
    breakdown_switch_tx_count = 0;
    breakdown_commit_after_switch_count = 0;
#endif
    // Atomically increment active thread count
    __sync_fetch_and_add(&active_profiling_threads, 1);
}

void stm_profiling_thread_shutdown(void) {
    struct timespec now;
    clock_gettime(CLOCK_MONOTONIC, &now);
    unsigned long long total_time = (unsigned long long)((now.tv_sec - profiling_start_time.tv_sec) * 1000000000ULL + (now.tv_nsec - profiling_start_time.tv_nsec));
    
    unsigned long long summed_breakdown = breakdown_commit_time + breakdown_abort_time + breakdown_wait_time + breakdown_switch_time;
    unsigned long long other_time = 0;
    if (total_time >= summed_breakdown) {
        other_time = total_time - summed_breakdown;
    } else {
        other_time = total_time - summed_breakdown; // Let it underflow if it must, or clamp? Sticking to raw math.
    }

    // Print in ms granularity
    /*
    printf("Thread: %p, Commit: %llu, Abort: %llu, Wait: %llu, Switch: %llu, Other: %llu\n", 
            (void *)pthread_self(), 
            breakdown_commit_time / 1000000ULL, 
            breakdown_abort_time / 1000000ULL, 
            breakdown_wait_time / 1000000ULL, 
            breakdown_switch_time / 1000000ULL, 
            other_time / 1000000ULL);
    */

    // Atomic aggregation
    __sync_fetch_and_add(&global_commit_time, breakdown_commit_time);
    __sync_fetch_and_add(&global_abort_time, breakdown_abort_time);
    __sync_fetch_and_add(&global_wait_time, breakdown_wait_time);
    __sync_fetch_and_add(&global_switch_time, breakdown_switch_time);
    __sync_fetch_and_add(&global_other_time, other_time);

#ifdef SWITCH_STM
    __sync_fetch_and_add(&global_switch_tx_count, breakdown_switch_tx_count);
    __sync_fetch_and_add(&global_commit_after_switch_count, breakdown_commit_after_switch_count);
#endif

    // Atomically decrement active thread count
    __sync_sub_and_fetch(&active_profiling_threads, 1);
}
#endif
