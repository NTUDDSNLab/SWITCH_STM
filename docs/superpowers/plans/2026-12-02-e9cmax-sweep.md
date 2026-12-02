# E9cmax Thread Sweep Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add the phase `E9cmax` (lafpc at cmax 1 and 2, rndpc at cmax 2, threads 2-128) to the revision runner, plus the figure `e9_cmax`, so EPYC can show whether one extra coroutine helps.

**Architecture:** `E9cmax` is one more entry in `scripts/revision/experiments.py`; `rev_run.py`, `run_epyc.sh` and `tables/parse_revision.py` pick it up through the registry lists. The phase runs no suicide: the figure divides by the in-phase cmax 1 control, or by the paper campaign's legacy suicide logs when given `--suicide-logs`, and takes two reference configurations at the top thread count from E6abl.

**Tech Stack:** Python 3 (unittest, pandas, matplotlib), bash.

**Spec:** `docs/superpowers/specs/2026-12-02-e9cmax-sweep-design.md`

## Global Constraints

- No change under `tinySTM/` or `stamp-master/`.
- Thread sweep: `[2, 4, 8, 16, 32, 64, 128]`, cut at the profile's thread count T (128 epyc, 32 local).
- New configurations, at every thread count: `('switch_lafpc_CI', 1)`, `('switch_lafpc_CI', 2)`, `('switch_rndpc_CI', 2)`.
- `suicide` is not run (amended 2026-12-03): legacy logs `paper_raw_data/raw_data/ec2_c6a.48xlarge/suicide_<N>.stm` cover every thread count.
- Repetitions: 10 on EPYC, 3 local. EPYC total: 7 x 3 x 10 benchmarks = 210 runs x 10.
- Reused at T, from experiment `E6abl`: tags `switch_laf_CI_cmax1`, `switch_lafpc_CI`.
- Speedups in the figure are denominator median / median time, complete runs only. Denominator: `switch_lafpc_CI_cmax1` at the same thread count by default, legacy suicide with `--suicide-logs DIR`.
- Test command for every task: `python3 -m unittest discover -s tests/revision -t .` (200 tests pass before this plan).
- Commits go on the current branch `revision/parco-experiments`; no push.

## Review Focus

1. **New EPYC instance, new hostname.** E9cmax rows are under one host, E6abl rows under another. Expected: the figure still draws the reference markers and its note names the host they came from. (Task 2 test.)
2. **E6abl rows on two other hosts** (Skysail and the old EPYC host both extracted). Expected: an error naming `--reuse-host`, not a silent pick. (Task 2 test.)
3. **A benchmark with no denominator at some thread count** (no complete cmax 1 run, or a legacy suicide log without that benchmark). Expected: that point is left out and the panel still draws. (Task 2 test.)
4. **`run_epyc.sh` with no `--only`.** Expected: E9cmax runs last, after the existing phases; `--resume` skips phases that are complete. (Task 1 test on the phase order.)
5. **`plot_revision.py --threads N`.** The sweep needs several thread counts. Expected: a NoData error that says so, not a one-point plot. (Task 2 test.)
6. **`--suicide-logs` pointing at a directory without `suicide_<N>.stm`.** Expected: a NoData error naming the directory. (Task 2 test.)

---

### Task 1: Register the phase

**Files:**
- Modify: `scripts/revision/experiments.py` (constants near line 77, `RUNS`, `EXPERIMENTS`, `EPYC_PHASES`, `build`, module docstring)
- Modify: `scripts/revision/run_epyc.sh` (`PHASES=` line and the phase list in the header comment)
- Modify: `tables/parse_revision.py:70` (`EXP_EXTRA`)
- Modify: `tests/revision/fixtures/make_fixtures.py`, then regenerate `tests/revision/fixtures/tree/`
- Test: `tests/revision/test_runner.py`

**Interfaces:**
- Produces: `ex.E9_THREADS = [2, 4, 8, 16, 32, 64, 128]`, `ex.E9_NEW = [('switch_lafpc_CI', 1), ('switch_lafpc_CI', 2), ('switch_rndpc_CI', 2)]`, `ex.build('E9cmax', profile)`, `ex.RUNS['E9cmax'] == 10`. Log tags in `runs.csv`: `suicide`, `switch_lafpc_CI_cmax1`, `switch_lafpc_CI_cmax2`, `switch_rndpc_CI_cmax2`.
- Produces: fixture rows for `E9cmax` on the fixture host: intruder and genome, 2 runs, threads 16 and 32, the three tags at both.

- [ ] **Step 1: Write the failing tests** in `tests/revision/test_runner.py`

