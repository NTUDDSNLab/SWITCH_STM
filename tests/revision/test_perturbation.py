"""scripts/revision/perturbation.py: the §8.7 analysis (no builds, no runs)."""
import os
import sys
import unittest

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from scripts.revision import perturbation as pt  # noqa: E402

BENCHES = ['a', 'b', 'c']


def recs(variant, times, ok=True):
    """One record per (bench, rep); times: {bench: [t, ...]}."""
    out = []
    for b, ts in times.items():
        for i, t in enumerate(ts):
            out.append({'variant': variant, 'bench': b, 'rep': i, 'ok': ok, 'time_s': t, 'wall_s': t})
    return out


class PerturbationTest(unittest.TestCase):
    def setUp(self):
        self.vlist = pt.variants(['suicide'], with_mp=True)    # no MP variant for non-switch labels

    def test_variants(self):
        self.assertEqual([v[0] for v in self.vlist], ['suicide+none', 'suicide+LAT', 'suicide+TS'])
        names = [v[0] for v in pt.variants(['switch_laf_CI'])]
        self.assertIn('switch_laf_CI+MP', names)

    def test_geomean_of_median_ratios(self):
        r = recs('suicide+none', {b: [1.0, 1.0, 5.0] for b in BENCHES})       # median 1.0
        r += recs('suicide+LAT', {'a': [1.02] * 3, 'b': [1.02] * 3, 'c': [1.02] * 3})
        r += recs('suicide+TS', {'a': [1.10] * 3, 'b': [1.0] * 3, 'c': [1.0] * 3})
        _, summary = pt.analyze(r, self.vlist, BENCHES)
        s = {x['flag']: x for x in summary}
        self.assertAlmostEqual(s['LAT']['geomean_ratio'], 1.02, places=9)
        self.assertEqual(s['LAT']['verdict'], 'PASS')
        self.assertAlmostEqual(s['TS']['geomean_ratio'], 1.1 ** (1 / 3), places=9)
        self.assertEqual(s['TS']['verdict'], 'FAIL')                          # +3.2% > 3%

    def test_missing_benchmark_fails(self):
        r = recs('suicide+none', {b: [1.0] for b in BENCHES})
        r += recs('suicide+LAT', {'a': [1.0], 'b': [1.0]})                    # c missing
        r += recs('suicide+TS', {b: [1.0] for b in BENCHES})
        r += recs('suicide+TS', {'c': [9.0]}, ok=False)                       # failed runs ignored
        _, summary = pt.analyze(r, self.vlist, BENCHES)
        s = {x['flag']: x for x in summary}
        self.assertEqual(s['LAT']['verdict'], 'FAIL')
        self.assertIn('not evaluated for c', s['LAT']['note'])
        self.assertEqual(s['TS']['verdict'], 'PASS')

    def test_mp_is_informational(self):
        vl = pt.variants(['switch_laf_CI'])
        r = []
        for v in vl:
            r += recs(v[0], {b: [2.0 if v[3] == 'MP' else 1.0] for b in BENCHES})
        _, summary = pt.analyze(r, vl, BENCHES)
        self.assertEqual({x['flag']: x['verdict'] for x in summary}['MP'], 'INFO')

    def test_rotation(self):
        self.assertEqual(pt.rotated([1, 2, 3], 4), [2, 3, 1])


if __name__ == '__main__':
    unittest.main()
