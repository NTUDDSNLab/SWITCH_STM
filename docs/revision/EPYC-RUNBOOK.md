# EPYC runbook: PARCO revision experiments (128 threads)

This runbook produces the paper's numbers on the EPYC 7R13, the paper's platform. Everything
below was validated first on the i9-14900 at 32 threads (`docs/revision/2026-12-local-validation.md`).
The design is in `docs/superpowers/specs/2026-11-30-parco-revision-experiments-design.md`.

Run commands from the SwitchSTM checkout unless a step says otherwise. `<host>` is the EPYC
machine's `hostname`. Every result goes to `results/revision/<experiment>/<host>/`. That
directory is git-ignored, so never commit it.

## 0. Before you leave this machine

Both revision branches exist only locally, so push them first:

    cd ~/PunchShadow/SWITCH_STM && git push origin revision/parco-experiments
    cd ~/PunchShadow/stmMCATS   && git push origin revision/parco-experiments

## 1. Set up the EPYC machine

Clone both repositories side by side. SwitchSTM uses `--recurse-submodules` for libaco.

    mkdir -p ~/parco && cd ~/parco
    git clone --recurse-submodules -b revision/parco-experiments https://github.com/NTUDDSNLab/SWITCH_STM.git
    git clone --recurse-submodules -b revision/parco-experiments https://github.com/PunchShadow/stmMCATS.git
    cd SWITCH_STM
    git submodule update --init --recursive        # tinySTM/libaco
    ln -s ../stmMCATS MCATS                         # the runner finds MCATS through this symlink
    git log -1 --format='%H %s'; git -C ../stmMCATS log -1 --format='%H %s'

Software:

    pip install psutil matplotlib pandas
    cc --version; gcc --version; g++ --version   # see "Compiler" below
    which taskset lscpu  # util-linux; E5 and E6m4 pin to one CPU
    nproc                # must print 128 (the runner refuses more threads than CPUs)
    cat /sys/devices/system/clocksource/clocksource0/current_clocksource   # expect tsc
    uptime; top -b -n1 | head -15   # the machine must be otherwise idle

The experiments time 128 threads on 128 hardware threads, so a single foreign busy process puts
one benchmark thread on a shared core. The local validation ran next to another user's
process, which used 100% of one core for its whole duration, and it shows in the noise. Run on
an idle machine. With a `tsc` clocksource, `clock_gettime` is a vDSO call (about 10 ns), which
keeps the latency profile's per-transaction hook cost at the measured 25-30 ns. Any other
clocksource makes `STM_LATENCY_PROFILE` (E3) much more intrusive, so check it first.

**Compiler.** The paper's numbers were built with gcc-12; the local validation used gcc 11.4.
Three program names take part in a build: `cc` builds libstm and the microbenchmarks (make's
builtin `CC`), `gcc` compiles STAMP and `g++` links it (`stamp-master/common/Defines.common.mk`
sets both, for stmMCATS too). To build everything with gcc-12, put it first in `PATH` under
all three names:

    mkdir -p ~/parco/toolchain
    for n in cc gcc; do ln -sf "$(command -v gcc-12)" ~/parco/toolchain/$n; done
    ln -sf "$(command -v g++-12)" ~/parco/toolchain/g++
    export PATH=~/parco/toolchain:$PATH          # in every shell that runs a phase or starts screen
    cc --version; gcc --version; g++ --version   # all three must print 12.x

Do not set `CC`: it reaches libstm and the microbenchmarks but not STAMP, so it gives a build
made by two compilers. The runner refuses to start when `CC`, `CFLAGS`, `CPPFLAGS` or `DEFINES`
is set in the environment, and when `cc` and `gcc` are different compilers. A `g++` that differs
from `gcc` only links, so the runner prints a note and goes on. Every `meta.json` stores the
three `--version` outputs (keys `cc`, `gcc`, `g++`), and the paper should name the compiler
that built the data.

The STAMP inputs (`stamp-master/*/inputs`, `stmMCATS/stamp/*/inputs`) are tracked in git, so
nothing has to be generated. Before each phase, `rev_run.py` checks that every `-i` input file
exists.

## 2. Pre-flight checks (about 5 minutes)

    python3 -m unittest discover tests/revision          # the last line is OK
    make -C tests/switcher check && make -C tests/lat check && make -C tests/tput check
    scripts/revision/check_old_policies_unchanged.sh      # spec §8.2: PASS (baseline: origin/master
                                                          # in this clone, which has no local master)
    git status --short                                    # the three config files must be clean

The three config files are `tinySTM/Makefile`, `stamp-master/common/Makefile.stm` and
`tinySTM/include/param.h`. The runner restores them with `git checkout` before every build and
at the end of every phase. If an interrupted run leaves them modified, the runner saves their
diff in the phase directory as `config_diff_before_restore.patch` and then restores them.

## 3. Calibrate the long inputs (before E7)

E7 compares MCATS, suicide and laf_CI on long inputs. The rule (spec §6 E7, rulings R14/R15) is
that **suicide at 128 threads must run at least 60 s** on a long input. Check it on EPYC
**before starting `run_epyc.sh`**. E7 is its third phase, and a commit made after the campaign
has started forces `--resume-across-commits`.

**Done on 2026-12-01** for the values now in `scripts/revision/inputs.py` (its docstring has
every number), one run each at 128 threads:

| long input | suicide | MCATS | laf_CI |
|---|---|---|---|
| intruder `-n1048576` | about 110 s (half of a measured 216–224 s) | about 100 s | about 47 s |
| vacation_high `-t33554432` | 63.8 s | 201.3 s | 35.7 s |
| genome `-g131072 -n268435456` | 44.0 s | 185.7 s | 45.8 s |

