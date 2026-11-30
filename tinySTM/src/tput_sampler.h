/*
 * File: tput_sampler.h
 * Description: Throughput time-series sampler (STM_THROUGHPUT_SAMPLE). Depends only on
 *              pthread and libc, so it can be copied verbatim into other STMs.
 *
 * Each OS thread owns a cache-line-padded slot of commit/abort counters (claimed lazily).
 * A sampler pthread reads all slots every STM_SAMPLE_US microseconds (default 10000) into
 * an in-memory buffer; tput_finish() joins it, takes an exact final sample and prints
 *
 *   TS_BEGIN interval_us=<n>
 *   TS <t_us> <commits> <aborts>[ <extra...>]       (t_us since tput_init)
 *   TS_END
 *   TS_CPU_US=<cpu time of the sampler thread>
 */
#ifndef _TPUT_SAMPLER_H_
#define _TPUT_SAMPLER_H_

#include <stdio.h>

#define TPUT_MAX_SLOTS 1024
#define TPUT_MAX_EXTRA 8

typedef struct {
  unsigned long commits;
  unsigned long aborts;
  char pad[64 - 2 * sizeof(unsigned long)];
} __attribute__((aligned(64))) tput_slot_t;

extern tput_slot_t *tput_slots;          /* TPUT_MAX_SLOTS entries, +1 shared overflow slot */
extern volatile unsigned tput_gen;       /* bumped by tput_init */
extern unsigned tput_next_slot;          /* next free index, claimed with an atomic add */

void tput_init(void);                    /* reads STM_SAMPLE_US, starts the sampler thread */
void tput_set_extra(int ncols, long (*fn)(int col)); /* extra columns, called by the sampler */
void tput_finish(FILE *out);             /* stop, join, final sample, print; idempotent */

/* Claims this OS thread's slot (or the shared overflow slot) for the current generation. */
tput_slot_t *tput_claim_slot(void);

extern __thread tput_slot_t *tput_my_slot;
extern __thread unsigned tput_my_gen;

static inline tput_slot_t *tput_slot(void)
{
  if (__builtin_expect(tput_my_gen != tput_gen || tput_my_slot == NULL, 0))
    return tput_claim_slot();
  return tput_my_slot;
}

/* Only the owning thread writes its slot, so a relaxed load + store is enough; the sampler
 * reads with relaxed atomic loads. The overflow slot (threads beyond 1024) is shared and
 * is incremented atomically by tput_claim_slot's caller below. */
static inline void tput_on_commit(void)
{
  tput_slot_t *s = tput_slot();
  if (__builtin_expect(s == &tput_slots[TPUT_MAX_SLOTS], 0))
    __atomic_fetch_add(&s->commits, 1, __ATOMIC_RELAXED);
  else
    __atomic_store_n(&s->commits, __atomic_load_n(&s->commits, __ATOMIC_RELAXED) + 1, __ATOMIC_RELAXED);
}

static inline void tput_on_abort(void)
{
  tput_slot_t *s = tput_slot();
  if (__builtin_expect(s == &tput_slots[TPUT_MAX_SLOTS], 0))
    __atomic_fetch_add(&s->aborts, 1, __ATOMIC_RELAXED);
  else
    __atomic_store_n(&s->aborts, __atomic_load_n(&s->aborts, __ATOMIC_RELAXED) + 1, __ATOMIC_RELAXED);
}

#endif /* _TPUT_SAMPLER_H_ */
