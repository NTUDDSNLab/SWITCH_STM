"""Tests for the config toggles of simulation_function.py (Task 13).

Every simulate_* runs on a temporary copy of the three config files with make mocked out. The
config is snapshotted at every non-clean 'make' call, so the tests see what each build sees.

The behaviour-preservation test runs the old code (simulation_function.py at BASE, the last
commit before Task 13) on BASE's config files and the new code on the working tree's config
files, and compares the macro state of every build for every configuration simulation.py can
build. The only differences allowed are the intended fixes: '_TP' now reaches libstm, and
-profile now turns SWITCH_STM_METRIC_PROFILE on in both trees.
"""
import contextlib
import copy
import importlib.util
import io
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
sys.dont_write_bytecode = True

import simulation_function as sf  # noqa: E402

BASE = 'f67f189'
MK = 'tinySTM/Makefile'
STM = 'stamp-master/common/Makefile.stm'
PARAM = 'tinySTM/include/param.h'
FILES = (MK, STM, PARAM)
TP = 'SWITCH_STM_TIME_PROFILE'
MP = 'SWITCH_STM_METRIC_PROFILE'
POLICIES = ['rnd', 'seq', 'laf', 'maf', 'rndpc', 'lafpc', 'lafb']
EXTRA3 = ['STM_LATENCY_PROFILE', 'STM_THROUGHPUT_SAMPLE', 'SWITCH_STM_DEBUG_STATS']
RUN0 = dict(simulation_times=0, threads_list=[])
TOGGLE_LINE = re.compile(r'^[ \t]*(?:#[ \t]*)*(DEFINES|CFLAGS)[ \t]*\+=')


def git_show(rev, path):
    p = subprocess.run(['git', 'show', f'{rev}:{path}'], cwd=ROOT, capture_output=True, text=True)
    if p.returncode != 0:
        raise unittest.SkipTest(f'git show {rev}:{path} failed: {p.stderr.strip()}')
    return p.stdout


def read(path):
    with open(path) as f:
        return f.read()


def uncomment(line):
    return re.sub(r'^[ \t]*(?:#[ \t]*)*', '', line)


def active(text, directive):
    """Uncommented '<directive> +=' lines, in file order."""
    return [l.strip() for l in text.splitlines() if re.match(r'[ \t]*' + directive + r'[ \t]*\+=', l)]


def stm_macros(mk):
    """Macro state of a libstm compile: the -D/-U tokens of DEFINES applied in order, as gcc does."""
    m = {}
    for line in active(mk, 'DEFINES'):
        for tok in line.split('+=', 1)[1].split():
            if tok.startswith('-D'):
                k, _, v = tok[2:].partition('=')
                m[k] = v or '1'
            elif tok.startswith('-U'):
                m.pop(tok[2:], None)
    return m


def stamp_tokens(stm):
    """Tokens of the uncommented CFLAGS lines of Makefile.stm (sorted: STAMP has no -U)."""
    return sorted(t for line in active(stm, 'CFLAGS') for t in line.split('+=', 1)[1].split())


def param_values(param):
    return dict(re.findall(r'^\s*#\s*define\s+(SCHEDULE_POLICY|MAX_COR_PER_THREAD)\s+(\d+)', param,
                           flags=re.MULTILINE))


def view(snap):
    return {'libstm': stm_macros(snap[MK]), 'stamp': stamp_tokens(snap[STM]),
            'param': param_values(snap[PARAM])}


class Tree:
    """The three config files in a temporary directory laid out as in the repo."""

    def __init__(self, files):
        self.root = tempfile.mkdtemp()
        for rel, text in files.items():
            os.makedirs(os.path.dirname(self.path(rel)), exist_ok=True)
            with open(self.path(rel), 'w') as f:
                f.write(text)

    def path(self, rel):
        return os.path.join(self.root, rel)

    def snapshot(self):
        return {rel: read(self.path(rel)) for rel in FILES}

    def cleanup(self):
        shutil.rmtree(self.root)

    def call(self, fn, **kw):
        """Run fn (a simulate_* or reset function, relative default paths) in this tree with
        make mocked out. Returns [(cwd, snapshot)] for every non-clean make call."""
        builds = []

        def fake_run(cmd, *args, **kwargs):
            if cmd[:1] == ['make'] and 'clean' not in cmd:
                builds.append((kwargs.get('cwd'), self.snapshot()))
            return subprocess.CompletedProcess(cmd, 0, stdout='', stderr='')

        cwd = os.getcwd()
        os.chdir(self.root)
        try:
            with mock.patch('subprocess.run', new=fake_run), contextlib.redirect_stdout(io.StringIO()):
                fn(**kw)
        finally:
            os.chdir(cwd)
        return builds


