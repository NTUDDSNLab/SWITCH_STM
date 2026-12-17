"""The SWCOST record (SWITCH_STM_COST_PROFILE): revlib's parser and ns conversion, and
scripts/revision/swcost_check.py (no builds, no runs)."""
import os
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from scripts.revision import experiments as ex  # noqa: E402
from scripts.revision import m4_probe, revlib, swcost_check as sc  # noqa: E402

LINE = ('SWCOST yields=1010 n=1000 big=4 n_diff=250 ctx_ticks=100000 wait_ticks=60000 '
        'decide_ticks=200000 pre_ticks=90000 pre_n=1500 stamp_ticks=20 tsc_khz=2000000')
SW = revlib.parse_swcost(LINE)


class ParseTest(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(SW['yields'], 1010)
        self.assertEqual(SW['tsc_khz'], 2000000)
        self.assertEqual(sorted(SW), sorted(revlib.SWCOST_KEYS))

    def test_parse_mid_line(self):
        # the record is printed at exit and may follow output that has no newline
        self.assertEqual(revlib.parse_swcost('Time = 1.0\ndone. ' + LINE + '\n'), SW)

    def test_parse_absent_or_incomplete(self):
        self.assertIsNone(revlib.parse_swcost('Time = 1.0\n'))
        self.assertIsNone(revlib.parse_swcost('SWCOST yields=3 n=3\n'))


class NsTest(unittest.TestCase):
    def test_hand_computed(self):                     # 2 GHz: one tick is 0.5 ns
        ns = revlib.swcost_ns(SW)
        self.assertAlmostEqual(ns['ctx'], 30.0)       # (100000 - 2*20*1000) / 1000 * 0.5
        self.assertAlmostEqual(ns['wait'], 20.0)      # (60000 - 20*1000) / 1000 * 0.5
        self.assertAlmostEqual(ns['pre'], 30.0)       # (90000 - 20*1500) / 1000 * 0.5
        self.assertAlmostEqual(ns['rest'], 30.0)      # (200000 - 90000 - 20*1000 - 20*1500) / 1000 * 0.5
        self.assertAlmostEqual(ns['total'], 110.0)

    def test_no_timed_switches(self):
        self.assertIsNone(revlib.swcost_ns(dict(SW, n=0)))
        self.assertIsNone(revlib.swcost_ns(dict(SW, tsc_khz=0)))
        self.assertIsNone(revlib.swcost_ns(None))

    def test_negative_is_not_clamped(self):
        self.assertAlmostEqual(revlib.swcost_ns(dict(SW, wait_ticks=10000))['wait'], -5.0)


MB = {('m1', 'aco_private_stack', 1): 30.0, ('m1', 'rand_call', 0): 20.0, ('m3', 'check_hot', 64): 30.0}


def rec(cmax, rw=128, aborted=1000, **over):
    sw = dict(SW, yields=1000, n=1000, big=0, n_diff=0, pre_n=1000, pre_ticks=80000,
              decide_ticks=180000)                    # pre 30 ns, rest 30 ns
    sw.update(over)
    return {'ok': True, 'variant': f'switch_lafpc_CI:{cmax}+SWC', 'cmax': cmax, 'rw': rw, 'F': 3,
            'extra': [ex.SWC], 'aborted': aborted, 'swcost': sw}


class CheckTest(unittest.TestCase):
    def test_good(self):
        self.assertEqual(sc.problems([rec(1), rec(2, yields=1001, aborted=1001, n_diff=400)], MB), [])

    def test_counts(self):
        self.assertEqual(len(sc.problems([rec(1, aborted=999)], MB)), 1)           # yields != aborted
        self.assertEqual(len(sc.problems([rec(1, n=990)], MB)), 2)                 # n+big != yields, pre_n != n
        self.assertEqual(len(sc.problems([rec(1, n_diff=1)], MB)), 1)
        self.assertEqual(len(sc.problems([rec(2, n_diff=0)], MB)), 1)
        self.assertEqual(len(sc.problems([rec(2, yields=1002, aborted=1002, n_diff=5)], MB)), 1)   # 2 dropped

    def test_times(self):
        slow = dict(MB)
        slow[('m1', 'aco_private_stack', 1)] = 10.0                                # measured 30, reference 10
        self.assertEqual(len(sc.problems([rec(1)], slow)), 1)
        m1_only = {k: v for k, v in MB.items() if k[0] == 'm1'}
        self.assertEqual(sc.problems([rec(1, rw=8)], m1_only), [])                 # rw 8: precheck not compared
        self.assertEqual(len(sc.problems([rec(1)], m1_only)), 1)                   # rw 128: reference missing

    def test_nothing_to_check(self):
        self.assertEqual(len(sc.problems([], MB)), 1)
        self.assertEqual(len(sc.problems([dict(rec(1), swcost=None)], MB)), 1)
        self.assertEqual(len(sc.problems([dict(rec(1), extra=[])], MB)), 1)        # not an SWC run

    def test_probe_variant(self):
        self.assertEqual(m4_probe.parse_variant('switch_lafpc_CI:2+SWC'), ('switch_lafpc_CI', 2, (ex.SWC,)))

    def test_probe_variant_fc(self):
        self.assertEqual(m4_probe.parse_variant('switch_lafpc_CI:2+SWC+FC'),
                         ('switch_lafpc_CI', 2, (ex.SWC, ex.FC)))

    def test_times_fc(self):
        # a full-context run is compared with the full-context round trip, not the plain one
        fc = dict(rec(1), variant='switch_lafpc_CI:1+SWC+FC', extra=[ex.SWC, ex.FC])
        mb = dict(MB)
        mb[('m1', 'aco_private_stack', 1)] = 5.0                                   # measured 30
        mb[('m1', 'aco_private_stack_fc', 1)] = 30.0
        self.assertEqual(sc.problems([fc], mb), [])
        del mb[('m1', 'aco_private_stack_fc', 1)]
        probs = sc.problems([fc], mb)
        self.assertEqual(len(probs), 1)
        self.assertIn('aco_private_stack_fc', probs[0])

    def test_load_mb(self):
        with tempfile.NamedTemporaryFile('w', suffix='.csv', delete=False) as f:
            f.write('MB,m1,rand_call,0,9.342,0.002,18.65\nMB,m3,check_hot,64,41.5,0.3,82.9\n')
        try:
            mb = sc.load_mb(f.name)
        finally:
            os.unlink(f.name)
        self.assertEqual(mb, {('m1', 'rand_call', 0): 9.342, ('m3', 'check_hot', 64): 41.5})

    def test_missing_reference_file(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(sc.main(['swcost_check.py', d, '--mb', os.path.join(d, 'none.csv')]), 2)


if __name__ == '__main__':
    unittest.main()
