/*
 * File: tput_sampler.c
 * Description: Throughput time-series sampler. See tput_sampler.h.
 *              Depends only on pthread and libc.
 */
#define _GNU_SOURCE
#include <errno.h>
#include <pthread.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <time.h>
#include "tput_sampler.h"

tput_slot_t *tput_slots = NULL;
volatile unsigned tput_gen = 0;
unsigned tput_next_slot = 0;
__thread tput_slot_t *tput_my_slot = NULL;
__thread unsigned tput_my_gen = 0;

typedef struct {
  long t_us;
  unsigned long commits, aborts;
  long extra[TPUT_MAX_EXTRA];
} sample_t;

static pthread_mutex_t mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t cv;
static pthread_t sampler;
static int active = 0;           /* between tput_init and tput_finish */
static int stop = 0;             /* protected by mu */
static long interval_us = 10000;
static struct timespec t0;
static sample_t *buf = NULL;     /* touched only by the sampler thread until it is joined */
static long nbuf = 0, capbuf = 0;
static long cpu_us = 0;
static int nextra = 0;
static long (*extra_fn)(int) = NULL;

tput_slot_t *
tput_claim_slot(void)
{
  tput_slot_t *s;
  unsigned idx;
  if (tput_slots == NULL)
    return NULL; /* not initialized: callers must call tput_init first */
  idx = __atomic_fetch_add(&tput_next_slot, 1, __ATOMIC_RELAXED);
  s = &tput_slots[idx < TPUT_MAX_SLOTS ? idx : TPUT_MAX_SLOTS];
  tput_my_slot = s;
  tput_my_gen = tput_gen;
  return s;
}

void
tput_set_extra(int ncols, long (*fn)(int col))
{
  pthread_mutex_lock(&mu);
  if (ncols > TPUT_MAX_EXTRA)
    ncols = TPUT_MAX_EXTRA;
  nextra = fn ? ncols : 0;
  extra_fn = fn;
  pthread_mutex_unlock(&mu);
}

static long
now_since_t0_us(void)
{
  struct timespec t;
  clock_gettime(CLOCK_MONOTONIC, &t);
  return (t.tv_sec - t0.tv_sec) * 1000000L + (t.tv_nsec - t0.tv_nsec) / 1000;
}

static void
take_sample(void)
{
  unsigned n;
  long (*fn)(int);
  int ne, i;
  sample_t *s;
  unsigned long c = 0, a = 0;

  if (nbuf == capbuf) {
    long ncap = capbuf ? capbuf * 2 : 4096;
    sample_t *nb = (sample_t *)realloc(buf, ncap * sizeof(sample_t));
    if (nb == NULL)
      return; /* drop the sample rather than crash */
    buf = nb;
    capbuf = ncap;
  }
  s = &buf[nbuf];
  s->t_us = now_since_t0_us();
  n = __atomic_load_n(&tput_next_slot, __ATOMIC_RELAXED);
  if (n > TPUT_MAX_SLOTS)
    n = TPUT_MAX_SLOTS;
  for (i = 0; i < (int)n; i++) {
    c += __atomic_load_n(&tput_slots[i].commits, __ATOMIC_RELAXED);
    a += __atomic_load_n(&tput_slots[i].aborts, __ATOMIC_RELAXED);
  }
  c += __atomic_load_n(&tput_slots[TPUT_MAX_SLOTS].commits, __ATOMIC_RELAXED);
  a += __atomic_load_n(&tput_slots[TPUT_MAX_SLOTS].aborts, __ATOMIC_RELAXED);
  s->commits = c;
  s->aborts = a;
  pthread_mutex_lock(&mu);
  fn = extra_fn;
  ne = nextra;
  pthread_mutex_unlock(&mu);
  for (i = 0; i < TPUT_MAX_EXTRA; i++)
    s->extra[i] = (fn != NULL && i < ne) ? fn(i) : 0;
  nbuf++;
}

static void *
sampler_main(void *arg)
{
  struct timespec next;
  struct rusage ru;
  (void)arg;
  clock_gettime(CLOCK_MONOTONIC, &next);
  pthread_mutex_lock(&mu);
  while (!stop) {
    long add_ns = interval_us * 1000L;
    struct timespec now;
    pthread_mutex_unlock(&mu);
    take_sample();
    pthread_mutex_lock(&mu);
    next.tv_nsec += add_ns;
    next.tv_sec += next.tv_nsec / 1000000000L;
    next.tv_nsec %= 1000000000L;
    clock_gettime(CLOCK_MONOTONIC, &now);
    if (now.tv_sec > next.tv_sec || (now.tv_sec == next.tv_sec && now.tv_nsec > next.tv_nsec))
      next = now; /* fell behind: resync rather than burst */
    while (!stop) {
      if (pthread_cond_timedwait(&cv, &mu, &next) == ETIMEDOUT)
        break;
    }
  }
  pthread_mutex_unlock(&mu);
  if (getrusage(RUSAGE_THREAD, &ru) == 0)
    cpu_us = ru.ru_utime.tv_sec * 1000000L + ru.ru_utime.tv_usec
           + ru.ru_stime.tv_sec * 1000000L + ru.ru_stime.tv_usec;
  return NULL;
}

void
tput_init(void)
{
  const char *e;
  pthread_condattr_t ca;
  if (active)
    return;
  interval_us = 10000;
  e = getenv("STM_SAMPLE_US");
  if (e != NULL && strtol(e, NULL, 10) > 0)
    interval_us = strtol(e, NULL, 10);
  if (tput_slots == NULL) {
    if (posix_memalign((void **)&tput_slots, 64, (TPUT_MAX_SLOTS + 1) * sizeof(tput_slot_t)) != 0) {
      tput_slots = NULL;
      return;
    }
  }
  memset(tput_slots, 0, (TPUT_MAX_SLOTS + 1) * sizeof(tput_slot_t));
  tput_next_slot = 0;
  tput_gen++;
  nbuf = 0;
  cpu_us = 0;
  stop = 0;
  pthread_condattr_init(&ca);
  pthread_condattr_setclock(&ca, CLOCK_MONOTONIC);
  pthread_cond_init(&cv, &ca);
  pthread_condattr_destroy(&ca);
  clock_gettime(CLOCK_MONOTONIC, &t0);
  active = 1;
  if (pthread_create(&sampler, NULL, sampler_main, NULL) != 0)
    active = 2; /* no sampler thread; tput_finish still takes the final sample */
}

void
tput_finish(FILE *out)
{
  long i;
  int j, ne;
  if (!active)
    return;
  if (active == 1) {
    pthread_mutex_lock(&mu);
    stop = 1;
    pthread_cond_signal(&cv);
    pthread_mutex_unlock(&mu);
    pthread_join(sampler, NULL);
  }
  pthread_cond_destroy(&cv);
  take_sample(); /* final sample: sampler is joined, so we own buf */
  active = 0;
  ne = nextra;
  fprintf(out, "TS_BEGIN interval_us=%ld\n", interval_us);
  for (i = 0; i < nbuf; i++) {
    fprintf(out, "TS %ld %lu %lu", buf[i].t_us, buf[i].commits, buf[i].aborts);
    for (j = 0; j < ne; j++)
      fprintf(out, " %ld", buf[i].extra[j]);
    fputc('\n', out);
  }
  fprintf(out, "TS_END\nTS_CPU_US=%ld\n", cpu_us);
  fflush(out);
  free(buf);
  buf = NULL;
  nbuf = capbuf = 0;
}
