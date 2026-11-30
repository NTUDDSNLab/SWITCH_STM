# M4 consistency check: investigation (spec §6 E5, §8.9; rulings R25, R27)

Date: 2026-11-30. Host: Skysail (Intel i9-14900, 32 hardware threads, gcc 11.4.0, Linux 6.8.0-136).
Every number is a local, 1-thread, pinned measurement.

Raw data (not in git):

- `results/revision/E5/Skysail/` and `results/revision/E6m4/Skysail/`: the final, clean runs,
  pinned to CPU 12.
- `results/revision/_pre_t11/contended_cpu8/`: the first, contended runs.
- `results/revision/_m4probe/Skysail/{m4,m4_cpu12,hooks,swdbg}/`.

The in-situ trace patch is saved as `docs/revision/m4-trace.patch`. It is diagnostic only and is
not applied on the branch.

## Read first

1. **Verdict: M4 still FAILs, at 4 of 10 points, after investigation. The lafpc FAILs are
   traced to one measured extra cost whose mechanism is inferred; laf's FAIL at R+W = 128 is only
   partly accounted for. Nothing was modelled.** On clean data the check PASSes 6 of 10 points: laf_CI at R+W = 2, 8, 32
   and 512, lafpc_CI at R+W = 2 and 8. It FAILs at laf_CI R+W = 128 (+34%) and at lafpc_CI
   R+W = 32, 128 and 512 (+149%, +319%, +56%). No model term was added (ruling R27), and the
   ±25% tolerance is unchanged.
2. **The FAILs in Task 13 and in this task's first run were measurement artefacts.** Task 13
   showed a negative Δ, with lafpc "faster than suicide". The cause has two parts:
   - **SMT contention.** On this shared machine, another user's process used 100% of one CPU
     for the whole session. The kernel's turbo-core preference keeps it on the 5.8 GHz cores 4
     and 5 (CPUs 8–11), and `cpusel.py` pins E5 and E6m4 to CPU 8. When the process sits on CPU
     9, CPU 8's SMT sibling, a pinned run slows down by **1.55×**. This was measured directly: 1.41–1.50 s
     alone, 2.23–2.24 s with the sibling busy.
   - **The E6m4 protocol runs the configurations as consecutive blocks.** A slowdown that hits
     only the suicide block, which runs first, makes every Δ negative. The contended local run
     at 19:23 shows this inside the block itself: suicide reps 1–2 were 1.45× slower than rep 3,
     while the switch blocks matched the interleaved probe.

   With the pin moved to CPU 12, whose sibling stayed idle, both E5 and E6m4 are clean. The new
   `REV_PIN_CPU` override was used, and the foreign process was sampled every second and never
   reached CPU 13. E5 then reproduces Task 8's values to within 3%.
3. **What is left is two unmodelled gaps. Their sizes are measured; their mechanisms are only
   partly located.**
   - **(a) Resuming a *different* coroutine costs extra.** The size is measured: +14, +22, +135,
     +517 and +300 ns per abort at R+W = 2, 8, 32, 128 and 512 (lafpc at cmax 5 vs cmax 1,
     interleaved, clean). At 1 thread only lafpc switches coroutines. laf does not, because of the
     §4(h) layout bug (SWDBG: every decision resumes coroutine 0). So this cost accounts for the
     lafpc FAILs, and laf's points measure the same-coroutine path.

     **The mechanism, a cache refill, is inferred, not measured.** The idea is that the resumed
     transaction's working set and the candidate's predicted sets are no longer in L1. The
     M1–M3 microbenchmarks are hot by design, and the cold bound (all-DRAM) is 8–60× larger, so
     the size fits. But no hardware counters were available. The in-situ trace build saw only
     +92 ns of this difference at R+W = 128, against +187 ns (CPU 8) and +517 ns (CPU 12) in the
     uninstrumented probes. It located about 57 ns of those 92 ns: the candidate precheck
     +38 ns, the retried execution +17 ns per abort, the resume path +3 ns. The rest is
     unlocated.
   - **(b) laf_CI's +34% at R+W = 128 is only partly accounted for.**
     - The excess over Δ_pred is 50–57 ns: Δ_meas is 225.3 ns in E6m4 and 217.4 ns in the
       probe, against a Δ_pred of 167.9 ns.
     - The trace attributes **at most about 21 ns** to a slower retried transaction, and that
       figure is laf at cmax 1. For laf at **cmax 5**, the configuration that fails, the same row
       shows **5.8 ns**.
     - laf at cmax 1 and at cmax 5 run the same code path, yet they differ by 15 ns there. That
       is the trace's noise floor, the same size as the effect.
     - Add about +6 ns for the copy over m3 and +2 ns for the switch path. The trace then
       accounts for roughly 14–29 ns, and **the remaining 20–45 ns is unlocated**.
     - Self-eviction is a hypothesis consistent with this, not a finding: the copy and scan
       touch about 8 KB next to a footprint of about 36 KB, close to the 48 KB L1D.
