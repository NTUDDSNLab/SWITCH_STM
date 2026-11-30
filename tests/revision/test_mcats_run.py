import contextlib
import io
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from scripts.revision import mcats_run  # noqa: E402
from scripts.revision.inputs import LONG_INPUTS  # noqa: E402

SAMPLE = """CONFIG: MCATS=1 TS=1 TX_PER_CYCLE=1000 INIT_ADMITTED=8
Threads: 4\tElapsed time: 1.5\tCommits: 30\tAborts: 3
TS_BEGIN interval_us=10000
TS 10000 10 1 8 0
TS 20000 25 2 7 3
TS 25000 30 3 7 4
TS_END
TS_CPU_US=1234
"""

MAKEFILE = """# Enable MCATS
#DEFINES += -DSTM_MCATS
DEFINES += -USTM_MCATS
# DEFINES += -DSTM_THROUGHPUT_SAMPLE
DEFINES += -USTM_THROUGHPUT_SAMPLE
"""


class ParseTsTest(unittest.TestCase):
    def test_parse(self):
        ts = mcats_run.parse_ts(SAMPLE)
        self.assertEqual(ts['interval_us'], 10000)
        self.assertEqual(ts['cpu_us'], 1234)
        self.assertEqual(ts['rows'][0], (10000, 10, 1, 8, 0))
        self.assertEqual(ts['rows'][-1][1], 30)
        self.assertEqual([r[4] for r in ts['rows']], [0, 3, 4])

    def test_no_ts(self):
        self.assertIsNone(mcats_run.parse_ts("Threads: 4\tElapsed time: 1.5\n"))


class ToggleTest(unittest.TestCase):
    def test_on_off_roundtrip(self):
        on = mcats_run.toggle_define(MAKEFILE, 'STM_THROUGHPUT_SAMPLE', True)
        self.assertIn('\nDEFINES += -DSTM_THROUGHPUT_SAMPLE\n', on)
        self.assertIn('\n# DEFINES += -USTM_THROUGHPUT_SAMPLE\n', on)
        self.assertIn('\nDEFINES += -USTM_MCATS\n', on)  # untouched
        off = mcats_run.toggle_define(on, 'STM_THROUGHPUT_SAMPLE', False)
        self.assertEqual(off, MAKEFILE)

    def test_missing_line_raises(self):
        with self.assertRaises(RuntimeError):
            mcats_run.toggle_define("nothing\n", 'STM_THROUGHPUT_SAMPLE', True)


class CommandTest(unittest.TestCase):
    STD = {'intruder': 'stamp/intruder/intruder -a10 -l128 -n262144 -s1 -t',
           'kmeans_low': 'stamp/kmeans/kmeans -m40 -i stamp/kmeans/inputs/x.txt -p'}

    def test_standard(self):
        cmd = mcats_run.build_command('intruder', 8, self.STD, False, '/m')
        self.assertEqual(cmd, '/m/stamp/intruder/intruder -a10 -l128 -n262144 -s1 -t8')

    def test_input_paths_made_absolute(self):
        cmd = mcats_run.build_command('kmeans_low', 4, self.STD, False, '/m')
        self.assertIn('-i /m/stamp/kmeans/inputs/x.txt', cmd)

    def test_long(self):
        cmd = mcats_run.build_command('vacation_high', 16, self.STD, True, '/m')
        self.assertEqual(cmd, '/m/stamp/vacation/vacation ' + LONG_INPUTS['vacation_high'] + '16')

    def test_unknown(self):
        with self.assertRaises(KeyError):
            mcats_run.build_command('nope', 4, self.STD, False, '/m')
        with self.assertRaises(KeyError):
            mcats_run.build_command('kmeans_low', 4, self.STD, True, '/m')


def conf_tree(confs):
    """A fake MCATS tree: {folder: text} -> stamp/<folder>/mcats_conf.txt."""
    root = tempfile.mkdtemp(prefix='mcats_conf_')
    for folder, text in confs.items():
        os.makedirs(os.path.join(root, 'stamp', folder))
        with open(os.path.join(root, 'stamp', folder, 'mcats_conf.txt'), 'w') as f:
            f.write(text)
    return root


