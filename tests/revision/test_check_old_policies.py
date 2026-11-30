"""scripts/revision/check_old_policies_unchanged.sh on the clone the EPYC runbook creates
(final review 2, I-2)."""
import glob
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.dont_write_bytecode = True

SCRIPT = 'scripts/revision/check_old_policies_unchanged.sh'


def git(cwd, *args):
    return subprocess.run(['git', '-C', cwd] + list(args), capture_output=True, text=True)


class FreshCloneTest(unittest.TestCase):
    """'git clone -b revision/parco-experiments' leaves no local 'master' branch, only
    origin/master. The check's default baseline must still resolve there."""

    def setUp(self):
        self.headers = glob.glob(os.path.join(ROOT, 'tinySTM', 'libaco', '*.h'))
        if not shutil.which('gcc') or not self.headers:
            self.skipTest('needs gcc and the libaco submodule')
        sha = ''
        for ref in ('master', 'origin/master'):
            sha = git(ROOT, 'rev-parse', '--verify', '--quiet', ref + '^{commit}').stdout.strip()
            if sha:
                break
        if not sha:
            self.skipTest('this checkout knows neither master nor origin/master')
        self.tmp = tempfile.mkdtemp(prefix='t_oldpol_')
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.clone = os.path.join(self.tmp, 'SWITCH_STM')
        p = subprocess.run(['git', 'clone', '-q', ROOT, self.clone], capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        # The refs of a fresh clone of the published repository: origin/master, no local master.
        git(self.clone, 'checkout', '-q', '--detach')
        git(self.clone, 'branch', '-q', '-D', 'master')
        p = git(self.clone, 'update-ref', 'refs/remotes/origin/master', sha)
        if p.returncode != 0:
            self.skipTest('the master commit is not reachable from HEAD: ' + p.stderr.strip())
        self.assertNotEqual(git(self.clone, 'rev-parse', '--verify', '--quiet', 'master^{commit}').returncode, 0)
        for h in self.headers:                     # the submodule is not populated in the clone
            shutil.copy(h, os.path.join(self.clone, 'tinySTM', 'libaco'))
        shutil.copy(os.path.join(ROOT, SCRIPT), os.path.join(self.clone, SCRIPT))   # the script under test

    def run_check(self, *args):
        env = dict(os.environ, TMPDIR=self.tmp)
        return subprocess.run(['bash', os.path.join(self.clone, SCRIPT)] + list(args),
                              capture_output=True, text=True, env=env)

    def test_default_baseline_falls_back_to_origin_master(self):
        p = self.run_check()
        self.assertNotIn('cannot create worktree', p.stdout)
        self.assertIn('baseline: origin/master', p.stdout)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(p.stdout.strip().splitlines()[-1], 'PASS')

    def test_an_explicit_ref_is_used_as_given(self):
        p = self.run_check(os.path.join(self.tmp, 'scratch'), 'no-such-ref')
        self.assertEqual(p.returncode, 2)
        self.assertIn('cannot create worktree', p.stdout)
        self.assertIn('no-such-ref', p.stdout)


if __name__ == '__main__':
    unittest.main()
