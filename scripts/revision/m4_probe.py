#!/usr/bin/env python3
"""M4 investigation probe (Task 11, ruling R25(c)): txbench forced-abort runs at 1 thread, pinned,
for several build variants, interleaved, to split the per-abort cost into its causes.

  m4_probe.py [--runs 5] [--rw "2 8 32 128 512"] [--fails "0 3"]
              [--variants "suicide switch_laf_CI:1 switch_laf_CI:5 switch_lafpc_CI:1 switch_lafpc_CI:5"]
              [--out DIR] [--resume] [--analyze-only]

A variant is <label>[:<cmax>][+LAT|+TS|+MP|+SWDBG|+SWC|+FC] (build flags; with --fails 0 the probe
measures a flag's cost per committed transaction). Each is built once through rev_run.Builder (the runner's build path
and STAMP flag check) and its txbench binary is copied to <out>/bin/<variant>/txbench. Runs are
'taskset -c <cpu> <copy> -r<R/2> -w<R/2> -s14 -z0 [-F<k>] -T<2^24/R> -t 1' with the CPU of E5/E6m4
(scripts/revision/cpusel.py), from stamp-master/, interleaved: repetition, then R+W, then F, then
the variants in an order rotated per step. Every run's CONFIG: line is checked.

Analysis (<out>/probe.csv): per variant, R+W and F the median program time and aborted: count;
per switch variant and R+W:
  d_raw  = (t_v(F) - t_suicide(F)) / aborted_v(F)                 (E6m4's Delta_meas, F = 3)
  d_base = (t_v(0) - t_suicide(0)) / aborted_v(F)                 (difference with no aborts)
  d_abort = d_raw - d_base                                        (cost attributable to aborts)
Exit 0, or 2 refused / 4 build or CONFIG failure / 130 interrupted.
"""
import argparse
import csv
import json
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

from scripts.revision import cpusel, rev_run, revlib, runlock  # noqa: E402
from scripts.revision import experiments as ex  # noqa: E402

COMMITTED_RE = re.compile(r'committed:(\d+), aborted:(\d+)')
VERIFY_RE = re.compile(r'^txbench verify: (PASS|FAIL)', re.M)
DEFAULT_VARIANTS = 'suicide switch_laf_CI:1 switch_laf_CI:5 switch_lafpc_CI:1 switch_lafpc_CI:5'


FLAGS = {'LAT': ex.LAT, 'TS': ex.TS, 'MP': ex.MP, 'SWDBG': ex.SWDBG, 'SWC': ex.SWC, 'FC': ex.FC}


def parse_variant(v):
    """'switch_laf_CI:1+LAT' -> ('switch_laf_CI', 1, ('STM_LATENCY_PROFILE',))."""
    base, *flags = v.split('+')
    label, _, c = base.partition(':')
    return label, int(c) if c else ex.DEFAULT_CMAX, tuple(FLAGS[f] for f in flags)


def vname(label, cmax, extra=()):
    name = label if not label.startswith('switch_') else f'{label}:{cmax}'
    inv = {v: k for k, v in FLAGS.items()}
    return name + ''.join(f'+{inv[e]}' for e in extra)


def fname(name):
    return name.replace(':', '_c').replace('+', '_')


def bench_cmd(rw, fails):
    return ex.txbench_cmd(rw, ex.M4_LOG2S, 0, fails or None)


def _raise_interrupt(signum, frame):
    raise KeyboardInterrupt(f'signal {signum}')


def load(path):
    if not os.path.exists(path):
        return []
    with open(path) as f:
        return [json.loads(l) for l in f if l.strip()]


