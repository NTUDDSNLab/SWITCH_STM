# PARCO Revision Experiments Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build the instrumentation, new switching policies, benchmarks and run scripts that produce the reviewer-requested evidence (E0–E7). Validate them at 32 threads on this machine and package them for a 128-thread run on EPYC.

**Architecture:**
- All new runtime features are compile-time flags in tinySTM, toggled by the existing Makefile-rewriting workflow (`simulation_function.py`).
- New policies 4–6 live beside the untouched policies 0–3 behind `#if SCHEDULE_POLICY >= 4`.
- A Python layer (`scripts/revision/`) drives the experiments: it configures, builds and runs, writes provenance, and checks consistency.
- Parsers and plots turn logs into CSVs and figures.
- MCATS gets the same throughput sampler on a branch of its own repo.

**Tech Stack:** C (gcc, gnu99), libaco, tinySTM, STAMP, Python 3 stdlib `unittest` (pytest is not installed), matplotlib/pandas (installed), bash.

**Spec:** `docs/superpowers/specs/2026-11-30-parco-revision-experiments-design.md`. Read §4–§8 before any task.

## Global Constraints

- Branch `revision/parco-experiments` in SwitchSTM. Branch `revision/parco-experiments` in `/home/sylab/PunchShadow/stmMCATS` (the `MCATS/` symlink) for Task 6 only.
- `cmax` = `MAX_COR_PER_THREAD`, default **5**.
- Policies 0–3 must preprocess byte-identically to `master` when no new flag is on (spec §8.2). Every new line in shared code sits behind `#if SCHEDULE_POLICY >= 4` or a new flag.
- New Makefile flags: `STM_LATENCY_PROFILE`, `STM_THROUGHPUT_SAMPLE`, `SWITCH_STM_DEBUG_STATS`. Each gets a `# DEFINES += -D…` / `DEFINES += -U…` pair in `tinySTM/Makefile`, a commented `# CFLAGS   += -D…` line in `stamp-master/common/Makefile.stm` (three spaces after `CFLAGS`, like the existing lines), and entries in **both** reset functions (`CLAUDE.md`).
- New policy IDs: 4 `rndpc`, 5 `lafpc`, 6 `lafb`. `SWITCH_BYPASS_LIMIT` defaults to `(2 * MAX_COR_PER_THREAD)`.
- Output record prefixes, one record per line: `CONFIG:`, `SWDBG`, `LAT_SUMMARY`, `LAT_HIST`, `TS`, `MB,`, `txbench verify:`, `access_hash=`.
- Results go under `results/revision/<experiment>/<hostname>/`. Add `results/` to `.gitignore`.
- Local profile: 32 threads, 3 runs. EPYC profile: 128 threads. Runs: 20 for E1, the E6 ablation and E7; 5 for E2–E4 and the M6 sweep. Timeout: 600 s per run.
- Commit after every task, with the `Co-Authored-By` trailer from the session. Never commit `tinySTM/Makefile`, `stamp-master/common/Makefile.stm` or `tinySTM/include/param.h` in a run-modified state. Commit them only with deliberate structural edits (new flag lines, `#ifndef` guards), after resetting to the suicide state.

## Review Focus

1. **A build interrupted mid-configuration** leaves the Makefiles mixed. The next experiment must still build exactly its label, or refuse. → Task 1 test `test_configure_from_dirty_state`.
2. **A run that times out or crashes** (600 s, segfault) must be reported as a failed run, never parsed as a zero or missing time. `run_epyc.sh --resume` must redo it. → Task 10 test `test_failed_run_detected`; Task 9 test `test_resume_counts_only_complete_runs`.
3. **Logs append** (`run_tests` opens with `"a"`). Rerunning a phase must not double-count runs. → Task 9 test `test_resume_counts_only_complete_runs`.
4. **Fewer tasks than coroutines** (`txbench -T 10` at 32 threads × cmax 5): coroutines end at once, so phase 1 ends early. Output must still verify. → Task 7 step "tiny task count".
5. **Long runs overflow the sampler buffer** (600 s at 10 ms is 60 000 samples). It must grow, not crash or drop the final sample. → Task 5 test `test_buffer_grows`.

---

### Task 1: Provenance (E0) and configuration plumbing

**Files:**
- Modify: `tinySTM/src/stm.c`. In `stm_init`, print the CONFIG line once.
- Modify: `tinySTM/include/param.h`. Wrap `SCHEDULE_POLICY` and `MAX_COR_PER_THREAD` in `#ifndef … #endif`; add `SWITCH_BYPASS_LIMIT`.
- Modify: `tinySTM/Makefile` and `stamp-master/common/Makefile.stm`: add the three new flag pairs/lines.
- Modify: `simulation_function.py`: add `set_max_cor`, `apply_extra_defines`, and extend both reset functions; add an `extra_defines` parameter to every `simulate_*` function, applied after the reset and before `make`.
- Modify: `simulation.py`: add `-cmax N`, `-latency`, `-tput`, `-swdbg` modifiers.
- Create: `scripts/revision/__init__.py`, `scripts/revision/revlib.py`
- Create: `tests/revision/test_config.py`
- Modify: `.gitignore` (add `results/`)

**Interfaces:**
- Produces:
  - `set_max_cor(n: int, param_path='tinySTM/include/param.h') -> None`: regex rewrite like `set_schedule_policy`; raises `RuntimeError` unless exactly one match.
  - `apply_extra_defines(flags: list[str], stm_makefile='tinySTM/Makefile', stamp_makefile='stamp-master/common/Makefile.stm') -> None`: for each flag in {`STM_LATENCY_PROFILE`, `STM_THROUGHPUT_SAMPLE`, `SWITCH_STM_DEBUG_STATS`}, uncomment `-D`, comment `-U`, uncomment the STAMP `CFLAGS` line. Raises `ValueError` on an unknown flag.
  - `revlib.write_meta(out_dir: str, argv: list[str]) -> str`: writes `meta.json` (hostname, `lscpu`, `gcc --version`, `uname -r`, git hash + dirty flag of SwitchSTM and stmMCATS, ISO date, argv) and returns its path.
  - `revlib.parse_config_line(text: str) -> dict[str, str]`: parses the first `CONFIG:` line into key→value.
  - `revlib.expected_config(label: str, cmax: int, extra: list[str]) -> dict[str, str]`: maps a run label (e.g. `switch_lafpc_CI`) to the expected keys.
  - CONFIG line format, exactly: `CONFIG: SWITCH_STM=<0|1> POLICY=<n|-> CMAX=<n|-> CI=<0|1> CM=<SUICIDE|MODULAR|...> POLKA=<0|1> SHRINK=<0|1> ATS=<0|1> DESIGN=<WBETL|WBCTL|WT> LAT=<0|1> TS=<0|1> SWDBG=<0|1>`