```python
def test_e9cmax_matches_spec(self):
    runs = ex.build('E9cmax', 'epyc')
    new = {('switch_lafpc_CI', 1), ('switch_lafpc_CI', 2), ('switch_rndpc_CI', 2)}
    self.assertEqual(len(runs), 7 * 3 * 10)
    self.assertEqual({r.threads for r in runs}, {2, 4, 8, 16, 32, 64, 128})
    self.assertEqual({r.bench for r in runs}, set(ex.STAMP10))
    for t in (2, 4, 8, 16, 32, 64, 128):
        self.assertEqual({(r.label, r.cmax) for r in runs if r.threads == t}, new)
    self.assertEqual({r.tag for r in runs}, {'switch_lafpc_CI_cmax1', 'switch_lafpc_CI_cmax2',
                                             'switch_rndpc_CI_cmax2'})
    self.assertTrue(all(not r.extra and not r.pinned for r in runs))
    self.assertEqual({r.threads for r in ex.build('E9cmax', 'local')}, {2, 4, 8, 16, 32})
    self.assertEqual(ex.runs_required('E9cmax', 'epyc'), 10)
    self.assertEqual(ex.runs_required('E9cmax', 'local'), 3)
```

Update the existing tests: `test_runs_and_threads_per_profile` (add `'E9cmax': 10`), `test_cmax_default_everywhere_except_ablation` (E9cmax may carry the three `E9_NEW` pairs), `test_phase_order` (`E9cmax` last in both the list and the `PHASES=(...)` string).

- [ ] **Step 2: Run** `python3 -m unittest tests.revision.test_runner -v 2>&1 | tail -20`. Expected: the new test fails with `unknown experiment 'E9cmax'`.

- [ ] **Step 3: Implement** the registry entry, `RUNS`, `EXPERIMENTS`, `EPYC_PHASES`, `PHASES=` in `run_epyc.sh`, `EXP_EXTRA['E9cmax'] = ()`, and one docstring line in `experiments.py` saying why the phase runs no suicide.

- [ ] **Step 4: Extend the fixture.** In `make_fixtures.py` add an `E9cmax` block after E6abl, following its pattern (`T.meta('E9cmax', 2)`, `T.run(...)` with `cmax=`), with the rows the Interfaces block lists and intruder times that make cmax 2 faster than cmax 1 at both thread counts. Regenerate: `python3 tests/revision/fixtures/make_fixtures.py`.

- [ ] **Step 5: Run the full suite.** Expected: all pass except `PlotTest.test_all_figures` is unaffected (the figure does not exist yet); fix any fixture-count assertion the new rows change.

- [ ] **Step 6: Dry run.** `python3 scripts/revision/rev_run.py E9cmax --profile epyc --dry-run | grep -c 'stm$\|\.stm'` and read the output: 210 distinct commands, 3 builds.

- [ ] **Step 7: Commit** (`git add` the files above plus the spec and this plan): `E9cmax: thread sweep of lafpc/rndpc at cmax 1 and 2`.

### Task 2: Figure `e9_cmax`

**Files:**
- Modify: `tables/generate_csv.py` (extract the per-block parsing of `parse_log_files` into a function; output unchanged)
- Modify: `plot/plot_revision.py` (`FIGURES`, `FUNCS`, `Data`, `main`, new functions after `e6_ablation`)
- Test: `tests/revision/test_parse_revision.py` (`PlotTest`)

**Interfaces:**
- Consumes: the `runs.csv` tags from Task 1.
- Produces:
  - `generate_csv.parse_blocks(content) -> list[dict]` with keys `benchmark, time, commits, aborts, rss`, one per `Executing:` block of a known benchmark that has a time line; `parse_log_files` uses it.
  - In `plot_revision.py`: `E9_CONTROL = 'switch_lafpc_CI_cmax1'`, `E9_REUSE_EXP = 'E6abl'`, `E9_REUSE_TAGS = ['switch_laf_CI_cmax1', 'switch_lafpc_CI']`.
  - `Data.raw(name) -> DataFrame`: the CSV without the `--host` and `--threads` filters.
  - `legacy_suicide(log_dir) -> DataFrame[bench, threads, time_s]`, one row per complete block of `log_dir/suicide_<N>.stm`; `NoData` naming the directory when it has no such file.
  - `e9_reused(all_runs, host, top, reuse_host=None) -> (DataFrame, str)`: complete `E9_REUSE_EXP` rows at `top` threads with a tag in `E9_REUSE_TAGS`, and the host they came from. Order of choice: `reuse_host` if given; else `host` if it has such rows; else the single other host that has them. No rows: an empty frame and `''`. Several candidate hosts: `NoData` whose message contains `--reuse-host`.
  - `e9_speedups(sweep, reused, baseline) -> DataFrame` with columns `tag, bench, threads, n, median_s, speedup, vs_cmax1, reused`. `baseline` has columns `bench, threads, time_s`; a point's denominator is the median of its rows at the same benchmark and thread count, and a point without one is dropped. `vs_cmax1` is the `E9_CONTROL` median of `sweep` at that point divided by the point's median (NaN without one).
  - `e9_cmax(D, out) -> [paths]`, registered as `'e9_cmax'`, also writes `e9_cmax.csv`; CLI options `--reuse-host H` and `--suicide-logs DIR`.

