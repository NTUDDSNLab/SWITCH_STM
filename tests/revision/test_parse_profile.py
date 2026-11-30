"""Final review m5: tables/parse_profile.py names benchmarks through simulation_function's
BENCHMARK_MAP (it used to swap low and high for vacation and kmeans)."""
import contextlib
import importlib.util
import io
import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
sys.dont_write_bytecode = True

import simulation_function as sf  # noqa: E402


def load():
    spec = importlib.util.spec_from_file_location('parse_profile_t', os.path.join(ROOT, 'tables', 'parse_profile.py'))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def profile_block(cmd, commit):
    return (f'Executing: {cmd} 8\n-----------<< PROFILE >>-----------\n'
            f'Total Commit Time: {commit} ms\nTotal Abort Time: 2 ms\nTotal Wait Time: 3 ms\n'
            'Total Switch Time: 4 ms\nTotal Other Time: 5 ms\nTotal Switch Count: 6\n'
            'Total Commit After Switch: 7\nPSCR: 0.5\n')


class ParseProfileTest(unittest.TestCase):
    def test_map_agrees_with_benchmark_map(self):
        # the ground truth this fix relies on
        self.assertIn('-n2 ', sf.BENCHMARK_MAP['vacation_low'])
        self.assertIn('-n4 ', sf.BENCHMARK_MAP['vacation_high'])
        self.assertIn('-m40 ', sf.BENCHMARK_MAP['kmeans_low'])
        self.assertIn('-m15 ', sf.BENCHMARK_MAP['kmeans_high'])
        pp = load()
        for name, cmd in sf.BENCHMARK_MAP.items():
            self.assertEqual(pp.get_benchmark_name(f'Executing: {cmd} 32'), name)
        self.assertIsNone(pp.get_benchmark_name('Executing: ./txbench/txbench -r1 -w1 -s14 -z0 -T1 -t 1'))

    def test_one_block_of_each_variant(self):
        pp = load()
        names = ['vacation_low', 'vacation_high', 'kmeans_low', 'kmeans_high']
        tmp = tempfile.mkdtemp()
        try:
            path = os.path.join(tmp, 'switch_laf_CI_TP_8.stm')
            with open(path, 'w') as f:
                for k, n in enumerate(names):
                    f.write(profile_block(sf.BENCHMARK_MAP[n], 100 + k))
            with contextlib.redirect_stdout(io.StringIO()):
                data = pp.parse_log_file(path)
        finally:
            shutil.rmtree(tmp)
        self.assertEqual([(d['Benchmark'], d['Commit']) for d in data],
                         [('vacation_low', 100), ('vacation_high', 101), ('kmeans_low', 102), ('kmeans_high', 103)])
        self.assertEqual({(d['Configuration'], d['Threads']) for d in data}, {('switch_laf_CI', 8)})


if __name__ == '__main__':
    unittest.main()
