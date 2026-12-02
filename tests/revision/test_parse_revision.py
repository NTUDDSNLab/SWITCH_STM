"""Tests for the revision log parser, the spec §8 checks and the plots (Task 10)."""
import contextlib
import csv
import filecmp
import importlib.util
import io
import math
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
sys.dont_write_bytecode = True

FIX = os.path.join(ROOT, 'tests', 'revision', 'fixtures')
RESULTS = os.path.join(FIX, 'tree')
PARSER = os.path.join(ROOT, 'tables', 'parse_revision.py')
PLOTTER = os.path.join(ROOT, 'plot', 'plot_revision.py')


def load(path, name):
    """By path: a 'tables' or 'plot' package elsewhere on sys.path must not shadow them."""
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


pr = load(PARSER, 'parse_revision')

CFG = {
    'suicide': 'CONFIG: SWITCH_STM=0 POLICY=- CMAX=- CI=0 CM=SUICIDE POLKA=0 SHRINK=0 ATS=0 '
               'DESIGN=WBETL LAT=0 TS=0 SWDBG=0 TP=0 MP=0',
    'lafpc_CI': 'CONFIG: SWITCH_STM=1 POLICY=5 CMAX=5 CI=1 CM=SUICIDE POLKA=0 SHRINK=0 ATS=0 '
                'DESIGN=WBETL LAT=0 TS=0 SWDBG=0 TP=0 MP=0',
}
INTRUDER = './intruder/intruder -a10 -l128 -n262144 -s1 -t 32'
GENOME = './genome/genome -g16384 -s64 -n16777216 -t 32'


def block(cmd, *lines):
    return 'Executing: ' + cmd + '\n' + ''.join(l + '\n' for l in lines)


def read_csv(path):
    with open(path, newline='') as f:
        return list(csv.DictReader(f))


class TmpResults:
    """A results/<exp>/fixhost tree in a temp dir, with logs given as text. Its summary.json
    plans what the logs hold, plus `plan` entries (label, bench, threads); summary=False
    writes none."""

    def __init__(self, exp, logs, meta=None, rejected=None, plan=(), summary=True):
        self.root = tempfile.mkdtemp(prefix='t10_')
        self.dir = os.path.join(self.root, exp, 'fixhost')
        os.makedirs(self.dir)
        for name, text in logs.items():
            with open(os.path.join(self.dir, name), 'w') as f:
                f.write(text)
        for name, text in (rejected or {}).items():
            os.makedirs(os.path.join(self.dir, 'rejected'), exist_ok=True)
            with open(os.path.join(self.dir, 'rejected', name), 'w') as f:
                f.write(text)
        import json
        with open(os.path.join(self.dir, 'meta.json'), 'w') as f:
            json.dump(meta or {'runner': 'scripts/revision/rev_run.py', 'runs_required': 1}, f)
        if summary:
            from scripts.revision import rev_run
            runs = []
            for name, text in logs.items():
                parsed = pr.parse_log_name(name)
                if parsed is None:
                    continue
                label, cmax, threads = parsed
                for cmd, _ in rev_run.iter_blocks(text):
                    runs.append((label, pr.identify_bench(cmd, threads), threads, cmax))
            runs += [(l, b, t, None) for l, b, t in plan]
            rows = [{'label': l, 'tag': l if c is None else f'{l}_cmax{c}', 'bench': b, 'threads': t,
                     'cmax': c or 5, 'required': 1} for l, b, t, c in dict.fromkeys(runs)]
            with open(os.path.join(self.dir, 'summary.json'), 'w') as f:
                json.dump({'experiment': exp, 'required': 1, 'runs': rows}, f)
        self.exp = exp

    def parse(self, **kw):
        return pr.parse(self.root, [self.exp], **kw)

    def cleanup(self):
        shutil.rmtree(self.root)


def checks_of(P, name):
    return [c for c in P.checks.rows() if c['check'] == name]


class FailedRunTest(unittest.TestCase):
    def run_one(self, text, log='suicide_32.stm'):
        t = TmpResults('E6abl', {log: text})
        try:
            P = t.parse()
        finally:
            t.cleanup()
        self.assertEqual(len(P.runs), 1)
        return P.runs[0], P

    def test_failed_run_detected(self):
        r, _ = self.run_one(block(INTRUDER, CFG['suicide'], 'Percent attack  = 10',
                                  'committed:1, aborted:0 '))
        self.assertFalse(r['ok'])
        self.assertEqual(r['fail_reason'], 'no_time')
        r, _ = self.run_one(block(INTRUDER, CFG['suicide'], 'Percent attack  = 10',
                                  'RUN_FAILED: timeout cmd=' + INTRUDER))
        self.assertEqual((r['ok'], r['fail_reason']), (False, 'timeout'))
        r, _ = self.run_one(block(INTRUDER, CFG['suicide'], 'Timeout occurred after 600 seconds.'))
        self.assertEqual(r['fail_reason'], 'timeout')

    def test_crash_and_exit_codes(self):
        for status, reason in (('exit=-11', 'crash'), ('exit=139', 'crash'), ('exit=1', 'run_failed'),
                               ('exec_failed', 'run_failed')):
            r, _ = self.run_one(block(INTRUDER, CFG['suicide'], f'RUN_FAILED: {status} cmd=x'))
            self.assertEqual((r['ok'], r['fail_reason']), (False, reason), status)
        r, _ = self.run_one(block(INTRUDER, CFG['suicide'], 'RUN_FAILED: exit=-11 cmd=x'))
        self.assertIn('SIGSEGV', r['detail'])

    def test_ok_run(self):
        r, P = self.run_one(block(INTRUDER, CFG['suicide'], 'Elapsed time    = 7.808839 seconds',
                                  'committed:23428157, aborted:985267210 '))
        self.assertTrue(r['ok'])
        self.assertEqual((r['time_s'], r['committed'], r['aborted']), (7.808839, 23428157, 985267210))
        self.assertEqual((r['bench'], r['tag'], r['threads'], r['run_idx']), ('intruder', 'suicide', 32, 0))
        # the temp tree has no runs.jsonl (rev_run.py writes one); nothing else may FAIL
        self.assertEqual([c['check'] for c in P.checks.rows() if c['verdict'] == 'FAIL'], ['runs_jsonl'])

    def test_genome_mismatch(self):
        r, P = self.run_one(block(GENOME, CFG['suicide'], 'Time = 0.5', 'Sequence matches gene: no'))
        self.assertEqual((r['ok'], r['fail_reason']), (False, 'genome_mismatch'))
        self.assertEqual(checks_of(P, 'genome')[0]['verdict'], 'FAIL')
        r, _ = self.run_one(block(GENOME, CFG['suicide'], 'Time = 0.5'))      # no check line at all
        self.assertEqual((r['ok'], r['fail_reason']), (False, 'genome_mismatch'))
        r, P = self.run_one(block(GENOME, CFG['suicide'], 'Time = 0.5', 'Sequence matches gene: yes'))
        self.assertTrue(r['ok'])
        self.assertEqual(checks_of(P, 'genome')[0]['verdict'], 'PASS')

    def test_txbench_verify_fail(self):
        cmd = './txbench/txbench -r1 -w1 -s14 -z0 -F3 -T8 -t 1'
        r, P = self.run_one(block(cmd, CFG['suicide'], 'Time = 0.1', 'txbench verify: FAIL sum 1 != 2',
                                  'access_hash=0x1', 'committed:16, aborted:24 ',
                                  'RUN_FAILED: exit=1 cmd=' + cmd), log='suicide_1.stm')
        self.assertEqual((r['ok'], r['fail_reason'], r['bench']), (False, 'verify_fail', 'txbench_rw2_F3'))
        self.assertEqual(checks_of(P, 'txbench_verify')[0]['verdict'], 'FAIL')


class ConfigTest(unittest.TestCase):
    def test_config_mismatch_flagged(self):
        wrong = CFG['lafpc_CI'].replace('POLICY=5', 'POLICY=2')
        t = TmpResults('E8', {'switch_lafpc_CI_32.stm': block(INTRUDER, wrong, 'Elapsed time    = 4.0 seconds',
                                                              'committed:1, aborted:0 ')})
        try:
            P = t.parse()
            out = os.path.join(t.root, 'csv')
            pr.write_all(P, out)
            rows = read_csv(os.path.join(out, 'checks.csv'))
        finally:
            t.cleanup()
        self.assertEqual(P.runs[0]['fail_reason'], 'config_mismatch')
        self.assertIn('POLICY=2 (expected 5)', P.runs[0]['detail'])
        cfg = [r for r in rows if r['check'] == 'config']
        self.assertEqual([r['verdict'] for r in cfg], ['FAIL'])
        self.assertIn('POLICY=2 expected 5', cfg[0]['detail'])

    def test_rejected_block_is_a_failed_run(self):
        t = TmpResults('E8', {}, rejected={'switch_lafpc_CI_32.stm': block(
            INTRUDER, CFG['lafpc_CI'].replace('POLICY=5', 'POLICY=2'), 'Elapsed time    = 4.0 seconds')})
        try:
            P = t.parse()
        finally:
            t.cleanup()
        self.assertEqual([(r['source'], r['ok'], r['fail_reason']) for r in P.runs],
                         [('rejected', False, 'config_mismatch')])
        self.assertEqual(checks_of(P, 'config')[0]['verdict'], 'FAIL')

    def test_unparsable_log_name_still_listed(self):
        t = TmpResults('E8', {'oops.stm': block(INTRUDER, CFG['suicide'], 'Elapsed time    = 4.0 seconds')})
        try:
            P = t.parse()
        finally:
            t.cleanup()
        self.assertEqual([(r['ok'], r['fail_reason'], r['log']) for r in P.runs], [(False, 'unknown_label', 'oops.stm')])
        self.assertEqual(checks_of(P, 'label')[0]['verdict'], 'FAIL')

    def test_cmax_tag(self):
        cfg = CFG['lafpc_CI'].replace('POLICY=5', 'POLICY=2').replace('CMAX=5', 'CMAX=1')
        t = TmpResults('E6abl', {'switch_laf_CI_cmax1_32.stm': block(
            INTRUDER, cfg, 'Elapsed time    = 4.0 seconds', 'committed:1, aborted:0 ')})
        try:
            P = t.parse()
        finally:
            t.cleanup()
        r = P.runs[0]
        self.assertEqual((r['label'], r['tag'], r['cmax'], r['ok']), ('switch_laf_CI', 'switch_laf_CI_cmax1', 1, True))


LAT_OK = ['LAT_SUMMARY metric=L n=3 mean=10.0 p50=9 p90=12 p99=12 p999=12 max=12',
          'LAT_HIST metric=L 9:2,12:1',
          'LAT_SUMMARY metric=A n=3 mean=0.0 p50=0 p90=0 p99=0 p999=0 max=0', 'LAT_HIST metric=A 0:3',
          'LAT_SUMMARY metric=W n=3 mean=0.0 p50=0 p90=0 p99=0 p999=0 max=0', 'LAT_HIST metric=W 0:3',
          'LAT_SUMMARY metric=S n=3 mean=0.0 p50=0 p90=0 p99=0 p999=0 max=0', 'LAT_HIST metric=S 0:3']


