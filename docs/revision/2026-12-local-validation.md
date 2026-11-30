# Local validation of the PARCO revision experiments (spec §8)

Date: 2026-11-30. Host: Skysail, Intel i9-14900 (8 P-cores and 16 E-cores, 32 hardware threads),
gcc 11.4.0 (the paper used gcc-12), Linux 6.8.0-136. Branch `revision/parco-experiments`.

**All numbers in this report are local 32-thread data** (1 thread, pinned, for E5/E6m4). They
validate the instrumentation and the scripts. They are not the paper's numbers, which come from
the EPYC runs (`docs/revision/EPYC-RUNBOOK.md`).

Raw data is under `results/revision/<E>/Skysail/` and is not in git. The parsed CSVs are in
`results/revision/_validate/Skysail/csv/`, and the per-step logs in
`results/revision/_validate/Skysail/logs/`.

## Summary (spec §8)

Final pass: `scripts/revision/validate_local.sh --resume --resume-across-commits` (with
`REV_PIN_CPU=12 REV_PIN_CPU2=14`). **§8: 9 of 11 items PASS, 2 FAIL after investigation**, plus
the prerequisite unit tests PASS. Across all experiments, checks.csv has 2 201 PASS rows and 4
FAIL rows, the 4 M4 points. The script exits 1, as it must while a check FAILs (rulings 11 and
R27).

| § | item | verdict | numbers |
|---|---|---|---|
| prereq | unit tests | PASS | 147 Python tests; tests/switcher, tests/lat, tests/tput, `make -C microbench check`. The first final pass caught one test that inherited `REV_PIN_CPU` from the environment; it was fixed and rerun |
| 8.1 | builds, CONFIG = label | **PASS** | 1 113 check rows; 0 CONFIG mismatches; 0 STAMP-flag mismatches; provenance of 10 experiments |
| 8.2 | old policies unchanged | **PASS** | preprocessed `thread.c` identical, `stm.c` differs only in the 2 CONFIG lines, policies 0–3 |
| 8.3 | STAMP correctness | **PASS** (after `--resume`) | 574 rows; genome `matches: yes` in every run; failed runs recorded: polka intruder 1/4 (TinySTM CM_MODULAR, investigated), MCATS bayes t4 1/4, bayes t8 2/5, genome_long 1/4 (R24) |
| 8.4 | new policies resume all; lafb bound | **PASS** | 10 rows; lafb max_bypass 10 ≤ 14 |
| 8.5 | E3 L/W/S | **PASS** | 170 rows (n = commits, W = S = 0 without switching, W ≤ L) |
| 8.6 | E4 sampler | **PASS** | 72 rows (last sample = commits; sampler CPU < 1%) |
| 8.7 | perturbation ≤ 3% | **FAIL** | 3 runs (spec protocol): 2 of 4 gated PASS (suicide + LAT 0.9495, laf_CI + TS 1.0374 FAIL); 10 runs: 3 of 4 PASS; suicide + LAT −4.1% from bayes noise (−0.25% without bayes); hooks profiled: LAT 26–30 ns/commit, TS about 0; no hook changed |
| 8.8 | txbench | **PASS** | 129 rows; `check_txbench.sh` PASS |
| 8.9 | E5: M1 IQR; M4 ±25% | **FAIL** (M1 PASS, M4 6/10 PASS) | M1 IQR ≤ 2.1%; M4 FAILs: laf_CI R+W=128 (+34%), lafpc_CI R+W=32/128/512 (+149/+319/+56%). lafpc's gaps match a measured extra cost of resuming a different coroutine (+14…+517 ns per abort; mechanism inferred, probably a cache refill, with no hardware counters). laf's R+W=128 gap is only partly accounted for (≈14–29 of 50–57 ns). Not modelled (R27) |
| 8.10 | MCATS with/without sampler | **PASS** | 137 rows; `mcats_nots` PASS |
| 8.11 | `run_epyc.sh --dry-run` | **PASS** | all 10 phases' command lists; estimate ≥ 12.8 h (about 13–14 h) |

## What was run

All runs used the local profile: 32 threads, 3 runs, 600 s timeout. E5/E6m4 ran pinned to
CPU 12 (see "Measurement conditions"). Wall times are per phase.

| step | what | executions | failed | wall |
|---|---|---|---|---|
| tests | `python3 -m unittest discover tests/revision`, `make -C tests/{switcher,lat,tput} check`, `make -C microbench check` | – | 0 | 33 s |
| oldpol | `check_old_policies_unchanged.sh` | – | – | 1 s |
| txbench | `check_txbench.sh` (modes × suicide/laf_CI × 1/4/32 threads) | – | 0 | 13 s |
| pert | `perturbation.py` (§8.7): 3 runs, extended to 10 | 700 | 0 | 50 min |
| E1 | 7 policies × {·, _CI} × 10 benchmarks, PSCR build | 420 | 0 | 29 min |
| E2 | SWDBG: 6 policies × 4 benchmarks + laf × {genome, ssca2} | 78 | 0 | 6 min |
| E3 | LAT: 7 configurations × 10 benchmarks | 210 | 0 | 15 min |
| E4 | TS: 7 configurations (MCATS included) × 5 benchmarks | 105 | 0 | 8 min |
| E5 | `microbench/run_all.sh` (30 repetitions per point) | 1 | 0 | 1 min |
| E6abl | suicide, laf_CI cmax 1/5, lafpc_CI × 10 benchmarks | 120 | 0 | 9 min |
| E6m4 | txbench `-F3`, 1 thread, pinned: 3 labels × 5 R+W | 45 | 0 | 1 min |
| E6m6 | reduced sweep: 5 configurations × R+W {2,32,512} × S {2^10,2^14,2^20} × θ {0,1.2} | 270 | 0 | 13 min |
| E7 | MCATS × 10 benchmarks × {1,2,4,8,16,32} threads + {MCATS, suicide, laf_CI} × 3 long inputs, TS | 207 (+4 in the resume passes) | 4 (MCATS: bayes ×3, genome_long ×1) | 57 min (+11 min of resume) |
| E8 | {suicide, polka, shrink, ats, switch_lafpc_CI} × 10 benchmarks, uninstrumented | 150 | 1 (polka intruder) | 11 min |
| mcats_nots | MCATS without the sampler, 32 threads, intruder + genome | 2 | 0 | 19 s |
| dryrun | `run_epyc.sh --dry-run` | – | – | 1 s |

