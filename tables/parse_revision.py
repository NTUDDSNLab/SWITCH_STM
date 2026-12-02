#!/usr/bin/env python3
"""Parse the PARCO revision experiment logs into CSVs and run the spec §8 consistency checks.

Usage:
  parse_revision.py <results_dir> --exp E1 [E3 ...] --out <csv_dir> [--host H] [--mb mb.csv]
  parse_revision.py <results_dir> --exp all --out <csv_dir>

<results_dir> holds <exp>/<host>/ directories as written by scripts/revision/rev_run.py
(results/revision by default): <label>_<threads>.stm or <label>_cmax<N>_<threads>.stm logs,
rejected/ (CONFIG-mismatched blocks), runs.jsonl, summary.json, meta.json; E5 holds mb.csv.

The planned runs of each <exp>/<host> come from summary.json (rev_run.py writes every run of
the phase there, also when the phase aborts), or, without it, from experiments.build with
meta.json's profile, new_default and --threads/--bench. Every planned (tag, bench, threads)
gets a 'complete' row, and every check a planned configuration requires (e.g. §8.4's SWDBG
checks, M4) FAILs as 'not evaluated' when no run produced it. A requested experiment without
a directory is an 'experiment' FAIL.

Written into <csv_dir> (one file each, every requested experiment and host concatenated):
  runs.csv      one row per 'Executing:' block, failed and rejected blocks included (ok, fail_reason);
                tuning_cycles: for an MCATS run with the sampler, how many tuning cycles it
                completed (0 = its admission limit stayed at INITIAL_MAX_ADMITTED_TX)
  failures.csv  per (exp, host, tag, bench, threads): blocks, ok, failed by reason, required runs
  lat.csv       LAT_SUMMARY records (metric L/A/W/S; L and W in ns)
  lat_hist.csv  LAT_HIST buckets, with each bucket's value range [lo, hi]
  ts.csv        TS samples (t_us, cumulative commits/aborts; MCATS: extra1 = max_admitted,
                extra2 = tuning cycles)
  swdbg.csv     SWDBG records (scripts/revision/check_swdbg.py's parser)
  pscr.csv      PSCR records (SWITCH_STM_METRIC_PROFILE)
  mb.csv        E5 microbenchmark rows (median/iqr in ns, KB for m5; the TSC-tick column is kept
                under its real name, it is not core cycles)
  m4.csv        the M4 consistency terms (ruling R18) per E6m4 switch label and R+W
  meta.csv      selected meta.json fields per (exp, host), including E8's new_default
  checks.csv    check, subject, PASS/FAIL, detail

fail_reason (R13): no_time, timeout, crash (killed by a signal), run_failed (non-zero exit,
exec failure, simulation.py's 'An error occurred'), genome_mismatch (also: a SwitchSTM genome
run without the check line), verify_fail, config_mismatch (wrong CONFIG, no CONFIG, or a block
in rejected/), no_commits (MCATS block without 'Commits:'), unknown_bench, unknown_label.

Exit status: 0 every check PASS; 1 some check FAILs (each FAIL is printed on stderr);
2 bad arguments, or none of the requested experiments has a directory.
"""
import argparse
import bisect
import collections
import csv
import glob
import json
import math
import os
import re
import shlex
import signal
import statistics
import sys

sys.dont_write_bytecode = True
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

import simulation_function as sf  # noqa: E402
from scripts.revision import check_swdbg, revlib, rev_run  # noqa: E402
from scripts.revision import experiments as ex  # noqa: E402
from scripts.revision.inputs import LONG_INPUTS  # noqa: E402

# Instrumentation flags every run of an experiment is built with (experiments.build).
# tests/revision/test_parse_revision.py checks this table against the registry.
EXP_EXTRA = {'E1': (ex.MP,), 'E2': (ex.SWDBG,), 'E3': (ex.LAT,), 'E4': (ex.TS,), 'E5': (),
             'E6abl': (), 'E6m4': (), 'E6m6': (), 'E7': (ex.TS,), 'E8': (), 'E9cmax': ()}
EXPERIMENTS = list(ex.EXPERIMENTS)

KEY_COLS = ['exp', 'host', 'label', 'tag', 'cmax', 'bench', 'threads', 'run_idx', 'run_id', 'ok']
RUN_COLS = ['exp', 'host', 'label', 'tag', 'cmax', 'bench', 'threads', 'run_idx', 'time_s',
            'committed', 'aborted', 'ok', 'fail_reason', 'detail', 'tput_mid50', 'tput_last50',
            'calib_end_s', 'settle_s', 'tuning_cycles', 'source', 'log', 'block', 'run_id', 'cmd']
FAIL_COLS = ['exp', 'host', 'label', 'tag', 'cmax', 'bench', 'threads', 'required', 'n_blocks',
             'n_ok', 'n_failed', 'fail_rate', 'reasons']
LAT_COLS = KEY_COLS + ['metric', 'n', 'mean', 'p50', 'p90', 'p99', 'p999', 'max']
LATH_COLS = KEY_COLS + ['metric', 'idx', 'lo', 'hi', 'count']
TS_COLS = KEY_COLS + ['t_us', 'commits', 'aborts', 'extra1', 'extra2']
SWDBG_COLS = KEY_COLS + ['resumes', 'n_cor', 'resumes_min', 'resumes_sum'] + check_swdbg.SCALAR_KEYS
PSCR_COLS = KEY_COLS + ['switch_count', 'commit_after_switch', 'pscr']
MB_COLS = ['host', 'bench', 'variant', 'param', 'median', 'iqr', 'unit', 'median_tsc_ticks']
M4_COLS = ['host', 'tag', 'policy', 'cmax', 'rw', 'r', 'w', 'n_r', 'n_w', 'n_check',
           'm1_switch_ns', 'm2_decide_ns', 'm2_variant', 'm3_check_hot_ns', 'm3_copy_r_hot_ns',
           'm3_copy_w_hot_ns', 'm1_rand_ns', 'pred_hot_ns', 'm3_check_cold_ns',
           'm3_copy_r_cold_ns', 'm3_copy_w_cold_ns', 'pred_cold_ns', 't_switch_med_s',
           't_suicide_med_s', 'aborts_switch_med', 'n_switch', 'n_suicide', 'spread_switch',
           'spread_suicide', 'delta_meas_ns', 'rel_err', 'verdict', 'note']
M4_SPREAD_NOTE = 0.10        # (max - min) / median above this is noted (a transient slowdown?)
META_COLS = ['exp', 'host', 'key', 'value']
CHECK_COLS = ['check', 'subject', 'verdict', 'detail']
META_KEYS = ['runner', 'profile', 'runs_required', 'new_default', 'yada_fix', 'yada_fix_mcats',
             'pin_cpu', 'timeout_s', 'date', 'hostname']

M4_TOLERANCE = 0.25
TS_CPU_LIMIT = 0.01          # §8.6: sampler CPU < 1% (of its own lifetime, i.e. of one core)
CALIB_WINDOW = 10            # tuning cycles
CALIB_TOL = 1                # max_admitted within ±1
BENCH_ORDER = ['bayes', 'genome', 'intruder', 'kmeans_low', 'kmeans_high', 'labyrinth', 'ssca2',
               'vacation_low', 'vacation_high', 'yada']

LOG_NAME_RE = re.compile(r'^(?P<label>.+?)(?:_cmax(?P<cmax>\d+))?_(?P<threads>\d+)\.stm$')
COMMITTED_RE = re.compile(r'committed:(\d+), aborted:(\d+)')             # thread.c, TM_STATISTICS3
MCATS_COMMITS_RE = re.compile(r'Commits:\s*(\d+)')                         # MCATS tm.h
MCATS_ABORTS_RE = re.compile(r'Aborts:\s*(\d+)')
LAT_SUM_RE = re.compile(r'^LAT_SUMMARY metric=(\w+) n=(\d+) mean=([0-9.]+) p50=(\d+) p90=(\d+) '
                        r'p99=(\d+) p999=(\d+) max=(\d+)[ \t]*$', re.M)
LAT_HIST_RE = re.compile(r'^LAT_HIST metric=(\w+)(?: ([0-9:,]*))?[ \t]*$', re.M)
TS_BEGIN_RE = re.compile(r'TS_BEGIN interval_us=(\d+)')       # MCATS prints it mid-line
TS_ROW_RE = re.compile(r'^TS (\d+) (\d+) (\d+)((?: -?\d+)*)[ \t]*$', re.M)
TS_END_RE = re.compile(r'^TS_END[ \t]*$', re.M)
TS_CPU_RE = re.compile(r'^TS_CPU_US=(\d+)[ \t]*$', re.M)
PSCR_FIELDS = [('switch_count', re.compile(r'^Total Switch Count: (\d+)[ \t]*$', re.M), int),
               ('commit_after_switch', re.compile(r'^Total Commit After Switch: (\d+)[ \t]*$', re.M), int),
               ('pscr', re.compile(r'^PSCR: ([0-9.]+)[ \t]*$', re.M), float)]