class LatTest(unittest.TestCase):
    def parse(self, committed, lat, label='suicide'):
        cfg = CFG[label if label == 'suicide' else 'lafpc_CI'].replace('LAT=0', 'LAT=1')
        name = 'suicide_32.stm' if label == 'suicide' else 'switch_lafpc_CI_32.stm'
        t = TmpResults('E3', {name: block(INTRUDER, cfg, 'Elapsed time    = 4.0 seconds',
                                          f'committed:{committed}, aborted:0 ', *lat)})
        try:
            return t.parse()
        finally:
            t.cleanup()

    def test_lat_n_equals_committed(self):
        P = self.parse(3, LAT_OK)
        self.assertEqual(checks_of(P, 'lat_n_committed')[0]['verdict'], 'PASS')
        self.assertEqual(checks_of(P, 'lat_nonswitch_WS_zero')[0]['verdict'], 'PASS')
        self.assertEqual(checks_of(P, 'lat_L_ge_W')[0]['verdict'], 'PASS')
        self.assertEqual(len(P.lat), 4)
        self.assertEqual({(h['metric'], h['idx'], h['count']) for h in P.lath if h['metric'] == 'L'},
                         {('L', 9, 2), ('L', 12, 1)})
        P = self.parse(4, LAT_OK)                                    # off by one
        c = checks_of(P, 'lat_n_committed')[0]
        self.assertEqual(c['verdict'], 'FAIL')
        self.assertIn('n=3 != committed=4', c['detail'])

    def test_truncated_lat_hist_is_a_problem_not_a_crash(self):
        # final review m2: a process that dies while flushing can leave 'LAT_HIST metric=L 9:2,1'
        for bad in ('LAT_HIST metric=L 9:2,1', 'LAT_HIST metric=L 9:2,12::1', 'LAT_HIST metric=L 9:2,:'):
            lat = [bad if l.startswith('LAT_HIST metric=L') else l for l in LAT_OK]
            summ, hist, problems = pr.parse_lat('\n'.join(lat) + '\n')
            self.assertTrue(any('malformed LAT_HIST metric=L' in p for p in problems), (bad, problems))
            P = self.parse(3, lat)
            c = checks_of(P, 'lat_n_committed')[0]
            self.assertEqual(c['verdict'], 'FAIL', bad)
            self.assertIn('malformed LAT_HIST metric=L', c['detail'])

    def test_lat_missing_in_ok_run(self):
        P = self.parse(3, [])
        c = checks_of(P, 'records')[0]
        self.assertEqual(c['verdict'], 'FAIL')
        self.assertIn('missing LAT', c['detail'])

    def test_nonswitch_w_nonzero_fails(self):
        lat = [l.replace('metric=W n=3 mean=0.0 p50=0 p90=0 p99=0 p999=0 max=0',
                         'metric=W n=3 mean=1.0 p50=0 p90=3 p99=3 p999=3 max=3') for l in LAT_OK]
        P = self.parse(3, lat)
        self.assertEqual(checks_of(P, 'lat_nonswitch_WS_zero')[0]['verdict'], 'FAIL')

    def test_switch_w_greater_than_l_fails(self):
        lat = [l.replace('metric=W n=3 mean=0.0 p50=0 p90=0 p99=0 p999=0 max=0',
                         'metric=W n=3 mean=11.0 p50=9 p90=12 p99=12 p999=12 max=13') for l in LAT_OK]
        P = self.parse(3, lat, label='lafpc')
        self.assertEqual(checks_of(P, 'lat_L_ge_W')[0]['verdict'], 'FAIL')
        self.assertFalse(checks_of(P, 'lat_nonswitch_WS_zero'))

    def test_bucket_bounds(self):
        # tinySTM/src/lat_hist.c: exact below 32; then 32 sub-buckets per power of two
        self.assertEqual(pr.lat_bucket_bounds(31), (31, 31))
        self.assertEqual(pr.lat_bucket_bounds(32), (32, 32))
        self.assertEqual(pr.lat_bucket_bounds(63), (63, 63))
        self.assertEqual(pr.lat_bucket_bounds(64), (64, 65))
        self.assertEqual(pr.lat_bucket_bounds(96), (128, 131))
        self.assertEqual(pr.hist_quantile({9: 2, 12: 1}, 0.5, 12), 9)
        self.assertEqual(pr.hist_quantile({9: 2, 12: 1}, 0.9, 12), 12)
        self.assertEqual(pr.hist_quantile({100: 1}, 0.5, 70), 70)     # capped at max


def ts_lines(rows, cpu=100, extras=None):
    out = ['TS_BEGIN interval_us=10000']
    for i, (t, c, a) in enumerate(rows):
        out.append(f'TS {t} {c} {a}' + (f' {extras[i][0]} {extras[i][1]}' if extras else ''))
    return out + ['TS_END', f'TS_CPU_US={cpu}']


