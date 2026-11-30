/* m5_tx.h: interface of m5_tx.c (built with libstm's configuration, see m5_tx.c). */
#ifndef M5_TX_H
#define M5_TX_H

#include <stddef.h>

typedef struct {
    size_t descriptor;     /* sizeof(stm_tx_t) */
    size_t rw_set_size;    /* RW_SET_SIZE: initial entries of each read/write/pred set */
    size_t r_entry;        /* sizeof(r_entry_t) */
    size_t w_entry;        /* sizeof(w_entry_t) */
    size_t pred_entry;     /* sizeof(pred_entry_t) */
    size_t n_pred_sets;    /* pred_r_set and pred_w_set */
    size_t per_coroutine;  /* descriptor + rw_set_size * (r_entry + w_entry + n_pred_sets * pred_entry) */
} m5_tx_sizes_t;

void *m5_tx_new(void);
void m5_tx_free(void *tx);
void m5_tx_sizes(m5_tx_sizes_t *s);

#endif /* M5_TX_H */
