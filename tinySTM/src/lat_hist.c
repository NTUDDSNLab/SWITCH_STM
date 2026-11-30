/*
 * File: lat_hist.c
 * Description: Log-linear histogram (see lat_hist.h).
 */
#include <math.h>
#include "lat_hist.h"

#define SUB_BITS 5
#define SUB_N    (1u << SUB_BITS)            /* 32 sub-buckets, and exact values < 32 */
#define NBUCKETS (SUB_N + (64 - SUB_BITS) * SUB_N)

struct lat_hist {
  uint64_t n;
  uint64_t sum;
  uint64_t max;
  uint64_t cnt[NBUCKETS];
};

size_t lat_hist_sizeof(void) { return sizeof(struct lat_hist); }

static inline unsigned bucket_of(uint64_t v)
{
  if (v < SUB_N)
    return (unsigned)v;
  unsigned major = 63 - (unsigned)__builtin_clzll(v);      /* >= 5 */
  unsigned sub = (unsigned)(v >> (major - SUB_BITS)) & (SUB_N - 1);
  return SUB_N + (major - SUB_BITS) * SUB_N + sub;
}

static inline uint64_t bucket_upper(unsigned idx)
{
  if (idx < SUB_N)
    return idx;
  unsigned major = (idx - SUB_N) / SUB_N + SUB_BITS;
  unsigned sub = (idx - SUB_N) % SUB_N;
  uint64_t lo = ((uint64_t)(SUB_N + sub)) << (major - SUB_BITS);
  return lo + ((1ULL << (major - SUB_BITS)) - 1);
}

void lat_hist_add(lat_hist_t *h, uint64_t v)
{
  h->cnt[bucket_of(v)]++;
  h->n++;
  h->sum += v;
  if (v > h->max)
    h->max = v;
}

void lat_hist_merge(lat_hist_t *dst, const lat_hist_t *src)
{
  for (unsigned i = 0; i < NBUCKETS; i++)
    dst->cnt[i] += src->cnt[i];
  dst->n += src->n;
  dst->sum += src->sum;
  if (src->max > dst->max)
    dst->max = src->max;
}

uint64_t lat_hist_quantile(const lat_hist_t *h, double q)
{
  if (h->n == 0)
    return 0;
  if (q >= 1.0)
    return h->max;
  uint64_t rank = (uint64_t)ceil(q * (double)h->n);
  if (rank < 1)
    rank = 1;
  uint64_t cum = 0;
  for (unsigned i = 0; i < NBUCKETS; i++) {
    cum += h->cnt[i];
    if (cum >= rank) {
      uint64_t u = bucket_upper(i);
      return u > h->max ? h->max : u;
    }
  }
  return h->max;
}

uint64_t lat_hist_count(const lat_hist_t *h) { return h->n; }

double lat_hist_mean(const lat_hist_t *h)
{
  return h->n ? (double)h->sum / (double)h->n : 0.0;
}

void lat_hist_print(FILE *f, const char *metric, const lat_hist_t *h)
{
  fprintf(f, "LAT_SUMMARY metric=%s n=%llu mean=%.4f p50=%llu p90=%llu p99=%llu p999=%llu max=%llu\n",
          metric, (unsigned long long)h->n, lat_hist_mean(h),
          (unsigned long long)lat_hist_quantile(h, 0.5),
          (unsigned long long)lat_hist_quantile(h, 0.9),
          (unsigned long long)lat_hist_quantile(h, 0.99),
          (unsigned long long)lat_hist_quantile(h, 0.999),
          (unsigned long long)h->max);
  fprintf(f, "LAT_HIST metric=%s", metric);
  int first = 1;
  for (unsigned i = 0; i < NBUCKETS; i++) {
    if (h->cnt[i]) {
      fprintf(f, "%c%u:%llu", first ? ' ' : ',', i, (unsigned long long)h->cnt[i]);
      first = 0;
    }
  }
  fprintf(f, "\n");
}