Investigation runs, outside `validate_local.sh`:

- M4: `m4_probe.py` on CPU 8 (250 runs, 4 min), its hook variant (140 runs, 3 min), its SWDBG
  variant (4 runs), the trace build (75 runs, 3 min) and the clean rerun on CPU 12 (250 runs,
  4 min);
- the SMT test (9 runs);
- the contended first E5/E6m4 on CPU 8 (kept in `_pre_t11/contended_cpu8`);
- polka: `rev_run.py E8 --bench intruder --runs 10` (50 runs, 6 min) and the CM_MODULAR policy
  diagnostic (75 runs, 10 min).

Commits:

- 2507637: m3 N ∈ {1, 4, 16}.
- d2fc45e: perturbation, M4 probe, §8 summary and NEW_DEFAULT helper.
- 4078607: `REV_PIN_CPU` override.
- 774e928: NEW_DEFAULT record and the M4 spread note.
- 1293248: the MCATS build-dir fix.
- The commit that adds this report, `validate_local.sh` and the runbook ("Add local validation
  script, report and EPYC runbook").

The commits made mid-campaign mean the final pass needs `--resume-across-commits`, which is
expected.

## Measurement conditions on this machine

- **The machine is shared.** Another user's process (`python`, PID 4073264, running for 31 h
  when this task started) used 100% of one CPU for the whole session. For the 32-thread phases,
  that means 33 runnable threads on 32 hardware threads, which adds noise. For the pinned
  1-thread measurements (E5, E6m4), the kernel's turbo-core preference kept that process on the
  5.8 GHz cores 4–5 (CPUs 8–11). That is where `cpusel.py` pins (CPU 8). When the process sat on
  CPU 9, CPU 8's SMT sibling, a pinned run slowed down by 1.55×, as measured directly (§8.9). So
  the final E5 and E6m4 ran on **CPU 12** (partner CPU 14), through the new `REV_PIN_CPU=12
  REV_PIN_CPU2=14` override, and the foreign process never left CPUs 8–11 during those runs. The
  first, contended E5/E6m4 (CPU 8, 19:22) is kept in `results/revision/_pre_t11/contended_cpu8/`.
- **bayes is nondeterministic.** Its run time varies by more than 2× between runs of the same
  binary, so any geomean over the 10 benchmarks at 3 runs carries about ±4% of bayes noise. This
  matters for §8.7 and for the NEW_DEFAULT choice. kmeans_low and kmeans_high also vary by 20–60%.

## NEW_DEFAULT (Step 1b)

Rule: of `switch_lafpc_CI` and `switch_lafb_CI`, the one with the lower geomean, over the 10
STAMP benchmarks, of the median execution time in the local E1. A failed run counts as 600 s.
The script is `scripts/revision/choose_default.py results/revision/_validate/Skysail/csv/runs.csv`.

| label | geomean (s) | without bayes | failed runs | per benchmark (median, s) |
|---|---|---|---|---|
| **switch_lafpc_CI** | **1.2958** | 1.3988 | 0 / 30 | yada 0.760, intruder 4.042, kmeans_low 1.471, kmeans_high 0.758, bayes 0.651, vacation_low 1.028, vacation_high 1.444, genome 0.369, labyrinth 2.434, ssca2 4.492 |
| switch_lafb_CI | 1.4052 | 1.4226 | 0 / 30 | yada 0.745, intruder 4.026, kmeans_low 1.609, kmeans_high 0.833, bayes 1.258, vacation_low 1.008, vacation_high 1.448, genome 0.378, labyrinth 2.396, ssca2 4.491 |

**NEW_DEFAULT = `switch_lafpc_CI`.** lafb_CI is 1.085× slower, or 1.017× without bayes. The
direction is the same without bayes, but the margin is within this machine's noise. It was
already the registry's value; commit 774e928 records the numbers behind it. Local E8 ran with it.

**For policies 4–6, `_CI` does not change behaviour.** The only CI-gated code is the
switcher's test (`switcher.h:215`, `contention_intensity >= CI_THRESHOLD`), which runs after a
coroutine yields.

- For policies 4–6, the only yield is the one in `stm_rollback`. It comes right after
  `contention_intensity = ci_alpha·CI + (1−ci_alpha)` with `ci_alpha = 0.5`, so CI ≥ 0.5 =
  `CI_THRESHOLD` and the switcher always switches.
- The other yield, the unswitchable spin in `int_stm_prepare`, is compiled out for
  `SCHEDULE_POLICY >= 4`.

So `switch_lafpc_CI` ≡ `switch_lafpc`, and the comparison above is effectively lafpc vs lafb.
For policies 0–3, by contrast, `_CI` can matter: their `int_stm_prepare` yield happens before
the rollback updates CI, so after a run of commits the switcher may resume the same coroutine.

Empirically, E1's `_CI` / non-`_CI` ratio of medians is:

- 0.977–1.031 on intruder, ssca2, vacation_high and labyrinth (spread ≤ 10%);
- 0.931–1.018 on yada, vacation_low and genome (spread 5–18%);
- far from 1 only where the spread is large (bayes 0.78–1.71 with 64–173% spread, kmeans
  0.86–1.31 with 17–60% spread).