4. **Ruled out:**
   - **The abort-count basis:** `aborted:` = 3T exactly in every run of every build, and the
     trace's event counts are exact.
   - **Extra per-abort work in the suicide build:** suicide's rollback is a strict subset of the
     switch build's.
   - **The `-F` counting:** it is per coroutine and identical.
   - **The cost of the switcher loop's bookkeeping:** it is about 12 ns in situ, matching
     m1(rand) + m2.
   - **Run-to-run noise:** spreads are 0.1–3% when interleaved, except for lafpc at cmax 5,
     whose run-to-run variation goes with effect (a).

## The check

Spec §6 E5: M4's per-abort Δ should match M1 + M2 + M3(N = R+W) + the measured back-off within
±25%. Ruling R18 (`tables/parse_revision.py`, `m4_check` and `m4_predict`) defines both sides.

- Δ_meas = (median t_switch − median t_suicide) / median `aborted:` of the switch runs. The runs
  are txbench `-r⌊RW/2⌋ -w⌈RW/2⌉ -s14 -z0 -F3 -T2^24/RW -t 1`: every task's transaction is
  aborted 3 times after touching its whole footprint.
- Δ_pred = m1(`aco_private_stack`, cmax) + m2(policy, cmax) + m3(`check_hot`, (n_r+n_w)/2) +
  m3(`copy_hot`, n_r) + m3(`copy_hot`, n_w) + m1(`rand_call`), where n_r and n_w come from
  txbench's access pattern.
- E6m4 compares switch_laf_CI and switch_lafpc_CI, both at cmax 5, with suicide.

## Measurements and tools

