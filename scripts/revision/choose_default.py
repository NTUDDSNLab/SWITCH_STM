#!/usr/bin/env python3
"""Choose experiments.NEW_DEFAULT from the local E1 (Task 11 Step 1b, spec §6 E8).

  choose_default.py <csv_dir>/runs.csv [--candidates "switch_lafpc_CI switch_lafb_CI"]

The rule: whichever candidate has the lower geometric mean, over the 10 STAMP benchmarks, of the
median execution time. A failed run (crash, timeout, wrong CONFIG, failed check: ok=False in
parse_revision.py's runs.csv) counts against its policy as the 600 s timeout, and the failures are
listed. Also printed: the E1 table of every configuration (geomean, failures), and the _CI over
non-_CI geomean ratios with each benchmark's ratio, because for policies 4-6 _CI cannot change
behaviour (after an abort CI = 0.5*CI + 0.5 >= CI_THRESHOLD = 0.5, so the switcher always
switches, and the other CI-gated yield in int_stm_prepare is compiled out for policy >= 4).
Candidates rank by (geomean, label): an exact tie goes to the label that sorts first, and a
candidate with a benchmark missing (geomean NaN) ranks last. If any candidate's geomean is NaN,
the result is 'undecided' (the missing benchmarks are named) and nothing is chosen.
Exit 0 chosen; 1 undecided; 2 if a candidate has no E1 runs.
"""
import argparse
import csv
import math
import statistics
import sys
import os

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from scripts.revision import experiments as ex  # noqa: E402

TIMEOUT_S = 600.0


def load(path, exp='E1'):
    """{label: {bench: [time or TIMEOUT_S]}}, {label: {bench: [fail reasons]}}."""
    times, fails = {}, {}
    with open(path, newline='') as f:
        for r in csv.DictReader(f):
            if r['exp'] != exp:
                continue
            ok = r['ok'] == 'True' and r['time_s'] not in ('', None)
            t = float(r['time_s']) if ok else TIMEOUT_S
            times.setdefault(r['tag'], {}).setdefault(r['bench'], []).append(t)
            if not ok:
                fails.setdefault(r['tag'], {}).setdefault(r['bench'], []).append(r['fail_reason'] or 'fail')
    return times, fails


def geomean(xs):
    return math.exp(sum(math.log(x) for x in xs) / len(xs))


def summary(times, label, benches):
    meds = {b: statistics.median(times[label][b]) for b in benches if b in times.get(label, {})}
    missing = [b for b in benches if b not in meds]
    return (geomean(list(meds.values())) if meds and not missing else float('nan')), meds, missing


def ranked(res):
    """Candidates (geomean, label, ...) best first: by geomean, then label; NaN last."""
    return sorted(res, key=lambda r: (math.isnan(r[0]), 0.0 if math.isnan(r[0]) else r[0], r[1]))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('runs_csv')
    ap.add_argument('--candidates', default='switch_lafpc_CI switch_lafb_CI')
    args = ap.parse_args(argv)
    times, fails = load(args.runs_csv)
    benches = ex.STAMP10
    print('E1 (local): geomean over 10 benchmarks of the median execution time (failed run = 600 s)')
    print(f'{"label":22s} {"geomean_s":>10s} {"runs":>5s} {"failed":>6s}')
    for label in sorted(times):
        g, _, missing = summary(times, label, benches)
        n = sum(len(v) for v in times[label].values())
        nf = sum(len(v) for v in fails.get(label, {}).values())
        print(f'{label:22s} {g:10.4f} {n:5d} {nf:6d}' + (f'  missing {missing}' if missing else ''))
    print('\n_CI / non-_CI (geomean ratio; per benchmark: ratio of medians, and the larger of the two'
          ' configurations\' (max-min)/median spreads)')
    for p in ('rndpc', 'lafpc', 'lafb', 'rnd', 'seq', 'laf', 'maf'):
        a, b = f'switch_{p}_CI', f'switch_{p}'
        if a not in times or b not in times:
            continue
        ga, ma, _ = summary(times, a, benches)
        gb, mb, _ = summary(times, b, benches)
        per = []
        for bench in benches:
            if bench in ma and bench in mb:
                sa = (max(times[a][bench]) - min(times[a][bench])) / ma[bench]
                sb = (max(times[b][bench]) - min(times[b][bench])) / mb[bench]
                per.append(f'{bench} {ma[bench] / mb[bench]:.3f} ({100 * max(sa, sb):.0f}%)')
        print(f'{p:6s} {ga / gb:.4f}  ' + ', '.join(per))
    cands = list(dict.fromkeys(args.candidates.split()))
    res = []
    for c in cands:
        if c not in times:
            print(f'\nno E1 runs for {c}', file=sys.stderr)
            return 2
        g, meds, missing = summary(times, c, benches)
        res.append((g, c, meds, missing))
    res = ranked(res)
    print('\nNEW_DEFAULT candidates (best first):')
    for g, c, meds, missing in res:
        f = fails.get(c, {})
        print(f'  {c:18s} geomean {g:.4f} s; failed runs: '
              + (', '.join(f'{b}: {", ".join(r)}' for b, r in sorted(f.items())) or 'none')
              + (f'; missing {missing}' if missing else ''))
        print('    medians: ' + ', '.join(f'{b} {meds[b]:.3f}' for b in benches if b in meds))
    undecided = [(c, missing) for g, c, _, missing in res if math.isnan(g)]
    if undecided:
        print('\nNEW_DEFAULT undecided: ' + '; '.join(f'{c} has no E1 runs of {missing}'
                                                       for c, missing in undecided)
              + ' (a geomean over fewer benchmarks is not comparable)')
        return 1
    best, other = res[0], res[1:]
    tie = [o[1] for o in other if o[0] == best[0]]
    print(f'\nNEW_DEFAULT = {best[1]} (geomean {best[0]:.4f} s'
          + ''.join(f'; {o[1]} {o[0]:.4f} s, ratio {o[0] / best[0]:.4f}' for o in other) + ')'
          + (f'; exact tie with {", ".join(tie)}, chosen by label' if tie else ''))
    return 0


if __name__ == '__main__':
    sys.exit(main())
