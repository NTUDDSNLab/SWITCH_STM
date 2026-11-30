# Switching-overhead microbenchmarks (E5: M1-M3, M5)

What one SwitchSTM switch costs, by component. T10 checks that these add up to the end-to-end
delta measured by txbench (M4):

    delta ~ m1(aco_private_stack, cmax) + m2(policy2) + m3(check_hot, N) + m3(copy_hot, N) + m1(rand_call)

## Run

    make -C microbench check        # quick mode (5 repetitions) + assertions in check.py
    microbench/run_all.sh [--cpu N] [--cpu2 N] [--out-dir DIR]   # full mode (30 repetitions)

`run_all.sh` writes `results/revision/E5/<hostname>/mb.csv`, `meta.json` (hostname, lscpu, gcc,
git state, measured TSC frequency, CPUs used) and `mb.stderr` (per-binary TSC calibration).
`MB_QUICK=1` selects 5 repetitions. The default CPU is the first CPU of the max-MAXMHZ group of
`lscpu -e`; the partner thread of `condvar_pingpong` goes to the first CPU of that group on a
different physical core (not the SMT sibling), so the pair is two P-cores at the same clock.

## CSV

`MB,<bench>,<variant>,<param>,<median_ns>,<iqr_ns>,<median_cycles>`

Median and IQR (Q3 - Q1) over the repetitions of the per-operation time. "cycles" are TSC ticks
(`lfence; rdtsc` ... `rdtscp; lfence`), not core cycles; the TSC frequency is calibrated against
`CLOCK_MONOTONIC` over 200 ms in every binary (stderr `# tsc_mhz=`; median in `meta.json`). Turbo
and frequency scaling add noise: IQR/median should stay under 10% (spec 8.9).

| bench | variant (param) | one operation |
|---|---|---|
| m1 | `call` | empty noinline call through a volatile pointer |
| m1 | `cas` | uncontended `lock cmpxchg` |
| m1 | `rand_call` | one libc `rand()` (policy 0 calls it per decision) |
| m1 | `aco_private_stack` (cmax = 1,2,5,9,16) | switch round trip: main resumes coroutine, it yields back (2 context switches), round robin over cmax coroutines each with its own 2 MB stack |
| m1 | `aco_private_stack_depth`, `aco_shared_stack_depth` (depth = 0, 4096, 65536 bytes) | same with 2 coroutines yielding from `depth` bytes of live stack. Private: separate stacks, no copying. Shared: both on one `aco_share_stack`, so each switch copies `depth` bytes (libaco's copy path; SwitchSTM does not use it) |
| m1 | `sched_yield` | one `sched_yield()` syscall, nothing else runnable |
| m1 | `condvar_pingpong` | one round trip between two pinned threads (mutex + condvar): two kernel wake-ups |
| m1 | `signal_self` | `pthread_kill(self, SIGUSR1)`, trivial handler: delivery + sigreturn (PRESTO-style preemption primitive) |
| m2 | `policy<n>` (n = 0..3), param = cmax | one `switcher_decide()` |
| m2 | `policy<n>_hit<0\|50\|100>` (n = 4..6), param = cmax | one `switcher_decide()` + `switcher_note_decision()`; `hit` = percentage of the cmax stub conflict flags that are 1 |
| m3 | `check_hot`, `check_cold` (N = 1, 4, 16, 64, 256, 1024, 4096) | full no-conflict scan of `pred_r_set` and `pred_w_set`, N entries each (2N lock loads) |
| m3 | `copy_hot`, `copy_cold` (N) | copy of N write-set entries into `pred_w_set` |
| m5 | `vsz_kb_threads<t>`, `rss_kb_threads<t>`, param = cmax | **KB** (not ns) added by t threads each building a coroutine array of cmax coroutines; value in the `median_ns`/`iqr_ns` columns, cycles = 0 |

## Design notes

* **m1 coroutine switch.** libaco is built from the submodule (`aco.c`, `acosw.S`, -O2, asserts
  on). SwitchSTM gives each coroutine index its own `aco_share_stack_new(0)` (2 MB) in
  `coroutine_array_create`, so a switch never copies a stack; `aco_private_stack` reproduces
  that. One switch in SwitchSTM is a yield to the scheduler plus a resume of the next coroutine,
  which is the round trip measured here. The depth variants show that private stacks do not
  depend on depth while shared stacks do (check.py: private ratio < 1.5, shared ratio > 2).
* **m2 runs the real decision code.** `switcher_decide()` is the function in
  `tinySTM/src/switcher.h`; policies 4-6 call `switch_policy.c` and `coroutine_note_decision` in
  `switch_table.c`. They are linked, not copied, against `tests/switcher/switcher_stubs.h`,
  with the recipe of `tests/switcher/Makefile` (`-DSWITCH_STM -DEPOCH_GC
  -DSCHEDULE_POLICY=<n> -DMAX_COR_PER_THREAD=<cmax>`, one binary per pair; debug counters off).
  Each repetition cycles 8 random patterns of abort counts (0..9) and conflict flags (exactly
  round(cmax*hit/100) flagged), 1000 decisions each, `cur_decision` = previous decision. For
  policies 0-3 the conflict flags are irrelevant, so only `policy<n>` is emitted.
* **m3 replicates two loops** of `tinySTM/src/stm_internal.h` (line numbers are in the comment
  at the top of `m3_check.c`): the SwitchSTM unswitchable test in `int_stm_prepare` (1357-1382,
  inside `#if SCHEDULE_POLICY < 4`) and the write-set copy in `stm_rollback` (1448-1470). The
  headers are not included because `stm_internal.h` needs the whole libstm configuration;
  `pred_entry_t`, `w_entry_t`, `LOCK_GET_WRITE` (WRITE_MASK 0x01) and the volatile
  `ATOMIC_LOAD` are replicated and marked. Hot: arrays stay cache-resident. Cold: lock words at
  random indices of an 8 MB array of `stm_word_t`, a 64 MB sweep before every timed call.
  The check is the no-conflict worst case (no early `break`).
* **m5 links the real `coroutine_array_create` / `coroutine_array_newCo`** from
  `tinySTM/src/switch_table.c`, one binary per cmax (`MAX_COR_PER_THREAD` is compile-time),
  rather than building the whole of SwitchSTM per cmax. This measures what SwitchSTM allocates
  per coroutine (2 MB stack + guard page = 2052 KB VSZ, one touched stack page of RSS, plus the
  `aco_t`) without rewriting the tracked Makefiles (CLAUDE.md) and without an STM benchmark in
  the loop. Not counted: the per-coroutine `stm_tx` read/write sets (heap, allocated lazily by
  libstm). The baseline is read after threads exist and each has made one malloc, so thread
  stacks and glibc arenas cancel out.
