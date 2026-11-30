# E2: verification of the suspected defects (spec §4 e, f, g)

Date: 2026-11-30. Host: Skysail (Intel i9-14900, 32 HW threads, gcc 11.4.0, Linux 6.8.0-136).
Code: branch `revision/parco-experiments`, base 9e1bb17 plus the Task 2 debug counters.
Raw logs: `results/revision/E2/Skysail/` (not in git).

## Read first

1. **§4(g) is CONFIRMED.** In every genome and ssca2 run (laf, 32 threads, 3+3 runs, both builds), `destroyed_unfinished = 128`, which is 4 coroutines per thread × 32 threads. `switcher_run` destroys every coroutine except the one that finished. genome still prints `Sequence matches gene: yes` in all 6 runs, so this measurement shows no wrong output, but the published genome and ssca2 SwitchSTM numbers do not measure the drained PCA that the paper describes (details in §3).
2. **NEW defect found (call it §4(h)): `coroutine_t` has two different memory layouts in the published binaries.** libstm is compiled with `-DEPOCH_GC`, but STAMP's `lib/thread.c` is not (`stamp-master/common/Makefile.stm` never passes it). `coroutine_t` contains `#ifdef EPOCH_GC long gc; #endif` in the middle of the struct. The scheduler (`switcher_decide`, inlined from `switcher.h` into `thread.c`) therefore reads `abort_count` and `unswitchable` from the bytes of libstm's `gc` field (the coroutine's epoch-GC slot index); this is visible in the disassembly. **The published laf/maf policies do not schedule by abort count.** What they effectively compute (an ordering by GC slot index) is inferred from the code, and the measurements are consistent with it. rnd and seq do not read those fields and are unaffected. The same layout exists on `master`. Details in §0.
3. yada under laf crashes intermittently (`mesh.c:229: TMmesh_insert: Assertion 'sharerPtr' failed`), including in a build with no debug flag that is equivalent to HEAD. See §4.

Verdicts:

| defect | verdict |
|---|---|
| §4(e) starvation under laf/maf | **Confirmed** (symptom in both builds; the exact mechanism differs per build and per policy, see §1) |
| §4(f) shared `static int decision` | **Confirmed** (one `.bss` object shared by all threads; plain loads and stores inside the scan loops; `return` reloads it from memory) |
| §4(g) unfinished coroutines destroyed with a barrier | **Confirmed** (`destroyed_unfinished = 128` per run; genome output still correct) |
| §4(h) `coroutine_t` layout mismatch (new) | **Confirmed** (offsets, disassembly, behaviour) |

## Method

- Counters (`SWITCH_STM_DEBUG_STATS`, Task 2): per thread, merged at the end of `switcher_run`, one `SWDBG` line at exit.
  - `resumes[i]`: decisions that picked live coroutine `i`. The initial resume of coroutine 0 and resumes without a decision (no switch) are not counted.
  - `unswitchable_excl`: decisions in which some live coroutine with `unswitchable == 1` had strictly fewer aborts than the chosen one (laf) or strictly more (maf), i.e. it would have won without the flag. The values come from libstm's view of the struct; see the caveat in §0.
  - `max_bypass`: the longest run of consecutive decisions that passed over a live coroutine. It is maintained in libstm (`coroutine_note_decision`, called through the inline `switcher_note_decision`) with libstm's layout, after fix round 1; see §0.
  - `destroyed_unfinished`: coroutines with `is_end == 0` at `delete_ca`.
- Builds:
  - **A, "published"**: exactly what `simulation.py` builds (`-switch_{laf,maf,rnd} -swdbg -cmax 5`). This is the build the brief asks for.
  - **B, "layout-consistent"** (diagnostic only, not a proposed fix): the same build with `CFLAGS=-DEPOCH_GC` in the environment, so STAMP's `thread.c` gets the same layout as libstm. B shows what the *source code* of the policies does.
- Commands: `python3 simulation.py -switch_<p> -swdbg -cmax 5 -simulation_times 3 -threads_list 32 -benchmark "<...>" -log_path results/revision/E2/Skysail[/layoutfix]`. Driver: `run_e2.sh`; follow-ups: `run_extra.sh` (copies in the task report).
- No `_CI` and no `_TP` (as the brief says). With the debug flag off, the preprocessed `thread.c` and `stm.c` (with `-DNDEBUG`, as the library is built) are byte-identical to 9e1bb17 for policies 0–3, with and without CI/TP.

## 0. New finding §4(h): `coroutine_t` layout mismatch

Field offsets, from a probe program compiled with each set of flags (no debug flag):

| field | libstm (`-DEPOCH_GC`) | STAMP `thread.c` (no `EPOCH_GC`) |
|---|---|---|
| `index` | 16 | 16 |
| `gc` | 24 | — |
| `status` | 32 | 20 |
| `abort_count` | 36 | **24** |
| `unswitchable` | 40 | **28** |
| `coro_func` | 48 | 32 |
| sizeof | 64 | 48 |

In the instruction stream, libstm writes `addl $1, 36(%rcx) # cur_cor->abort_count` and `movb $1, 40(%rcx) # cur_cor->unswitchable` (in `stm_rollback`/`int_stm_prepare`). The laf scan in `thread.o` reads (gcc -O3, published flags):

```
movl    24(%rax), %edx    # cor->abort_count      <- libstm's gc, low 32 bits
cmpl    %r13d, %edx       # min_abort_count
...
cmpb    $0, 28(%rax)      # cor->unswitchable     <- libstm's gc, byte 4 (always 0)
```

`gc` holds the coroutine's slot index in the epoch-GC thread table (`gc_init_thread` → `tls_set_gc(idx)`). It is 0 before the coroutine first runs, then a slot number assigned when the coroutine starts. The following is **inferred from the code; the measurements in §1 are consistent with it, but the decision inputs were not logged**:

- **laf** behaves as "resume the live coroutine with the smallest GC slot index": never-started coroutines (slot 0) would be picked first, after that the oldest coroutine (normally coroutine 0). `unswitchable` is read from byte 4 of `gc`, which should always be 0 while slot indexes are below 2^32. intruder and vacation_high fit this closely (2 resumes per thread for indexes 1–4); kmeans_high fits only loosely (≈ 80 resumes per thread for indexes 1–4), presumably because GC slots are released and reused, but that was not checked.
- **maf** behaves as "largest GC slot index, only if strictly larger than that of the first live coroutine", so never-started coroutines (0) should never win in the first phase.
- rnd and seq read neither field and are unaffected. The `co` and `tx` pointers (offsets 0 and 8) agree, so STM correctness (tx, gc) is not affected. Published (non-debug, non-TP) builds never write into the struct from thread.c.
- Debug builds as first run for E2: the inlined `switcher_note_decision` wrote `bypass` at thread.c's offset 32, which is libstm's `status` (only read when the array is created), and libstm read `bypass` at 44. The only effect on E2 was that `max_bypass` started from `status = -1` and could be off by about 1. **Fix round 1** moved the bypass bookkeeping (for the debug build and for policies ≥ 4) into libstm (`coroutine_note_decision` in `switch_table.c`), so it uses libstm's layout and thread.c no longer writes into the struct (checked: no `bypass` access in thread.c's assembly). Re-check after the fix (intruder, 32 threads, 1 run): laf `max_bypass` 325223 (before: 326178–332538), rnd 63 (before: 52–61).
- `_TP` builds (not measured here): by layout analysis, `switcher_run` in `thread.c` stores `cur_cor->last_resumed_time` at its offset 32..47, which in libstm overlaps `status`, `abort_count` and `unswitchable`. If so, TP builds overwrite those fields on every resume, which could affect the breakdown accounting of the published `_TP` profiles. Not verified.
- Consequence for E2: in build A, the `unswitchable_excl` counter (computed by libstm with the correct layout) counts exclusions that the decision function *did not* see, because the decision read other bytes. It is not decision-relevant and is not shown for build A in §1. `max_bypass`, `resumes` and `destroyed_unfinished` do not depend on which layout the decision used.