The geomean ratios for rndpc, lafpc and lafb are 0.945, 1.011 and 1.089. The old policies'
`_CI` / non-`_CI` geomeans are of the same size (rnd 1.026, seq 0.964, laf 0.908 with bayes at
0.485, maf 0.988), and so are their benchmarks' spreads, which shows the size of this machine's
noise. For policies 4–6, `_CI` and non-`_CI` therefore agree within noise, as the code says
they must. E1 keeps both, as a control. On EPYC that costs 3 × 10 × 20 = 600 executions, which the author can drop.

## Spec §8 items in detail

Check counts are from the final `validate_local.sh --resume --resume-across-commits` pass
(`results/revision/_validate/Skysail/csv/checks.csv`).

**§8.1 Builds and provenance: PASS (1 113 check rows).**
- Every configuration of E1–E8 built from a `git checkout` of the three config files: E1 14
  builds, E2 6, E3 7, E4 7 (MCATS included), E6abl 4, E6m4 3, E6m6 5, E7 3, E8 5.
- Every run's `CONFIG:` line matched its label, and every STAMP build log carried exactly the
  label's `-D` flags (rev_run aborts on a mismatch; none occurred).
- `meta.json` of every phase names `rev_run.py` as runner and records host, `lscpu`, gcc,
  kernel, both repositories' commits and dirty flags.
- E1's `meta.json` records `dirty: true`: two tracked scripts (`m4_probe.py`,
  `perturbation.py`) had uncommitted edits when E1 started. No STM source was dirty, which
  rev_run's source check enforces.
- One runner bug surfaced and was fixed (commit 1293248). E7's first configuration is MCATS,
  and `Builder` wrote `build/mcats.log` before `build/` existed, so E7 crashed on its first
  build. EPYC would have hit this in its third phase. A regression test is included.

**§8.2 Old policies unchanged: PASS.** `check_old_policies_unchanged.sh`: for policies 0–3,
the preprocessed `thread.c` is identical to `master`, and `stm.c` differs only in the two CONFIG
lines (R1).

**§8.3 STAMP correctness: PASS after `--resume` (574 rows), with failures recorded.**
- Every SwitchSTM, suicide, shrink and ATS run completed, and genome printed `Sequence matches
  gene: yes` in every run.
- **One polka intruder run in E8 failed** (`intruder.c:219` assertion). This is a TinySTM
  CM_MODULAR defect; see "polka intruder" below. The final `--resume` pass made up the missing
  run, and `failures.csv` keeps the failure.
- MCATS: bayes SIGSEGV at 4 threads (1 of 4 attempts) and at 8 threads (1 crash, 1 timeout of 5 attempts), genome_long timeout (1 of 4). These are inside stmMCATS, which is not debugged (R24). The resume pass completed every shortfall.

**§8.4 New policies: PASS (10 rows).**
- On intruder and yada, rndpc, lafpc and lafb resume every coroutine index on every run: the
  least-resumed index gets at least about 65 000 resumes per thread on intruder (2.1 M in
  total) and about 5 200 per thread on yada.
- lafb's `max_bypass` is 10 ≤ K + cmax − 1 = 14 on all four E2 benchmarks.

**§8.5 E3 latency: PASS (170 rows).**
- For every run, the number of latency samples equals `TM_STATISTICS3`'s commits for each of
  L, A, W and S, and each histogram sums to n.
- W = S = 0 for suicide, ATS and shrink.
- W ≤ L at the mean, at every percentile and at the maximum. That is the necessary condition
  of the per-instance L ≥ W that the histograms can show.

**§8.6 E4 sampler: PASS (72 rows).**
- The last TS sample's commits equal the commits printed at exit, exactly, for every SwitchSTM
  and baseline run in E4 and E7.
- The sampler's CPU time is below 1% of its lifetime in every run.

**§8.7 Perturbation: FAIL (3 of 4 gated combinations PASS at 10 runs).** See the
"Perturbation" section below. The FAIL left (suicide + LAT, −4.1%) is bayes's
nondeterminism, as the sign and the bayes-free geomean (−0.25%) show. The hooks were profiled
directly (LAT 26–30 ns per commit, TS about 0), and no hook needed changing.

**§8.8 txbench: PASS (129 rows).**
- `txbench verify: PASS` in every E6m4 and E6m6 run (315 local runs) and in
  `check_txbench.sh`'s mode matrix (normal, `-F`, chain, work, tiny; suicide and laf_CI).
- One access hash per parameter set across configurations and thread counts.

**§8.9 E5: M1 PASS, M4 FAIL (6 of 10 points PASS), investigated.** See "§8.9" below and
`docs/revision/2026-12-m4-investigation.md`.

**§8.10 MCATS: PASS (137 rows).**
- MCATS builds with the sampler (E4, E7) and without it (`mcats_nots`: 32 threads, intruder
  and genome, `CONFIG: MCATS=1 TS=0`, `Commits:` printed, no TS records).
- The last sample's commits equal MCATS's `Commits:` in every run.

**§8.11 `run_epyc.sh --dry-run`: PASS. All 10 phases' command lists (671 run lines) and a per-phase estimate, total ≥ 12.8 h (see "EPYC estimate").**

## Perturbation (§8.7, Step 2)

Method: `scripts/revision/perturbation.py`.

- suicide and laf_CI are each built uninstrumented, with `STM_LATENCY_PROFILE` (LAT) and with
  `STM_THROUGHPUT_SAMPLE` (TS). laf_CI is also built with `SWITCH_STM_METRIC_PROFILE` (MP, E1's
  PSCR build), which is informational only.
- Each build happens once, and the STAMP binaries are copied out.
- The runs are **interleaved** (repetition → benchmark → variant, rotated), so drift cannot pass
  for overhead.