- [ ] **Step 1: Write the failing tests** in `PlotTest`

```python
def _e9(self):
    runs = pd.read_csv(os.path.join(self.csv, 'runs.csv'))
    runs['ok'] = runs['ok'].astype(str) == 'True'
    sweep = runs[(runs['exp'] == 'E9cmax') & runs['ok']]
    return runs, sweep, sweep[sweep['tag'] == self.pl.E9_CONTROL][['bench', 'threads', 'time_s']]

def test_e9_speedups(self):
    runs, sweep, control = self._e9()
    host = sweep['host'].iloc[0]
    reused, src = self.pl.e9_reused(runs, host, 32)
    self.assertEqual(src, host)
    self.assertEqual(set(reused['tag']), set(self.pl.E9_REUSE_TAGS))
    med = lambda df, tag, t: df[(df['tag'] == tag) & (df['bench'] == 'intruder')
                                & (df['threads'] == t)]['time_s'].median()
    sp = self.pl.e9_speedups(sweep, reused, control).set_index(['tag', 'bench', 'threads'])
    for t in (16, 32):
        want = med(sweep, 'switch_lafpc_CI_cmax1', t) / med(sweep, 'switch_lafpc_CI_cmax2', t)
        self.assertAlmostEqual(sp.loc[('switch_lafpc_CI_cmax2', 'intruder', t), 'speedup'], want)
        self.assertAlmostEqual(sp.loc[('switch_lafpc_CI_cmax1', 'intruder', t), 'speedup'], 1.0)
    self.assertTrue(sp.loc[('switch_laf_CI_cmax1', 'intruder', 32), 'reused'])
    self.assertFalse(sp.loc[('switch_lafpc_CI_cmax2', 'intruder', 32), 'reused'])
    # another denominator rescales speedup and leaves vs_cmax1 alone
    base = pd.DataFrame({'bench': ['intruder'] * 2, 'threads': [16, 16], 'time_s': [10.0, 30.0]})
    sp2 = self.pl.e9_speedups(sweep, reused, base).set_index(['tag', 'bench', 'threads'])
    key = ('switch_lafpc_CI_cmax2', 'intruder', 16)
    self.assertAlmostEqual(sp2.loc[key, 'speedup'], 20.0 / med(sweep, 'switch_lafpc_CI_cmax2', 16))
    self.assertAlmostEqual(sp2.loc[key, 'vs_cmax1'], sp.loc[key, 'vs_cmax1'])
    self.assertEqual(set(sp2.index.get_level_values('bench')), {'intruder'})   # genome: no denominator
    self.assertEqual(set(sp2.index.get_level_values('threads')), {16})

def test_e9_reuses_another_host(self):
    runs, _, _ = self._e9()
    runs.loc[runs['exp'] == 'E9cmax', 'host'] = 'newhost'
    reused, src = self.pl.e9_reused(runs, 'newhost', 32)
    self.assertNotEqual(src, 'newhost')
    self.assertFalse(reused.empty)
    extra = runs[runs['exp'] == 'E6abl'].copy()
    extra['host'] = 'third'
    both = pd.concat([runs, extra])
    with self.assertRaisesRegex(self.pl.NoData, '--reuse-host'):
        self.pl.e9_reused(both, 'newhost', 32)
    self.assertEqual(self.pl.e9_reused(both, 'newhost', 32, 'third')[1], 'third')
    self.assertEqual(self.pl.e9_reused(runs[runs['exp'] == 'E9cmax'], 'newhost', 32)[1], '')

def test_e9_legacy_suicide(self):
    d = os.path.join(self.tmp, 'legacy')
    os.makedirs(d)
    block = ('Executing: ./intruder/intruder -a10 -l128 -n262144 -s1 -t 16\n'
             'Elapsed time    = {} seconds\ncommitted:1, aborted:2 \n')
    with open(os.path.join(d, 'suicide_16.stm'), 'w') as f:
        f.write(block.format('8.000000') + block.format('10.000000')
                + 'Executing: ./intruder/intruder -a10 -l128 -n262144 -s1 -t 16\nSegmentation fault\n')
    with open(os.path.join(d, 'switch_laf_16.stm'), 'w') as f:
        f.write(block.format('1.000000'))
    leg = self.pl.legacy_suicide(d)
    self.assertEqual(sorted(leg['time_s']), [8.0, 10.0])
    self.assertEqual(set(zip(leg['bench'], leg['threads'])), {('intruder', 16)})
    with self.assertRaisesRegex(self.pl.NoData, 'nothing_here'):
        self.pl.legacy_suicide(os.path.join(self.tmp, 'nothing_here'))

def test_e9_cli(self):
    out = os.path.join(self.tmp, 'fig_e9')
    run = lambda *a: subprocess.run([sys.executable, PLOTTER, self.csv, '--fig', 'e9_cmax',
                                     '--out', out, *a], capture_output=True, text=True)
    p = run()
    self.assertEqual(p.returncode, 0, p.stderr)
    table = pd.read_csv(os.path.join(out, 'e9_cmax.csv'))
    self.assertEqual(list(table.columns), ['bench', 'threads', 'tag', 'n', 'median_s', 'speedup',
                                           'vs_cmax1', 'reused'])
    self.assertEqual(set(table['threads']), {16, 32})
    p = run('--threads', '16')
    self.assertEqual(p.returncode, 2)
    self.assertIn('several thread counts', p.stderr)
    p = run('--suicide-logs', os.path.join(self.tmp, 'nothing_here'))
    self.assertEqual(p.returncode, 2)
    self.assertIn('nothing_here', p.stderr)
```