## 1. §4(e): starvation under laf/maf

32 threads, cmax 5, 3 runs each; resumes are means over the runs.

| build | policy | benchmark | ok runs | resumes[0..4] (mean) | share of resumes[0] | unswitchable_excl (mean)¹ | max_bypass (min–max) |
|---|---|---|---|---|---|---|---|
| A | laf | intruder | 3/3 | 10472708, 63, 63, 63, 63 | 1.0000 | n/r² | 326178–332538 |
| A | laf | yada | 0/3 | crashed (§4) | | | |
| A | laf | vacation_high | 3/3 | 65218, 63, 63, 63, 63 | 0.9958 | n/r² | 4982–19771 |
| A | laf | kmeans_high | 3/3 | 2098609, 2567, 2567, 2568, 2565 | 0.9951 | n/r² | 3272–3919 |
| A | maf | intruder | 3/3 | 10892082, 32, 32, 32, 32 | 1.0000 | n/r² | 337898–346252 |
| A | maf | yada | 3/3 | 2472704, 32, 32, 32, 32 | 0.9999 | n/r² | 82600–93443 |
| A | maf | vacation_high | 3/3 | 78869, 32, 32, 32, 32 | 0.9983 | n/r² | 6200–13310 |
| A | maf | kmeans_high | 3/3 | 2179568, 1339, 1333, 1333, 1333 | 0.9976 | n/r² | 2826–5208 |
| A | rnd | intruder | 3/3 | 1855190, 1856944, 1854566, 1855116, 1854141 | 0.2000 | 0 | 52–61 |
| A | rnd | yada | 3/3 | 241339, 240523, 241776, 240376, 240110 | 0.2004 | 0 | 44–54 |
| A | rnd | vacation_high | 3/3 | 17279, 17257, 17148, 17264, 17277 | 0.2004 | 0 | 38–49 |
| A | rnd | kmeans_high | 3/3 | 370145, 370216, 371516, 369725, 370333 | 0.1999 | 0 | 47–55 |
| B | laf | intruder | 3/3 | 10365717, 310, 322, 279, 352 | 0.9999 | 10366486 | 322830–328983 |
| B | laf | yada | 2/3 | 2269891, 256, 290, 288, 264 | 0.9995 | 2270490 | 74361–81345 |
| B | laf | vacation_high | 3/3 | 57971, 197, 197, 159, 182 | 0.9870 | 58324 | 6219–10726 |
| B | laf | kmeans_high | 3/3 | 1807407, 36211, 36130, 37312, 36374 | 0.9252 | 1905919 | 2426–2777 |
| B | maf | intruder | 3/3 | 10615928, 32, 32, 32, 32 | 1.0000 | 0 | 331782–338790 |
| B | maf | yada | 3/3 | 2473641, 32, 32, 32, 32 | 0.9999 | 0 | 83719–86826 |
| B | maf | vacation_high | 3/3 | 95966, 32, 32, 32, 32 | 0.9986 | 0 | 11160–15255 |
| B | maf | kmeans_high | 3/3 | 2171936, 1334, 1333, 1333, 1333 | 0.9976 | 0 | 2714–4067 |
| B | rnd | intruder | 3/3 | 1863324, 1867004, 1865807, 1860561, 1862276 | 0.1999 | 0 | 57–64 |
| B | rnd | yada | 3/3 | 231132, 231039, 231047, 230423, 230051 | 0.2003 | 0 | 52–58 |
| B | rnd | vacation_high | 3/3 | 19237, 19233, 19109, 19269, 19272 | 0.2001 | 0 | 38–42 |
| B | rnd | kmeans_high | 3/3 | 337238, 339162, 339511, 339076, 338569 | 0.1991 | 0 | 51–60 |