- The metric is the geomean over the 10 benchmarks of median(flag) / median(base) in the
  benchmark's own time. The criterion |ratio − 1| ≤ 0.03 is unchanged.
- 3 runs is the spec's protocol. To test whether the FAILs were noise, the same directory was
  extended to 10 runs with `--runs 10 --resume`.
- 700 executions, 0 failed, 50 minutes in all.

| label + flag | 3 runs | 10 runs | 10 runs, without bayes (diagnostic only) | verdict (10 runs) |
|---|---|---|---|---|
| suicide + LAT | 0.9495 (FAIL) | **0.9592 (FAIL)** | 0.9975 | FAIL |
| suicide + TS | 1.0017 | 0.9719 | 0.9936 | PASS |
| laf_CI + LAT | 1.0025 | 1.0002 | 1.0005 | PASS |
| laf_CI + TS | 1.0374 (FAIL) | 1.0121 | 0.9950 | PASS |
| laf_CI + MP (info) | 0.9792 | 0.9742 | 0.9929 | INFO |

**Investigation (superpowers:systematic-debugging).**

1. **The sign rules out overhead.** At 3 runs, one FAIL is an instrumented build running 5.0%
   *faster* than the uninstrumented one, which overhead cannot do. At 10 runs the FAIL that
   remains is again a faster instrumented build (−4.1%), and laf_CI + TS's +3.7% fell to +1.2%.
2. **The deviation is bayes.** At 10 runs, bayes's within-variant spread, (max − min) / median,
   is 137–200%. Its ratio (suicide+LAT 0.674) alone moves the 10-benchmark geomean by −3.9%.
   Without bayes, every flag is within 0.993–1.001, so |Δ| ≤ 0.7%.
   kmeans_low and kmeans_high (spread 24–75%) add a further ±1%.
3. **The hooks, profiled directly.** `m4_probe.py` ran txbench at 1 thread, pinned, with 5
   interleaved runs and no aborts (`-F0`), so every extra nanosecond is per committed
   transaction (`results/revision/_m4probe/Skysail/hooks/`). This ran on CPU 8, before the SMT
   contention was found, but the interleaving keeps the differences valid:
   - LAT costs 26–30 ns per commit (two `clock_gettime` calls through the vDSO, with
     clocksource `tsc`, plus four histogram inserts), and about +10 ns per abort in switch builds
     (the yield hooks).
   - TS costs −1.5…+2.0 ns per commit, which is zero within noise.
   - MP costs −0.2…+2.7 ns, also zero.

   At the measured commit rates (10 to 213 000 commits per thread per second at 32 threads), this
   predicts at most 0.6% of run time (genome; ssca2 0.4%). The largest measured effect on a
   low-noise benchmark is ssca2, at +2.0–2.3% with a spread of 1–2%. That is more than predicted,
   plausibly because the four histogram updates per commit miss in cache under ssca2's memory
   traffic, but still below 3%.
4. Therefore the hooks are not what fails, and **no hook was changed**. Replacing
   `clock_gettime` with `rdtscp` would save about 10 ns per commit. It would not change a FAIL
   that comes from bayes, so it would be a change without a cause. `check_old_policies_unchanged.sh`
   is untouched either way.

**§8.7 verdict: FAIL, 3 of 4 gated combinations PASS at 10 runs** (2 of 4 at 3 runs). The FAIL
that remains, suicide + LAT at −4.1%, is bayes's nondeterminism. A geomean that includes bayes
cannot resolve 3% at 3–10 runs on this machine. On EPYC, report the per-benchmark ratios beside
the geomean.

