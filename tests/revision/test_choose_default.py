"""scripts/revision/choose_default.py: NEW_DEFAULT from the local E1 runs.csv."""
import contextlib
import csv
import io
import os
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from scripts.revision import choose_default as cd  # noqa: E402
from scripts.revision import experiments as ex  # noqa: E402

COLS = ['exp', 'tag', 'bench', 'time_s', 'ok', 'fail_reason']


def write(path, rows):
    with open(path, 'w', newline='') as f:
        w = csv.DictWriter(f, fieldnames=COLS)
        w.writeheader()
        for r in rows:
            w.writerow(dict(zip(COLS, r)))


def e1(tag, t, fail_bench=None):
    rows = []
    for b in ex.STAMP10:
        for k in range(3):
            if b == fail_bench and k == 0:
                rows.append(('E1', tag, b, '', 'False', 'crash'))
            else:
                rows.append(('E1', tag, b, str(t), 'True', ''))
    return rows


class ChooseDefaultTest(unittest.TestCase):
    def run_main(self, rows):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, 'runs.csv')
            write(p, rows)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
                rc = cd.main([p])
            return rc, buf.getvalue()

    def test_lower_geomean_wins(self):
        rc, out = self.run_main(e1('switch_lafpc_CI', 1.0) + e1('switch_lafb_CI', 0.9))
        self.assertEqual(rc, 0)
        self.assertIn('NEW_DEFAULT = switch_lafb_CI', out)

    def test_failed_run_counts_as_timeout(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, 'runs.csv')
            write(p, e1('switch_lafpc_CI', 1.0, fail_bench='yada'))
            times, fails = cd.load(p)
        self.assertIn(cd.TIMEOUT_S, times['switch_lafpc_CI']['yada'])
        self.assertEqual(fails['switch_lafpc_CI']['yada'], ['crash'])

    def test_failures_can_decide(self):
        # lafb is faster per run but fails twice on one benchmark: the median there is 600 s
        rows = e1('switch_lafpc_CI', 1.0) + [r for r in e1('switch_lafb_CI', 0.95)
                                              if not (r[2] == 'bayes' and r[3] == '0.95')]
        rows += [('E1', 'switch_lafb_CI', 'bayes', '', 'False', 'timeout')] * 2 + \
                [('E1', 'switch_lafb_CI', 'bayes', '0.95', 'True', '')]
        rc, out = self.run_main(rows)
        self.assertIn('NEW_DEFAULT = switch_lafpc_CI', out)

    def test_missing_candidate(self):
        rc, _ = self.run_main(e1('switch_lafpc_CI', 1.0))
        self.assertEqual(rc, 2)

    def run_cands(self, rows, cands):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, 'runs.csv')
            write(p, rows)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
                rc = cd.main([p, '--candidates', cands])
            return rc, buf.getvalue()

    def test_missing_benchmark_is_undecided(self):
        # final review m3: lafpc has no bayes/yada runs, so its geomean is NaN. It used to win
        # min() when listed first (NaN compares false both ways).
        rows = [r for r in e1('switch_lafpc_CI', 0.5) if r[2] not in ('bayes', 'yada')] + e1('switch_lafb_CI', 1.0)
        rc, out = self.run_cands(rows, 'switch_lafpc_CI switch_lafb_CI')
        self.assertNotEqual(rc, 0)
        self.assertIn('NEW_DEFAULT undecided', out)
        self.assertIn('switch_lafpc_CI', out.split('NEW_DEFAULT undecided', 1)[1])
        self.assertIn("['yada', 'bayes']", out.split('NEW_DEFAULT undecided', 1)[1])   # STAMP10 order
        self.assertNotIn('NEW_DEFAULT = ', out)
        ranked = out.split('NEW_DEFAULT candidates', 1)[1]
        self.assertLess(ranked.index('switch_lafb_CI'), ranked.index('switch_lafpc_CI'))   # NaN last

    def test_ranking_puts_nan_last(self):
        nan = float('nan')
        res = [(nan, 'a', {}, ['x']), (2.0, 'b', {}, []), (1.0, 'c', {}, [])]
        self.assertEqual([r[1] for r in cd.ranked(res)], ['c', 'b', 'a'])

    def test_exact_tie_ranks_by_label(self):
        rows = e1('switch_lafpc_CI', 1.0) + e1('switch_lafb_CI', 1.0)
        rc, out = self.run_cands(rows, 'switch_lafpc_CI switch_lafb_CI')
        self.assertEqual(rc, 0)
        self.assertIn('NEW_DEFAULT = switch_lafb_CI', out)       # (geomean, label): lafb < lafpc
        self.assertIn('tie', out)
        rc, out = self.run_cands(rows, 'switch_lafpc_CI switch_lafpc_CI')   # duplicates: no TypeError
        self.assertEqual(rc, 0)
        self.assertIn('NEW_DEFAULT = switch_lafpc_CI', out)


if __name__ == '__main__':
    unittest.main()
