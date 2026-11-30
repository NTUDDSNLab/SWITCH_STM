#!/usr/bin/env python3
"""Repo-level lock against concurrent revision runs (final review I3).

Two runs at once would share the machine (and rewrite the same config files): if they build the
same configuration, both record valid-looking but slowed runs. So every real invocation of
rev_run.py, perturbation.py and m4_probe.py (not --dry-run, --estimate or --analyze-only) holds an
exclusive, non-blocking flock(2) on <repo>/results/revision/.rev_run.lock for its whole run, and
writes 'pid=<pid> <what> since <date>' into it. While the lock is held, another invocation is
refused (exit 2) with the lock file and the holder written there.

run_epyc.sh holds the same lock for the whole campaign, so that a second campaign cannot start
between two phases. It opens the lock file on a shell fd, locks it with this script's CLI and
exports REV_RUN_LOCK_FD=<fd>. Its rev_run.py children inherit the fd, which is the same open file
description as the campaign's lock; acquire() accepts it (flock on it succeeds) instead of taking
a second lock, and never unlocks it. Any other process opens the file anew and is refused. The
lock goes away with its holder (flock is released when the last fd of the description closes),
so a crashed run leaves no stale lock; a stale pid line in the file is just overwritten.

  runlock.py --path                                   print the lock file's path
  runlock.py --fd N [--lock-path P] --pid PID --what TEXT
                                                      lock the inherited fd N (opened on the lock
                                                      file); exit 0, or 2 if another run holds it
"""
import argparse
import fcntl
import os
import sys
import time

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
LOCK_PATH = os.path.join(REPO_ROOT, 'results', 'revision', '.rev_run.lock')
FD_ENV = 'REV_RUN_LOCK_FD'
EXIT_HELD = 2


class LockHeld(Exception):
    """Another revision run holds the lock."""


def holder(path):
    """What the current holder wrote into the lock file ('' if nothing readable)."""
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return ''


def _same_file(fd, path):
    try:
        a, b = os.fstat(fd), os.stat(path)
    except OSError:
        return False
    return (a.st_dev, a.st_ino) == (b.st_dev, b.st_ino)


def _lock(fd, path):
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        who = holder(path)
        raise LockHeld(f'another revision run holds the lock {path} '
                       f'({who if who else "holder PID unknown"}); wait for it to end or stop it') from None


def _write_holder(fd, pid, what):
    os.ftruncate(fd, 0)
    os.lseek(fd, 0, os.SEEK_SET)
    os.write(fd, f'pid={pid} {what} since {time.strftime("%Y-%m-%d %H:%M:%S")}\n'.encode())


class Lock:
    """A held lock. owned=False: the fd was inherited from run_epyc.sh, which keeps holding it."""

    def __init__(self, fd, path, owned):
        self.fd, self.path, self.owned = fd, path, owned

    def release(self):
        if self.fd is None:
            return
        if self.owned:
            fcntl.flock(self.fd, fcntl.LOCK_UN)
            os.close(self.fd)
        # inherited: no LOCK_UN, which would release the campaign's lock (same description)
        self.fd = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.release()

    def __del__(self):          # a caller that keeps the lock in a local releases it on return
        try:
            self.release()
        except OSError:
            pass


def acquire(what, path=None, env=None):
    """Take the lock for this process (or accept the one inherited through REV_RUN_LOCK_FD).
    Raises LockHeld if another run holds it."""
    path = path or LOCK_PATH
    env = os.environ if env is None else env
    inherited = env.get(FD_ENV)
    if inherited:
        try:
            fd = int(inherited)
        except ValueError:
            fd = -1
        if fd >= 0 and _same_file(fd, path):
            _lock(fd, path)              # succeeds only if fd's description is the holder
            return Lock(fd, path, owned=False)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o644)
    try:
        _lock(fd, path)
    except LockHeld:
        os.close(fd)
        raise
    _write_holder(fd, os.getpid(), what)
    return Lock(fd, path, owned=True)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--path', action='store_true', help='print the lock file path and exit')
    ap.add_argument('--fd', type=int, help='inherited fd opened on the lock file (run_epyc.sh)')
    ap.add_argument('--lock-path', default=None, help=argparse.SUPPRESS)
    ap.add_argument('--pid', type=int, default=None, help='PID to record (default: the parent)')
    ap.add_argument('--what', default='', help='description to record')
    args = ap.parse_args(argv)
    path = args.lock_path or LOCK_PATH
    if args.path:
        print(path)
        return 0
    if args.fd is None:
        ap.error('--fd or --path is required')
    if not _same_file(args.fd, path):
        print(f'runlock.py: fd {args.fd} is not open on {path}', file=sys.stderr)
        return EXIT_HELD
    try:
        _lock(args.fd, path)
    except LockHeld as e:
        print(f'REFUSED: {e}', file=sys.stderr)
        return EXIT_HELD
    _write_holder(args.fd, args.pid if args.pid is not None else os.getppid(), args.what)
    return 0


if __name__ == '__main__':
    sys.exit(main())
