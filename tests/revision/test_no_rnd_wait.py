"""Random-wait ablation: -DSWITCH_NO_RND_WAIT compiles switcher_run's rand() back-off out.

Every line of switcher.h that mentions rnd_wait must sit inside '#ifndef SWITCH_NO_RND_WAIT',
so the ablation build has neither the rand() call nor the loop, and the default build is as before."""
import os
import subprocess
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SWITCHER = os.path.join(ROOT, 'tinySTM', 'src', 'switcher.h')


class NoRndWaitTest(unittest.TestCase):
    def test_every_rnd_wait_line_is_guarded(self):
        guarded, seen, unguarded = False, 0, []
        with open(SWITCHER) as f:
            for no, line in enumerate(f, 1):
                s = line.strip()
                if s.startswith('#ifndef SWITCH_NO_RND_WAIT'):
                    guarded = True
                elif guarded and s.startswith('#endif'):
                    guarded = False
                elif 'rnd_wait' in s:
                    seen += 1
                    if not guarded:
                        unguarded.append(no)
        self.assertGreaterEqual(seen, 3)   # declaration, rand(), loop
        self.assertEqual(unguarded, [])

    def pp_count(self, *defs):
        """How often 'rnd_wait' is left in switcher.h after preprocessing with defs."""
        out = subprocess.run(['cc', '-E', '-P', '-x', 'c', '-DSWITCH_STM', *defs, '-ItinySTM/include',
                              '-ItinySTM/src', '-ItinySTM/libaco', '-Istamp-master/lib',
                              'tinySTM/src/switcher.h'], cwd=ROOT, capture_output=True, text=True,
                             check=True).stdout
        return out.count('rnd_wait')

    def test_unconditional_wait_per_policy(self):
        # lafpcw (7) waits inside its decision and lafpcn (8) never: neither keeps switcher_run's wait
        for p in (0, 2, 5, 6):
            self.assertEqual(self.pp_count(f'-DSCHEDULE_POLICY={p}'), 3, p)   # declaration, rand(), loop
        for p in (7, 8):
            self.assertEqual(self.pp_count(f'-DSCHEDULE_POLICY={p}'), 0, p)
        self.assertEqual(self.pp_count('-DSCHEDULE_POLICY=2', '-DSWITCH_NO_RND_WAIT'), 0)


if __name__ == '__main__':
    unittest.main()
