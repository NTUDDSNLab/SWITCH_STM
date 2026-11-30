import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from scripts.revision.check_swdbg import parse_swdbg  # noqa: E402

SAMPLE = """CONFIG: SWITCH_STM=1 POLICY=2 CMAX=5 CI=0 CM=SUICIDE SWDBG=1
Time = 1.234
SWDBG resumes=10,0,3,0,7 unswitchable_excl=42 max_bypass=17 destroyed_unfinished=0 prechecks=5 precheck_hits=2 fallbacks=1
"""


class SwdbgParseTest(unittest.TestCase):
    def test_parse_swdbg(self):
        d = parse_swdbg(SAMPLE)
        self.assertEqual(d['resumes'], [10, 0, 3, 0, 7])
        self.assertEqual(d['unswitchable_excl'], 42)
        self.assertEqual(d['max_bypass'], 17)
        self.assertEqual(d['destroyed_unfinished'], 0)
        self.assertEqual(d['prechecks'], 5)
        self.assertEqual(d['precheck_hits'], 2)
        self.assertEqual(d['fallbacks'], 1)

    def test_parse_swdbg_single_coroutine(self):
        d = parse_swdbg('SWDBG resumes=3 unswitchable_excl=0 max_bypass=0 '
                        'destroyed_unfinished=0 prechecks=0 precheck_hits=0 fallbacks=0\n')
        self.assertEqual(d['resumes'], [3])

    def test_missing_swdbg_raises(self):
        with self.assertRaises(ValueError):
            parse_swdbg('CONFIG: SWITCH_STM=1\nTime = 1.0\n')


if __name__ == '__main__':
    unittest.main()