genome is below 60 s on purpose. MCATS is 4.2× slower than suicide there and the ratio grows
with the input (2.7× at the first value), so an input that gives suicide 60 s puts MCATS near
or past 300 s of the 600 s timeout. It is sized by MCATS's own time, which is the time MCATS
has to calibrate, and the paper must say so. The rest of this section is the procedure, for a
later recalibration.

    python3 scripts/revision/rev_run.py E7 --profile epyc --runs 1 \
        --bench "intruder_long vacation_high_long genome_long" --out-root results/revision/_calib
    grep -H -E 'Elapsed time|^Time|Time =' results/revision/_calib/E7/$(hostname)/*_128.stm

This step makes 9 runs: MCATS, suicide and laf_CI, once per long input. Expect up to about
30 minutes. Read the benchmark's own time line in `suicide_128.stm`:

- intruder prints `Elapsed time`;
- vacation prints `Time =`;
- genome prints `Time =`.

If a suicide time is below 60 s, scale that benchmark's input in
`scripts/revision/inputs.py` (`LONG_INPUTS`) by about `60 / t`, with margin:

- intruder: `-n` (number of flows); the time is about linear in it;
- vacation_high: `-t` (number of transactions); the time grows faster than `-t` (about 3× per
  doubling, then more), and MCATS's faster still;
- genome: `-g` (gene length). One doubling gives 4–8×, so change it in small steps. `-n`
  (segments) hardly matters once n >> g, and it costs memory (22 GB at `-n268435456`).

Keep MCATS in mind as well. Its time is also in `_calib`. Every run has a 600 s timeout, and
MCATS's long-input times vary widely between runs. Locally, at 32 threads, MCATS genome_long took
133 s in one run and **timed out at 600 s** in the next, in an abort storm. vacation_high_long
took 77–107 s. So keep each MCATS long run under about 300 s in the calibration, and expect
some MCATS long-input timeouts. The runner records them, and `--resume` retries the shortfall.
Then commit, and repeat into a fresh `--out-root` until the times fit. The test fixtures hold
the intruder long input, so regenerate them after changing it:

    python3 tests/revision/fixtures/make_fixtures.py     # only after changing intruder
    python3 -m unittest discover tests/revision 2>&1 | tail -3
    git commit -am "Calibrate LONG_INPUTS on EPYC (suicide@128 >= 60 s)"
    python3 scripts/revision/rev_run.py E7 --profile epyc --runs 1 \
        --bench "intruder_long vacation_high_long genome_long" --out-root results/revision/_calib2

Also update the docstring of `inputs.py` with the EPYC times. `_calib*` is not an experiment
directory, so the parser and the estimate ignore it. To see whether MCATS tuned and settled in
a calibration run, parse that directory before changing `inputs.py` (the parser knows only the
current long inputs):

    python3 tables/parse_revision.py results/revision/_calib --exp E7 --host $(hostname) \
        --out results/revision/_calib/_csv       # runs.csv: settle_s, tuning_cycles

## 4. Dry run and time estimate

    scripts/revision/run_epyc.sh --dry-run | tee epyc_dryrun.txt
    head -15 epyc_dryrun.txt

The dry run prints the estimated wall time of each phase, then the full command list of every
phase, and runs nothing. The estimate is the median **local** wall time of each run, ×1.0, plus
60 s per rebuild. A local 32-thread time stands in for 128 threads, so treat it as an order of
magnitude.

On EPYC, the dry run also prints `WARNING: a real run would refuse to start` only if something
is really wrong. On the i9 it prints that warning because 128 threads exceeds 32 CPUs.

The local dry run on 2026-12-01 printed this, using local 32-thread wall times as stand-ins for
128 threads:

| phase | runs × reps | executions | rebuilds | estimate |
|---|---|---|---|---|
| E8 | 50 × 20 | 1000 | 5 | 1.3 h |
| E1 | 140 × 20 | 2800 | 14 | 3.3 h |
| E7 | 69 × 10 | 690 | 3 | 2.4 h (about 4 h, see below) |
| E3 | 70 × 5 | 350 | 7 | 0.5 h |
| E4 | 35 × 5 | 175 | 7 | 0.3 h |
| E2 | 26 × 5 | 130 | 6 | 0.2 h |
| E5 | 1 | 1 | 1 | < 0.1 h |
| E6abl | 40 × 20 | 800 | 4 | 1.0 h |
| E6m4 | 15 × 5 | 75 | 3 | 0.1 h |
| E6m6 | 225 × 5 | 1125 | 5 | ≥ 0.4 h (about 1 h) |
| **total** | | | | **≥ 9.5 h, about 12 h** |
| E9cmax (added 2026-12-03) | 210 × 10 | 2100 | 30 | no local data; about 5 h, allow 7 (§10) |

- The total is the ten phases of the first campaign. E9cmax comes on top of it.
- E6m6 is shown as a lower bound because the local run used the reduced grid. 135 of its 225
  EPYC points have no local data. Locally a txbench point took about 2.8 s per run, which puts
  the full phase near 1 h.
- E7 runs 10 repetitions, not the 20 of the other timing phases (author's decision of
  2026-12-01, to limit the machine cost). Its estimate is low: from the EPYC calibration, the
  nine long-input runs alone take about 13 minutes per repetition, so expect about 4 h.
- E7's MCATS runs at 1–16 threads take seconds to minutes each, and some of them hit the 600 s
  timeout locally (bayes at 8 threads, genome_long).
- The 128-thread times on EPYC will differ. Use the per-phase start/end lines in `epyc.log` to
  re-estimate after E8 and E1.

If EPYC time is short, cut repetitions per phase, never per configuration. For example:

    python3 scripts/revision/rev_run.py E1 --profile epyc --runs 10

`meta.json` records `runs_required`, and the parser's `complete` check uses it.

## 5. Run

    screen -dmS parco bash -c 'scripts/revision/run_epyc.sh > epyc.log 2>&1'
    screen -ls                             # "parco" is listed while the campaign runs
    tail -f epyc.log                       # phase start/end lines with timestamps

The campaign runs in a detached `screen` session, so it survives a closed SSH connection. The
session inherits the environment of the shell that starts it, so set `PATH` for the toolchain
first (step 1). `screen -r parco` attaches to it (it shows nothing, the output is in
`epyc.log`; detach with Ctrl-A D, and Ctrl-C there interrupts the campaign). The session ends
when the script exits, so afterwards `screen -ls` no longer lists it; the last lines of
`epyc.log` say how each phase ended.

The phase order is E8 E1 E7 E3 E4 E2 E5 E6abl E6m4 E6m6 E9cmax. E8, the main table with
`experiments.NEW_DEFAULT`, runs first. E9cmax was added after the first campaign; to run it
alone, see §10. One more phase, NORW (the thread sweep without the random wait, §12), is not in
that list: it runs only when `--only` names it. With `--shutdown` the instance powers itself off
when the campaign ends, so that it does not bill while idle; read §11 before using it. To follow
progress inside a phase:

    tail -3 results/revision/E1/$(hostname)/runs.jsonl
    python3 -c "import json;print(json.load(open('results/revision/E1/$(hostname)/summary.json'))['totals'])"

Exit codes of a phase:

- **0**: complete.
- **3**: some runs failed (crash or timeout). The script goes on, and the failures are in
  `summary.json` and `runs.jsonl`.
- **2**: refused.
- **4**: aborted on a build failure or a CONFIG mismatch. The offending block is in
  `rejected/`.
- **130**: interrupted.

The script stops on 2, 4 and 130.

Some failures are expected. MCATS yada crashes in about 6% of runs (SIGSEGV in MCATS's own
`stm_load`, ruling R24), and the parser reports the rate.

MCATS (E4, E7) runs every benchmark with stmMCATS's own per-benchmark conf, as its
`run_experiments.py` does (ruling R30): before each run the runner copies
`MCATS/stamp/<app>/mcats_conf.txt` into the run directory, or the root conf
(`mcats_run.MCATS_CONF`) when the app has none. Today that is `TX_PER_CYCLE=10` for bayes and
labyrinth and `TX_PER_CYCLE=1000` for every other benchmark, the long inputs included
(intruder, vacation and genome use their app folder's conf); `INITIAL_MAX_ADMITTED_TX=8`
everywhere. The CONFIG check expects exactly these values, and `meta.json` (`mcats_conf`) and
every MCATS record in `runs.jsonl` store them.

E5 and E6m4 pin to one CPU, the first of the max-MAXMHZ group of `lscpu -e`
(`scripts/revision/cpusel.py`). On EPYC every core has the same MAXMHZ, so that is CPU 0. Keep
the machine otherwise idle while they run.

If another process might be busy on that core's SMT sibling, pin both phases elsewhere. The
override must be the same for E5 and E6m4, because §8.9 compares them:

    REV_PIN_CPU=<cpu> REV_PIN_CPU2=<another core> scripts/revision/run_epyc.sh --only E5,E6m4

A busy sibling slows a pinned run by about 1.5×, which was measured locally. `meta.json`
records `pin_cpu` and `pin_override`.

**Optional, after E6m4: the controlled M4 decomposition (about 15 minutes).** The E6m4 phase
runs the configurations one after another. `m4_probe.py` measures the same txbench forced-abort
points interleaved, pinned, with an `-F0` control and cmax 1 next to cmax 5. That separates the
cost of the switch path from the cost of switching to a *different* coroutine
(`docs/revision/2026-12-m4-investigation.md`):

    python3 scripts/revision/m4_probe.py --runs 5        # -> results/revision/_m4probe/<host>/probe.csv

**Optional: the in-situ cost of a coroutine switch (E10swc, about 50 minutes).** E5 and E6m4
measure a switch on one pinned thread. This measures it inside kmeans_high, kmeans_low and
intruder at 8, 32, 64 and 128 threads, for `switch_rndpc_CI` and `switch_lafpc_CI` with cmax 2, with time stamps on
the switch path only (`SWITCH_STM_COST_PROFILE`; design in
`docs/superpowers/specs/2026-12-13-switch-cost-epyc-design.md`). It needs a checkout with no
uncommitted change in the STM sources, at a commit that has the flag.

First check the instrumentation on this machine against known answers (about 2 minutes): the
forced-abort txbench runs have a known number of yields, and the microbenchmark of step 5 gives
the reference times. It should end in `PASS`. A problem about a count (yields, dropped
switches, prechecks) is a defect: do not run the measurement. If the only problems are times
outside a factor of two of the microbenchmark, the counts are right and the measurement can run;
keep the printed table with the results.

    python3 scripts/revision/m4_probe.py --runs 3 --rw "8 128" --fails "3" \
        --variants "switch_lafpc_CI:1+SWC switch_lafpc_CI:2+SWC" --out results/revision/_swccheck/$(hostname)
    python3 scripts/revision/swcost_check.py results/revision/_swccheck/$(hostname) \
        --mb results/revision/E5/$(hostname)/mb.csv

Then the measurement, one invocation per thread count (each builds the uninstrumented and the
instrumented variant of both policies once and alternates the runs of the four), and one table
of all four thread counts. The check above uses lafpc only: it tests the instrumentation, which
is the same code for both policies.

    for t in 8 32 64 128; do
      python3 scripts/revision/perturbation.py --runs 10 --threads $t --cmax 2 \
          --labels "switch_rndpc_CI switch_lafpc_CI" --flags SWC --bench "kmeans_high kmeans_low intruder" \
          --out results/revision/E10swc/$(hostname)/t$t
    done
    cd results/revision/E10swc/$(hostname) && { head -1 t8/swcost.csv; tail -q -n +2 t*/swcost.csv; } > swcost.csv

