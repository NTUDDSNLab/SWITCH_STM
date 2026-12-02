#!/usr/bin/env python3
"""Write the Task 10 fixture results tree (tests/revision/fixtures/tree by default).

Small hand-written logs in the formats the real runs print (copied from results/revision/T4,
T5, T6, T13 and E2 logs): CONFIG, app output, TS / LAT / SWDBG / PSCR records, MCATS lines with
their literal '\\t' / '\\n', RUN_FAILED markers, runs.jsonl and meta.json as rev_run.py writes
them. Deterministic; test_parse_revision.FixtureTreeTest checks that the committed tree equals
this script's output. It deliberately does not import the parser under test. The intruder
long input comes from scripts/revision/inputs.py, so rerun this script after changing it.

Deliberate defects (each one must show up in runs.csv / checks.csv):
- E1   switch_lafpc_CI intruder run 2 crashes (RUN_FAILED: exit=-11, no PSCR)
- E7   mcats yada at 32 threads crashes (RUN_FAILED: exit=-11)
- E8   polka yada run 2 times out (RUN_FAILED: timeout)
- E8   shrink genome run 2 prints 'Sequence matches gene: no'
- E8   rejected/switch_lafb_CI_32.stm holds a block built with POLICY=2
- E6m4 switch_lafpc_CI at R+W=8 is 40% above the R18 prediction (M4 FAIL)
- E2   summary.json plans switch_rndpc intruder, which has no block (a phase that stopped early)
"""
import json
import os
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(HERE, '..', '..', '..', 'scripts', 'revision'))
from inputs import LONG_INPUTS  # noqa: E402  (the long inputs are recalibrated on EPYC)
HOST = 'fixhost'
GIT = 'f1x7ure0000000000000000000000000000000000'
MCATS = '/opt/stmMCATS/stamp'

CMD = {
    'intruder': './intruder/intruder -a10 -l128 -n262144 -s1 -t',
    'genome': './genome/genome -g16384 -s64 -n16777216 -t',
    'yada': './yada/yada -a15 -i yada/inputs/ttimeu1000000.2 -t',
    'kmeans_high': './kmeans/kmeans -m15 -n15 -t0.00001 -i kmeans/inputs/random-n65536-d32-c16.txt -p',
    'intruder_long': './intruder/intruder ' + LONG_INPUTS['intruder'],
}
MCATS_CMD = {
    'intruder': f'{MCATS}/intruder/intruder -a10 -l128 -n262144 -s1 -t',
    'yada': f'{MCATS}/yada/yada -a15 -i {MCATS}/yada/inputs/ttimeu1000000.2 -t',
    'intruder_long': f'{MCATS}/intruder/intruder ' + LONG_INPUTS['intruder'],
}
POLICY = {'rnd': 0, 'seq': 1, 'laf': 2, 'maf': 3, 'rndpc': 4, 'lafpc': 5, 'lafb': 6}


def config(label, cmax=5, lat=0, ts=0, swdbg=0, mp=0, policy=None):
    d = dict(SWITCH_STM=0, POLICY='-', CMAX='-', CI=0, CM='SUICIDE', POLKA=0, SHRINK=0, ATS=0,
             DESIGN='WBETL', LAT=lat, TS=ts, SWDBG=swdbg, TP=0, MP=mp)
    parts = label.split('_')
    if parts[0] == 'switch':
        d.update(SWITCH_STM=1, POLICY=POLICY[parts[1]] if policy is None else policy, CMAX=cmax,
                 CI=1 if 'CI' in parts[2:] else 0)
    elif label == 'polka':
        d.update(CM='MODULAR', POLKA=1)
    elif label == 'shrink':
        d['SHRINK'] = 1
    elif label == 'ats':
        d['ATS'] = 1
    return 'CONFIG: ' + ' '.join(f'{k}={v}' for k, v in d.items())


# ---- records ------------------------------------------------------------------------------