TXB_VERIFY_RE = re.compile(r'^txbench verify: (PASS|FAIL)(.*)$', re.M)
TXB_HASH_RE = re.compile(r'^access_hash=(0x[0-9a-fA-F]+)', re.M)
GENOME_RE = re.compile(r'Sequence matches gene: (yes|no)')


def fmt(x):
    """CSV cell: '' for None/NaN, compact floats."""
    if x is None:
        return ''
    if isinstance(x, bool):
        return 'True' if x else 'False'
    if isinstance(x, float):
        if math.isnan(x):
            return ''
        return repr(round(x, 9)) if abs(x) < 1e15 else repr(x)
    return x


def write_csv(path, cols, rows):
    with open(path, 'w', newline='') as f:
        w = csv.writer(f)
        w.writerow(cols)
        for r in rows:
            w.writerow([fmt(r.get(c)) for c in cols])


# ---------------------------------------------------------------------------------------
# Benchmark identity (from the command, via BENCHMARK_MAP / LONG_INPUTS / txbench flags)
# ---------------------------------------------------------------------------------------

_PATH_PREFIX = re.compile(r'^(?:.*/)?stamp(?:-master)?/')


def _norm(binary_tok, args):
    binary = os.path.basename(binary_tok)
    return (binary,) + tuple(_PATH_PREFIX.sub('', a) for a in args)


def split_threads(cmd, threads):
    """(binary, args...) of a logged command with its thread count removed. STAMP commands
    end in ' <threads>' (simulation_function.run_tests), MCATS commands in '-t<threads>'
    (mcats_run.build_command). Input paths lose their .../stamp/ or stamp-master/ prefix, so
    the MCATS and SwitchSTM forms of one benchmark normalise to the same tuple. None if the
    command does not end in the thread count."""
    toks = shlex.split(cmd)
    if len(toks) < 2:
        return None
    last = toks[-1]
    if last == str(threads):
        return _norm(toks[0], toks[1:-1])
    m = re.fullmatch(r'(-[A-Za-z])(\d+)', last)
    if m and int(m.group(2)) == int(threads):
        return _norm(toks[0], toks[1:-1] + [m.group(1)])
    return None


def _template(cmd):
    toks = shlex.split(cmd)
    return _norm(toks[0], toks[1:])


_BENCH_TABLE = None


def bench_table():
    global _BENCH_TABLE
    if _BENCH_TABLE is None:
        t = {}
        for name, cmd in sf.BENCHMARK_MAP.items():
            if name != 'txbench':
                t[_template(cmd)] = name
        for name, args in LONG_INPUTS.items():
            binary = name.split('_')[0]
            t[_template(f'./{binary}/{binary} {args}')] = f'{name}_long'
        _BENCH_TABLE = t
    return _BENCH_TABLE


TXB_FLAGS = {'r': 8, 'w': 8, 's': 14, 'z': 0, 'T': 1000000, 'F': 0, 'c': 1, 'u': 0}


def txbench_params(norm):
    """txbench flags of a normalised command (defaults as txbench.c's P)."""
    p = dict(TXB_FLAGS)
    p['e'] = 0
    for a in norm[1:]:
        m = re.fullmatch(r'-([A-Za-z])(-?\d*)', a)
        if not m:
            continue
        k, v = m.group(1), m.group(2)
        if k == 'e':
            p['e'] = 1
        elif k in p and v != '':
            p[k] = int(v)
    return p


def txbench_name(p):
    """Bench name as experiments.build names it: txbench_rw<R+W>_F<k> (forced aborts, M4) or
    txbench_rw<R+W>_s<log2S>_z<theta*100> (M6), plus any non-default chain/work flags."""
    rw = p['r'] + p['w']
    name = f"txbench_rw{rw}_F{p['F']}" if p['F'] else f"txbench_rw{rw}_s{p['s']}_z{p['z']}"
    for k in ('c', 'u'):
        if p[k] != TXB_FLAGS[k]:
            name += f'_{k}{p[k]}'
    if p['e']:
        name += '_e'
    return name


def identify_bench(cmd, threads):
    norm = split_threads(cmd, threads)
    if norm is None:
        return None
    if norm[0] == 'txbench':
        return txbench_name(txbench_params(norm))
    return bench_table().get(norm)


# ---------------------------------------------------------------------------------------
# Record parsers
# ---------------------------------------------------------------------------------------

def lat_bucket_bounds(idx):
    """[lo, hi] of LAT_HIST bucket idx (tinySTM/src/lat_hist.c: values < 32 exact, then
    floor(log2 v) major buckets of 32 sub-buckets)."""
    if idx < 32:
        return idx, idx
    major = (idx - 32) // 32 + 5
    sub = (idx - 32) % 32
    lo = (32 + sub) << (major - 5)
    return lo, lo + (1 << (major - 5)) - 1


def hist_quantile(buckets, q, vmax):
    """lat_hist_quantile on {idx: count}: upper bound of the bucket holding rank ceil(q*n),
    capped at the exact max."""
    n = sum(buckets.values())
    if n == 0:
        return 0
    if q >= 1.0:
        return vmax
    rank = max(1, math.ceil(q * n))
    cum = 0
    for idx in sorted(buckets):
        cum += buckets[idx]
        if cum >= rank:
            return min(lat_bucket_bounds(idx)[1], vmax)
    return vmax


def parse_lat(text):
    """({metric: summary dict}, {metric: {idx: count}}, problems)."""
    summ, hist, problems = {}, {}, []
    for m in LAT_SUM_RE.finditer(text):
        if m.group(1) in summ:
            problems.append(f'two LAT_SUMMARY metric={m.group(1)} records')
        summ[m.group(1)] = {'n': int(m.group(2)), 'mean': float(m.group(3)),
                            'p50': int(m.group(4)), 'p90': int(m.group(5)), 'p99': int(m.group(6)),
                            'p999': int(m.group(7)), 'max': int(m.group(8))}
    for m in LAT_HIST_RE.finditer(text):
        b = {}
        for item in filter(None, (m.group(2) or '').split(',')):
            try:                      # a truncated record (died while flushing) is a problem
                i, c = item.split(':')
                i, c = int(i), int(c)
            except ValueError:
                problems.append(f'malformed LAT_HIST metric={m.group(1)} item {item!r}')
                continue
            b[i] = b.get(i, 0) + c
        if m.group(1) in hist:
            problems.append(f'two LAT_HIST metric={m.group(1)} records')
        hist[m.group(1)] = b
    if re.search(r'^LAT_SUMMARY', text, re.M) and len(summ) != len(re.findall(r'^LAT_SUMMARY', text, re.M)):
        problems.append('malformed LAT_SUMMARY line')
    return summ, hist, problems


def parse_ts(text):
    """Throughput samples. Returns None without any TS record, else a dict with
    interval_us, rows [(t_us, commits, aborts, extra...)], cpu_us and format problems.
    TS_BEGIN may follow other output on its line (MCATS prints a literal '\\n' instead of a
    newline before it); TS_CPU_US comes after TS_END."""
    b = TS_BEGIN_RE.search(text)
    rows_m = list(TS_ROW_RE.finditer(text))
    e = TS_END_RE.search(text)
    c = TS_CPU_RE.search(text)
    if not (b or rows_m or e or c):
        return None
    problems = []
    rows = [tuple(int(x) for x in m.group(0).split()[1:]) for m in rows_m]
    if not b:
        problems.append('no TS_BEGIN')
    if not e:
        problems.append('no TS_END')
    if c is None:
        problems.append('no TS_CPU_US')
    if not rows:
        problems.append('no TS samples')
    if b and e and rows_m and not (b.end() <= rows_m[0].start() and rows_m[-1].end() <= e.start()):
        problems.append('TS samples outside TS_BEGIN..TS_END')
    if e and c and c.start() < e.end():
        problems.append('TS_CPU_US before TS_END')
    if len({len(r) for r in rows}) > 1:
        problems.append('TS rows with different column counts')
    if any(rows[i][0] < rows[i - 1][0] or rows[i][1] < rows[i - 1][1]
           for i in range(1, len(rows))):
        problems.append('TS time or commits decrease')
    return {'interval_us': int(b.group(1)) if b else None, 'rows': rows,
            'cpu_us': int(c.group(1)) if c else None, 'problems': problems}


