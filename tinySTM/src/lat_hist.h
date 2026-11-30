/*
 * File: lat_hist.h
 * Description: Log-linear histogram for the per-transaction latency profile
 *              (STM_LATENCY_PROFILE). No tinySTM dependencies.
 *              Values < 32 are exact; above, the major bucket is floor(log2 v)
 *              with 32 sub-buckets (relative error <= 1/32).
 */
#ifndef _LAT_HIST_H_
#define _LAT_HIST_H_

#include <stdint.h>
#include <stdio.h>
#include <stddef.h>

typedef struct lat_hist lat_hist_t;

size_t   lat_hist_sizeof(void);                       /* allocate with calloc(1, ...) */
void     lat_hist_add(lat_hist_t *h, uint64_t v);
void     lat_hist_merge(lat_hist_t *dst, const lat_hist_t *src);
uint64_t lat_hist_quantile(const lat_hist_t *h, double q); /* bucket upper bound; q=1.0 -> exact max */
uint64_t lat_hist_count(const lat_hist_t *h);
double   lat_hist_mean(const lat_hist_t *h);
void     lat_hist_print(FILE *f, const char *metric, const lat_hist_t *h);

#endif /* _LAT_HIST_H_ */
