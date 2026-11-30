"""scripts/revision/section8.py: the §8 summary of validate_local.sh."""
import os
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from scripts.revision import section8  # noqa: E402


def row(check, subject, verdict='PASS', detail=''):
    return {'check': check, 'subject': subject, 'verdict': verdict, 'detail': detail}


ALL_STEPS = {s: (0, '') for s in ['tests', 'oldpol', 'txbench', 'pert', 'E1', 'E2', 'E3', 'E4',
                                  'E5', 'E6abl', 'E6m4', 'E6m6', 'E7', 'E8', 'mcats_nots',
                                  'dryrun']}
GOOD_CHECKS = [row('config', 'E1/h/switch_laf/genome/t32'), row('complete', 'E1/h/x/genome/t32'),
               row('swdbg_resume_all', 'E2/h/switch_lafpc/yada/t32'),
               row('lat_n_committed', 'E3/h/suicide/yada/t32'),
               row('ts_last_committed', 'E4/h/suicide/yada/t32'),
               row('ts_last_committed', 'E4/h/mcats/yada/t32'),
               row('txbench_verify', 'E6m6/h/suicide/txbench_rw2_s10_z0/t32'),
               row('m4_consistency', 'E6m4/h/switch_laf_CI/txbench_rw2_F3')]
GOOD_PERT = [{'label': 'suicide', 'flag': 'LAT', 'geomean_ratio': '1.01', 'verdict': 'PASS', 'note': ''},
             {'label': 'switch_laf_CI', 'flag': 'MP', 'geomean_ratio': '1.05', 'verdict': 'INFO', 'note': ''}]


def verdicts(res):
    return {r[0]: r[2] for r in res}


class Section8Test(unittest.TestCase):
    def test_all_pass(self):
        v = verdicts(section8.summarize(GOOD_CHECKS, ALL_STEPS, GOOD_PERT))
        self.assertTrue(all(x == 'PASS' for x in v.values()), v)

    def test_mcats_ts_rows_go_to_8_10(self):
        self.assertEqual(section8.item_of('ts_last_committed', 'E7/h/mcats/genome/t1'), '8.10')
        self.assertEqual(section8.item_of('ts_sampler_cpu', 'E4/h/suicide/genome/t32'), '8.6')

    def test_one_fail_fails_its_item_only(self):
        checks = GOOD_CHECKS + [row('m4_consistency', 'E6m4/h/switch_lafpc_CI/txbench_rw8_F3', 'FAIL', 'x')]
        v = verdicts(section8.summarize(checks, ALL_STEPS, GOOD_PERT))
        self.assertEqual(v['8.9'], 'FAIL')
        self.assertEqual(v['8.3'], 'PASS')

    def test_item_without_evidence_fails(self):
        steps = dict(ALL_STEPS)
        del steps['oldpol']
        v = verdicts(section8.summarize(GOOD_CHECKS, steps, GOOD_PERT))
        self.assertEqual(v['8.2'], 'FAIL')
        v = verdicts(section8.summarize(GOOD_CHECKS, ALL_STEPS, GOOD_PERT[1:]))   # MP row only
        self.assertEqual(v['8.7'], 'FAIL')
        v = verdicts(section8.summarize(GOOD_CHECKS, dict(ALL_STEPS, pert=(1, '')), []))
        self.assertEqual(v['8.7'], 'FAIL')

    def test_perturbation_fail(self):
        pert = GOOD_PERT + [{'label': 'suicide', 'flag': 'TS', 'geomean_ratio': '1.08',
                             'verdict': 'FAIL', 'note': ''}]
        self.assertEqual(verdicts(section8.summarize(GOOD_CHECKS, ALL_STEPS, pert))['8.7'], 'FAIL')

    def test_phase_exit_3_is_not_a_build_failure(self):
        v = verdicts(section8.summarize(GOOD_CHECKS, dict(ALL_STEPS, E4=(3, '')), GOOD_PERT))
        self.assertEqual(v['8.1'], 'PASS')
        v = verdicts(section8.summarize(GOOD_CHECKS, dict(ALL_STEPS, E4=(4, '')), GOOD_PERT))
        self.assertEqual(v['8.1'], 'FAIL')
        v = verdicts(section8.summarize(GOOD_CHECKS, dict(ALL_STEPS, oldpol=(3, '')), GOOD_PERT))
        self.assertEqual(v['8.2'], 'FAIL')

    def test_unmapped_failing_check_is_reported(self):
        res = section8.summarize(GOOD_CHECKS + [row('mystery', 's', 'FAIL', 'd')], ALL_STEPS, GOOD_PERT)
        self.assertEqual(verdicts(res)['other'], 'FAIL')

    def test_cli_exit_code(self):
        with tempfile.TemporaryDirectory() as d:
            c, s = os.path.join(d, 'checks.csv'), os.path.join(d, 'steps.tsv')
            with open(c, 'w') as f:
                f.write('check,subject,verdict,detail\n')
                for r in GOOD_CHECKS:
                    f.write(f"{r['check']},{r['subject']},{r['verdict']},\n")
            with open(s, 'w') as f:
                for k, (rc, note) in ALL_STEPS.items():
                    f.write(f'{k}\t{rc}\t{note}\n')
            p = os.path.join(d, 'summary.csv')
            with open(p, 'w') as f:
                f.write('label,flag,n_bench,geomean_ratio,geomean_wall_ratio,verdict,note\n')
                f.write('suicide,LAT,10,1.01,1.01,PASS,\n')
            devnull = open(os.devnull, 'w')
            old, sys.stdout = sys.stdout, devnull
            try:
                self.assertEqual(section8.main(['--checks', c, '--steps', s, '--pert', p]), 0)
                self.assertEqual(section8.main(['--checks', c, '--steps', s]), 1)   # no §8.7 data
                with open(s, 'a') as f:
                    f.write('dryrun\t1\t\n')
                self.assertEqual(section8.main(['--checks', c, '--steps', s, '--pert', p]), 1)
            finally:
                sys.stdout = old
                devnull.close()


if __name__ == '__main__':
    unittest.main()