MP (E1's PSCR counters) measured −2.6% with bayes and −0.7% without it, so there is no
measurable overhead. Task 13's +2.9% was a non-interleaved estimate.

## §8.9: E5 stability and the M4 consistency check

Full investigation: `docs/revision/2026-12-m4-investigation.md`.

**M1 stability: PASS.** All 17 M1 rows have an IQR below 10% of the median (max 2.1%), in E5 on
CPU 12 with its partner on CPU 14. m3 now covers N ∈ {1, 4, 16, 64, 256, 1024, 4096}, as
spec §6 E5 lists, so the M4 check no longer extrapolates.

**M4: FAIL at 4 of 10 points after investigation, partly explained and not modelled** (ruling R27: no
term added, tolerance unchanged).

| label | R+W = 2 | 8 | 32 | 128 | 512 |
|---|---|---|---|---|---|
| switch_laf_CI, Δ_meas / Δ_pred (ns) | 33.0 / 30.2 | 33.4 / 38.2 | 67.3 / 72.7 | 225.3 / 167.9 | 719.4 / 609.8 |
| rel. error | +9% | −12% | −7% | **+34%** | +18% |
| switch_lafpc_CI, Δ_meas / Δ_pred (ns) | 42.8 / 37.6 | 55.9 / 45.6 | 199.3 / 80.1 | 734.7 / 175.3 | 962.7 / 617.2 |
| rel. error | +14% | +23% | **+149%** | **+319%** | **+56%** |

The setup was `rev_run.py E6m4`, 3 runs, pinned to CPU 12, with E5 on the same CPU. The cold
bound (all-DRAM) is 720–11 021 ns.

1. **The first local run, and Task 13's, failed at 10 of 10 points because of the measurement.**
   - Another user's process sat on the pinned CPU's SMT sibling, and a busy sibling slows a
     pinned run by 1.55× (measured).
   - E6m4 runs the configurations in blocks, so a slowdown that hits only the suicide block
     makes Δ negative. That is how lafpc came out "faster than suicide".
   - Moving the pin to CPU 12, whose sibling stayed idle, gave clean data. E5 is then within 3%
     of Task 8's.
2. **The lafpc FAILs match an extra cost of resuming a *different* coroutine** (effect (a)).
   - Its size is measured: an interleaved probe with cmax 1 next to cmax 5 gives +14 / +22 /
     +135 / +517 / +300 ns per abort. laf does not show it, because at 1 thread laf always
     resumes coroutine 0 (§4(h); SWDBG: resumes 6 291 456 / 1 / 1 / 1 / 1).
   - Its mechanism is **inferred, not measured**. It is probably a cache refill: the resumed
     transaction's working set and the candidate's predicted sets are no longer in L1. No
     hardware counters were available. The in-situ trace saw only +92 ns of the difference at
     R+W = 128 (the probes measured 187–517 ns) and located about 57 ns of it (precheck +38,
     retried execution +17).
3. **The laf_CI FAIL at R+W = 128 is only partly accounted for** (item 3(b) of the M4
   investigation).
   - The excess over the prediction is 50–57 ns.
   - The trace attributes at most about 21 ns to a slower retried transaction (laf at cmax 1).
     laf at cmax 5, which FAILs, shows only 5.8 ns, within the trace's ≈15 ns noise floor.
   - With the copy (+6 ns) and the switch path (+2 ns), the trace accounts for about 14–29 ns.
     **The remaining 20–45 ns is unlocated.**
   - Self-eviction by the pred-set copy and scan (a 36 KB footprint next to a 48 KB L1D) is a
     hypothesis, not a finding.
4. **Refuted with measurements:**
   - the bookkeeping of the switcher loop (about 12 ns in situ, equal to m1(rand) + m2);
   - the abort-count basis (exact counts; the `-F0` control differs by ≤ 6 ns);
   - extra per-abort work in the suicide build (its rollback is a strict subset);
   - different `-F` counting (it is per coroutine and identical).

## E5: coroutine vs kernel switch (local, CPU 12)

| mechanism | median |
|---|---|
| libaco resume + yield round trip, private stacks, cmax 1–16 | 13.6–14.4 ns (independent of the stack depth: 13.5 ns at 0 B, 13.7 ns at 64 KB) |
| the same on one shared stack, 64 KB live | 1 941 ns (the copy SwitchSTM avoids) |
| `sched_yield()` | 114 ns |
| self-signal delivery and return (the PRESTO-style primitive) | 843 ns |
| condvar ping-pong between two pinned threads (kernel context switch) | 2 481 ns |

A coroutine switch costs **8× less than a bare `sched_yield`, 62× less than a signal round trip,
and 180× less than a kernel thread switch**.

At 1 thread, the end-to-end cost per abort is:

- 30–43 ns for tiny transactions;
- 60–200 ns at R+W = 32;
- 220–730 ns at R+W = 128, depending on whether the policy resumes the same or a different
  coroutine.

Per abort, that is 0.2–1.0× the cost of the suicide retry it replaces (40 / 90 / 266 / 994 ns).

The local E5 data (`results/revision/E5/Skysail/mb.csv`) predates the final-review fix I4
(ruling R31): its M5 table covers 1–16 threads with no breakdown into share stacks, save stacks,
`coroutine_t` and transaction state, and its M2 has no cmax = 1, so M5 and M2 must be taken from
an E5 run made after that fix.

## First look at the data (local 32-thread data, not for the paper)

### E1: old vs new policies

14 configurations × 10 benchmarks × 3 runs, every one built with SWITCH_STM_METRIC_PROFILE
(PSCR), 0 failed runs.

- **Execution time barely separates the policies at 32 threads here.** Without bayes, every
  configuration's geomean is within ±5% of laf_CI's. maf and maf_CI are the slowest (−5%).
  rndpc_CI is the fastest (+1.7%), and lafpc_CI is −0.6%. With bayes included the geomeans span
  1.27–1.41 s, but that range is bayes noise.
- **PSCR separates them clearly.** PSCR is the share of switches followed by a commit of the
  resumed transaction. Medians over 3 runs:

  | policy | vacation_high | yada | intruder | kmeans_high |
  |---|---|---|---|---|
  | laf / laf_CI | 0.04 / 0.03 | 0.17 / 0.16 | 0.42 / 0.42 | 0.44 / 0.44 |
  | maf / maf_CI | 0.04 / 0.04 | 0.15 / 0.13 | 0.41 / 0.41 | 0.44 / 0.44 |
  | lafpc / lafpc_CI | 0.53 / 0.37 | 0.46 / 0.46 | 0.43 / 0.44 | 0.55 / 0.55 |
  | lafb / lafb_CI | 0.59 / 0.57 | 0.46 / 0.49 | 0.43 / 0.43 | 0.55 / 0.55 |
  | rndpc / rndpc_CI | 0.28 / 0.29 | 0.45 / 0.47 | 0.43 / 0.43 | 0.55 / 0.54 |

  The switcher-side precheck does what it is meant to do. A resumed transaction commits
  2.6–18× more often on yada and vacation_high. That does not turn into shorter run times at 32 threads
  on this machine; EPYC at 128 threads is the real test.
- The published-like laf_CI is effectively a no-switch policy at the thread level (§4(h), E2),
  which the E6 ablation below confirms.

### E2: starvation counters (§4(e)), local, 32 threads

`max_bypass` is the longest run of decisions that passed over a live coroutine; the values below
are the maximum over 3 runs. intruder and yada are shown in full; vacation_high and kmeans_high
are in `swdbg.csv`.

| policy | intruder max_bypass | yada max_bypass | min resumes of any index (intruder, all threads) | precheck hit rate |
|---|---|---|---|---|
| laf | 330 876 | 95 382 | 1 | – |
| maf | 346 660 | 89 341 | 1 | – |
| rnd | 61 | 50 | 57 322 | – |
| rndpc | 1 244 | 5 074 | 65 660 | 11% / 25% |
| lafpc | 1 374 | 2 449 | 65 811 | 12% / 31% |
| lafb | **10** | **10** | 65 263 | 10% / 28% |

- laf and maf starve coroutines 1–4 for most of the run. This is §4(e), and §4(h) for laf.
- lafpc already resumes every index tens of thousands of times. Its worst wait is 1–2.5 k
  decisions, because it always prefers the lowest-abort candidate that does not conflict.
- lafb's bound holds: its max_bypass is 10, within K + cmax − 1 = 14 (K = 10).
- laf on genome and ssca2 destroys 128 unfinished coroutines per run, as §4(g) says.

### E3: latency and W tails, local, 32 threads

W is the time a committed transaction spent suspended while other coroutines ran; medians over
3 runs.

| benchmark | laf_CI W p99 / max | lafpc_CI W p99 / max | lafb_CI W p99 / max | rnd_CI W p99 / max | suicide L p99 / max |
|---|---|---|---|---|---|
| intruder | 0 / **3.9 s** | 0.35 ms / 25 ms | 0.36 ms / 20 ms | 0.43 ms / 16 ms | 0.18 ms / 90 ms |
| yada | 0 / 0.89 s | 0.52 ms / 479 ms | 0.52 ms / 523 ms | 0.72 ms / 624 ms | 0.09 ms / 51 ms |
| vacation_high | 0 / 1.30 s | 1.67 ms / 227 ms | 1.64 ms / 130 ms | 0.67 ms / 175 ms | 0.03 ms / 15 ms |
| kmeans_high | 0 / 18 ms | 0.29 ms / 2.0 ms | 0.29 ms / 3.6 ms | 0.36 ms / 2.2 ms | 0.13 ms / 15 ms |

- Under laf_CI almost no transaction is ever suspended (p99 = 0), because coroutine 0 always
  resumes. The few that are suspended wait for most of the run, up to 3.9 s on intruder, because
  coroutines 1–4 run only in the drain phase.
- The new policies trade that for a spread-out wait: p99 of 0.3–1.7 ms and a maximum of
  2–230 ms. The exception is yada, where the maximum is about 0.5 s.
- lafb bounds the number of decisions a coroutine is passed over, not the time. Its yada
  maximum (523 ms) is no better than lafpc's.
- The non-switch configurations have W = S = 0 by construction (§8.5).

### E4: steady state and MCATS, local, 32 threads

- MCATS's `max_admitted` **never settles** at 32 threads on any of the 5 E4 benchmarks:
  `settle_s` is "never" in 15 of 15 runs. `calib_end_s` is about 0 s, the artefact noted in
  R26.
- MCATS's median time is:
  - about equal to suicide's on intruder (7.6 vs 7.9 s);
  - 1.2–4.2× slower on genome, kmeans_high, vacation_high and yada.
- Throughput over the middle 50% of the active span, in commits/s:

  | benchmark | suicide | lafpc_CI | laf_CI | ats | shrink | polka | mcats |
  |---|---|---|---|---|---|---|---|
  | intruder | 3.2 M | 7.0 M | 7.1 M | 7.3 M | 5.7 M | 3.4 M | 3.4 M |
  | yada | 2.4 M | 3.5 M | 3.0 M | 2.5 M | 2.3 M | 2.3 M | 1.2 M |
  | kmeans_high | 3.3 M | 4.9 M | 4.6 M | 4.8 M | 5.0 M | 2.1 M | 2.7 M |
  | vacation_high | 3.1 M | 3.1 M | 3.1 M | 3.1 M | 2.9 M | 2.6 M | 1.1 M |
  | genome | 6.8 M | 6.4 M | 6.5 M | 6.2 M | 5.9 M | 6.4 M | 1.5 M |

### E6: ablation and break-even

**Ablation (E6abl)**, speedup over suicide, geomean of the 10 benchmarks (without bayes in
parentheses):

| configuration | speedup |
|---|---|
| laf_CI, cmax 1 (predicted-conflict wait + back-off, no switching) | **1.337 (1.287)** |
| laf_CI, cmax 5 | 1.347 (1.249) |
| lafpc_CI, cmax 5 | 1.184 (1.228) |

- **Locally, nearly all of the gain over suicide comes from waiting, not from switching.** cmax
  1 matches cmax 5 on intruder (2.06× vs 2.11×) and beats it on kmeans (1.67–2.50×).
- Switching adds a clear gain only on yada: lafpc_CI 1.30× vs 1.11× at cmax 1.
- laf_CI at cmax 5 is the same mechanism as cmax 1 (it resumes coroutine 0, §4(h)), so the
  ablation that separates switching from waiting is **cmax 1 vs lafpc_CI**.
- This is the key result to check on EPYC (R1.3). If it holds at 128 threads, the paper's
  attribution of the speedup to switching needs rewording.

**Break-even sweep (E6m6, reduced local grid)**, speedup over suicide; 0 failed runs; txbench
`verify: PASS` and an identical access hash per point (§8.8):

- R+W = 2 (tiny transactions): every switch configuration is **2.7–3.4× faster** than suicide,
  at every S and θ. The shared task-counter transaction is itself contended, and suicide's
  immediate retries thrash on it. Switching does not lose on fine-grained transactions; even
  cmax 1 gets 2.7–3.2×.
- R+W = 32: 1.25–4.8×. The lowest values are at S = 2^14 uniform (1.25× for laf, 1.91× for
  lafpc).
- R+W = 512: 1.0–2.1× apart from one point. The only loss is **lafpc_CI at S = 2^20 uniform (0.77×)**: large
  transactions with almost no conflicts, where switching to another coroutine costs a cache
  refill (M4 effect (a); the mechanism is inferred). laf (no real switch) is at 1.0× there.
- lafpc_CI is the best configuration at 15 of 18 points; rnd_CI at 3 (R+W = 32, S = 2^10, θ = 0
  at 4.8×, and R+W = 512 at S = 2^14 and S = 2^20 uniform).

### E7: MCATS

MCATS is stmMCATS with the throughput sampler: 10 benchmarks at 1, 2, 4, 8, 16 and 32 threads,
plus the long inputs at 32 threads for MCATS, suicide and laf_CI. 3 runs each.

Local E4 and E7 ran before the final-review fix I2 (ruling R30), with the root `mcats_conf.txt`
(TX_PER_CYCLE=1000) for every benchmark instead of stmMCATS's per-benchmark confs
(TX_PER_CYCLE=10 for bayes and labyrinth), so the local MCATS bayes and labyrinth numbers below
are not comparable with EPYC's, and `parse_revision.py` now reports their CONFIG as a mismatch.

- **Calibration end (R26: `settle_s`, the start of the final stretch in which `max_admitted`
  stays within ±1 for at least 10 tuning cycles).**
  - MCATS settles in 24 of 30 runs at 1 thread and 24 of 30 at 2 threads.
  - At 16 threads it settles in 15 of 30, and at 32 threads in only **9 of 38**. Those 9 are the
    3 ssca2 runs and 6 long-input runs, so at 32 threads MCATS **never** settles on the 9
    standard inputs other than ssca2.
  - On the long inputs it settles late or not at all: intruder_long at 60–63 s of a 67 s run (1
    of 3 never), genome_long at 7.3 s (1 of 2; one run timed out). On vacation_high_long,
    `max_admitted` never leaves its first band (settle_s ≈ 0).
- **Long inputs at 32 threads** (median s, complete runs out of 3):

  | input | MCATS | suicide | laf_CI |
  |---|---|---|---|
  | intruder_long | 67.3 (3/3) | 62.3 (3/3) | 31.3 (3/3) |
  | vacation_high_long | 78.7 (3/3) | 7.0 (3/3) | 7.3 (3/3) |
  | genome_long | 102.5 (2/3, 1 timeout) | 6.6 (3/3) | 6.5 (3/3) |

  Given time to calibrate, MCATS does not converge to a competitive admission limit locally. It
  is 11–16× slower than suicide on vacation_high_long and genome_long.
- **MCATS failures** (stmMCATS's own STM; not debugged, R24):
  - bayes crashed with SIGSEGV at 4 and at 8 threads (1 of 3 runs each);
  - one bayes run at 8 threads took 156 s, against about 1 s otherwise;
  - genome_long timed out once (600 s; 133 s in another run);
  - yada did not crash in this session (E4 + E7: 0 of 21 MCATS yada runs; Task 13 measured 4 of 60).

  The final `--resume` pass made up the shortfall (see §8.3).
- **Long-input calibration for EPYC.** Locally, suicide runs vacation_high_long and genome_long
  in only 7 s at 32 threads, so they need a large increase to reach ≥ 60 s at 128 threads (the
  runbook's step 3).

### E8: main table

E8: the 10 STAMP benchmarks × {suicide, polka, shrink, ats, switch_lafpc_CI}, 3 runs,
uninstrumented. Speedup over suicide (median times):

| benchmark | suicide (s) | polka | shrink | ats | **lafpc_CI** |
|---|---|---|---|---|---|
| bayes | 0.860 | 0.84 | 0.65 | 0.91 | 1.03 |
| genome | 0.375 | 0.98 | 0.92 | 0.97 | 1.04 |
| intruder | 8.034 | 1.04 † | 1.59 | 2.09 | 1.98 |
| kmeans_low | 2.556 | 0.97 | 1.19 | 1.90 | 1.52 |
| kmeans_high | 1.121 | 0.67 | 1.31 | 1.33 | 1.36 |
| labyrinth | 2.306 | 1.05 | 0.98 | 1.04 | 0.96 |
| ssca2 | 4.440 | 0.99 | 0.96 | 0.99 | 0.99 |
| vacation_low | 1.012 | 0.93 | 0.87 | 1.03 | 0.98 |
| vacation_high | 1.423 | 0.75 | 0.88 | 1.04 | 1.00 |
| yada | 1.014 | 0.87 | 0.93 | 1.03 | 1.32 |
| **geomean** | | 0.900 | 1.000 | 1.180 | **1.183** |
| geomean without bayes | | 0.906 | 1.049 | 1.215 | 1.202 |

† 1 of 3 polka intruder runs failed (see "polka intruder" below).

- Locally, the new default and ATS are tied (1.18×).
- lafpc_CI leads on yada (1.32×) and kmeans_high, and ATS on intruder and kmeans_low.
- polka is now real polka (CM_MODULAR, fixed in Task 13) and is *slower* than suicide (0.90×).
  The published "polka" was suicide (item 1 of the pre-existing issues).

### polka intruder: a rare atomicity failure in TinySTM's CM_MODULAR kill path (new finding)

One of the 3 E8 polka intruder runs aborted with `intruder.c:219: processPackets: Assertion '0'
failed`, which kills the process with SIGABRT. The packet decoder found inconsistent fragment
state (a duplicate or an out-of-sequence fragment). Atomic transactions cannot produce that.
Investigated with superpowers:systematic-debugging:

- **Rate.** polka intruder failed in 1 of 31 runs at 32 threads: E4 3, E8 3, a repro with
  `rev_run.py E8 --bench intruder --runs 10` (`results/revision/_polka_repro/`) 10, and the
  diagnostic below 15. In that repro suicide passed 10/10 and shrink 5/5.
- **Isolation.** A diagnostic build (scratch worktree, not committed: one `getenv` in `stm.c`)
  is built like polka (`CM=CM_MODULAR`, `CM_POLKA`), but lets `STM_CM_POLICY` choose the modular
  contention manager at run time. Intruder at 32 threads, 15 interleaved runs each:

  | policy | failed |
  |---|---|
  | aggressive (always KILL_OTHER) | **14 / 15** |
  | karma | **14 / 15** |
  | timestamp | **13 / 15** |
  | polka | 0 / 15 |
  | suicide (KILL_SELF only) | 0 / 15 |

  The failure follows how often the contention manager kills the *other* transaction. polka
  kills others only when it has done more work, so it fails rarely. Policies that never kill
  others never fail.
- **Location.** The kill protocol lives in `tinySTM/src/stm_wbetl.h` (`stm_kill`, the
  KILL_OTHER paths of read/write), which is **unchanged since the original TinySTM import**
  (commit e641392). The fork's changes to the CM_MODULAR build are additive: polka's fields and
  its back-off wait.
- **Scope.** This is a defect in TinySTM's CM_MODULAR KILL_OTHER path. It is not in SwitchSTM
  (whose configurations all use CM_SUICIDE) and not in polka's callback. It was invisible in
  the published data, because the published "polka" was built as suicide (pre-existing
  issue 1). It was not root-caused further, because TinySTM's modular contention manager is a
  third-party baseline engine (as with MCATS, R24) and a fix would change the polka baseline.
- **For EPYC and the paper.** Expect occasional polka intruder failures (about 3% here). The
  runner records each one, `--resume` fills the shortfall, and the E8 table marks it (†k). The
  paper should say that polka is TinySTM's CM_MODULAR with the polka callback, and give its
  failure count.

## EPYC estimate

`scripts/revision/run_epyc.sh --dry-run` (§8.11: PASS):

- It prints the estimate and the full command list of all 10 phases (671 run lines) and runs
  nothing.
- Estimate: E8 1.3 h, E1 3.3 h, E7 5.7 h, E3 0.5 h, E4 0.3 h, E2 0.2 h, E5 < 0.1 h, E6abl 1.0 h,
  E6m4 0.1 h, and E6m6 ≥ 0.4 h. That gives a **total of ≥ 12.8 h**.
- The "≥" is E6m6: 135 of its 225 EPYC points have no local data, because the local grid was
  reduced. At the local 2.8 s per txbench run the phase is about 1 h, so the total is about
  13–14 h.
- The local 32-thread times stand in for 128 threads, so this is an order of magnitude.
- The only warnings are the expected local ones: 128 threads on 32 CPUs, and existing local
  results directories.

## Pre-existing issues affecting published results

These were found by earlier tasks and are restated here so the author has them in one place.
They were not re-investigated for this report.

1. **Polka built after suicide ran as suicide.** In `simulation.py -suicide -polka`, the loose
   `.replace` toggles left `# # ` on the `CM_MODULAR` line, so polka was built without
   `CM=CM_MODULAR`, and the binary ran as CM_SUICIDE. It prints `WARNING! CAN'T SET CM POLICY TO
   DECIDED`. Task 13 fixed the toggles (line-anchored regex) and added a test for the sequence
   HEAD → suicide → polka. **Action for the author:** grep the logs behind the published polka
   numbers, `grep -l "CAN'T SET CM POLICY TO DECIDED" <old-log-dir>/polka_*.stm`. They are not on
   this machine. Any file it lists holds suicide numbers labelled polka.
2. **`tables/parse_profile.py` swaps low and high for vacation and kmeans.** It maps vacation
   `-n2` and kmeans `-m40` to `*_high`, but `BENCHMARK_MAP` and STAMP define them as *low*. Any
   published breakdown or PSCR table built with `parse_profile.py` may have the low and high
   rows exchanged. The new parser (`tables/parse_revision.py`) maps through `BENCHMARK_MAP`, and a
   test pins it.
3. **`tables/generate_csv.py` silently drops crashed runs.** A run without a time line is
   skipped, so a mean is over the surviving runs, and the only trace is the `Samples` column.
   The revision parser counts every failed run per configuration (`failures.csv`, R13).
4. **yada crashed under laf and rnd before the Task 12 fix.** The cause is a latent ordering bug
   in STAMP yada (`TMgrowRegion`), which SwitchSTM triggers because a parked coroutine holds an
   encroached element. Before the fix: laf 17/60 runs crashed. Plain TinySTM crashes too when
   holds are long (1/30 at 128 threads on 32 hardware threads). The published yada means for laf,
   laf_CI and rnd are therefore over 55–75% of their runs (item 3). The fix
   (`stamp-master/yada/region.c`) is on for every new experiment and every configuration, so all
   yada numbers must come from the rerun. `-DYADA_NO_BOUNDARY_FIX` restores the original code
   (`docs/revision/2026-12-yada-crash.md`).
5. **The published laf/maf read the wrong `coroutine_t` field (§4(h)).** libstm is built with
   `-DEPOCH_GC`, but the published STAMP `thread.c` is not, so the inlined `switcher_decide` reads
   `abort_count` and `unswitchable` from libstm's epoch-GC slot (`gc`). The published laf and maf
   therefore do not schedule by abort count. laf resumes the live coroutine with the smallest GC
   slot index, which at 1 thread means coroutine 0 every time, as this validation's M4 probe
   confirms. rnd and seq do not read those fields. This is why E8 reruns the main table with the
   new default policy (`docs/revision/2026-12-e2-defect-verification.md` §0).

Also from E2, and to be stated as limitations in the paper: §4(e), starvation under laf/maf
because of a stale `unswitchable` flag; §4(f), a shared `static int decision`, so `seq` is a
global round robin; and §4(g), with a thread-internal barrier (genome, ssca2) `switcher_run`
destroys the unfinished coroutines. ssca2 never switches. The new policies 4–6 fix (e) and (f)
by design. (g) is a documented limitation.
