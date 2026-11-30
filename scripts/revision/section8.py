#!/usr/bin/env python3
"""Spec §8 summary for validate_local.sh: one PASS/FAIL line per acceptance item.

  section8.py --checks <csv_dir>/checks.csv --steps <steps.tsv> [--pert <summary.csv>]

Inputs:
  checks.csv   tables/parse_revision.py's (check, subject, verdict, detail) rows
  steps.tsv    one line per validate_local.sh step: <step>\t<exit code>\t<note>
  summary.csv  scripts/revision/perturbation.py's per (label, flag) rows (§8.7)

Every item is PASS only if it has evidence (at least one check row or step) and nothing in it
FAILs; an item without evidence is FAIL ('no evidence'). Exit 0 if every item PASSes, else 1.
"""
import argparse
import collections
import csv
import sys

# §8 item -> (title, check names, steps). Checks on MCATS subjects ('/mcats/') belong to 8.10.
ITEMS = [
    ('prereq', 'unit tests (tests/revision, tests/switcher, tests/lat, tests/tput, microbench)',
     [], ['tests']),
    ('8.1', 'every E1-E8 configuration builds, CONFIG: matches the label',
     ['config', 'provenance', 'planned', 'bench', 'label', 'runs_jsonl', 'experiment',
      'e8_default', 'records', 'pscr'],
     ['E1', 'E2', 'E3', 'E4', 'E5', 'E6abl', 'E6m4', 'E6m6', 'E7', 'E8']),
    ('8.2', 'old policies 0-3 preprocess identically to master', [], ['oldpol']),
    ('8.3', 'STAMP correctness: every run complete, genome matches', ['complete', 'genome'], []),
    ('8.4', 'new policies resume every index; lafb max_bypass <= K + cmax - 1',
     ['swdbg_resume_all', 'swdbg_lafb_bound'], []),
    ('8.5', 'E3: latency samples = commits, W = S = 0 without switching, L >= W',
     ['lat_n_committed', 'lat_nonswitch_WS_zero', 'lat_L_ge_W'], []),
    ('8.6', 'E4: last TS sample = commits, sampler CPU < 1%',
     ['ts_last_committed', 'ts_sampler_cpu'], []),
    ('8.7', 'perturbation of LAT and TS within 3% (geomean, 10 benchmarks)', [], ['pert']),
    ('8.8', 'txbench verify PASS everywhere; identical access hash', ['txbench_verify',
                                                                     'txbench_hash'], ['txbench']),
    ('8.9', 'E5: M1 IQR < 10% of median; M4 within 25% of M1+M2+M3+back-off',
     ['mb_format', 'mb_m1_iqr', 'm4_consistency'], []),
    ('8.10', 'MCATS builds with and without the sampler; sampler commits = MCATS commits',
     ['ts_last_committed', 'ts_sampler_cpu'], ['mcats_nots']),
    ('8.11', 'run_epyc.sh --dry-run prints the commands and an estimate', [], ['dryrun']),
]
MCATS_ITEM = '8.10'
TS_CHECKS = {'ts_last_committed', 'ts_sampler_cpu'}
PHASES = {'E1', 'E2', 'E3', 'E4', 'E5', 'E6abl', 'E6m4', 'E6m6', 'E7', 'E8'}


def step_ok(step, rc):
    """A rev_run.py phase that exits 3 built and ran everything but some runs failed: that is
    §8.3's 'complete' check (one FAIL row per short run), not a build failure (§8.1)."""
    return rc == 0 or (step in PHASES and rc == 3)


def item_of(check, subject):
    """The §8 item a checks.csv row belongs to (None if unmapped)."""
    if check in TS_CHECKS:
        return MCATS_ITEM if '/mcats/' in subject else '8.6'
    for item, _, checks, _ in ITEMS:
        if check in checks and item != MCATS_ITEM:
            return item
    return None


def read_checks(path):
    with open(path, newline='') as f:
        return list(csv.DictReader(f))


def read_steps(path):
    steps = collections.OrderedDict()
    with open(path) as f:
        for line in f:
            parts = line.rstrip('\n').split('\t')
            if len(parts) >= 2 and parts[0]:
                steps[parts[0]] = (int(parts[1]), parts[2] if len(parts) > 2 else '')
    return steps


def read_pert(path):
    if not path:
        return []
    try:
        with open(path, newline='') as f:
            return list(csv.DictReader(f))
    except OSError:
        return []


def summarize(checks, steps, pert, step_ok=step_ok):
    """[(item, title, verdict, n_pass, n_fail, [fail details])]."""
    per = collections.defaultdict(lambda: [0, 0, []])
    unmapped = []
    for r in checks:
        item = item_of(r['check'], r['subject'])
        if item is None:
            unmapped.append(r)
            continue
        acc = per[item]
        if r['verdict'] == 'PASS':
            acc[0] += 1
        else:
            acc[1] += 1
            acc[2].append(f"{r['check']} {r['subject']}: {r['detail']}")
    out = []
    for item, title, _, item_steps in ITEMS:
        acc = per[item]
        for s in item_steps:
            if s not in steps:
                continue
            rc, note = steps[s]
            if step_ok(s, rc):
                acc[0] += 1
            else:
                acc[1] += 1
                acc[2].append(f'step {s}: exit {rc}' + (f' ({note})' if note else ''))
        if item == '8.7':
            gated = [p for p in pert if p.get('verdict') in ('PASS', 'FAIL')]
            if not gated:
                acc[1] += 1
                acc[2].append('no gated row (LAT/TS) in the perturbation summary.csv')
            for p in gated:
                if p['verdict'] == 'PASS':
                    acc[0] += 1
                else:
                    acc[1] += 1
                    acc[2].append(f"perturbation {p['label']} +{p['flag']}: geomean ratio "
                                  f"{float(p['geomean_ratio']):.4f} {p.get('note', '')}".rstrip())
        n_pass, n_fail, fails = acc
        if n_pass + n_fail == 0:
            verdict, fails = 'FAIL', ['no evidence (step not run, no check rows)']
        else:
            verdict = 'PASS' if n_fail == 0 else 'FAIL'
        out.append((item, title, verdict, n_pass, n_fail, fails))
    if unmapped:
        fails = [f"{r['check']} {r['subject']}: {r['detail']}" for r in unmapped
                 if r['verdict'] != 'PASS']
        out.append(('other', 'checks not mapped to a §8 item', 'FAIL' if fails else 'PASS',
                    sum(r['verdict'] == 'PASS' for r in unmapped), len(fails), fails))
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--checks', required=True)
    ap.add_argument('--steps', required=True)
    ap.add_argument('--pert', default=None)
    ap.add_argument('--max-details', type=int, default=8)
    args = ap.parse_args(argv)
    try:
        checks = read_checks(args.checks)
    except OSError as e:
        print(f'cannot read {args.checks}: {e}', file=sys.stderr)
        checks = []
    res = summarize(checks, read_steps(args.steps), read_pert(args.pert))
    print('== spec §8 summary (local) ==')
    for item, title, verdict, n_pass, n_fail, fails in res:
        print(f'{verdict:4s} §{item:6s} {title}  [{n_pass} pass, {n_fail} fail]')
        for d in fails[:args.max_details]:
            print(f'       - {d}')
        if len(fails) > args.max_details:
            print(f'       ... {len(fails) - args.max_details} more (see checks.csv)')
    n_fail = sum(1 for r in res if r[2] != 'PASS')
    print(f'== §8: {sum(1 for r in res if r[2] == "PASS")} PASS, {n_fail} FAIL ==')
    return 1 if n_fail else 0


if __name__ == '__main__':
    sys.exit(main())
