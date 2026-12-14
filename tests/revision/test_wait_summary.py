"""scripts/revision/wait_summary.py: the lafpcw wait-timing comparison from simulation.py logs."""
import contextlib
import csv
import io
import os
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import simulation_function as sf  # noqa: E402
from scripts.revision import experiments as ex  # noqa: E402
from scripts.revision import revlib  # noqa: E402
from scripts.revision import wait_summary as ws  # noqa: E402

SWDBG = 'SWITCH_STM_DEBUG_STATS'
# One line per benchmark that its tables/generate_csv.TIME_PATTERNS entry matches.
TIME_LINE = {'yada': 'Elapsed time = {:.6f}', 'intruder': 'Elapsed time = {:.6f}',
             'labyrinth': 'Elapsed time = {:.6f}', 'kmeans_low': 'Time: {:.6f}',
             'kmeans_high': 'Time: {:.6f}', 'bayes': 'Learn time = {:.6f}',
             'vacation_low': 'Time = {:.6f}', 'vacation_high': 'Time = {:.6f}',
             'genome': 'Time = {:.6f}', 'ssca2': 'Time taken for all is {:.6f}'}
BASE = {'suicide': 2.0, 'switch_laf': 1.5, 'switch_lafpc': 1.0, 'switch_lafpcn': 1.02,
        'switch_lafpcw': 0.90}


def cfg_line(label, extra=(), cmax=2):
    return 'CONFIG: ' + ' '.join(f'{k}={v}' for k, v in revlib.expected_config(label, cmax, list(extra)).items())


def log_path(d, label, threads=16, cmax=2, extra=()):
    name = sf.log_label(label, cmax if label.startswith('switch_') else None, list(extra))
    return os.path.join(d, f'{name}_{threads}.stm')


def write_log(d, label, times, threads=16, cmax=2, extra=(), cfg_label=None, cfg_cmax=None, swdbg=None,
              aborts=None):
    """times: {bench: [seconds or None]}; None makes a block without a time line (a failed run).
    swdbg: {bench: SWDBG record text} appended to that benchmark's blocks.
    aborts: {bench: [abort count per run]}, written as the benchmark's statistics line."""
    path = log_path(d, label, threads, cmax, extra)
    cfg = cfg_line(cfg_label or label, extra, cfg_cmax or cmax)
    with open(path, 'w') as f:
        n = max(len(v) for v in times.values())
        for k in range(n):                       # one repetition after the other, as run_tests appends
            for bench, ts in times.items():
                if k >= len(ts):
                    continue
                f.write(f'Executing: {sf.BENCHMARK_MAP[bench]} {threads}\n')
                if ts[k] is None:
                    f.write('Timeout occurred after 600 seconds.\n')
                    continue
                f.write(cfg + '\n' + TIME_LINE[bench].format(ts[k]) + '\n')
                if swdbg and bench in swdbg:
                    f.write(swdbg[bench] + '\n')
                if aborts and bench in aborts:
                    f.write(f'committed:10, aborted:{aborts[bench][k]} \n')
    return path


def uniform(t, n=3):
    return {b: [t] * n for b in ex.STAMP10}


class WaitSummaryTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.d = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()

    def write_all(self, **override):
        """The five timing logs, three runs each at BASE's time; override: label -> times dict."""
        for label, t in BASE.items():
            write_log(self.d, label, override.get(label, uniform(t)))

    def run_main(self, *args):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            rc = ws.main([self.d, *args])
        return rc, buf.getvalue()

    def geomeans(self, out, label):
        """(all 10, without bayes) from the label's 'geomean' line."""
        line = next(l for l in out.splitlines() if l.startswith('geomean') and l.split()[1] == label)
        return float(line.split()[2]), float(line.split()[3])

    def test_ratios_and_noise_verdict(self):
        self.write_all()
        rc, out = self.run_main()
        self.assertEqual(rc, 0, out)
        self.assertRegex(out, r'switch_lafpc\s+1\.111\d*\s+faster')       # 1.0 / 0.9
        self.assertRegex(out, r'switch_lafpcn\s+1\.133\d*\s+faster')      # 1.02 / 0.9
        self.assertRegex(out, r'suicide\s+2\.222\d*\s+faster')
        write_log(self.d, 'switch_lafpcw', uniform(0.99))
        rc, out = self.run_main()
        self.assertRegex(out, r'switch_lafpc\s+1\.010\d*\s+noise')        # inside the 3% band
        self.assertRegex(out, r'switch_lafpcn\s+1\.030\d*\s+faster')      # 1.0303: just outside it
        write_log(self.d, 'switch_lafpcw', uniform(1.25))
        rc, out = self.run_main()
        self.assertRegex(out, r'switch_lafpc\s+0\.800\d*\s+slower')

    def test_median_not_mean(self):
        t = uniform(1.0)
        t['intruder'] = [1.0, 1.0, 9.0]
        self.write_all(switch_lafpcw=t)
        rc, out = self.run_main()
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.geomeans(out, 'switch_lafpcw'), (1.0, 1.0))

    def test_without_bayes_geomean(self):
        t = uniform(1.0)
        t['bayes'] = [4.0] * 3
        self.write_all(switch_lafpcw=t)
        rc, out = self.run_main()
        g_all, g_nobayes = self.geomeans(out, 'switch_lafpcw')
        self.assertAlmostEqual(g_all, 4 ** 0.1, places=3)
        self.assertEqual(g_nobayes, 1.0)

    def test_failed_run_counts_as_timeout(self):
        t = uniform(1.0)
        t['yada'] = [None, None, 1.0]
        self.write_all(switch_lafpcw=t)
        rc, out = self.run_main()
        self.assertEqual(rc, 0, out)
        self.assertIn('switch_lafpcw yada: 2 failed', out)
        self.assertAlmostEqual(self.geomeans(out, 'switch_lafpcw')[0], 600 ** 0.1, places=3)   # median 600 s
        with open(os.path.join(self.d, 'wait_runs.csv'), newline='') as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(len(rows), 5 * 10 * 3)
        bad = [r for r in rows if r['ok'] == 'False']
        self.assertEqual([(r['label'], r['bench'], r['time_s']) for r in bad],
                         [('switch_lafpcw', 'yada', '')] * 2)

    def test_config_mismatch_is_refused(self):
        self.write_all()
        p = write_log(self.d, 'switch_lafpcw', uniform(0.9), cfg_label='switch_lafpc')   # a POLICY=5 build
        rc, out = self.run_main()
        self.assertEqual(rc, 1)
        self.assertIn(os.path.basename(p), out)
        self.assertIn('POLICY', out)
        self.assertNotIn('geomean', out)
        write_log(self.d, 'switch_lafpcw', uniform(0.9), cfg_cmax=5)                      # cmax not set to 2
        rc, out = self.run_main()
        self.assertEqual(rc, 1)
        self.assertIn('CMAX', out)
        self.assertNotIn('geomean', out)

    def test_unequal_run_counts_are_refused(self):
        self.write_all(switch_lafpcw=uniform(0.9, n=2))       # the campaign stopped inside a round
        rc, out = self.run_main()
        self.assertEqual(rc, 1)
        self.assertRegex(out, r'switch_lafpcw\D+2\b')
        self.assertRegex(out, r'switch_lafpc\D+3\b')
        self.assertNotIn('geomean', out)

    def test_missing_log_is_refused(self):
        self.write_all()
        os.remove(log_path(self.d, 'suicide'))
        rc, out = self.run_main()
        self.assertEqual(rc, 1)
        self.assertIn('suicide_16.stm', out)

    def test_swdbg_rate_and_separation(self):
        self.write_all()
        _, plain = self.run_main()
        rec = ('SWDBG resumes=40,60 unswitchable_excl=0 max_bypass=7 destroyed_unfinished=0 '
               'prechecks=200 precheck_hits=50 fallbacks=25')
        write_log(self.d, 'switch_lafpcw', uniform(99.0), extra=[SWDBG], swdbg={'intruder': rec})
        rc, out = self.run_main()
        self.assertEqual(rc, 0, out)
        self.assertTrue(out.startswith(plain))                # the instrumented runs are not timing runs
        # per run 100 decisions and 25 fallbacks; rates 75/300 and 150/600
        self.assertRegex(out, r'switch_lafpcw\s+intruder\s+100\s+25\s+0\.250\d*\s+0\.250\d*\s+3\b')
        write_log(self.d, 'switch_lafpcw', uniform(99.0), extra=[SWDBG], cfg_label='switch_lafpc',
                  swdbg={'intruder': rec})
        rc, out = self.run_main()
        self.assertEqual(rc, 1)                                # a SWDBG log of the wrong build

    def test_swdbg_benchmark_without_decisions_is_listed(self):
        # under a thread barrier the switcher never decides (ssca2): the row stays, without rates
        self.write_all()
        rec = ('SWDBG resumes=0,0 unswitchable_excl=0 max_bypass=0 destroyed_unfinished=0 '
               'prechecks=0 precheck_hits=0 fallbacks=0')
        write_log(self.d, 'switch_lafpcw', uniform(99.0), extra=[SWDBG], swdbg={'ssca2': rec})
        rc, out = self.run_main()
        self.assertEqual(rc, 0, out)
        self.assertRegex(out, r'switch_lafpcw\s+ssca2\s+0\s+0\s+-\s+-\s+3\b')

    def test_median_aborts(self):
        # the wait's effect shows in the aborts: median per configuration, failed runs left out
        for label, t in BASE.items():
            if label != 'switch_lafpcw':
                write_log(self.d, label, uniform(t), aborts={'intruder': [5, 700, 20]})
        write_log(self.d, 'switch_lafpcw', {**uniform(0.9), 'intruder': [0.9, None, 0.9]},
                  aborts={'intruder': [100, None, 300]})
        rc, out = self.run_main()
        self.assertEqual(rc, 0, out)
        row = next(l for l in out.splitlines() if l.split()[:2] == ['aborts', 'intruder']).split()
        self.assertEqual(row[2:], ['20', '20', '20', '20', '200'])     # LABELS order; lafpcw: 100, 300


if __name__ == '__main__':
    unittest.main()
