#!/usr/bin/env python3
"""Sanity assertions over a microbenchmark CSV (brief for Task 8, spec 6 E5).

usage: check.py mb.csv
CSV rows: MB,<bench>,<variant>,<param>,<median_ns>,<iqr_ns>,<median_cycles>
"""
import re
import sys


CMAXES = [1, 2, 5, 9, 16]           # spec §6 E5, M2 and M5
M5_THREADS = [1, 32, 128]           # spec §6 E5, M5
M5_VARIANTS = ['vsz_kb', 'rss_kb', 'sstack_rss_kb', 'cor_heap_kb', 'sstack_vsz_kb', 'savestack_kb',
               'coroutine_t_kb', 'tx_heap_kb', 'tx_rss_kb', 'tx_calc_kb']


def load(path):
    rows = {}
    with open(path) as f:
        for ln, line in enumerate(f, 1):
            line = line.rstrip('\n')
            if not line.startswith('MB,'):
                continue
            p = line.split(',')
            if len(p) != 7 or p[1] not in ('m1', 'm2', 'm3', 'm5'):
                raise SystemExit('FAIL: malformed row %d: %r' % (ln, line))
            try:
                rows[(p[1], p[2], int(p[3]))] = float(p[4])
                float(p[5]), float(p[6])
            except ValueError:
                raise SystemExit('FAIL: non-numeric field in row %d: %r' % (ln, line))
    return rows


def main():
    rows = load(sys.argv[1])
    errs = []

    def get(b, v, p):
        if (b, v, p) not in rows:
            errs.append('missing row %s,%s,%d' % (b, v, p))
            return None
        return rows[(b, v, p)]

    def lt(name, a, b):
        if a is None or b is None:
            return
        ok = a < b
        print('%s %s: %.2f < %.2f' % ('ok  ' if ok else 'FAIL', name, a, b))
        if not ok:
            errs.append(name)

    def rng(name, x, lo, hi):
        if x is None:
            return
        ok = lo <= x <= hi
        print('%s %s: %.2f in [%g, %g]' % ('ok  ' if ok else 'FAIL', name, x, lo, hi))
        if not ok:
            errs.append(name)

    call, cas = get('m1', 'call', 0), get('m1', 'cas', 0)
    p1, cv = get('m1', 'aco_private_stack', 1), get('m1', 'condvar_pingpong', 0)
    sig = get('m1', 'signal_self', 0)
    lt('call < cas', call, cas)
    lt('cas < aco_private_stack(1)', cas, p1)
    lt('aco_private_stack(1) < condvar_pingpong', p1, cv)
    for c in (1, 2, 5, 9, 16):
        lt('aco_private_stack(%d) < signal_self' % c, get('m1', 'aco_private_stack', c), sig)
    for c in (1, 2):    # one full save and one full restore more per round trip (full_ctx.S)
        lt('aco_private_stack(%d) < aco_private_stack_fc(%d)' % (c, c),
           get('m1', 'aco_private_stack', c), get('m1', 'aco_private_stack_fc', c))
    # PRESTO's own _set_jmp/_long_jmp, there only when its jmp.S could be downloaded (Makefile).
    # One round trip is two PreSTM switches; ours adds one save and one restore to a round trip.
    presto, fc1 = rows.get(('m1', 'presto_ctx_switch', 0)), rows.get(('m1', 'aco_private_stack_fc', 1))
    if presto is None:
        print('skip presto reference: no presto_ctx_switch row')
    elif fc1 is not None and p1 is not None:
        rng('fc extra / one PreSTM switch', (fc1 - p1) / (presto / 2), 0.5, 2.0)
    for v in ('sched_yield', 'rand_call'):
        get('m1', v, 0)
    d = {}
    for kind in ('private', 'shared'):
        for dep in (0, 4096, 65536):
            d[kind, dep] = get('m1', 'aco_%s_stack_depth' % kind, dep)
    if d['private', 65536] and d['private', 0]:
        rng('private depth 65536/0', d['private', 65536] / d['private', 0], 0, 1.5)
    if d['shared', 65536] and d['shared', 0]:
        r = d['shared', 65536] / d['shared', 0]
        ok = r > 2
        print('%s shared depth 65536/0: %.2f > 2' % ('ok  ' if ok else 'FAIL', r))
        if not ok:
            errs.append('shared depth ratio')
    h64, h4096 = get('m3', 'check_hot', 64), get('m3', 'check_hot', 4096)
    if h64 and h4096:
        rng('m3 check_hot 4096/64', h4096 / h64, 20, 200)
    for v in ('check_hot', 'check_cold', 'copy_hot', 'copy_cold'):
        for n in (1, 4, 16, 64, 256, 1024, 4096):      # spec §6 E5
            get('m3', v, n)
    lt('m3 check_hot 1 < 64', get('m3', 'check_hot', 1), h64)
    lt('m3 copy_hot 1 < 64', get('m3', 'copy_hot', 1), get('m3', 'copy_hot', 64))
    # R6 variants of m2, for every cmax of spec §6 E5 (cmax = 1 included, final review I4)
    m2c = sorted({k[2] for k in rows if k[0] == 'm2'})
    if m2c != CMAXES:
        errs.append('m2: cmax values %s, expected %s' % (m2c, CMAXES))
    for c in m2c or [5]:
        for n in range(4):
            get('m2', 'policy%d' % n, c)
        for n in (4, 5, 6):
            for h in (0, 50, 100):
                get('m2', 'policy%d_hit%d' % (n, h), c)
    # m5: threads {1, 32, 128} x cmax {1, 2, 5, 9, 16}, every part of the breakdown (I4)
    cm = sorted({k[2] for k in rows if k[0] == 'm5'})
    ths = sorted({int(m.group(1)) for k in rows if k[0] == 'm5'
                  for m in [re.match(r'vsz_kb_threads(\d+)$', k[1])] if m})
    if cm != CMAXES or ths != M5_THREADS:
        errs.append('m5: cmax %s threads %s, expected %s x %s' % (cm, ths, CMAXES, M5_THREADS))
    for t in ths:
        for c in cm:
            for v in M5_VARIANTS:
                get('m5', '%s_threads%d' % (v, t), c)
            # the allocation measured (malloc's count) is the computed size plus malloc overhead
            h, calc = rows.get(('m5', 'tx_heap_kb_threads%d' % t, c)), rows.get(('m5', 'tx_calc_kb_threads%d' % t, c))
            if h is not None and calc:
                rng('m5 threads%d cmax %d tx heap measured/computed' % (t, c), h / calc, 1.0, 1.05)
            sv = rows.get(('m5', 'sstack_vsz_kb_threads%d' % t, c))
            if sv is not None:
                rng('m5 threads%d cmax %d share stack reserved per coroutine (KB)' % (t, c),
                    sv / (t * c), 2048, 2060)
    for t in ths:
        for a, b in zip(cm, cm[1:]):
            va, vb = get('m5', 'vsz_kb_threads%d' % t, a), get('m5', 'vsz_kb_threads%d' % t, b)
            if va is None or vb is None:
                continue
            g = (vb - va) / ((b - a) * t)
            ok = g >= 2048
            print('%s m5 threads%d cmax %d->%d: %.0f KB per extra coroutine per thread (>= 2048)'
                  % ('ok  ' if ok else 'FAIL', t, a, b, g))
            if not ok:
                errs.append('m5 vsz growth')
    if errs:
        print('CHECK FAILED: ' + '; '.join(errs))
        sys.exit(1)
    print('CHECK PASS')


if __name__ == '__main__':
    main()
