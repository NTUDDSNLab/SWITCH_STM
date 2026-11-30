/*
 * Unit tests for the switch policies 4-6 (rndpc, lafpc, lafb).
 *
 * Compiled once per (policy, cmax) with -DSCHEDULE_POLICY=<n> -DMAX_COR_PER_THREAD=<m>
 * (see Makefile). Decisions go through the real switcher_decide() / switcher_note_decision()
 * from tinySTM/src/switcher.h, which call into switch_policy.c and switch_table.c.
 * Prints "ok <name>" or "FAIL <name>: ..." per test; exits non-zero on any failure.
 */
#include "switcher_stubs.h"
#include "switcher.h"

#ifndef SWITCH_STM_DEBUG_STATS
# error "test_switcher_decide.c needs -DSWITCH_STM_DEBUG_STATS (checks the fallback counter)"
#endif

static int failures = 0;

#define CHECK(name, cond, ...)                                    \
    do {                                                          \
        if (!(cond)) {                                            \
            printf("FAIL %s: ", name);                            \
            printf(__VA_ARGS__);                                  \
            printf("\n");                                         \
            failures++;                                           \
            return;                                               \
        }                                                         \
    } while (0)

#define OK(name) printf("ok %s\n", name)

/* Apply aborts[] / conflict[] (and is_end = 0) to indices 0..MAX-1. */
__attribute__((unused)) static void set_all(coroutine_array_t *ca, const int *aborts, const int *conflict)
{
    for (int i = 0; i < MAX_COR_PER_THREAD; i++)
        stub_set(ca, i, aborts ? aborts[i] : 0, 0, conflict ? conflict[i] : 0);
}

#if (SCHEDULE_POLICY == 5 || SCHEDULE_POLICY == 6) && MAX_COR_PER_THREAD == 5
static void lafpc_picks_min_nonconflicting(void)
{
    const char *n = "lafpc_picks_min_nonconflicting";
    coroutine_array_t *ca = stub_make_array(5);
    int aborts[5] = {3, 1, 2, 0, 5}, conflict[5] = {0, 0, 0, 1, 0};
    set_all(ca, aborts, conflict);
    int d = switcher_decide(ca, 0);
    stub_free_array(ca);
    CHECK(n, d == 1, "chose %d, expected 1", d);
    OK(n);
}

static void lafpc_all_conflict_falls_back_to_min(void)
{
    const char *n = "lafpc_all_conflict_falls_back_to_min";
    coroutine_array_t *ca = stub_make_array(5);
    int aborts[5] = {3, 1, 2, 0, 5}, conflict[5] = {1, 1, 1, 1, 1};
    set_all(ca, aborts, conflict);
    unsigned long fb0 = switch_dbg_fallbacks;
    int d = switcher_decide(ca, 0);
    unsigned long fb1 = switch_dbg_fallbacks;
    stub_free_array(ca);
    CHECK(n, d == 3, "chose %d, expected 3", d);
    CHECK(n, fb1 == fb0 + 1, "switch_dbg_fallbacks %lu -> %lu, expected +1", fb0, fb1);
    OK(n);
}

static void lafpc_skips_ended(void)
{
    const char *n = "lafpc_skips_ended";
    coroutine_array_t *ca = stub_make_array(5);
    int aborts[5] = {3, 0, 2, 4, 5};
    set_all(ca, aborts, NULL);
    stub_set(ca, 1, 0, 1, 0); /* index 1 ended */
    int d = switcher_decide(ca, 0);
    stub_free_array(ca);
    CHECK(n, d == 2, "chose %d, expected 2", d);
    OK(n);
}
#endif /* lafpc tests */

#if SCHEDULE_POLICY == 4 && MAX_COR_PER_THREAD == 5
static void rndpc_never_current_never_ended(void)
{
    const char *n = "rndpc_never_current_never_ended";
    coroutine_array_t *ca = stub_make_array(5);
    stub_set(ca, 4, 0, 1, 0); /* index 4 ended */
    int hist[5] = {0, 0, 0, 0, 0};
    for (int k = 0; k < 10000; k++) {
        int d = switcher_decide(ca, 2);
        if (d < 0 || d >= 5) {
            stub_free_array(ca);
            CHECK(n, 0, "out-of-range decision %d", d);
        }
        hist[d]++;
    }
    stub_free_array(ca);
    CHECK(n, hist[2] == 0 && hist[4] == 0, "chose cur 2 x%d, ended 4 x%d", hist[2], hist[4]);
    CHECK(n, hist[0] >= 2000 && hist[1] >= 2000 && hist[3] >= 2000,
          "counts {0:%d, 1:%d, 3:%d}, each must be >= 2000", hist[0], hist[1], hist[3]);
    OK(n);
}