| what | tool | conditions |
|---|---|---|
| official check | `rev_run.py E6m4` (3 runs, configurations in blocks) + `rev_run.py E5` (`microbench/run_all.sh`) | pinned, CPU 12 (`REV_PIN_CPU=12 REV_PIN_CPU2=14`) |
| controlled Δ | `scripts/revision/m4_probe.py`: same txbench points, **interleaved** per repetition, `-F0` control per variant, cmax 1 next to cmax 5 | 5 runs, CPU 12 (and CPU 8 earlier) |
| resume pattern | `m4_probe.py` with `+SWDBG` (E2's switcher counters) | 1 run |
| in-situ segments | `m4-trace.patch`: rdtsc stamps at the abort-path boundaries and around each transaction execution, sums per segment | 3 runs, CPU 8, diagnostic build in a scratch worktree |
| SMT contention | txbench suicide R+W=2 `-F3` on CPU 12, alone / with a spinner on CPU 13 (sibling) / on CPU 14 (other core) | 3 runs each, interleaved |

Hardware counters were not available: `perf_event_paranoid` is 4 and there is no root.

## 1. The first numbers were contaminated: SMT contention and block ordering

| run | condition | M4 verdicts | symptom |
|---|---|---|---|
| Task 13 (`T13/rr`, 1 run, 17:08) | CPU 8 | 0/10 PASS | all three configurations about 1.45× slower than clean; lafpc "faster" than suicide |
| this task, 19:23 | CPU 8 | 0/10 PASS, Δ < 0 at R+W ≥ 8 | suicide reps 1–2 at 1.45× rep 3; laf/lafpc blocks matched the probe; E5 uniformly 1.2× (m2 up to 2.5×) slower than Task 8's |
| this task, 19:55 | CPU 12, sibling idle (sampled) | 6/10 PASS | E5 within 3% of Task 8's; suicide spreads 0.3–3.8% |

The SMT test, CPU 12, txbench suicide R+W=2 `-F3`:

| condition | run times |
|---|---|
| alone | 1.41, 1.44, 1.50 s |
| spinner on CPU 13 (SMT sibling) | 2.24, 2.24, 2.23 s (1.55×) |
| spinner on CPU 14 (another core) | 1.58, 1.57, 1.57 s (a turbo-bin effect) |

The foreign process was sampled once per second during the clean block. It was on CPUs 8–11
only: 8 ×15, 9 ×13, 10 ×8, 11 ×40.

## 2. Abort-count basis and the -F0 control

- `aborted:` = F·T exactly in every run of every build. At R+W = 2 that is 25 165 824 =
  3 × 8 388 608. `committed:` = 2T+1 for suicide and 2T+5 for the switch builds, the difference
  being each coroutine's final, empty task fetch.
- The trace counts per event are exact:
  - rollbacks = 3T;
  - first-attempt aborts = T;
  - retry aborts = 2T;
  - retry commits = T;
  - first-attempt commits = T+1 (suicide) or T+5 (switch).
- The `-F0` runs have no aborts. The switch builds differ from suicide there by **0.7–6 ns per
  abort-equivalent** at R+W ≤ 128 (`d_base` in `probe.csv`). So nearly all of Δ_meas is
  attributable to aborts, and the R18 measurement basis is right. R+W = 512 is imprecise: only
  98 304 aborts, and suicide's spread is up to 22%.
- Each coroutine has its own `-F` attempt counter (`g_attempts[tid * TXB_MAX_COR +
  cur_cor->index]`), so the forced-abort count per task is the same in every build.

## 3. What the two policies actually do at 1 thread

SWDBG, cmax 5, txbench `-F3` at 1 thread:

| label | R+W | resumes per coroutine index | max_bypass | prechecks / hits |
|---|---|---|---|---|
| switch_laf_CI | 8 | 6 291 456, 1, 1, 1, 1 | 6 291 459 | — |
| switch_laf_CI | 128 | 393 216, 1, 1, 1, 1 | 393 219 | — |
| switch_lafpc_CI | 8 | 1 258 291 ×5 (even) | 4 | 6 291 456 / 0 |
| switch_lafpc_CI | 128 | 78 643 ×5 (even) | 4 | 393 216 / 0 |

laf resumes coroutine 0 after every abort. This is §4(h): it reads the epoch-GC slot instead of
`abort_count`, so the smallest slot, coroutine 0, always wins. Coroutines 1–4 start once and then
wait until the drain phase. So **laf's M4 points measure the switch path with no change of
coroutine**, and laf at cmax 5 equals laf at cmax 1 in every measurement below. lafpc rotates
through all five coroutines and prechecks exactly one candidate per decision.

## 4. Controlled Δ per abort: same coroutine vs. a different one

`m4_probe.py`, CPU 12, 5 interleaved runs, `d_abort` = Δ_meas minus the `-F0` difference (ns):

| R+W | Δ_pred laf (lafpc) | laf_CI cmax 1 | laf_CI cmax 5 | lafpc_CI cmax 1 | lafpc_CI cmax 5 | lafpc 5 − 1 |
|---|---|---|---|---|---|---|
| 2 | 30.2 (37.6) | 30.0 | 32.1 | 28.0 | 41.7 | +13.7 |
| 8 | 38.2 (45.6) | 29.0 | 32.0 | 28.5 | 50.7 | +22.2 |
| 32 | 72.7 (80.1) | 60.2 | 64.4 | 53.1 | 188.4 | +135.3 |
| 128 | 167.9 (175.3) | 219.4 | 217.4 | 211.4 | 728.7 | +517.3 |
| 512 | 609.8 (617.2) | (−196, noisy) | 672.5 | 662.0 | 961.6 | +299.6 |

Δ_pred uses the clean E5 and cmax 5. For cmax 1 the m2 term would be smaller still.

- **When the same coroutine is resumed**, the measured Δ follows the prediction from −25% to
  +30%:
  - it is close at R+W = 2;
  - it is 17–37% below at R+W = 8–32, where the small m3 loops overlap with the switch path in
    the out-of-order core (the in-situ Δ barely moves from R+W = 2 to 8, while m3 adds 8 ns);
  - it is +30% at R+W = 128 (§6(b)).
- **When a different coroutine is resumed** (lafpc, cmax 5), an extra cost appears that grows
  with the footprint, reaching +517 ns at R+W = 128. This is the only variant whose run time
  varies between process runs: 0.807–0.933 s at R+W = 32 and 0.772–0.874 s at R+W = 128,
  against 1–2% for every other variant. Variation like that for a deterministic program on a
  fixed CPU points to layout-dependent cache conflicts among the five coroutines' working sets.
  The first probe (CPU 8) measured +187 ns at R+W = 128 for the same quantity, and the trace
  build +92 ns.

The official check agrees with this split. On clean data (CPU 12, 3 runs, blocks), Δ_meas vs
Δ_pred is:

- laf_CI: +9.3%, −12.5%, −7.4%, **+34.2%**, +18.0%;
- lafpc_CI: +13.8%, +22.7%, **+148.9%**, **+319.2%**, **+56.0%**.

## 5. In-situ segments (trace build, CPU 8, 3 runs; ns per event)

Each segment's mean has the stamp's own cost subtracted once. With unfenced `rdtsc`, short
segments are only indicative.

| segment | suicide | laf_CI c1 | laf_CI c5 | lafpc_CI c1 | lafpc_CI c5 |
|---|---|---|---|---|---|
| pred-set copy (R+W 2 / 32 / 128) | 0.8 / 1.8 / 2.4 | 0.9 / 13.8 / 71.2 | 0.9 / 14.7 / 71.2 | 0.9 / 15.7 / 70.9 | 0.9 / 14.5 / 71.6 |
| lock release (`wbetl_rollback`) | 9.8 / 22.8 / 66.8 | 9.9 / 23.8 / 67.9 | 10.7 / 23.9 / 68.8 | 9.9 / 23.8 / 70.3 | 10.0 / 23.7 / 67.7 |
| `int_stm_prepare` (incl. laf's scan) | 0.8 / 1.0 / 1.0 | 1.8 / 15.8 / 77.5 | 1.9 / 15.8 / 77.6 | 0.9 / 0.9 / 0.9 | 0.9 / 0.9 / 0.9 |
| yield (coroutine → switcher) | — | 7.6 / 7.8 / 9.4 | 7.6 / 7.9 / 10.3 | 7.7 / 7.8 / 9.1 | 7.8 / 7.8 / 9.9 |
| switcher loop: back-off `rand()`, CI test, decide (+ lafpc's precheck), get | — | 12.7 / 12.4 / 14.0 | 12.4 / 12.8 / 15.1 | 12.1 / 23.4 / 87.7 | 17.5 / 53.5 / 125.5 |
| resume + post | — | 1.9 / 1.9 / 2.4 | 1.8 / 1.9 / 3.1 | 1.8 / 2.2 / 2.8 | 2.1 / 2.8 / 5.6 |
| retried tx execution until the forced abort | 26.4 / 239.5 / 949.1 | 27.1 / 243.8 / 970.0 | 27.2 / 242.3 / 954.9 | 26.9 / 245.5 / 954.6 | 29.2 / 259.3 / 967.4 |

Reading:

- **The switcher-loop bookkeeping that M1–M3 do not model costs about 12 ns per abort in
  total.** That covers the loop, the `is_end` test, the CI update and test, `rand()`, laf's
  decide and `coroutine_array_get`. It matches m1(`rand_call`) 9.3 ns + m2(policy2) 3.4 ns, so
  nothing is missing there. Yield plus resume is about 9.5 ns, against M1's round trip of
  13.6 ns: the tight microbenchmark loop is, if anything, pessimistic.
- **The m3 loops cost in situ what m3 predicts at R+W = 128:**
  - the scan is 77 ns vs check_hot 79 ns;
  - the copy is 71 ns vs 62 ns.
- **lafpc's precheck** sits in the switcher loop. For the same coroutine, cmax 1, it costs what
  laf's `int_stm_prepare` scan costs: 88 vs 78 ns at R+W = 128. For a *different* coroutine,
  cmax 5, it costs more (126 ns). Presumably that is because that candidate's predicted sets and
  lock words were last touched four aborts earlier; without hardware counters this is an
  inference.
- **The retried transaction:**
  - laf at cmax 1 runs it 0.7 / 4.3 / 21 ns slower than suicide at R+W = 2 / 32 / 128.
  - laf at cmax 5, which runs the same code path and is the configuration that FAILs, runs it
    only 0.8 / 2.8 / 5.8 ns slower.
  - The two laf builds differ by up to 15 ns at R+W = 128, so the noise floor of this row is
    about the size of the effect. It does not establish the self-eviction hypothesis of item 3(b)
    above.
  - Under lafpc at cmax 5 it runs a further +2 / +14 / +13 ns slower than at cmax 1.
- **The trace build and the probes disagree in size.** The trace build's own cmax 5 − 1
  difference at R+W = 128 (+92 ns) is smaller than the uninstrumented probes' (+187 ns on CPU 8,
  +517 ns on CPU 12). Of those 92 ns, the segments locate about 57 ns:
  - the precheck, +38 ns;
  - the retried execution, +17 ns per abort;
  - resume and post, +3 ns.

  Effect (a)'s size varies from run to run, and its mechanism is not resolved by the trace.

## 6. Candidate causes and verdicts

| candidate (R25(c)) | test | verdict |
|---|---|---|
| noise in single runs | interleaved probe, 5 runs, spreads | **cause of Task 13's 1.4–2.7× and of the negative Δ**: SMT contention on the pinned CPU's sibling, made worse by block ordering (§1) |
| switcher_run bookkeeping not in M1–M3 (CI update, status checks, decide loop, aco bookkeeping) | trace: switcher-loop segment | **refuted**: about 12 ns, equal to m1(rand) + m2; yield + resume below M1 |
| cache effects of 5 coroutines' tx descriptors and sets | cmax 5 vs 1, laf vs lafpc, trace, cold bound | **size measured, mechanism inferred (effect (a))**: +14…+517 ns per abort, only when a different coroutine is resumed (lafpc); 8–60× below the cold bound (720–11 021 ns), run-to-run variable. Consistent with a cache refill, but there were no hardware counters, and the trace located only about 57 of its own 92 ns (vs 187–517 ns uninstrumented) |
| self-eviction by the copy and scan (hypothesis raised here) | trace: retried tx execution, laf vs suicide | **not established**: +21 ns for laf cmax 1 but +5.8 ns for laf cmax 5 (the FAILing configuration) at R+W = 128, within the trace's ≈15 ns noise floor. laf's R+W = 128 excess of 50–57 ns is only partly accounted for (about 14–29 ns); 20–45 ns is unlocated |
| abort-count basis | `aborted:`, trace counts, `-F0` control | **refuted**: exact counts; the non-abort difference is ≤ 6 ns |
| lafpc's retry path (no `int_stm_prepare` block for policy ≥ 4); can the switch build beat suicide? | lafpc c1 vs laf c1; suicide trace | **the switch build does not beat suicide** in any clean measurement. lafpc c1 ≈ laf c1 (its precheck replaces laf's prepare scan, at the same cost). The suicide build does no extra per-abort work: its rollback is a strict subset (copy and prepare segments of about 1 ns, the same lock release) |
| per-coroutine `-F` counting | txbench source, `aborted:` | **refuted**: one counter per coroutine, F·T aborts in every build |

## 7. Model correction? (ruling R27)

None was added. A term for effect (a) would have to be measured independently. One option is a
microbenchmark that resumes a coroutine whose working set of W bytes four other coroutines have
evicted, combined with the policy's measured rate of coroutine changes per decision (SWDBG: 0
for laf at 1 thread, 1 for lafpc). That presumes the mechanism is a cache refill, which is only
inferred here. It was not built, for four reasons:

- With no hardware counters, nothing here shows that a refill microbenchmark measures the same
  cost.
- If it is a refill, it depends on cache sizes and on memory layout. lafpc at cmax 5 varies ±10%
  in run time between processes of the same binary on the same CPU, so a microbenchmark would
  not predict it to ±25%.
- It would be machine-specific. EPYC 7R13 has a 32 KB L1D and a 512 KB L2, against 48 KB and 2 MB
  here.
- laf's R+W = 128 residual is not even located, so there is no measured term to add for it.

Fitting a term from the M4 data is forbidden. M4 therefore stays FAIL at the four points
above, and this document is the investigation the spec asks for.

## 8. What the data supports for the paper

- **The per-abort cost of switching, measured end to end at 1 thread**, is the clean Δ_meas or
  `d_abort` above. It is about 30–40 ns for tiny transactions (R+W ≤ 8) and about 60–190 ns at
  R+W = 32. At R+W = 128 it is about 220 ns when the same context resumes and about 730 ns when
  the policy rotates contexts. In units of the suicide retry it replaces (40 / 90 / 266 / 994 ns
  per abort at R+W = 2 / 8 / 32 / 128), switching costs 0.75× the retry at R+W = 2 and
  0.2–0.7× from R+W = 32 on. This is the R1.3 fine-grained-transaction answer.
- **The component decomposition** (M1 coroutine switch about 13.6 ns, decide 3–17 ns, `rand()`
  9 ns, M3 linear in the set size) predicts the same-coroutine path to within about 30%,
  except at R+W = 128 (+34%, partly unlocated). It does not include the extra cost of resuming a
  different coroutine. That cost is measured, but its mechanism (probably a cache refill) is
  inferred, and the paper should say so.
- **Kernel-level alternatives** (M1): `sched_yield` 114 ns, self-signal 843 ns and condvar
  ping-pong 2 481 ns, against 13.6 ns for a coroutine switch round trip.

## 9. For EPYC

- Run E5 and E6m4 on an idle machine. Check `top` for other busy processes (see the runbook).
- Also run `scripts/revision/m4_probe.py --runs 5`, the interleaved, controlled version above,
  so the paper's M4 numbers do not depend on block ordering.
- The parser now writes `spread_switch` and `spread_suicide` into `m4.csv`, and notes any block
  whose (max−min)/median exceeds 10%.
