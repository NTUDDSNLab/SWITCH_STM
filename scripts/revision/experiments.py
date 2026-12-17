"""Registry of the PARCO revision experiments (spec §6, E1-E8).

build(exp, profile) returns every Run of one experiment: one Run per (configuration,
benchmark, thread count). rev_run.py repeats each Run runs_required(exp, profile) times and
rebuilds once per configuration (Run.config_key).

Calls made here where spec §6 leaves a detail open (each is in the Task 9 report):
- E1: PSCR through SWITCH_STM_METRIC_PROFILE alone (CONFIG MP=1 TP=0), so E1's execution times
  carry only the PSCR counters, not the TIME_PROFILE breakdown (rulings R20, R23). E8 is
  uninstrumented.
- E2: the Task 2 benchmark set (intruder, yada, vacation_high, kmeans_high) for rnd, laf,
  maf and the three new policies, no _CI; plus laf on genome and ssca2 for §4(g).
- E6: R+W is split evenly into txbench -r and -w; T = 2^24 / (R+W), so every txbench run does
  the same number of transactional accesses. "cmax = 1" is laf_CI with MAX_COR_PER_THREAD=1,
  the configuration the ablation describes (potential-conflict wait plus back-off). M4 uses
  -F3 at 1 thread with S = 2^14, uniform, for suicide, laf_CI and lafpc_CI (policy 2 and 5,
  the two M2 terms Task 10 can use).
- E7: the MCATS thread sweep covers all 10 STAMP benchmarks at 1, 2, 4, 8, 16 and the
  profile's thread count (32 local, 128 EPYC), as spec §6 lists them (R21). Every E7 run has the throughput sampler on, MCATS's and SwitchSTM's
  alike, so the long-input comparison uses the same instrumentation on both sides.
- MCATS (E4, E7) runs every benchmark with its own stmMCATS conf, stamp/<folder>/mcats_conf.txt,
  else the root MCATS_CONF, as stmMCATS's run_experiments.py does (R30, mcats_run.conf_for):
  TX_PER_CYCLE=10 for bayes and labyrinth, 1000 for the rest, long inputs included.
- The local profile runs a reduced E6 M6 sweep (R+W in {2, 32, 512}, theta in {0, 1.2}).
- E6m4 (M4, 1 thread) runs pinned with taskset to the CPU microbench/run_all.sh measures M1-M3
  on (scripts/revision/cpusel.py), so spec §8.9's M4 vs M1-M3 check compares one CPU (R22 m4).
- E9cmax (docs/superpowers/specs/2026-12-02-e9cmax-sweep-design.md) is not part of spec §6: the
  precheck policies with one coroutine and with two, over the thread counts 2 to the profile's.
  Policies 4-6 have no wait loop in stm_start, so cmax 1 -> 2 adds only a coroutine to switch to.
  It runs no suicide and nothing else that EPYC already has: the suicide thread sweep is in the
  paper campaign's logs (paper_raw_data/), laf_CI cmax 1 and lafpc_CI cmax 5 at 128 in E6abl.
  It is interleaved (INTERLEAVED, rounds()): a round builds every configuration and runs one
  repetition of it, because the result is cmax 2 against cmax 1 and the phase takes hours; run
  one configuration after the other, any drift of the machine would fall on that comparison.
"""
from __future__ import annotations

import collections
import importlib.util
import os
import socket
import sys
from dataclasses import dataclass
from typing import List, Optional

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

import simulation_function as sf  # noqa: E402
from scripts.revision import mcats_run, revlib  # noqa: E402
from scripts.revision.inputs import LONG_INPUTS  # noqa: E402

# Switch label of the E8 main-table rerun, set by Task 11 from the local E1 (i9-14900, 32 threads,
# 3 runs; scripts/revision/choose_default.py): geomean over the 10 STAMP benchmarks of the median
# execution time, switch_lafpc_CI 1.2958 s vs switch_lafb_CI 1.4052 s (ratio 1.085; 1.017 without
# bayes, whose run-to-run spread is up to 173%), no failed runs in either. For policies 4-6, _CI
# does not change behaviour (docs/revision/2026-12-local-validation.md). rev_run.py
# --default-policy overrides it for one invocation.
NEW_DEFAULT: str = 'switch_lafpc_CI'

DEFAULT_CMAX = 5
RUNS = {'E8': 20, 'E1': 20, 'E2': 5, 'E3': 5, 'E4': 5, 'E6abl': 20, 'E6m4': 5, 'E6m6': 5, 'E7': 10,
        'E9cmax': 10}
