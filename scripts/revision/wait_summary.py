#!/usr/bin/env python3
"""Summary of the lafpcw wait-timing comparison (docs/superpowers/plans/2026-12-13-lafpcw-wait-policy.md).

  wait_summary.py <log_dir> [--threads 16] [--cmax 2]

The logs are simulation.py's. The timing runs are interleaved, one repetition of every
configuration a round; the wait rate comes from separate SWITCH_STM_DEBUG_STATS builds:

  for round in $(seq 1 10); do
    python3 simulation.py -simulation_times 1 -threads_list "16" -log_path <log_dir> -cmax 2 \\
        -suicide -switch_laf -switch_lafpc -switch_lafpcn -switch_lafpcw
  done
  python3 simulation.py -simulation_times 3 -threads_list "16" -log_path <log_dir> -swdbg -cmax 2 \\
      -switch_lafpc -switch_lafpcw

lafpc waits after every yield of the first scheduler stage (also where no decision is made),
lafpcn never, lafpcw only in a decision whose candidates all conflict.
Printed: per configuration and benchmark the median execution time and its (max-min)/median
spread, and the median abort count; the geometric mean of the medians over the 10 STAMP
benchmarks and over the 9 without bayes; that geomean of lafpc, lafpcn and suicide over lafpcw's
(> 1: lafpcw is faster), called 'noise' within NOISE of 1; and, where the SWDBG logs exist, per
benchmark and run the decisions and those in which every candidate conflicted (fallbacks: the
waits lafpcw takes), their ratio and the precheck hit rate. The two builds' decision counts differ
(fewer waits, more aborts, more decisions), so compare the counts, not only the ratios.
A run without a time line (crash, timeout) counts as the 600 s timeout and is listed.
Also written: <log_dir>/wait_runs.csv (label, bench, run_idx, time_s, ok).

Refused (exit 1, nothing compared): a missing timing log, a block whose CONFIG: line is not its
label's (a build that did not switch configuration), and unequal numbers of runs between the
configurations (a campaign stopped inside a round). Exit 0 otherwise.
"""
import argparse
import csv
import os
import re
import statistics
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import simulation_function as sf  # noqa: E402
from scripts.revision import check_swdbg, revlib  # noqa: E402
from scripts.revision import experiments as ex  # noqa: E402
from scripts.revision.choose_default import TIMEOUT_S, geomean  # noqa: E402

LABELS = ['suicide', 'switch_laf', 'switch_lafpc', 'switch_lafpcn', 'switch_lafpcw']
NEW = 'switch_lafpcw'
AGAINST = ['switch_lafpc', 'switch_lafpcn', 'suicide']
SWDBG_LABELS = ['switch_lafpc', 'switch_lafpcw']
NOISE = 0.03


def blocks(path):
    """One dict per 'Executing:' block of a STAMP benchmark: bench, time and aborts (None without
    a time line), config (the CONFIG: record, {} if none) and swdbg (the SWDBG record or None)."""
    gc = ex.load_generate_csv()
    with open(path) as f:
        content = f.read()
    starts = [m.start() for m in re.finditer(r'Executing: ', content)]
    out = []
    for i, start in enumerate(starts):
        chunk = content[start:starts[i + 1] if i + 1 < len(starts) else len(content)]
        bench = next((b for b in ex.STAMP10 if re.match(gc.EXEC_PATTERNS[b], chunk)), None)
        if bench is None:
            continue
        t = re.search(gc.TIME_PATTERNS[bench], chunk)
        dbg = check_swdbg.parse_all_swdbg(chunk)
        out.append({'bench': bench, 'time': float(t.group(1)) if t else None,
                    'aborts': gc.parse_blocks(chunk)[0]['aborts'] if t else None,
                    'config': revlib.parse_config_line(chunk), 'swdbg': dbg[0] if dbg else None})
    return out


def log_file(log_dir, label, threads, cmax, extra=()):
    name = sf.log_label(label, cmax if label.startswith('switch_') else None, list(extra))
    return os.path.join(log_dir, f'{name}_{threads}.stm')


def config_problems(path, blks, label, cmax, extra=()):
    """A failed run may have died before printing CONFIG:; a block with a time line must have it."""
    want = revlib.expected_config(label, cmax, list(extra))
    bad = []
    for k, b in enumerate(blks):
        if not b['config'] and b['time'] is None:
            continue
        diff = [f'{key}={b["config"].get(key)} (expected {v})' for key, v in want.items()
                if b['config'].get(key) != v]
        if diff:
            bad.append(f'{path}: block {k} ({b["bench"]}): ' + ', '.join(diff))
    return bad