def parse_pscr(text):
    """{'switch_count', 'commit_after_switch', 'pscr'} or None; ValueError if partial/repeated."""
    found = {k: [conv(m.group(1)) for m in rx.finditer(text)] for k, rx, conv in PSCR_FIELDS}
    if not any(found.values()):
        return None
    bad = [k for k, v in found.items() if len(v) != 1]
    if bad:
        raise ValueError('PSCR record incomplete or repeated: ' +
                         ', '.join(f'{k} x{len(found[k])}' for k in bad))
    return {k: v[0] for k, v in found.items()}


# ---------------------------------------------------------------------------------------
# Steady-state metrics (E4/E7)
# ---------------------------------------------------------------------------------------

def active_span(samples):
    """(t_start, t_end) in us: from the last sample before commits first increase to the
    sample where they last increase. samples: [(t_us, commits), ...]. None if commits never
    increase."""
    first = last = None
    for i in range(1, len(samples)):
        if samples[i][1] > samples[i - 1][1]:
            if first is None:
                first = i - 1
            last = i
    if first is None:
        return None
    return samples[first][0], samples[last][0]


def commits_at(samples, t):
    """Cumulative commits at time t, linearly interpolated between samples."""
    ts = [s[0] for s in samples]
    i = bisect.bisect_right(ts, t)
    if i == 0:
        return float(samples[0][1])
    if i >= len(samples):
        return float(samples[-1][1])
    (t0, c0), (t1, c1) = samples[i - 1][:2], samples[i][:2]
    if t1 == t0:
        return float(c1)
    return c0 + (c1 - c0) * (t - t0) / (t1 - t0)


def window_tput(samples, t0, t1):
    if t1 <= t0:
        return float('nan')
    return (commits_at(samples, t1) - commits_at(samples, t0)) / ((t1 - t0) / 1e6)


def steady_state(samples):
    """{'tput_mid50', 'tput_last50'} in commits/s over the middle 50% and the last 50% of
    the active span (spec §6 E4); NaN without an active span."""
    span = active_span(samples)
    if span is None:
        return {'tput_mid50': float('nan'), 'tput_last50': float('nan')}
    a, b = span
    d = b - a
    return {'tput_mid50': window_tput(samples, a + 0.25 * d, a + 0.75 * d),
            'tput_last50': window_tput(samples, a + 0.5 * d, b)}


def calib_end(samples, window=CALIB_WINDOW, tol=CALIB_TOL):
    """MCATS calibration end in seconds: the time of the first sample after which
    max_admitted stays within ±tol of that sample's value for `window` tuning cycles (every
    later sample up to and including the first one `window` cycles on is checked); NaN if
    that never happens. samples: [(t_us, max_admitted, tuning_cycles), ...]."""
    k_end = samples[-1][2] if samples else 0
    for i, (t, v, k) in enumerate(samples):
        if k + window > k_end:                      # cycles only grow: no later start can make it
            break
        reached = False
        for t2, v2, k2 in samples[i + 1:]:
            if abs(v2 - v) > tol:
                break
            if k2 >= k + window:
                reached = True
                break
        if reached:
            return t / 1e6
    return float('nan')


def settle(samples, window=CALIB_WINDOW, tol=CALIB_TOL):
    """MCATS settling time in seconds: the start of the final stretch in which max_admitted
    stays within ±tol of its value at the stretch's first sample until the end of the run,
    provided that stretch spans at least `window` tuning cycles; NaN ('never') otherwise.
    Unlike calib_end (the first ±tol window, which a tuner that has not moved yet satisfies),
    this says whether the tuner converged."""
    n = len(samples)
    if n == 0:
        return float('nan')
    hi, lo = [0] * n, [0] * n                       # suffix max / min of max_admitted
    hi[-1] = lo[-1] = samples[-1][1]
    for i in range(n - 2, -1, -1):
        hi[i] = max(hi[i + 1], samples[i][1])
        lo[i] = min(lo[i + 1], samples[i][1])
    k_end = samples[-1][2]
    for i, (t, v, k) in enumerate(samples):     # earliest start that holds to the end
        if hi[i] - v <= tol and v - lo[i] <= tol:
            return t / 1e6 if k_end - k >= window else float('nan')
    return float('nan')


# ---------------------------------------------------------------------------------------
# M4 (ruling R18)
# ---------------------------------------------------------------------------------------

M64 = (1 << 64) - 1
STRIPE_WORDS = 4   # LOCK_SHIFT = 3 + LOCK_SHIFT_EXTRA(2): one lock per 32 bytes = 4 longs;
                   # g_array is 64-byte aligned, so slot i is in stripe i // 4


def _xs(x):
    x ^= (x << 13) & M64
    x ^= x >> 7
    x ^= (x << 17) & M64
    return x