¹ Computed only for laf and maf; always 0 for rnd by construction.
² Not decision-relevant (layout mismatch, §0): in build A the decision read other bytes than the ones this counter reads, so the value is not shown.

max_bypass vs run length (intruder `-n`, 1 run each, 32 threads):

| `-n` | time (laf A) | max_bypass laf A | laf B | rnd A | rnd B |
|---|---|---|---|---|---|
| 65536 | 0.95 s | 84605 | 80813 | 51 | 48 |
| 131072 | 1.91 s | 165806 | 164863 | 58 | 60 |
| 262144 | 3.90 s | 328474 | 331866 | 56 | 63 |
| 524288 | 7.78 s | 652780 | 652389 | 60 | 61 |
| 1048576 | 15.69 s | 1305021 | 1335735 | 60 | 56 |

**Verdict: confirmed.** Under laf and maf, resumes concentrate on coroutine 0 (share ≥ 0.925 everywhere, ≥ 0.995 on intruder, yada and vacation_high). `max_bypass` is 50×–6000× rnd's and grows linearly with run length, while rnd stays at ≈ 60. Both criteria in the brief and spec hold, in both builds. The mechanism differs:

- **laf, source logic (B):** exactly §4(e). `unswitchable_excl` ≈ the number of decisions (10.37M of 10.37M on intruder): in almost every decision a coroutine with fewer aborts was skipped only because `unswitchable == 1`. The flag is only cleared when the coroutine is resumed, so it stays excluded. Coroutines 1–4 are resumed ≈ 10 times per thread for the whole run.
- **maf, source logic (B):** starvation, but **not** through `unswitchable` (`unswitchable_excl = 0`). maf only switches to a coroutine with strictly more aborts than the first live one. Never-started coroutines have 0 aborts and coroutine 0's count only grows, so coroutines 1–4 are never started in the first phase. Their 32 resumes (1 per thread) all happen in the drain phase. **maf degenerates to "no switching" until the drain.**
- **published binaries (A):** the decisions read the GC slot bytes (§0), and the result is the same picture. Under laf, each of coroutines 1–4 gets about 2 decision-resumes per thread (63 per run on intruder and vacation_high, once 64, versus 2 × 32 = 64; where the one missing resume goes was not traced). This is consistent with "started once in the first phase, resumed once in the drain", after which coroutine 0 is pinned. kmeans_high fits only loosely (≈ 2567 per index). Under maf, coroutine 0 is pinned and indexes 1–4 get exactly 32 resumes (1 per thread, in the drain). So the §4(e) symptom is real in the published results, but the published code reaches it through §4(h), not through the `unswitchable` path described in §4(e).