class TsTest(unittest.TestCase):
    ROWS = [(40, 0, 0), (10040, 5, 1), (20040, 10, 2), (30040, 10, 2)]

    def parse(self, committed, lines):
        cfg = CFG['suicide'].replace('TS=0', 'TS=1')
        t = TmpResults('E4', {'suicide_32.stm': block(INTRUDER, cfg, 'Elapsed time    = 4.0 seconds', *lines,
                                                      f'committed:{committed}, aborted:2 ')})
        try:
            return t.parse()
        finally:
            t.cleanup()

    def test_ts_last_equals_committed(self):
        P = self.parse(10, ts_lines(self.ROWS))
        self.assertEqual(checks_of(P, 'ts_last_committed')[0]['verdict'], 'PASS')
        self.assertEqual(checks_of(P, 'ts_sampler_cpu')[0]['verdict'], 'PASS')
        self.assertEqual(len(P.ts), 4)
        P = self.parse(11, ts_lines(self.ROWS))
        c = checks_of(P, 'ts_last_committed')[0]
        self.assertEqual(c['verdict'], 'FAIL')
        self.assertIn('last TS commits=10 != committed=11', c['detail'])

    def test_ts_cpu_us_after_ts_end(self):
        ts = pr.parse_ts('\n'.join(ts_lines(self.ROWS, cpu=6084)) + '\n')
        self.assertEqual((ts['interval_us'], ts['cpu_us'], ts['problems']), (10000, 6084, []))
        self.assertEqual(ts['rows'][-1], (30040, 10, 2))
        bad = ts_lines(self.ROWS)
        bad[-2], bad[-1] = bad[-1], bad[-2]                       # TS_CPU_US before TS_END
        self.assertIn('TS_CPU_US before TS_END', pr.parse_ts('\n'.join(bad) + '\n')['problems'])
        self.assertIn('no TS_END', pr.parse_ts('\n'.join(ts_lines(self.ROWS)[:-2]) + '\n')['problems'])
        self.assertIsNone(pr.parse_ts('Time = 1.0\n'))

    def test_sampler_cpu_limit(self):
        P = self.parse(10, ts_lines(self.ROWS, cpu=400))           # 400 us of a 30 ms life: 1.3%
        self.assertEqual(checks_of(P, 'ts_sampler_cpu')[0]['verdict'], 'FAIL')

    def test_steady_state_windows(self):
        # idle 0.5 s, then a 10 s active span: the rate ramps 0 -> 1000/s over its first 25%,
        # then stays at 1000/s; 1 s idle tail. 10 ms samples.
        samples, t0, span = [], 0.5, 10.0
        for k in range(0, 1151):
            t = k * 0.01
            x = min(max(t - t0, 0.0), span)
            c = 200.0 * x * x if x <= 2.5 else 1250.0 + 1000.0 * (x - 2.5)
            samples.append((int(round(t * 1e6)), int(c)))
        ss = pr.steady_state(samples)
        self.assertAlmostEqual(ss['tput_mid50'], 1000.0, delta=10.0)
        self.assertAlmostEqual(ss['tput_last50'], 1000.0, delta=10.0)
        a, b = pr.active_span(samples)
        self.assertLess(abs(a / 1e6 - t0), 0.1)
        self.assertAlmostEqual(b / 1e6, t0 + span, delta=0.011)
        self.assertTrue(math.isnan(pr.steady_state([(0, 5), (10, 5)])['tput_mid50']))

    def test_calib_end(self):
        vals = [8, 9, 10, 11] + [11 if i % 2 else 12 for i in range(12)]
        samples = [(1000 * (i + 1), v, i) for i, v in enumerate(vals)]
        self.assertEqual(pr.calib_end(samples), 4000 / 1e6)                 # the first 11
        self.assertTrue(math.isnan(pr.calib_end(samples[:10])))           # < 10 cycles left
        drift = [(1000 * i, 8 + i, i) for i in range(30)]                 # never settles
        self.assertTrue(math.isnan(pr.calib_end(drift)))
        # several samples per tuning cycle: still 10 cycles, not 10 samples
        slow = [(1000 * i, 9, i // 3) for i in range(40)]
        self.assertEqual(pr.calib_end(slow), 0.0)
        self.assertTrue(math.isnan(pr.calib_end(slow[:30])))

    def test_settle(self):
        vals = [8, 9, 10, 11] + [11 if i % 2 else 12 for i in range(12)]
        samples = [(1000 * (i + 1), v, i) for i, v in enumerate(vals)]
        self.assertEqual(pr.settle(samples), 4000 / 1e6)
        # an early ±1 window that later drifts away: calib_end fires at once, settle does not
        drift = [(1000 * i, v, i) for i, v in enumerate([8] * 12 + [9, 10, 11, 10, 9, 8, 7, 6, 6, 7])]
        self.assertEqual(pr.calib_end(drift), 0.0)
        self.assertTrue(math.isnan(pr.settle(drift)))             # last stable stretch < 10 cycles
        self.assertEqual(pr.settle(drift + [(1000 * (22 + i), 6, 22 + i) for i in range(8)]), 0.018)


MCATS_CMD = '/opt/stmMCATS/stamp/intruder/intruder -a10 -l128 -n262144 -s1 -t32'
MCATS_YADA = '/opt/stmMCATS/stamp/yada/yada -a15 -i /opt/stmMCATS/stamp/yada/inputs/ttimeu1000000.2 -t32'
MCATS_CFG = 'CONFIG: MCATS=1 TS=1 TX_PER_CYCLE=1000 INIT_ADMITTED=8'


class McatsTest(unittest.TestCase):
    def test_mcats_block_format(self):
        rows = [(73, 0, 0), (10081, 4, 9), (20082, 10, 20)]
        ts = ts_lines(rows, cpu=50, extras=[(8, 0), (9, 1), (9, 2)])
        text = block(MCATS_CMD, MCATS_CFG,
                     'Threads: 32\tElapsed time: 7.564180\\tCommits: 10\\tAborts: 20\\n' + ts[0], *ts[1:],
                     '\tThroughput: 3097250.009865')
        text += block(MCATS_YADA, MCATS_CFG.replace('TS=1', 'TS=0'),
                      'Threads: 32\tElapsed time: 1.969\\tCommits: 2588410\\tAborts: 37956476\\n\tThroughput: 1.0')
        text += block(MCATS_YADA, MCATS_CFG, 'Segmentation fault (core dumped)', 'RUN_FAILED: exit=139 cmd=x')
        t = TmpResults('E4', {'mcats_32.stm': text})
        try:
            P = t.parse()
        finally:
            t.cleanup()
        r0, r1, r2 = P.runs
        self.assertEqual((r0['ok'], r0['bench'], r0['time_s'], r0['committed'], r0['aborted']),
                         (True, 'intruder', 7.56418, 10, 20))
        self.assertEqual([(s['t_us'], s['extra1'], s['extra2']) for s in P.ts],
                         [(73, 8, 0), (10081, 9, 1), (20082, 9, 2)])
        self.assertEqual(checks_of(P, 'ts_last_committed')[0]['verdict'], 'PASS')
        self.assertEqual(checks_of(P, 'records')[0]['verdict'], 'PASS')
        # yada: E4 expects TS=1, this block says TS=0
        self.assertEqual((r1['bench'], r1['time_s'], r1['fail_reason']), ('yada', 1.969, 'config_mismatch'))
        self.assertEqual((r2['ok'], r2['fail_reason']), (False, 'crash'))

    def test_mcats_genome_has_no_check_line(self):
        cmd = '/opt/stmMCATS/stamp/genome/genome -g16384 -s64 -n16777216 -t32'
        text = block(cmd, MCATS_CFG.replace('TS=1', 'TS=0'),
                     'Threads: 32\tElapsed time: 6.318598\\tCommits: 2489228\\tAborts: 2\\n\tThroughput: 1.0')
        t = TmpResults('E7', {'mcats_32.stm': text})
        try:
            P = t.parse()
        finally:
            t.cleanup()
        self.assertEqual(P.runs[0]['bench'], 'genome')
        self.assertEqual(P.runs[0]['fail_reason'], 'config_mismatch')   # E7 is built with TS=1
        self.assertFalse(checks_of(P, 'genome'))


    # Final review 2, I-1: whether MCATS adjusted its admission limit at all is a per-run fact
    # the paper needs. The sampler's last column is the number of completed tuning cycles.
    def tuning_tree(self):
        rows = [(73, 0, 0), (10081, 4, 9), (20082, 10, 20)]
        tail = 'Threads: 32\tElapsed time: 7.564180\\tCommits: 10\\tAborts: 20\\n'

        def mcats(cmd, extras):
            ts = ts_lines(rows, cpu=50, extras=extras)
            return block(cmd, MCATS_CFG, tail + ts[0], *ts[1:], '\tThroughput: 3097250.009865')

        lab = MCATS_YADA      # a benchmark whose expected conf is TX_PER_CYCLE=1000 with or without the MCATS tree
        text = mcats(MCATS_CMD, [(8, 0), (9, 1), (9, 2)])            # tuned twice
        text += mcats(lab, [(8, 0), (8, 0), (8, 0)])                  # never tuned
        text += mcats(lab, [(8, 0), (8, 0), (7, 1)])                  # tuned once
        text += mcats(lab, [(8, 0), (8, 0), (8, 0)])                  # never tuned
        cfg = CFG['suicide'].replace('TS=0', 'TS=1')
        sui = block(INTRUDER, cfg, 'Elapsed time    = 4.0 seconds', *ts_lines(rows, cpu=50),
                    'committed: 10')
        return TmpResults('E4', {'mcats_32.stm': text, 'suicide_32.stm': sui})

    def test_tuning_cycles_column(self):
        t = self.tuning_tree()
        try:
            P = t.parse()
        finally:
            t.cleanup()
        mc = [r for r in P.runs if r['tag'] == 'mcats']
        self.assertEqual([(r['bench'], r['tuning_cycles']) for r in mc],
                         [('intruder', 2), ('yada', 0), ('yada', 1), ('yada', 0)])
        sui = next(r for r in P.runs if r['tag'] == 'suicide')
        self.assertIsNone(sui['tuning_cycles'])                       # not an MCATS run
        self.assertIn('tuning_cycles', pr.RUN_COLS)

    def test_untuned_runs_are_noted_not_failed(self):
        t = self.tuning_tree()
        out = os.path.join(t.root, 'csv')
        try:
            P = t.parse()
            self.assertEqual(pr.untuned_notes(P.runs),
                             ['NOTE mcats_untuned E4/fixhost yada t=32: no tuning cycle in 2 of 3 '
                              'complete runs (the admission limit was never adjusted in those)'])
            self.assertFalse([c for c in P.checks.rows() if 'untuned' in c['check']])
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
                pr.main([t.root, '--exp', 'E4', '--out', out])
            self.assertIn('NOTE mcats_untuned E4/fixhost yada t=32', buf.getvalue())
            rows = read_csv(os.path.join(out, 'runs.csv'))
            self.assertEqual([r['tuning_cycles'] for r in rows if r['tag'] == 'mcats'], ['2', '0', '1', '0'])
        finally:
            t.cleanup()


PSCR = ['DEBUG: PSCR Summary called', '-----------<< PROFILE >>-----------', 'Total Commit Time: 0 ms',
        'Total Abort Time:  0 ms', 'Total Wait Time:   0 ms', 'Total Switch Time: 0 ms',
        'Total Other Time:  11667 ms', 'Total Switch Count: 330', 'Total Commit After Switch: 152',
        'PSCR: 0.460606']


class PscrTest(unittest.TestCase):
    def parse(self, lines, status=None):
        cfg = CFG['lafpc_CI'].replace('MP=0', 'MP=1')
        extra = [f'RUN_FAILED: {status} cmd=x'] if status else []
        t = TmpResults('E1', {'switch_lafpc_CI_32.stm': block(
            GENOME, 'Creating gene and segments... ' + cfg, 'Time = 0.365394', 'Sequence matches gene: yes',
            'committed:2500228, aborted:275699 ', *lines, *extra)})
        try:
            return t.parse()
        finally:
            t.cleanup()

    def test_pscr_parsed(self):
        P = self.parse(PSCR)
        self.assertEqual([(p['switch_count'], p['commit_after_switch'], p['pscr']) for p in P.pscr],
                         [(330, 152, 0.460606)])
        self.assertEqual(checks_of(P, 'pscr')[0]['verdict'], 'PASS')
        self.assertEqual(checks_of(P, 'records')[0]['verdict'], 'PASS')

    def test_pscr_missing_or_wrong(self):
        P = self.parse([])
        self.assertEqual(checks_of(P, 'records')[0]['verdict'], 'FAIL')
        P = self.parse(PSCR[:-1] + ['PSCR: 0.5'])
        self.assertEqual(checks_of(P, 'pscr')[0]['verdict'], 'FAIL')
        P = self.parse(PSCR[:-2])                                 # truncated record
        self.assertEqual(checks_of(P, 'pscr')[0]['verdict'], 'FAIL')
        P = self.parse([], status='exit=-11')                     # crashed: no atexit, no record expected
        self.assertFalse(checks_of(P, 'records'))
        self.assertEqual(P.runs[0]['fail_reason'], 'crash')


class SwdbgTest(unittest.TestCase):
    def parse(self, label, resumes, max_bypass):
        pol = {'switch_lafpc': 5, 'switch_lafb': 6}[label]
        cfg = CFG['lafpc_CI'].replace('POLICY=5', f'POLICY={pol}').replace('CI=1', 'CI=0') \
            .replace('SWDBG=0', 'SWDBG=1')
        rec = (f'SWDBG resumes={resumes} unswitchable_excl=0 max_bypass={max_bypass} destroyed_unfinished=0 '
               'prechecks=9 precheck_hits=1 fallbacks=0')
        t = TmpResults('E2', {f'{label}_32.stm': block(INTRUDER, cfg, 'Elapsed time    = 4.0 seconds',
                                                       'committed:1, aborted:0 ', rec)})
        try:
            return t.parse()
        finally:
            t.cleanup()

    def test_resume_coverage(self):
        P = self.parse('switch_lafpc', '2000,64,64,64,64', 99)
        self.assertEqual(checks_of(P, 'swdbg_resume_all')[0]['verdict'], 'PASS')
        self.assertEqual((P.swdbg[0]['resumes'], P.swdbg[0]['resumes_min'], P.swdbg[0]['n_cor']),
                         ('2000,64,64,64,64', 64, 5))
        # start-only resumes of coroutines 1-4 (one decision per thread each): the §4(e) pattern
        c = checks_of(self.parse('switch_lafpc', '2000,32,32,32,32', 99), 'swdbg_resume_all')[0]
        self.assertEqual(c['verdict'], 'FAIL')
        self.assertIn('index 1 < 64', c['detail'])

    def test_lafb_bypass_bound(self):
        self.assertEqual(checks_of(self.parse('switch_lafb', '99,99,99,99,99', 14), 'swdbg_lafb_bound')[0]['verdict'],
                         'PASS')
        self.assertEqual(checks_of(self.parse('switch_lafb', '99,99,99,99,99', 15), 'swdbg_lafb_bound')[0]['verdict'],
                         'FAIL')


MB = {('m1', 'aco_private_stack', '5'): 13.0, ('m1', 'rand_call', '0'): 9.0,
      ('m2', 'policy2', '5'): 3.0, ('m2', 'policy5_hit0', '5'): 11.0, ('m2', 'policy5_hit50', '5'): 99.0,
      ('m3', 'check_hot', '64'): 32.0, ('m3', 'check_hot', '256'): 128.0,
      ('m3', 'copy_hot', '64'): 16.0, ('m3', 'copy_hot', '256'): 64.0,
      ('m3', 'check_cold', '64'): 640.0, ('m3', 'check_cold', '256'): 2560.0,
      ('m3', 'copy_cold', '64'): 320.0, ('m3', 'copy_cold', '256'): 1280.0}


class M4Test(unittest.TestCase):
    def test_r18_formula(self):
        # policy 2: m1 switch + m2 policy2 + check_hot((n_r+n_w)/2) + copy_hot(n_r) + copy_hot(n_w) + rand
        d = pr.m4_predict(MB, 2, 5, 64.0, 256.0)
        self.assertEqual(d['n_check'], 160.0)
        self.assertAlmostEqual(d['m3_check_hot_ns'], 80.0)         # power law, slope 1: 0.5 ns/entry
        self.assertEqual((d['m3_copy_r_hot_ns'], d['m3_copy_w_hot_ns']), (16.0, 64.0))
        self.assertAlmostEqual(d['pred_hot_ns'], 13 + 3 + 80 + 16 + 64 + 9)
        self.assertAlmostEqual(d['pred_cold_ns'], 13 + 3 + 1600 + 320 + 1280 + 9)
        self.assertEqual(d['m2_variant'], 'policy2')
        self.assertEqual(d['extrapolated'], [])
        # policies 4-6: m2 policy<n>_hit0 (stub oracle) plus one candidate's full precheck scan
        d = pr.m4_predict(MB, 5, 5, 64.0, 64.0)
        self.assertEqual(d['m2_variant'], 'policy5_hit0')
        self.assertAlmostEqual(d['pred_hot_ns'], 13 + 11 + 32 + 16 + 16 + 9)
        # below the smallest measured N: the first segment's power law, flagged
        d = pr.m4_predict(MB, 2, 5, 4.0, 3.0)
        self.assertAlmostEqual(d['m3_check_hot_ns'], 3.5 * 0.5)
        self.assertTrue(d['extrapolated'])
        with self.assertRaises(KeyError):
            pr.m4_predict(MB, 2, 9, 4.0, 3.0)                       # no cmax=9 rows

    def test_mb_with_m2_cmax1_and_m5_parts(self):
        # final review I4: M2 gains cmax 1, M5 gains threads 32/128 and its breakdown rows. The
        # parser reads them (m5 in KB), and R18 still takes m2 at the run's cmax (5).
        with open(os.path.join(FIX, 'mb_fixture.csv')) as f:
            base = f.read()
        extra = ['MB,m2,policy2,1,1.500,0.010,3.00', 'MB,m2,policy5_hit0,1,2.000,0.010,4.00']
        for part in ('vsz_kb', 'rss_kb', 'sstack_vsz_kb', 'sstack_rss_kb', 'savestack_kb', 'coroutine_t_kb',
                     'cor_heap_kb', 'tx_heap_kb', 'tx_rss_kb', 'tx_calc_kb'):
            for t in (1, 32, 128):
                extra += [f'MB,m5,{part}_threads{t},{c},{100.0 * t * c:.3f},0.000,0' for c in (1, 5)]
        tmp = tempfile.mkdtemp()
        try:
            old, new = os.path.join(tmp, 'old.csv'), os.path.join(tmp, 'new.csv')
            with open(old, 'w') as f:
                f.write(base)
            with open(new, 'w') as f:            # the old m5 rows (threads 1..16) replaced
                f.write(''.join(l for l in base.splitlines(keepends=True) if not l.startswith('MB,m5,'))
                        + '\n'.join(extra) + '\n')
            mb0, _, p0 = pr.read_mb(old)
            mb1, rows, p1 = pr.read_mb(new)
        finally:
            shutil.rmtree(tmp)
        self.assertEqual((p0, p1), ([], []))
        self.assertEqual({r['unit'] for r in rows if r['bench'] == 'm5'}, {'KB'})
        self.assertEqual(mb1[('m5', 'tx_calc_kb_threads128', '5')], 64000.0)
        for pid in (2, 5):
            self.assertEqual(pr.m4_predict(mb1, pid, 5, 4.0, 3.0), pr.m4_predict(mb0, pid, 5, 4.0, 3.0))

    def test_interp_loglog(self):
        pts = {64.0: 37.237, 256.0: 112.714}
        v, x = pr.interp_loglog(pts, 128.0)
        self.assertAlmostEqual(v, math.sqrt(37.237 * 112.714))
        self.assertFalse(x)
        self.assertEqual(pr.interp_loglog(pts, 256.0), (112.714, False))

    def test_m4_consistency(self):
        self.assertEqual(pr.m4_verdict(110.0, 100.0)[0], True)
        self.assertEqual(pr.m4_verdict(75.5, 100.0)[0], True)
        self.assertEqual(pr.m4_verdict(124.9, 100.0)[0], True)
        self.assertEqual(pr.m4_verdict(125.1, 100.0)[0], False)
        self.assertEqual(pr.m4_verdict(74.0, 100.0)[0], False)
        self.assertEqual(pr.m4_verdict(-58.0, 31.8)[0], False)
        self.assertAlmostEqual(pr.m4_verdict(140.0, 100.0)[1], 0.40)

    def test_m4_check_on_fixture(self):
        # make_fixtures.py puts laf_CI at +10% (rw 2, 8) and lafpc_CI at -5% (rw 2) / +40% (rw 8)
        P = pr.parse(RESULTS, ['E6m4'])
        got = {(m['tag'], m['rw']): m['verdict'] for m in P.m4}
        self.assertEqual(got, {('switch_laf_CI', 2): 'PASS', ('switch_laf_CI', 8): 'PASS',
                               ('switch_lafpc_CI', 2): 'PASS', ('switch_lafpc_CI', 8): 'FAIL'})
        rel = {(m['tag'], m['rw']): m['rel_err'] for m in P.m4}
        self.assertAlmostEqual(rel[('switch_laf_CI', 2)], 0.10, delta=0.002)
        self.assertAlmostEqual(rel[('switch_lafpc_CI', 8)], 0.40, delta=0.002)
        m = next(m for m in P.m4 if (m['tag'], m['rw']) == ('switch_laf_CI', 2))
        self.assertEqual((m['n_r'], m['n_w'], m['aborts_switch_med'], m['n_switch']), (4.0, 3.0, 25165824, 2))
        self.assertGreaterEqual(m['spread_switch'], 0.0)
        self.assertGreaterEqual(m['spread_suicide'], 0.0)
        c = {c['subject']: c['verdict'] for c in checks_of(P, 'm4_consistency')}
        self.assertEqual(c['E6m4/fixhost/switch_lafpc_CI/txbench_rw8_F3'], 'FAIL')

    def test_m4_without_mb_fails_loudly(self):
        tmp = tempfile.mkdtemp()
        try:
            shutil.copytree(os.path.join(RESULTS, 'E6m4'), os.path.join(tmp, 'E6m4'))
            P = pr.parse(tmp, ['E6m4'])
        finally:
            shutil.rmtree(tmp)
        c = checks_of(P, 'm4_consistency')
        self.assertEqual({x['verdict'] for x in c}, {'FAIL'})
        self.assertEqual(len(c), 1 + 4)                  # the host row + 2 labels x 2 R+W not evaluated
        self.assertIn('no mb.csv', c[0]['detail'])

    def test_m4_planned_label_without_runs(self):
        # the phase stopped before lafpc_CI: summary.json plans it, its log is gone
        tmp = tempfile.mkdtemp()
        try:
            shutil.copytree(os.path.join(RESULTS, 'E6m4'), os.path.join(tmp, 'E6m4'))
            shutil.copytree(os.path.join(RESULTS, 'E5'), os.path.join(tmp, 'E5'))
            os.remove(os.path.join(tmp, 'E6m4', 'fixhost', 'switch_lafpc_CI_1.stm'))
            P = pr.parse(tmp, ['E6m4'])
        finally:
            shutil.rmtree(tmp)
        c = {x['subject']: x for x in checks_of(P, 'm4_consistency')}
        for rw in (2, 8):
            x = c[f'E6m4/fixhost/switch_lafpc_CI/txbench_rw{rw}_F3']
            self.assertEqual(x['verdict'], 'FAIL')
            self.assertIn('no complete runs: 0 switch_lafpc_CI, 2 suicide', x['detail'])
        self.assertEqual(c['E6m4/fixhost/switch_laf_CI/txbench_rw2_F3']['verdict'], 'PASS')

    def test_m4_unknown_label_is_a_fail_not_a_crash(self):
        # final review m1: a stray switch_foo_1.stm in E6m4/<host>/ must not kill the parse
        tmp = tempfile.mkdtemp()
        try:
            shutil.copytree(os.path.join(RESULTS, 'E6m4'), os.path.join(tmp, 'E6m4'))
            shutil.copytree(os.path.join(RESULTS, 'E5'), os.path.join(tmp, 'E5'))
            src = os.path.join(tmp, 'E6m4', 'fixhost', 'switch_laf_CI_1.stm')
            shutil.copy(src, os.path.join(tmp, 'E6m4', 'fixhost', 'switch_foo_1.stm'))
            P = pr.parse(tmp, ['E6m4'])
        finally:
            shutil.rmtree(tmp)
        c = {x['subject']: x for x in checks_of(P, 'm4_consistency')}
        self.assertEqual(c['E6m4/fixhost/switch_foo']['verdict'], 'FAIL')
        self.assertIn('unknown label switch_foo', c['E6m4/fixhost/switch_foo']['detail'])
        self.assertEqual(c['E6m4/fixhost/switch_laf_CI/txbench_rw2_F3']['verdict'], 'PASS')   # the rest goes on

    def test_txbench_set_sizes(self):
        # R+W = 2: 1 read + read/write of s and d + the done word (read and written)
        self.assertEqual(pr.txbench_set_sizes(1, 1, 14), (4.0, 3.0))
        # R = W = 256 over 2^12 lock stripes: closed-form expectation n_r ≈ 256 + 512 + 1 −
        # Σ_j (4j−3)/4096 ≈ 737.1, n_w ≈ 513 − C(512,2)−256 pairs / 2^14 ≈ 505.0
        n_r, n_w = pr.txbench_set_sizes(256, 256, 14)
        self.assertAlmostEqual(n_r, 737.1, delta=737.1 * 0.01)
        self.assertAlmostEqual(n_w, 505.0, delta=505.0 * 0.01)


class PlanTest(unittest.TestCase):
    """Configurations and experiments with no block at all must FAIL, not vanish."""

    def test_planned_config_missing_from_logs(self):
        cfg = CFG['lafpc_CI'].replace('CI=1', 'CI=0').replace('SWDBG=0', 'SWDBG=1')
        rec = ('SWDBG resumes=2000,64,64,64,64 unswitchable_excl=0 max_bypass=9 destroyed_unfinished=0 '
               'prechecks=9 precheck_hits=1 fallbacks=0')
        t = TmpResults('E2', {'switch_lafpc_32.stm': block(INTRUDER, cfg, 'Elapsed time    = 4.0 seconds',
                                                           'committed:1, aborted:0 ', rec)},
                       plan=[('switch_lafb', 'yada', 32), ('switch_rndpc', 'intruder', 32)])
        try:
            P = t.parse()
        finally:
            t.cleanup()
        v = {(c['check'], c['subject']): c for c in P.checks.rows()}
        self.assertEqual(v[('complete', 'E2/fixhost/switch_lafpc/intruder/t32')]['verdict'], 'PASS')
        self.assertEqual(v[('swdbg_resume_all', 'E2/fixhost/switch_lafpc/intruder/t32')]['verdict'], 'PASS')
        for tag, bench in (('switch_lafb', 'yada'), ('switch_rndpc', 'intruder')):
            c = v[('complete', f'E2/fixhost/{tag}/{bench}/t32')]
            self.assertEqual(c['verdict'], 'FAIL')
            self.assertIn('no block in the logs', c['detail'])
            self.assertEqual(v[('swdbg_resume_all', f'E2/fixhost/{tag}/{bench}/t32')]['verdict'], 'FAIL')
        self.assertEqual(v[('swdbg_lafb_bound', 'E2/fixhost/switch_lafb/yada/t32')]['verdict'], 'FAIL')
        self.assertIn('summary.json', v[('planned', 'E2/fixhost')]['detail'])

    def test_plan_from_registry_without_summary(self):
        # no summary.json: experiments.build(E1, local) with meta.json's --bench genome
        meta = {'runner': 'scripts/revision/rev_run.py', 'runs_required': 1, 'profile': 'local',
                'argv': ['scripts/revision/rev_run.py', 'E1', '--profile', 'local', '--bench', 'genome']}
        cfg = CFG['lafpc_CI'].replace('MP=0', 'MP=1')
        t = TmpResults('E1', {'switch_lafpc_CI_32.stm': block(
            GENOME, 'Creating gene and segments... ' + cfg, 'Time = 0.365394', 'Sequence matches gene: yes',
            'committed:2500228, aborted:275699 ', *PSCR)}, meta=meta, summary=False)
        try:
            P = t.parse()
        finally:
            t.cleanup()
        complete = {c['subject']: c['verdict'] for c in checks_of(P, 'complete')}
        self.assertEqual(len(complete), 14)                   # 7 policies x (no CI, CI), genome only
        self.assertEqual(complete['E1/fixhost/switch_lafpc_CI/genome/t32'], 'PASS')
        self.assertEqual(sum(v == 'FAIL' for v in complete.values()), 13)
        self.assertIn('experiments.build', checks_of(P, 'planned')[0]['detail'])

    def test_unknown_plan_fails(self):
        t = TmpResults('E6abl', {'suicide_32.stm': block(INTRUDER, CFG['suicide'], 'Elapsed time    = 4.0 seconds',
                                                         'committed:1, aborted:0 ')}, summary=False)
        try:
            P = t.parse()
        finally:
            t.cleanup()
        c = checks_of(P, 'planned')
        self.assertEqual([x['verdict'] for x in c], ['FAIL'])
        self.assertIn('planned runs are unknown', c[0]['detail'])

    def test_requested_experiment_missing(self):
        tmp = tempfile.mkdtemp()
        try:
            shutil.copytree(os.path.join(RESULTS, 'E3'), os.path.join(tmp, 'E3'))
            P = pr.parse(tmp, ['E3', 'E8'])
            self.assertEqual([(c['subject'], c['verdict']) for c in checks_of(P, 'experiment')], [('E8', 'FAIL')])
            P = pr.parse(tmp, ['E3'], hosts=['fixhost', 'epyc'])
            self.assertEqual([(c['subject'], c['verdict']) for c in checks_of(P, 'experiment')],
                             [('E3/epyc', 'FAIL')])
            out = os.path.join(tmp, 'csv')
            p = subprocess.run([sys.executable, PARSER, tmp, '--exp', 'E3', 'E8', '--out', out],
                               capture_output=True, text=True)
            self.assertEqual(p.returncode, 1)
            self.assertIn('FAIL experiment E8: 1 of 1 FAIL: no ', p.stderr)
            self.assertIn('no directory for E8', p.stdout)
            p = subprocess.run([sys.executable, PARSER, tmp, '--exp', 'E3', '--out', out],
                               capture_output=True, text=True)
            self.assertEqual(p.returncode, 0, p.stderr)
            p = subprocess.run([sys.executable, PARSER, tmp, '--exp', 'E8', '--out', out],
                               capture_output=True, text=True)
            self.assertEqual(p.returncode, 2)
        finally:
            shutil.rmtree(tmp)


class BenchIdentityTest(unittest.TestCase):
    def test_benchmark_map_names(self):
        import simulation_function as sf
        for name, cmd in sf.BENCHMARK_MAP.items():
            if name != 'txbench':
                self.assertEqual(pr.identify_bench(f'{cmd} 128', 128), name)
        # parse_profile.py swaps these; BENCHMARK_MAP and STAMP say -m40 and -n2 are LOW
        self.assertEqual(pr.identify_bench(sf.BENCHMARK_MAP['kmeans_low'] + ' 4', 4), 'kmeans_low')
        self.assertIn('-m40', sf.BENCHMARK_MAP['kmeans_low'])
        self.assertIn('-n2 ', sf.BENCHMARK_MAP['vacation_low'])

    def test_mcats_and_long_and_txbench(self):
        self.assertEqual(pr.identify_bench(
            '/x/stmMCATS/stamp/kmeans/kmeans -m15 -n15 -t0.00001 -i /x/stmMCATS/stamp/kmeans/inputs/'
            'random-n65536-d32-c16.txt -p32', 32), 'kmeans_high')
        self.assertEqual(pr.identify_bench(MCATS_YADA, 32), 'yada')
        from scripts.revision.inputs import LONG_INPUTS     # recalibrated on EPYC: never spell them out
        self.assertEqual(pr.identify_bench(f"./genome/genome {LONG_INPUTS['genome']} 128", 128), 'genome_long')
        self.assertEqual(pr.identify_bench('./intruder/intruder -a10 -l128 -n262144 -s1 -t 32', 16), None)
        from scripts.revision import experiments as ex
        for exp in ('E6m4', 'E6m6'):
            for r in ex.build(exp, 'epyc'):
                self.assertEqual(pr.identify_bench(r.full_cmd, r.threads), r.bench)
        for b in LONG_INPUTS:                          # E7's SwitchSTM long-input runs
            r = ex._long('suicide', b, 128, [])
            self.assertEqual(pr.identify_bench(r.full_cmd, r.threads), r.bench)

    def test_exp_extra_matches_registry(self):
        from scripts.revision import experiments as ex
        skipped = []
        for exp in ex.EXPERIMENTS:
            try:
                runs = ex.build(exp, 'local')
            except RuntimeError:                         # E4/E7 need the MCATS tree
                skipped.append(exp)
                continue
            extras = {tuple(sorted(r.extra)) for r in runs}
            self.assertEqual(extras, {tuple(sorted(pr.EXP_EXTRA[exp]))}, exp)
        if skipped:
            self.skipTest(f'no MCATS tree: {skipped} not checked')


class FixtureTreeTest(unittest.TestCase):
    """The whole fixture tree: every block lands in runs.csv; the planted defects are reported."""

    @classmethod
    def setUpClass(cls):
        cls.out = tempfile.mkdtemp(prefix='t10_csv_')
        cls.P = pr.parse(RESULTS, pr.EXPERIMENTS)
        cls.checks = pr.write_all(cls.P, cls.out)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.out)

    def test_fixture_tree_is_generated(self):
        tmp = tempfile.mkdtemp()
        try:
            subprocess.run([sys.executable, os.path.join(FIX, 'make_fixtures.py'), os.path.join(tmp, 'r')],
                           check=True, capture_output=True)
            cmp = filecmp.dircmp(RESULTS, os.path.join(tmp, 'r'))
            diffs = []

            def walk(c, rel=''):
                diffs.extend(os.path.join(rel, x) for x in c.left_only + c.right_only + c.diff_files)
                for name, sub in c.subdirs.items():
                    walk(sub, os.path.join(rel, name))
            walk(cmp)
            self.assertEqual(diffs, [], 'rerun tests/revision/fixtures/make_fixtures.py')
        finally:
            shutil.rmtree(tmp)

    def test_no_silent_drops(self):
        n = 0
        for dirpath, _, files in os.walk(RESULTS):
            for f in files:
                if f.endswith('.stm'):
                    with open(os.path.join(dirpath, f)) as fh:
                        n += sum(1 for l in fh if l.startswith('Executing: '))
        rows = read_csv(os.path.join(self.out, 'runs.csv'))
        self.assertEqual(len(rows), n)
        self.assertEqual(len({r['run_id'] for r in rows}), n)
        for r in rows:
            self.assertIn(r['ok'], ('True', 'False'))
            self.assertEqual(r['ok'] == 'False', r['fail_reason'] != '', r['run_id'])

    def test_planted_defects(self):
        rows = read_csv(os.path.join(self.out, 'runs.csv'))
        failed = sorted((r['exp'], r['tag'], r['bench'], r['fail_reason']) for r in rows if r['ok'] == 'False')
        self.assertEqual(failed, [('E1', 'switch_lafpc_CI', 'intruder', 'crash'),
                                  ('E7', 'mcats', 'yada', 'crash'),
                                  ('E8', 'polka', 'yada', 'timeout'),
                                  ('E8', 'shrink', 'genome', 'genome_mismatch'),
                                  ('E8', 'switch_lafb_CI', 'intruder', 'config_mismatch')])
        fails = {(c['check'], c['subject']) for c in self.checks if c['verdict'] == 'FAIL'}
        self.assertEqual(fails, {
            ('complete', 'E1/fixhost/switch_lafpc_CI/intruder/t32'),
            ('complete', 'E8/fixhost/polka/yada/t32'),
            ('complete', 'E8/fixhost/shrink/genome/t32'),
            ('complete', 'E7/fixhost/mcats/yada/t32'),
            ('genome', 'E8/fixhost/shrink/genome/t32'),
            ('config', 'E8/fixhost/switch_lafb_CI/intruder/t32'),
            ('m4_consistency', 'E6m4/fixhost/switch_lafpc_CI/txbench_rw8_F3'),
            # planned in E2's summary.json, no block: §8.4 cannot be evaluated
            ('complete', 'E2/fixhost/switch_rndpc/intruder/t32'),
            ('config', 'E2/fixhost/switch_rndpc/intruder/t32'),
            ('swdbg_resume_all', 'E2/fixhost/switch_rndpc/intruder/t32'),
            # every MCATS yada run at 32 threads crashed: no TS to check (§8.10)
            ('ts_last_committed', 'E7/fixhost/mcats/yada/t32'),
            ('ts_sampler_cpu', 'E7/fixhost/mcats/yada/t32'),
        })
        c = {(x['check'], x['subject']): x['detail'] for x in self.checks}
        self.assertIn('0 of 1 required runs complete; no block in the logs',
                      c[('complete', 'E2/fixhost/switch_rndpc/intruder/t32')])
        self.assertIn('not evaluated', c[('swdbg_resume_all', 'E2/fixhost/switch_rndpc/intruder/t32')])

    def test_checks_that_pass(self):
        verdicts = collections_counter(self.checks)
        for name in ('config', 'records', 'lat_n_committed', 'lat_nonswitch_WS_zero', 'lat_L_ge_W',
                     'ts_last_committed', 'ts_sampler_cpu', 'pscr', 'txbench_verify', 'txbench_hash',
                     'swdbg_resume_all', 'swdbg_lafb_bound', 'runs_jsonl', 'provenance', 'mb_format',
                     'mb_m1_iqr', 'e8_default', 'bench', 'planned'):
            self.assertIn(name, verdicts, name)
            self.assertGreater(verdicts[name]['PASS'], 0, name)

    def test_steady_state_and_calibration_in_runs_csv(self):
        rows = [r for r in read_csv(os.path.join(self.out, 'runs.csv')) if r['exp'] == 'E4']
        mc = next(r for r in rows if r['tag'] == 'mcats')
        self.assertAlmostEqual(float(mc['calib_end_s']), 0.03004)        # 4th sample: the first 11
        for r in rows:
            self.assertGreater(float(r['tput_mid50']), 0)
            self.assertGreater(float(r['tput_last50']), 0)
        self.assertAlmostEqual(float(mc['settle_s']), 0.03004)
        self.assertEqual([r['calib_end_s'] for r in rows if r['tag'] != 'mcats'], ['', ''])
        self.assertGreater(int(mc['tuning_cycles']), 0)
        self.assertEqual([r['tuning_cycles'] for r in rows if r['tag'] != 'mcats'], ['', ''])

    def test_failures_table(self):
        rows = read_csv(os.path.join(self.out, 'failures.csv'))
        y = next(r for r in rows if (r['exp'], r['tag'], r['bench'], r['threads']) == ('E7', 'mcats', 'yada', '32'))
        self.assertEqual((y['n_blocks'], y['n_ok'], y['n_failed'], y['reasons']), ('1', '0', '1', 'crash=1'))

    def test_meta_new_default(self):
        rows = read_csv(os.path.join(self.out, 'meta.csv'))
        self.assertIn({'exp': 'E8', 'host': 'fixhost', 'key': 'new_default', 'value': 'switch_lafb_CI'}, rows)

    def test_cli_exit_status(self):
        out = os.path.join(self.out, 'cli')
        p = subprocess.run([sys.executable, PARSER, RESULTS, '--exp', 'E8', '--out', out],
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 1)
        self.assertIn('FAIL config E8/fixhost/switch_lafb_CI/intruder/t32', p.stderr)
        p = subprocess.run([sys.executable, PARSER, RESULTS, '--exp', 'E3', '--out', out],
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        p = subprocess.run([sys.executable, PARSER, RESULTS, '--exp', 'E9', '--out', out],
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 2)


def collections_counter(checks):
    import collections
    d = collections.defaultdict(collections.Counter)
    for c in checks:
        d[c['check']][c['verdict']] += 1
    return d


class AllExperimentsTest(unittest.TestCase):
    """'--exp all' and '--fig all' on results of the first campaign, which has no E9cmax: the
    experiment added later must not turn a command that worked into a failure (final review)."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix='t10_all_')
        cls.first = os.path.join(cls.tmp, 'first')          # the tree without E9cmax
        shutil.copytree(RESULTS, cls.first, ignore=shutil.ignore_patterns('E9cmax'))
        cls.moved = os.path.join(cls.tmp, 'moved')          # E9cmax run on another host
        shutil.copytree(RESULTS, cls.moved)
        e9 = os.path.join(cls.moved, 'E9cmax')
        os.rename(os.path.join(e9, os.listdir(e9)[0]), os.path.join(e9, 'newhost'))

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp)

    def parse(self, tree, *args):
        out = tempfile.mkdtemp(dir=self.tmp)
        p = subprocess.run([sys.executable, PARSER, tree, *args, '--out', out], capture_output=True, text=True)
        with open(os.path.join(out, 'checks.csv')) as f:
            checks = [c for c in csv.DictReader(f) if 'E9cmax' in c['subject']]
        with open(os.path.join(out, 'runs.csv')) as f:
            hosts = {r['host'] for r in csv.DictReader(f) if r['exp'] == 'E9cmax'}
        return p, checks, hosts, out

    def test_all_leaves_out_e9cmax_where_it_has_no_directory(self):
        p, checks, hosts, _ = self.parse(self.first, '--exp', 'all')
        self.assertEqual((checks, hosts), ([], set()))
        self.assertNotIn('E9cmax', p.stdout + p.stderr)
        want = self.parse(RESULTS, '--exp', *[e for e in pr.EXPERIMENTS if e != 'E9cmax'])[0]
        self.assertEqual(p.returncode, want.returncode)

    def test_all_includes_e9cmax_where_it_was_run(self):
        p, checks, hosts, _ = self.parse(RESULTS, '--exp', 'all')
        self.assertEqual(len(hosts), 1)
        self.assertTrue(checks)
        self.assertFalse([c for c in checks if c['check'] == 'experiment'])

    def test_all_with_a_host_that_did_not_run_e9cmax(self):
        old = os.listdir(os.path.join(self.moved, 'E6abl'))[0]
        p, checks, hosts, _ = self.parse(self.moved, '--exp', 'all', '--host', old)
        self.assertEqual((checks, hosts), ([], set()))
        p, checks, hosts, _ = self.parse(self.moved, '--exp', 'all')
        self.assertEqual(hosts, {'newhost'})

    def test_e9cmax_asked_for_by_name_and_missing_is_still_a_fail(self):
        p, checks, hosts, _ = self.parse(self.first, '--exp', 'E9cmax', 'E6abl')
        self.assertEqual([(c['check'], c['subject'], c['verdict']) for c in checks],
                         [('experiment', 'E9cmax', 'FAIL')])

    def test_fig_all_skips_e9_cmax_without_e9cmax_rows(self):
        _, _, _, csv_dir = self.parse(self.first, '--exp', 'all')
        out = os.path.join(csv_dir, 'fig')
        p = subprocess.run([sys.executable, PLOTTER, csv_dir, '--fig', 'all', '--out', out],
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn('e9_cmax: skipped', p.stdout)
        self.assertFalse(os.path.exists(os.path.join(out, 'e9_cmax.png')))
        self.assertTrue(os.path.getsize(os.path.join(out, 'e6_ablation.png')) > 0)
        p = subprocess.run([sys.executable, PLOTTER, csv_dir, '--fig', 'e9_cmax', '--out', out],
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 2)             # asked for by name: an error, as before
        self.assertIn('no E9cmax rows', p.stderr)


class PlotTest(unittest.TestCase):
    """Every figure from the fixture CSVs (Step 4)."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix='t10_plot_')
        cls.csv = os.path.join(cls.tmp, 'csv')
        pr.write_all(pr.parse(RESULTS, pr.EXPERIMENTS), cls.csv)
        cls.pl = load(PLOTTER, 'plot_revision')

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp)

    def test_all_figures(self):
        out = os.path.join(self.tmp, 'fig')
        p = subprocess.run([sys.executable, PLOTTER, self.csv, '--fig', 'all', '--out', out],
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        for name in self.pl.FIGURES:
            exts = ('csv', 'tex') if name in self.pl.TABLES else ('png', 'pdf')
            for ext in exts:
                path = os.path.join(out, f'{name}.{ext}')
                self.assertTrue(os.path.getsize(path) > 0, path)

    # ---- E9cmax: the denominator only sets the scale; reused rows may come from another host ----

    def _e9(self):
        runs = self.pl.pd.read_csv(os.path.join(self.csv, 'runs.csv'))
        runs['ok'] = runs['ok'].astype(str) == 'True'
        sweep = runs[(runs['exp'] == 'E9cmax') & runs['ok']]
        return runs, sweep, sweep[sweep['tag'] == self.pl.E9_CONTROL][['bench', 'threads', 'time_s']]

    def test_e9_speedups(self):
        runs, sweep, control = self._e9()
        host = sweep['host'].iloc[0]
        reused, src = self.pl.e9_reused(runs, host, 32)
        self.assertEqual(src, host)
        self.assertEqual(set(reused['tag']), set(self.pl.E9_REUSE_TAGS))
        med = lambda df, tag, t: df[(df['tag'] == tag) & (df['bench'] == 'intruder')
                                    & (df['threads'] == t)]['time_s'].median()
        sp = self.pl.e9_speedups(sweep, reused, control).set_index(['tag', 'bench', 'threads'])
        # the fixture's three repetitions are skewed, so a mean would give another number
        g = sweep[(sweep['tag'] == 'switch_lafpc_CI_cmax2') & (sweep['bench'] == 'intruder')
                  & (sweep['threads'] == 16)]['time_s']
        self.assertGreater(abs(g.mean() - g.median()), 0.05)
        for t in (16, 32):
            want = med(sweep, 'switch_lafpc_CI_cmax1', t) / med(sweep, 'switch_lafpc_CI_cmax2', t)
            self.assertAlmostEqual(sp.loc[('switch_lafpc_CI_cmax2', 'intruder', t), 'speedup'], want)
            self.assertAlmostEqual(sp.loc[('switch_lafpc_CI_cmax1', 'intruder', t), 'speedup'], 1.0)
        self.assertTrue(sp.loc[('switch_laf_CI_cmax1', 'intruder', 32), 'reused'])
        self.assertFalse(sp.loc[('switch_lafpc_CI_cmax2', 'intruder', 32), 'reused'])
        # another denominator rescales speedup and leaves vs_cmax1 alone
        base = self.pl.pd.DataFrame({'bench': ['intruder'] * 2, 'threads': [16, 16], 'time_s': [10.0, 30.0]})
        sp2 = self.pl.e9_speedups(sweep, reused, base).set_index(['tag', 'bench', 'threads'])
        key = ('switch_lafpc_CI_cmax2', 'intruder', 16)
        self.assertAlmostEqual(sp2.loc[key, 'speedup'], 20.0 / med(sweep, 'switch_lafpc_CI_cmax2', 16))
        self.assertAlmostEqual(sp2.loc[key, 'vs_cmax1'], sp.loc[key, 'vs_cmax1'])
        self.assertEqual(set(sp2.index.get_level_values('bench')), {'intruder'})   # genome: no denominator
        self.assertEqual(set(sp2.index.get_level_values('threads')), {16})

    def test_e9_reuses_another_host(self):
        runs, _, _ = self._e9()
        runs.loc[runs['exp'] == 'E9cmax', 'host'] = 'newhost'
        reused, src = self.pl.e9_reused(runs, 'newhost', 32)
        self.assertNotEqual(src, 'newhost')
        self.assertFalse(reused.empty)
        extra = runs[runs['exp'] == 'E6abl'].copy()
        extra['host'] = 'third'
        both = self.pl.pd.concat([runs, extra])
        with self.assertRaisesRegex(self.pl.NoData, '--reuse-host'):
            self.pl.e9_reused(both, 'newhost', 32)
        self.assertEqual(self.pl.e9_reused(both, 'newhost', 32, 'third')[1], 'third')
        self.assertEqual(self.pl.e9_reused(runs[runs['exp'] == 'E9cmax'], 'newhost', 32)[1], '')

    def test_e9_reused_takes_only_complete_runs_at_the_top_thread_count(self):
        runs, sweep, _ = self._e9()
        host = sweep['host'].iloc[0]
        want, _ = self.pl.e9_reused(runs, host, 32)
        self.assertEqual(len(want), 2 * 2 * 2)          # 2 tags x 2 benchmarks x 2 repetitions
        bad = runs[(runs['exp'] == 'E6abl') & (runs['tag'] == 'switch_laf_CI_cmax1')].head(2).copy()
        bad['time_s'] = 0.001
        failed, other = bad.iloc[[0]].copy(), bad.iloc[[1]].copy()
        failed['ok'] = False                             # a failed run
        other['threads'] = 16                            # a run at another thread count
        got, _ = self.pl.e9_reused(self.pl.pd.concat([runs, failed, other]), host, 32)
        self.assertEqual(sorted(got['time_s']), sorted(want['time_s']))

    def test_e9_note_says_what_the_figure_shows(self):
        base = dict(host='new', denom='suicide', suicide_logs='old/logs', src='old', top=128,
                    markers=20, dropped=0, empty=[], failed=0)
        note = lambda **kw: self.pl.e9_note(**{**base, **kw})
        self.assertIn('old/logs', note())
        self.assertIn('Hollow markers: E6abl runs of host old at 128 threads', note())
        self.assertIn('Hollow markers: E6abl runs at 128 threads', note(src='new'))
        for text in (note(src='', markers=0), note(markers=0)):       # none in the CSVs / none drawn
            self.assertNotIn('Hollow markers', text)
            self.assertIn('no reference markers', text)
        self.assertNotIn('left out', note())
        self.assertIn('3 points without a suicide time left out', note(dropped=3))
        self.assertIn('yada', note(empty=['yada'], dropped=21))
        self.assertIn('2 failed runs left out', note(failed=2))
        self.assertNotIn('legacy', note(suicide_logs=None, denom='switch_lafpc_CI (cmax=1)'))

    def test_e9_figure_marks_the_reused_runs_and_keeps_a_panel_without_points(self):
        runs, sweep, control = self._e9()
        reused, _ = self.pl.e9_reused(runs, sweep['host'].iloc[0], 32)
        sp = self.pl.e9_speedups(sweep, reused, control)
        gone = (sp['tag'] == 'switch_rndpc_CI_cmax2') & (sp['bench'] == 'intruder') & (sp['threads'] == 16)
        sp = sp[(sp['bench'] != 'genome') & ~gone]
        fig = self.pl.e9_figure(sp, ['genome', 'intruder'], [16, 32], 'the control')
        try:
            genome, intruder = [ax for ax in fig.axes if ax.get_visible()]
            self.assertEqual([ax.get_title().split('\n')[0] for ax in (genome, intruder)],
                             ['genome', 'intruder'])
            marked = [l for l in intruder.lines if l.get_marker() not in ('None', '', None)]
            hollow = [l for l in marked if l.get_markerfacecolor() == 'white']
            self.assertEqual(len(hollow), len(self.pl.E9_REUSE_TAGS))
            self.assertTrue(all(list(l.get_xdata()) == [32] for l in hollow))
            swept = [l for l in marked if l not in hollow]
            self.assertEqual(len(swept), 3)
            # a missing thread count is a gap in the line, not a straight line across it
            self.assertEqual(sum(math.isnan(y) for l in swept for y in l.get_ydata()), 1)
            self.assertFalse([l for l in genome.lines if l.get_marker() not in ('None', '', None)])
            self.assertTrue(any('the control' in t.get_text() for t in genome.texts))
        finally:
            self.pl.plt.close(fig)

    def _e9_cli(self, name, edit, *args):
        d = os.path.join(self.tmp, name)
        if not os.path.isdir(d):
            os.makedirs(d)
            runs = self.pl.pd.read_csv(os.path.join(self.csv, 'runs.csv'))
            edit(runs).to_csv(os.path.join(d, 'runs.csv'), index=False)
        out = tempfile.mkdtemp(dir=self.tmp)
        p = subprocess.run([sys.executable, PLOTTER, d, '--fig', 'e9_cmax', '--out', out, *args],
                           capture_output=True, text=True)
        path = os.path.join(out, 'e9_cmax.csv')
        return p, self.pl.pd.read_csv(path) if os.path.isfile(path) else None

    def test_e9_cli_takes_the_reused_runs_from_another_host(self):
        pd = self.pl.pd

        def moved(runs):
            runs.loc[runs['exp'] == 'E9cmax', 'host'] = 'newhost'
            return runs

        def two_old_hosts(runs):
            fast = runs[runs['exp'] == 'E6abl'].copy()
            fast['host'], fast['time_s'] = 'third', fast['time_s'] / 2
            return pd.concat([moved(runs), fast])

        p, plain = self._e9_cli('e9_moved', moved)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(int(plain['reused'].sum()), 4)             # 2 tags x 2 benchmarks at 32
        p, filtered = self._e9_cli('e9_moved', moved, '--host', 'newhost')
        self.assertEqual(p.returncode, 0, p.stderr)                 # --host does not hide E6abl
        self.assertEqual(int(filtered['reused'].sum()), 4)
        p, table = self._e9_cli('e9_two', two_old_hosts)
        self.assertEqual((p.returncode, table is None), (2, True))
        self.assertIn('--reuse-host', p.stderr)
        p, table = self._e9_cli('e9_two', two_old_hosts, '--reuse-host', 'third')
        self.assertEqual(p.returncode, 0, p.stderr)
        key = ['bench', 'tag']
        slow = plain[plain['reused']].set_index(key)['median_s']
        fast = table[table['reused']].set_index(key)['median_s']
        for k in slow.index:
            self.assertAlmostEqual(fast[k], slow[k] / 2, places=5)

    def test_e9_cli_divides_by_the_legacy_suicide_times(self):
        d = os.path.join(self.tmp, 'legacy_cli')
        os.makedirs(d)
        for threads, times in ((16, (14.0, 14.2, 19.0)), (32, (16.0, 16.4, 30.0))):
            with open(os.path.join(d, f'suicide_{threads}.stm'), 'w') as f:
                for t in times:
                    f.write(f'Executing: ./intruder/intruder -a10 -l128 -n262144 -s1 -t {threads}\n'
                            f'Elapsed time    = {t:.6f} seconds\ncommitted:1, aborted:2 \n')
        p, table = self._e9_cli('e9_plain', lambda runs: runs, '--suicide-logs', d)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertFalse(table[table['bench'] == 'genome']['speedup'].notna().any())   # no legacy time
        t = table[table['bench'] == 'intruder'].set_index(['tag', 'threads'])
        for threads, suicide in ((16, 14.2), (32, 16.4)):            # medians of the legacy logs
            for tag in ('switch_lafpc_CI_cmax1', 'switch_lafpc_CI_cmax2'):
                self.assertAlmostEqual(t.loc[(tag, threads), 'speedup'],
                                       suicide / t.loc[(tag, threads), 'median_s'], places=4)
            self.assertAlmostEqual(t.loc[('switch_lafpc_CI_cmax1', threads), 'vs_cmax1'], 1.0)
            self.assertGreater(t.loc[('switch_lafpc_CI_cmax1', threads), 'speedup'], 1.5)

    def test_e9_note_of_the_real_figure_counts_what_it_left_out(self):
        # legacy suicide times for intruder only: genome loses its 6 swept points and its 2
        # reference markers, intruder keeps everything
        d = os.path.join(self.tmp, 'legacy_note')
        os.makedirs(d)
        for threads in (16, 32):
            with open(os.path.join(d, f'suicide_{threads}.stm'), 'w') as f:
                f.write(f'Executing: ./intruder/intruder -a10 -l128 -n262144 -s1 -t {threads}\n'
                        'Elapsed time    = 15.000000 seconds\ncommitted:1, aborted:2 \n')
        seen = []
        keep = self.pl.note
        self.pl.note = lambda fig, text: seen.append(text)
        try:
            self.pl.e9_cmax(self.pl.Data(self.csv, suicide_logs=d), tempfile.mkdtemp(dir=self.tmp))
        finally:
            self.pl.note = keep
        self.assertEqual(len(seen), 1)
        self.assertIn('8 points without a suicide time left out (every point of genome)', seen[0])
        self.assertIn('Hollow markers: E6abl runs at 32 threads', seen[0])
        self.assertIn(d, seen[0])

    def test_e9_legacy_suicide(self):
        d = os.path.join(self.tmp, 'legacy')
        os.makedirs(d)
        block = ('Executing: ./intruder/intruder -a10 -l128 -n262144 -s1 -t 16\n'
                 'Elapsed time    = {} seconds\ncommitted:1, aborted:2 \n')
        with open(os.path.join(d, 'suicide_16.stm'), 'w') as f:
            f.write(block.format('8.000000') + block.format('10.000000')
                    + 'Executing: ./intruder/intruder -a10 -l128 -n262144 -s1 -t 16\nSegmentation fault\n')
        with open(os.path.join(d, 'switch_laf_16.stm'), 'w') as f:
            f.write(block.format('1.000000'))
        leg = self.pl.legacy_suicide(d)
        self.assertEqual(sorted(leg['time_s']), [8.0, 10.0])
        self.assertEqual(set(zip(leg['bench'], leg['threads'])), {('intruder', 16)})
        with self.assertRaisesRegex(self.pl.NoData, 'nothing_here'):
            self.pl.legacy_suicide(os.path.join(self.tmp, 'nothing_here'))

    def test_e9_cli(self):
        out = os.path.join(self.tmp, 'fig_e9')
        run = lambda *a: subprocess.run([sys.executable, PLOTTER, self.csv, '--fig', 'e9_cmax',
                                         '--out', out, *a], capture_output=True, text=True)
        p = run()
        self.assertEqual(p.returncode, 0, p.stderr)
        table = self.pl.pd.read_csv(os.path.join(out, 'e9_cmax.csv'))
        self.assertEqual(list(table.columns), ['bench', 'threads', 'tag', 'n', 'median_s', 'speedup',
                                               'vs_cmax1', 'reused'])
        self.assertEqual(set(table['threads']), {16, 32})
        p = run('--threads', '16')
        self.assertEqual(p.returncode, 2)
        self.assertIn('several thread counts', p.stderr)
        self.assertIn('do not pass --threads', p.stderr)
        one = lambda runs: runs[(runs['exp'] != 'E9cmax') | (runs['threads'] == 32)]
        p, _ = self._e9_cli('e9_one_count', one)                    # --threads is not the cause
        self.assertEqual(p.returncode, 2)
        self.assertIn('several thread counts', p.stderr)
        self.assertNotIn('--threads', p.stderr)
        none_ok = lambda runs: runs.assign(ok=runs['ok'] & (runs['exp'] != 'E9cmax'))
        p, _ = self._e9_cli('e9_none_ok', none_ok)
        self.assertEqual(p.returncode, 2)
        self.assertIn('no complete E9cmax run', p.stderr)
        self.assertNotIn('--threads', p.stderr)
        p = run('--suicide-logs', os.path.join(self.tmp, 'nothing_here'))
        self.assertEqual(p.returncode, 2)
        self.assertIn('nothing_here', p.stderr)

    def test_e8_table_uses_meta_default(self):
        out = os.path.join(self.tmp, 'e8')
        with contextlib.redirect_stdout(io.StringIO()):
            self.pl.main([self.csv, '--fig', 'e8_main_table', '--out', out])
        rows = read_csv(os.path.join(out, 'e8_main_table.csv'))
        self.assertEqual({r['default'] for r in rows}, {'switch_lafb_CI'})
        g = next(r for r in rows if r['bench'] == 'genome' and r['config'] == 'shrink')
        self.assertEqual((g['n_ok'], g['n_failed']), ('1', '1'))
        self.assertAlmostEqual(float(g['mean_s']), 1.07)
        self.assertAlmostEqual(float(g['speedup']), 1.07 / 1.03, places=4)
        with open(os.path.join(out, 'e8_main_table.tex')) as f:
            tex = f.read()
        self.assertIn('switch\\_lafb\\_CI', tex)
        self.assertIn('Geomean', tex)
        self.assertIn('Failed runs', tex)

    def test_e8_rejected_block_is_not_a_failed_run(self):
        # Final review I1: the fixture's rejected/switch_lafb_CI_32.stm (a POLICY=2 block, a
        # build/provenance event) must not count as a runtime failure of switch_lafb_CI, but the
        # table must still report it.
        out = os.path.join(self.tmp, 'e8_rej')
        with contextlib.redirect_stdout(io.StringIO()):
            self.pl.main([self.csv, '--fig', 'e8_main_table', '--out', out])
        rows = read_csv(os.path.join(out, 'e8_main_table.csv'))
        intr = next(r for r in rows if r['bench'] == 'intruder' and r['config'] == 'switch_lafb_CI')
        self.assertEqual((intr['n_failed'], intr['n_rejected']), ('0', '1'))
        geo = next(r for r in rows if r['bench'] == 'GEOMEAN' and r['config'] == 'switch_lafb_CI')
        self.assertEqual((geo['n_failed'], geo['n_rejected']), ('0', '1'))
        polka = next(r for r in rows if r['bench'] == 'yada' and r['config'] == 'polka')
        self.assertEqual((polka['n_failed'], polka['n_rejected']), ('1', '0'))   # a real timeout
        with open(os.path.join(out, 'e8_main_table.tex')) as f:
            tex = f.read()
        failed = next(l for l in tex.splitlines() if l.strip().startswith('Failed runs'))
        self.assertTrue(failed.rstrip().rstrip('\\').rstrip().endswith('0/' + geo['n_ok']), failed)
        rejected = next(l for l in tex.splitlines() if l.strip().startswith('Rejected (CONFIG mismatch)'))
        self.assertTrue(rejected.rstrip().rstrip('\\').rstrip().endswith('& 1'), rejected)
        intr_line = next(l for l in tex.splitlines() if l.strip().startswith('intruder &'))
        self.assertNotIn('dagger', intr_line)

    def test_failed_counts_leave_out_config_mismatch(self):
        import pandas as pd
        runs = pd.DataFrame({'tag': ['a', 'a', 'a', 'b'], 'bench': ['x'] * 4,
                             'ok': [False, False, True, False],
                             'fail_reason': ['crash', 'config_mismatch', float('nan'), 'config_mismatch']})
        self.assertEqual(self.pl.failed_counts(runs), {('a', 'x'): 1})
        self.assertEqual(self.pl.rejected_counts(runs), {('a', 'x'): 1, ('b', 'x'): 1})

    def test_settle_label_counts_runs_that_never_settle(self):
        # Final review 2, C-1: settle_s is NaN for a run that never settles. A median that skips
        # NaN must not be printed as if every run had settled.
        nan = float('nan')
        self.assertEqual(self.pl.settle_label([7.28, nan, nan]), '1/3 settle,\nmedian 7.3 s')
        self.assertEqual(self.pl.settle_label([nan, 61.4, 70.0]), '2/3 settle,\nmedian 65.7 s')
        self.assertEqual(self.pl.settle_label([nan, nan]), 'settles:\nnever (0/2)')
        self.assertEqual(self.pl.settle_label([1.0, 3.0, 2.0]), 'settles at\n2.0 s (3/3)')
        self.assertEqual(self.pl.settle_label([]), '')

    def test_e7_figure_says_how_many_long_runs_settle(self):
        # C-1 on the figure itself: intruder_long with one of three complete MCATS runs settling.
        import pandas as pd
        from unittest import mock
        d = os.path.join(self.tmp, 'e7_settle')
        shutil.copytree(self.csv, d)
        runs = pd.read_csv(os.path.join(d, 'runs.csv'))
        long_mcats = runs[(runs['exp'] == 'E7') & (runs['tag'] == 'mcats') & (runs['bench'] == 'intruder_long')]
        self.assertEqual(len(long_mcats), 1)
        extra = pd.concat([long_mcats, long_mcats])
        extra['run_id'] = [long_mcats['run_id'].iloc[0] + s for s in ('x', 'y')]
        extra['settle_s'] = float('nan')
        runs.loc[long_mcats.index, 'settle_s'] = 7.28
        pd.concat([runs, extra]).to_csv(os.path.join(d, 'runs.csv'), index=False)
        figs = []
        with mock.patch.object(self.pl, 'save', lambda fig, out, name: figs.append(fig) or []):
            self.pl.e7_mcats(self.pl.Data(d), os.path.join(d, 'fig'))
        texts = [t.get_text() for ax in figs[0].axes for t in ax.texts]
        self.assertIn('1/3 settle,\nmedian 7.3 s', texts)
        self.assertFalse([t for t in texts if t.startswith('settles at')], texts)

    def test_untuned_counts(self):
        import pandas as pd
        nan = float('nan')
        runs = pd.DataFrame({
            'tag': ['mcats'] * 6 + ['suicide'],
            'bench': ['labyrinth'] * 3 + ['intruder'] * 3 + ['intruder'],
            'threads': [16, 16, 8, 16, 16, 16, 16],
            'ok': [True, True, True, True, False, True, True],
            'tuning_cycles': [0, 0, 9, 0, 0, 40, nan]})
        self.assertEqual(self.pl.untuned_counts(runs),
                         {('labyrinth', 16): (2, 2), ('labyrinth', 8): (0, 1), ('intruder', 16): (1, 2)})
        self.assertEqual(self.pl.untuned_counts(runs.drop(columns='tuning_cycles')), {})   # an older runs.csv

    def test_e7_figure_marks_thread_counts_where_mcats_never_tuned(self):
        # Final review 2, I-1: a point where no complete run finished a tuning cycle is a static
        # admission limit, not adaptive MCATS, and the sweep must show which points those are.
        import pandas as pd
        from unittest import mock
        d = os.path.join(self.tmp, 'e7_untuned')
        shutil.copytree(self.csv, d)
        runs = pd.read_csv(os.path.join(d, 'runs.csv'))
        sweep = (runs['exp'] == 'E7') & (runs['tag'] == 'mcats') & (runs['bench'] == 'intruder')
        self.assertEqual(sorted(runs[sweep]['threads']), [1, 2, 32])
        runs.loc[sweep & (runs['threads'] == 1), 'tuning_cycles'] = 0           # never tuned
        runs.loc[sweep & (runs['threads'] == 2), 'tuning_cycles'] = 0           # one of two tuned
        extra = runs[sweep & (runs['threads'] == 2)].copy()
        extra['run_id'] = extra['run_id'] + 'x'
        extra['tuning_cycles'] = 5
        pd.concat([runs, extra]).to_csv(os.path.join(d, 'runs.csv'), index=False)
        figs = []
        with mock.patch.object(self.pl, 'save', lambda fig, out, name: figs.append(fig) or []):
            self.pl.e7_mcats(self.pl.Data(d), os.path.join(d, 'fig'))
        ax = next(a for a in figs[0].axes if a.get_title() == 'intruder')
        hollow = [l for l in ax.lines if l.get_gid() == 'mcats-untuned']
        self.assertEqual(len(hollow), 1)
        self.assertEqual(list(hollow[0].get_xdata()), [1])
        self.assertIn('1/2 untuned', [t.get_text() for t in ax.texts])
        other = next(a for a in figs[0].axes if a.get_title() == 'yada')
        self.assertFalse([l for l in other.lines if l.get_gid() == 'mcats-untuned'])

    def test_e7_figure_survives_a_benchmark_without_a_complete_mcats_run(self):
        # A sweep panel with no complete run (every block rejected or failed, as the local bayes and
        # labyrinth blocks are after R30) has nothing to put on its log axis; the figure must still
        # be written, with the failures counted on that panel.
        import pandas as pd
        d = os.path.join(self.tmp, 'e7_empty_panel')
        shutil.copytree(self.csv, d)
        runs = pd.read_csv(os.path.join(d, 'runs.csv'))
        yada = (runs['exp'] == 'E7') & (runs['tag'] == 'mcats') & (runs['bench'] == 'yada')
        self.assertEqual(int(yada.sum()), 3)
        runs.loc[yada, 'ok'] = False
        runs.loc[yada, 'fail_reason'] = 'crash'
        runs.loc[yada, 'time_s'] = float('nan')
        runs.to_csv(os.path.join(d, 'runs.csv'), index=False)
        out = os.path.join(d, 'fig')
        p = subprocess.run([sys.executable, PLOTTER, d, '--fig', 'e7_mcats', '--out', out],
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr[-600:])
        self.assertTrue(os.path.getsize(os.path.join(out, 'e7_mcats.pdf')) > 0)
        from unittest import mock
        figs = []
        with mock.patch.object(self.pl, 'save', lambda fig, out, name: figs.append(fig) or []):
            self.pl.e7_mcats(self.pl.Data(d), out)
        ax = next(a for a in figs[0].axes if a.get_title() == 'yada')
        self.assertEqual([t.get_text() for t in ax.texts], ['no complete run\n(3 failed, 0 rejected)'])

    def test_mixed_thread_counts_need_a_choice(self):
        import pandas as pd
        mixed = os.path.join(self.tmp, 'mixed')
        shutil.copytree(self.csv, mixed)
        runs = pd.read_csv(os.path.join(mixed, 'runs.csv'))
        extra = runs[runs['exp'] == 'E6abl'].copy()
        extra['threads'] = 16
        extra['run_id'] = extra['run_id'] + 'x'
        pd.concat([runs, extra]).to_csv(os.path.join(mixed, 'runs.csv'), index=False)
        out = os.path.join(mixed, 'fig')
        p = subprocess.run([sys.executable, PLOTTER, mixed, '--fig', 'e6_ablation', '--out', out],
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 2)
        self.assertIn('several thread counts', p.stderr)
        p = subprocess.run([sys.executable, PLOTTER, mixed, '--fig', 'e6_ablation', '--out', out, '--threads', '16'],
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)

    def test_missing_csv_is_an_error(self):
        empty = os.path.join(self.tmp, 'empty')
        os.makedirs(empty, exist_ok=True)
        p = subprocess.run([sys.executable, PLOTTER, empty, '--fig', 'e1_policies', '--out', empty],
                           capture_output=True, text=True)
        self.assertNotEqual(p.returncode, 0)


if __name__ == '__main__':
    unittest.main()
