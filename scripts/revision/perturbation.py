#!/usr/bin/env python3
"""Perturbation check of the instrumentation flags (spec §8.7; Task 11 Step 2).

  perturbation.py [--runs 3] [--threads 32] [--labels "suicide switch_laf_CI"] [--no-mp]
                  [--cmax 5] [--flags "LAT TS MP SWC SWCFC"]
                  [--bench "..."] [--out DIR] [--resume] [--analyze-only]

For every label it builds three variants, uninstrumented, +STM_LATENCY_PROFILE and
+STM_THROUGHPUT_SAMPLE (plus +SWITCH_STM_METRIC_PROFILE for switch labels, informational: E1's
PSCR build), each once, through rev_run.Builder (the runner's configure/build path, with its
STAMP compile-flag check), and copies the STAMP binaries of each variant to <out>/bin/<variant>/.
The runs are then interleaved: repetition-major, then benchmark, then variant in an order rotated
per (repetition, benchmark), all from stamp-master/ as rev_run runs them. So every variant of a
benchmark runs within a minute of the others, and slow drift (thermal, background load) cannot
masquerade as instrumentation overhead. Every run's CONFIG: line is checked against the variant
(revlib.expected_config); a mismatch aborts.

--flags replaces the set of instrumented variants (one per name; --no-mp then has no effect), and
--cmax sets the coroutines per thread of the switch labels. With SWC (SWITCH_STM_COST_PROFILE,
informational like MP) every run's SWCOST record is stored, and swcost.csv gets one row per
benchmark: medians over the runs, each column on its own, of the number of timed switches, the
share that resumed another coroutine, the ns per switch (total; coroutine switch, random wait,
precheck and rest of the decision, after the stamp correction of revlib.swcost_ns), the
prechecks per switch, the share of the thread time (program time x threads) in percent, and the
switches dropped or descheduled (big), which are not timed. The E10swc measurement is
'--cmax 2 --labels "switch_rndpc_CI switch_lafpc_CI" --flags SWC', once per thread count
(docs/revision/EPYC-RUNBOOK.md). SWCFC is SWC in a build that also has SWITCH_STM_FULL_CTX (the
yield of an aborted transaction saves and restores the full context); swcost.csv has one row per
flag, named in its last column. The E11fc measurement is
'--cmax 2 --labels "switch_lafpc_CI" --flags "SWC SWCFC"' on three benchmarks, once per thread count.

Metric (spec §8.7): per benchmark, median program time (the benchmark's own timer, the regex of
experiments.time_pattern) with the flag / without; then the geometric mean over the benchmarks.
PASS iff |geomean - 1| <= 0.03 for LAT and TS. MP is reported with the same method, no verdict.
A benchmark without a complete run in both variants makes the flag FAIL (not evaluated).

Writes <out>/runs.jsonl (one record per execution), logs/<variant>.stm (raw output),
perturbation.csv (per label, flag, benchmark) and summary.csv (per label, flag), meta.json,
and swcost.csv if a run has a SWCOST record. --analyze-only redoes the analysis of a finished
directory from its runs.jsonl, for the variants and benchmarks its meta.json recorded.
Default out: results/revision/PERT/<host>. Exit 0 all gated flags PASS, 1 a FAIL, 2 refused,
4 build failure or CONFIG mismatch, 130 interrupted.
"""
import argparse
import csv
import json
import math
import os
import re
import shutil
import signal
import statistics
import sys
import time

sys.dont_write_bytecode = True
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from scripts.revision import experiments as ex  # noqa: E402
from scripts.revision import rev_run, revlib, runlock  # noqa: E402

LIMIT = 0.03
FLAG_NAMES = {ex.LAT: 'LAT', ex.TS: 'TS', ex.MP: 'MP', ex.SWC: 'SWC'}
COMBOS = {'SWCFC': (ex.SWC, ex.FC)}          # a --flags name that stands for several defines
GATED = ('LAT', 'TS')
DEFAULT_LABELS = ['suicide', 'switch_laf_CI']
GENOME_RE = re.compile(r'Sequence matches gene: (yes|no)')


