#!/usr/bin/env python3
"""Check the switch cost profile (SWITCH_STM_COST_PROFILE) against known answers.

  m4_probe.py --runs 3 --rw "8 128" --fails "3" \\
      --variants "switch_lafpc_CI:1+SWC switch_lafpc_CI:2+SWC" --out DIR
  swcost_check.py DIR --mb results/revision/E5/<host>/mb.csv

DIR is the output of m4_probe.py: txbench on one pinned thread, every transaction aborted F
times, so the number of yields is known. Checked for every complete +SWC run:
  counts  yields = aborted; at cmax 1 no switch is dropped (n + big = yields), none resumes
          another coroutine and every switch has one precheck (pre_n = n); at cmax 2 at most one
          switch is dropped and some resume the other coroutine.
  times   at cmax 1, per R+W, the median over the runs of the ns per switch, against the
          microbenchmark of the same machine (mb.csv), within a factor of 2: the coroutine switch
          against m1 aco_private_stack (cmax 1; aco_private_stack_fc for a +FC variant, built
          with SWITCH_STM_FULL_CTX), the random wait against m1 rand_call (one thread:
          the loop runs zero times), the precheck against m3 check_hot at N = (R+W)/2, the latter
          only for N >= 64 (below that the reference is a few ns, as large as the error of the
          stamp correction).
Prints the measured parts next to the references. Exit 0 pass, 1 a problem, 2 usage or a missing
file.
"""
import argparse
import csv
import os
import statistics
import sys

sys.dont_write_bytecode = True
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from scripts.revision import experiments as ex  # noqa: E402
from scripts.revision import m4_probe, revlib  # noqa: E402

FACTOR = 2.0
PARTS = ('ctx', 'wait', 'pre', 'rest')


def load_mb(path):
    """{(bench, variant, param): median ns} from the MB lines of a microbenchmark mb.csv."""
    mb = {}
    with open(path, newline='') as f:
        for row in csv.reader(f):
            if len(row) >= 5 and row[0] == 'MB':
                mb[(row[1], row[2], int(row[3]))] = float(row[4])
    return mb


def swc_runs(recs):
    return [r for r in recs if r.get('ok') and ex.SWC in r.get('extra', [])]


def medians(recs):
    """{(variant, cmax, rw): {part: median ns over the runs}} of the +SWC runs with timed switches."""
    by = {}
    for r in swc_runs(recs):
        ns = revlib.swcost_ns(r.get('swcost'))
        if ns:
            by.setdefault((r['variant'], r['cmax'], r['rw']), []).append(ns)
    return {k: {p: statistics.median(ns[p] for ns in v) for p in PARTS} for k, v in by.items()}


def references(rw, fc=False):
    """part -> mb.csv key; the precheck only where the reference is large enough to compare.
    fc: the run saves the full context at each yield (SWITCH_STM_FULL_CTX)."""
    ref = {'ctx': ('m1', 'aco_private_stack_fc' if fc else 'aco_private_stack', 1),
           'wait': ('m1', 'rand_call', 0)}
    if rw // 2 >= 64:
        ref['pre'] = ('m3', 'check_hot', rw // 2)
    return ref


def problems(recs, mb):
    """Sentences, one per failed check; [] = pass."""
    runs = swc_runs(recs)
    if not runs:
        return ['no complete run built with SWITCH_STM_COST_PROFILE']
    out = []
    for r in runs:
        who, sw = f"{r['variant']} rw={r['rw']}", r.get('swcost')
        if not sw:
            out.append(f'{who}: no SWCOST record')
            continue
        dropped = sw['yields'] - sw['n'] - sw['big']
        if r['F'] > 0 and sw['yields'] != r['aborted']:
            out.append(f"{who}: yields={sw['yields']} but aborted={r['aborted']}")
        if r['cmax'] == 1:
            if dropped:
                out.append(f"{who}: n + big = {sw['n'] + sw['big']} but yields={sw['yields']}")
            if sw['n_diff']:
                out.append(f"{who}: n_diff={sw['n_diff']} with one coroutine")
            if sw['pre_n'] != sw['n']:
                out.append(f"{who}: pre_n={sw['pre_n']} but n={sw['n']}")
        elif r['cmax'] == 2:
            if dropped > 1:
                out.append(f'{who}: {dropped} switches dropped (at most 1 expected)')
            if not sw['n_diff']:
                out.append(f'{who}: no switch resumed the other coroutine')
    for (variant, cmax, rw), med in medians(recs).items():
        if cmax != 1:
            continue
        for part, key in references(rw, '+FC' in variant).items():
            ref = mb.get(key)
            if ref is None:
                out.append(f'{variant} rw={rw}: no reference {key} in the microbenchmark results')
            elif not ref / FACTOR <= med[part] <= ref * FACTOR:
                out.append(f'{variant} rw={rw}: {part} {med[part]:.1f} ns, reference {ref:.1f} ns '
                           f'(outside a factor of {FACTOR:g})')
    return out


def main(argv=None):
    argv = sys.argv if argv is None else argv
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('dir', help='output directory of m4_probe.py')
    ap.add_argument('--mb', required=True, help='mb.csv of microbench/run_all.sh on this machine')
    args = ap.parse_args(argv[1:])
    runs_path = os.path.join(args.dir, 'runs.jsonl')
    if not os.path.exists(args.mb):
        print(f'{args.mb} not found: run microbench/run_all.sh first', file=sys.stderr)
        return 2
    if not os.path.exists(runs_path):
        print(f'{runs_path} not found', file=sys.stderr)
        return 2
    recs, mb = m4_probe.load(runs_path), load_mb(args.mb)
    for (variant, cmax, rw), med in medians(recs).items():
        ref = {p: mb.get(k) for p, k in references(rw, '+FC' in variant).items()} if cmax == 1 else {}
        print(f'{variant:28s} rw={rw:4d}  ' + '  '.join(
            f'{p} {med[p]:7.1f}' + (f' (ref {ref[p]:.1f})' if ref.get(p) is not None else '')
            for p in PARTS) + '  ns')
    probs = problems(recs, mb)
    for p in probs:
        print('PROBLEM: ' + p)
    print(f'FAIL: {len(probs)} problem(s)' if probs else 'PASS')
    return 1 if probs else 0


if __name__ == '__main__':
    sys.exit(main())