## 2. §4(f): `static int decision` shared between threads

The disassembly is of `thread.c` compiled with the exact published STAMP flags (`gcc -Wall -pthread -O3 -I../lib -DMAP_USE_RBTREE -DSTM -I../../tinySTM/include -DTM_STATISTICS3 -I../../tinySTM/libaco -I../../tinySTM/src -I../../tinySTM/src/atomic_ops -DSWITCH_STM -DSCHEDULE_POLICY=<p>`), as `.o` (`objdump -dr --no-show-raw-insn`) and as `-S -fverbose-asm`. `switcher_run` and `switcher_decide` are inlined into `threadWait`/`thread_start`, so there is no `switcher_run` symbol. `objdump -t`: `decision.1` is `l O .bss 4`, a single process-wide object (not `.tbss`, so not thread-local). All accesses are plain `movl` with no lock prefix.

| policy | accesses to `decision.1(%rip)` | where |
|---|---|---|
| 0 rnd | 8 (2 per inlined copy × 4 copies) | load before the `while` test, store inside the loop after every `rand()` |
| 1 seq | 8 | load–add–store on every decision (shared counter, lost updates possible) |
| 2 laf | 16 | store `0` at entry; **store `decision = i` inside both scan loops**; load at the start of the second loop; **reload at `return`** |
| 3 maf | 16 | same pattern as laf |

laf excerpt (one inlined copy):

```
    movl    $0, decision.1(%rip)        # decision = 0;
    ...
.L88:                                   # first scan loop (first live coroutine)
    ...
    movl    decision.1(%rip), %ebp      # for (int i = decision; ...)   <- reload
.L91:                                   # second scan loop
    movl    24(%rax), %edx              # cor->abort_count (see §0)
    ...
    cmpb    $0, 28(%rax)                # cor->unswitchable (see §0)
    jne     .L90
    movl    %ebp, decision.1(%rip)      # decision = i;   <- store inside the loop
    movl    %edx, %r13d
.L90:
    addl    $1, %ebp
    cmpl    $5, %ebp
    jne     .L91
    movl    decision.1(%rip), %ebp      # return decision;   <- reload from memory
```

The store at `.L124` (`decision = i` in the first loop) is in the same copy.

**Verdict: confirmed.** `decision` is shared by every thread that runs the STAMP switcher and is read and written without synchronization. For laf/maf, the value is reloaded at `return`, so a thread can return an index that another thread stored between its last store and the reload. seq becomes a global, racy round robin. For rnd, a thread takes the last value written by any thread whenever it differs from its own index. The *rate* of such cross-thread returns was not measured. In phase 1 every coroutine is live, so a foreign index is still a valid coroutine, and the drain loop retries until it finds a live one. The race changes which coroutine is picked; it cannot pick an invalid one. libstm's copy in `stm.c` has its own `decision`, but STAMP never reaches it (`cur_cor` is set before `stm_start`).

## 3. §4(g): barrier apps destroy unfinished coroutines