def verdict(ratio):
    return 'noise' if abs(ratio - 1) < NOISE else ('faster' if ratio > 1 else 'slower')


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('log_dir')
    ap.add_argument('--threads', type=int, default=16)
    ap.add_argument('--cmax', type=int, default=2)
    args = ap.parse_args(argv)
    benches = ex.STAMP10

    problems, runs, aborts = [], {}, {}
    for label in LABELS:
        path = log_file(args.log_dir, label, args.threads, args.cmax)
        if not os.path.isfile(path):
            problems.append(f'{path}: no such log')
            continue
        blks = blocks(path)
        problems += config_problems(path, blks, label, args.cmax)
        runs[label] = {b: [x['time'] for x in blks if x['bench'] == b] for b in benches}
        aborts[label] = {b: [x['aborts'] for x in blks if x['bench'] == b and x['time'] is not None]
                         for b in benches}
    dbg = {}
    for label in SWDBG_LABELS:
        path = log_file(args.log_dir, label, args.threads, args.cmax, [ex.SWDBG])
        if os.path.isfile(path):
            dbg[label] = blocks(path)
            problems += config_problems(path, dbg[label], label, args.cmax, [ex.SWDBG])
    if problems:
        print('\n'.join(problems), file=sys.stderr)
        return 1
    counts = {label: sorted({len(v) for v in runs[label].values()}) for label in LABELS}
    if len({tuple(c) for c in counts.values()}) != 1 or len(counts[NEW]) != 1 or counts[NEW][0] == 0:
        print('unequal numbers of runs per benchmark (finish the round that was interrupted):', file=sys.stderr)
        for label in LABELS:
            c = counts[label]
            print(f'  {label:16s} {c[0]}' + (f'-{c[-1]}' if len(c) > 1 else ''), file=sys.stderr)
        return 1

    with open(os.path.join(args.log_dir, 'wait_runs.csv'), 'w', newline='') as f:
        w = csv.writer(f)
        w.writerow(['label', 'bench', 'run_idx', 'time_s', 'ok'])
        for label in LABELS:
            for b in benches:
                for k, t in enumerate(runs[label][b]):
                    w.writerow([label, b, k, '' if t is None else t, t is not None])

    times = {l: {b: [TIMEOUT_S if t is None else t for t in runs[l][b]] for b in benches} for l in LABELS}
    med = {l: {b: statistics.median(times[l][b]) for b in benches} for l in LABELS}
    n = counts[NEW][0]
    print(f'{n} runs per configuration and benchmark, {args.threads} threads, cmax {args.cmax}')
    print('median execution time in s ((max-min)/median)')
    print(f'{"bench":14s}' + ''.join(f'{l:>22s}' for l in LABELS))
    for b in benches:
        cells = [f'{med[l][b]:.3f} ({100 * (max(times[l][b]) - min(times[l][b])) / med[l][b]:.0f}%)'
                 for l in LABELS]
        print(f'{b:14s}' + ''.join(f'{c:>22s}' for c in cells))
    failed = [f'{l} {b}: {runs[l][b].count(None)} failed' for l in LABELS for b in benches
              if None in runs[l][b]]
    print('failed runs (counted as 600 s): ' + ('; '.join(failed) if failed else 'none'))
    print('\nmedian aborts (failed runs left out), configurations as above')
    for b in benches:
        print(f'aborts {b:14s}' + ''.join(
            f'{statistics.median(aborts[l][b]):>14.0f}' if aborts[l][b] else f'{"-":>14s}' for l in LABELS))

    no_bayes = [b for b in benches if b != 'bayes']
    geo = {l: (geomean([med[l][b] for b in benches]), geomean([med[l][b] for b in no_bayes])) for l in LABELS}
    print('\ngeomean of the medians: all 10, without bayes')
    for l in LABELS:
        print(f'geomean {l:16s} {geo[l][0]:.4f} {geo[l][1]:.4f}')
    print(f'\n<configuration> / {NEW} (> 1: {NEW} is faster; noise: within {100 * NOISE:.0f}%): '
          'all 10, without bayes')
    for l in AGAINST:
        r = [geo[l][k] / geo[NEW][k] for k in (0, 1)]
        print(f'{l:16s} {r[0]:.4f} {verdict(r[0]):7s} {r[1]:.4f} {verdict(r[1])}')
    print(f'wrote {os.path.join(args.log_dir, "wait_runs.csv")}')

    if dbg:
        print('\nSWDBG builds: decisions per run, all-conflict decisions (fallbacks) per run, '
              'fallbacks / decisions, precheck hit rate, runs')
        for label, blks in dbg.items():
            for b in benches:
                recs = [x['swdbg'] for x in blks if x['bench'] == b and x['swdbg']]
                if not recs:
                    continue
                dec = sum(sum(r['resumes']) for r in recs)
                fb = sum(r['fallbacks'] for r in recs)
                pre = sum(r['prechecks'] for r in recs)
                rate = f'{fb / dec:.4f}' if dec else '-'
                hit = f'{sum(r["precheck_hits"] for r in recs) / pre:.4f}' if pre else '-'
                print(f'{label:16s} {b:14s} {dec / len(recs):.0f} {fb / len(recs):.0f} {rate} {hit} {len(recs)}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
