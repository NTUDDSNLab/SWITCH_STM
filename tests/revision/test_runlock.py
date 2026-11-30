"""Final review I3: the repo-level lock against concurrent revision runs (scripts/revision/runlock.py)
and its use by rev_run.py, perturbation.py, m4_probe.py and run_epyc.sh."""
import contextlib
import fcntl
import io
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
sys.dont_write_bytecode = True

from scripts.revision import runlock  # noqa: E402

REV = os.path.join(ROOT, 'scripts', 'revision')


def read(path):
    with open(path) as f:
        return f.read()


def no_inherited_fd():
    return {k: v for k, v in os.environ.items() if k != runlock.FD_ENV}


class LockTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='runlock_')
        self.path = os.path.join(self.tmp, 'results', 'revision', '.rev_run.lock')
        self.env = no_inherited_fd()

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_default_path(self):
        self.assertEqual(runlock.LOCK_PATH, os.path.join(ROOT, 'results', 'revision', '.rev_run.lock'))

    def test_second_acquire_is_refused_with_path_and_pid(self):
        with runlock.acquire('first run', self.path, self.env) as lock:
            self.assertTrue(lock.owned)
            with open(self.path) as f:
                self.assertIn(f'pid={os.getpid()}', f.read())
            with self.assertRaises(runlock.LockHeld) as cm:
                runlock.acquire('second run', self.path, self.env)
            msg = str(cm.exception)
            self.assertIn(self.path, msg)
            self.assertIn(f'pid={os.getpid()}', msg)
            self.assertIn('first run', msg)
            # a separate process is refused too: exit 2 from the CLI check
            code = ('import sys; sys.path.insert(0, sys.argv[1]); from scripts.revision import runlock\n'
                    'try:\n    runlock.acquire("x", sys.argv[2], {})\nexcept runlock.LockHeld as e:\n'
                    '    print(e, file=sys.stderr); sys.exit(2)\n')
            p = subprocess.run([sys.executable, '-c', code, ROOT, self.path], capture_output=True, text=True)
            self.assertEqual(p.returncode, 2, p.stderr)
            self.assertIn(self.path, p.stderr)
        # released: the next one gets it
        runlock.acquire('third run', self.path, self.env).release()

    def test_inherited_fd_is_accepted_and_not_released(self):
        os.makedirs(os.path.dirname(self.path))
        parent = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT)   # as run_epyc.sh's fd
        try:
            fcntl.flock(parent, fcntl.LOCK_EX | fcntl.LOCK_NB)
            child_fd = os.dup(parent)          # what a child inherits: the same open file description
            lock = runlock.acquire('phase', self.path, {runlock.FD_ENV: str(child_fd)})
            self.assertFalse(lock.owned)
            lock.release()
            # still held by the 'parent': a fresh acquire is refused
            with self.assertRaises(runlock.LockHeld):
                runlock.acquire('intruder', self.path, self.env)
            # an env fd that is not the lock file does not count
            other = os.open(os.path.join(self.tmp, 'other'), os.O_WRONLY | os.O_CREAT)
            with self.assertRaises(runlock.LockHeld):
                runlock.acquire('intruder', self.path, {runlock.FD_ENV: str(other)})
            os.close(other)
            with self.assertRaises(runlock.LockHeld):
                runlock.acquire('intruder', self.path, {runlock.FD_ENV: 'not-a-number'})
        finally:
            os.close(parent)

    def test_cli_locks_a_shell_fd(self):
        os.makedirs(os.path.dirname(self.path))
        fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT)
        try:
            p = subprocess.run([sys.executable, os.path.join(REV, 'runlock.py'), '--fd', str(fd), '--lock-path',
                                self.path, '--pid', '4242', '--what', 'run_epyc.sh'],
                               pass_fds=(fd,), capture_output=True, text=True, env=self.env)
            self.assertEqual(p.returncode, 0, p.stderr)
            with open(self.path) as f:
                self.assertTrue(f.read().startswith('pid=4242 run_epyc.sh'))
            with self.assertRaises(runlock.LockHeld) as cm:     # held through fd after the CLI exited
                runlock.acquire('x', self.path, self.env)
            self.assertIn('pid=4242', str(cm.exception))
        finally:
            os.close(fd)