def txbench_set_sizes(r, w, log2s, theta_x100=0, chain=1, sample_tasks=512):
    """Mean read-set and write-set sizes (n_r, n_w) of a txbench task transaction at the
    forced abort, over the first sample_tasks task ids (txbench.c's task-seeded xorshift64).
    A task tx does r reads, then per transfer: read s, write s, read d, write d, then reads
    and writes its done-bitmap word. TinySTM WRITE_BACK_ETL (CM != MODULAR,
    stm_wbetl_read_invisible / stm_wbetl_write): a read whose lock stripe this tx already
    write-locked is served from the write set and adds no read-set entry, every other read
    adds one (no NO_DUPLICATES_IN_RW_SETS); a write adds a write-set entry unless the same
    address was already written. The done word lives in another array, so its stripe is
    taken as distinct from the g_array stripes (a lock-table alias has probability below
    2W / 2^20). Uniform indices only (E6m4 uses -z0)."""
    if theta_x100 != 0 or chain != 1:
        raise ValueError('txbench_set_sizes models uniform (-z0), chain=1 runs only')
    S = 1 << log2s
    tot_r = tot_w = 0
    for task in range(sample_tasks):
        s = ((task + 1) * 0x9E3779B97F4A7C15) & M64
        for _ in range(4):
            s = _xs(s)

        def draw():
            nonlocal s
            s = _xs(s)
            return s % S
        n_r = n_w = 0
        locked, written = set(), set()
        for _ in range(r):
            draw_i = draw()
            if draw_i // STRIPE_WORDS not in locked:
                n_r += 1
        for _ in range(w):
            a = draw()
            b = draw()
            while b == a:
                b = draw()
            for addr in (a, b):
                if addr // STRIPE_WORDS not in locked:      # read
                    n_r += 1
                if addr not in written:                     # write
                    n_w += 1
                    written.add(addr)
                locked.add(addr // STRIPE_WORDS)
        n_r += 1                                            # done-bitmap word: read
        n_w += 1                                            # and write
        tot_r += n_r
        tot_w += n_w
    return tot_r / sample_tasks, tot_w / sample_tasks


def interp_loglog(points, n):
    """Cost at N from {N: cost}: linear in log(cost) vs log(N) between adjacent measured
    points (a power law per segment); outside the measured range the nearest segment's power
    law is extended. Returns (value, extrapolated)."""
    xs = sorted(points)
    if n <= 0:
        return 0.0, True
    if not xs:
        raise KeyError('no points')
    if n in points:
        return points[n], False
    if len(xs) == 1:
        return points[xs[0]] * n / xs[0], True
    i = bisect.bisect_left(xs, n)
    i = min(max(i, 1), len(xs) - 1)
    x0, x1 = xs[i - 1], xs[i]
    y0, y1 = points[x0], points[x1]
    slope = (math.log(y1) - math.log(y0)) / (math.log(x1) - math.log(x0))
    return math.exp(math.log(y0) + slope * (math.log(n) - math.log(x0))), not (x0 <= n <= x1)


def mb_lookup(mb, bench, variant, param):
    key = (bench, variant, str(param))
    if key not in mb:
        raise KeyError(f'mb.csv has no {bench},{variant},{param} row')
    return mb[key]


def mb_curve(mb, bench, variant):
    pts = {float(p): v for (b, var, p), v in mb.items() if b == bench and var == variant}
    if not pts:
        raise KeyError(f'mb.csv has no {bench},{variant} rows')
    return pts


def m4_predict(mb, policy_id, cmax, n_r, n_w):
    """Ruling R18: Δ_pred = m1(aco_private_stack, cmax) + m2(policy, cmax)
    + m3(check, (n_r+n_w)/2) + m3(copy, n_r) + m3(copy, n_w) + m1(rand_call), with m2
    policy<n> for policies 0-3 and policy<n>_hit0 for 4-6. The check term is
    int_stm_prepare's scan (0-3) or one candidate's switcher precheck (4-6); m3 check(N)
    scans N entries of each pred set, so N = (n_r+n_w)/2. Hot and cold variants. mb maps
    (bench, variant, param) to the median in ns."""
    m2_var = f'policy{policy_id}' if policy_id < 4 else f'policy{policy_id}_hit0'
    n_check = (n_r + n_w) / 2.0
    d = {'m1_switch_ns': mb_lookup(mb, 'm1', 'aco_private_stack', cmax),
         'm2_decide_ns': mb_lookup(mb, 'm2', m2_var, cmax), 'm2_variant': m2_var,
         'm1_rand_ns': mb_lookup(mb, 'm1', 'rand_call', 0), 'n_check': n_check}
    extrap = []
    for temp in ('hot', 'cold'):
        for term, variant, n in (('check', f'check_{temp}', n_check), ('copy_r', f'copy_{temp}', n_r),
                                 ('copy_w', f'copy_{temp}', n_w)):
            v, x = interp_loglog(mb_curve(mb, 'm3', variant), n)
            d[f'm3_{term}_{temp}_ns'] = v
            if x:
                extrap.append(f'{variant}(N={n:g})')
        d[f'pred_{temp}_ns'] = (d['m1_switch_ns'] + d['m2_decide_ns'] + d['m1_rand_ns'] +
                                d[f'm3_check_{temp}_ns'] + d[f'm3_copy_r_{temp}_ns'] +
                                d[f'm3_copy_w_{temp}_ns'])
    d['extrapolated'] = extrap
    return d


def m4_verdict(delta_meas, delta_pred, tol=M4_TOLERANCE):
    """(PASS?, relative error) for |Δ_meas − Δ_pred| / Δ_pred ≤ tol."""
    rel = (delta_meas - delta_pred) / delta_pred
    return abs(rel) <= tol, rel


def read_mb(path):
    """({(bench, variant, param): median}, rows, problems) of a run_all.sh mb.csv."""
    mb, rows, problems = {}, [], []
    with open(path) as f:
        for ln, line in enumerate(f, 1):
            line = line.strip()
            if not line or line.startswith('#'):
                continue
            parts = line.split(',')
            if len(parts) != 7 or parts[0] != 'MB':
                problems.append(f'line {ln}: {line[:60]!r}')
                continue
            try:
                med, iqr, ticks = float(parts[4]), float(parts[5]), float(parts[6])
            except ValueError:
                problems.append(f'line {ln}: non-numeric {line[:60]!r}')
                continue
            _, bench, variant, param = parts[:4]
            if (bench, variant, param) in mb:
                problems.append(f'line {ln}: duplicate {bench},{variant},{param}')
            mb[(bench, variant, param)] = med
            rows.append({'bench': bench, 'variant': variant, 'param': param, 'median': med,
                         'iqr': iqr, 'unit': 'KB' if bench == 'm5' else 'ns',
                         'median_tsc_ticks': ticks})
    return mb, rows, problems


# ---------------------------------------------------------------------------------------
# Checks
# ---------------------------------------------------------------------------------------

class Checks:
    """Per-run check results, aggregated into one row per (check, subject)."""

    def __init__(self):
        self.res = collections.OrderedDict()

    def add(self, check, subject, ok, msg=''):
        self.res.setdefault((check, subject), []).append((bool(ok), msg))

    def rows(self):
        out = []
        for (check, subject), items in self.res.items():
            bad = [m for ok, m in items if not ok]
            if bad:
                more = f' ... (+{len(bad) - 6} more)' if len(bad) > 6 else ''
                detail = f'{len(bad)} of {len(items)} FAIL: ' + '; '.join(bad[:6]) + more
            else:
                msgs = [m for _, m in items if m]
                detail = f'{len(items)} ok' + (': ' + '; '.join(msgs[:3]) if msgs else '')
            out.append({'check': check, 'subject': subject, 'verdict': 'FAIL' if bad else 'PASS',
                        'detail': detail})
        return out


def untuned_notes(runs):
    """One 'NOTE mcats_untuned ...' line per (exp, host, bench, threads) with complete MCATS runs
    that finished no tuning cycle (runs.csv tuning_cycles = 0). Such a run measured a constant
    admission limit, not adaptive MCATS. It is a property of MCATS and its configuration, not a
    defect of the run, so it is a note and not a check (final review 2, I-1): with stmMCATS's own
    confs it is certain wherever TX_PER_CYCLE < threads, because stm_init divides the two as
    integers and a per-thread quota of 0 is never reached."""
    groups = collections.OrderedDict()
    for r in runs:
        if r['ok'] and r.get('tuning_cycles') is not None:
            groups.setdefault((r['exp'], r['host'], r['bench'], r['threads']), []).append(r['tuning_cycles'])
    return [f'NOTE mcats_untuned {exp}/{host} {bench} t={threads}: no tuning cycle in '
            f'{sum(1 for c in cyc if c == 0)} of {len(cyc)} complete runs (the admission limit was '
            'never adjusted in those)'
            for (exp, host, bench, threads), cyc in groups.items() if 0 in cyc]


def classify(status, text, is_mcats, bench):
    """(ok, fail_reason, detail) from rev_run.block_status's status and the block text (R13).
    A wrong CONFIG wins; otherwise the program's own verdict (txbench verify: FAIL, 'Sequence
    matches gene: no') is preferred over the exit status it causes."""
    if status == 'ok':
        if bench and bench.split('_')[0] == 'genome' and not is_mcats and \
                not GENOME_RE.search(text):
            return False, 'genome_mismatch', "no 'Sequence matches gene:' line"
        return True, '', ''
    if status == 'config_mismatch':
        return False, 'config_mismatch', status
    m = TXB_VERIFY_RE.search(text)
    if m and m.group(1) == 'FAIL':
        return False, 'verify_fail', ('txbench verify: FAIL' + m.group(2)).strip()
    if 'Sequence matches gene: no' in text:
        return False, 'genome_mismatch', 'Sequence matches gene: no'
    if status == 'timeout':
        return False, 'timeout', 'timeout'
    m = re.fullmatch(r'exit=(-?\d+)', status)
    if m:
        n = int(m.group(1))
        if n < 0 or n >= 128:                       # killed by a signal (-N, or 128+N via a shell)
            sig = -n if n < 0 else n - 128
            try:
                name = signal.Signals(sig).name
            except ValueError:
                name = f'signal {sig}'
            return False, 'crash', f'{status} ({name})'
        return False, 'run_failed', status
    if status in ('exec_failed', 'error'):
        return False, 'run_failed', status
    if status in ('no_time', 'verify_fail', 'genome_mismatch', 'no_commits'):
        return False, status, status
    return False, 'run_failed', status


def subject_of(r):
    return f"{r['exp']}/{r['host']}/{r['tag']}/{r['bench']}/t{r['threads']}"


# ---------------------------------------------------------------------------------------
# Parsing one <exp>/<host> directory
# ---------------------------------------------------------------------------------------

class Parsed:
    def __init__(self):
        self.runs, self.lat, self.lath, self.ts = [], [], [], []
        self.swdbg, self.pscr, self.mb, self.m4, self.meta = [], [], [], [], []
        self.checks = Checks()


def _read(path):
    with open(path, errors='replace') as f:
        return f.read()


def read_meta(d):
    try:
        with open(os.path.join(d, 'meta.json')) as f:
            m = json.load(f)
        return m if isinstance(m, dict) else None
    except (OSError, ValueError):
        return None


def parse_log_name(name):
    m = LOG_NAME_RE.match(name)
    if not m:
        return None
    return m.group('label'), (int(m.group('cmax')) if m.group('cmax') else None), int(m.group('threads'))


def expected_cfg(exp, label, cmax, bench, cmd, threads):
    policy, ci = ex.parse_label(label)
    run = ex.Run(label, policy, ci, cmax, list(EXP_EXTRA[exp]), bench or '?', cmd, threads)
    return ex.expected_config_for(run)


def parse_block(exp, host, logrel, block_no, cmd, text, label, cmax, threads, source, P):
    """One 'Executing:' block -> a runs.csv row (and its records into P)."""
    is_mcats = ex.is_mcats_cmd(cmd)
    bench = identify_bench(cmd, threads)
    policy = None
    try:
        policy, _ = ex.parse_label(label)
        label_ok = True
    except ValueError:
        label_ok = False
    tag = label if (policy is None or cmax == ex.DEFAULT_CMAX) else f'{label}_cmax{cmax}'
    row = {'exp': exp, 'host': host, 'label': label, 'tag': tag,
           'cmax': cmax if policy else None, 'bench': bench or f'unknown:{os.path.basename(cmd.split()[0])}',
           'threads': threads, 'source': source, 'log': logrel, 'block': block_no,
           'run_id': f'{exp}/{host}/{logrel}#{block_no}', 'cmd': cmd,
           'time_s': None, 'committed': None, 'aborted': None,
           'tput_mid50': None, 'tput_last50': None, 'calib_end_s': None, 'settle_s': None,
           'tuning_cycles': None}
    subj = subject_of(row)
    C = P.checks
    C.add('bench', f'{exp}/{host}/{logrel}', bench is not None,
          '' if bench else f'block {block_no}: unknown command {cmd!r}')
    cfg_got = revlib.parse_config_line(text)
    cfg_exp = None
    if label_ok:
        cfg_exp = expected_cfg(exp, label, cmax, bench, cmd, threads)
    else:
        C.add('label', f'{exp}/{host}/{logrel}', False, f'unknown label {label!r}')
    # completeness and failure reason: rev_run's rules, refined to the R13 vocabulary
    if not label_ok:
        ok, reason, detail = False, 'unknown_label', f'unknown label {label!r}'
    elif bench is None:
        ok, reason, detail = False, 'unknown_bench', 'command not identified'
    elif source == 'rejected':
        ok, reason, detail = False, 'config_mismatch', 'block in rejected/'
        if cfg_got:
            diff = rev_run.config_diff(cfg_exp, cfg_got)
            detail += '; CONFIG ' + ', '.join(f'{k}={cfg_got.get(k, "<none>")} (expected {cfg_exp[k]})'
                                              for k in diff)
    else:
        try:
            status = rev_run.block_status(cmd, text, cfg_exp)
        except KeyError as e:                       # no time pattern for this binary
            status = 'no_time'
            C.add('bench', f'{exp}/{host}/{logrel}', False, str(e))
        ok, reason, detail = classify(status, text, is_mcats, bench)
        if reason == 'config_mismatch' and cfg_got:
            diff = rev_run.config_diff(cfg_exp, cfg_got)
            detail = 'CONFIG ' + ', '.join(f'{k}={cfg_got.get(k, "<none>")} (expected {cfg_exp[k]})'
                                           for k in diff) if diff else detail
        elif reason == 'config_mismatch':
            detail = 'no CONFIG: line'
    row.update(ok=ok, fail_reason=reason, detail=detail)
    # CONFIG vs label, for every block that printed one
    if cfg_exp is not None and (cfg_got or source == 'rejected'):
        diff = rev_run.config_diff(cfg_exp, cfg_got)
        C.add('config', subj, not diff,
              f'{row["run_id"]}: ' + ', '.join(f'{k}={cfg_got.get(k, "<none>")} expected {cfg_exp[k]}'
                                               for k in diff) if diff else '')
    # time and counters
    try:
        m = re.search(ex.time_pattern(cmd), text)
        row['time_s'] = float(m.group(1)) if m else None
    except KeyError:
        pass
    if is_mcats:
        mc, ma = MCATS_COMMITS_RE.findall(text), MCATS_ABORTS_RE.findall(text)
        if mc:
            row['committed'] = sum(int(x) for x in mc)
        if ma:
            row['aborted'] = sum(int(x) for x in ma)
    else:
        st = COMMITTED_RE.findall(text)
        if st:
            row['committed'] = sum(int(c) for c, _ in st)
            row['aborted'] = sum(int(a) for _, a in st)
            if len(st) > 1:
                row['detail'] = (row['detail'] + '; ' if row['detail'] else '') + \
                    f'{len(st)} committed: lines summed'
    key = {k: row[k] for k in ('exp', 'host', 'label', 'tag', 'cmax', 'bench', 'threads', 'run_id', 'ok')}
    cfg = cfg_got or {}
    present = []
    # genome check (stamp-master genome only: MCATS's genome has the check line commented out)
    if bench and bench.split('_')[0] == 'genome' and not is_mcats:
        g = GENOME_RE.search(text)
        if g or ok:
            C.add('genome', subj, bool(g) and g.group(1) == 'yes',
                  f'{row["run_id"]}: ' + (f'Sequence matches gene: {g.group(1)}' if g else 'no check line'))
    # txbench
    if bench and bench.startswith('txbench'):
        v = TXB_VERIFY_RE.search(text)
        if v or ok:
            C.add('txbench_verify', subj, bool(v) and v.group(1) == 'PASS',
                  f'{row["run_id"]}: ' + (('verify: ' + v.group(1) + v.group(2)) if v else 'no verify line'))
        h = TXB_HASH_RE.search(text)
        row['_hash'] = h.group(1).lower() if h else None
        if ok and not h:
            C.add('txbench_hash', f'{exp}/{host}/{bench}', False, f'{row["run_id"]}: no access_hash')
    # LAT
    summ, hist, lprob = parse_lat(text)
    if summ or hist or lprob:
        present.append('LAT')
        for metric, s in summ.items():
            P.lat.append(dict(key, metric=metric, **s))
        for metric, b in hist.items():
            for idx in sorted(b):
                lo, hi = lat_bucket_bounds(idx)
                P.lath.append(dict(key, metric=metric, idx=idx, lo=lo, hi=hi, count=b[idx]))
        msgs = list(lprob)
        if set(summ) != {'L', 'A', 'W', 'S'} or set(hist) != {'L', 'A', 'W', 'S'}:
            msgs.append(f'LAT metrics summary={sorted(summ)} hist={sorted(hist)}')
        if row['committed'] is None:
            msgs.append('no committed: line')
        for metric, s in summ.items():
            if row['committed'] is not None and s['n'] != row['committed']:
                msgs.append(f'{metric}: n={s["n"]} != committed={row["committed"]}')
            if metric in hist and sum(hist[metric].values()) != s['n']:
                msgs.append(f'{metric}: histogram holds {sum(hist[metric].values())} != n={s["n"]}')
        C.add('lat_n_committed', subj, not msgs, f'{row["run_id"]}: ' + '; '.join(msgs) if msgs else '')
        nonswitch = cfg.get('SWITCH_STM') == '0' if cfg else (label_ok and policy is None)
        if nonswitch:
            bad = [f'{m} mean={summ[m]["mean"]} max={summ[m]["max"]}' if m in summ else f'{m} missing'
                   for m in ('W', 'S') if m not in summ or summ[m]['max'] != 0 or summ[m]['mean'] != 0]
            C.add('lat_nonswitch_WS_zero', subj, not bad, f'{row["run_id"]}: ' + '; '.join(bad) if bad else '')
        if 'L' in summ and 'W' in summ:
            L, W = summ['L'], summ['W']
            bad = [k for k in ('mean', 'p50', 'p90', 'p99', 'p999', 'max') if W[k] > L[k]]
            C.add('lat_L_ge_W', subj, not bad,
                  f'{row["run_id"]}: W > L at ' + ', '.join(f'{k} ({W[k]} > {L[k]})' for k in bad) if bad else '')
    # TS
    ts = parse_ts(text)
    if ts is not None:
        present.append('TS')
        for r in ts['rows']:
            P.ts.append(dict(key, t_us=r[0], commits=r[1], aborts=r[2],
                             extra1=r[3] if len(r) > 3 else None, extra2=r[4] if len(r) > 4 else None))
        msgs = list(ts['problems'])
        if ts['rows']:
            last = ts['rows'][-1]
            if row['committed'] is None:
                msgs.append('no committed count')
            elif last[1] != row['committed']:
                msgs.append(f'last TS commits={last[1]} != committed={row["committed"]}')
            ab = '' if row['aborted'] is None or last[2] == row['aborted'] else \
                f' (aborts {last[2]} vs {row["aborted"]})'
            C.add('ts_last_committed', subj, not msgs,
                  f'{row["run_id"]}: ' + '; '.join(msgs) if msgs else ab.strip())
            if ts['cpu_us'] is not None and last[0] > 0:
                frac = ts['cpu_us'] / last[0]
                C.add('ts_sampler_cpu', subj, frac < TS_CPU_LIMIT,
                      f'{row["run_id"]}: sampler CPU {100 * frac:.3f}% of {last[0] / 1e6:.2f} s'
                      if frac >= TS_CPU_LIMIT else '')
            ss = steady_state([(r[0], r[1]) for r in ts['rows']])
            row.update(ss)
            if is_mcats and len(last) >= 5:
                mc = [(r[0], r[3], r[4]) for r in ts['rows']]
                row['calib_end_s'] = calib_end(mc)
                row['settle_s'] = settle(mc)
                row['tuning_cycles'] = last[4]
        else:
            C.add('ts_last_committed', subj, False, f'{row["run_id"]}: ' + '; '.join(msgs))
    # SWDBG
    recs = check_swdbg.parse_all_swdbg(text)
    if recs or re.search(r'^SWDBG', text, re.M):
        present.append('SWDBG')
        if len(recs) != 1 or len(re.findall(r'^SWDBG', text, re.M)) != 1:
            C.add('records', subj, False, f'{row["run_id"]}: {len(recs)} parsable SWDBG records')
        for d in recs[:1]:
            P.swdbg.append(dict(key, resumes=','.join(map(str, d['resumes'])), n_cor=len(d['resumes']),
                                resumes_min=min(d['resumes']), resumes_sum=sum(d['resumes']),
                                **{k: d[k] for k in check_swdbg.SCALAR_KEYS}))
            pid = revlib.POLICY_IDS.get(policy) if policy else None
            if ok and pid is not None and pid >= 4 and bench in ('intruder', 'yada'):
                # §8.4 "every index resumed at least once per thread", as far as process totals
                # can show it: resumes[i] counts decisions that picked i (docs/revision/
                # 2026-12-e2-defect-verification.md). Coroutine 0's first run is no decision,
                # so it needs >= T; every other coroutine's start is one, so it needs >= 2T.
                need = [threads if i == 0 else 2 * threads for i in range(len(d['resumes']))]
                short = [i for i, (r, n) in enumerate(zip(d['resumes'], need)) if r < n]
                C.add('swdbg_resume_all', subj, not short,
                      f'{row["run_id"]}: resumes={d["resumes"]}, index ' +
                      ', '.join(f'{i} < {need[i]}' for i in short) if short else '')
            if ok and policy == 'lafb':
                c = cmax or ex.DEFAULT_CMAX
                bound = 2 * c + c - 1           # SWITCH_BYPASS_LIMIT default 2*cmax, + cmax - 1
                C.add('swdbg_lafb_bound', subj, d['max_bypass'] <= bound,
                      f'{row["run_id"]}: max_bypass={d["max_bypass"]} > {bound}'
                      if d['max_bypass'] > bound else '')
    # PSCR
    try:
        ps = parse_pscr(text)
        pscr_err = None
    except ValueError as e:
        ps, pscr_err = None, str(e)
    if ps is not None or pscr_err:
        present.append('PSCR')
    if ps is not None:
        P.pscr.append(dict(key, **ps))
        want = ps['commit_after_switch'] / ps['switch_count'] if ps['switch_count'] else 0.0
        C.add('pscr', subj, abs(want - ps['pscr']) <= 1e-6 + 1e-6 * want,
              f'{row["run_id"]}: PSCR {ps["pscr"]} != {ps["commit_after_switch"]}/{ps["switch_count"]}'
              if abs(want - ps['pscr']) > 1e-6 + 1e-6 * want else '')
    elif pscr_err:
        C.add('pscr', subj, False, f'{row["run_id"]}: {pscr_err}')
    # instrumentation records an ok run must carry (from its own CONFIG flags)
    if ok:
        need = [n for k, n in (('LAT', 'LAT'), ('TS', 'TS'), ('SWDBG', 'SWDBG'), ('MP', 'PSCR'))
                if cfg.get(k) == '1']
        missing = [n for n in need if n not in present]
        if need or missing:
            C.add('records', subj, not missing,
                  f'{row["run_id"]}: missing {", ".join(missing)}' if missing else '')
    return row


def _argv_overrides(argv):
    """--threads / --bench of a rev_run.py command line (meta.json argv)."""
    ap = argparse.ArgumentParser(add_help=False)
    ap.add_argument('--threads', type=rev_run.parse_threads, default=None)
    ap.add_argument('--bench', type=str.split, default=None)
    args, _ = ap.parse_known_args(list(argv or [])[1:])
    return args.threads, args.bench


def load_plan(d, exp, meta, C, hsubj):
    """Planned runs of one <exp>/<host> directory as [{label, tag, bench, threads, cmax,
    required}], from summary.json or, without it, from experiments.build; None (and a
    'planned' FAIL) if neither is available."""
    path = os.path.join(d, 'summary.json')
    if os.path.isfile(path):
        try:
            with open(path) as f:
                s = json.load(f)
            if s.get('experiment') not in (None, exp):
                raise ValueError(f"experiment {s.get('experiment')!r}, expected {exp!r}")
            plan = [{'label': r['label'], 'tag': r['tag'], 'bench': r['bench'], 'threads': int(r['threads']),
                     'cmax': r.get('cmax'), 'required': int(r.get('required', s['required']))}
                    for r in s['runs']]
            C.add('planned', hsubj, True, f'{len(plan)} planned runs from summary.json')
            return plan
        except (OSError, ValueError, KeyError, TypeError) as e:
            C.add('planned', hsubj, False, f'summary.json unreadable ({e}); trying experiments.build')
    if not meta or not meta.get('profile'):
        C.add('planned', hsubj, False, 'no summary.json and no profile in meta.json: the planned runs '
              'are unknown, so configurations without any block cannot be detected')
        return None
    try:
        runs = ex.build(exp, meta['profile'], meta.get('new_default') if exp == 'E8' else None)
        threads, benches = _argv_overrides(meta.get('argv'))
        runs = rev_run.apply_overrides(runs, threads, benches)
    except (RuntimeError, ValueError, KeyError, argparse.ArgumentTypeError) as e:
        C.add('planned', hsubj, False, f'no summary.json, and experiments.build failed: {e}')
        return None
    required = meta.get('runs_required') or ex.runs_required(exp, meta['profile'])
    plan = [{'label': r.label, 'tag': r.tag, 'bench': r.bench, 'threads': r.threads, 'cmax': r.cmax,
             'required': int(required)} for r in runs]
    C.add('planned', hsubj, True, f'{len(plan)} planned runs from experiments.build '
          f'(profile {meta["profile"]}; no summary.json)')
    return plan


def required_checks(exp, host, p):
    """(check, subject) pairs a planned run must produce (a missing one is 'not evaluated')."""
    try:
        policy, _ = ex.parse_label(p['label'])
    except ValueError:
        return []
    tag, bench, extra = p['tag'], p['bench'], EXP_EXTRA[exp]
    subj = f'{exp}/{host}/{tag}/{bench}/t{p["threads"]}'
    out = [('config', subj)]
    if bench.split('_')[0] == 'genome' and p['label'] != 'mcats':
        out.append(('genome', subj))
    if bench.startswith('txbench'):
        out += [('txbench_verify', subj), ('txbench_hash', f'{exp}/{host}/{bench}')]
    if ex.LAT in extra:
        out += [('lat_n_committed', subj), ('lat_L_ge_W', subj)]
        if policy is None and p['label'] != 'mcats':
            out.append(('lat_nonswitch_WS_zero', subj))
    if ex.TS in extra:
        out += [('ts_last_committed', subj), ('ts_sampler_cpu', subj)]
    if ex.MP in extra:
        out.append(('pscr', subj))
    if ex.SWDBG in extra and policy and revlib.POLICY_IDS[policy] >= 4 and bench in ('intruder', 'yada'):
        out.append(('swdbg_resume_all', subj))
    if ex.SWDBG in extra and policy == 'lafb':
        out.append(('swdbg_lafb_bound', subj))
    if exp == 'E6m4' and policy is not None:
        out.append(('m4_consistency', f'E6m4/{host}/{tag}/{bench}'))
    return out


def parse_dir(results, exp, host, P, mb_override=None):
    d = os.path.join(results, exp, host)
    meta = read_meta(d)
    C = P.checks
    hsubj = f'{exp}/{host}'
    if meta is None:
        C.add('provenance', hsubj, False, 'no meta.json')
    else:
        C.add('provenance', hsubj, meta.get('runner') == rev_run.RUNNER or
              meta.get('experiment') == 'E5-microbench',
              f'meta.json runner={meta.get("runner")!r}' if meta.get('runner') != rev_run.RUNNER
              and meta.get('experiment') != 'E5-microbench' else
              f'commit {(meta.get("switchstm") or {}).get("hash")}')
        for k in META_KEYS:
            if k in meta:
                P.meta.append({'exp': exp, 'host': host, 'key': k, 'value': meta[k]})
        sw = meta.get('switchstm') or {}
        P.meta.append({'exp': exp, 'host': host, 'key': 'switchstm_hash', 'value': sw.get('hash')})
        P.meta.append({'exp': exp, 'host': host, 'key': 'switchstm_dirty', 'value': sw.get('dirty')})
    if exp == 'E5':
        path = os.path.join(d, 'mb.csv')
        if not os.path.isfile(path):
            C.add('mb_format', hsubj, False, f'no {path}')
            return
        mb, rows, problems = read_mb(path)
        C.add('mb_format', hsubj, not problems and bool(rows),
              '; '.join(problems[:5]) if problems else f'{len(rows)} rows')
        for r in rows:
            P.mb.append(dict(r, host=host))
            if r['bench'] == 'm1':
                frac = r['iqr'] / r['median'] if r['median'] else float('inf')
                C.add('mb_m1_iqr', hsubj, frac < 0.10,
                      f'{r["variant"]},{r["param"]}: IQR {100 * frac:.1f}% of the median'
                      if frac >= 0.10 else '')
        return
    runs_here = []
    logs = sorted(glob.glob(os.path.join(d, '*.stm'))) + \
        sorted(glob.glob(os.path.join(d, 'rejected', '*.stm')))
    for path in logs:
        rel = os.path.relpath(path, d)
        source = 'rejected' if rel.startswith('rejected' + os.sep) else 'log'
        parsed = parse_log_name(os.path.basename(path))
        if parsed is None:
            C.add('label', f'{hsubj}/{rel}', False, 'log name is not <label>[_cmax<N>]_<threads>.stm')
            for i, (cmd, _) in enumerate(rev_run.iter_blocks(_read(path))):     # still one row each
                runs_here.append({'exp': exp, 'host': host, 'label': os.path.basename(path), 'tag':
                                  os.path.basename(path), 'cmax': None, 'bench': '?', 'threads': None,
                                  'ok': False, 'fail_reason': 'unknown_label',
                                  'detail': 'log name is not <label>[_cmax<N>]_<threads>.stm',
                                  'source': source, 'log': rel, 'block': i,
                                  'run_id': f'{exp}/{host}/{rel}#{i}', 'cmd': cmd})
            continue
        label, cmax, threads = parsed
        if cmax is None:
            cmax = ex.DEFAULT_CMAX
        for i, (cmd, text) in enumerate(rev_run.iter_blocks(_read(path))):
            runs_here.append(parse_block(exp, host, rel, i, cmd, text, label, cmax, threads, source, P))
    # run_idx: order of the blocks of one (tag, bench, threads), log blocks first
    seq = collections.Counter()
    for r in runs_here:
        k = (r['tag'], r['bench'], r['threads'])
        r['run_idx'] = seq[k]
        seq[k] += 1
    idx = {r['run_id']: r['run_idx'] for r in runs_here}
    for lst in (P.lat, P.lath, P.ts, P.swdbg, P.pscr):
        for rec in lst:
            if rec.get('run_idx') is None and rec['run_id'] in idx:
                rec['run_idx'] = idx[rec['run_id']]
    P.runs.extend(runs_here)
    # txbench access hash identical across configurations and runs (§8.8)
    hashes = collections.defaultdict(set)
    for r in runs_here:
        if r.get('_hash'):
            hashes[r['bench']].add(r['_hash'])
    for b, hs in hashes.items():
        C.add('txbench_hash', f'{hsubj}/{b}', len(hs) == 1,
              f'{len(hs)} different access_hash values: {sorted(hs)}' if len(hs) != 1 else next(iter(hs)))
    # completeness: every planned (tag, bench, threads), with or without blocks, and every
    # group found in the logs (against meta.json's runs_required if it is not in the plan)
    plan = load_plan(d, exp, meta, C, hsubj)
    required = meta.get('runs_required') if meta else None
    groups = collections.defaultdict(list)
    for r in runs_here:
        groups[(r['tag'], r['bench'], r['threads'])].append(r)
    planned = collections.OrderedDict(((p['tag'], p['bench'], p['threads']), p) for p in plan or [])
    for key in list(planned) + [k for k in groups if k not in planned]:
        tag, bench, threads = key
        rs = groups.get(key, [])
        req = planned[key]['required'] if key in planned else required
        if req is None:
            continue
        n_ok = sum(1 for r in rs if r['ok'])
        C.add('complete', f'{hsubj}/{tag}/{bench}/t{threads}', n_ok >= req,
              f'{n_ok} of {req} required runs complete' +
              (f' ({len(rs) - n_ok} failed)' if len(rs) > n_ok else '') +
              ('; no block in the logs' if not rs else '') +
              ('; not in the plan' if plan is not None and key not in planned else ''))
    check_runs_jsonl(d, hsubj, runs_here, C)
    if exp == 'E8':
        default = meta.get('new_default') if meta else None
        tags = sorted({r['tag'] for r in runs_here if r['tag'].startswith('switch_')})
        C.add('e8_default', hsubj, default is not None and tags == [default],
              f'meta.json new_default={default!r}, switch labels in the logs: {tags}')
    if exp == 'E6m4':
        m4_check(results, host, runs_here, P, mb_override, plan)
    # checks a planned configuration requires but no run of it produced
    for p in plan or []:
        for check, subj in required_checks(exp, host, p):
            if (check, subj) not in C.res:
                C.add(check, subj, False, 'not evaluated: no run of this planned configuration '
                      'produced what the check needs')


def check_runs_jsonl(d, hsubj, runs_here, C):
    """Blocks in the logs vs execution records in runs.jsonl (no block lost or added)."""
    path = os.path.join(d, 'runs.jsonl')
    if not os.path.isfile(path):
        C.add('runs_jsonl', hsubj, False, 'no runs.jsonl')
        return
    want = collections.Counter()
    benches = collections.defaultdict(set)
    for ln, line in enumerate(_read(path).splitlines(), 1):
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
            log = f"{rec['tag']}_{rec['threads']}.stm"
            src = 'rejected' if rec['status'] == 'config_mismatch' else 'log'
        except (ValueError, KeyError) as e:
            C.add('runs_jsonl', hsubj, False, f'line {ln}: {e}')
            continue
        want[(src, log, rec['cmd'])] += 1
        benches[(log, rec['cmd'])].add(rec.get('bench'))
    got = collections.Counter((r['source'], os.path.basename(r['log']), r['cmd']) for r in runs_here)
    for k in sorted(set(want) | set(got)):
        C.add('runs_jsonl', hsubj, want[k] == got[k],
              f'{k[0]} {k[1]} {k[2]!r}: {got[k]} blocks, {want[k]} runs.jsonl records'
              if want[k] != got[k] else '')
    for r in runs_here:
        names = benches.get((os.path.basename(r['log']), r['cmd']))
        if names and names != {r['bench']}:
            C.add('runs_jsonl', hsubj, False,
                  f'{r["run_id"]}: bench {r["bench"]!r} but runs.jsonl says {sorted(names)}')


def m4_check(results, host, runs, P, mb_override=None, plan=None):
    """Ruling R18: per switch label and R+W, Δ_meas = (median switch time − median suicide
    time) / median switch 'aborted:' count (thread.c's TM_STATISTICS3 total over the run;
    at 1 thread with -F k it is k × tasks), against Δ_pred from E5's mb.csv."""
    C = P.checks
    path = mb_override or os.path.join(results, 'E5', host, 'mb.csv')
    if not os.path.isfile(path):
        C.add('m4_consistency', f'E6m4/{host}', False, f'no mb.csv at {path} (pass --mb)')
        return
    mb, _, problems = read_mb(path)
    if problems:
        C.add('m4_consistency', f'E6m4/{host}', False, f'mb.csv malformed: {problems[0]}')
        return
    ok = [r for r in runs if r['ok'] and r['bench'].startswith('txbench')]
    by = collections.defaultdict(list)
    for r in ok:
        by[(r['tag'], r['bench'])].append(r)
    # planned and found configurations alike: a planned switch label or R+W without runs FAILs
    info = {p['tag']: (p['label'], p['cmax']) for p in plan or []}
    info.update({r['tag']: (r['label'], r['cmax']) for r in runs})
    switch_tags = sorted(t for t in info if t != 'suicide')
    benches = sorted({b for b in [p['bench'] for p in plan or []] + [r['bench'] for r in runs]
                      if b.startswith('txbench')},
                     key=lambda b: int(re.search(r'rw(\d+)', b).group(1)))
    sizes = {}
    for tag in switch_tags:
        label, cmax = info[tag]
        try:
            policy, _ = ex.parse_label(label)
        except ValueError:            # e.g. a stray switch_foo_1.stm: FAIL it, check the rest
            C.add('m4_consistency', f'E6m4/{host}/{tag}', False, f'unknown label {label}')
            continue
        if policy is None:
            C.add('m4_consistency', f'E6m4/{host}/{tag}', False, 'not a switch label')
            continue
        pid = revlib.POLICY_IDS[policy]
        for bench in benches:
            subj = f'E6m4/{host}/{tag}/{bench}'
            sw, su = by.get((tag, bench), []), by.get(('suicide', bench), [])
            if not sw or not su:
                C.add('m4_consistency', subj, False,
                      f'no complete runs: {len(sw)} {tag}, {len(su)} suicide')
                continue
            cmd = sw[0]['cmd']
            p = txbench_params(split_threads(cmd, sw[0]['threads']))
            key = (p['r'], p['w'], p['s'], p['z'], p['c'])
            if key not in sizes:
                sizes[key] = txbench_set_sizes(p['r'], p['w'], p['s'], p['z'], p['c'])
            n_r, n_w = sizes[key]
            try:
                d = m4_predict(mb, pid, cmax, n_r, n_w)
            except KeyError as e:
                C.add('m4_consistency', subj, False, str(e))
                continue
            t_sw = statistics.median(r['time_s'] for r in sw)
            t_su = statistics.median(r['time_s'] for r in su)
            spread_sw = (max(r['time_s'] for r in sw) - min(r['time_s'] for r in sw)) / t_sw
            spread_su = (max(r['time_s'] for r in su) - min(r['time_s'] for r in su)) / t_su
            a_sw = statistics.median(r['aborted'] for r in sw if r['aborted'] is not None) \
                if any(r['aborted'] is not None for r in sw) else None
            if not a_sw:
                C.add('m4_consistency', subj, False, f'no aborts in the {tag} runs')
                continue
            delta = (t_sw - t_su) / a_sw * 1e9
            passed, rel = m4_verdict(delta, d['pred_hot_ns'])
            notes = []
            if p['F'] and a_sw != p['F'] * p['T']:
                notes.append(f'aborted {a_sw:g} != F*T = {p["F"] * p["T"]}')
            if d['extrapolated']:
                notes.append('m3 extrapolated: ' + ', '.join(d['extrapolated']))
            for name, sp in (('switch', spread_sw), ('suicide', spread_su)):
                if sp > M4_SPREAD_NOTE:
                    notes.append(f'{name} runs spread {100 * sp:.0f}% (max-min)/median: a transient '
                                 'slowdown hit part of the block? docs/revision/2026-12-m4-investigation.md')
            row = dict(d, host=host, tag=tag, policy=pid, cmax=cmax, rw=p['r'] + p['w'], r=p['r'],
                       w=p['w'], n_r=n_r, n_w=n_w, t_switch_med_s=t_sw, t_suicide_med_s=t_su,
                       aborts_switch_med=a_sw, n_switch=len(sw), n_suicide=len(su),
                       spread_switch=spread_sw, spread_suicide=spread_su,
                       delta_meas_ns=delta, rel_err=rel, verdict='PASS' if passed else 'FAIL',
                       note='; '.join(notes))
            P.m4.append(row)
            C.add('m4_consistency', subj, passed,
                  f'delta_meas={delta:.2f} ns, delta_pred={d["pred_hot_ns"]:.2f} ns (hot; cold bound '
                  f'{d["pred_cold_ns"]:.2f}), rel_err={100 * rel:+.1f}%, n_r={n_r:.1f} n_w={n_w:.1f}, '
                  f'runs {len(sw)}/{len(su)}' + (f'; {"; ".join(notes)}' if notes else ''))


def failures(runs, P):
    req = {(m['exp'], m['host']): m['value'] for m in P.meta if m['key'] == 'runs_required'}
    groups = collections.OrderedDict()
    for r in runs:
        k = (r['exp'], r['host'], r['label'], r['tag'], r['cmax'], r['bench'], r['threads'])
        groups.setdefault(k, []).append(r)
    out = []
    for k, rs in groups.items():
        n_ok = sum(1 for r in rs if r['ok'])
        reasons = collections.Counter(r['fail_reason'] for r in rs if not r['ok'])
        out.append(dict(zip(FAIL_COLS[:7], k), required=req.get((k[0], k[1])), n_blocks=len(rs),
                        n_ok=n_ok, n_failed=len(rs) - n_ok, fail_rate=(len(rs) - n_ok) / len(rs),
                        reasons=';'.join(f'{a}={b}' for a, b in sorted(reasons.items()))))
    return out


def parse(results, exps, hosts=None, mb_override=None):
    """Parse every requested experiment; one 'experiment' FAIL per requested experiment (or
    requested host) without a directory."""
    P = Parsed()
    for exp in exps:
        found = [os.path.basename(d) for d in sorted(glob.glob(os.path.join(results, exp, '*')))
                 if os.path.isdir(d) and (not hosts or os.path.basename(d) in hosts)]
        if not found:
            P.checks.add('experiment', exp, False, f'no {os.path.join(results, exp)}/<host>/ directory'
                         + (f' for host {" ".join(hosts)}' if hosts else ''))
        for h in hosts or []:
            if found and h not in found:
                P.checks.add('experiment', f'{exp}/{h}', False, f'no {os.path.join(results, exp, h)}/')
        for host in found:
            parse_dir(results, exp, host, P, mb_override)
    return P


def write_all(P, out):
    os.makedirs(out, exist_ok=True)
    runs = [dict(r) for r in P.runs]
    write_csv(os.path.join(out, 'runs.csv'), RUN_COLS, runs)
    write_csv(os.path.join(out, 'failures.csv'), FAIL_COLS, failures(runs, P))
    write_csv(os.path.join(out, 'lat.csv'), LAT_COLS, P.lat)
    write_csv(os.path.join(out, 'lat_hist.csv'), LATH_COLS, P.lath)
    write_csv(os.path.join(out, 'ts.csv'), TS_COLS, P.ts)
    write_csv(os.path.join(out, 'swdbg.csv'), SWDBG_COLS, P.swdbg)
    write_csv(os.path.join(out, 'pscr.csv'), PSCR_COLS, P.pscr)
    write_csv(os.path.join(out, 'mb.csv'), MB_COLS, P.mb)
    write_csv(os.path.join(out, 'm4.csv'), M4_COLS, P.m4)
    write_csv(os.path.join(out, 'meta.csv'), META_COLS, P.meta)
    checks = P.checks.rows()
    write_csv(os.path.join(out, 'checks.csv'), CHECK_COLS, checks)
    return checks


def all_experiments(results, hosts=None):
    """What '--exp all' means: every experiment, but one of ex.OPTIONAL (added after the first
    campaign) only where it has a directory, of one of `hosts` if hosts are given. Named in --exp,
    such an experiment is required like any other."""
    def ran(exp):
        return any(os.path.isdir(d) and (not hosts or os.path.basename(d) in hosts)
                   for d in glob.glob(os.path.join(results, exp, '*')))
    return [e for e in EXPERIMENTS if e not in ex.OPTIONAL or ran(e)]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('results_dir')
    ap.add_argument('--exp', nargs='+', required=True,
                    help=' '.join(EXPERIMENTS) + f' or all ({" ".join(ex.OPTIONAL)} only where it was run)')
    ap.add_argument('--out', required=True, help='directory for the CSVs')
    ap.add_argument('--host', nargs='+', default=None, help='only these host directories')
    ap.add_argument('--mb', default=None, help='mb.csv for the M4 check (default <results>/E5/<host>/mb.csv)')
    args = ap.parse_args(argv)
    exps = all_experiments(args.results_dir, args.host) if args.exp == ['all'] else args.exp
    bad = [e for e in exps if e not in EXP_EXTRA]
    if bad:
        ap.error(f'unknown experiment(s) {bad}; expected {EXPERIMENTS} or all')
    present = [e for e in exps if glob.glob(os.path.join(args.results_dir, e, '*', ''))]
    if not present:
        print(f'nothing to parse: no {"/".join(exps)}/<host>/ directory under {args.results_dir}',
              file=sys.stderr)
        return 2
    P = parse(args.results_dir, exps, args.host, args.mb)
    checks = write_all(P, args.out)
    reasons = collections.Counter(r['fail_reason'] for r in P.runs if not r['ok'])
    n_ok = sum(1 for r in P.runs if r['ok'])
    missing = [e for e in exps if e not in present]
    print(f'parsed {len(P.runs)} blocks of {" ".join(present)}: {n_ok} ok, {len(P.runs) - n_ok} failed'
          + (' (' + ', '.join(f'{k} {v}' for k, v in sorted(reasons.items())) + ')' if reasons else '')
          + (f'; no directory for {" ".join(missing)}' if missing else ''))
    fails = [c for c in checks if c['verdict'] == 'FAIL']
    print(f'checks: {len(checks) - len(fails)} PASS, {len(fails)} FAIL; CSVs in {args.out}')
    for line in untuned_notes(P.runs):
        print(line)
    for c in fails:
        print(f"FAIL {c['check']} {c['subject']}: {c['detail']}", file=sys.stderr)
    return 1 if fails else 0


if __name__ == '__main__':
    sys.exit(main())