LOCAL_RUNS = 3
THREADS = {'epyc': 128, 'local': 32}
EXPERIMENTS = ['E1', 'E2', 'E3', 'E4', 'E5', 'E6abl', 'E6m4', 'E6m6', 'E7', 'E8', 'E9cmax']
# Added after the first campaign: 'all' (parse_revision.py --exp, plot_revision.py --fig) takes one
# of these only where it was run, so that the first campaign's results parse and plot as before.
OPTIONAL = ['E9cmax']
EPYC_PHASES = ['E8', 'E1', 'E7', 'E3', 'E4', 'E2', 'E5', 'E6abl', 'E6m4', 'E6m6', 'E9cmax']

LAT = 'STM_LATENCY_PROFILE'
TS = 'STM_THROUGHPUT_SAMPLE'
SWDBG = 'SWITCH_STM_DEBUG_STATS'
MP = 'SWITCH_STM_METRIC_PROFILE'   # PSCR counters only (no TIME_PROFILE timing), R20/R23
SWC = 'SWITCH_STM_COST_PROFILE'    # time of a coroutine switch in four parts (switch_cost.h)
FC = 'SWITCH_STM_FULL_CTX'         # the yield of an aborted transaction saves the full context (full_ctx.h)

STAMP10 = list(sf.DEFAULT_BENCHMARKS)
# E1's registered set, rnd ... lafb: the collected results are these seven. Policies added later
# (lafpcw 7, lafpcn 8) are not part of E1.
POLICIES = [p for p in sorted(sf.SCHEDULE_POLICY_MAP, key=sf.SCHEDULE_POLICY_MAP.get)
            if sf.SCHEDULE_POLICY_MAP[p] <= 6]
BASELINES = ['suicide', 'polka', 'shrink', 'ats']

E2_POLICIES = ['rnd', 'laf', 'maf', 'rndpc', 'lafpc', 'lafb']
E2_BENCHES = ['intruder', 'yada', 'vacation_high', 'kmeans_high']
E2_BARRIER_BENCHES = ['genome', 'ssca2']
E3_LABELS = ['suicide', 'ats', 'shrink', 'switch_laf_CI', 'switch_rnd_CI', 'switch_lafpc_CI',
             'switch_lafb_CI']
E4_LABELS = ['suicide', 'polka', 'shrink', 'ats', 'mcats', 'switch_laf_CI', 'switch_lafpc_CI']
E4_BENCHES = ['intruder', 'yada', 'vacation_high', 'genome', 'kmeans_high']
E6_ABLATION = [('suicide', DEFAULT_CMAX), ('switch_laf_CI', 1), ('switch_laf_CI', DEFAULT_CMAX),
               ('switch_lafpc_CI', DEFAULT_CMAX)]
E6_M6_CONFIGS = E6_ABLATION + [('switch_rnd_CI', DEFAULT_CMAX)]
E6_M4_LABELS = ['suicide', 'switch_laf_CI', 'switch_lafpc_CI']
E7_LONG_LABELS = ['mcats', 'suicide', 'switch_laf_CI']
E7_SWEEP = [1, 2, 4, 8, 16]      # plus the profile's thread count
E9_THREADS = [2, 4, 8, 16, 32, 64, 128]   # up to the profile's thread count
E9_NEW = [('switch_lafpc_CI', 1), ('switch_lafpc_CI', 2), ('switch_rndpc_CI', 2)]
INTERLEAVED = ['E9cmax']         # phases whose configurations alternate, one repetition a round

TXB_RW = [2, 8, 32, 128, 512]
TXB_LOG2S = [10, 14, 20]
TXB_THETA_X100 = [0, 90, 120]
TXB_RW_LOCAL = [2, 32, 512]
TXB_THETA_X100_LOCAL = [0, 120]
TXB_ACCESSES = 1 << 24
M4_FORCED_ABORTS = 3
M4_LOG2S = 14

MCATS_DIR = os.path.realpath(os.path.join(REPO_ROOT, 'MCATS'))
MCATS_TIME_PATTERN = r'Elapsed time:\s*(\d+\.\d+)'   # stmMCATS apps: "Threads: N\tElapsed time: X"
MICROBENCH_CMD = 'microbench/run_all.sh'


def hostname():
    return socket.gethostname()


