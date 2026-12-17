"""scripts/revision/perturbation.py: the §8.7 analysis (no builds, no runs)."""
import os
import shutil
import statistics
import sys
import tempfile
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


SW = {'yields': 1010, 'n': 1000, 'big': 4, 'n_diff': 250, 'ctx_ticks': 100000, 'wait_ticks': 60000,
      'decide_ticks': 200000, 'pre_ticks': 90000, 'pre_n': 1500, 'stamp_ticks': 20, 'tsc_khz': 2000000}


def swrec(bench, time_s, sw, threads=2, ok=True):
    return {'variant': 'switch_lafpc_CI+SWC', 'label': 'switch_lafpc_CI', 'bench': bench, 'ok': ok,
            'time_s': time_s, 'wall_s': time_s, 'threads': threads, 'cmax': 2, 'swcost': sw}


class SwcostTest(unittest.TestCase):
    """--flags SWC --cmax N: the switch cost table (swcost.csv)."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_variants_with_flags(self):
        vl = pt.variants(['switch_lafpc_CI'], flags=['SWC'])
        self.assertEqual([v[0] for v in vl], ['switch_lafpc_CI+none', 'switch_lafpc_CI+SWC'])
        self.assertEqual(vl[1][2], (pt.ex.SWC,))

    def test_runs_carry_cmax(self):
        run = pt.runs_of('switch_lafpc_CI', (pt.ex.SWC,), ['intruder'], 8, cmax=2)[0]
        cfg = pt.ex.expected_config_for(run)
        self.assertEqual((cfg['CMAX'], cfg['SWC']), ('2', '1'))
        self.assertEqual(pt.runs_of('suicide', (), ['intruder'], 8)[0].cmax, pt.ex.DEFAULT_CMAX)

    def test_swc_is_informational(self):
        vl = pt.variants(['switch_lafpc_CI'], flags=['SWC'])
        r = recs('switch_lafpc_CI+none', {'a': [1.0]}) + recs('switch_lafpc_CI+SWC', {'a': [2.0]})
        _, summary = pt.analyze(r, vl, ['a'])
        self.assertEqual([(s['flag'], s['verdict']) for s in summary], [('SWC', 'INFO')])

    def test_swcost_rows(self):
        r = [swrec('a', 1.0, SW), swrec('a', 1.0, dict(SW, n_diff=500)), swrec('a', 1.0, dict(SW, n_diff=750)),
             swrec('a', 9.0, SW, ok=False),                 # failed runs do not count
             swrec('b', 1.0, None)]                         # no record: no row for b
        rows = pt.swcost_rows(r)
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual((row['label'], row['bench'], row['threads'], row['cmax'], row['n_runs']),
                         ('switch_lafpc_CI', 'a', 2, 2, 3))
        self.assertEqual((row['switches'], row['dropped'], row['big']), (1000, 6, 4))
        self.assertAlmostEqual(row['other_share'], 0.5)
        self.assertAlmostEqual(row['ns_switch'], 110.0)
        self.assertEqual([round(row[k], 6) for k in ('ns_ctx', 'ns_wait', 'ns_precheck', 'ns_rest')],
                         [30.0, 20.0, 30.0, 30.0])
        self.assertAlmostEqual(row['prechecks_per_switch'], 1.5)
        self.assertAlmostEqual(row['ns_per_precheck'], 20.0)   # (90000 - 20 * 1500) ticks / 1500 checks * 0.5 ns
        self.assertAlmostEqual(row['share_pct'], 0.0055)    # 100 * 110e-9 * 1000 / (1.0 * 2)

    def test_swcost_rows_mean_and_std(self):
        # the table of the paper: mean and sample standard deviation over the runs
        row = pt.swcost_rows([swrec('a', 1.0, dict(SW, ctx_ticks=c)) for c in (100000, 120000, 160000)])[0]
        self.assertAlmostEqual(row['ns_ctx'], 40.0)             # the median: 30, 40, 60 ns
        self.assertAlmostEqual(row['ns_ctx_mean'], 130 / 3)
        self.assertAlmostEqual(row['ns_ctx_std'], statistics.stdev([30, 40, 60]))
        self.assertAlmostEqual(row['ns_per_precheck_mean'], 20.0)
        self.assertAlmostEqual(row['ns_per_precheck_std'], 0.0)
        one = pt.swcost_rows([swrec('a', 1.0, SW)])[0]          # one run has no deviation
        self.assertEqual((one['ns_ctx_mean'], one['ns_ctx_std']), (30.0, ''))

    def test_swcost_rows_one_stamp_for_all_runs(self):
        # the back-to-back estimate of the clock read is sometimes 1 tick instead of the usual
        # value (49 of 240 runs on EPYC): every run is corrected with the median of all runs
        want = pt.swcost_rows([swrec('a', 1.0, SW)] * 3)[0]
        got = pt.swcost_rows([swrec('a', 1.0, SW)] * 3 + [swrec('a', 1.0, dict(SW, stamp_ticks=1)),
                              swrec('b', 1.0, dict(SW, stamp_ticks=1))])
        self.assertEqual([got[0][k] for k in ('ns_ctx', 'ns_wait', 'ns_precheck', 'ns_rest')],
                         [want[k] for k in ('ns_ctx', 'ns_wait', 'ns_precheck', 'ns_rest')])
        self.assertEqual(got[1]['ns_ctx'], want['ns_ctx'])      # b's only run has the bad estimate

    def test_swcost_rows_big_share_min(self):
        # the 4 switches of 2^20 ticks or more took at least 4 * 2^20 ticks: a lower bound on
        # the time that share_pct leaves out
        row = pt.swcost_rows([swrec('a', 1.0, SW)])[0]
        self.assertAlmostEqual(row['big_share_min_pct'],
                               100 * 4 * 2**20 / (SW['tsc_khz'] * 1e3) / (1.0 * 2))
        self.assertIn('big_share_min_pct', pt.SWCOST_COLS)

    def test_swcost_rows_one_row_per_label(self):
        # E10swc runs two labels (rndpc and lafpc) in one directory
        vl = pt.variants(['switch_rndpc_CI', 'switch_lafpc_CI'], flags=['SWC'])
        self.assertEqual([v[0] for v in vl], ['switch_rndpc_CI+none', 'switch_rndpc_CI+SWC',
                                              'switch_lafpc_CI+none', 'switch_lafpc_CI+SWC'])
        rnd = dict(swrec('a', 1.0, dict(SW, n_diff=1000)), variant='switch_rndpc_CI+SWC',
                   label='switch_rndpc_CI')
        rows = pt.swcost_rows([rnd, swrec('a', 1.0, SW)])
        self.assertEqual([(r['label'], r['other_share']) for r in rows],
                         [('switch_rndpc_CI', 1.0), ('switch_lafpc_CI', 0.25)])

    def test_swcost_rows_use_recorded_threads(self):
        # --analyze-only without --threads/--cmax/--flags: the rows come from runs.jsonl alone
        row = pt.swcost_rows([swrec('a', 1.0, SW, threads=128)])[0]
        self.assertEqual(row['threads'], 128)
        self.assertAlmostEqual(row['share_pct'], 0.0055 * 2 / 128)

    def test_swcost_rows_without_timed_switches(self):
        row = pt.swcost_rows([swrec('a', 1.0, dict(SW, n=0, yields=7, big=0))])[0]
        self.assertEqual((row['switches'], row['dropped'], row['ns_switch'], row['share_pct']), (0, 7, '', ''))
        self.assertEqual(pt.swcost_rows(recs('suicide+none', {'a': [1.0]})), [])   # records of older runs

    def test_variants_with_combo(self):
        # SWCFC: the cost profile of a build that saves the full context at each yield (E11fc)
        vl = pt.variants(['switch_lafpc_CI'], flags=['SWC', 'SWCFC'])
        self.assertEqual([v[0] for v in vl], ['switch_lafpc_CI+none', 'switch_lafpc_CI+SWC',
                                              'switch_lafpc_CI+SWCFC'])
        self.assertEqual(vl[2][2], (pt.ex.SWC, pt.ex.FC))
        self.assertEqual(vl[2][3], 'SWCFC')

    def test_runs_carry_fc(self):
        run = pt.runs_of('switch_lafpc_CI', (pt.ex.SWC, pt.ex.FC), ['intruder'], 8, cmax=2)[0]
        cfg = pt.ex.expected_config_for(run)
        self.assertEqual((cfg['SWC'], cfg['FC'], cfg['CMAX']), ('1', '1', '2'))

    def test_swcost_rows_one_row_per_flag(self):
        # E11fc runs SWC and SWCFC of one label in one directory: the rows must not be merged
        fc = dict(swrec('a', 1.0, dict(SW, ctx_ticks=200000)), variant='switch_lafpc_CI+SWCFC',
                  flag='SWCFC')
        rows = pt.swcost_rows([dict(swrec('a', 1.0, SW), flag='SWC'), fc])
        self.assertEqual([(r['flag'], round(r['ns_ctx'], 6)) for r in rows],
                         [('SWC', 30.0), ('SWCFC', 80.0)])
        row = pt.swcost_rows([swrec('a', 1.0, SW)])[0]          # a record without the field
        self.assertEqual(row['flag'], '')
        self.assertEqual(list(row)[-1], 'flag')                 # the older columns keep their place

    def test_bare_analyze_only_with_combo(self):
        import json
        vnames = ['switch_lafpc_CI+none', 'switch_lafpc_CI+SWC', 'switch_lafpc_CI+SWCFC']
        with open(os.path.join(self.tmp, 'meta.json'), 'w') as f:
            json.dump({'variants': vnames, 'benches': ['intruder']}, f)
        fc = dict(swrec('intruder', 1.2, SW), variant=vnames[2], flag='SWCFC')
        with open(os.path.join(self.tmp, 'runs.jsonl'), 'w') as f:
            for r in [swrec('intruder', 1.1, SW), fc] + recs(vnames[0], {'intruder': [1.0]}):
                f.write(json.dumps(r) + '\n')
        self.assertEqual(pt.main(['perturbation.py', '--analyze-only', '--out', self.tmp]), 0)
        with open(os.path.join(self.tmp, 'summary.csv')) as f:
            lines = f.read().splitlines()
        self.assertEqual(len(lines), 3)
        self.assertEqual([l.split(',')[1] for l in lines[1:]], ['SWC', 'SWCFC'])

    def test_unknown_flag_name(self):
        with self.assertRaises(SystemExit) as cm:
            pt.main(['perturbation.py', '--analyze-only', '--flags', 'NOPE', '--out', self.tmp])
        self.assertEqual(cm.exception.code, 2)

    def test_analyze_only_writes_swcost_csv(self):
        import json
        with open(os.path.join(self.tmp, 'runs.jsonl'), 'w') as f:
            for r in [swrec('intruder', 1.0, SW)] + recs('switch_lafpc_CI+none', {'intruder': [1.0]}):
                f.write(json.dumps(r) + '\n')
        rc = pt.main(['perturbation.py', '--analyze-only', '--labels', 'switch_lafpc_CI', '--flags', 'SWC',
                      '--bench', 'intruder', '--out', self.tmp])
        self.assertEqual(rc, 0)
        with open(os.path.join(self.tmp, 'swcost.csv')) as f:
            lines = f.read().splitlines()
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[0].startswith('label,bench,threads,cmax,n_runs,switches,other_share,ns_switch,'))

    def test_bare_analyze_only_uses_the_runs_own_variants(self):
        # a finished E10swc directory, analysed again without repeating --labels/--flags/--bench:
        # the variants and benchmarks are the ones the run recorded in meta.json
        import json
        vnames = ['switch_lafpc_CI+none', 'switch_lafpc_CI+SWC']
        with open(os.path.join(self.tmp, 'meta.json'), 'w') as f:
            json.dump({'variants': vnames, 'benches': ['intruder']}, f)
        with open(os.path.join(self.tmp, 'runs.jsonl'), 'w') as f:
            for r in [swrec('intruder', 1.1, SW)] + recs(vnames[0], {'intruder': [1.0]}):
                f.write(json.dumps(r) + '\n')
        self.assertEqual(pt.main(['perturbation.py', '--analyze-only', '--out', self.tmp]), 0)
        with open(os.path.join(self.tmp, 'perturbation.csv')) as f:
            lines = f.read().splitlines()
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[1].startswith('switch_lafpc_CI,SWC,intruder,1,1,1.000000,1.100000,1.100000,'))
        with open(os.path.join(self.tmp, 'summary.csv')) as f:
            self.assertEqual(len(f.read().splitlines()), 2)


if __name__ == '__main__':
    unittest.main()
