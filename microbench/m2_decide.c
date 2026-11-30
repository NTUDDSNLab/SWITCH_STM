/*
 * M2: cost of one switcher_decide() call, per policy and cmax.
 *
 * Times the REAL decision code: switcher_decide() from tinySTM/src/switcher.h (policies 0-3
 * inline there; 4-6 call coroutine_policy_decide in tinySTM/src/switch_policy.c, followed by
 * switcher_note_decision -> coroutine_note_decision in switch_table.c, as the scheduler does).
 * Built once per (policy, cmax) with -DSCHEDULE_POLICY=<n> -DMAX_COR_PER_THREAD=<cmax>, the
 * same recipe as tests/switcher/Makefile, against tests/switcher/switcher_stubs.h (no libstm).
 * SWITCH_STM_DEBUG_STATS is off, so no debug counters are in the timed path.
 *
 * Variants: policy<n> (n = 0..3; the old policies do not precheck), policy<n>_hit<h> (n = 4..6,
 * h = 0|50|100). param = cmax. All cmax coroutines are live. In _hit<h> exactly
 * round(cmax*h/100) of the cmax stub conflict flags are 1 (random positions), so h is the
 * fraction of candidates that the stub stm_tx_predicted_conflict reports as conflicting.
 * Abort counts are random in 0..9. 8 such random patterns are cycled per repetition, each
 * timed over 1000 decisions; cur_decision is the previous decision. One op = one decision.
 */
#include "mb_common.h"
#include "switcher_stubs.h"
#include "switcher.h"

#define NPAT 8
#define PER_PAT 1000

static uint32_t rng_state = 12345u;
static uint32_t xr(void)
{
    rng_state ^= rng_state << 13;
    rng_state ^= rng_state >> 17;
    rng_state ^= rng_state << 5;
    return rng_state;
}

static void set_pattern(coroutine_array_t *ca, int nflag)
{
    int flag[MAX_COR_PER_THREAD] = {0};
    int placed = 0;
    while (placed < nflag) {
        int i = (int)(xr() % MAX_COR_PER_THREAD);
        if (!flag[i]) {
            flag[i] = 1;
            placed++;
        }
    }
    for (int i = 0; i < MAX_COR_PER_THREAD; i++)
        stub_set(ca, i, (int)(xr() % 10), 0, flag[i]);
}

static void run(const char *variant, int nflag)
{
    coroutine_array_t *ca = stub_make_array(MAX_COR_PER_THREAD);
    int reps = mb_reps();
    double *s = (double *)malloc(sizeof(double) * (reps + 1));
    int cur = 0;
    for (int r = 0; r < reps + 1; r++) { /* r == 0 is a warm-up */
        uint64_t cyc = 0;
        for (int p = 0; p < NPAT; p++) {
            set_pattern(ca, nflag);
            uint64_t t0 = mb_tsc_begin();
            for (int k = 0; k < PER_PAT; k++) {
                int d = (int)switcher_decide(ca, cur);
#if SCHEDULE_POLICY >= 4
                switcher_note_decision(ca, d);
#endif
                cur = d;
                MB_SINK(d);
            }
            cyc += mb_tsc_end() - t0;
        }
        if (r > 0)
            s[r - 1] = (double)cyc / (NPAT * PER_PAT);
    }
    mb_emit("m2", variant, MAX_COR_PER_THREAD, s, reps);
    free(s);
    stub_free_array(ca);
}

int main(void)
{
    mb_init();
    char name[64];
#if SCHEDULE_POLICY < 4
    snprintf(name, sizeof name, "policy%d", SCHEDULE_POLICY);
    run(name, 0);
#else
    static const int hits[] = {0, 50, 100};
    for (int i = 0; i < 3; i++) {
        snprintf(name, sizeof name, "policy%d_hit%d", SCHEDULE_POLICY, hits[i]);
        run(name, (MAX_COR_PER_THREAD * hits[i] + 50) / 100);
    }
#endif
    return 0;
}