- [ ] **Step 1: Write failing tests** in `tests/revision/test_config.py` (`unittest`). Each test works on temp copies of the three config files.
  - `test_set_max_cor_rewrites_once`: after `set_max_cor(1)`, `#define MAX_COR_PER_THREAD 1` is present (whitespace-insensitive) and the rest of the file is unchanged.
  - `test_apply_extra_defines_toggles_both_files`: after `apply_extra_defines(['STM_LATENCY_PROFILE'])`, the `-D` line is active and the `-U` line commented in `tinySTM/Makefile`, and the STAMP line is active. After `reset_makefile_config_to_suicide()` + `reset_makefile_stm_config_to_suicide()`, all three new flags are off.
  - `test_unknown_flag_rejected`: `ValueError`.
  - `test_parse_config_line`: input `"x\nCONFIG: SWITCH_STM=1 POLICY=5 CMAX=5 CI=1 CM=SUICIDE POLKA=0 SHRINK=0 ATS=0 DESIGN=WBETL LAT=0 TS=0 SWDBG=0\n"` gives `{'POLICY': '5', 'CMAX': '5', ...}`.
  - `test_expected_config_switch_label`: `expected_config('switch_lafpc_CI', 5, [])` has `POLICY='5'`, `CI='1'`, `SWITCH_STM='1'`. `expected_config('suicide', 5, [])` has `SWITCH_STM='0'`, `POLICY='-'`.
  - `test_configure_from_dirty_state` (Review Focus 1): pre-dirty the temp Makefile with `-DSHRINK_ENABLE` and `-DSWITCH_STM_DEBUG_STATS` active, then run the reset + switch configuration. Assert only the switch flags are active.

  For the tests to run on temp copies, the functions must accept paths. Give `reset_makefile_config_to_suicide` and `reset_makefile_stm_config_to_suicide` optional path parameters that default to today's literals.

- [ ] **Step 2: Run** `python3 -m unittest tests.revision.test_config -v`. Expected: FAIL/ERROR (functions missing).
- [ ] **Step 3: Implement** the Python functions above and the Makefile/`param.h` edits. In `stm.c` the CONFIG values come from the preprocessor (`#ifdef` chains); `POLICY` and `CMAX` print `-` when `SWITCH_STM` is undefined. Use `printf`, then `fflush(stdout)`.
- [ ] **Step 4: Run the unit tests.** Expected: all PASS.
- [ ] **Step 5: Build smoke.**
  - Run `python3 simulation.py -suicide -benchmark intruder -threads_list 4 -log_path /tmp/claude-1000/-home-sylab-PunchShadow-SWITCH-STM/<session>/scratchpad/t1`, then the same with `-switch_laf -cmax 5`.
  - Expected: each log contains one CONFIG line per run, matching `expected_config` (`SWITCH_STM=0` / `SWITCH_STM=1 POLICY=2 CMAX=5`).
- [ ] **Step 6: Reset the config files to the suicide state, then commit.** Message: `Add CONFIG provenance line and revision config plumbing`.

---

### Task 2: Debug counters (E2) and verification of the suspected defects

**Files:**
- Modify: `tinySTM/include/switch_table.h`, `tinySTM/src/switch_table.c`: per-thread counters and merge/print, under `SWITCH_STM_DEBUG_STATS`.
- Modify: `tinySTM/src/switcher.h` (`switcher_run`): call the hooks.
- Modify: `tinySTM/src/stm.c` (`stm_init`): `atexit(switch_dbg_print)` under the flag.
- Create: `docs/revision/2026-12-e2-defect-verification.md` (the report).

**Interfaces:**
- Produces:
  - `static inline void switcher_note_decision(coroutine_array_t *ca, int chosen);` in `switcher.h`. Compiled when `SCHEDULE_POLICY >= 4 || defined(SWITCH_STM_DEBUG_STATS)`. Updates per-coroutine `bypass` (live and not chosen → +1; chosen → 0). Called in `switcher_run` right after every `switcher_decide`, in both phases. Policy 6 depends on it, so it is **not** debug-only.
  - In `switch_table.h`, debug-only: `void switch_dbg_on_decision(coroutine_array_t *ca, int chosen, int cur);` Updates the per-thread `max_bypass` (read from `bypass`), `resumes[chosen]++`, and `unswitchable_excl`. `unswitchable_excl` is computed for policies 2/3 as: a live coroutine with `unswitchable == 1` whose `abort_count` was strictly below the chosen one's.
  - `void switch_dbg_on_destroy(coroutine_array_t *ca);` Counts `is_end == 0` coroutines; call it right before `coroutine_array_delete` in `switcher_run`.
  - `void switch_dbg_thread_merge(void);` Called at the end of `switcher_run`; adds to globals atomically.
  - `void switch_dbg_print(void);` Prints exactly one line: `SWDBG resumes=<r0>,<r1>,...,<r(cmax-1)> unswitchable_excl=<n> max_bypass=<n> destroyed_unfinished=<n> prechecks=<n> precheck_hits=<n> fallbacks=<n>`.
  - `extern __thread unsigned long switch_dbg_prechecks, switch_dbg_precheck_hits, switch_dbg_fallbacks;` Task 3 increments these.
  - `coroutine_t` gains `int bypass;` under `#if SCHEDULE_POLICY >= 4 || defined(SWITCH_STM_DEBUG_STATS)`.

- [ ] **Step 1: Write the failing check.** Create `scripts/revision/check_swdbg.py` with `parse_swdbg(text: str) -> dict`, plus a test in `tests/revision/test_swdbg.py`:
  - `test_parse_swdbg`: parses the line format above; `resumes` becomes a list of ints.
  - `test_missing_swdbg_raises`: `ValueError` when no line is present.
- [ ] **Step 2: Run** `python3 -m unittest tests.revision.test_swdbg -v`. Expected: FAIL.
- [ ] **Step 3: Implement** the parser and the C counters.
- [ ] **Step 4: Run the unit test** (PASS). Then build `-switch_laf -swdbg -cmax 5` and run intruder at 32 threads. Expected: one `SWDBG` line; `sum(resumes)` > 0.
- [ ] **Step 5: Verification runs** (32 threads, 3 runs each, `-swdbg`), into `results/revision/E2/<host>/`:
  - `laf`, `maf`, `rnd` on intruder, yada, vacation_high, kmeans_high;
  - `laf` on genome and ssca2.
- [ ] **Step 6: Disassembly.** Run `objdump -d --no-show-raw-insn stamp-master/lib/thread.o`. Inspect `switcher_run`, where `switcher_decide` is inlined: does the code load/store `decision` from a RIP-relative static address inside the scan loops, or only at entry/exit? Record the relevant instruction excerpt.
- [ ] **Step 7: Write the report** `docs/revision/2026-12-e2-defect-verification.md`. One section per suspected defect (spec §4 e/f/g): what was measured, a table of numbers, and a verdict (confirmed / not confirmed / inconclusive).
  - §4(e) is confirmed if under laf/maf `resumes[0]` dominates and `max_bypass` is large relative to rnd.
  - §4(g): genome's `Sequence matches gene` line plus `destroyed_unfinished`.
- [ ] **Step 8: Commit** the code and the report. Message: `Add switcher debug counters and E2 defect verification`.
- [ ] **Step 9: CHECKPOINT. Stop and report the three verdicts to the author before Task 3.** If `destroyed_unfinished > 0` or genome prints `no`, say so first: it affects published genome/ssca2 results.

---

### Task 3: New policies rndpc / lafpc / lafb (spec §5)