def variants(labels, with_mp=True, flags=None):
    """[(name, label, extra tuple, flag name or 'none')]. flags: names of FLAG_NAMES or COMBOS,
    one instrumented variant each, instead of LAT, TS and (switch labels, with_mp) MP."""
    by_name = dict({v: (k,) for k, v in FLAG_NAMES.items()}, **COMBOS)
    out = []
    for label in labels:
        names = flags
        if names is None:
            names = ['LAT', 'TS'] + (['MP'] if with_mp and label.startswith('switch_') else [])
        out.append((f'{label}+none', label, (), 'none'))
        out += [(f'{label}+{f}', label, by_name[f], f) for f in names]
    return out


def runs_of(label, extra, benches, threads, cmax=ex.DEFAULT_CMAX):
    return [ex._run(label, b, threads, cmax=cmax, extra=list(extra)) for b in benches]


def rotated(seq, k):
    k %= len(seq)
    return seq[k:] + seq[:k]


def program_time(cmd, output):
    m = re.search(ex.time_pattern(cmd), output)
    return float(m.group(1)) if m else None


def classify(run, output, status):
    """(ok, reason, time_s)."""
    t = program_time(run.cmd, output)
    if status != 'ok':
        return False, status, t
    if t is None:
        return False, 'no_time', t
    if run.bench == 'genome':
        g = GENOME_RE.search(output)
        if not g or g.group(1) != 'yes':
            return False, 'genome_mismatch', t
    return True, '', t


def load_records(path):
    recs = []
    if os.path.exists(path):
        with open(path) as f:
            for line in f:
                line = line.strip()
                if line:
                    recs.append(json.loads(line))
    return recs


def geomean(xs):
    return math.exp(sum(math.log(x) for x in xs) / len(xs))


def analyze(recs, vlist, benches, limit=LIMIT):
    """(per-bench rows, summary rows). Ratios of medians of program time (and of wall time)."""
    times = {}
    walls = {}
    for r in recs:
        if r.get('ok'):
            times.setdefault((r['variant'], r['bench']), []).append(r['time_s'])
            walls.setdefault((r['variant'], r['bench']), []).append(r['wall_s'])
    rows, summary = [], []
    labels = []
    for _, label, _, _ in vlist:
        if label not in labels:
            labels.append(label)
    for label in labels:
        base = f'{label}+none'
        for vname, vlabel, _, fname in vlist:
            if vlabel != label or fname == 'none':
                continue
            ratios, wratios, missing = [], [], []
            for b in benches:
                tb, tf = times.get((base, b), []), times.get((vname, b), [])
                if not tb or not tf:
                    missing.append(b)
                    continue
                mb_, mf = statistics.median(tb), statistics.median(tf)
                wb, wf = statistics.median(walls[(base, b)]), statistics.median(walls[(vname, b)])
                ratio = mf / mb_
                ratios.append(ratio)
                wratios.append(wf / wb)
                rows.append({'label': label, 'flag': fname, 'bench': b, 'n_base': len(tb),
                             'n_flag': len(tf), 'med_base_s': mb_, 'med_flag_s': mf,
                             'ratio': ratio, 'wall_ratio': wf / wb,
                             'spread_base': (max(tb) - min(tb)) / mb_,
                             'spread_flag': (max(tf) - min(tf)) / mf})
            g = geomean(ratios) if ratios else float('nan')
            gw = geomean(wratios) if wratios else float('nan')
            gated = fname in GATED
            if missing:
                verdict = 'FAIL' if gated else 'INFO'
                note = 'not evaluated for ' + ' '.join(missing)
            else:
                verdict = ('PASS' if abs(g - 1) <= limit else 'FAIL') if gated else 'INFO'
                note = ''
            summary.append({'label': label, 'flag': fname, 'n_bench': len(ratios),
                            'geomean_ratio': g, 'geomean_wall_ratio': gw,
                            'verdict': verdict, 'note': note})
    return rows, summary


SWCOST_COLS = ['switches', 'other_share', 'ns_switch', 'ns_ctx', 'ns_wait', 'ns_precheck', 'ns_rest',
               'prechecks_per_switch', 'ns_per_precheck', 'share_pct', 'dropped', 'big',
               'big_share_min_pct']