def analyze(recs, variants, rws, fails):
    by = {}
    for r in recs:
        if r['ok']:
            by.setdefault((r['variant'], r['rw'], r['F']), []).append(r)
    med = {}
    for k, rs in by.items():
        med[k] = (statistics.median(x['time_s'] for x in rs), statistics.median(x['aborted'] for x in rs),
                  len(rs), (max(x['time_s'] for x in rs) - min(x['time_s'] for x in rs)) /
                  statistics.median(x['time_s'] for x in rs),
                  statistics.median(x['committed'] for x in rs))
    rows = []
    for v in variants:
        for rw in rws:
            for f in fails:
                if (v, rw, f) not in med:
                    continue
                t, a, n, spread, ncom = med[(v, rw, f)]
                row = {'variant': v, 'rw': rw, 'F': f, 'n': n, 'time_med_s': t, 'aborted_med': a,
                       'spread': spread}
                base = med.get((v.split('+')[0], rw, f))
                if '+' in v and base:      # an instrumentation flag's cost per committed transaction
                    row['flag_per_commit_ns'] = (t - base[0]) / ncom * 1e9
                su = med.get(('suicide', rw, f))
                if v != 'suicide' and '+' not in v and su and f > 0 and a:
                    row['d_raw_ns'] = (t - su[0]) / a * 1e9
                    b, sb = med.get((v, rw, 0)), med.get(('suicide', rw, 0))
                    if b and sb:
                        row['d_base_ns'] = (b[0] - sb[0]) / a * 1e9
                        row['d_abort_ns'] = row['d_raw_ns'] - row['d_base_ns']
                if f > 0 and (v, rw, 0) in med and a:
                    row['per_abort_self_ns'] = (t - med[(v, rw, 0)][0]) / a * 1e9
                rows.append(row)
    return rows


