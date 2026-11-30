/* Tests for lat_hist (log-linear histogram). */
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "lat_hist.h"

static int failures = 0;
#define CHECK(cond, ...) do { if (!(cond)) { failures++; printf("FAIL %s:%d: ", __FILE__, __LINE__); printf(__VA_ARGS__); printf("\n"); } } while (0)

static uint64_t rng_state = 88172645463325252ULL;
static uint64_t rnd64(void) { rng_state ^= rng_state << 13; rng_state ^= rng_state >> 7; rng_state ^= rng_state << 17; return rng_state; }
static double rnd01(void) { return (rnd64() >> 11) * (1.0 / 9007199254740992.0); }

static int cmp_u64(const void *a, const void *b)
{
  uint64_t x = *(const uint64_t *)a, y = *(const uint64_t *)b;
  return x < y ? -1 : x > y;
}

static void test_exact_small_values(void)
{
  lat_hist_t *h = calloc(1, lat_hist_sizeof());
  for (uint64_t v = 0; v < 32; v++) lat_hist_add(h, v);
  uint64_t p50 = lat_hist_quantile(h, 0.5);
  CHECK(p50 == 15 || p50 == 16, "p50=%lu", (unsigned long)p50);
  CHECK(lat_hist_quantile(h, 1.0) == 31, "max");
  free(h);
  printf("ok exact_small_values\n");
}

#define N 1000000
static void test_relative_error_bound(void)
{
  lat_hist_t *h = calloc(1, lat_hist_sizeof());
  uint64_t *a = malloc(N * sizeof *a);
  for (int i = 0; i < N; i++) {
    a[i] = (uint64_t)exp(log(1e2) + rnd01() * (log(1e9) - log(1e2)));
    lat_hist_add(h, a[i]);
  }
  qsort(a, N, sizeof *a, cmp_u64);
  double qs[] = {0.5, 0.9, 0.99, 0.999};
  for (int k = 0; k < 4; k++) {
    uint64_t rank = (uint64_t)ceil(qs[k] * N);
    double exact = (double)a[rank - 1];
    double got = (double)lat_hist_quantile(h, qs[k]);
    CHECK(fabs(got - exact) / exact <= 0.035, "q=%g got=%g exact=%g", qs[k], got, exact);
  }
  free(a); free(h);
  printf("ok relative_error_bound\n");
}

static void test_merge_equals_union(void)
{
  lat_hist_t *all = calloc(1, lat_hist_sizeof()), *x = calloc(1, lat_hist_sizeof()), *y = calloc(1, lat_hist_sizeof());
  for (int i = 0; i < 100000; i++) {
    uint64_t v = rnd64() >> (rnd64() % 60);
    lat_hist_add(all, v);
    lat_hist_add(i < 50000 ? x : y, v);
  }
  lat_hist_merge(x, y);
  double qs[] = {0.0, 0.25, 0.5, 0.9, 0.99, 0.999, 1.0};
  for (int k = 0; k < 7; k++)
    CHECK(lat_hist_quantile(all, qs[k]) == lat_hist_quantile(x, qs[k]), "q=%g", qs[k]);
  CHECK(lat_hist_count(all) == lat_hist_count(x), "count");
  CHECK(lat_hist_mean(all) == lat_hist_mean(x), "mean");
  free(all); free(x); free(y);
  printf("ok merge_equals_union\n");
}

static void test_count_and_mean(void)
{
  lat_hist_t *h = calloc(1, lat_hist_sizeof());
  double sum = 0;
  for (int i = 0; i < 12345; i++) {
    uint64_t v = rnd64() % 5000000;
    lat_hist_add(h, v);
    sum += (double)v;
  }
  CHECK(lat_hist_count(h) == 12345, "n=%lu", (unsigned long)lat_hist_count(h));
  CHECK(fabs(lat_hist_mean(h) - sum / 12345) < 1e-6 * (sum / 12345), "mean");
  free(h);
  printf("ok count_and_mean\n");
}

int main(void)
{
  test_exact_small_values();
  test_relative_error_bound();
  test_merge_equals_union();
  test_count_and_mean();
  return failures ? 1 : 0;
}