def swcost_rows(recs):
    """One row per (variant, benchmark, threads, cmax) with a SWCOST record, in order of first
    appearance; every column of SWCOST_COLS is the median over the complete runs, each on its
    own. A run without a timed switch counts for switches, dropped and big only; a column no run
    has a value for is ''. big_share_min_pct: the 'big' switches took at least 2^20 ticks each;
    that much of the program time x threads is missing from share_pct. ns_ctx and ns_per_precheck
    also have a _mean and a _std column, the mean and the sample standard deviation over the runs.

    Every run is corrected with the same clock-read cost, the median stamp_ticks of all runs: a
    run's own back-to-back estimate is now and then 1 tick instead of the usual value."""
    groups = {}
    for r in recs:
        if r.get('ok') and r.get('swcost'):
            groups.setdefault((r['variant'], r['bench'], r['threads'], r['cmax']), []).append(r)
    rows = []
    stamp = statistics.median([r['swcost']['stamp_ticks'] for rs in groups.values() for r in rs] or [0])
    for (_, bench, threads, cmax), rs in groups.items():
        cols = {}
        for r in rs:
            sw = r['swcost']
            vals = {'switches': sw['n'], 'dropped': sw['yields'] - sw['n'] - sw['big'], 'big': sw['big']}
            if sw['tsc_khz']:
                vals['big_share_min_pct'] = (100 * sw['big'] * 2**20 / (sw['tsc_khz'] * 1e3)
                                             / (r['time_s'] * threads))
            ns = revlib.swcost_ns(dict(sw, stamp_ticks=stamp))
            if ns:
                vals.update(other_share=sw['n_diff'] / sw['n'], ns_switch=ns['total'],
                            ns_ctx=ns['ctx'], ns_wait=ns['wait'], ns_precheck=ns['pre'],
                            ns_rest=ns['rest'], prechecks_per_switch=sw['pre_n'] / sw['n'],
                            share_pct=100 * ns['total'] * 1e-9 * sw['n'] / (r['time_s'] * threads))
                if sw['pre_n']:
                    vals['ns_per_precheck'] = ns['pre'] * sw['n'] / sw['pre_n']
            for k, v in vals.items():
                cols.setdefault(k, []).append(v)
        row = {'label': rs[0]['label'], 'bench': bench, 'threads': threads, 'cmax': cmax,
               'n_runs': len(rs)}
        for k in SWCOST_COLS:
            row[k] = statistics.median(cols[k]) if k in cols else ''
        for k in ('ns_ctx', 'ns_per_precheck'):           # the table of the paper is mean +- std
            v = cols.get(k, [])
            row[k + '_mean'] = statistics.mean(v) if v else ''
            row[k + '_std'] = statistics.stdev(v) if len(v) > 1 else ''
        row['flag'] = rs[0].get('flag', '')               # last: the older columns keep their place
        rows.append(row)
    return rows


def report_swcost(rows):
    print('switch cost, ns per switch (medians over the runs):')
    for r in rows:
        ns = ('  '.join(f"{k[3:]} {r[k]:7.1f}" for k in ('ns_switch', 'ns_ctx', 'ns_wait', 'ns_precheck',
                                                        'ns_rest'))
              + f"  prechecks/switch {r['prechecks_per_switch']:.2f}  other {100 * r['other_share']:.1f}%"
              f"  thread time {r['share_pct']:.4f}%") if r['ns_switch'] != '' else 'no timed switch'
        print(f"  {r['label']} {r['flag']:5s} cmax {r['cmax']} {r['bench']:12s} {r['threads']:3d} threads: "
              f"switches {r['switches']:.0f}  {ns}  dropped {r['dropped']:.0f}  big {r['big']:.0f}")


def write_csv(path, rows):
    if not rows:
        open(path, 'w').close()
        return
    with open(path, 'w', newline='') as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        for r in rows:
            w.writerow({k: (f'{v:.6f}' if isinstance(v, float) else v) for k, v in r.items()})