class ConfTest(unittest.TestCase):
    """Final review I2 (ruling R30): the per-benchmark mcats_conf.txt, as stmMCATS's own
    run_experiments.py copies it, with the root MCATS_CONF as the fallback."""

    def setUp(self):
        self.root = conf_tree({'bayes': 'TX_PER_CYCLE=10 INITIAL_MAX_ADMITTED_TX=8\n',
                               'kmeans': 'TX_PER_CYCLE=1000 INITIAL_MAX_ADMITTED_TX=8\n',
                               'vacation': 'TX_PER_CYCLE=777 INITIAL_MAX_ADMITTED_TX=3\n'})

    def tearDown(self):
        shutil.rmtree(self.root)

    def test_per_benchmark_file(self):
        c = mcats_run.conf_for('bayes', self.root)
        self.assertEqual(c['source'], 'stamp/bayes/mcats_conf.txt')
        self.assertEqual(c['values'], {'TX_PER_CYCLE': '10', 'INITIAL_MAX_ADMITTED_TX': '8'})
        self.assertEqual(c['text'], 'TX_PER_CYCLE=10 INITIAL_MAX_ADMITTED_TX=8\n')

    def test_folder_of_variants_and_long_inputs(self):
        # as run_experiments.py: bench['name'].split('_')[0]
        for bench in ('vacation_low', 'vacation_high', 'vacation_high_long'):
            c = mcats_run.conf_for(bench, self.root)
            self.assertEqual((c['source'], c['values']['TX_PER_CYCLE']),
                             ('stamp/vacation/mcats_conf.txt', '777'), bench)
        self.assertEqual(mcats_run.conf_for('kmeans_high', self.root)['source'], 'stamp/kmeans/mcats_conf.txt')

    def test_fallback_to_root_conf(self):
        for bench in ('genome', 'genome_long', 'labyrinth'):
            c = mcats_run.conf_for(bench, self.root)
            self.assertEqual(c['source'], 'MCATS_CONF', bench)
            self.assertEqual(c['text'], mcats_run.MCATS_CONF)
            self.assertEqual(c['values'], {'TX_PER_CYCLE': '1000', 'INITIAL_MAX_ADMITTED_TX': '8'})

    def test_write_conf(self):
        rundir = os.path.join(self.root, 'rundir')
        os.makedirs(rundir)
        for bench, want in (('bayes', 'TX_PER_CYCLE=10'), ('genome', 'TX_PER_CYCLE=1000'),
                            ('bayes', 'TX_PER_CYCLE=10')):
            c = mcats_run.write_conf(rundir, bench, self.root)
            with open(os.path.join(rundir, 'mcats_conf.txt')) as f:
                text = f.read()
            self.assertEqual(text, c['text'])
            self.assertIn(want, text)

    @unittest.skipUnless(os.path.isdir(os.path.join(mcats_run.MCATS_DIR, 'stamp')), 'no MCATS tree')
    def test_real_tree_bayes_labyrinth_10(self):
        for bench in ('bayes', 'labyrinth'):
            c = mcats_run.conf_for(bench)
            self.assertEqual((c['source'], c['values']['TX_PER_CYCLE']),
                             (f'stamp/{bench}/mcats_conf.txt', '10'), bench)
        for bench in ('yada', 'intruder', 'kmeans_low', 'kmeans_high', 'vacation_low', 'vacation_high',
                      'genome', 'ssca2', 'intruder_long', 'vacation_high_long', 'genome_long'):
            self.assertEqual(mcats_run.conf_for(bench)['values']['TX_PER_CYCLE'], '1000', bench)

    def test_cli_writes_the_conf_of_each_benchmark(self):
        seen = []

        def fake_run_one(cmd, cwd, timeout=mcats_run.TIMEOUT):
            with open(os.path.join(cwd, 'mcats_conf.txt')) as f:
                seen.append((cmd.split()[0].rsplit('/', 1)[1], f.read()))
            return 'CONFIG: MCATS=1\nThreads: 1\tElapsed time: 0.1\tCommits: 1\n', 'ok'

        std = {'bayes': 'stamp/bayes/bayes -t', 'genome': 'stamp/genome/genome -t'}
        out = os.path.join(self.root, 'out')
        with mock.patch.object(mcats_run, 'run_one', fake_run_one), \
                mock.patch.object(mcats_run, 'load_standard_benchmarks', lambda d: std), \
                mock.patch.object(mcats_run.revlib, 'write_meta') as wm, \
                contextlib.redirect_stdout(io.StringIO()):
            rc = mcats_run.main(['--threads', '1', '--bench', 'bayes genome', '--no-build',
                                 '--mcats-dir', self.root, '--out', out])
        self.assertEqual(rc, 0)
        self.assertEqual(seen, [('bayes', 'TX_PER_CYCLE=10 INITIAL_MAX_ADMITTED_TX=8\n'),
                                ('genome', mcats_run.MCATS_CONF)])
        meta_extra = wm.call_args[0][2]
        self.assertEqual(meta_extra['mcats_conf']['per_bench']['bayes']['TX_PER_CYCLE'], '10')
        self.assertEqual(meta_extra['mcats_conf']['per_bench']['genome']['source'], 'MCATS_CONF')


class RunOneTest(unittest.TestCase):
    def test_timeout_recorded(self):
        out, status = mcats_run.run_one('echo hi; sleep 30', '.', timeout=1)
        self.assertEqual(status, 'timeout')
        self.assertIn('hi', out)

    def test_nonzero_exit(self):
        out, status = mcats_run.run_one('exit 3', '.')
        self.assertEqual(status, 'exit=3')


if __name__ == '__main__':
    unittest.main()