@dataclass
class Run:
    label: str            # configuration label as in simulation.py: suicide, switch_lafpc_CI, mcats
    policy: Optional[str]  # switch policy name, None for non-switch configurations
    ci: bool
    cmax: int
    extra: List[str]      # instrumentation flags (simulation_function.EXTRA_DEFINE_FLAGS)
    bench: str            # benchmark name; long inputs end in _long, txbench names carry params
    cmd: str              # command without the thread count
    threads: int
    pinned: bool = False  # run with taskset on cpusel's CPU (E6m4); not part of the command

    @property
    def kind(self):
        return {'mcats': 'mcats', 'microbench': 'microbench'}.get(self.label, 'stamp')

    @property
    def tag(self):
        """Log label: the configuration label, plus _cmax<N> when cmax is not the default."""
        if self.policy and self.cmax != DEFAULT_CMAX:
            return f'{self.label}_cmax{self.cmax}'
        return self.label

    @property
    def log_name(self):
        return 'mb.csv' if self.kind == 'microbench' else f'{self.tag}_{self.threads}.stm'

    @property
    def full_cmd(self):
        """The command exactly as it appears after 'Executing: ' in the log."""
        if self.kind == 'mcats':
            return f'{self.cmd}{self.threads}'      # as mcats_run.build_command
        if self.kind == 'microbench':
            return self.cmd
        return f'{self.cmd} {self.threads}'         # as simulation_function.run_tests

    @property
    def config_key(self):
        """One build per key."""
        return (self.label, self.cmax if self.policy else None, tuple(sorted(self.extra)))

    @property
    def ident(self):
        return (self.tag, self.full_cmd)


def parse_label(label):
    """'switch_lafpc_CI' -> ('lafpc', True); 'suicide' -> (None, False). Rejects _TP (R16)."""
    if label in ('mcats', 'microbench'):
        return None, False
    revlib.expected_config(label, DEFAULT_CMAX, [])          # ValueError for unknown labels
    parts = label.split('_')
    if parts[0] != 'switch':
        return None, False
    if parts[2:] not in ([], ['CI']):
        raise ValueError(f"unsupported switch label '{label}' (only switch_<policy>[_CI])")
    return parts[1], parts[2:] == ['CI']


def expected_config_for(run):
    """CONFIG: keys the run's output must print (None for the microbenchmarks)."""
    if run.kind == 'microbench':
        return None
    if run.kind == 'mcats':
        # the conf rev_run.execute writes for this benchmark (mcats_run.conf_for, ruling R30)
        conf = mcats_run.conf_for(run.bench, MCATS_DIR)['values']
        return {'MCATS': '1', 'TS': '1' if TS in run.extra else '0',
                'TX_PER_CYCLE': conf['TX_PER_CYCLE'], 'INIT_ADMITTED': conf['INITIAL_MAX_ADMITTED_TX']}
    return revlib.expected_config(run.label, run.cmax, run.extra)


def expected_stamp_flags_for(run):
    """-D flags STAMP's compile lines must (True) or must not (False) carry for the run's build
    (None for MCATS and the microbenchmarks, which do not build STAMP with Makefile.stm)."""
    if run.kind != 'stamp':
        return None
    return revlib.expected_stamp_flags(run.label, run.extra)


def describe_config(key):
    label, cmax, extra = key
    policy, ci = parse_label(label)
    parts = [label]
    if policy:
        parts.append(f'policy={policy}({sf.SCHEDULE_POLICY_MAP[policy]}) ci={int(ci)} cmax={cmax}')
    parts.append('extra=' + (','.join(extra) if extra else '-'))
    return ' '.join(parts)


_GENERATE_CSV = None


