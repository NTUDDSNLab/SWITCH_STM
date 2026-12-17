import os
import re
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

import simulation_function as sf  # noqa: E402
from scripts.revision import revlib  # noqa: E402

NEW_FLAGS = ['STM_LATENCY_PROFILE', 'STM_THROUGHPUT_SAMPLE', 'SWITCH_STM_DEBUG_STATS',
             'SWITCH_STM_COST_PROFILE', 'SWITCH_STM_FULL_CTX']


def active(text, pattern):
    return re.search(r'^' + pattern + r'\s*$', text, flags=re.MULTILINE) is not None


class ConfigTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.mk = os.path.join(self.tmp, 'Makefile')
        self.stm = os.path.join(self.tmp, 'Makefile.stm')
        self.param = os.path.join(self.tmp, 'param.h')
        shutil.copy(os.path.join(ROOT, 'tinySTM/Makefile'), self.mk)
        shutil.copy(os.path.join(ROOT, 'stamp-master/common/Makefile.stm'), self.stm)
        shutil.copy(os.path.join(ROOT, 'tinySTM/include/param.h'), self.param)

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def read(self, p):
        with open(p) as f:
            return f.read()

    def reset(self):
        sf.reset_makefile_config_to_suicide(self.mk)
        sf.reset_makefile_stm_config_to_suicide(self.stm)

    def test_cost_profile_flag_is_registered(self):
        f = 'SWITCH_STM_COST_PROFILE'
        self.assertIn(f, sf.EXTRA_DEFINE_FLAGS)
        self.assertEqual(sf.log_label('switch_lafpc_CI', 2, [f]), 'switch_lafpc_CI_cmax2_SWC')
        self.assertEqual(revlib.expected_config('switch_lafpc_CI', 2, [f])['SWC'], '1')
        # no default: the logs of the finished campaigns have no SWC key
        self.assertNotIn('SWC', revlib.expected_config('switch_lafpc_CI', 2, []))
        self.assertIn('SWC', revlib.CONFIG_KEYS)

    def test_full_ctx_flag_is_registered(self):
        f, swc = 'SWITCH_STM_FULL_CTX', 'SWITCH_STM_COST_PROFILE'
        self.assertIn(f, sf.EXTRA_DEFINE_FLAGS)
        self.assertEqual(sf.log_label('switch_lafpc_CI', 2, [swc, f]), 'switch_lafpc_CI_cmax2_SWC_FC')
        cfg = revlib.expected_config('switch_lafpc_CI', 2, [swc, f])
        self.assertEqual((cfg['SWC'], cfg['FC']), ('1', '1'))
        # no default: the logs of the finished campaigns have no FC key
        self.assertNotIn('FC', revlib.expected_config('switch_lafpc_CI', 2, []))
        self.assertEqual(revlib.CONFIG_KEYS[-2:], ['SWC', 'FC'])

    def test_stamp_must_carry_the_flag(self):
        # switcher_run and the yield of an aborted transaction are compiled into STAMP
        # (lib/thread.c, stm_internal.h): without the flag there, a run would measure the
        # other build silently
        for f in ('SWITCH_STM_COST_PROFILE', 'SWITCH_STM_FULL_CTX'):
            self.assertIs(revlib.expected_stamp_flags('switch_lafpc_CI', [f])[f], True)
            self.assertIs(revlib.expected_stamp_flags('switch_lafpc_CI', [])[f], False)

    def test_config_line_prints_swc(self):
        src = self.read(os.path.join(ROOT, 'tinySTM/src/stm_config.c'))
        self.assertIn('" SWC=" CFG_SWC " FC=" CFG_FC "\\n"', src)
        self.assertRegex(src, r'#ifdef SWITCH_STM_COST_PROFILE\n# define CFG_SWC "1"\n#else\n# define CFG_SWC "0"')
        self.assertRegex(src, r'#ifdef SWITCH_STM_FULL_CTX\n# define CFG_FC "1"\n#else\n# define CFG_FC "0"')

    def test_set_max_cor_rewrites_once(self):
        before = self.read(self.param)
        sf.set_max_cor(1, self.param)
        after = self.read(self.param)
        self.assertRegex(after, r'#\s*define\s+MAX_COR_PER_THREAD\s+1\b')
        norm = lambda t: re.sub(r'(#\s*define\s+MAX_COR_PER_THREAD\s+)\d+', r'\1N', t)
        self.assertEqual(norm(before), norm(after))
        with open(self.param, 'w') as f:
            f.write('nothing here\n')
        with self.assertRaises(RuntimeError):
            sf.set_max_cor(2, self.param)

    def test_apply_extra_defines_toggles_both_files(self):
        self.reset()
        sf.apply_extra_defines(['STM_LATENCY_PROFILE'], self.mk, self.stm)
        mk, stm = self.read(self.mk), self.read(self.stm)
        self.assertTrue(active(mk, r'DEFINES\s*\+=\s*-DSTM_LATENCY_PROFILE'))
        self.assertFalse(active(mk, r'DEFINES\s*\+=\s*-USTM_LATENCY_PROFILE'))
        self.assertTrue(active(stm, r'CFLAGS\s*\+=\s*-DSTM_LATENCY_PROFILE'))
        self.assertFalse(active(mk, r'DEFINES\s*\+=\s*-DSTM_THROUGHPUT_SAMPLE'))
        self.reset()
        mk, stm = self.read(self.mk), self.read(self.stm)
        for f in NEW_FLAGS:
            self.assertFalse(active(mk, r'DEFINES\s*\+=\s*-D' + f), f)
            self.assertTrue(active(mk, r'DEFINES\s*\+=\s*-U' + f), f)
            self.assertFalse(active(stm, r'CFLAGS\s*\+=\s*-D' + f), f)

    def test_unknown_flag_rejected(self):
        with self.assertRaises(ValueError):
            sf.apply_extra_defines(['NOT_A_FLAG'], self.mk, self.stm)

    def test_parse_config_line(self):
        txt = ("x\nCONFIG: SWITCH_STM=1 POLICY=5 CMAX=5 CI=1 CM=SUICIDE POLKA=0 "
               "SHRINK=0 ATS=0 DESIGN=WBETL LAT=0 TS=0 SWDBG=0\n")
        d = revlib.parse_config_line(txt)
        self.assertEqual(d['POLICY'], '5')
        self.assertEqual(d['CMAX'], '5')
        self.assertEqual(d['DESIGN'], 'WBETL')
        self.assertEqual(len(d), 12)

    def test_expected_config_switch_label(self):
        d = revlib.expected_config('switch_lafpc_CI', 5, [])
        self.assertEqual((d['POLICY'], d['CI'], d['SWITCH_STM'], d['CMAX']), ('5', '1', '1', '5'))
        d = revlib.expected_config('suicide', 5, [])
        self.assertEqual((d['SWITCH_STM'], d['POLICY'], d['CMAX']), ('0', '-', '-'))
        d = revlib.expected_config('switch_laf', 5, ['STM_LATENCY_PROFILE'])
        self.assertEqual((d['POLICY'], d['CI'], d['LAT'], d['TS']), ('2', '0', '1', '0'))

    def test_configure_from_dirty_state(self):
        with open(self.mk) as f:
            c = f.read()
        for f in ('SHRINK_ENABLE', 'SWITCH_STM_DEBUG_STATS'):
            old = '# DEFINES += -D%s\nDEFINES += -U%s' % (f, f)
            self.assertIn(old, c)
            c = c.replace(old, 'DEFINES += -D%s\n# DEFINES += -U%s' % (f, f))
        with open(self.mk, 'w') as f:
            f.write(c)
        self.reset()
        sf.enable_switch_flags(True, self.mk, self.stm)
        mk, stm = self.read(self.mk), self.read(self.stm)
        on = sorted(re.findall(r'^DEFINES\s*\+=\s*-D(\w+)', mk, flags=re.MULTILINE))
        self.assertIn('SWITCH_STM', on)
        self.assertIn('CONTENTION_INTENSITY', on)
        self.assertIn('CM', [re.match(r'\w+', x).group(0) for x in
                              re.findall(r'^DEFINES\s*\+=\s*-D(CM=\w+)', mk, flags=re.MULTILINE)])
        for bad in ['SHRINK_ENABLE', 'SWITCH_STM_DEBUG_STATS', 'ATS_ENABLE', 'CM_POLKA',
                    'STM_LATENCY_PROFILE', 'STM_THROUGHPUT_SAMPLE', 'SWITCH_STM_TIME_PROFILE']:
            self.assertNotIn(bad, on)
        self.assertTrue(active(stm, r'CFLAGS\s*\+=\s*-I\$\(STM\)/libaco.*-DSWITCH_STM'))
        self.assertTrue(active(stm, r'CFLAGS\s*\+=\s*-DCONTENTION_INTENSITY'))
        self.assertFalse(active(stm, r'CFLAGS\s*\+=\s*-DSWITCH_STM_DEBUG_STATS'))

    def test_new_policy_ids(self):
        self.assertEqual({k: sf.SCHEDULE_POLICY_MAP[k] for k in ('rndpc', 'lafpc', 'lafb', 'lafpcw', 'lafpcn')},
                         {'rndpc': 4, 'lafpc': 5, 'lafb': 6, 'lafpcw': 7, 'lafpcn': 8})
        self.assertEqual(revlib.POLICY_IDS, sf.SCHEDULE_POLICY_MAP)

    def test_expected_config_wait_policies(self):
        self.assertEqual(revlib.expected_config('switch_lafpcw_CI', 5, [])['POLICY'], '7')
        self.assertEqual(revlib.expected_config('switch_lafpcn_CI', 5, [])['POLICY'], '8')
        self.assertTrue(revlib.expected_stamp_flags('switch_lafpcn_CI', [])['EPOCH_GC'])

    def test_stamp_epoch_gc_toggle(self):
        pat = r'CFLAGS\s*\+=\s*-DEPOCH_GC'
        self.reset()
        stm0 = self.read(self.stm)
        self.assertFalse(active(stm0, pat))
        self.assertIn('# CFLAGS   += -DEPOCH_GC\n', stm0)
        sf.set_stamp_epoch_gc(True, self.stm)
        stm1 = self.read(self.stm)
        self.assertTrue(active(stm1, pat))
        self._assert_only_flag_lines_changed(stm0, stm1, ['EPOCH_GC'])
        # the other flag toggles never touch the EPOCH_GC line, and vice versa
        sf.apply_extra_defines(NEW_FLAGS, self.mk, self.stm)
        sf.enable_switch_flags(True, self.mk, self.stm)
        self.assertTrue(active(self.read(self.stm), pat))
        sf.set_stamp_epoch_gc(False, self.stm)
        self._assert_only_flag_lines_changed(stm1, self.read(self.stm),
                                             ['EPOCH_GC', 'SWITCH_STM', 'CONTENTION_INTENSITY'] + NEW_FLAGS)
        sf.set_stamp_epoch_gc(True, self.stm)
        self.reset()
        self.assertEqual(self.read(self.stm).splitlines(), stm0.splitlines())
        # libstm keeps its own EPOCH_GC on through a reset
        self.assertTrue(active(self.read(self.mk), r'DEFINES\s*\+=\s*-DEPOCH_GC'))

    def _assert_only_flag_lines_changed(self, before, after, flags):
        b, a = before.splitlines(), after.splitlines()
        self.assertEqual(len(b), len(a))
        for x, y in zip(b, a):
            if x != y:
                self.assertTrue(any(f in x for f in flags), 'unexpected change: %r -> %r' % (x, y))

    def test_toggles_preserve_other_lines(self):
        self.reset()
        mk0, stm0 = self.read(self.mk), self.read(self.stm)
        sf.apply_extra_defines(NEW_FLAGS, self.mk, self.stm)
        mk1, stm1 = self.read(self.mk), self.read(self.stm)
        self._assert_only_flag_lines_changed(mk0, mk1, NEW_FLAGS)
        self._assert_only_flag_lines_changed(stm0, stm1, NEW_FLAGS)
        for f in NEW_FLAGS:
            sf.apply_extra_defines([f], self.mk, self.stm)
        self.reset()
        self.assertEqual(self.read(self.mk).splitlines(), mk0.splitlines())
        self.assertEqual(self.read(self.stm).splitlines(), stm0.splitlines())
        # enable_switch_flags touches only the switch-related lines
        sf.enable_switch_flags(True, self.mk, self.stm)
        self._assert_only_flag_lines_changed(
            mk0, self.read(self.mk),
            ['SWITCH_STM', 'CONTENTION_INTENSITY', 'CM=CM_SUICIDE', 'CM=CM_MODULAR'])
        self._assert_only_flag_lines_changed(
            stm0, self.read(self.stm), ['SWITCH_STM', 'CONTENTION_INTENSITY'])


