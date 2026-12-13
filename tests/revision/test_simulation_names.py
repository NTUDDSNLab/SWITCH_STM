"""Final review I5 and m7: simulation.py's log names with the -cmax/-latency/-tput/-swdbg modifiers,
and tables/generate_csv.py's chunking of a txbench block.

simulation.py runs in-process (runpy) in a temp directory holding copies of the three config
files at HEAD, with make (subprocess.run) and the benchmark runs (run_tests) stubbed, so the real
simulate_* functions compute the log names without building or running anything."""
import argparse
import contextlib
import csv
import importlib.util
import io
import os
import runpy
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
from scripts.revision import experiments as ex  # noqa: E402

SIMULATION = os.path.join(ROOT, 'simulation.py')
CONFIG_FILES = ['tinySTM/Makefile', 'stamp-master/common/Makefile.stm', 'tinySTM/include/param.h']
BASELINES = ['suicide', 'polka', 'shrink', 'ats']


class _Stop(Exception):
    pass


class SimulationHarness:
    def __init__(self):
        self.tmp = tempfile.mkdtemp(prefix='simnames_')
        for path in CONFIG_FILES:
            os.makedirs(os.path.join(self.tmp, os.path.dirname(path)), exist_ok=True)
            text = subprocess.run(['git', 'show', f'HEAD:{path}'], cwd=ROOT, capture_output=True,
                                  text=True, check=True).stdout
            with open(os.path.join(self.tmp, path), 'w') as f:
                f.write(text)

    def cleanup(self):
        shutil.rmtree(self.tmp)

    def _exec(self, argv, stop_at_parse=False):
        seen, parsers = [], []

        def fake_run_tests(log_file='output.stm', threads=16, benchmarks=None, RSS=False):
            seen.append(os.path.basename(log_file))

        class Done:
            stdout, returncode = '', 0

        real_parse = argparse.ArgumentParser.parse_args

        def capture_parse(parser, *a, **k):
            parsers.append(parser)
            if stop_at_parse:
                raise _Stop()
            return real_parse(parser, *a, **k)

        cwd = os.getcwd()
        os.chdir(self.tmp)
        try:
            with mock.patch.object(sf, 'run_tests', fake_run_tests), \
                    mock.patch.object(sf.subprocess, 'run', lambda *a, **k: Done()), \
                    mock.patch.object(argparse.ArgumentParser, 'parse_args', capture_parse), \
                    mock.patch.object(sys, 'argv', ['simulation.py'] + argv), \
                    contextlib.redirect_stdout(io.StringIO()):
                try:
                    runpy.run_path(SIMULATION, run_name='__main__')
                except _Stop:
                    pass
        finally:
            os.chdir(cwd)
        return seen, parsers

    def log_names(self, *args):
        return self._exec(list(args) + ['-threads_list', '32', '-log_path', 'log'])[0]

    def config_labels(self):
        """Every '[Configuration] Run <label> simulation' flag of simulation.py's argparse list."""
        _, parsers = self._exec([], stop_at_parse=True)
        return [a.option_strings[0][1:] for a in parsers[0]._actions
                if a.help and a.help.startswith('[Configuration] Run')]


def old_name(label, threads=32):
    """The log name before I5: baselines '<label>_<T>.stm'; switch labels drop _TP."""
    if label in BASELINES:
        return f'{label}_{threads}.stm'
    return f"{label.replace('_TP', '')}_{threads}.stm"


class SimulationLogNameTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.h = SimulationHarness()
        cls.labels = cls.h.config_labels()

    @classmethod
    def tearDownClass(cls):
        cls.h.cleanup()

    def test_label_list(self):
        self.assertIn('suicide', self.labels)
        self.assertIn('switch_lafb_CI_TP', self.labels)
        self.assertIn('switch_lafpcw_CI', self.labels)
        self.assertIn('switch_lafpcn_CI_TP', self.labels)
        self.assertEqual(len(self.labels), 4 + 13 + 20)       # baselines, rnd/seq/laf/maf, new

    def test_old_labels_unchanged_without_modifiers(self):
        for label in self.labels:
            self.assertEqual(self.h.log_names('-' + label), [old_name(label)], label)
            self.assertEqual(self.h.log_names('-' + label, '-cmax', '5'), [old_name(label)], label)

    def test_profile_and_time_profile_names_unchanged(self):
        self.assertEqual(self.h.log_names('-suicide', '-time_profile'), ['suicide_TP_32.stm'])
        self.assertEqual(self.h.log_names('-switch_laf_CI', '-profile'), ['switch_laf_CI_Profile_32.stm'])
        self.assertEqual(self.h.log_names('-switch_laf_CI', '-time_profile'), ['switch_laf_CI_32.stm'])

    def test_each_modifier_adds_its_suffix(self):
        cases = [
            (['-switch_laf_CI', '-cmax', '1'], 'switch_laf_CI_cmax1_32.stm'),
            (['-switch_lafpc', '-cmax', '16'], 'switch_lafpc_cmax16_32.stm'),
            (['-switch_lafpc', '-latency'], 'switch_lafpc_LAT_32.stm'),
            (['-switch_rnd_CI_TP', '-tput'], 'switch_rnd_CI_TS_32.stm'),
            (['-switch_maf', '-swdbg'], 'switch_maf_SWDBG_32.stm'),
            (['-suicide', '-latency'], 'suicide_LAT_32.stm'),
            (['-polka', '-tput'], 'polka_TS_32.stm'),
            (['-shrink', '-swdbg'], 'shrink_SWDBG_32.stm'),
            (['-ats', '-latency'], 'ats_LAT_32.stm'),
            # fixed order, whatever the order of the flags
            (['-switch_rnd_CI', '-swdbg', '-tput', '-latency', '-cmax', '9'],
             'switch_rnd_CI_cmax9_LAT_TS_SWDBG_32.stm'),
            # before _TP / _Profile, so parse_profile.py still strips _TP
            (['-suicide', '-time_profile', '-latency'], 'suicide_LAT_TP_32.stm'),
            (['-switch_laf_CI', '-profile', '-cmax', '1', '-latency'], 'switch_laf_CI_cmax1_LAT_Profile_32.stm'),
            # cmax only changes switch builds
            (['-suicide', '-cmax', '1'], 'suicide_32.stm'),
            (['-ats', '-cmax', '2', '-swdbg'], 'ats_SWDBG_32.stm'),
        ]
        for args, want in cases:
            self.assertEqual(self.h.log_names(*args), [want], args)

    def test_cmax_suffix_matches_run_tag(self):
        for label, cmax in (('switch_laf_CI', 1), ('switch_lafpc_CI', 9), ('switch_rnd', 5)):
            policy, ci = ex.parse_label(label)
            tag = ex.Run(label, policy, ci, cmax, [], 'intruder', sf.BENCHMARK_MAP['intruder'], 32).tag
            self.assertEqual(sf.log_label(label, cmax), tag)
        self.assertEqual(sf.log_label('suicide', None, ['SWITCH_STM_DEBUG_STATS', 'STM_LATENCY_PROFILE']),
                         'suicide_LAT_SWDBG')

    def test_config_files_were_edited_in_the_copy_only(self):
        p = subprocess.run(['git', 'status', '--porcelain', '--'] + CONFIG_FILES, cwd=ROOT,
                           capture_output=True, text=True)
        self.assertEqual(p.stdout, '')


def load_generate_csv():
    spec = importlib.util.spec_from_file_location('gen_csv_t', os.path.join(ROOT, 'tables', 'generate_csv.py'))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class GenerateCsvTxbenchTest(unittest.TestCase):
    """m7: a txbench block must not be absorbed into the preceding benchmark's chunk."""

    def test_txbench_block_is_its_own_chunk(self):
        gc = load_generate_csv()
        log = ('Executing: ./genome/genome -g16384 -s64 -n16777216 -t 32\n'
               'Creating gene and segments... CONFIG: SWITCH_STM=0\nSegmentation fault\n'
               'Executing: ./txbench/txbench -r8 -w8 -s14 -z0 -T1000000 -t 32\n'
               'txbench verify: PASS\nTime = 1.234\ncommitted:100, aborted:5\n'
               'Executing: ./vacation/vacation -n4 -q60 -u90 -r1048576 -t4194304 -c 32\n'
               'Killed\n'
               'Executing: ./unknown/unknown -x 32\nTime = 9.999\n'
               'Executing: ./yada/yada -a15 -i yada/inputs/ttimeu1000000.2 -t 32\n'
               'Elapsed time    = 2.000 seconds\n')
        tmp = tempfile.mkdtemp()
        try:
            os.makedirs(os.path.join(tmp, 'log'))
            with open(os.path.join(tmp, 'log', 'suicide_32.stm'), 'w') as f:
                f.write(log)
            out = os.path.join(tmp, 'out.csv')
            with contextlib.redirect_stdout(io.StringIO()):
                gc.parse_log_files(os.path.join(tmp, 'log'), out)
            with open(out, newline='') as f:
                rows = {r['Benchmark']: r for r in csv.DictReader(f)}
        finally:
            shutil.rmtree(tmp)
        self.assertNotIn('genome', rows)               # crashed: no time of its own
        self.assertNotIn('vacation_high', rows)        # killed: the unknown block's time is not its
        self.assertEqual(rows['txbench']['Avg Execution Time (s)'], '1.2340')
        self.assertEqual(rows['txbench']['Avg Commits'], '100.0')
        self.assertEqual(rows['yada']['Avg Execution Time (s)'], '2.0000')
        self.assertEqual(set(rows), {'txbench', 'yada'})


if __name__ == '__main__':
    unittest.main()