def build_view(mod, builds):
    """(libstm macros + param.h at the tinySTM make, STAMP tokens at the STAMP makes)."""
    stm = [s for cwd, s in builds if cwd == 'tinySTM']
    stamp = [s for cwd, s in builds if cwd != 'tinySTM']
    if len(stm) != 1 or len(stamp) != len(mod.directories):
        raise AssertionError(f'unexpected make calls: {[cwd for cwd, _ in builds]}')
    stamp_views = {tuple(stamp_tokens(s[STM])) for s in stamp}
    if len(stamp_views) != 1:
        raise AssertionError(f'STAMP apps built with different flags: {stamp_views}')
    v = view(stm[0])
    v['stamp'] = list(stamp_views.pop())
    return v


def working_files():
    files = {rel: read(os.path.join(ROOT, rel)) for rel in (MK, STM)}
    files[PARAM] = git_show(BASE, PARAM)     # param.h is not part of this change
    return files


def configurations():
    """(name, simulate function, kwargs) for every configuration simulation.py can build."""
    out = []
    for base in ('suicide', 'polka', 'shrink', 'ats'):
        out.append((base, f'simulate_{base}', {}))
        out.append((f'{base} -time_profile', f'simulate_{base}', dict(TP=True)))
    out.append(('ats -latency -tput -swdbg', 'simulate_ats', dict(extra_defines=EXTRA3)))
    for p in POLICIES:
        for ci in ('', '_CI'):
            kw = dict(schedule_policy=p, CI=bool(ci))
            out.append((f'switch_{p}{ci}', 'simulate_switch_stm', kw))
            out.append((f'switch_{p}{ci}_TP', 'simulate_switch_stm', dict(kw, TP=True)))
            out.append((f'switch_{p}{ci} -profile', 'simulate_switch_stm',
                        dict(kw, TP=True, PROFILE=True)))
    out.append(('switch_laf_CI -cmax 1', 'simulate_switch_stm',
                dict(schedule_policy='laf', CI=True, cmax=1)))
    out.append(('switch_lafpc_CI -latency -tput -swdbg', 'simulate_switch_stm',
                dict(schedule_policy='lafpc', CI=True, extra_defines=EXTRA3)))
    return out


def intended(kw, old_view, final=False):
    """The old view with the intended fixes applied: TP reaches libstm (R16 defect 1);
    -profile turns SWITCH_STM_METRIC_PROFILE on in both trees for the build (defect 3) and
    off again after the run loop, as the old code meant to."""
    v = copy.deepcopy(old_view)
    if kw.get('TP'):
        v['libstm'][TP] = '1'
    if kw.get('PROFILE') and not final:
        v['libstm'][MP] = '1'
        v['stamp'] = sorted(v['stamp'] + ['-D' + MP])
    return v


