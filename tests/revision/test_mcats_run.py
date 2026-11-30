import os
import sys
import unittest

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
