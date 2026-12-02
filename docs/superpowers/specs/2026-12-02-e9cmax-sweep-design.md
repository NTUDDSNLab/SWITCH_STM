# E9cmax: does one extra coroutine help? Thread sweep at cmax 1 vs 2

Date: 2026-12-02, amended 2026-12-03. Status: approved in conversation, with the amendments "do
not rerun configurations that already have EPYC data" and "paper_raw_data holds the earlier EPYC
data; drop what it makes unnecessary". Amended again on 2026-12-03 after the final review of the
implementation: the run order (interleaved) and what `all` means for the parser and the plotter.

## Intent

Decide on EPYC whether transaction switching itself contributes to SwitchSTM's speedup, as
opposed to waiting. E6abl cannot answer this: it compares `switch_laf_CI` at cmax 1 (which has a
predicted-conflict wait loop in `stm_start`, policies < 4 only) with `switch_lafpc_CI` at cmax 5
(which has no wait loop and switches among five coroutines). Those are two mechanisms, not one
mechanism with and without switching.

For the precheck policies (4-6) the wait loop is compiled out. At cmax 1 `lafpc` prechecks its
only coroutine and resumes it either way, so it behaves like suicide plus the switch path. Going
from cmax 1 to cmax 2 adds exactly one thing: a second coroutine to switch to. `rndpc` at cmax 2
switches to the other coroutine on every abort.

## Goals

- A new phase `E9cmax` that runs on EPYC through `run_epyc.sh --only E9cmax`.
- Thread sweep 2, 4, 8, 16, 32, 64, 128 on the 10 STAMP benchmarks, 10 repetitions on EPYC
  (3 with the local profile, whose sweep stops at 32).
- One figure and one CSV: speedup against the thread count, one panel per benchmark.

## Non-goals

- No rerun of anything that already has EPYC data (amended 2026-12-03 after checking
  `paper_raw_data/`). E9cmax runs no suicide at all:
  - `paper_raw_data/raw_data/ec2_c6a.48xlarge/suicide_<N>.stm` is the paper's campaign on the
    same instance type (c6a.48xlarge) with the same benchmark commands: N = 1 to 128, 20
    repetitions, 18 to 20 of them complete per benchmark.
  - E6abl of the revision campaign has `switch_laf_CI` cmax 1 and `switch_lafpc_CI` cmax 5 at
    128 threads.
  - Neither data set has a precheck policy at cmax 1 or 2, so the three configurations below are
    all new.
- No cmax values above 2, no `laf_CI` cmax 1 at the lower thread counts.
- No change to tinySTM or STAMP.

## Runs

At every thread count: `switch_lafpc_CI` cmax 1, `switch_lafpc_CI` cmax 2, `switch_rndpc_CI`
cmax 2. EPYC total: 7 thread counts x 3 configurations x 10 benchmarks = 210 runs, x 10
repetitions = 2100.

Order (amended after the final review): the phase is interleaved. It runs in as many rounds as
repetitions; a round builds each of the three configurations and runs one repetition of all its
points. The other phases build a configuration once and run all its repetitions, which here
would put cmax 1 in the first third of a 5 h phase and cmax 2 in the second, so that any drift
of the machine would land on the one comparison the phase is for. Cost: 30 builds instead of 3,
about 11 s each on EPYC.

E9cmax is not part of the first campaign, so it is optional for the tools: `parse_revision.py
--exp all` includes it only where it has a results directory, and `plot_revision.py --fig all`
draws `e9_cmax` only when `runs.csv` has E9cmax rows. Named explicitly, both are required.

## Approaches

1. **A new phase in the existing registry (chosen).** `experiments.build('E9cmax', profile)`
   returns the runs; `rev_run.py`, the CONFIG check, `--resume`, the logs' `_cmax<N>` naming and
   `parse_revision.py` already handle per-run thread counts and cmax. Cost: the phase lists in
   `run_epyc.sh`, `parse_revision.py` and the tests each need the new name. `section8.py` stays
   as it is: it summarises the spec §8 validation, which E9cmax is not part of.
2. Extend E6abl with thread counts and cmax 2. Rejected: `rev_run.py --resume` would see E6abl
   as incomplete and the phase would mix 20-repetition and 10-repetition points.
3. Call `simulation.py -cmax 2 -threads_list ...` by hand. Rejected: no CONFIG check, no
   `summary.json`, no resume, and the parser would not know the planned runs.

## Baselines the figure reuses

The question is answered by the three new configurations alone: cmax 2 against cmax 1, measured
in the same phase. A baseline only sets the scale, and every point of a panel at one thread count
is divided by the same number, so the order of the lines never depends on it.

- **Default denominator:** the median time of `switch_lafpc_CI` cmax 1 at the same thread count
  (in-phase, no old data).
- **With `--suicide-logs DIR`:** the median suicide time from `DIR/suicide_<N>.stm`, legacy logs
  as `tables/generate_csv.py` reads them, at every thread count including 128. One source for all
  thread counts, so the lines have no step where the source would change.
- **Reference markers at the top thread count:** `switch_laf_CI` cmax 1 and `switch_lafpc_CI`
  cmax 5 from E6abl, taken from the E9cmax host when it has E6abl rows, else from the one other
  host that has them (a new EPYC instance has a new hostname); the note names the host. Several
  candidate hosts are an error asking for `--reuse-host`.

Risk to state with the result: the legacy suicide logs come from the paper's campaign, an older
commit with no CONFIG line or commit hash in the logs. At 128 threads their medians differ from
the revision campaign's suicide (E8, E6abl) by -21% to -30% on kmeans_high, -16% to -24% on
genome, -15% to -18% on vacation_high, and +9% to +60% on yada; the other six are within 10%
except bayes (+2% to +24%). Absolute speedups over suicide therefore carry that error; the cmax 2
against cmax 1 comparison does not.

## Figure `e9_cmax`

- One panel per benchmark, x = threads (log2), y = denominator median / median time.
- Lines: `lafpc_CI` cmax 1, `lafpc_CI` cmax 2, `rndpc_CI` cmax 2; hollow markers at the top
  thread count for the two reused E6abl configurations.
- `e9_cmax.csv` next to it: bench, threads, tag, n, median_s, speedup, vs_cmax1 (median time of
  `lafpc_CI` cmax 1 / median time, whatever the denominator of the figure).
- Medians of complete runs; failed runs are counted in the note. genome and ssca2 have a thread
  barrier, which disables switching: marked in their titles.
- A benchmark whose denominator has no time at any thread count keeps its panel, empty and
  saying so; the note counts the points left out and names such benchmarks. A thread count
  without a point is a gap in the line.

## Left to the builder

Colours and marker shapes; the wording of the runbook paragraph; test structure.