`perturbation.py` is not a phase of `run_epyc.sh`, so `--shutdown` (§11) does not cover it: after
the loop above the instance stays up and bills. To leave the measurement unattended, start this
instead of the two commands above, in the shell that has the toolchain on `PATH`:

    sudo -n true && screen -dmS e10swc bash -c '{
      for t in 8 32 64 128; do
        python3 scripts/revision/perturbation.py --runs 10 --threads $t --cmax 2 \
            --labels "switch_rndpc_CI switch_lafpc_CI" --flags SWC --bench "kmeans_high kmeans_low intruder" \
            --out results/revision/E10swc/$(hostname)/t$t
        [ $? = 130 ] && exit 130          # interrupted: someone is there, no power-off
      done
      (cd results/revision/E10swc/$(hostname) && { head -1 t8/swcost.csv; tail -q -n +2 t*/swcost.csv; } > swcost.csv)
      tar czf parco-e10swc.tgz results/revision/E10swc/$(hostname) results/revision/_swccheck/$(hostname)
      sync; sudo -n shutdown -h +5
    } > epyc_e10swc.log 2>&1'
    tail -f epyc_e10swc.log                # stay until the first build and runs show

It runs the four thread counts in a detached `screen` session, writes the table and
`parco-e10swc.tgz`, and powers the instance off 5 minutes later.

- The power-off comes whatever the outcome, also when every invocation is refused in the first
  seconds (results already there, a modified checkout, the wrong compiler). So watch the log
  until the first runs show; `sudo shutdown -c` keeps the machine up.
- No power-off after an interruption (Ctrl-C in the session, `kill` of `perturbation.py`), nor
  when `sudo` asks for a password: then `sudo -n true` fails and nothing starts.
- It has none of the checks of `run_epyc.sh --shutdown`. Use it only on the EC2 instance, and
  check first that the instance's shutdown behavior is "stop" (§11).

