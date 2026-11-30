/* Tests for tput_sampler. Each test runs init -> worker threads -> finish into a
 * tmpfile, then parses the TS lines. */
#define _GNU_SOURCE
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include "tput_sampler.h"

static int failures = 0;
#define CHECK(c, ...) do { if (!(c)) { failures++; printf("  FAIL %s:%d: ", __FILE__, __LINE__); printf(__VA_ARGS__); printf("\n"); } } while (0)

typedef struct { long t; unsigned long c, a; long x[4]; int nf; } row_t;
typedef struct { row_t *r; long n; int begin, end; long interval; } parsed_t;

static parsed_t parse(FILE *f)
{
  parsed_t p = { NULL, 0, 0, 0, -1 };
  long cap = 0;
  char line[512];
  rewind(f);
  while (fgets(line, sizeof line, f)) {
    if (!strncmp(line, "TS_BEGIN", 8)) { p.begin++; sscanf(line, "TS_BEGIN interval_us=%ld", &p.interval); }
    else if (!strncmp(line, "TS_END", 6)) p.end++;
    else if (!strncmp(line, "TS ", 3)) {
      if (p.n == cap) { cap = cap ? cap * 2 : 1024; p.r = realloc(p.r, cap * sizeof(row_t)); }
      row_t *r = &p.r[p.n++];
      memset(r, 0, sizeof *r);
      r->nf = sscanf(line, "TS %ld %lu %lu %ld %ld %ld %ld", &r->t, &r->c, &r->a, &r->x[0], &r->x[1], &r->x[2], &r->x[3]);
    }
  }
  return p;
}

typedef struct { long commits, aborts; } work_t;
static void *worker(void *arg)
{
  work_t *w = arg;
  for (long i = 0; i < w->commits; i++) tput_on_commit();
  for (long i = 0; i < w->aborts; i++) tput_on_abort();
  return NULL;
}
static void *timed_worker(void *arg) /* keeps counting for ~arg microseconds */
{
  long us = (long)arg;
  struct timespec t0, t;
  clock_gettime(CLOCK_MONOTONIC, &t0);
  do {
    for (int i = 0; i < 1000; i++) { tput_on_commit(); if (i % 10 == 0) tput_on_abort(); }
    usleep(50);
    clock_gettime(CLOCK_MONOTONIC, &t);
  } while ((t.tv_sec - t0.tv_sec) * 1000000L + (t.tv_nsec - t0.tv_nsec) / 1000 < us);
  return NULL;
}

static long extra_fn(int col) { return 100 * (col + 1); }

static void run_threads(void *(*fn)(void *), void *arg, int n, size_t stride)
{
  pthread_t th[16];
  for (int i = 0; i < n; i++) pthread_create(&th[i], NULL, fn, (char *)arg + i * stride);
  for (int i = 0; i < n; i++) pthread_join(th[i], NULL);
}

static void test_final_sample_exact(void)
{
  printf("final_sample_exact\n");
  setenv("STM_SAMPLE_US", "10000", 1);
  FILE *f = tmpfile();
  work_t w[8];
  for (int i = 0; i < 8; i++) { w[i].commits = 1000000; w[i].aborts = 1234; }
  tput_init();
  run_threads(worker, w, 8, sizeof(work_t));
  tput_finish(f);
  parsed_t p = parse(f);
  CHECK(p.begin == 1 && p.end == 1, "begin/end %d %d", p.begin, p.end);
  CHECK(p.interval == 10000, "interval %ld", p.interval);
  CHECK(p.n >= 1, "no samples");
  if (p.n) {
    CHECK(p.r[p.n - 1].c == 8000000UL, "commits %lu", p.r[p.n - 1].c);
    CHECK(p.r[p.n - 1].a == 9872UL, "aborts %lu", p.r[p.n - 1].a);
  }
  free(p.r); fclose(f);
}

static void test_monotone(void)
{
  printf("monotone\n");
  setenv("STM_SAMPLE_US", "1000", 1);
  FILE *f = tmpfile();
  tput_init();
  run_threads(timed_worker, (void *)100000L, 4, 0);
  tput_finish(f);
  parsed_t p = parse(f);
  CHECK(p.n > 10, "few samples %ld", p.n);
  for (long i = 1; i < p.n; i++) {
    CHECK(p.r[i].c >= p.r[i - 1].c, "commits decrease at %ld", i);
    CHECK(p.r[i].a >= p.r[i - 1].a, "aborts decrease at %ld", i);
    CHECK(p.r[i].t >= p.r[i - 1].t, "time decreases at %ld", i);
  }
  free(p.r); fclose(f);
}

static void test_interval_honored(void)
{
  printf("interval_honored\n");
  setenv("STM_SAMPLE_US", "2000", 1);
  FILE *f = tmpfile();
  tput_init();
  run_threads(timed_worker, (void *)200000L, 2, 0);
  tput_finish(f);
  parsed_t p = parse(f);
  CHECK(p.n >= 60 && p.n <= 140, "lines %ld", p.n);
  free(p.r); fclose(f);
}

static void test_buffer_grows(void)
{
  printf("test_buffer_grows\n");
  setenv("STM_SAMPLE_US", "100", 1);
  FILE *f = tmpfile();
  work_t w[2] = { { 3000000, 77 }, { 3000000, 77 } };
  tput_init();
  pthread_t th[2];
  for (int i = 0; i < 2; i++) pthread_create(&th[i], NULL, worker, &w[i]);
  for (int i = 0; i < 2; i++) pthread_join(th[i], NULL);
  usleep(3000000);
  tput_finish(f);
  parsed_t p = parse(f);
  CHECK(p.n >= 20000, "lines %ld", p.n);
  if (p.n) {
    CHECK(p.r[p.n - 1].c == 6000000UL, "commits %lu", p.r[p.n - 1].c);
    CHECK(p.r[p.n - 1].a == 154UL, "aborts %lu", p.r[p.n - 1].a);
  }
  free(p.r); fclose(f);
}

static void test_extra_columns(void)
{
  printf("extra_columns\n");
  setenv("STM_SAMPLE_US", "5000", 1);
  FILE *f = tmpfile();
  tput_set_extra(2, extra_fn);
  tput_init();
  run_threads(timed_worker, (void *)30000L, 2, 0);
  tput_finish(f);
  parsed_t p = parse(f);
  CHECK(p.n >= 2, "lines %ld", p.n);
  for (long i = 0; i < p.n; i++) {
    CHECK(p.r[i].nf == 5, "fields %d", p.r[i].nf);
    CHECK(p.r[i].x[0] == 100 && p.r[i].x[1] == 200, "extras %ld %ld", p.r[i].x[0], p.r[i].x[1]);
  }
  free(p.r); fclose(f);
  tput_set_extra(0, NULL);
}

int main(void)
{
  test_final_sample_exact();
  test_monotone();
  test_interval_honored();
  test_buffer_grows();
  test_extra_columns();
  if (failures) { printf("%d FAILURES\n", failures); return 1; }
  printf("all ok\n");
  return 0;
}