static void rndpc_only_current_live(void)
{
    const char *n = "rndpc_only_current_live";
    coroutine_array_t *ca = stub_make_array(5);
    for (int i = 0; i < 5; i++)
        if (i != 2)
            stub_set(ca, i, 0, 1, 0);
    int bad = -1;
    for (int k = 0; k < 100; k++) {
        int d = switcher_decide(ca, 2);
        if (d != 2) { bad = d; break; }
    }
    stub_free_array(ca);
    CHECK(n, bad == -1, "chose %d, expected cur 2", bad);
    OK(n);
}

static void rndpc_conflict_filter(void)
{
    const char *n = "rndpc_conflict_filter";
    coroutine_array_t *ca = stub_make_array(5);
    int conflict[5] = {0, 1, 1, 0, 1};
    set_all(ca, NULL, conflict);
    int bad = -1;
    for (int k = 0; k < 1000; k++) {
        int d = switcher_decide(ca, 0);
        if (d != 3) { bad = d; break; }
    }
    stub_free_array(ca);
    CHECK(n, bad == -1, "chose %d, expected 3", bad);
    OK(n);
}
#endif /* rndpc tests */

#if SCHEDULE_POLICY == 6 && MAX_COR_PER_THREAD == 5
#if SWITCH_BYPASS_LIMIT != 4
# error "lafb_bound needs -DSWITCH_BYPASS_LIMIT=4"
#endif
static void lafb_bound(void)
{
    const char *n = "lafb_bound";
    const int window = SWITCH_BYPASS_LIMIT + MAX_COR_PER_THREAD - 1; /* 8 */
    coroutine_array_t *ca = stub_make_array(5);
    int aborts[5] = {0, 1, 2, 3, 10}, conflict[5] = {0, 0, 0, 0, 1};
    set_all(ca, aborts, conflict);
    int seq[100], cur = 0;
    for (int k = 0; k < 100; k++) {
        int d = switcher_decide(ca, cur);
        switcher_note_decision(ca, d);
        seq[k] = d;
        cur = d;
    }
    stub_free_array(ca);
    /* every window of `window` consecutive decisions contains index 4 */
    for (int s = 0; s + window <= 100; s++) {
        int found = 0;
        for (int k = s; k < s + window; k++)
            found |= (seq[k] == 4);
        CHECK(n, found, "no pick of index 4 in decisions %d..%d (window %d)", s, s + window - 1, window);
    }
    OK(n);
}
#endif /* lafb_bound */

#if SCHEDULE_POLICY == 6 && MAX_COR_PER_THREAD == 1
static void lafb_cmax1(void)
{
    const char *n = "lafb_cmax1";
    coroutine_array_t *ca = stub_make_array(1);
    int bad = -1;
    for (int k = 0; k < 100; k++) {
        stub_set(ca, 0, k, 0, k & 1);
        int d = switcher_decide(ca, 0);
        switcher_note_decision(ca, d);
        if (d != 0) { bad = d; break; }
    }
    stub_free_array(ca);
    CHECK(n, bad == -1, "chose %d, expected 0", bad);
    OK(n);
}
#endif /* lafb_cmax1 */

int main(void)
{
    int ran = 0;
#if (SCHEDULE_POLICY == 5 || SCHEDULE_POLICY == 6) && MAX_COR_PER_THREAD == 5
    lafpc_picks_min_nonconflicting();
    lafpc_all_conflict_falls_back_to_min();
    lafpc_skips_ended();
    ran += 3;
#endif
#if SCHEDULE_POLICY == 4 && MAX_COR_PER_THREAD == 5
    rndpc_never_current_never_ended();
    rndpc_only_current_live();
    rndpc_conflict_filter();
    ran += 3;
#endif
#if SCHEDULE_POLICY == 6 && MAX_COR_PER_THREAD == 5
    lafb_bound();
    ran += 1;
#endif
#if SCHEDULE_POLICY == 6 && MAX_COR_PER_THREAD == 1
    lafb_cmax1();
    ran += 1;
#endif
    if (ran == 0) {
        printf("FAIL no tests for SCHEDULE_POLICY=%d MAX_COR_PER_THREAD=%d\n",
               SCHEDULE_POLICY, MAX_COR_PER_THREAD);
        return 1;
    }
    return failures ? 1 : 0;
}