| build | benchmark | runs | resumes[0..4] per run | destroyed_unfinished | `Sequence matches gene` | time (s) |
|---|---|---|---|---|---|---|
| A | genome | 3 | 60,25,11,7,3 / 95,22,13,5,5 / 3495,25,18,16,11 | 128, 128, 128 | yes, yes, yes | 0.39, 0.38, 0.37 |
| A | ssca2 | 3 | 0,0,0,0,0 (all runs) | 128, 128, 128 | n/a | 4.45, 4.61, 4.52 |
| B | genome | 3 | 230,224,223,218,212 / 68,40,42,25,27 / 860,769,764,759,754 | 128, 128, 128 | yes, yes, yes | 0.37, 0.38, 0.40 |
| B | ssca2 | 3 | 0,0,0,0,0 (all runs) | 128, 128, 128 | n/a | 4.50, 4.50, 4.45 |

**Verdict: confirmed.** 128 = (cmax − 1) × 32: in every thread, exactly one coroutine finishes and the other four are destroyed at `delete_ca`. Mechanism: the first `thread_barrier_wait` in any thread sets the global `thread_barrier_exist = true`. After that, no thread switches any more (both abort-path yields and the switcher check it). When the running coroutine finishes, `switcher_run` jumps to `delete_ca`.

What it means:

- **genome output is correct in all 6 runs.** Every coroutine of a thread runs the whole `sequencer_run` with the same `threadId` (genome and ssca2 were not adapted to per-coroutine partitions, unlike vacation and kmeans). The coroutine that finishes therefore does the whole partition. From reading the code, the abandoned ones should only have done redundant step-1 hash-set inserts, which are idempotent, so correct output appears to rely on that idempotence rather than on draining. This explanation was not tested.
- **ssca2 never switches at all at 32 threads** (0 decisions in all 6 runs). The first barrier is reached before any switch, so the four destroyed coroutines per thread never started. At 32 threads, the ssca2 "SwitchSTM" numbers are TinySTM with one coroutine per thread plus the switcher's overhead. Other thread counts were not measured.
- **genome switches a little before the first barrier.** Some destroyed coroutines had started. In A, at most 46, 45 and 70 of the 128 per run (bounded by `sum(resumes[1..4])`); the rest never started. Abandoned coroutines can only have yielded inside `stm_rollback`, after releasing their locks, so by the code they should hold no locks (not tested). They never call `TM_THREAD_EXIT`, though, so their `stm_tx` and epoch-GC slots are never released (leak; this may also hold back epoch-GC reclamation). Not measured.
- The paper says `TM_THREAD_EXIT` drains the PCA. The code does not, for genome and ssca2.

## 4. Other observation: yada crash under laf

`yada: mesh.c:229: TMmesh_insert: Assertion 'sharerPtr' failed`, during triangulation:

| build | flags | crashed / runs |
|---|---|---|
| A laf | `-swdbg` (matrix) | 3/3 |
| A laf | `-swdbg` (follow-up) | 0/3 |
| A laf | **no debug flag (binary-equivalent to HEAD)** | 1/3 |
| B laf | `-swdbg` | 1/3 (matrix) + 0/3 (follow-up) |
| A/B maf, A/B rnd | `-swdbg` | 0/12 |

The crash is intermittent and pre-existing (it happens without the debug code). In this matrix it showed only under laf (5 of 15 laf runs, 0 of 12 maf/rnd runs), but Task 12 later reproduced it under rnd and in plain TinySTM as well, root-caused it to a latent ordering bug in STAMP yada's `TMgrowRegion` (not in SwitchSTM or TinySTM: a parked coroutine holding an encroached element only exposes it) and fixed it in `stamp-master/yada/region.c`; see `docs/revision/2026-12-yada-crash.md`. Published yada laf, laf_CI and rnd results should be checked for failed runs.

## Implications for the author (no action taken)

- §4(h) affects every published laf/maf number (and the `_CI` variants). Fixing it for policies 0–3 (either `-DEPOCH_GC` in `Makefile.stm` or moving `gc` to the end of `coroutine_t`) would change laf/maf behaviour.
- `_TP` builds may also overwrite libstm's `status`/`abort_count`/`unswitchable` on every resume (by layout analysis, not verified; §0), which could affect the published breakdown profiles.
- **Author's decisions (2026-11-30), binding for later tasks:** (a) new policies 4–6 decide inside libstm, using libstm's layout; old policies 0–3 stay byte-identical; for policy ≥ 4 builds only, STAMP also gets `-DEPOCH_GC` so the layouts match, and Task 3 adds a sizeof check; (b) the main tables are rerun on EPYC with a new policy; (c) §4(g) is documented as a limitation, no code change; (d) the yada crash gets its own debug task before Task 3.
- §4(g): the published genome results are correct, but they describe a configuration where switching stops at the first barrier; ssca2 never switches.