Each `t<threads>/` holds `swcost.csv`, `perturbation.csv` (program time with the instrumentation
/ without), `runs.jsonl` and `logs/`. One row per policy (`label`), benchmark
and thread count. The columns of `swcost.csv`, medians over the 10 runs, each column on its own (the cost of reading
the clock is subtracted with one value for all runs of a directory, the median of their estimates):

| Column | Meaning |
|---|---|
| `switches` | switches that were timed, all threads together |
| `other_share` | share of them that resumed the other coroutine |
| `ns_switch` | mean time of one switch; the sum of the next four |
| `ns_ctx` | the coroutine switch: yield to the scheduler plus resume |
| `ns_wait` | the random wait (`rand() % threads` loop iterations) |
| `ns_precheck` | the predicted-conflict checks of the candidates |
| `ns_rest` | the rest of the decision (ordering by abort count, bookkeeping) |
| `prechecks_per_switch` | candidates checked per switch |
| `ns_per_precheck` | mean time of one predicted-conflict check (`ns_precheck` is per switch) |
| `ns_ctx_mean`, `ns_ctx_std`, `ns_per_precheck_mean`, `ns_per_precheck_std` | mean and sample standard deviation over the runs of the two columns of the paper's table (the other columns are medians) |
| `share_pct` | switching time as a percentage of program time × threads |
| `dropped` | switches not timed: the scheduler resumed a coroutine that had not started, or got control back because one finished |
| `big` | switches of 2^20 TSC ticks (0.4 ms on EPYC) or more, not timed: the thread was descheduled or slept on a lock |
| `big_share_min_pct` | lower bound on the program time × threads spent in the `big` switches (2^20 ticks each); it is missing from `share_pct` |

To copy the results back: `tar czf parco-e10swc.tgz results/revision/E10swc/$(hostname) results/revision/_swccheck/$(hostname)`.
The unattended form has already written that file; start the instance again first (§11).

**Optional: the coroutine switch with a full context save (E11fc, about 40 minutes plus builds).**
E10swc measures the coroutine switch as SwitchSTM does it: libaco saves the callee-saved
registers. This measures the same switch when it also saves and restores what a preemptive design
(PreSTM) saves at each switch: all 16 general-purpose registers, the flags and the 512-byte
`fxsave` image, once per switch (`SWITCH_STM_FULL_CTX`; design in
`docs/superpowers/specs/2026-12-16-full-context-switch-design.md`). `switch_lafpc_CI` with
cmax 2 on kmeans_high, kmeans_low and intruder at 8, 32, 64 and 128 threads, 10 runs, with and
without the full save, alternating. It needs a checkout with no uncommitted change in the STM
sources, at a commit that has the flag (`git grep -c SWITCH_STM_FULL_CTX tinySTM/Makefile`
prints `tinySTM/Makefile:2`), and for the microbenchmark a network connection: the build downloads one file of
PreSTM's source (`github.com/HPDCS/PRESTO`, pinned commit and checksum) as the reference.

First the microbenchmark, into this experiment's own directory. Do not leave `--out-dir` out:
the default is `results/revision/E5/<host>/` and would overwrite the E5 results. The `grep` must
print one row; if it prints none the download failed (the build then says
`microbench: no PRESTO jmp.S`): fix the network and run it again, the row is the reference of
the paper's comparison.

    microbench/run_all.sh --out-dir results/revision/E11fc/$(hostname)/mb
    grep presto_ctx_switch results/revision/E11fc/$(hostname)/mb/mb.csv

Then check the full-context build against known answers (about 3 minutes), as for E10swc. It
should end in `PASS`, and the `ctx` of `switch_lafpc_CI:1+SWC+FC` should be several times that of
`switch_lafpc_CI:1+SWC`, next to a reference that is `aco_private_stack_fc` of the
microbenchmark. The same rule applies: a problem about a count is a defect, do not run the
measurement; times outside a factor of two alone do not stop it, keep the printed table.

    python3 scripts/revision/m4_probe.py --runs 3 --rw "8 128" --fails "3" \
        --variants "switch_lafpc_CI:1+SWC switch_lafpc_CI:1+SWC+FC switch_lafpc_CI:2+SWC+FC" \
        --out results/revision/_fccheck/$(hostname)
    python3 scripts/revision/swcost_check.py results/revision/_fccheck/$(hostname) \
        --mb results/revision/E11fc/$(hostname)/mb/mb.csv

Then the measurement, one invocation per thread count (each builds three variants once,
uninstrumented, `SWC` and `SWCFC`, and alternates their runs), and one table of all four thread
counts:

    for t in 8 32 64 128; do
      python3 scripts/revision/perturbation.py --runs 10 --threads $t --cmax 2 \
          --labels "switch_lafpc_CI" --flags "SWC SWCFC" --bench "kmeans_high kmeans_low intruder" \
          --out results/revision/E11fc/$(hostname)/t$t
    done
    cd results/revision/E11fc/$(hostname) && { head -1 t8/swcost.csv; tail -q -n +2 t*/swcost.csv; } > swcost.csv

To leave the measurement unattended, run the microbenchmark and the check by hand first, then
start this instead of the two commands above:

    sudo -n true && screen -dmS e11fc bash -c '{
      for t in 8 32 64 128; do
        python3 scripts/revision/perturbation.py --runs 10 --threads $t --cmax 2 \
            --labels "switch_lafpc_CI" --flags "SWC SWCFC" --bench "kmeans_high kmeans_low intruder" \
            --out results/revision/E11fc/$(hostname)/t$t
        [ $? = 130 ] && exit 130          # interrupted: someone is there, no power-off
      done
      (cd results/revision/E11fc/$(hostname) && { head -1 t8/swcost.csv; tail -q -n +2 t*/swcost.csv; } > swcost.csv)
      tar czf parco-e11fc.tgz results/revision/E11fc/$(hostname) results/revision/_fccheck/$(hostname)
      sync; sudo -n shutdown -h +5
    } > epyc_e11fc.log 2>&1'
    tail -f epyc_e11fc.log                 # stay until the first build and runs show

The three points listed for E10swc's unattended form apply unchanged (the power-off comes
whatever the outcome, none after an interruption, none of the checks of `run_epyc.sh --shutdown`).