class EntryPointTest(unittest.TestCase):
    """rev_run.py, perturbation.py and m4_probe.py refuse with exit 2 while the lock is held;
    --dry-run, --estimate and --analyze-only do not take it."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='runlock_ep_')
        self.path = os.path.join(self.tmp, '.rev_run.lock')
        self.patch = mock.patch.object(runlock, 'LOCK_PATH', self.path)
        self.patch.start()
        self.envp = mock.patch.dict(os.environ, {}, clear=False)
        self.envp.start()
        os.environ.pop(runlock.FD_ENV, None)
        self.cwd = os.getcwd()

    def tearDown(self):
        os.chdir(self.cwd)
        self.envp.stop()
        self.patch.stop()
        shutil.rmtree(self.tmp)

    @staticmethod
    def boom(*a, **k):
        raise AssertionError('must not run while the lock is held')

    def test_rev_run(self):
        from scripts.revision import rev_run
        with runlock.acquire('campaign', self.path, {}), mock.patch.object(rev_run, 'do_experiment', self.boom):
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                rc = rev_run.main(['rev_run.py', 'E8', '--profile', 'local'])
            self.assertEqual(rc, rev_run.RC_REFUSED)
            self.assertIn(self.path, err.getvalue())
            self.assertIn(f'pid={os.getpid()}', err.getvalue())
            calls = []
            with mock.patch.object(rev_run, 'do_experiment', lambda exp, args, argv: calls.append(exp) or 0), \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(rev_run.main(['rev_run.py', 'E8', 'E1', '--profile', 'local', '--dry-run']), 0)
                self.assertEqual(rev_run.main(['rev_run.py', 'E8', '--profile', 'local', '--estimate']), 0)
            self.assertEqual(calls, ['E8', 'E1'])
        # not held: the run proceeds and releases the lock when it returns
        seen = []

        def fake(exp, args, argv):
            with self.assertRaises(runlock.LockHeld):        # held during the phase
                runlock.acquire('other', self.path, {})
            seen.append(exp)
            return 0
        with mock.patch.object(rev_run, 'do_experiment', fake):
            self.assertEqual(rev_run.main(['rev_run.py', 'E8', '--profile', 'local']), 0)
        self.assertEqual(seen, ['E8'])
        runlock.acquire('after', self.path, {}).release()

    def test_perturbation(self):
        from scripts.revision import perturbation, rev_run
        out = os.path.join(self.tmp, 'pert')
        with runlock.acquire('campaign', self.path, {}), \
                mock.patch.object(rev_run, 'Builder', self.boom), \
                mock.patch.object(rev_run, 'run_command', self.boom), \
                mock.patch.object(perturbation.revlib, 'write_meta', self.boom):
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                rc = perturbation.main(['perturbation.py', '--out', out, '--bench', 'intruder'])
        self.assertEqual(rc, 2)
        self.assertIn(self.path, err.getvalue())

    def test_m4_probe(self):
        from scripts.revision import m4_probe, rev_run
        out = os.path.join(self.tmp, 'm4')
        with runlock.acquire('campaign', self.path, {}), \
                mock.patch.object(rev_run, 'Builder', self.boom), \
                mock.patch.object(rev_run, 'run_command', self.boom), \
                mock.patch.object(m4_probe.revlib, 'write_meta', self.boom):
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                rc = m4_probe.main(['m4_probe.py', '--out', out])
        self.assertEqual(rc, 2)
        self.assertIn(self.path, err.getvalue())


STUB_REV_RUN = r'''#!/usr/bin/env python3
import os, sys, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from scripts.revision import runlock
args = sys.argv[1:]
if '--estimate' in args or '--dry-run' in args:
    print('STUB ' + ' '.join(args))
    sys.exit(0)
try:
    lock = runlock.acquire('stub rev_run.py ' + ' '.join(args))
except runlock.LockHeld as e:
    print(f'REFUSED: {e}', file=sys.stderr)
    sys.exit(2)
with open(os.environ['STUB_LOG'], 'a') as f:
    f.write(f'{args[0]} start\n')
time.sleep(float(os.environ.get('STUB_SLEEP', '0')))
with open(os.environ['STUB_LOG'], 'a') as f:
    f.write(f'{args[0]} end\n')
'''


class RunEpycLockTest(unittest.TestCase):
    """run_epyc.sh holds the lock for the whole campaign; its phases (a stub rev_run.py that takes
    the lock like the real one) still run; a second run_epyc.sh or rev_run.py is refused."""

    def test_campaign_lock(self):
        tmp = tempfile.mkdtemp(prefix='runlock_epyc_')
        try:
            rev = os.path.join(tmp, 'scripts', 'revision')
            os.makedirs(rev)
            for d in (os.path.join(tmp, 'scripts'), rev):
                open(os.path.join(d, '__init__.py'), 'w').close()
            for f in ('run_epyc.sh', 'runlock.py'):
                shutil.copy(os.path.join(REV, f), rev)
            with open(os.path.join(rev, 'rev_run.py'), 'w') as f:
                f.write(STUB_REV_RUN)
            log = os.path.join(tmp, 'stub.log')
            env = dict(no_inherited_fd(), STUB_LOG=log, STUB_SLEEP='2')
            epyc = ['bash', os.path.join(rev, 'run_epyc.sh')]
            a = subprocess.Popen(epyc + ['--only', 'E8,E1'], env=env, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, text=True)
            try:
                for _ in range(200):
                    if os.path.exists(log) and 'E8 start' in read(log):
                        break
                    time.sleep(0.05)
                self.assertIn('E8 start', read(log))
                lock = os.path.join(tmp, 'results', 'revision', '.rev_run.lock')
                b = subprocess.run(epyc + ['--only', 'E8'], env=env, capture_output=True, text=True)
                self.assertEqual(b.returncode, 2, b.stdout + b.stderr)
                self.assertIn(lock, b.stderr)
                self.assertIn(f'pid={a.pid}', b.stderr)
                c = subprocess.run([sys.executable, os.path.join(rev, 'rev_run.py'), 'E3', '--profile', 'epyc'],
                                   env=env, capture_output=True, text=True)
                self.assertEqual(c.returncode, 2, c.stdout + c.stderr)
                self.assertIn(lock, c.stderr)
                d = subprocess.run(epyc + ['--dry-run', '--only', 'E8'], env=env, capture_output=True, text=True)
                self.assertEqual(d.returncode, 0, d.stdout + d.stderr)      # a dry run is not refused
            finally:
                out, err = a.communicate(timeout=60)
            self.assertEqual(a.returncode, 0, out + err)
            self.assertEqual(read(log).split('\n'), ['E8 start', 'E8 end', 'E1 start', 'E1 end', ''])
            # released when the campaign ends
            c = subprocess.run([sys.executable, os.path.join(rev, 'rev_run.py'), 'E3', '--profile', 'epyc'],
                               env=dict(env, STUB_SLEEP='0'), capture_output=True, text=True)
            self.assertEqual(c.returncode, 0, c.stderr)
        finally:
            shutil.rmtree(tmp)


if __name__ == '__main__':
    unittest.main()