def load_generate_csv():
    """tables/generate_csv.py by path (a 'tables' package elsewhere on sys.path, e.g.
    PyTables, would shadow a plain import)."""
    global _GENERATE_CSV
    if _GENERATE_CSV is None:
        path = os.path.join(REPO_ROOT, 'tables', 'generate_csv.py')
        spec = importlib.util.spec_from_file_location('revision_generate_csv', path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _GENERATE_CSV = mod
    return _GENERATE_CSV


def is_mcats_cmd(cmd):
    exe = cmd.split()[0]
    return os.path.isabs(exe) and '/stamp/' in exe


def time_pattern(cmd):
    """Regex for the execution time the command's program prints (ruling R5)."""
    if is_mcats_cmd(cmd):
        return MCATS_TIME_PATTERN
    binary = os.path.basename(cmd.split()[0])
    pats = {v for k, v in load_generate_csv().TIME_PATTERNS.items() if k.split('_')[0] == binary}
    if len(pats) != 1:
        raise KeyError(f"no unique time pattern for '{binary}' in tables/generate_csv.py")
    return pats.pop()


def binary_of(cmd):
    return os.path.basename(cmd.split()[0])


_MCATS_STANDARD = None


def mcats_cmd(bench, long_input):
    global _MCATS_STANDARD
    if not os.path.isfile(os.path.join(MCATS_DIR, 'run_experiments.py')):
        raise RuntimeError(f"MCATS tree not found at {MCATS_DIR} (the MCATS symlink to stmMCATS)")
    if _MCATS_STANDARD is None:
        _MCATS_STANDARD = mcats_run.load_standard_benchmarks(MCATS_DIR)
    return mcats_run.build_command(bench, '', _MCATS_STANDARD, long_input, MCATS_DIR)


def _run(label, bench, threads, cmd=None, cmax=DEFAULT_CMAX, extra=(), pinned=False):
    policy, ci = parse_label(label)
    if cmd is None:
        cmd = sf.BENCHMARK_MAP[bench]
    return Run(label, policy, ci, cmax, list(extra), bench, cmd, threads, pinned)


def _long(label, bench, threads, extra):
    if label == 'mcats':
        return _run(label, f'{bench}_long', threads, mcats_cmd(bench, True), extra=extra)
    binary = bench.split('_')[0]
    return _run(label, f'{bench}_long', threads, f'./{binary}/{binary} {LONG_INPUTS[bench]}',
                extra=extra)


def txbench_cmd(rw, log2s, theta_x100, forced=None):
    r = rw // 2
    f = f' -F{forced}' if forced else ''
    return (f'./txbench/txbench -r{r} -w{rw - r} -s{log2s} -z{theta_x100}{f} '
            f'-T{TXB_ACCESSES // rw} -t')


def runs_required(exp, profile):
    if exp == 'E5':
        return 1                       # run_all.sh repeats every measurement 30 times itself
    return RUNS[exp] if profile == 'epyc' else LOCAL_RUNS


def rounds(exp, required):
    """In how many rounds rev_run.py runs the `required` repetitions of `exp`: 1 = every
    repetition of a configuration after one build of it; an interleaved phase rebuilds every
    configuration for each repetition."""
    return required if exp in INTERLEAVED else 1


def build(exp, profile, default_policy=None):
    """All Runs of experiment `exp` for `profile` ('local' or 'epyc')."""
    if profile not in THREADS:
        raise ValueError(f"unknown profile '{profile}' (expected one of {sorted(THREADS)})")
    T = THREADS[profile]
    if exp == 'E1':
        return [_run(f'switch_{p}{s}', b, T, extra=[MP])
                for p in POLICIES for s in ('', '_CI') for b in STAMP10]
    if exp == 'E2':
        runs = [_run(f'switch_{p}', b, T, extra=[SWDBG]) for p in E2_POLICIES for b in E2_BENCHES]
        return runs + [_run('switch_laf', b, T, extra=[SWDBG]) for b in E2_BARRIER_BENCHES]
    if exp == 'E3':
        return [_run(l, b, T, extra=[LAT]) for l in E3_LABELS for b in STAMP10]
    if exp == 'E4':
        return [_run(l, b, T, mcats_cmd(b, False) if l == 'mcats' else None, extra=[TS])
                for l in E4_LABELS for b in E4_BENCHES]
    if exp == 'E5':
        return [Run('microbench', None, False, DEFAULT_CMAX, [], 'microbench', MICROBENCH_CMD, 1)]
    if exp == 'E6abl':
        return [_run(l, b, T, cmax=c) for l, c in E6_ABLATION for b in STAMP10]
    if exp == 'E6m4':
        return [_run(l, f'txbench_rw{rw}_F{M4_FORCED_ABORTS}', 1,
                     txbench_cmd(rw, M4_LOG2S, 0, M4_FORCED_ABORTS), pinned=True)
                for l in E6_M4_LABELS for rw in TXB_RW]
    if exp == 'E6m6':
        rws = TXB_RW if profile == 'epyc' else TXB_RW_LOCAL
        thetas = TXB_THETA_X100 if profile == 'epyc' else TXB_THETA_X100_LOCAL
        return [_run(l, f'txbench_rw{rw}_s{s}_z{z}', T, txbench_cmd(rw, s, z), cmax=c)
                for l, c in E6_M6_CONFIGS for rw in rws for s in TXB_LOG2S for z in thetas]
    if exp == 'E7':
        sweep = E7_SWEEP + [T]          # spec §6 E7 literally: 1, 2, 4, 8, 16, then 32 / 128 (R21)
        runs = [_run('mcats', b, t, mcats_cmd(b, False), extra=[TS]) for t in sweep for b in STAMP10]
        return runs + [_long(l, b, T, [TS]) for l in E7_LONG_LABELS for b in LONG_INPUTS]
    if exp == 'E8':
        default = default_policy or NEW_DEFAULT
        if parse_label(default)[0] is None:
            raise ValueError(f"default policy '{default}' is not a switch label")
        return [_run(l, b, T) for l in BASELINES + [default] for b in STAMP10]
    if exp == 'E9cmax':
        return [_run(l, b, t, cmax=c) for l, c in E9_NEW for t in E9_THREADS if t <= T
                for b in STAMP10]
    raise ValueError(f"unknown experiment '{exp}' (expected one of {EXPERIMENTS})")


def configs(runs):
    """Runs grouped by build configuration, in order of first appearance."""
    groups = collections.OrderedDict()
    for r in runs:
        groups.setdefault(r.config_key, []).append(r)
    return groups