def main(argv=None):
    argv = sys.argv if argv is None else argv
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--runs', type=int, default=5)
    ap.add_argument('--rw', type=lambda s: [int(x) for x in s.split()], default=ex.TXB_RW)
    ap.add_argument('--fails', type=lambda s: [int(x) for x in s.split()], default=[0, ex.M4_FORCED_ABORTS])
    ap.add_argument('--variants', default=DEFAULT_VARIANTS)
    ap.add_argument('--out', default=os.path.join(rev_run.DEFAULT_OUT_ROOT, '_m4probe', ex.hostname()))
    ap.add_argument('--resume', action='store_true')
    ap.add_argument('--analyze-only', action='store_true')
    args = ap.parse_args(argv[1:])
    out = os.path.abspath(args.out)
    vlist = [parse_variant(v) for v in args.variants.split()]
    names = [vname(*v) for v in vlist]
    runs_path = os.path.join(out, 'runs.jsonl')
    if not args.analyze_only:
        try:            # one revision run at a time per checkout (runlock.py, I3); held until exit
            lock = runlock.acquire('m4_probe.py ' + ' '.join(argv[1:]))  # noqa: F841
        except runlock.LockHeld as e:
            print(f'[M4probe] REFUSED: {e}', file=sys.stderr)
            return 2
        if os.path.exists(runs_path) and not args.resume:
            print(f'REFUSED: {out} has results (--resume or another --out)', file=sys.stderr)
            return 2
        dirty = rev_run.git_dirty_sources()
        if dirty:
            print('REFUSED: uncommitted STM source changes: ' + ', '.join(dirty), file=sys.stderr)
            return 2
        for sig in (signal.SIGTERM, signal.SIGHUP):
            signal.signal(sig, _raise_interrupt)
        os.chdir(REPO_ROOT)
        cpu = cpusel.default_cpus()[0]
        os.makedirs(os.path.join(out, 'logs'), exist_ok=True)
        revlib.write_meta(out, argv, {'experiment': 'M4probe', 'pin_cpu': cpu, 'variants': names,
                                      'rw': args.rw, 'fails': args.fails, 'runs': args.runs})
        head = rev_run.git_head()
        builder = rev_run.Builder()
        try:
            for (label, cmax, extra), name in zip(vlist, names):
                bindir = os.path.join(out, 'bin', name)
                marker = os.path.join(bindir, 'built.json')
                if args.resume and os.path.exists(marker) and json.load(open(marker)).get('git_hash') == head:
                    continue
                runs = [ex._run(label, 'txbench', 1, bench_cmd(args.rw[0], 0), cmax=cmax, extra=extra)]
                print(f'[M4probe] {rev_run.stamp()} build {name}', flush=True)
                builder(runs[0].config_key, runs, os.path.join(out, 'builds', fname(name)))
                os.makedirs(bindir, exist_ok=True)
                shutil.copy2(os.path.join(rev_run.STAMP_DIR, 'txbench', 'txbench'),
                             os.path.join(bindir, 'txbench'))
                json.dump({'git_hash': head, 'variant': name}, open(marker, 'w'))
            builder.restore()
            done = {(r['variant'], r['rw'], r['F'], r['rep']) for r in load(runs_path) if r['ok']}
            steps = [(rep, rw, f) for rep in range(args.runs) for rw in args.rw for f in args.fails]
            total, k = len(steps) * len(vlist), 0
            for si, (rep, rw, f) in enumerate(steps):
                order = list(zip(vlist, names))
                order = order[si % len(order):] + order[:si % len(order)]
                for (label, cmax, extra), name in order:
                    k += 1
                    if (name, rw, f, rep) in done:
                        continue
                    run = ex._run(label, f'txbench_rw{rw}_F{f}', 1, bench_cmd(rw, f), cmax=cmax,
                                  extra=extra)
                    binary = os.path.join(out, 'bin', name, 'txbench')
                    cmd = f'taskset -c {cpu} {binary} ' + run.full_cmd.split(None, 1)[1]
                    print(f'[M4probe] {rev_run.stamp()} {k}/{total} rep {rep + 1} rw {rw} F{f} {name}',
                          flush=True)
                    t0 = time.time()
                    output, status, wall = rev_run.run_command(cmd, rev_run.STAMP_DIR)
                    with open(os.path.join(out, 'logs', fname(name) + '.stm'), 'a') as fh:
                        fh.write(f'Executing: {cmd}\n{output}')
                    bad = rev_run.config_diff(ex.expected_config_for(run), revlib.parse_config_line(output))
                    m = re.search(ex.time_pattern(run.cmd), output)
                    c = COMMITTED_RE.search(output)
                    v = VERIFY_RE.search(output)
                    ok = status == 'ok' and m and c and v and v.group(1) == 'PASS' and not bad
                    rec = {'t_start': round(t0, 3), 'variant': name, 'label': label, 'cmax': cmax,
                           'extra': list(extra),
                           'rw': rw, 'F': f, 'rep': rep, 'status': status, 'ok': bool(ok),
                           'time_s': float(m.group(1)) if m else None,
                           'committed': int(c.group(1)) if c else None,
                           'aborted': int(c.group(2)) if c else None, 'wall_s': round(wall, 3),
                           'config_bad': bad, 'git_hash': head,
                           'swcost': revlib.parse_swcost(output)}
                    with open(runs_path, 'a') as fh:
                        fh.write(json.dumps(rec) + '\n')
                    if bad:
                        print(f'[M4probe] ABORTED: CONFIG mismatch {name}: {bad}', file=sys.stderr)
                        return 4
                    if not ok:
                        print(f'[M4probe]   FAILED: {status}', flush=True)
        except rev_run.PhaseAborted as e:
            print(f'[M4probe] ABORTED: {e}', file=sys.stderr)
            return 4
        except KeyboardInterrupt:
            print('[M4probe] INTERRUPTED', file=sys.stderr)
            return 130
        finally:
            builder.restore()
    rows = analyze(load(runs_path), names, args.rw, args.fails)
    cols = ['variant', 'rw', 'F', 'n', 'time_med_s', 'aborted_med', 'spread', 'd_raw_ns', 'd_base_ns',
            'd_abort_ns', 'per_abort_self_ns', 'flag_per_commit_ns']
    with open(os.path.join(out, 'probe.csv'), 'w', newline='') as fh:
        w = csv.DictWriter(fh, fieldnames=cols)
        w.writeheader()
        for r in rows:
            w.writerow({k: (f'{r[k]:.4f}' if isinstance(r.get(k), float) else r.get(k, '')) for k in cols})
    for r in rows:
        extra = ''.join(f' {k}={r[k]:8.1f}' for k in ('d_raw_ns', 'd_base_ns', 'd_abort_ns',
                                                         'per_abort_self_ns', 'flag_per_commit_ns')
                        if k in r)
        print(f"{r['variant']:20s} rw={r['rw']:4d} F{r['F']} n={r['n']} t={r['time_med_s']:.4f}s "
              f"spread={100 * r['spread']:4.1f}% aborted={r['aborted_med']:.0f}{extra}")
    return 0


if __name__ == '__main__':
    sys.exit(main())
