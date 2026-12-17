"""-DSWITCH_STM_FULL_CTX: the yield of an aborted transaction saves and restores the full context
(tinySTM/include/full_ctx.h). With the flag off, coroutine_t and the yield are as before."""
import os
import re
import subprocess
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
FC = '-DSWITCH_STM_FULL_CTX'


def pp(*defs):
    """switch_table.h after preprocessing with defs."""
    return subprocess.run(['cc', '-E', '-P', '-x', 'c', '-DSWITCH_STM', '-DEPOCH_GC', *defs,
                           '-ItinySTM/include', '-ItinySTM/libaco', 'tinySTM/include/switch_table.h'],
                          cwd=ROOT, capture_output=True, text=True)


class FullCtxTest(unittest.TestCase):
    def test_member_only_with_the_flag(self):
        on, off = pp('-DSCHEDULE_POLICY=5', FC), pp('-DSCHEDULE_POLICY=5')
        self.assertEqual((on.returncode, off.returncode), (0, 0), on.stderr + off.stderr)
        # assertTrue, not assertIn: a failure would print the whole preprocessed header
        self.assertTrue('full_ctx_t fctx;' in on.stdout)
        self.assertFalse('fctx' in off.stdout or 'full_ctx' in off.stdout)

    def test_old_policies_rejected(self):
        # policies 0-3 also yield in int_stm_prepare, where nothing would save the full context
        p = pp('-DSCHEDULE_POLICY=2', FC)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn('SWITCH_STM_FULL_CTX needs SCHEDULE_POLICY >= 4', p.stderr)

    def test_yield_site(self):
        with open(os.path.join(ROOT, 'tinySTM', 'src', 'stm_internal.h')) as f:
            src = f.read()
        self.assertEqual(src.count('full_ctx_yield('), 1)
        m = re.search(r'#ifdef SWITCH_STM_FULL_CTX\n\s*full_ctx_yield\(&cur_cor->fctx, aco_gtls_co, '
                      r'aco_gtls_co->main_co\);\n#else\n\s*aco_yield\(\);\n#endif', src)
        self.assertIsNotNone(m)
        # inside the timed interval of SWITCH_STM_COST_PROFILE
        enter, ret = src.index('swc_yield_enter(cur_cor);'), src.index('swc_yield_return(cur_cor);')
        self.assertTrue(enter < m.start() and m.end() < ret)


if __name__ == '__main__':
    unittest.main()