def load_old_module(tmpdir):
    path = os.path.join(tmpdir, 'old_simulation_function.py')
    with open(path, 'w') as f:
        f.write(git_show(BASE, 'simulation_function.py'))
    spec = importlib.util.spec_from_file_location('old_simulation_function', path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class ToggleTest(unittest.TestCase):
    def setUp(self):
        self.tree = Tree(working_files())

    def tearDown(self):
        self.tree.cleanup()

    def reset(self):
        self.tree.call(sf.reset_makefile_config_to_suicide)
        self.tree.call(sf.reset_makefile_stm_config_to_suicide)

    def libstm_build(self, builds):
        return [s for cwd, s in builds if cwd == 'tinySTM'][0]

    def test_polka_after_suicide(self):
        self.tree.call(sf.simulate_suicide, **RUN0)
        self.reset()
        snap = self.libstm_build(self.tree.call(sf.simulate_polka, **RUN0))
        defines = active(snap[MK], 'DEFINES')
        self.assertEqual(defines.count('DEFINES += -DCM=CM_MODULAR'), 1, defines)
        self.assertNotIn('DEFINES += -DCM=CM_SUICIDE', defines)
        macros = stm_macros(snap[MK])
        self.assertEqual(macros.get('CM'), 'CM_MODULAR')
        self.assertIn('CM_POLKA', macros)

    def test_tp_after_any(self):
        before = [('suicide', 'simulate_suicide', {}), ('polka', 'simulate_polka', {}),
                  ('switch_laf_CI', 'simulate_switch_stm', dict(schedule_policy='laf', CI=True))]
        for name, fn, kw in before:
            with self.subTest(after=name):
                tree = Tree(working_files())
                try:
                    tree.call(getattr(sf, fn), **RUN0, **kw)
                    builds = tree.call(sf.simulate_switch_stm, schedule_policy='rnd', CI=True, TP=True,
                                       **RUN0)
                    for snap in [self.libstm_build(builds), tree.snapshot()]:
                        defines = active(snap[MK], 'DEFINES')
                        self.assertIn('DEFINES += -D' + TP, defines)
                        self.assertNotIn('DEFINES += -U' + TP, defines)
                        self.assertIn(TP, stm_macros(snap[MK]))
                    for cwd, snap in builds:
                        if cwd != 'tinySTM':
                            self.assertIn('CFLAGS\t += -D' + TP, active(snap[STM], 'CFLAGS'))
                finally:
                    tree.cleanup()

    def test_metric_profile_toggle(self):
        self.reset()
        builds = self.tree.call(sf.simulate_switch_stm, schedule_policy='laf', CI=True, TP=True,
                                PROFILE=True, **RUN0)
        self.assertEqual(len(builds), 1 + len(sf.directories))
        for cwd, snap in builds:
            if cwd == 'tinySTM':
                defines = active(snap[MK], 'DEFINES')
                self.assertIn('DEFINES += -D' + MP, defines)
                self.assertNotIn('DEFINES += -U' + MP, defines)
                self.assertIn(MP, stm_macros(snap[MK]))
            else:
                self.assertIn('-D' + MP, stamp_tokens(snap[STM]))
        # off again after the run loop (simulate_switch_stm undoes it) and after a reset
        for snap in [self.tree.snapshot()]:
            self.assertNotIn(MP, stm_macros(snap[MK]))
            self.assertNotIn('-D' + MP, stamp_tokens(snap[STM]))
        self.tree.call(sf.simulate_switch_stm, schedule_policy='laf', CI=True, TP=True, PROFILE=True,
                       **RUN0)
        with open(self.tree.path(MK)) as f:     # an interrupted run leaves it on
            mk = f.read()
        with open(self.tree.path(MK), 'w') as f:
            f.write(sf._toggle_define(mk, MP, True))
        self.reset()
        snap = self.tree.snapshot()
        self.assertIn('# DEFINES += -D' + MP, snap[MK].splitlines())
        self.assertIn('DEFINES += -U' + MP, snap[MK].splitlines())
        self.assertIn('# CFLAGS\t += -D' + MP, snap[STM].splitlines())
        self.assertNotIn(MP, stm_macros(snap[MK]))

    def test_no_double_hash(self):
        start = self.tree.snapshot()
        for text in (start[MK], start[STM]):
            self.assertFalse([l for l in text.splitlines() if l.startswith('# # ')])
        rng = random.Random(1313)
        confs = configurations()
        for seq in range(20):
            steps = [rng.choice(confs) for _ in range(rng.randint(2, 6))]
            with self.subTest(sequence=seq, steps=[s[0] for s in steps]):
                for name, fn, kw in steps:
                    if rng.random() < 0.3:
                        self.reset()
                    self.tree.call(getattr(sf, fn), **RUN0, **kw)
                    snap = self.tree.snapshot()
                    for rel in (MK, STM):
                        lines, orig = snap[rel].splitlines(), start[rel].splitlines()
                        self.assertFalse([l for l in lines if l.startswith('# # ')], (name, rel))
                        self.assertFalse([l for l in lines if re.match(r'[ \t]*#[ \t]*#[ \t]*(DEFINES|CFLAGS)', l)],
                                         (name, rel))
                        self.assertEqual(len(lines), len(orig), (name, rel))
                        for a, b in zip(orig, lines):
                            if a != b:   # only the comment prefix of a toggle line may change
                                self.assertTrue(TOGGLE_LINE.match(a), (name, rel, a, b))
                                self.assertEqual(uncomment(a), uncomment(b), (name, rel))
                        self.assertEqual([l for l in orig if not TOGGLE_LINE.match(l)],
                                         [l for l in lines if not TOGGLE_LINE.match(l)])

    def test_toggles_never_span_lines(self):
        text = ('# # #\n#\nDEFINES += -DFOO\n# DEFINES += -UFOO\n# DEFINES += -DFOO_BAR\n'
                'DEFINES += -UFOO_BAR\n#\n')
        out = sf._toggle_define(text, 'FOO', False)
        self.assertEqual(out, '# # #\n#\n# DEFINES += -DFOO\nDEFINES += -UFOO\n# DEFINES += -DFOO_BAR\n'
                              'DEFINES += -UFOO_BAR\n#\n')
        self.assertEqual(sf._toggle_define(out, 'FOO', True), text)
        stm = '#\n# # CFLAGS\t += -DFOO\nCFLAGS   += -I$(STM)/libaco -I$(STM)/src -DBAR\n#\n'
        self.assertEqual(sf._toggle_stamp_flag(stm, 'FOO', True),
                         '#\nCFLAGS\t += -DFOO\nCFLAGS   += -I$(STM)/libaco -I$(STM)/src -DBAR\n#\n')
        self.assertEqual(sf._toggle_stamp_flag(stm, 'BAR', False),
                         '#\n# # CFLAGS\t += -DFOO\n# CFLAGS   += -I$(STM)/libaco -I$(STM)/src -DBAR\n#\n')
        with self.assertRaises(RuntimeError):            # two candidate lines
            sf._toggle_define(text + '# # DEFINES += -DFOO\n', 'FOO', True)
        with self.assertRaises(RuntimeError):            # none
            sf._toggle_stamp_flag(stm, 'BA', True)


class MetricProfileCompileTest(unittest.TestCase):
    """R23: SWITCH_STM_METRIC_PROFILE without SWITCH_STM_TIME_PROFILE compiles libstm (it used
    to fail in stm.c: breakdown_* thread-locals were defined under TIME_PROFILE only)."""

    def test_libstm_compiles_with_metric_profile_only(self):
        stm_dir = os.path.join(ROOT, 'tinySTM')
        if not shutil.which('gcc') or not os.path.exists(os.path.join(stm_dir, 'libaco', 'aco.h')):
            self.skipTest('gcc or the libaco headers are missing')
        tree = Tree(working_files())
        try:
            tree.call(sf.reset_makefile_config_to_suicide)
            tree.call(sf.reset_makefile_stm_config_to_suicide)
            tree.call(sf.enable_switch_flags, ci=True)
            tree.call(sf.apply_extra_defines, flags=[MP])
            defines = [t for line in active(read(tree.path(MK)), 'DEFINES')
                       for t in line.split('+=', 1)[1].split()]
        finally:
            tree.cleanup()
        macros = stm_macros('DEFINES += ' + ' '.join(defines))
        self.assertIn(MP, macros)
        self.assertNotIn(TP, macros)
        flags = ['-I./include', '-I./src', '-I./src/atomic_ops', '-I./libaco', '-I./../stamp-master/lib',
                 '-DNDEBUG', '-D_REENTRANT', '-O2', '-march=native', '-DCOMPILE_FLAGS="check"'] + defines
        for src in ('src/stm.c', 'src/switch_table.c', 'src/stm_config.c'):
            p = subprocess.run(['gcc', '-fsyntax-only'] + flags + [src], cwd=stm_dir,
                               capture_output=True, text=True)
            self.assertEqual(p.returncode, 0, f'{src}:\n{p.stderr[-2000:]}')


class BehaviourPreservedTest(unittest.TestCase):
    """Old code from BASE's config files vs new code from the working tree's, per configuration."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.old = load_old_module(cls.tmp)
        cls.old_files = {rel: git_show(BASE, rel) for rel in FILES}

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp)

    def run_both(self, fn, kw):
        out = []
        for mod, files in ((self.old, self.old_files), (sf, working_files())):
            tree = Tree(files)
            try:
                builds = tree.call(getattr(mod, fn), **RUN0, **kw)
                out.append((build_view(mod, builds), view(tree.snapshot())))
            finally:
                tree.cleanup()
        return out

    def test_every_configuration(self):
        for name, fn, kw in configurations():
            with self.subTest(config=name):
                (old_build, old_final), (new_build, new_final) = self.run_both(fn, kw)
                self.assertEqual(new_build, intended(kw, old_build))
                self.assertEqual(new_final, intended(kw, old_final, final=True))

    def test_resets_and_enable_switch_flags(self):
        def resets(mod):
            mod.reset_makefile_config_to_suicide()
            mod.reset_makefile_stm_config_to_suicide()

        for ci in (None, False, True):
            with self.subTest(enable_switch_flags=ci):
                views = []
                for mod, files in ((self.old, self.old_files), (sf, working_files())):
                    tree = Tree(files)
                    try:
                        def go(mod=mod):
                            resets(mod)
                            if ci is not None:
                                mod.enable_switch_flags(ci)
                        tree.call(go)
                        views.append(view(tree.snapshot()))
                    finally:
                        tree.cleanup()
                self.assertEqual(views[1], views[0])
                # the reset leaves no CM line on: CM defaults to CM_SUICIDE in stm_internal.h
                if ci is None:
                    self.assertNotIn('CM', views[1]['libstm'])


if __name__ == '__main__':
    unittest.main()