**Files:**
- Modify: `tinySTM/src/stm.c`: define `stm_tx_predicted_conflict` under `#if defined(SWITCH_STM) && SCHEDULE_POLICY >= 4`.
- Modify: `tinySTM/include/switch_table.h`: declare it under the same guard.
- Create: `tinySTM/src/switch_policy.c` (added to the libstm sources): the decision logic of policies 4–6, compiled **inside libstm** so that it uses libstm's `coroutine_t` layout (author's decision after E2 §4(h)). Per-thread xorshift state and decision state live here too.
- Modify: `tinySTM/src/switcher.h`: inside `#if SCHEDULE_POLICY >= 4`, cases 4–6 are a single line, `return coroutine_policy_decide(ca, cur_decision);`. `switcher_init` gets the layout guard (below).
- Modify: `tinySTM/src/switch_table.c` / `tinySTM/include/switch_table.h`: `size_t coroutine_t_size(void)` (returns libstm's `sizeof(coroutine_t)`), under `SCHEDULE_POLICY >= 4`.
- Modify: `stamp-master/common/Makefile.stm`: add a commented line `# CFLAGS   += -DEPOCH_GC`. `simulate_switch_stm` turns it on only when the policy ID is ≥ 4, and both reset functions turn it off. Old policies 0–3 keep the published build exactly.
- Modify: `tinySTM/src/stm_internal.h`: wrap the `#ifdef SWITCH_STM` block in `int_stm_prepare` (the `restart:` loop and the pred-set clearing, around line 1288) in `#if SCHEDULE_POLICY < 4`.
- Modify: `simulation_function.py`: `SCHEDULE_POLICY_MAP` gains `'rndpc': 4, 'lafpc': 5, 'lafb': 6`, plus the log-name mapping.
- Modify: `simulation.py`: add `-switch_{rndpc,lafpc,lafb}` and their `_CI` / `_TP` / `_CI_TP` flags.
- Create: `tests/switcher/switcher_stubs.h` (also used by Task 8 M2), `tests/switcher/test_switcher_decide.c`, `tests/switcher/Makefile`.
- Create: `scripts/revision/check_old_policies_unchanged.sh`

**Interfaces:**
- Consumes: Task 2's `bypass` field, `switcher_note_decision`, and the `switch_dbg_*` counters.
- Produces:
  - `int stm_tx_predicted_conflict(struct stm_tx *tx);` Returns 1 iff some entry in `tx->pred_r_set` or `tx->pred_w_set` (first `nb_entries`) satisfies `LOCK_GET_WRITE(ATOMIC_LOAD(entry->lock))`. Returns 0 for `tx == NULL`.
  - `int coroutine_policy_decide(coroutine_array_t *ca, int cur);` in `switch_policy.c` for policies 4–6, following spec §5 exactly. Ties go to the lower index. Never return a coroutine with `co->is_end == 1` while a live one exists. `lafb` forces the coroutine with the largest `bypass` once any `bypass >= SWITCH_BYPASS_LIMIT`. It increments `switch_dbg_prechecks`, `switch_dbg_precheck_hits` and `switch_dbg_fallbacks` under `SWITCH_STM_DEBUG_STATS`.
  - Layout guard in `switcher_init` (`SCHEDULE_POLICY >= 4` only): if `sizeof(coroutine_t) != coroutine_t_size()`, print `SwitchSTM: coroutine_t layout mismatch (caller <a> bytes, libstm <b> bytes)` to stderr and `exit(1)`.
  - `switcher_stubs.h`: `coroutine_array_t *stub_make_array(int n)` (also sets the globals `cor_array` and `cur_cor`), `void stub_set(coroutine_array_t*, int i, int abort_count, int is_end, int conflict)`, and a stub `stm_tx_predicted_conflict` that reads the `conflict` flag stored per index. The test links `switch_policy.c` and the bypass bookkeeping from `switch_table.c` directly against the stubs (one layout, consistent by construction).
- Notes:
  - Task 2 moved the bypass bookkeeping into libstm (`coroutine_note_decision`, wrapped by `switcher_note_decision`). Read the Task 2 fix report for the exact names.
  - The preprocessing check must compile `stm.c` with `-DNDEBUG`, as libstm is built.

- [ ] **Step 1: Write failing C tests** in `test_switcher_decide.c`. The binary is compiled once per policy with `-DSCHEDULE_POLICY=<n> -DMAX_COR_PER_THREAD=<m>` (possible now that `param.h` uses `#ifndef`). It prints `ok`/`FAIL <name>` and exits non-zero on failure.
  - `lafpc_picks_min_nonconflicting`: aborts {3,1,2,0,5}, conflict {0,0,0,1,0} → 1.
  - `lafpc_all_conflict_falls_back_to_min`: conflict all 1, aborts {3,1,2,0,5} → 3; `switch_dbg_fallbacks` incremented.
  - `lafpc_skips_ended`: index 1 `is_end = 1`, aborts {3,0,2,4,5}, no conflicts → 2.
  - `rndpc_never_current_never_ended`: 10 000 calls with cur = 2, index 4 ended, no conflicts. Result ∉ {2, 4}, and each of {0, 1, 3} is chosen at least 2 000 times.
  - `rndpc_only_current_live`: all but cur ended → cur.
  - `rndpc_conflict_filter`: cur = 0, conflict {_,1,1,0,1} → always 3.
  - `lafb_bound`: `SWITCH_BYPASS_LIMIT = 4`, cmax = 5. Index 4 always conflicts and has the highest abort count. Simulate 100 decisions, calling `switcher_note_decision` after each to update `bypass`. Index 4 is chosen within every window of `K + cmax − 1 = 8` decisions.
  - `lafb_cmax1`: cmax = 1 → always 0.
- [ ] **Step 2: Run** `make -C tests/switcher check`. Expected: FAIL (cases missing).
- [ ] **Step 3: Implement** the policies, the conflict function, the `int_stm_prepare` guard and the script flags. Use xorshift32 with per-thread state seeded from `pthread_self()` and a counter.
- [ ] **Step 4: Run** `make -C tests/switcher check`. Expected: all `ok`.
- [ ] **Step 5: Write `check_old_policies_unchanged.sh`.**
  - It uses `git worktree add <scratchpad>/master-wt master`.
  - For policy ∈ {0,1,2,3} with Makefile flags = switch + CI and no new flags, it runs `gcc -E -P` on `stamp-master/lib/thread.c` and `tinySTM/src/stm.c`, using the include and define flags from both trees.
  - It diffs the outputs. PASS iff `thread.c` is identical and `stm.c` differs only in lines containing `CONFIG`.
  - It removes the worktree and exits non-zero on FAIL.
- [ ] **Step 6: Run it.** Expected: `PASS` for all four policies.
- [ ] **Step 7: Integration.** Build `-switch_lafpc_CI -swdbg`, `-switch_rndpc_CI -swdbg` and `-switch_lafb_CI -swdbg`; run intruder and yada at 32 threads.
  - No layout-mismatch exit.
  - Every `resumes[i] > 0`, and `unswitchable_excl == 0`.
  - A negative check: build `-switch_lafpc` with the STAMP `-DEPOCH_GC` line forced off. The run must exit with the layout-mismatch message.
  - `lafb`: `max_bypass <= 2*5 + 5 - 1 = 14`.
  - Every run completes, and its CONFIG line shows `POLICY` 4, 5 or 6.
- [ ] **Step 8: Reset the configs, then commit.** Message: `Add rndpc/lafpc/lafb policies with switcher-side conflict precheck`.

---

### Task 4: Per-transaction latency profile (E3)

**Files:**
- Create: `tinySTM/src/lat_hist.h`, `tinySTM/src/lat_hist.c` (no tinySTM dependencies; add to the library's source list in `tinySTM/Makefile`).
- Modify: `tinySTM/src/stm_internal.h`. Add fields to `struct stm_tx` under `STM_LATENCY_PROFILE`, and hooks in four places: `int_stm_start` at nesting 0; around both `aco_yield()` calls (the `restart:` loop and the rollback switch-yield at about line 1654); in `stm_rollback` (abort count); at successful commit next to `num_committed++` (about line 2192).
- Modify: `tinySTM/src/switch_table.{h,c}`: `__thread unsigned long switch_resume_seq;`
- Modify: `tinySTM/src/switcher.h`: `switch_resume_seq++` immediately before each `aco_resume`.
- Modify: `tinySTM/src/stm.c`: at thread exit merge the per-thread histograms into the globals; `atexit` prints the summary.
- Create: `tests/lat/test_lat_hist.c`, `tests/lat/Makefile`

**Interfaces:**
- Produces:
  - `typedef struct lat_hist lat_hist_t;` (log-linear: major bucket = floor(log2 v) for v ≥ 32, 32 sub-buckets; values < 32 exact)
  - `void lat_hist_add(lat_hist_t *h, uint64_t v);`
  - `void lat_hist_merge(lat_hist_t *dst, const lat_hist_t *src);`
  - `uint64_t lat_hist_quantile(const lat_hist_t *h, double q);` (returns the bucket's upper bound; `q = 1.0` returns the exact max)
  - `void lat_hist_print(FILE *f, const char *metric, const lat_hist_t *h);` Emits `LAT_SUMMARY metric=<m> n=<n> mean=<x> p50=<> p90=<> p99=<> p999=<> max=<>` and `LAT_HIST metric=<m> <bucket_idx>:<count>,...` (non-zero buckets only).
  - Metrics: `L` (ns), `W` (ns), `A` (count), `S` (count), as defined in spec §6 E3. W/S increase only when `switch_resume_seq - saved_seq > 1` at return from `aco_yield`.

- [ ] **Step 1: Write failing tests** in `test_lat_hist.c`:
  - `exact_small_values`: add 0..31 once each; `p50` ∈ {15, 16}; `max = 31`.
  - `relative_error_bound`: add 1e6 log-uniform values in [1e2, 1e9]. For q ∈ {0.5, 0.9, 0.99, 0.999}, |hist − exact| / exact ≤ 0.035 (exact from the sorted array).
  - `merge_equals_union`: two halves merged → identical quantiles to one histogram of everything.
  - `count_and_mean`: n and mean match the reference.
- [ ] **Step 2: Run** `make -C tests/lat check`. Expected: FAIL.
- [ ] **Step 3: Implement** `lat_hist` and the hooks.
- [ ] **Step 4: Run** `make -C tests/lat check`. Expected: all ok.
- [ ] **Step 5: Integration** (32 threads, intruder). Build `-suicide -latency` and `-switch_laf_CI -latency`.
  - `LAT_SUMMARY metric=L n=` equals `committed:` from `thread.c`'s output.
  - Suicide: `metric=W` and `metric=S` have `max=0`.
  - Switch: `metric=W n=` equals the L count, and the W max ≤ the L max.
- [ ] **Step 6: Reset the configs, then commit.** Message: `Add per-transaction latency profile (L/A/W/S histograms)`.

---

### Task 5: Throughput sampler (E4, SwitchSTM side)

**Files:**
- Create: `tinySTM/src/tput_sampler.h`, `tinySTM/src/tput_sampler.c`. Self-contained, using only pthread and libc, so Task 6 can copy them verbatim. Add them to the library sources.
- Modify: `tinySTM/src/stm_internal.h`: `tput_on_commit()` next to `num_committed++`; `tput_on_abort()` next to `num_aborted++` (about line 1634). Both under `STM_THROUGHPUT_SAMPLE`.
- Modify: `tinySTM/src/stm.c`: `tput_init()` in `stm_init`; `tput_finish(stdout)` in `stm_exit`.
- Create: `tests/tput/test_tput.c`, `tests/tput/Makefile`

**Interfaces:**
- Produces:
  - `void tput_init(void);` Reads env `STM_SAMPLE_US` (default 10000), allocates the slot array (1024 slots, 64-byte aligned) and starts the sampler thread.
  - `void tput_on_commit(void); void tput_on_abort(void);` Static inline in the header. On first use, lazily claim a per-OS-thread slot via `__thread` and an atomic index; then a plain increment of the thread's own slot.
  - `void tput_set_extra(int ncols, long (*fn)(int col));` Extra columns, appended in order; used by MCATS.
  - `void tput_finish(FILE *out);` Stops and joins the sampler, takes a final sample, prints `TS_BEGIN interval_us=<n>`, then one `TS <t_us> <commits> <aborts>[ <extra...>]` per sample (t from `tput_init`), then `TS_END`.

- [ ] **Step 1: Write failing tests** in `test_tput.c`:
  - `final_sample_exact`: 8 threads × 1 000 000 `tput_on_commit` + 1 234 `tput_on_abort`. The last TS line has commits = 8 000 000 and aborts = 9 872.
  - `monotone`: commits are non-decreasing across lines.
  - `interval_honored`: with `STM_SAMPLE_US=2000` and a 200 ms run, the line count is between 60 and 140.
  - `test_buffer_grows` (Review Focus 5): `STM_SAMPLE_US=100` for 3 s gives ≥ 20 000 lines and the final sample is still exact.
  - `extra_columns`: `tput_set_extra(2, fn)` → each TS line has 5 numeric fields.
- [ ] **Step 2: Run** `make -C tests/tput check`. Expected: FAIL.
- [ ] **Step 3: Implement.** The sample buffer starts at 4096 entries and doubles with `realloc`; only the sampler thread touches it.
- [ ] **Step 4: Run** `make -C tests/tput check`. Expected: all ok.
- [ ] **Step 5: Integration** (32 threads, intruder; `-suicide -tput` and `-switch_laf_CI -tput`): the last `TS` commits equal `committed:`. The sampler's CPU time (`/proc/<pid>/task/<tid>/stat` read at finish, or `getrusage(RUSAGE_THREAD)` inside the sampler and printed as `TS_CPU_US=`) is below 1% of wall time.
- [ ] **Step 6: Reset the configs, then commit.** Message: `Add throughput time-series sampler`.

---

### Task 6: MCATS sampler port and runner (E4/E7, MCATS side)

**Files (in `/home/sylab/PunchShadow/stmMCATS`, branch `revision/parco-experiments`):**
- Create: `tinySTM/src/tput_sampler.{h,c}` (verbatim copies from Task 5).
- Modify: `tinySTM/src/stm.c`. Init/finish hooks, a `tput_set_extra(2, …)` returning `max_allowed_running_transactions` and `mcats_tuning_cycles`, a `static volatile long mcats_tuning_cycles` incremented at the end of `stm_tune_scheduler`, and a line `CONFIG: MCATS=1 TS=<0|1> TX_PER_CYCLE=<n> INIT_ADMITTED=<n>` printed in `stm_init`.
- Modify: `tinySTM/src/stm_internal.h`: commit/abort hooks.
- Modify: `tinySTM/Makefile` (or `Makefile.common`, wherever MCATS keeps `DEFINES`): an `STM_THROUGHPUT_SAMPLE` `-D`/`-U` pair.

**Files (in SwitchSTM):**
- Create: `scripts/revision/mcats_run.py`

**Interfaces:**
- Produces: `mcats_run.py --threads "..." --bench "..." --runs N --tput --long --out DIR`.
  - Toggles the flag, then runs `compile.sh`.
  - Writes `mcats_conf.txt` (`TX_PER_CYCLE=1000 INITIAL_MAX_ADMITTED_TX=8`) into the run directory.
  - Runs the commands from `run_experiments.py`'s `BENCHMARKS` (standard inputs) or the long inputs from Task 9's registry, with `STM_STATS=1`.
  - Writes `<out>/mcats_<threads>.stm` (append) plus `meta.json` via `revlib.write_meta`.

- [ ] **Step 1: Branch.** Run `git -C /home/sylab/PunchShadow/stmMCATS checkout -b revision/parco-experiments`. Then confirm `git status` shows only the build artifacts from earlier (do not commit them).
- [ ] **Step 2: Port the code and add the hooks.** Then build with the flag on.
- [ ] **Step 3: Verify.** Run `mcats_run.py --threads "4 32" --bench "intruder genome" --runs 1 --tput`.
  - Last `TS` commits = the `Commits:` value MCATS prints.
  - The 4th column (`max_admitted`) starts at 8.
  - The 5th column (tuning cycles) is non-decreasing.
- [ ] **Step 4: Verify** that without `--tput` the output has no `TS` lines and the times are within run-to-run noise of the earlier smoke test (intruder 32 thr ≈ 7.5 s).
- [ ] **Step 5: Commit in both repos.** stmMCATS message: `Add throughput sampler with admission-limit trace`. SwitchSTM message: `Add MCATS runner for revision experiments`.

---

### Task 7: `txbench` STAMP microbenchmark (E6, M4 driver)

**Files:**
- Create: `stamp-master/txbench/txbench.c`, `stamp-master/txbench/Defines.common.mk` (pattern: `intruder/Defines.common.mk`; SRCS = `txbench.c $(LIB)/mt19937ar.c $(LIB)/random.c $(LIB)/thread.c`), `stamp-master/txbench/Makefile.stm` (copy of intruder's), `stamp-master/txbench/README`.
- Modify: `simulation_function.py`: append `"stamp-master/txbench"` to `directories`, and add `"txbench": "./txbench/txbench -r8 -w8 -s14 -z0 -T1000000 -t"` to `benchmark_map`.

**Interfaces:**
- Produces the CLI: `txbench -r R -w W -s log2S -z THETA_x100 -T TASKS [-F K] [-c CHAIN] [-u WORK_NS] [-e] -t THREADS`.
  - `-z 0` means uniform.
  - `-F K` aborts each task's transaction explicitly (`TM_RESTART()` / `stm_abort`) on its first K attempts. The attempt count is kept in a per-coroutine slot outside the transaction (an array indexed by `thread_getId()*MAX_COR + coroutine index`, or by thread id when not `SWITCH_STM`), reset when the task commits.
  - `-c CHAIN` runs CHAIN dependent transactions per task, each reading the value the previous one wrote.
  - `-u` gives non-transactional spin work per task; `-e` makes it exponential with mean `WORK_NS`.
- Output lines:
  - `Time = <seconds>`
  - `txbench verify: PASS` or `txbench verify: FAIL <reason>`
  - `access_hash=0x<16 hex>`: the hash over (task id, indices) of all generated accesses, computed in the main thread before the parallel region from the same task-seeded generator.
  - plus `thread.c`'s `committed:/aborted:` line.
- Verify conditions (spec §6 E6): the array sum is unchanged; the final task counter = T; the done bitmap (written transactionally in each task's transaction) is all ones; each bit was set exactly once (a transactional read-check-set increments a `dup` counter if a bit was already set; `dup == 0`).

- [ ] **Step 1: Write the failing check** `scripts/revision/check_txbench.sh`. It builds suicide and `switch_laf_CI` (via `simulation.py` config functions with `-benchmark txbench` and `-threads_list 1`, or `revlib`), then runs the cases below. Each must print `verify: PASS`, and `access_hash` must be identical across configurations for the same parameters.
  - `-r8 -w8 -s14 -z0 -T200000` at 1, 4 and 32 threads;
  - `-z120 -s10`;
  - `-F3 -T10000` at 1 thread: `aborted:` = 30000;
  - `-c4`;
  - tiny task count (Review Focus 4): `-T10` at 32 threads.
- [ ] **Step 2: Run it.** Expected: FAIL (no binary).
- [ ] **Step 3: Implement** `txbench.c`. Zipf: precompute the CDF over S slots for θ = THETA/100 and sample by binary search with a task-seeded xorshift64 (seed = task id × golden-ratio constant). Write and read pairs are distinct indices.
- [ ] **Step 4: Run** `check_txbench.sh`. Expected: all PASS.
- [ ] **Step 5: Reset the configs, then commit.** Message: `Add txbench microbenchmark with verification`.

---

### Task 8: Overhead microbenchmarks M1–M3, M5 (E5)

**Files:**
- Create: `microbench/Makefile`, `microbench/mb_common.h` (pin to CPU, `rdtscp`, TSC frequency calibrated against `CLOCK_MONOTONIC` over 200 ms, 30 repetitions, median/IQR, CSV emit), `microbench/m1_switch.c`, `microbench/m2_decide.c` (uses `tests/switcher/switcher_stubs.h`; compiled once per policy 0–6), `microbench/m3_check.c`, `microbench/m5_memory.c`, `microbench/run_all.sh`, `microbench/README.md`.

**Interfaces:**
- Produces CSV on stdout: `MB,<bench>,<variant>,<param>,<median_ns>,<iqr_ns>,<median_cycles>`.
  - `bench` ∈ {`m1`, `m2`, `m3`, `m5`}.
  - m1 variants: `call`, `cas`, `aco_private_stack` (param = cmax 1|2|5|9|16), `aco_private_stack_depth` (param = 0|4096|65536), `aco_shared_stack_depth` (same params), `sched_yield`, `condvar_pingpong`, `signal_self`.
  - m2 variants: `policy<n>_hit<0|50|100>`, param = cmax.
  - m3 variants: `check_hot`, `check_cold`, `copy_hot`, `copy_cold`, param = N.
  - m5 variants: `rss_kb`, `vsz_kb` per `threads<t>`, param = cmax; in KB, in the ns column, documented in the README.
- `run_all.sh [--cpu N]` pins to the given CPU (default: the first P-core from `lscpu -e`, i.e. the max-MHz group) and writes `results/revision/E5/<host>/mb.csv` plus `meta.json`.
- `m3_check.c` replicates the loops at `stm_internal.h` about lines 1288–1316 (check) and 1410–1440 (copy), with a comment citing those lines. Lock words are `stm_word_t` entries in an 8 MB array; cold mode uses random indices and flushes with a 64 MB sweep between repetitions.

- [ ] **Step 1: Write the failing check** `make -C microbench check`. It runs each binary in quick mode (`MB_QUICK=1`: 5 repetitions) and asserts:
  - m1 median ordering: `call` < `cas` < `aco_private_stack(cmax=1)` < `condvar_pingpong`, and `aco_private_stack` < `signal_self`;
  - `aco_private_stack_depth` (65536) / (0) < 1.5 (no copying with private stacks), while `aco_shared_stack_depth` 65536 / 0 > 2;
  - m3 `check_hot` (4096) / (64) ∈ [20, 200];
  - m5 `vsz_kb` grows by ≥ 2048 KB per extra coroutine per thread.

  The assertions live in `microbench/check.py`, reading the CSV.
- [ ] **Step 2: Run** `make -C microbench check`. Expected: FAIL.
- [ ] **Step 3: Implement** the benchmarks.
- [ ] **Step 4: Run** `make -C microbench check`. Expected: PASS. Then run `microbench/run_all.sh` in full mode. Expected: every row's IQR < 10% of its median (spec §8.9). Rows over that are re-run once, then reported.
- [ ] **Step 5: Commit.** Message: `Add switching-overhead microbenchmarks M1-M3, M5`.

---

### Task 9: Experiment registry, runner and EPYC script

**Files:**
- Create: `scripts/revision/experiments.py`: the registry.
- Create: `scripts/revision/rev_run.py`: CLI.
- Create: `scripts/revision/run_epyc.sh`
- Create: `tests/revision/test_runner.py`

**Interfaces:**
- Consumes: Task 1 (`set_max_cor`, `apply_extra_defines`, `simulate_*` `extra_defines`, `revlib.write_meta`); Task 6 `mcats_run.py`; Task 7 `txbench`; Task 8 `run_all.sh`.
- Produces:
  - `experiments.py`:
    - `@dataclass Run(label: str, policy: str|None, ci: bool, cmax: int, extra: list[str], bench: str, cmd: str, threads: int)`
    - `def build(exp: str, profile: str) -> list[Run]` for exp ∈ {`E1`,`E2`,`E3`,`E4`,`E5`,`E6abl`,`E6m4`,`E6m6`,`E7`,`E8`}, profile ∈ {`local`,`epyc`}
    - **E8 (main-table rerun, author's decision after E2):** the 10 STAMP benchmarks × {`suicide`, `polka`, `shrink`, `ats`, `NEW_DEFAULT`}, at 128 threads (epyc) or 32 (local), `cmax = 5`.
      - `NEW_DEFAULT: str = 'switch_lafpc_CI'` is a module constant, overridable with `rev_run.py --default-policy <label>`.
      - Task 11 sets it from local E1 data.
    - `RUNS = {'E8': 20, 'E1': 20, 'E2': 5, 'E3': 5, 'E4': 5, 'E6abl': 20, 'E6m4': 5, 'E6m6': 5, 'E7': 20}` for epyc; local uses 3 throughout
    - `LONG_INPUTS` is imported from `scripts/revision/inputs.py` (created in Task 6)
    - configurations and benchmarks exactly as in spec §6 per experiment
    - `LONG_INPUTS: dict[str, str]` for intruder/vacation_high/genome; values initially `-n2097152` / `-t33554432` / `-n134217728`, tuned so that suicide ≥ 60 s at 128 threads (on EPYC; locally just check they run)
  - `rev_run.py <exp> --profile local|epyc [--runs N] [--resume] [--dry-run]`:
    - groups runs by build configuration (one rebuild per configuration);
    - writes logs to `results/revision/<exp>/<host>/<label>_<threads>.stm` and `meta.json`;
    - after each run, checks the CONFIG line against `expected_config` and aborts the phase on a mismatch;
    - refuses to start if `tinySTM/src`, `tinySTM/include` (except `param.h`) or `stamp-master/lib` have uncommitted changes, and lists them;
    - `--resume` counts complete runs per (label, bench, threads) and runs only the shortfall.
  - `def count_complete_runs(log_text: str, bench_cmd: str) -> int`: an `Executing:` block counts only if it contains `Time =` (or `Elapsed time:` for MCATS) and, for txbench, `verify: PASS`.
  - `run_epyc.sh [--dry-run] [--resume] [--only E3,E4]`:
    - runs phases E8, E1, E7, E3, E4, E2, E5, E6abl, E6m4, E6m6 in that order, so the main table finishes first;
    - timestamps each phase;
    - prints an estimate before starting: per-phase sum over runs of the median local time for that (config, bench), × 1.0 for the same thread count, plus 60 s per rebuild. Local times are read from `results/revision/*/<local-host>/`; with no local data it prints `unknown`.

- [ ] **Step 1: Write failing tests** in `test_runner.py`:
  - `test_registry_counts`: `len(build('E1','epyc'))` = 14 configurations × 10 benchmarks; every run has `threads == 128` (epyc) / `32` (local).
  - `test_e1_labels`: the label set equals {`switch_<p>`, `switch_<p>_CI` for p in rnd, seq, laf, maf, rndpc, lafpc, lafb}.
  - `test_e6abl_cmax`: E6abl contains suicide, a cmax=1 `laf_CI` run, and cmax=5 `laf_CI` and `lafpc_CI` runs.
  - `test_e8_main_table`: E8 has 5 labels × 10 benchmarks, and its switch label equals `NEW_DEFAULT`. `--default-policy switch_lafb_CI` changes it.
  - `test_resume_counts_only_complete_runs` (Review Focus 2/3): a log with 3 `Executing:` blocks, one lacking `Time =`, counts 2.
  - `test_dry_run_lists_commands`: `rev_run.py E1 --profile epyc --dry-run` exits 0, prints 140 command lines plus a configuration summary, and touches no files (check mtimes of the three config files).
- [ ] **Step 2: Run** `python3 -m unittest tests.revision.test_runner -v`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the tests** (PASS). Then run `scripts/revision/run_epyc.sh --dry-run`. Expected: all phases are listed, and the estimate prints (`unknown` is acceptable before Task 11).
- [ ] **Step 5: Commit.** Message: `Add revision experiment registry, runner and EPYC script`.

---

### Task 10: Parsers, consistency checks and plots

**Files:**
- Create: `tables/parse_revision.py`, `plot/plot_revision.py`
- Create: `tests/revision/test_parse_revision.py`, `tests/revision/fixtures/` (small hand-written logs)

**Interfaces:**
- Consumes: the record formats from Tasks 1–8.
- Produces:
  - `parse_revision.py <results_dir> --exp <E> --out <csv_dir>`, writing:
    - `runs.csv` (exp, host, label, bench, threads, run_idx, time_s, committed, aborted, ok, fail_reason);
    - `lat.csv` (… metric, n, mean, p50, p90, p99, p999, max), plus `lat_hist.csv`;
    - `ts.csv` (… t_us, commits, aborts, extra1, extra2);
    - `swdbg.csv`;
    - `mb.csv` passthrough;
    - `checks.csv` (check, subject, PASS/FAIL, detail).
  - Checks implemented (spec §8):
    - CONFIG vs label;
    - genome prints `Sequence matches gene: yes`, else `fail_reason='genome_mismatch'`;
    - LAT n = committed;
    - non-switch W = S = 0;
    - TS last = committed;
    - txbench PASS;
    - M4 consistency. Per-abort Δ = (switch − suicide time) / aborts, from `E6m4` at each R+W, compared with m1(`aco_private_stack`, cmax=5) × 2 + m2(policy 2 or 5, cmax=5) + m3(`check_cold` + `copy_cold`, N=R+W). Within ±25% → PASS.
  - Steady-state metrics per run: the active span is the first to last TS where commits increase; report `tput_mid50` and `tput_last50` in commits/s. For MCATS, `calib_end_s` is the first time after which `max_admitted` stays within ±1 for 10 consecutive tuning cycles, else `NaN`.
  - `plot_revision.py <csv_dir> --fig <name>` writes PNG and PDF for each name in {`e8_main_table`, `e1_policies`, `e3_cdf`, `e3_table`, `e4_timeseries`, `e5_switch_costs`, `e6_heatmap`, `e6_ablation`, `e7_mcats`}. `e8_main_table` is a CSV and LaTeX table in the layout of the paper's Table 2: mean time per benchmark × configuration, speedup of `NEW_DEFAULT` over each baseline, geomean, and failed-run counts. Use a colourblind-safe palette and the same label names as the paper (e.g. `switch_laf`).

- [ ] **Step 1: Write failing tests**, using the fixtures:
  - `test_failed_run_detected` (Review Focus 2): a block with no `Time =` → `ok=False`, `fail_reason='no_time'`; a timeout block → `fail_reason='timeout'`.
  - `test_config_mismatch_flagged`: label `switch_lafpc_CI` with `POLICY=2` → a checks.csv FAIL row.
  - `test_lat_n_equals_committed`: PASS for the matching fixture, FAIL when off by one.
  - `test_ts_last_equals_committed`
  - `test_steady_state_windows`: a synthetic TS with a ramp (0→1000 commits/s over the first 25%, then flat 1000/s) gives `tput_mid50` = 1000 ± 1%.
  - `test_calib_end`: a synthetic `max_admitted` sequence 8, 9, 10, 11, then 11/12 alternating × 12 → `calib_end` at the first 11.
  - `test_m4_consistency`: synthetic numbers inside and outside ±25% → PASS and FAIL.
- [ ] **Step 2: Run** `python3 -m unittest tests.revision.test_parse_revision -v`. Expected: FAIL.
- [ ] **Step 3: Implement** the parser, then the plots.
- [ ] **Step 4: Run the tests.** Expected: PASS. Then run `plot_revision.py` on the fixture CSVs for every figure name: it exits 0 and creates the files.
- [ ] **Step 5: Commit.** Message: `Add revision log parser, consistency checks and plots`.

---

### Task 11: Local validation (spec §8) and EPYC handoff

**Files:**
- Create: `scripts/revision/validate_local.sh`
- Create: `docs/revision/2026-12-local-validation.md` (the report)
- Create: `docs/revision/EPYC-RUNBOOK.md`

**Interfaces:**
- Consumes everything above.

- [ ] **Step 1: Write `validate_local.sh`.** It runs, in order:
  - the unit tests (`python3 -m unittest discover tests/revision`, `make -C tests/switcher check`, `make -C tests/lat check`, `make -C tests/tput check`, `make -C microbench check`);
  - `check_old_policies_unchanged.sh`;
  - `check_txbench.sh`;
  - `rev_run.py <E> --profile local` for E1, E2, E3, E4, E6abl, E6m4, E6m6 (E6m6 reduced: R+W ∈ {2, 32, 512}, θ ∈ {0, 1.2});
  - `mcats_run.py --threads "1 2 4 8 16 32" --tput` (standard inputs) and `--long` at 32;
  - `microbench/run_all.sh`;
  - `parse_revision.py` on every experiment.

  It ends by printing every `checks.csv` row plus the §8 summary. It exits non-zero if any check FAILs.
- [ ] **Step 1b: Choose `NEW_DEFAULT`.**
  - From local E1, take whichever of `switch_lafpc_CI` and `switch_lafb_CI` has the lower geomean execution time over the 10 benchmarks.
  - A run that fails (crash or timeout) counts against its policy and is reported.
  - Set `experiments.NEW_DEFAULT`, record the numbers and the choice in the validation report, and run local E8 with it.
- [ ] **Step 2: Perturbation check (spec §8.7).** Compare E1-style suicide and `laf_CI` runs (10 benchmarks, 3 runs) with and without `-latency`, and with and without `-tput`. Expected: |geomean ratio − 1| ≤ 0.03 for each. If not, profile the hooks and fix them before continuing (e.g. replace `clock_gettime` with `rdtscp` in the latency hooks).
- [ ] **Step 3: Run** `validate_local.sh`. Expected: exit 0. Investigate every FAIL with superpowers:systematic-debugging; do not loosen a check to make it pass.
- [ ] **Step 4: Write `docs/revision/2026-12-local-validation.md`.** For each §8 item: PASS/FAIL, with numbers. Plus first-look findings that will matter for the paper:
  - E1 old vs new policies;
  - E3 W tails;
  - E4 MCATS calibration end at 32 threads;
  - E6 ablation split;
  - E5 coroutine vs kernel switch.

  Label all of it as local 32-thread data.
- [ ] **Step 5: Write `docs/revision/EPYC-RUNBOOK.md`.** It covers:
  - clone/checkout commands for both repos (`--recurse-submodules`);
  - the gcc version note (paper: gcc-12);
  - `pip install psutil matplotlib pandas`;
  - `run_epyc.sh --dry-run`, then `nohup run_epyc.sh > epyc.log 2>&1 &`, then `--resume` after an interruption;
  - the estimated wall time from the dry run;
  - how to copy `results/revision/` back;
  - the parse/plot commands.
- [ ] **Step 6: Run** `run_epyc.sh --dry-run` locally. Expected: an estimate is shown (not `unknown`).
- [ ] **Step 7: Commit.** Message: `Add local validation script, report and EPYC runbook`.

---

### Task 12: yada crash root cause (runs after Task 2, before Task 3)

Added after E2. Under `laf`, yada intermittently fails with `mesh.c:229: TMmesh_insert: Assertion 'sharerPtr' failed`. It happens in 1 of 3 runs even without the debug flag, and in 0 of 12 maf/rnd runs (see `docs/revision/2026-12-e2-defect-verification.md` §4). The author wants the root cause found before any EPYC run.

**Files:**
- Create: `docs/revision/2026-12-yada-crash.md` (the report)
- Create: `scripts/revision/repro_yada.sh`
- Modify: only what the root cause requires (see Step 5).

**Interfaces:**
- Consumes: Task 1 config plumbing (`-cmax`, `-swdbg`); Task 2 counters; the E2 report.
- Produces: `repro_yada.sh <label> <runs> [threads=32]`. It builds the label through `simulation.py`'s functions, runs yada (`benchmark_map['yada']`) `<runs>` times with `ulimit -c unlimited`, and prints `crashes=<k>/<runs>`. It keeps the core files and the stdout of the crashing runs under `results/revision/yada_crash/<host>/`.

- [ ] **Step 1: Measure the baseline crash rate.** Run `repro_yada.sh` with 20 runs each, at 32 threads, for:
  - `switch_laf`
  - `switch_laf_CI`
  - `switch_rnd`
  - `switch_maf`
  - `suicide`
  - `switch_laf` built with the STAMP `-DEPOCH_GC` (layout-consistent build B)

  Record a table. If fewer than 2 laf crashes appear in 20 runs, raise the runs to 60 before drawing conclusions.
- [ ] **Step 2: Backtraces.** Run `gdb -batch -ex bt -ex "info threads"` on at least 3 cores (build with `-g` added to the STAMP and libstm `CFLAGS` for the debug builds only; do not commit that).
- [ ] **Step 3: Hypotheses.** Follow superpowers:systematic-debugging; each hypothesis is ruled in or out by a specific experiment, recorded in the report. The candidates, in the order to try:
  - (a) Per-thread state that is not coroutine-safe and is shared by the coroutines of one thread. Check the STAMP allocators and memory pools indexed by `thread_getId()`, yada's region, heap and work-queue objects, and `random` state. Interleaving at a yield inside `stm_rollback` would corrupt them.
  - (b) The shared `static decision` race (§4(f)).
  - (c) The layout mismatch (§4(h)). Build B is the control.
  - (d) Epoch-GC reclamation with parked coroutines, each holding its own GC slot (`cur_cor->gc`).
  - (e) A latent STM opacity issue exposed by long-parked coroutines.
- [ ] **Step 4: Confirm the root cause** with a minimal change that drops the crash rate to 0 in 60 runs, against the Step 1 rate.
- [ ] **Step 5: Decide whether to fix.**
  - If the fix touches only new code, the harness, or STAMP application code, and leaves the preprocessed policy 0–3 switcher and libstm untouched, commit it, with the 60-run evidence in the report.
  - If it changes libstm or the preprocessed policy 0–3 path, **do not commit the fix**. Put the patch in the report as a proposal and report DONE_WITH_CONCERNS; the controller decides.
- [ ] **Step 6: Write the report** `docs/revision/2026-12-yada-crash.md`:
  - the crash-rate table;
  - the backtraces (trimmed);
  - each hypothesis with its experiment and verdict;
  - the root cause;
  - the fix or proposed patch;
  - what it implies for the published yada numbers, which were means over surviving runs if crashes were silently dropped by `tables/generate_csv.py` (check how it treats a missing time).
- [ ] **Step 7: Restore the config files, then commit.** Message: `Investigate yada crash under laf` (plus `and fix ...` if Step 5 allowed a fix).

### Task 13: Config-toggle hygiene, PSCR wiring, MCATS yada fix (runs after Task 9, before Task 10)

Added after Task 9 (controller rulings R16, R19, R20). The run scripts have three defects that already exist on `master`. All three come from loose literal `.replace` toggles in `simulation_function.py`, which accumulate `# # ` prefixes:
- (1) Every `_TP` switch config fails to link. `tinySTM/Makefile` holds `# # DEFINES += -DSWITCH_STM_TIME_PROFILE`, which the `^\s*#?\s*DEFINES` regex cannot match, so libstm builds without TIME_PROFILE and STAMP builds with it.
- (2) `simulation.py -suicide -polka` builds polka without `CM_MODULAR`. After suicide the line reads `# # DEFINES += -DCM=CM_MODULAR`, and polka's replace strips only one `# `. The binary then prints `CM=SUICIDE POLKA=1` and `WARNING! CAN'T SET CM POLICY TO DECIDED`.
- (3) `SWITCH_STM_METRIC_PROFILE` (the PSCR counters, spec §6 E1) has no lines in either Makefile, so `-profile` silently does nothing. The source already supports it.

Two further gaps: stmMCATS's yada lacks the Task 12 boundary fix (R13), and `check_old_policies_unchanged.sh` can PASS vacuously (a Task 3 review finding).

**Files:**
- Modify: `simulation_function.py`. Every toggle of a `DEFINES`/`CFLAGS` line becomes a line-anchored regex that tolerates any number of leading `#` prefixes. Use or extend Task 1's `_toggle_define` / `_toggle_stamp_flag` (pattern `^[ \t]*(#[ \t]*)*<directive>[ \t]*\+=[ \t]*-D<FLAG>...$`, which never spans newlines). This covers the CM lines, `SWITCH_STM`, `CONTENTION_INTENSITY`, `CM_POLKA`, `SHRINK_ENABLE`, `ATS_ENABLE`, `SWITCH_STM_TIME_PROFILE`, `SWITCH_STM_METRIC_PROFILE` and `DESIGN`, in both reset functions and every `simulate_*`. Behaviour must not change for a correct starting state.
- Modify: `tinySTM/Makefile` (structural edits only): normalise every `# # ` line to a single `# `; add `# DEFINES += -DSWITCH_STM_METRIC_PROFILE` / `DEFINES += -USWITCH_STM_METRIC_PROFILE` beside the TIME_PROFILE pair.
- Modify: `stamp-master/common/Makefile.stm` (structural): add `# CFLAGS	 += -DSWITCH_STM_METRIC_PROFILE`, written like the existing TIME_PROFILE line (with a tab), and normalise any `# # ` lines.
- Modify: `scripts/revision/experiments.py` / `rev_run.py`: E1 builds with `SWITCH_STM_METRIC_PROFILE` on for all 14 configurations (R20), and `expected_config` / `CONFIG:` carry it. If `stm_print_config` lacks a field for it, add `MP=<0|1>` to `stm_config.c`. That file is a separate TU, so §8.2 is unaffected.
- Modify: `scripts/revision/check_old_policies_unchanged.sh`: fail (exit 2) unless the derived STAMP and libstm flags both contain `-DSWITCH_STM` and `-DCONTENTION_INTENSITY`, and fail if any preprocessed output is empty.
- Modify (stmMCATS, branch `revision/parco-experiments`): `stamp/yada/region.c`. Apply the boundary fix from SwitchSTM commit 7ab5fa0 (`git -C <SwitchSTM> show 7ab5fa0 -- stamp-master/yada/region.c`). The pre-fix files are identical, so it applies cleanly. Keep `-DYADA_NO_BOUNDARY_FIX`.
- Test: `tests/revision/test_toggles.py` (or extend `test_config.py`).

**Interfaces:**
- Consumes: Task 1 toggles; Task 9 `experiments.build`, `expected_config`; Task 12 region.c fix.
- Produces: unchanged function signatures. `CONFIG:` may gain `MP=`. The E1 Runs carry the metric flag.

- [ ] **Step 1: Write failing tests**, on temp copies of the committed Makefiles:
  - `test_polka_after_suicide`: sequence HEAD → suicide config → reset → polka config. `tinySTM/Makefile` has exactly one uncommented `DEFINES += -DCM=CM_MODULAR` and no uncommented `-DCM=CM_SUICIDE`.
  - `test_tp_after_any`: for each of suicide, polka, `switch_laf_CI` followed by `switch_rnd_CI_TP`, both trees have `SWITCH_STM_TIME_PROFILE` on (tinySTM `-D` uncommented and `-U` commented; Makefile.stm CFLAGS uncommented).
  - `test_metric_profile_toggle`: `-profile` turns `SWITCH_STM_METRIC_PROFILE` on in both trees; reset turns it off.
  - `test_no_double_hash`: after 20 random config sequences, no line in either Makefile starts with `# # `, and the set of non-toggle lines is unchanged.
- [ ] **Step 2: Run** `python3 -m unittest discover tests/revision`. Expected: the new tests FAIL.
- [ ] **Step 3: Implement** (a) the toggles, (b) the Makefile lines, (c) E1 PSCR wiring, and (d) the check-script assertions.
- [ ] **Step 4: Verify.**
  - All unit tests pass.
  - `check_old_policies_unchanged.sh` prints PASS for policies 0–3.
  - A real build of `-suicide` then `-polka` (txbench at 1 thread) prints `CM=MODULAR`, with no warning.
  - A real build of `-switch_rnd_CI_TP` links and its run prints the time-profile breakdown.
  - A real build of `switch_laf_CI` with the metric profile prints the PSCR counters, and `tables/parse_profile.py` (or the Task 10 parser) can read them.
  - `rev_run.py E1 --profile local --dry-run` shows the metric flag.
- [ ] **Step 5: MCATS yada.** Apply the fix in stmMCATS, build MCATS, and run yada 10 times at 32 threads. Expected: 0 crashes, with the output check passing. Commit in stmMCATS: `Port yada boundary-segment fix from SwitchSTM`.
- [ ] **Step 6: Restore the config files and commit** in SwitchSTM: `Fix config toggles accumulating comment prefixes; add PSCR flag`.