class GitInfoTest(unittest.TestCase):
    """Final review m4 (ruling R32): stmMCATS tracks its build artefact tinySTM/lib/libstm.a,
    which every compile.sh rewrites; its dirty flag in meta.json must ignore that file only."""

    def git(self, *args):
        import subprocess
        subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@t', *args], cwd=self.repo,
                       check=True, capture_output=True)

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='gitinfo_')
        self.repo = os.path.join(self.tmp, 'stmMCATS')
        os.makedirs(os.path.join(self.repo, 'tinySTM', 'lib'))
        os.makedirs(os.path.join(self.repo, 'tinySTM', 'src'))
        for rel, text in (('tinySTM/lib/libstm.a', 'v1'), ('tinySTM/src/stm.c', 'int x;\n')):
            with open(os.path.join(self.repo, rel), 'w') as f:
                f.write(text)
        self.git('init', '-q')
        self.git('add', '-A')
        self.git('commit', '-q', '-m', 'init')

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def write(self, rel, text):
        with open(os.path.join(self.repo, rel), 'w') as f:
            f.write(text)

    def test_libstm_a_ignored_for_stmmcats_only(self):
        ex = revlib.MCATS_DIRTY_EXCLUDE
        self.assertEqual(revlib._git_info(self.repo, ex)['dirty'], False)
        self.write('tinySTM/lib/libstm.a', 'v2 (rebuilt by compile.sh)')
        self.assertEqual(revlib._git_info(self.repo, ex)['dirty'], False)
        self.assertEqual(revlib._git_info(self.repo)['dirty'], True)       # no exclusion by default
        self.write('tinySTM/src/stm.c', 'int y;\n')                         # a real source edit
        self.assertEqual(revlib._git_info(self.repo, ex)['dirty'], True)
        self.assertTrue(revlib._git_info(self.repo, ex)['hash'])

    def test_write_meta_applies_it_to_stmmcats(self):
        from unittest import mock
        top = os.path.join(self.tmp, 'SWITCH_STM')
        os.makedirs(top)
        os.symlink(self.repo, os.path.join(top, 'MCATS'))
        self.write('tinySTM/lib/libstm.a', 'v2')
        out = os.path.join(self.tmp, 'out')
        with mock.patch.object(revlib, 'REPO_ROOT', top):
            path = revlib.write_meta(out, ['x'])
        import json
        with open(path) as f:
            meta = json.load(f)
        self.assertEqual(meta['stmMCATS']['dirty'], False)
        self.write('tinySTM/src/stm.c', 'int z;\n')
        with mock.patch.object(revlib, 'REPO_ROOT', top):
            path = revlib.write_meta(out, ['x'])
        with open(path) as f:
            self.assertEqual(json.load(f)['stmMCATS']['dirty'], True)


if __name__ == '__main__':
    unittest.main()