`swcost.csv` has the columns of E10swc and a last column `flag`, and two rows per benchmark and
thread count: `SWC` is the switch as it is (a check against E10swc's `switch_lafpc_CI` rows, not
for the paper's table) and `SWCFC` the switch with the full context save (`switch_laf(fc)` in the
paper). `mb/mb.csv` has the one-thread numbers: m1 `aco_private_stack`, `aco_private_stack_fc`
and `presto_ctx_switch` (a round trip of PreSTM's own routines, two of its switches).

To copy the results back: `tar czf parco-e11fc.tgz results/revision/E11fc/$(hostname) results/revision/_fccheck/$(hostname)`.
The unattended form has already written that file; start the instance again first (§11).

## 6. After an interruption, or to fill the failed runs

    screen -dmS parco bash -c 'scripts/revision/run_epyc.sh --resume > epyc_resume.log 2>&1'
    # only some phases:
    screen -dmS parco bash -c 'scripts/revision/run_epyc.sh --resume --only E3,E4 > epyc_resume.log 2>&1'

`--resume` runs only the shortfall of complete runs, and keeps the runs that are already
complete. It refuses a directory last written at another SwitchSTM commit, for example after
the step 3 recalibration or any later fix. When the change does not affect that phase, add
`--resume-across-commits`. When it does, move the phase directory aside, `mv
results/revision/E7/<host> results/revision/_old/E7-<host>`, and rerun the phase. Never delete
a results directory.

Only one revision run can be active per checkout. `run_epyc.sh` holds the lock
`results/revision/.rev_run.lock` (`scripts/revision/runlock.py`) for the whole campaign and
passes it to its phases. A second `run_epyc.sh`, `rev_run.py`, `perturbation.py` or
`m4_probe.py` started meanwhile is refused with exit 2, and the message names the lock file and
the PID that holds it (`cat results/revision/.rev_run.lock`). `--dry-run` and `--estimate` do
not take the lock, so they work during a campaign. The lock is released when its holder exits,
also after a crash or a `kill`, so there is never a stale lock to delete.

## 7. Copy the results back

On EPYC:

    tar czf parco-epyc-results.tgz results/revision/E{1,2,3,4,5,6abl,6m4,6m6,7,8,9cmax}/$(hostname) epyc.log epyc_dryrun.txt

Then, on the analysis machine, from the SwitchSTM checkout:

    scp epyc:~/parco/SWITCH_STM/parco-epyc-results.tgz . && tar xzf parco-epyc-results.tgz

Each `<experiment>/<host>/` directory is self-contained. It holds the logs, `meta.json` (host,
`lscpu`, gcc, kernel, both repositories' commits and dirty flags), `runs.jsonl`, `summary.json`
and `build/*.log`.

## 8. Parse and plot

    H=<epyc-host>
    python3 tables/parse_revision.py results/revision --exp all --host $H --out results/revision/_csv/$H
    python3 plot/plot_revision.py results/revision/_csv/$H --fig all --host $H

`all` takes E9cmax, and its figure `e9_cmax`, only where that host ran it: the results of the
first campaign parse and plot as they did before E9cmax existed. For E9cmax itself, see §10.

The parser:

- writes `runs.csv`, `failures.csv`, `lat.csv`, `ts.csv`, `swdbg.csv`, `pscr.csv`, `mb.csv`,
  `m4.csv`, `meta.csv` and `checks.csv`;
- prints every FAIL;
- prints a `NOTE mcats_untuned` line for every benchmark and thread count where complete MCATS
  runs finished no tuning cycle (`tuning_cycles` = 0 in `runs.csv`); a note is not a FAIL;
- exits 1 if any check fails.

Treat each FAIL as the local validation did, and expect the M4 rows (`m4_consistency`) to FAIL:
see `docs/revision/2026-12-m4-investigation.md`.

The figures go to `results/revision/_csv/$H/figures/`:

- `e8_main_table` is Table 2 (CSV and LaTeX);
- `e1_policies`;
- `e3_cdf` and `e3_table`;
- `e4_timeseries`;
- `e5_switch_costs`;
- `e6_heatmap` and `e6_ablation`;
- `e7_mcats`;
- `e9_cmax` (§10).

Pick one with `--fig e8_main_table`, for example. For MCATS calibration, use `settle_s`, the
start of the final stable stretch, or "never" (ruling R26). Do not use `calib_end_s`.

**MCATS runs that never tune.** `runs.csv` has `tuning_cycles`, the number of tuning cycles an
MCATS run completed. At 0 its admission limit stayed at `INITIAL_MAX_ADMITTED_TX` (8) for the
whole run, so the run measured a constant limit of 8 concurrent transactions, not adaptive MCATS.
Expect this for bayes and labyrinth at 16 and 128 threads: their `mcats_conf.txt`, as stmMCATS
ships it, has `TX_PER_CYCLE=10`, and MCATS gives each thread `TX_PER_CYCLE / threads` commits per
cycle in integer arithmetic, which is 0 above 10 threads and is never reached. The author's
decision is to keep the shipped confs (ruling R30) and to say so in the paper. Other benchmarks
can also finish no cycle at 128 threads because a cycle needs every thread to take a turn. The
`e7_mcats` sweep draws a hollow marker where no complete run tuned and writes "k/n untuned"
where some did not. Details: `docs/revision/2026-12-01-final-report.md` §7.3.

To choose a new default policy from EPYC E1 data, as the local validation did:

    python3 scripts/revision/choose_default.py results/revision/_csv/$H/runs.csv

E8 has already run with the committed `NEW_DEFAULT`, so only change it if the EPYC E1 reverses
the local choice. If it does, rerun E8 with `--default-policy`. If a candidate lacks a benchmark
(no E1 run of it), the tool prints `NEW_DEFAULT undecided`, names the missing benchmarks and
exits 1: fill the shortfall with `--resume` first.

## 9. Pre-existing issues affecting published results

These concern the data behind the submitted paper (its logs are not on the i9). They are copied
from `docs/revision/2026-12-local-validation.md`, so that the EPYC operator and the author have
them in this runbook.

1. **Polka built after suicide ran as suicide.** In `simulation.py -suicide -polka`, the loose
   `.replace` toggles left `# # ` on the `CM_MODULAR` line, so polka was built without
   `CM=CM_MODULAR`, and the binary ran as CM_SUICIDE. It prints `WARNING! CAN'T SET CM POLICY TO
   DECIDED`. Task 13 fixed the toggles (line-anchored regex) and added a test for the sequence
   HEAD → suicide → polka. **Action for the author:** grep the logs behind the published polka
   numbers, `grep -l "CAN'T SET CM POLICY TO DECIDED" <old-log-dir>/polka_*.stm`. They are not on
   the i9. Any file it lists holds suicide numbers labelled polka.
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
   slot index, which at 1 thread means coroutine 0 every time, as the local validation's M4 probe
   confirmed. rnd and seq do not read those fields. This is why E8 reruns the main table with the
   new default policy (`docs/revision/2026-12-e2-defect-verification.md` §0).

Also from E2, and to be stated as limitations in the paper: §4(e), starvation under laf/maf
because of a stale `unswitchable` flag; §4(f), a shared `static int decision`, so `seq` is a
global round robin; and §4(g), with a thread-internal barrier (genome, ssca2) `switcher_run`
destroys the unfinished coroutines. ssca2 never switches. The new policies 4–6 fix (e) and (f)
by design. (g) is a documented limitation.

## 10. E9cmax on its own

E9cmax asks whether a second coroutine to switch to helps. It runs the precheck policies
`switch_lafpc_CI` at cmax 1 and cmax 2 and `switch_rndpc_CI` at cmax 2 on the 10 STAMP benchmarks
at 2, 4, 8, 16, 32, 64 and 128 threads. Policies 4-6 have no wait loop in `stm_start`, so cmax 1
has nothing to switch to and behaves like suicide plus the switch path, and going to cmax 2 adds
only the second coroutine. Design: `docs/superpowers/specs/2026-12-02-e9cmax-sweep-design.md`.

On a new instance, do §1 (clone at the commit that has E9cmax, toolchain on `PATH`) and §2
(pre-flight) first. §3, the calibration, is for E7 only and is not needed. Then:

    screen -dmS e9 bash -c 'scripts/revision/run_epyc.sh --only E9cmax --shutdown > epyc_e9.log 2>&1'
    tail -f epyc_e9.log                    # stay until the first build and runs show
    grep -c ' run ' epyc_e9.log            # executions started so far, of 2100

`--shutdown` powers the instance off 5 minutes after the phase ends; check §11 first (the
instance's shutdown behavior must be "stop"). Leave the option out to keep the machine up.

- 210 runs × 10 repetitions = 2100 executions, in 10 rounds. A round builds the three
  configurations in turn and runs one repetition of each, so that they alternate: the result is
  cmax 2 against cmax 1, and run one after the other over several hours, a drift of the machine
  would fall on exactly that comparison. This costs 30 builds instead of 3, about 11 s each on
  EPYC (measured in the first campaign). `epyc_e9.log` says `round 3/10, build 8/30: ...`.
- About 5 h; allow 7. This is not from the dry run (there is no local data): it is the paper
  campaign's median times per benchmark and thread count (suicide standing in for cmax 1,
  `switch_laf_CI` for the two cmax 2 configurations) plus the per-run overhead measured in the
  first campaign's E6abl, which gives 0.55 to 0.95 h per thread count. Nothing stands in for
  `switch_rndpc_CI` at cmax 2, which has never run on EPYC. A point that does not terminate costs
  3 × 600 s before the runner gives it up for the rest of the phase.
- After an interruption, or to fill failed runs, resume into another log file (`>` would empty
  the first one):

      screen -dmS e9 bash -c 'scripts/revision/run_epyc.sh --only E9cmax --resume --shutdown > epyc_e9_resume.log 2>&1'

  A resume continues round by round and builds only what still has runs to do.
- If the machine has to be given back early, an interrupted phase is still usable: after k full
  rounds every point has k repetitions of each configuration. The parser reports the shortfall
  as `complete` FAILs; the figure and `vs_cmax1` use the runs that are there.

**Copy the results back before the instance is terminated.** After a `--shutdown` run the
instance is stopped: start it again from the console first (§11). On EPYC:

    tail -4 epyc_e9.log
    python3 -c "import json;print(json.load(open('results/revision/E9cmax/$(hostname)/summary.json'))['totals'])"
    tar czf parco-e9.tgz results/revision/E9cmax/$(hostname) epyc_e9*.log

With a `shortfall` above 0, resume first (above).

On the analysis machine, from the SwitchSTM checkout:

    scp epyc:~/parco/SWITCH_STM/parco-e9.tgz . && tar xzf parco-e9.tgz

**What it does not run.** Nothing that EPYC already has:

- No suicide. The paper campaign's logs `paper_raw_data/raw_data/ec2_c6a.48xlarge/suicide_<N>.stm`
  have it at every thread count (20 repetitions, 18 to 20 complete per benchmark). They are not in
  git, so the figure is drawn on the machine that has them.
- No `switch_laf_CI` cmax 1 and no `switch_lafpc_CI` cmax 5: E6abl has both at 128 threads.

**Parse and plot**, on the machine that has `results/revision/E6abl/<old-host>/` (from
`parco-epyc-results.tgz`, §7) and `paper_raw_data/`:

    python3 tables/parse_revision.py results/revision --exp E9cmax E6abl --out results/revision/_csv/e9
    python3 plot/plot_revision.py results/revision/_csv/e9 --fig e9_cmax \
        --suicide-logs paper_raw_data/raw_data/ec2_c6a.48xlarge

- Do not pass `--host` to the parser here if E9cmax ran on a new instance: its hostname differs
  from the one E6abl ran on, and the figure needs both. It takes the E6abl runs from the E9cmax
  host if that host has them, else from the one other host that has them, and names it in its
  note. With 128-thread E6abl runs of several other hosts in the CSVs, it stops and asks for
  `--reuse-host <old-host>`. If E9cmax itself is there for several hosts (a local run next to the
  EPYC one), pass `--host <e9-host>` to the plot; that does not hide the E6abl runs.
- Without `--suicide-logs` the figure divides by the cmax 1 control of the same phase instead of
  by suicide.
- The two hollow markers (E6abl's `switch_laf_CI` cmax 1 and `switch_lafpc_CI` cmax 5 at 128
  threads) are divided by the same number as the lines, so with `--suicide-logs` they stand at
  another height than in `e6_ablation`, which divides them by E6abl's own suicide runs. Quote
  speedups over suicide for those two from `e6_ablation`, not from this figure.
- A benchmark for which the denominator has no time keeps an empty panel that says so, and the
  note under the figure counts the points left out. A thread count without a complete run is a
  gap in a line.
- `e9_cmax.csv` has, per benchmark, thread count and configuration, the median time, the speedup
  the figure shows, and `vs_cmax1`: the cmax 1 median over this median. **`vs_cmax1` of the two
  cmax 2 rows is the answer to the question**, and it uses E9cmax runs only.

**How far to trust the suicide scale.** The legacy suicide logs are from another commit and
another session; they carry no CONFIG line and no commit hash. At 128 threads their medians
differ from the first revision campaign's suicide (E8 and E6abl) by -21% to -30% on kmeans_high,
-16% to -24% on genome, -15% to -18% on vacation_high and +9% to +60% on yada; the other
benchmarks are within 10%, bayes within 24%. A speedup over suicide in this figure carries that
error. The comparison between the lines does not: every point of a panel at one thread count is
divided by the same number.

## 11. Powering the instance off after a campaign (`--shutdown`)

An idle c6a.48xlarge bills as much as a busy one. With `--shutdown`, `run_epyc.sh` schedules a
power-off 5 minutes after the campaign ends:

    screen -dmS parco bash -c 'scripts/revision/run_epyc.sh --shutdown > epyc.log 2>&1'
    screen -dmS parco bash -c 'scripts/revision/run_epyc.sh --resume --only E3,E4 --shutdown > epyc_resume.log 2>&1'

**Before the first use, check the instance's shutdown behavior.** The power-off comes from inside
the instance (`sudo -n shutdown -h +5`), and what EC2 does then is a setting of the instance:

- "stop", the default of an instance with an EBS root volume: the instance stops and keeps its
  disk. Compute billing ends, the volume is still billed. This is what `--shutdown` is for.
- "terminate": the instance is deleted, and with the usual root volume setting so is the disk
  with every result on it. Termination protection does not prevent this.

To see or change it: EC2 console, the instance, Actions, Instance settings, Change shutdown
behavior. Or from a machine with AWS credentials:

    cat /sys/devices/virtual/dmi/id/board_asset_tag        # on the instance: its id
    aws ec2 describe-instance-attribute --instance-id <i-...> --attribute instanceInitiatedShutdownBehavior

On a Spot instance check separately what a shutdown does before relying on it: only a
"persistent" Spot request can be stopped at all.

**What the option does.**

- It powers off whatever the outcome of the campaign: all phases complete, phases with failed
  runs (exit 3), a phase that was refused or aborted (exit 2 or 4). In every case the machine
  would otherwise idle. `epyc.log` ends with the outcome and `--shutdown: campaign ended (exit
  N); instance i-... powers off in 5 minutes`.
- So a phase refused in the first seconds (results already there without `--resume`, a modified
  checkout, the wrong compiler) also leads to a power-off 5 minutes later. Watch the log until
  the first runs show. To keep the machine up: `sudo shutdown -c`. Starting the campaign again
  with `--shutdown` cancels the pending power-off by itself; starting it again without the
  option does not.
- It does not power off after a signal (Ctrl-C in the screen session, `kill`): whoever
  interrupted the campaign is there. Nor with `--dry-run`.
- It is refused at the start, before anything runs, on a machine that is not an EC2 instance
  (the workstation), and where `sudo` asks for a password. A second `run_epyc.sh --shutdown`
  that is refused because a campaign already holds the lock leaves that campaign alone.

**Afterwards.** Start the instance from the console to get the results (§7, §10) or to resume
(§6). Its private address, and with it the hostname and the name of the results directories,
stays the same over a stop and start; the public address changes unless it is an Elastic IP.
The disk of a stopped instance is still billed, so terminate the instance once the results are
copied and checked.

## 12. NORW: the thread sweep without the random wait

`switcher_run` waits `rand() % threads` loop iterations after every yield. At 128 threads that
wait is 26 to 39 µs per switch, over 99% of the switch path (E10swc), and E6abl's control that
cannot switch and only waits (`switch_laf_CI` cmax 1) is faster than the same policy with 5
coroutines. No run on EPYC has switched *without* the wait. NORW times the switching policies
with and without it on the 10 STAMP benchmarks at 2, 4, 8, 16, 32, 64 and 128 threads.

| | Configurations | How the wait is removed |
|---|---|---|
| with the wait | `suicide`, `switch_rnd`, `switch_laf`, `switch_rndpc`, `switch_lafpc` | |
| | `switch_lafpcn` (policy 8), `switch_lafpcw` (policy 7) | by the policy: 8 never waits, 7 waits only when every candidate conflicts |
| without the wait | `switch_rnd`, `switch_laf`, `switch_rndpc` | built with `CFLAGS=-DSWITCH_NO_RND_WAIT` in the environment |

- `SWITCH_NO_RND_WAIT` is not a registered modifier of `simulation.py`: a build without the wait
  has the same log name and the same `CONFIG:` line as the build with it. The sweep therefore
  keeps the two in different directories (`log_norw/wait/`, `log_norw/nowait/`) and checks every
  build (below). The directory is the only mark, so never merge the two.
- `switch_lafpc` against `switch_lafpcn` is the pair that measures laf scheduling. `switch_laf`
  (policy 2) is there because it is the paper's laf, but it resumes coroutine 0 in at least 92.5%
  of its decisions (`docs/revision/2026-12-e2-defect-verification.md`, §4(h)).
- Policies 0 to 3 keep a second wait that this does not remove: the loop in `stm_start` that
  yields while the predicted read or write set is locked.
- A local preview on the i9-14900 at 32 threads (3 runs, `results/revision/_norw/`, not in git):
  without the wait `switch_rndpc` falls from 1.23× over suicide to 1.00× and `switch_lafpc` from
  1.22× to 1.04× (`switch_lafpcn`), and `switch_rnd` stays at 1.2×.

On a new instance, do §1 (clone at a commit that has `scripts/revision/norw_sweep.sh`, toolchain
on `PATH`) and §2 (pre-flight) first; §3 is not needed. Then:

    scripts/revision/run_epyc.sh --dry-run --only NORW       # the commands and the estimate
    screen -dmS norw bash -c 'scripts/revision/run_epyc.sh --only NORW --shutdown > epyc_norw.log 2>&1'
    tail -f epyc_norw.log                  # stay until both build checks passed and round 1 runs
    cat log_norw/rounds.log                # the complete rounds so far

`--shutdown` powers the instance off 5 minutes after the sweep ends; check §11 first (the
instance's shutdown behavior must be "stop"). Leave the option out to keep the machine up. The
sweep writes `parco-norw.tgz`, the packed `log_norw/`, before it ends, so the archive is there
when the instance is started again.

NORW is `scripts/revision/norw_sweep.sh`, which uses `simulation.py`, not `rev_run.py`. A round is
these two calls, one repetition of every configuration, so the two kinds of build alternate:

    python3 simulation.py -simulation_times 1 -threads_list "2 4 8 16 32 64 128" \
        -log_path log_norw/.round/wait \
        -suicide -switch_rnd -switch_laf -switch_rndpc -switch_lafpc -switch_lafpcn -switch_lafpcw
    CFLAGS=-DSWITCH_NO_RND_WAIT python3 simulation.py -simulation_times 1 -threads_list "2 4 8 16 32 64 128" \
        -log_path log_norw/.round/nowait \
        -switch_rnd -switch_laf -switch_rndpc

- 10 configurations × 10 benchmarks × 7 thread counts × 10 rounds = 7000 executions. About 15 h;
  allow 20. This is E9cmax's mean wall time of 7.6 s per execution (2100 in 4.44 h), and the 10
  builds of a round add about 2 minutes. Nothing without the wait has run on EPYC, and those
  builds may be slower at high thread counts. A run that does not terminate costs 600 s
  (`simulation.py`'s timeout); the last lines of `epyc_norw.log` count them.
- The parameters are environment variables of `run_epyc.sh`, for example
  `NORW_ROUNDS=5 scripts/revision/run_epyc.sh --only NORW --shutdown`:

  | Variable | Default | |
  |---|---|---|
  | `NORW_ROUNDS` | `10` | |
  | `NORW_THREADS` | `"2 4 8 16 32 64 128"` | add `1` for the x axis of the paper's figures; it is the slowest point of a round |
  | `NORW_WAIT` | the 7 of the table above | the configurations built as they are, `simulation.py`'s names without the dash; `none` for none |
  | `NORW_NOWAIT` | `"switch_rnd switch_laf switch_rndpc"` | the configurations built without the wait (`switch_*` only); `none` for none |
  | `NORW_BASELINES` | `0` | `1` adds `polka`, `shrink` and `ats` to the builds with the wait: 13 configurations, about 19 h. Without it, the other schedulers at 128 threads are E8's, from another session |
  | `NORW_BENCHMARK` | all 10 | e.g. `"intruder kmeans_low kmeans_high yada"` |

- One configuration is 10 benchmarks × 7 thread counts × 10 rounds = 700 executions, about
  1.5 h. To get only the paper's laf without the wait:

      screen -dmS norw bash -c 'NORW_WAIT=none NORW_NOWAIT=switch_laf scripts/revision/run_epyc.sh --only NORW --shutdown > epyc_norw.log 2>&1'

  That leaves nothing of the same session to compare it with: `suicide` and `switch_laf` with
  the wait then come from the paper campaign's logs, whose suicide medians at 128 threads differ
  from the revision campaign's by 15% to 30% on three benchmarks and by up to 60% on yada (§10,
  "How far to trust the suicide scale"). With
  `NORW_WAIT="suicide switch_laf"` the three run in the same rounds: 2100 executions, about 4.4 h.
- Before the first round the sweep builds `switch_rndpc` both ways and looks at
  `stamp-master/intruder/intruder`: built with the wait it must import `rand`, built without it
  must not (in that policy the wait is the only caller). In every round it checks the compile
  lines of `stm.c` and `thread.c`, which both hold `switcher_run`: the define on all of them
  without the wait, on none with it. A build that is not what its directory says aborts the sweep
  (exit 4) and its round is not added to the logs.
- It refuses to start (exit 2) with `CC`, `CFLAGS`, `CPPFLAGS` or `DEFINES` set in the environment
  (it sets `CFLAGS` itself, for the builds without the wait only: do not `export` it), with
  uncommitted changes in the STM sources, with more threads than CPUs, and over results that are
  already there. With `--shutdown` a refused or aborted sweep also powers the instance off, so
  watch the log until round 1 runs (`sudo shutdown -c` keeps the machine up).
- A round is added to `log_norw/wait/` and `log_norw/nowait/` only when both of its calls are
  done, so the two always hold the same number of runs of every configuration. After an
  interruption the unfinished round is moved to `log_norw/interrupted/` and run again:

      screen -dmS norw bash -c 'scripts/revision/run_epyc.sh --only NORW --resume --shutdown > epyc_norw_resume.log 2>&1'

  `--resume` runs the rounds that are missing. It refuses other thread counts, benchmarks or
  configurations than the first start, and a checkout whose STM, STAMP or `simulation.py` differ
  from it. If the machine has to be given back early, the k complete rounds are usable as they
  are, and `parco-norw.tgz` already holds them (it is written after an interruption too).
- `simulation.py` rewrites the three config files of §2 in place. As `rev_run.py` does, the sweep
  restores them with `git checkout` before its first build and when it ends; a difference it
  finds at the start is saved as `log_norw/config_diff_before_restore.patch` first.
- To run it without `run_epyc.sh` (no power-off; the same options, `--help` lists them):
  `scripts/revision/norw_sweep.sh --rounds 10`.

**Copy the results back before the instance is terminated.** After a `--shutdown` run the
instance is stopped: start it again from the console first (§11). On EPYC:

    tail -5 epyc_norw.log; cat log_norw/rounds.log
    tar tzf parco-norw.tgz | head          # written by the sweep: log_norw/
    tar czf parco-norw.tgz log_norw epyc_norw*.log     # again, to add the campaign's own log

With fewer lines in `rounds.log` than rounds asked for, resume first (above). On the analysis
machine, from the SwitchSTM checkout:

    scp epyc:~/parco/SWITCH_STM/parco-norw.tgz . && tar xzf parco-norw.tgz
    python3 tables/generate_csv.py log_norw/wait --output norw_wait.csv
    python3 tables/generate_csv.py log_norw/nowait --output norw_nowait.csv

`log_norw/` holds `wait/` and `nowait/` (`<label>_<threads>.stm`, `simulation.py`'s format),
`build/` (the output of every `simulation.py` call), `meta.txt` (host, commit, compilers and
parameters of every start), `sweep.txt` (what the directory is the sweep of: thread counts,
benchmarks, configurations and the hashes of the measured sources) and `rounds.log`. The two CSVs have the same configuration names, so
keep them apart, or rename the configurations of the second (`switch_rnd` to `switch_rnd_norw`)
before putting them into one plot. Divide by the `suicide` of `norw_wait.csv`, which ran in the
same rounds.