`test_all_figures` already covers that `e9_cmax.png` and `.pdf` are written once the name is in `FIGURES`.

- [ ] **Step 2: Run** `python3 -m unittest tests.revision.test_parse_revision.PlotTest -v 2>&1 | tail -20`. Expected: the new tests fail with `AttributeError: ... E9_CONTROL`.

- [ ] **Step 3: Implement** the Interfaces block. `plot_revision.py` loads `tables/generate_csv.py` by path inside `legacy_suicide` (a plain `import tables` can resolve to PyTables). Figure layout: one panel per benchmark in `BENCH_ORDER` (2 x 5), x = threads on a log2 axis with the thread counts as tick labels, a line per swept tag, hollow markers at the top thread count for the reused tags, a horizontal line at 1.0. `genome` and `ssca2` titles end in `(barrier: no switching)`. The y label names the denominator. The note states: medians of complete runs; the denominator and, for legacy suicide, the directory and that it is the paper campaign's data (another commit and session, so levels are approximate and the comparison between lines is not affected); the host of the reused markers; the number of failed runs if any. With fewer than two thread counts in the sweep, raise `NoData('e9_cmax needs runs at several thread counts; do not pass --threads')`.

- [ ] **Step 4: Run the full suite.** Expected: all pass, `tests/revision/test_simulation_names.py` and `test_runner.py` (which use `generate_csv`) included.

- [ ] **Step 5: Look at the figure.** Parse the fixture tree (`--exp E9cmax E6abl`) into a temporary directory, draw `--fig e9_cmax` once without and once with `--suicide-logs paper_raw_data/raw_data/ec2_c6a.48xlarge`, open both PNGs and check labels do not overlap and the reused markers are distinguishable.

- [ ] **Step 6: Commit:** `E9cmax figure: speedup against the thread count`.

### Task 3: Runbook

**Files:**
- Modify: `docs/revision/EPYC-RUNBOOK.md` (§4 table, §5 phase order, §8 figure list, one new subsection)

- [ ] **Step 1: Write the subsection "E9cmax on its own"** with: what it measures in two sentences; the command `scripts/revision/run_epyc.sh --only E9cmax` inside the screen session §5 already describes; 2100 runs and 3 builds; the estimate from Step 2; that E9cmax runs no suicide, so the figure's suicide scale needs `--suicide-logs paper_raw_data/raw_data/ec2_c6a.48xlarge` (the paper campaign's logs, not in git) and is approximate, with the measured differences from the spec; that the two reference markers need the old `results/revision/E6abl/<host>/` where the figure is drawn, and on a new instance the figure says which host they came from (`--reuse-host` if there are several); the parse and plot commands (`--exp E9cmax E6abl`, `--fig e9_cmax`).

- [ ] **Step 2: Estimate.** `python3 scripts/revision/rev_run.py E9cmax --profile epyc --estimate`; copy the figure into §4's table, or `unknown` plus the reasoning from the spec (E6abl averaged 7.5 s per run at 128 threads) if the local data cannot give one.

- [ ] **Step 3: Check** `scripts/revision/run_epyc.sh --dry-run --only E9cmax | tail -5` exits 0, and the full suite passes.

- [ ] **Step 4: Commit:** `Runbook: E9cmax`.