def ts_block(samples, cpu_us=900, extra=None):
    """samples: [(t_us, commits, aborts)], extra: [(max_admitted, cycles)] for MCATS."""
    out = ['TS_BEGIN interval_us=10000']
    for i, (t, c, a) in enumerate(samples):
        e = f' {extra[i][0]} {extra[i][1]}' if extra else ''
        out.append(f'TS {t} {c} {a}{e}')
    out += ['TS_END', f'TS_CPU_US={cpu_us}']
    return out


def ramp_series(commits, aborts, n=40, idle=2, tail=3):
    """idle samples, a linear ramp of the rate over the first quarter, flat rate, idle tail.
    Ends exactly at (commits, aborts)."""
    active = n - idle - tail
    ramp = active // 4
    w = [(i + 1) / ramp if i < ramp else 1.0 for i in range(active)]
    tot = sum(w)
    out, c, acc = [], 0, 0.0
    for k in range(idle):
        out.append((40 + 10000 * k, 0, 0))
    for i, wi in enumerate(w):
        acc += wi
        c = round(commits * acc / tot)
        out.append((40 + 10000 * (idle + i), c, round(aborts * acc / tot)))
    for k in range(tail):
        out.append((40 + 10000 * (idle + active + k), commits, aborts))
    return out


def mcats_extra(n):
    """max_admitted 8, 9, 10, 11, then 12/11 alternating; one tuning cycle per sample."""
    vals = [8, 9, 10, 11] + [12 if i % 2 == 0 else 11 for i in range(n - 4)]
    return [(vals[i], i) for i in range(n)]


def bucket_upper(idx):
    if idx < 32:
        return idx
    major = (idx - 32) // 32 + 5
    sub = (idx - 32) % 32
    return ((32 + sub) << (major - 5)) + (1 << (major - 5)) - 1


