"""scripts/revision/cpusel.py: the REV_PIN_CPU / REV_PIN_CPU2 override (Task 11)."""
import os
import subprocess
import sys
import unittest

sys.dont_write_bytecode = True
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from scripts.revision import cpusel  # noqa: E402

LSCPU = """CPU CORE MAXMHZ
0 0 5500.0000
1 0 5500.0000
8 4 5800.0000
9 4 5800.0000
10 5 5800.0000
11 5 5800.0000
12 6 5500.0000
"""

# max-MAXMHZ group = core 4 only (CPUs 8 and its SMT sibling 9)
LSCPU_ONE_CORE_TOP = """CPU CORE MAXMHZ
0 0 5500.0000
1 0 5500.0000
8 4 5800.0000
9 4 5800.0000
12 6 5500.0000
"""


class CpuselOverrideTest(unittest.TestCase):
    def test_no_override(self):
        self.assertEqual(cpusel.override(8, 10, {}), (8, 10))

    def test_override_cpu_only(self):
        self.assertEqual(cpusel.override(8, 10, {'REV_PIN_CPU': '12'}), (12, 10))

    def test_override_both(self):
        self.assertEqual(cpusel.override(8, 10, {'REV_PIN_CPU': '12', 'REV_PIN_CPU2': '14'}), (12, 14))

    def test_single_core_top_group_without_override(self):
        # pick() returns (c, c) when the max-MAXMHZ group is one core (module docstring);
        # without an override that must pass through unchanged, in the API and the CLI
        self.assertEqual(cpusel.override(5, 5, {}), (5, 5))
        self.assertEqual(cpusel.pick(LSCPU_ONE_CORE_TOP), (8, 8))
        script = os.path.join(ROOT, 'scripts', 'revision', 'cpusel.py')
        env = {k: v for k, v in os.environ.items() if k not in ('REV_PIN_CPU', 'REV_PIN_CPU2')}
        p = subprocess.run([sys.executable, script], input=LSCPU_ONE_CORE_TOP, capture_output=True,
                           text=True, env=env)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(p.stdout.split(), ['8', '8'])

    def test_override_equal_to_partner_needs_cpu2(self):
        with self.assertRaises(ValueError):
            cpusel.override(8, 10, {'REV_PIN_CPU': '10'})

    def test_garbage_rejected(self):
        with self.assertRaises(ValueError):
            cpusel.override(8, 10, {'REV_PIN_CPU': 'x'})

    def test_cli_honours_override(self):
        script = os.path.join(ROOT, 'scripts', 'revision', 'cpusel.py')
        env = dict(os.environ)
        env.pop('REV_PIN_CPU', None)
        env.pop('REV_PIN_CPU2', None)
        out = subprocess.run([sys.executable, script], input=LSCPU, capture_output=True, text=True,
                             env=env).stdout.split()
        self.assertEqual(out, ['8', '10'])
        env.update(REV_PIN_CPU='12', REV_PIN_CPU2='0')
        out = subprocess.run([sys.executable, script], input=LSCPU, capture_output=True, text=True,
                             env=env).stdout.split()
        self.assertEqual(out, ['12', '0'])


if __name__ == '__main__':
    unittest.main()
