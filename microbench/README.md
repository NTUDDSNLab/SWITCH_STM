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
| m1 | `aco_private_stack_fc` (cmax = 1, 2) | the same round trip with one save and one restore of the context Preemptive STM saves (16 general-purpose registers, rip, flags, `fxsave` image: 656 bytes) around the yield. What `SWITCH_STM_FULL_CTX` adds to a switch |
| m1 | `presto_ctx_switch` | one round trip between two contexts with `_set_jmp` / `_long_jmp` of Preemptive STM's released code: two of its transaction switches. Only if its `jmp.S` could be downloaded |
| m1 | `aco_private_stack_depth`, `aco_shared_stack_depth` (depth = 0, 4096, 65536 bytes) | same with 2 coroutines yielding from `depth` bytes of live stack. Private: separate stacks, no copying. Shared: both on one `aco_share_stack`, so each switch copies `depth` bytes (libaco's copy path; SwitchSTM does not use it) |
| m1 | `sched_yield` | one `sched_yield()` syscall, nothing else runnable |
| m1 | `condvar_pingpong` | one round trip between two pinned threads (mutex + condvar): two kernel wake-ups |
| m1 | `signal_self` | `pthread_kill(self, SIGUSR1)`, trivial handler: delivery + sigreturn (PRESTO-style preemption primitive) |
| m2 | `policy<n>` (n = 0..3), param = cmax (1, 2, 5, 9, 16) | one `switcher_decide()` |
| m2 | `policy<n>_hit<0\|50\|100>` (n = 4..6), param = cmax | one `switcher_decide()` + `switcher_note_decision()`; `hit` = percentage of the cmax stub conflict flags that are 1 |
| m3 | `check_hot`, `check_cold` (N = 1, 4, 16, 64, 256, 1024, 4096) | full no-conflict scan of `pred_r_set` and `pred_w_set`, N entries each (2N lock loads) |
| m3 | `copy_hot`, `copy_cold` (N) | copy of N write-set entries into `pred_w_set` |
| m5 | `<part>_threads<t>` (t = 1, 32, 128), param = cmax (1, 2, 5, 9, 16) | **KB** (not ns) for t threads, each with cmax coroutines; value in the `median_ns`/`iqr_ns` columns, cycles = 0. Parts below |

M5 parts (`<part>`), all totals over the t threads:

| part | what | how |
|---|---|---|
| `vsz_kb`, `rss_kb` | VSZ and RSS added by building the coroutine arrays and resuming every coroutine once | measured, `/proc/self/statm` |
| `sstack_vsz_kb` | share stacks reserved: 2 MB + guard page = 2052 KB each, one per coroutine | exact: sum of libaco's `aco_share_stack_t.real_sz` |
| `sstack_rss_kb` | share-stack pages resident (touched) | measured, `mincore()` over each stack mapping |
| `savestack_kb` | libaco save stacks (64 B each; never grown, since no stack is shared) | exact: sum of `aco_t.save_stack.sz` |
| `coroutine_t_kb` | the coroutine table | exact: t × cmax × `sizeof(coroutine_t)` |
| `cor_heap_kb` | all heap of the arrays: save stacks, `coroutine_t`, `aco_t`s, share-stack descriptors, the array, malloc overhead | measured, `mallinfo2()` uordblks + hblkhd |
| `tx_heap_kb` | per coroutine: transaction descriptor + read/write sets + pred sets, allocated as `int_stm_init_thread` does | measured, `mallinfo2()` |
| `tx_rss_kb` | RSS those allocations add at init (the descriptor and malloc headers; the sets fill as transactions run) | measured, statm |
| `tx_calc_kb` | the same allocation, **computed** | t × cmax × (`sizeof(stm_tx_t)` + `RW_SET_SIZE` × (`sizeof(r_entry_t)` + `sizeof(w_entry_t)` + 2 × `sizeof(pred_entry_t)`)) |

## Design notes

* **m1 coroutine switch.** libaco is built from the submodule (`aco.c`, `acosw.S`, -O2, asserts
  on). SwitchSTM gives each coroutine index its own `aco_share_stack_new(0)` (2 MB) in
  `coroutine_array_create`, so a switch never copies a stack; `aco_private_stack` reproduces
  that. One switch in SwitchSTM is a yield to the scheduler plus a resume of the next coroutine,
  which is the round trip measured here. The depth variants show that private stacks do not
  depend on depth while shared stacks do (check.py: private ratio < 1.5, shared ratio > 2).
* **m1 full context.** `aco_private_stack_fc` links `tinySTM/src/full_ctx.S`, the file libstm
  links: the coroutine yields through `full_ctx_yield`, as `stm_rollback` does under
  `SWITCH_STM_FULL_CTX`. Per round trip that is the two `acosw` of `aco_private_stack` plus one
  full save and one full restore, the number Preemptive STM does per transaction switch
  (`check.py`: slower than `aco_private_stack`).
* **m1 PRESTO reference.** `presto_ctx_switch` runs the context switch of Preemptive STM itself:
  `arch/jmp.S` of `github.com/HPDCS/PRESTO` at commit
  `6ebd1bce512702b793a4b0a2019a11b72cccf108`. That repository has no license, so the file is not
  in this one: the Makefile downloads it into `build/presto_jmp.S` and uses it only if its
  SHA-256 is the pinned one. Without network there is no `presto_ctx_switch` row and `check.py`
  skips the comparison. The harness in `m1_switch.c` is ours (PRESTO's `context_switch` macro
  in assembly, and a second context on its own stack). `check.py`: what `aco_private_stack_fc`
  adds to `aco_private_stack`, one save and one restore, is within a factor of two of one
  PreSTM switch, half the round trip.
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
  the loop. It is built with `-DSCHEDULE_POLICY=5` (the `coroutine_t` layout of policies 4–6,
  which adds `bypass`) and `-DEPOCH_GC` (libstm's layout). The baseline is read after the
  threads exist and each has made one malloc, so thread stacks and glibc arenas cancel out. 128
  threads run fine on a 32-thread machine (all pinned to `MB_CPU`): only memory is measured.
* **m5's transaction part is real libstm code and sizes.** Every coroutine has its own
  `stm_tx` (`tls_get_tx()` is `cur_cor->tx`), so each of a thread's cmax coroutines runs
  `int_stm_init_thread` once. `m5_tx.c` makes the same allocations with the same allocator
  (`xmalloc_aligned`): the descriptor, `RW_SET_SIZE` read-set and write-set entries, and the two
  SWITCH_STM pred sets of `RW_SET_SIZE` entries (file and lines cited at its top). It includes
  `tinySTM/src/stm_internal.h` and is compiled with libstm's own configuration: the active
  `DEFINES +=` lines of `tinySTM/Makefile` (read by the Makefile, never rewritten; the
  committed suicide state: `CM_SUICIDE`, `WRITE_BACK_ETL`, `IRREVOCABLE_ENABLED`, `EPOCH_GC`,
  `TM_STATISTICS3`, ...) plus `-DSWITCH_STM`. So `sizeof(stm_tx_t)`, `RW_SET_SIZE` and the entry
  sizes are the real ones; each binary prints them (`# m5 sizes ...` on stderr). On the i9 with
  gcc 11.4: `sizeof(stm_tx_t)` = 376, `RW_SET_SIZE` = 4096, `r_entry_t` 16 B, `w_entry_t` 64 B,
  `pred_entry_t` 8 B, so **393 592 B (384.4 KB) per coroutine**:

      tx_calc_kb = t * cmax * (sizeof(stm_tx_t)
                               + RW_SET_SIZE * (sizeof(r_entry_t) + sizeof(w_entry_t) + 2 * sizeof(pred_entry_t))) / 1024

  `tx_heap_kb` measures the same allocation with `mallinfo2()` (bytes malloc handed out, all
  arenas plus mmapped chunks); `check.py` requires measured/computed in [1.0, 1.05] (malloc's
  alignment and headers). VSZ cannot attribute this part: a chunk below the mmap threshold
  lands in a per-thread arena whose address space glibc reserves up front. RSS (`tx_rss_kb`)
  is what init touches; the sets become resident as transactions fill them, up to
  `tx_heap_kb` (more if a set grows past `RW_SET_SIZE`).