def report(rows, summary):
    for s in summary:
        print(f"{s['verdict']:4s} perturbation {s['label']} +{s['flag']}: geomean ratio "
              f"{s['geomean_ratio']:.4f} ({100 * (s['geomean_ratio'] - 1):+.2f}%, wall "
              f"{100 * (s['geomean_wall_ratio'] - 1):+.2f}%) over {s['n_bench']} benchmarks"
              + (f"; {s['note']}" if s['note'] else ''))


def _raise_interrupt(signum, frame):
    raise KeyboardInterrupt(f'signal {signum}')


def main(argv=None):
    argv = sys.argv if argv is None else argv
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--runs', type=int, default=ex.LOCAL_RUNS)
    ap.add_argument('--threads', type=int, default=ex.THREADS['local'])
    ap.add_argument('--labels', type=str.split, default=DEFAULT_LABELS)
    ap.add_argument('--no-mp', action='store_true', help='skip the informational MP variant')
    ap.add_argument('--cmax', type=int, default=ex.DEFAULT_CMAX, help='coroutines per thread (switch labels)')
    ap.add_argument('--flags', type=str.split, default=None,
                    help='instrumented variants, names of ' + ' '.join([*FLAG_NAMES.values(), *COMBOS])
                         + ' (default: LAT TS, and MP for switch labels)')
    ap.add_argument('--bench', type=str.split, default=ex.STAMP10)
    ap.add_argument('--out', default=os.path.join(rev_run.DEFAULT_OUT_ROOT, 'PERT', ex.hostname()))
    ap.add_argument('--resume', action='store_true', help='reuse built binaries and completed runs')
    ap.add_argument('--analyze-only', action='store_true')
    args = ap.parse_args(argv[1:])
    out = os.path.abspath(args.out)
    unknown = [f for f in args.flags or [] if f not in FLAG_NAMES.values() and f not in COMBOS]
    if unknown:
        ap.error('unknown --flags name: ' + ' '.join(unknown))
    vlist = variants(args.labels, not args.no_mp, args.flags)
    runs_path = os.path.join(out, 'runs.jsonl')

    if not args.analyze_only:
        try:            # one revision run at a time per checkout (runlock.py, I3); held until exit
            lock = runlock.acquire('perturbation.py ' + ' '.join(argv[1:]))  # noqa: F841
        except runlock.LockHeld as e:
            print(f'[PERT] REFUSED: {e}', file=sys.stderr)
            return 2
        if os.path.exists(runs_path) and not args.resume:
            print(f'REFUSED: {out} has results; pass --resume or another --out', file=sys.stderr)
            return 2
        dirty = rev_run.git_dirty_sources()
        if dirty:
            print('REFUSED: uncommitted changes in the STM sources: ' + ', '.join(dirty),
                  file=sys.stderr)
            return 2
        for sig in (signal.SIGTERM, signal.SIGHUP):
            signal.signal(sig, _raise_interrupt)
        os.chdir(REPO_ROOT)
        os.makedirs(os.path.join(out, 'logs'), exist_ok=True)
        revlib.write_meta(out, argv, {'experiment': 'PERT', 'runs': args.runs, 'threads': args.threads,
                                      'cmax': args.cmax, 'flags': args.flags,
                                      'variants': [v[0] for v in vlist], 'benches': args.bench,
                                      'limit': LIMIT, 'yada_fix': rev_run.yada_fix_state()})
        builder = rev_run.Builder()
        head = rev_run.git_head()
        done = {(r['variant'], r['bench'], r['rep']) for r in load_records(runs_path) if r.get('ok')}
        pending = {v[0] for v in vlist for b in args.bench for rep in range(args.runs)
                   if (v[0], b, rep) not in done}
        try:
            for vname, label, extra, _ in vlist:
                if vname not in pending:
                    continue                 # every run of this variant is complete: no rebuild
                bindir = os.path.join(out, 'bin', vname)
                marker = os.path.join(bindir, 'built.json')
                runs = runs_of(label, extra, args.bench, args.threads, args.cmax)
                if args.resume and os.path.exists(marker):
                    with open(marker) as f:
                        if json.load(f).get('git_hash') == head:
                            print(f'[PERT] reuse binaries of {vname}', flush=True)
                            continue
                print(f'[PERT] {rev_run.stamp()} build {vname}', flush=True)
                builder(runs[0].config_key, runs, os.path.join(out, 'builds', vname))
                os.makedirs(bindir, exist_ok=True)
                for b in sorted({ex.binary_of(r.cmd) for r in runs}):
                    shutil.copy2(os.path.join(rev_run.STAMP_DIR, b, b), os.path.join(bindir, b))
                with open(marker, 'w') as f:
                    json.dump({'git_hash': head, 'variant': vname, 'date': time.ctime()}, f)
            builder.restore()
            total = args.runs * len(args.bench) * len(vlist)
            k = 0
            for rep in range(args.runs):
                for bi, bench in enumerate(args.bench):
                    for vname, label, extra, fname in rotated(vlist, rep * len(args.bench) + bi):
                        k += 1
                        if (vname, bench, rep) in done:
                            continue
                        run = ex._run(label, bench, args.threads, cmax=args.cmax, extra=list(extra))
                        binary = os.path.join(out, 'bin', vname, ex.binary_of(run.cmd))
                        cmd = binary + ' ' + run.full_cmd.split(None, 1)[1]
                        print(f'[PERT] {rev_run.stamp()} {k}/{total} rep {rep + 1} {bench} {vname}',
                              flush=True)
                        t_start = time.time()
                        output, status, wall = rev_run.run_command(cmd, rev_run.STAMP_DIR)
                        with open(os.path.join(out, 'logs', f'{vname}.stm'), 'a') as f:
                            f.write(f'Executing: {run.full_cmd}\nPERT_BINARY: {binary}\n{output}')
                            if status != 'ok':
                                f.write(f'RUN_FAILED: {status} cmd={run.full_cmd}\n')
                        got = revlib.parse_config_line(output)
                        exp_cfg = ex.expected_config_for(run)
                        bad = rev_run.config_diff(exp_cfg, got)
                        ok, reason, t = classify(run, output, status)
                        rec = {'t_start': round(t_start, 3), 'variant': vname, 'label': label,
                               'flag': fname, 'bench': bench, 'rep': rep, 'status': status,
                               'ok': ok and not bad, 'reason': reason or ('config_mismatch' if bad else ''),
                               'time_s': t, 'wall_s': round(wall, 3), 'git_hash': head,
                               'threads': args.threads, 'cmax': args.cmax,
                               'swcost': revlib.parse_swcost(output)}
                        with open(runs_path, 'a') as f:
                            f.write(json.dumps(rec) + '\n')
                        if (got or status == 'ok') and bad:
                            print(f'[PERT] ABORTED: CONFIG mismatch for {vname} {bench}: {bad}',
                                  file=sys.stderr)
                            return 4
                        if not ok:
                            print(f'[PERT]   FAILED: {reason}', flush=True)
        except rev_run.PhaseAborted as e:
            print(f'[PERT] ABORTED: {e}', file=sys.stderr)
            return 4
        except KeyboardInterrupt:
            print('[PERT] INTERRUPTED (config files restored; rerun with --resume)', file=sys.stderr)
            return 130
        finally:
            builder.restore()

    benches = args.bench
    meta_path = os.path.join(out, 'meta.json')
    if args.analyze_only and os.path.exists(meta_path):
        # the variants and benchmarks of the run itself, not this call's defaults: without them a
        # bare --analyze-only would rewrite perturbation.csv and summary.csv for variants that
        # were never run
        with open(meta_path) as f:
            meta = json.load(f)
        if meta.get('variants') and meta.get('benches'):
            vlist = [(v, v.rsplit('+', 1)[0], (), v.rsplit('+', 1)[1]) for v in meta['variants']]
            benches = meta['benches']
    recs = load_records(runs_path)
    rows, summary = analyze(recs, vlist, benches)
    write_csv(os.path.join(out, 'perturbation.csv'), rows)
    write_csv(os.path.join(out, 'summary.csv'), summary)
    report(rows, summary)
    sw_rows = swcost_rows(recs)
    if sw_rows:
        write_csv(os.path.join(out, 'swcost.csv'), sw_rows)
        report_swcost(sw_rows)
    return 1 if any(s['verdict'] == 'FAIL' for s in summary) else 0


if __name__ == '__main__':
    sys.exit(main())
