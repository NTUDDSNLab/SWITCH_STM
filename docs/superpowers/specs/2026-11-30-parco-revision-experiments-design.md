# PARCO revision: experiment design

Date: 2026-11-30 · Branch: `revision/parco-experiments` (SwitchSTM) and a branch of the same name in `stmMCATS` (symlinked as `MCATS/`).
Inputs: `REVIEWS.md`, `docs/revision/2026-11-27-parco-revision-tasks.md` (task IDs T1–T17 below refer to it).
Resubmission deadline: 2026-12-21.

## 1. Intent

The reviewers asked for evidence the paper does not have yet: per-transaction latency and starvation behaviour (R2.5, R2.7), steady-state throughput and a fair account of MCATS (R2.2, R2.3), the cost of switching under fine-grained transactions (R1.3), a comparison with OS-level preemption (R1.4), and less rudimentary policies (R1.2). The work here produces that evidence, plus a provenance check on the existing switching-strategy data (T5).

Two machines:
- **This machine** (i9-14900, 24C/32T, gcc 11.4) is used to build, instrument, and **validate correctness** at up to 32 threads.
- **EPYC 7R13** (the paper's platform) produces the numbers that go into the paper, at 128 threads. Every experiment ships as a script the author runs there unattended.

## 2. Goals, non-goals, anti-goals

Goals
- Each reviewer-facing experiment maps to a reviewer sentence (§9) and produces a table/figure-ready CSV.
- Existing policies (`rnd`, `seq`, `laf`, `maf`) keep their current behaviour bit-for-bit, so the submitted data stays reproducible.
- New policies fix the stale-`unswitchable` defect (§4) without changing the old ones.
- Every measurement has a built-in consistency check (§8) so a wrong number is caught on this machine, not after the EPYC run.

Non-goals
- Running PRESTO experimentally (T15). It needs the unobtainable Timestretch kernel module; only an emulator exists. Comparison stays qualitative, backed by the M1 OS-switch/signal baselines (§6).
- Non-loop applications beyond the synthetic `txbench` (T16 is covered only through `txbench` skew and irregular task cost).
- Rewriting the paper text. This design only produces data; the writing tasks consume it.

Anti-goals (would make this a failure even if it runs)
- Instrumentation that perturbs what it measures by more than ~3% end-to-end, or that is compiled into the configurations used for the headline execution-time numbers.
- A run whose log cannot prove which policy, `cmax`, and flags built it (the T5 failure mode).
- Silent changes to the old policies' decisions.

## 3. Constraints and facts established so far

- `cmax` = `MAX_COR_PER_THREAD` = number of coroutines per thread. The real default is **5** (the paper's "cmax = 1" is a typo, confirmed by the author). With `cmax = 1` there is no switching at all: only the potential-conflict wait and the random back-off in `switcher_run` remain.
- Configuration is done by rewriting `tinySTM/Makefile`, `stamp-master/common/Makefile.stm` and `tinySTM/include/param.h` in place (see `CLAUDE.md`). New flags need both `-D`/`-U` lines and an entry in both reset functions.
- The `SCHEDULE_POLICY` reset fix in `simulation_function.py` (uncommitted on `master`) is part of this branch.
- tinySTM's own `test/bank` and `test/intset` cannot run with `SWITCH_STM`: coroutines are only created by STAMP's `lib/thread.c`, and the abort path would call `aco_yield()` from the main context. Any new benchmark must use the STAMP thread library.
- MCATS (`stmMCATS`) builds with its `compile.sh` and runs on this machine. It reads `mcats_conf.txt` from the working directory (`TX_PER_CYCLE=1000 INITIAL_MAX_ADMITTED_TX=8`). Its tuner runs once per collector round across all N threads (`TX_PER_CYCLE / N` commits per collector) and moves `max_allowed_running_transactions` by +1/−1/−2 per round. Observed at 32 threads: genome takes 2.2 s with 57.6 M aborts, against 1.0 s at 4 threads.
- On the hybrid i9-14900, microbenchmarks pin to a P-core.

## 4. Paper-vs-code findings this design acts on

| # | Paper | Code | Action |
|---|---|---|---|
| a | PCA = array of linked lists, one row per transaction type | flat array of `cmax` coroutines, linear scan | writing only (T13) |
| b | Context saved, control returns to switcher | `aco_yield()` inside `stm_rollback`, before `LONGJMP`; resume restarts the same transaction | writing (T2/R2.4) |
| c | Switcher checks potential conflicts of the **candidate** Tx_j before resuming it | The **aborting** Tx_i checks its own pred sets in `int_stm_prepare`, which `stm_rollback` calls (`stm_internal.h:1620`) *before* its switch-yield. On conflict it sets `unswitchable = 1` and yields from inside the `restart:` loop. When resumed it re-checks, and on a pass it clears its pred sets and then yields a second time at `stm_internal.h:1654` before `LONGJMP`. A candidate is never checked by the switcher. | new policies move the check into the switcher and keep the pred sets populated until resume (§5) |
| d | Abort counter per transaction | `cur_cor->abort_count`, per coroutine, cumulative, never reset | keep (it gives LAF an aging property); fix the text |
| e | — | **Suspected starvation defect:** LAF/MAF only pick a coroutine with index above the first live one if `unswitchable == 0`, and the flag is only cleared when that coroutine is resumed. A coroutine whose check failed once is never chosen again until the drain phase. | verify (E2), fix in new policies (§5) |
| f | — | `static int decision` in `switcher_decide` is shared by every thread of the translation unit (data race; `seq` becomes a global round robin) | verify via disassembly (E2); new policies use per-thread state |
| g | `TM_THREAD_EXIT` drains the PCA | with `thread_barrier_exist` (genome, ssca2) `switcher_run` jumps to `delete_ca` and destroys unfinished coroutines | verify (E2) with genome's `Sequence matches gene` check and an unfinished-coroutine counter |
| h | (found by E2) | libstm is built with `-DEPOCH_GC` but STAMP's `thread.c` is not, so `coroutine_t` has two layouts. The inlined `switcher_decide` reads `abort_count`/`unswitchable` from libstm's `gc` bytes, so the published laf/maf do not schedule by abort count. | see the decisions below |

**E2 outcome and the author's decisions (2026-11-30).** §4(e), (f), (g) and the new (h) are confirmed. Details are in `docs/revision/2026-12-e2-defect-verification.md`.
1. Policies 4–6 decide inside libstm (`switch_policy.c`), so they use libstm's layout. For policy ≥ 4 builds only, STAMP also gets `-DEPOCH_GC`, and `switcher_init` checks `sizeof(coroutine_t)` against libstm's value. Old policies 0–3 stay byte-identical to the published build.
2. The paper's main results are rerun on EPYC with the new default policy (E8 below).
3. §4(g) is documented in the paper as a limitation (thread-internal barriers stop switching; ssca2 never switches). No code change.
4. The intermittent yada crash under laf gets a root-cause investigation before any EPYC run (plan Task 12).

## 5. New switching policies (author's decision: option B)

The old policies 0–3 are untouched. New policy IDs:

| ID | Name (`simulation.py` label) | Rule |
|---|---|---|
| 4 | `rndpc` (`-switch_rndpc`, `-switch_rndpc_CI`) | Random candidate among live coroutines other than the current one, **checked by the switcher before resume**. Scan cyclically from a random start and take the first candidate with no predicted conflict. If every candidate is predicted to conflict, take a random live candidate anyway. If no other coroutine is live, keep the current one. |
| 5 | `lafpc` (`-switch_lafpc`, `-switch_lafpc_CI`) | Visit live coroutines (current included) in increasing `abort_count`, ties broken by index, and take the first with no predicted conflict. If all are predicted to conflict, take the minimum-`abort_count` one. |
| 6 | `lafb` (`-switch_lafb`, `-switch_lafb_CI`) | `lafpc` plus **bounded bypass**: each live coroutine counts how many decisions passed it over (reset when chosen). If any count reaches `K = SWITCH_BYPASS_LIMIT` (default `2 * MAX_COR_PER_THREAD`, in `param.h`), the coroutine with the largest count is chosen regardless of predicted conflicts. Guarantees that a pending coroutine is resumed within `K + cmax − 1` switch decisions. *(Proposed for T4/T17; the author can drop it.)* |

Mechanics common to 4–6:
- A new function exported by tinySTM, `int stm_tx_predicted_conflict(struct stm_tx *tx)`, returns 1 if any entry in `tx->pred_r_set` or `tx->pred_w_set` is currently write-locked. It must live in `stm.c`, because `switcher_run` is also compiled inside STAMP's `lib/thread.c`, which cannot see `stm_tx` internals. All pending coroutines are suspended inside `stm_rollback`, so they own no locks and every write-locked entry belongs to another thread. A coroutine that has not started yet has empty pred sets, so it never conflicts.
- For policies ≥ 4 the whole `SWITCH_STM` block in `int_stm_prepare` (the `restart:` check loop *and* the pred-set clearing after it) is compiled out. Pred sets therefore stay populated from `stm_rollback`'s copy until the switcher has checked them. `int_stm_start` already clears them for a new transaction. `unswitchable` is neither read nor written, so no flag can go stale.
- Decision state is per thread (`__thread`), and random numbers come from a per-thread xorshift, not `rand()`. The `rand()`-based back-off loop in `switcher_run` stays unchanged for every policy, so that old and new policies differ only in the decision. Its cost is measured in M4.
- Live = `co->is_end == 0`. All three policies filter it themselves, so they are also correct in the drain phase.

## 6. Experiments

Common settings: `cmax = 5` unless stated; base flags `CM_SUICIDE`, `IRREVOCABLE_ENABLED`, `EPOCH_GC`, `WRITE_BACK_ETL`. "Local" = this machine at 32 threads, 3 runs (validation). "EPYC" = 128 threads, 20 runs, the 600 s timeout kept.

### E0: configuration provenance (supports T5; prerequisite for all)
At `stm_init`, tinySTM prints one line, for example `CONFIG: SWITCH_STM=1 POLICY=5 CMAX=5 CI=1 CM=SUICIDE DESIGN=WBETL LAT=0 TS=0 ...`, built from the compile-time macros. Parsers reject any log whose `CONFIG` line disagrees with its label. Every results directory also gets `meta.json` (hostname, `lscpu`, gcc version, kernel, git hash and dirty flag of both repos, date, command line).

### E1: switching-strategy provenance and policy comparison (T5, T12)
- Policies: `rnd`, `seq`, `laf`, `maf`, `rndpc`, `lafpc`, `lafb`, each with and without `_CI`; all 10 STAMP benchmarks; `cmax = 5`.
- Also reports Post-Switch Commit Rate (PSCR) through the existing `SWITCH_STM_METRIC_PROFILE`.
- T5 verdict: compare EPYC `rnd` vs `laf` with the paper's Table 4. Code reading already shows the old script bug could only have turned `rnd`/`seq` into **maf**, not laf, and that `param.h` first held 3 on 2026-01-10 23:54.

### E2: verification of suspected defects (§4 e, f, g)
- Built with a new `SWITCH_STM_DEBUG_STATS` flag (both `-D`/`-U` lines). Per thread, accumulated at exit, it counts:
  - resumes per coroutine index;
  - decisions in which a live coroutine was excluded only because `unswitchable == 1`;
  - the longest run of decisions that passed over each coroutine (`max_bypass`);
  - coroutines destroyed at `delete_ca` with `is_end == 0`;
  - for policies 4–6, also prechecks done, prechecks positive, and fallbacks taken.
- §4(e) is confirmed if, under `laf`/`maf`, resumes concentrate on coroutine 0 and `max_bypass` grows with run length. The check is that it does not do so under `rnd` or `lafpc`.
- §4(f): inspect `objdump -d` of `switcher_decide` in the built `thread.o` to see whether `decision` is kept in a register or re-read from memory.
- §4(g): genome and ssca2 under `laf` at 32 threads. Look at `Sequence matches gene` and the destroyed-unfinished counter. If coroutines are destroyed unfinished, report to the author before anything else; it affects the correctness of published genome/ssca2 results.
- Local is enough for E2; EPYC repeats only the 128-thread counters.

### E3: per-transaction latency, waiting time, starvation (T8, T4; R2.5, R2.7)
- New flag `STM_LATENCY_PROFILE` for all tinySTM configurations (suicide, polka, shrink, ats, switch_*). For each committed transaction instance it records:
  - **L** = commit time − first-attempt start time (CLOCK_MONOTONIC);
  - **A** = aborts of this instance;
  - **W** = total time suspended while another coroutine ran (time waiting in the PCA);
  - **S** = number of such suspensions.
- The first attempt is the `int_stm_start` call at nesting 0. Retries re-enter through rollback, not `int_stm_start`; verify this before relying on it. "Another coroutine ran" is detected with a per-thread resume sequence number that `switcher_run` increments before every `aco_resume`.
- Storage: per-thread log-linear histograms (power-of-two major buckets, 32 sub-buckets, ≤3% relative error), merged at exit. Output: `LAT_SUMMARY metric=<L|W|A|S> n= mean= p50= p90= p99= p999= max=` plus a `LAT_HIST` bucket dump, for CDF plots.
- Configurations: suicide, ats, shrink, `laf_CI`, `rnd_CI`, `lafpc_CI`, `lafb_CI`. Benchmarks: all 10.
- Deliverables: a table of L/W percentiles per benchmark; CDFs of L for intruder, yada, vacation_high, kmeans_high; and `max_bypass` from E2 as the starvation metric.

### E4: steady-state throughput (T9; R2.3, R2.2)
- New flag `STM_THROUGHPUT_SAMPLE`:
  - Each thread updates commit and abort counters in its own cache-line-padded slot of a global array.
  - A sampler pthread, created in `stm_init`, reads all slots every `STM_SAMPLE_US` (default 10000) and buffers the samples in memory.
  - At `stm_exit` it takes a last sample and prints `TS <t_us> <commits> <aborts> [extra]` lines.
- The same sampler is ported to `stmMCATS/tinySTM` with two extra columns, `max_allowed_running_transactions` and a tuning-cycle counter (incremented in `stm_tune_scheduler`).
- Metrics: end-to-end time; throughput over the middle 50% of the active span (first to last commit); throughput over the last 50%; and, for MCATS, the time at which `max_admitted` stops moving by more than 1 for 10 consecutive tuning cycles (calibration end, or "never").
- Configurations: suicide, polka, shrink, ats, mcats, `laf_CI`, `lafpc_CI`. Benchmarks: intruder, yada, vacation_high, genome, kmeans_high. Plots: commits/s over time per configuration, with MCATS's `max_admitted` on a secondary axis.

### E5: switching overhead microbenchmarks (T10 M1–M5; R1.3, R1.4)
New top-level `microbench/` directory, built against the same libaco and tinySTM headers. Each binary runs pinned, repeats 30 times, and reports the median plus the interquartile range (IQR) in ns and in cycles (`rdtscp`, converted with a measured TSC frequency).

- **M1 switch cost:**
  - libaco resume+yield round trip, configured as SwitchSTM configures it (one private share stack per coroutine), for `cmax` ∈ {1,2,5,9,16} round-robin and for stack depth at yield of 0/4 KB/64 KB.
  - Also a single shared stack, to show the copy cost avoided by the current design.
  - Scale baselines: function call, CAS, `sched_yield()`, two-thread condvar ping-pong (kernel context switch, the OS-level alternative of R1.4), and self-signal delivery and return (the mechanism class PRESTO relies on).
- **M2 decision cost:** the real `switcher_decide` (included from `switcher.h` with stub globals) for policies 0–6 × `cmax` ∈ {1,2,5,9,16}. Policies 4–6 are measured with a stub conflict oracle whose hit rate is set to 0%, 50% or 100%.
- **M3 conflict-check and pred-set copy cost:** an exact replica of the `int_stm_prepare` scan and the `stm_rollback` copy, with the file and line it mirrors cited in a comment. N ∈ {1, 4, 16, 64, 256, 1024, 4096} entries, with locks hot (L1) and cold (random addresses in an 8 MB lock table, the size of tinySTM's 2^20 lock array).
- **M4 in-situ abort-path cost:** `txbench` forced-abort mode (E6) on 1 thread, abort the first k attempts of every task, switch build vs suicide build. Δ per abort is measured as a function of R+W. This is the real composite cost, including `rand()`.
- **M5 memory:** RSS and VSZ from `/proc/self/status` for threads ∈ {1, 32, 128} × `cmax` ∈ {1,2,5,9,16}, split into share stacks (2 MB reserved each; resident = touched), save stacks, `coroutine_t`, tx descriptor + r/w sets + pred sets.
- **Internal consistency check:** M4's per-abort Δ should match M1 + M2 + M3(N=R+W) + measured back-off within ±25%. A larger gap means a measurement is wrong or an unmodelled cost exists, and is investigated before the data is used.

### E6: `txbench`, break-even and irregular workloads (T10 M4/M6, T16, ablation)
New STAMP-style app `stamp-master/txbench/` (with `Makefile.stm`, linked with `lib/thread.c` so coroutines work):
- Shared array of S words; total sum known.
- Task pool: a global task counter, fetched in its own transaction (the loop-based pattern of the paper's Listing 1).
- Per task, in one transaction: R reads plus W transfers of one unit between two slots (sum preserved). Indices come from an RNG seeded by the task id (identical across configurations), drawn uniform or Zipf(θ).
- Optional non-transactional work per task: fixed, or exponential (irregular).
- Verification at exit: the sum is unchanged, the task counter equals T, and a per-task done bitmap written inside the task's transaction has every bit set exactly once. It prints `txbench verify: PASS|FAIL`.
- Modes: normal; forced-abort (`-F k`, for M4); optional `chain` mode (k dependent transactions per task, for the R2.6 discussion; P2).
- **M6 break-even sweep:** R+W ∈ {2, 8, 32, 128, 512} × contention {S ∈ {2^10, 2^14, 2^20}, Zipf θ ∈ {0, 0.9, 1.2}} × configurations {suicide, cmax=1, `laf_CI`, `lafpc_CI`, `rnd_CI`}. Output: a speedup-vs-suicide heatmap.
- **Ablation on STAMP:** suicide → `cmax = 1` (potential-conflict wait plus back-off, no switching) → `cmax = 5` (`laf_CI` and `lafpc_CI`). This separates the gain from switching from the gain from waiting. It needs a `set_max_cor()` rewrite of `param.h`, analogous to `set_schedule_policy`, and a `-cmax N` option.

### E7: MCATS fairness (T14, T1; R2.2)
- MCATS on the standard inputs at threads ∈ {1, 2, 4, 8, 16, 32 (local) / 128 (EPYC)}, with E4 sampling.
- MCATS and suicide/`laf_CI` on **long** inputs (about 8× the work: larger `-n` for intruder, `-t` for vacation, `-n` for genome; exact values chosen so that suicide at 128 threads runs ≥ 60 s) at the maximum thread count.
- The question is whether MCATS converges once calibration has time; report calibration-end time from E4.

### E8: main-table rerun (author's decision after E2)
- The 10 STAMP benchmarks × {suicide, polka, shrink, ats, new default}, `cmax = 5`, 128 threads (EPYC, 20 runs) or 32 threads (local).
- The new default is whichever of `lafpc_CI` and `lafb_CI` has the lower local E1 geomean.
- It replaces the data behind Table 2 and Figs. 6–9, because the published `switch_laf_CI` did not implement LAF (§4(h)). `run_epyc.sh` runs E8 first.

## 7. Scripts and layout

- `scripts/revision/rev_run.py <experiment> --profile local|epyc [--runs N] [--threads ...] [--bench ...]`:
  - reuses `simulation_function.py`'s reset/configure/build functions;
  - the new flags are passed through a generic extra-defines mechanism;
  - writes `results/revision/<experiment>/<hostname>/<label>_<threads>.stm` plus `meta.json`;
  - refuses to start if the git tree of tinySTM sources is dirty in an unexpected way.
- `scripts/revision/run_epyc.sh` runs E1–E7 in order with the EPYC profile, logs progress with timestamps, and can resume a phase that already has complete logs. A header prints the estimated wall time per phase.
- `scripts/revision/mcats_run.py` (in this repo) drives the MCATS tree: builds with or without the sampler and writes `mcats_conf.txt` in the run directory.
- Parsers and plots:
  - `tables/parse_revision.py`: CONFIG check, LAT/TS/debug-stat parsing, producing one CSV per experiment;
  - `plot/plot_revision.py`: matplotlib PNG/PDF for each deliverable figure.
- The `-switch_*pc` and `-switch_lafb` flags, `-cmax`, and the `txbench` entries are also added to `simulation.py`, so that the existing workflow can run them.

## 8. Validation on this machine (acceptance criteria)

All at 32 threads unless stated; each is a script check that prints PASS/FAIL.

1. Builds: every configuration in E1–E7 builds from a clean tree, and the `CONFIG:` line matches the label.
2. Old policies unchanged: with profiling flags off, the preprocessed `switcher.h`/`stm_internal.h` for policies 0–3 is identical to `master` apart from the CONFIG print. Checked by diffing `gcc -E` output with and without the branch's changes.
3. STAMP correctness: every benchmark completes for every configuration within the timeout, genome prints `Sequence matches gene: yes`, and the other apps' built-in checks pass.
4. New policies: `rndpc`, `lafpc` and `lafb` resume every coroutine index at least once per thread on intruder and yada (E2 counters). `lafb`'s `max_bypass` ≤ `K + cmax − 1`.
5. E3: number of latency samples = total commits reported by `TM_STATISTICS3`; W = S = 0 for non-switch configurations; for each instance, L ≥ W.
6. E4: commits in the last sample = `TM_STATISTICS3` commits (exact); the sampler's own CPU use is below 1%.
7. Perturbation: execution time with `STM_LATENCY_PROFILE` or `STM_THROUGHPUT_SAMPLE` vs without, within 3% (geomean over the 10 benchmarks, 3 runs). Otherwise the instrumentation is reworked.
8. `txbench`: `verify: PASS` in every mode and configuration; identical task-id-seeded access sequences across configurations (hash printed).
9. E5: M1 results stable (IQR < 10% of the median); the M4 vs component-sum consistency holds (±25%).
10. MCATS: builds with and without the sampler; sampler commits = MCATS-reported commits.
11. `run_epyc.sh --dry-run` prints the full command list and the time estimate without running anything.

## 9. Reviewer traceability

| Reviewer point | Evidence produced |
|---|---|
| R1.1 loop-only scope | E6 `txbench` (task pool, irregular cost, optional chain mode); feeds T3 |
| R1.2 rudimentary policies / irregular workloads | E1 (7 policies × CI), E6 skew/irregular sweep |
| R1.3 overhead under fine-grained tx | E5 M1–M5, E6 break-even at R+W = 2, STAMP ablation |
| R1.4 OS-level preemption (PRESTO) | E5 M1 kernel-switch and signal baselines (quantitative); PRESTO itself qualitative |
| R2.2 MCATS paragraph | E7 thread sweep and long inputs, E4 calibration trajectory |
| R2.3 steady-state throughput | E4 |
| R2.4 transaction context vs PRESTO | §4(b) mechanism facts; writing |
| R2.5 latency / timeline of transactions | E3 L, W, S distributions |
| R2.6 scenarios / causal dependence | E6 chain mode (optional); writing |
| R2.7 starvation / fairness | E2 `max_bypass`, E3 W tail, `lafb` bound |
| Data integrity (T5) | E0 CONFIG line, E1 rerun |

## 10. Approaches considered

1. **Fix old policies in place and rerun everything** (option A). The data would match the code, but the submitted results would no longer be reproducible, and all main tables would have to be rerun. Rejected by the author.
2. **Keep old policies; add new ones with the switcher-side precheck** (option B). Chosen by the author: old data stays reproducible, the new policies match the paper's described mechanism (§4 c), and the stale flag disappears.
3. Instrument everything in one always-on profile build. Rejected: perturbation would contaminate execution-time results. Separate flags, and a measured perturbation check, instead.

## 11. Calls made by the designer (author may override)

- Policy names `rndpc`/`lafpc`/`lafb`, IDs 4–6, and including `lafb` at all.
- `rndpc` excludes the current coroutine (like `rnd`); `lafpc` includes it (like `laf`).
- Fallback when every candidate is predicted to conflict: resume anyway, never spin in the switcher.
- `switcher_run`'s `rand()` back-off kept for all policies (comparability); its cost reported in M4.
- 10 ms sampling interval; steady state = middle 50% of the active span.
- Histogram precision ≤3%; consistency tolerance ±25% for M4.
- Local validation uses 3 runs. EPYC run counts:
  - 20 runs for E1, E6 ablation and E7, which yield execution-time tables, matching the paper (E7 was cut to 10 on 2026-12-01, the author's decision, to limit the EC2 cost);
  - 5 runs for E2–E4 and the M6 sweep, which yield distributions, counters and time series, whose shape is stable across runs.
  - `run_epyc.sh` prints the resulting wall-time estimate, measured from the local runs and scaled, so the author can cut runs if EPYC time is limited.

## 12. Left to the builder

File-level layout inside `scripts/revision/` and `microbench/`, plotting style, exact long-input parameters (subject to the ≥ 60 s rule), the xorshift variant, and the TSC-frequency measurement method.