def lat_records(n, hists):
    """LAT_SUMMARY + LAT_HIST lines for L, A, W, S. hists: metric -> {idx: count} (counts sum
    to n); mean from bucket upper bounds, percentiles as lat_hist_quantile."""
    out = []
    for metric in ('L', 'A', 'W', 'S'):
        h = hists[metric]
        assert sum(h.values()) == n, (metric, sum(h.values()), n)
        vmax = bucket_upper(max(i for i in h if h[i]))
        mean = sum(bucket_upper(i) * c for i, c in h.items()) / n

        def q(p):
            rank, cum = max(1, -(-int(p * 1000) * n // 1000)), 0
            for i in sorted(h):
                cum += h[i]
                if cum >= rank:
                    return min(bucket_upper(i), vmax)
        out.append(f'LAT_SUMMARY metric={metric} n={n} mean={mean:.4f} p50={q(0.5)} p90={q(0.9)} '
                   f'p99={q(0.99)} p999={q(0.999)} max={vmax}')
        out.append(f'LAT_HIST metric={metric} ' + ','.join(f'{i}:{c}' for i, c in sorted(h.items()) if c))
    return out


def pscr_lines(sc, cas, other_ms=11667):
    return ['DEBUG: PSCR Summary called', '-----------<< PROFILE >>-----------',
            'Total Commit Time: 0 ms', 'Total Abort Time:  0 ms', 'Total Wait Time:   0 ms',
            'Total Switch Time: 0 ms', f'Total Other Time:  {other_ms} ms',
            f'Total Switch Count: {sc}', f'Total Commit After Switch: {cas}',
            f'PSCR: {cas / sc if sc else 0.0:f}']


# ---- app outputs --------------------------------------------------------------------------

def committed(c, a):
    return f'committed:{c}, aborted:{a} '


def intruder(cfg, t, c, a, ts=None, after=()):
    return [cfg, 'Percent attack  = 10', 'Max data length = 128', 'Num flow        = 262144',
            'Random seed     = 1', 'Num attack      = 29395', f'Elapsed time    = {t:.6f} seconds',
            'Num found       = 29395'] + (ts or []) + [committed(c, a)] + list(after)


def genome(cfg, t, c, a, match='yes', ts=None, after=()):
    return [f'Creating gene and segments... {cfg}', 'done.', 'Gene length     = 16384',
            'Segment length  = 64', 'Number segments = 16777216', 'Sequencing gene... done.',
            f'Time = {t:.6f}', f'Sequence matches gene: {match}', 'Deallocating memory... done.'] + \
        (ts or []) + [committed(c, a)] + list(after)


def yada(cfg, t, c, a, ts=None, after=()):
    return [cfg, 'Angle constraint = 15.000000', 'Reading input... done.',
            'Initial number of mesh elements = 1999998', 'Initial number of bad elements  = 267838',
            'Starting triangulation... done.', f'Elapsed time                    = {t:.3f}',
            'Final mesh size                 = 2839672', 'Number of elements processed    = 493713',
            'Final mesh is valid.'] + (ts or []) + [committed(c, a)] + list(after)


def kmeans(cfg, t, c, a, after=()):
    return [cfg, 'Reading input... done.', 'Number of clusters = 15', f'Time: {t:.6f}',
            committed(c, a)] + list(after)


def txbench(cfg, r, w, s, z, tasks, fails, t, c, a, hash_='0x9474d2de42b917c6', verify='PASS'):
    return [cfg, f'txbench: r={r} w={w} S=2^{s} theta={z / 100:.2f} tasks={tasks} fails={fails} '
                 f'chain=1 work_ns=0 exp=0 threads=1', f'Time = {t:.6f}', f'txbench verify: {verify}',
            f'access_hash={hash_}', committed(c, a)]


def mcats(threads, t, c, a, ts=None, yada_fmt=False, ts_on=0):
    tstr = f'{t:.3f}' if yada_fmt else f'{t:.6f}'
    head = [f'CONFIG: MCATS=1 TS={ts_on} TX_PER_CYCLE=1000 INIT_ADMITTED=8']
    line = f'Threads: {threads}\tElapsed time: {tstr}\\tCommits: {c}\\tAborts: {a}\\n'
    if ts:
        return head + [line + ts[0]] + ts[1:] + [f'\tThroughput: {c / t:.6f}']
    return head + [line + f'\tThroughput: {c / t:.6f}']


# ---- tree ---------------------------------------------------------------------------------

class Tree:
    def __init__(self, root):
        self.root = root
        self.t = 1796030000.0
        self.required = {}
        self.planned = {}       # exp -> {(tag, cmd): summary.json entry}, as rev_run.write_summary

    def dir(self, exp):
        d = os.path.join(self.root, exp, HOST)
        os.makedirs(d, exist_ok=True)
        return d

    def meta(self, exp, runs_required, **extra):
        meta = {'hostname': HOST, 'kernel': '6.8.0-fixture', 'switchstm': {'hash': GIT, 'dirty': False},
                'stmMCATS': {'hash': None, 'dirty': None}, 'date': '2026-11-30T12:00:00+08:00',
                'argv': ['scripts/revision/rev_run.py', exp, '--profile', 'local'], 'experiment': exp,
                'profile': 'local', 'runs_required': runs_required, 'yada_fix': 'on', 'timeout_s': 600,
                'env_CC': None, 'runner': 'scripts/revision/rev_run.py'}
        meta.update(extra)
        self.required[exp] = runs_required
        with open(os.path.join(self.dir(exp), 'meta.json'), 'w') as f:
            json.dump(meta, f, indent=2)
            f.write('\n')

    def plan(self, exp, label, bench, threads, cmd, cmax=5, extra=()):
        policy = label.split('_')[1] if label.startswith('switch_') else None
        tag = f'{label}_cmax{cmax}' if policy and cmax != 5 else label
        return self.planned.setdefault(exp, {}).setdefault((tag, cmd), {
            'label': label, 'tag': tag, 'bench': bench, 'threads': threads, 'cmax': cmax,
            'extra': list(extra), 'cmd': cmd, 'log': f'{tag}_{threads}.stm',
            'required': self.required[exp], 'complete': 0, 'failed': 0, 'failures': {},
            'rejected_config_mismatch': 0, 'skipped_after_timeouts': False})

    def summaries(self):
        for exp, entries in self.planned.items():
            rows = list(entries.values())
            req = self.required[exp]
            summary = {'experiment': exp, 'host': HOST, 'updated': '2026-11-30T12:00:00+0800',
                       'required': req, 'runs': rows,
                       'totals': {'runs': len(rows), 'complete': sum(r['complete'] for r in rows),
                                  'failed': sum(r['failed'] for r in rows),
                                  'shortfall': sum(max(0, req - r['complete']) for r in rows)}}
            with open(os.path.join(self.dir(exp), 'summary.json'), 'w') as f:
                json.dump(summary, f, indent=1)
                f.write('\n')

    def run(self, exp, label, bench, threads, lines, status='ok', cmax=5, extra=(), mcats_cmd=False,
            cmd=None, rejected=False, complete=True):
        policy = label.split('_')[1] if label.startswith('switch_') else None
        tag = f'{label}_cmax{cmax}' if policy and cmax != 5 else label
        if cmd is None:
            cmd = f'{MCATS_CMD[bench]}{threads}' if mcats_cmd else f'{CMD[bench]} {threads}'
        entry = self.plan(exp, label, bench, threads, cmd, cmax, extra)
        if rejected:
            entry['rejected_config_mismatch'] += 1
        elif status == 'ok' and complete:
            entry['complete'] += 1
        else:
            entry['failed'] += 1
            why = status if status != 'ok' else 'genome_mismatch'
            entry['failures'][why] = entry['failures'].get(why, 0) + 1
        text = f'Executing: {cmd}\n' + ''.join(l + '\n' for l in lines)
        if status != 'ok':
            text += f'RUN_FAILED: {status} cmd={cmd}\n'
        d = self.dir(exp)
        log = os.path.join(d, 'rejected' if rejected else '', f'{tag}_{threads}.stm')
        os.makedirs(os.path.dirname(log), exist_ok=True)
        with open(log, 'a') as f:
            f.write(text)
        self.t += 7.0
        rec = {'t_start': round(self.t, 3), 'profile': 'local', 'label': label, 'tag': tag, 'cmax': cmax,
               'extra': list(extra), 'bench': bench, 'threads': threads, 'cmd': cmd,
               'status': 'config_mismatch' if rejected else status, 'wall_s': 1.5, 'git_hash': GIT}
        with open(os.path.join(d, 'runs.jsonl'), 'a') as f:
            f.write(json.dumps(rec) + '\n')


MP, LAT, TS, SWDBG = ('SWITCH_STM_METRIC_PROFILE', 'STM_LATENCY_PROFILE', 'STM_THROUGHPUT_SAMPLE',
                      'SWITCH_STM_DEBUG_STATS')

# Δ_pred of ruling R18 on fixtures' E5 mb.csv (policy 2 / 5, cmax 5, txbench -s14 -z0 -F3:
# n_r, n_w = 4, 3 at R+W=2 and 12.996, 9 at R+W=8), worked out by hand from the formula.
M4_PRED_NS = {(2, 'switch_laf_CI'): 31.7777, (2, 'switch_lafpc_CI'): 39.2577,
              (8, 'switch_laf_CI'): 40.9901, (8, 'switch_lafpc_CI'): 48.4701}
M4_FACTOR = {(2, 'switch_laf_CI'): 1.10, (2, 'switch_lafpc_CI'): 0.95,
             (8, 'switch_laf_CI'): 1.10, (8, 'switch_lafpc_CI'): 1.40}


def build(root):
    T = Tree(root)

    # E1: PSCR (MP), genome + intruder, 2 runs, three policies
    T.meta('E1', 2)
    times = {'switch_rnd': (0.81, 4.20), 'switch_laf_CI': (0.80, 4.05), 'switch_lafpc_CI': (0.78, 3.95)}
    for label, (tg, ti) in times.items():
        for k in range(2):
            cfg = config(label, mp=1)
            T.run('E1', label, 'genome', 32, genome(cfg, tg + 0.01 * k, 2500228, 275699 + k,
                                                    after=pscr_lines(330 + k, 152)), extra=[MP])
            if label == 'switch_lafpc_CI' and k == 1:
                T.run('E1', label, 'intruder', 32, [cfg, 'Percent attack  = 10', 'Segmentation fault'],
                      status='exit=-11', extra=[MP])
            else:
                T.run('E1', label, 'intruder', 32, intruder(cfg, ti + 0.02 * k, 23428285, 9000000 + k,
                                                            after=pscr_lines(9000 + k, 5000)), extra=[MP])

    # E2: SWDBG
    T.meta('E2', 1)
    T.run('E2', 'switch_lafb', 'intruder', 32, intruder(config('switch_lafb', swdbg=1), 4.1, 23428285, 8990353,
          after=['SWDBG resumes=2000000,1900000,1800000,1700000,1600000 unswitchable_excl=0 max_bypass=12 '
                 'destroyed_unfinished=0 prechecks=900000 precheck_hits=1200 fallbacks=30']), extra=[SWDBG])
    T.run('E2', 'switch_laf', 'intruder', 32, intruder(config('switch_laf', swdbg=1), 4.0, 23428285, 8990353,
          after=['SWDBG resumes=10556597,63,63,64,63 unswitchable_excl=5271623 max_bypass=332538 '
                 'destroyed_unfinished=0 prechecks=0 precheck_hits=0 fallbacks=0']), extra=[SWDBG])

    # E3: LAT, intruder + yada, suicide (W = S = 0) and lafpc_CI
    T.meta('E3', 1)
    n = 1000
    for label in ('suicide', 'switch_lafpc_CI'):
        sw = label != 'suicide'
        hists = {'L': {300: 500, 330: 300, 400: 150, 480: 50} if sw else {290: 600, 320: 300, 380: 100},
                 'A': {0: 700, 1: 250, 3: 50} if sw else {0: 600, 2: 300, 9: 100},
                 'W': {0: 700, 300: 200, 380: 100} if sw else {0: n},
                 'S': {0: 700, 1: 250, 3: 50} if sw else {0: n}}
        for bench, fn, t in (('intruder', intruder, 4.0 if sw else 7.8), ('yada', yada, 1.1 if sw else 1.6)):
            T.run('E3', label, bench, 32, fn(config(label, lat=1), t, n, 455, after=lat_records(n, hists)),
                  extra=[LAT])

    # E4: TS, intruder, suicide / lafpc_CI / mcats
    T.meta('E4', 1)
    for label, t, c, a, n in (('suicide', 0.78, 23428157, 985267210, 80),
                              ('switch_lafpc_CI', 0.34, 23428285, 9067750, 40)):
        T.run('E4', label, 'intruder', 32, intruder(config(label, ts=1), t, c, a, ts=ts_block(ramp_series(c, a, n=n))),
              extra=[TS])
    s = ramp_series(23428157, 118356767, n=60)
    T.run('E4', 'mcats', 'intruder', 32, mcats(32, 0.57, 23428157, 118356767, ts_on=1,
                                               ts=ts_block(s, cpu_us=1500, extra=mcats_extra(len(s)))),
          mcats_cmd=True, extra=[TS])

    # E5: microbenchmarks (rows copied from a real run_all.sh mb.csv)
    d = T.dir('E5')
    shutil.copyfile(os.path.join(HERE, 'mb_fixture.csv'), os.path.join(d, 'mb.csv'))
    with open(os.path.join(d, 'meta.json'), 'w') as f:
        json.dump({'hostname': HOST, 'switchstm': {'hash': GIT, 'dirty': False}, 'experiment': 'E5-microbench',
                   'cpu': 8, 'cpu2': 10, 'tsc_mhz': 1996.739, 'runner': 'scripts/revision/rev_run.py'}, f, indent=2)
        f.write('\n')

    # E6m4: txbench -F3, 1 thread, R+W in {2, 8}, 2 runs each
    T.meta('E6m4', 2, pin_cpu=8)
    for rw, (r, w, tasks, t_su) in ((2, (1, 1, 8388608, 2.0)), (8, (4, 4, 2097152, 1.0))):
        aborts = 3 * tasks
        cmd = f'./txbench/txbench -r{r} -w{w} -s14 -z0 -F3 -T{tasks} -t 1'
        for label in ('suicide', 'switch_laf_CI', 'switch_lafpc_CI'):
            t = t_su if label == 'suicide' else \
                t_su + M4_PRED_NS[(rw, label)] * M4_FACTOR[(rw, label)] * 1e-9 * aborts
            for k in range(2):
                T.run('E6m4', label, f'txbench_rw{rw}_F3', 1,
                      txbench(config(label), r, w, 14, 0, tasks, 3, t + (0.001 if k else -0.001),
                              2 * tasks + (5 if label == 'suicide' else 1), aborts), cmd=cmd)

    # E6abl: suicide -> cmax=1 -> laf_CI -> lafpc_CI, intruder + genome, 2 runs
    T.meta('E6abl', 2)
    abl = [('suicide', 5, 8.0, 0.60), ('switch_laf_CI', 1, 6.5, 0.58), ('switch_laf_CI', 5, 4.1, 0.57),
           ('switch_lafpc_CI', 5, 3.9, 0.55)]
    for label, cmax, ti, tg in abl:
        for k in range(2):
            cfg = config(label, cmax=cmax)
            T.run('E6abl', label, 'intruder', 32, intruder(cfg, ti + 0.05 * k, 23428285, 9067750), cmax=cmax)
            T.run('E6abl', label, 'genome', 32, genome(cfg, tg + 0.01 * k, 2500228, 255586), cmax=cmax)

    # E6m6: txbench sweep, R+W in {2, 32}, (S, theta) in {(10, 0), (20, 120)}, 1 run
    T.meta('E6m6', 1)
    m6 = [('suicide', 5, 1.00), ('switch_laf_CI', 1, 0.98), ('switch_laf_CI', 5, 0.90),
          ('switch_lafpc_CI', 5, 0.85), ('switch_rnd_CI', 5, 0.95)]
    for label, cmax, f in m6:
        for rw in (2, 32):
            for s, z in ((10, 0), (20, 120)):
                r, w = rw // 2, rw - rw // 2
                tasks = (1 << 24) // rw
                base = {(2, 10): 3.0, (2, 20): 2.0, (32, 10): 1.5, (32, 20): 1.2}[(rw, s)]
                t = base * (f if (s, z) == (10, 0) else 1.0 + (1.0 - f) / 2)
                cmd = f'./txbench/txbench -r{r} -w{w} -s{s} -z{z} -T{tasks} -t 32'
                T.run('E6m6', label, f'txbench_rw{rw}_s{s}_z{z}', 32,
                      txbench(config(label, cmax=cmax), r, w, s, z, tasks, 0, t, 2 * tasks + 32, 1000 * rw,
                              hash_=f'0x{rw:04x}{s:02x}{z:03x}00000000'), cmax=cmax, cmd=cmd)

    # E7: MCATS sweep (1, 2, 32 threads; yada crashes at 32) and long inputs at 32 threads
    T.meta('E7', 1)
    for thr, ti, ty in ((1, 9.5, 2.9), (2, 8.9, 2.4), (32, 7.6, 2.0)):
        s = ramp_series(23428157, 1000 * thr)
        T.run('E7', 'mcats', 'intruder', thr, mcats(thr, ti, 23428157, 1000 * thr, ts_on=1,
                                                    ts=ts_block(s, extra=mcats_extra(len(s)))),
              mcats_cmd=True, extra=[TS])
        if thr == 32:
            T.run('E7', 'mcats', 'yada', thr, ['CONFIG: MCATS=1 TS=1 TX_PER_CYCLE=1000 INIT_ADMITTED=8',
                                               'Segmentation fault (core dumped)'],
                  status='exit=-11', mcats_cmd=True, extra=[TS])
        else:
            s = ramp_series(2588410, 3795647)
            T.run('E7', 'mcats', 'yada', thr, mcats(thr, ty, 2588410, 3795647, yada_fmt=True, ts_on=1,
                                                    ts=ts_block(s, extra=mcats_extra(len(s)))),
                  mcats_cmd=True, extra=[TS])
    s = ramp_series(187099835, 1263218667, n=60)
    T.run('E7', 'mcats', 'intruder_long', 32, mcats(32, 68.4, 187099835, 1263218667, ts_on=1,
                                                    ts=ts_block(s, extra=mcats_extra(len(s)))),
          mcats_cmd=True, extra=[TS])
    for label, t in (('suicide', 64.0), ('switch_laf_CI', 30.5)):
        T.run('E7', label, 'intruder_long', 32,
              intruder(config(label, ts=1), t, 187099900, 900000000,
                       ts=ts_block(ramp_series(187099900, 900000000, n=60))), extra=[TS])

    # E8: main table, new_default from meta.json (not experiments.NEW_DEFAULT)
    T.meta('E8', 2, new_default='switch_lafb_CI')
    e8 = {'suicide': (0.93, 27.0, 6.5), 'polka': (0.52, 29.4, 7.6), 'shrink': (1.07, 13.1, 3.9),
          'ats': (1.17, 12.4, 3.6), 'switch_lafb_CI': (1.02, 12.0, 2.3)}
    for label, (tg, ti, ty) in e8.items():
        cfg = config(label)
        for k in range(2):
            T.run('E8', label, 'genome', 32,
                  genome(cfg, tg + 0.02 * k, 2500228, 255586,
                         match='no' if (label == 'shrink' and k == 1) else 'yes'),
                  complete=not (label == 'shrink' and k == 1))
            T.run('E8', label, 'intruder', 32, intruder(cfg, ti + 0.1 * k, 23428285, 9067750))
            if label == 'polka' and k == 1:
                T.run('E8', label, 'yada', 32, [cfg, 'Angle constraint = 15.000000'], status='timeout')
            else:
                T.run('E8', label, 'yada', 32, yada(cfg, ty + 0.05 * k, 2635989, 1321861))
    T.run('E8', 'switch_lafb_CI', 'intruder', 32,
          intruder(config('switch_lafb_CI', policy=2), 12.5, 23428285, 9067750), rejected=True)

    # E2's phase stopped before switch_rndpc: planned in summary.json, no block in the logs
    T.plan('E2', 'switch_rndpc', 'intruder', 32, f"{CMD['intruder']} 32", extra=[SWDBG])
    # E9cmax: the precheck policies with one coroutine and with two, 16 and 32 threads, intruder +
    # genome, 3 runs with a skewed spread (median != mean); no suicide (the figure divides by
    # cmax 1 or by legacy suicide logs). Last, so that the timestamps of the experiments above
    # stay as they were.
    T.meta('E9cmax', 3)
    e9 = {16: [('switch_lafpc_CI', 1, 7.0, 0.60), ('switch_lafpc_CI', 2, 5.0, 0.59),
               ('switch_rndpc_CI', 2, 5.5, 0.61)],
          32: [('switch_lafpc_CI', 1, 8.2, 0.57), ('switch_lafpc_CI', 2, 4.4, 0.56),
               ('switch_rndpc_CI', 2, 4.8, 0.58)]}
    for threads, rows in e9.items():
        for label, cmax, ti, tg in rows:
            for d in (0.0, 0.05, 0.40):
                cfg = config(label, cmax=cmax)
                T.run('E9cmax', label, 'intruder', threads, intruder(cfg, ti + d, 23428285, 9067750),
                      cmax=cmax)
                T.run('E9cmax', label, 'genome', threads, genome(cfg, tg + d / 5, 2500228, 255586),
                      cmax=cmax)

    T.summaries()


def main(argv):
    root = argv[1] if len(argv) > 1 else os.path.join(HERE, 'tree')
    if os.path.exists(root):
        shutil.rmtree(root)
    build(root)
    print(f'wrote {root}')


if __name__ == '__main__':
    main(sys.argv)
