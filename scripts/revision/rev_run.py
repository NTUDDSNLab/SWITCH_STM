#!/usr/bin/env python3
"""Run one PARCO revision experiment (spec §6, §7) from the registry in experiments.py.

Usage:
  rev_run.py <exp> --profile local|epyc [--runs N] [--resume [--resume-across-commits]]
             [--dry-run] [--threads "T ..."] [--bench "B ..."] [--default-policy LABEL]
             [--out-root DIR]
  rev_run.py <exp> [<exp> ...] --profile epyc --estimate [--resume]

Runs are grouped by build configuration (one rebuild each, through simulation_function's
simulate_*(simulation_times=0), or mcats_run.build for MCATS). An interleaved phase
(experiments.INTERLEAVED: E9cmax) instead goes round by round: a round builds every configuration
and runs one repetition of its runs, so the configurations alternate over the phase. Each run's output is appended to
<out-root>/<exp>/<host>/<label>_<threads>.stm in run_tests' format ('Executing: <cmd>' + output,
plus 'RUN_FAILED: <status> cmd=<cmd>' after a crash, a non-zero exit or the 600 s timeout).
After every run the CONFIG: line is compared with the label's expected configuration; a
mismatch (or a successful run without a CONFIG: line) moves the block to rejected/ and aborts
the phase. CONFIG: comes from libstm; for STAMP, every build's compile lines in build/<tag>.log
must carry exactly the label's -D flags (SWITCH_STM, CONTENTION_INTENSITY, EPOCH_GC for policies
>= 4, SHRINK_ENABLE, the instrumentation flags, never SWITCH_STM_TIME_PROFILE), or the phase
aborts the same way. A complete run is a block with the program's time line, no RUN_FAILED, and the
built-in check where there is one (txbench verify: PASS, genome not 'Sequence matches gene: no',
MCATS 'Commits:'). --resume counts complete runs per (label, bench, threads) and runs only the
shortfall; without --resume the phase refuses to start if it already has results.
Existing results count only if meta.json says runner=scripts/revision/rev_run.py; anything else
(e.g. logs from simulation.py or an earlier task) is refused, with or without --resume. --resume
also refuses a directory last written at another SwitchSTM commit unless
--resume-across-commits is given (a phase with nothing left to run is not refused for that).
Also written: meta.json (+ meta_history.jsonl), runs.jsonl (one record per execution, with
wall time, status and the SwitchSTM commit), summary.json (complete and failed blocks per
run), build/<label>.log. An MCATS run gets its benchmark's own mcats_conf.txt
(mcats_run.conf_for: stmMCATS's stamp/<folder>/mcats_conf.txt, else MCATS_CONF), recorded as
'mcats_conf' in its runs.jsonl record and, per benchmark, in meta.json.

--threads replaces the thread count of every run (duplicates dropped); --bench keeps only the
named benchmarks. The three config files (tinySTM/Makefile, stamp-master/common/Makefile.stm,
tinySTM/include/param.h) are restored with 'git checkout' before every build, and when the
phase ends or is interrupted; if they differ from HEAD before the first restore, their diff is
saved to config_diff_before_restore.patch in the results directory first. E6m4 (M4) runs
pinned with 'taskset -c <cpu>' to the CPU microbench/run_all.sh uses (scripts/revision/cpusel.py),
recorded as pin_cpu in meta.json. After --max-consecutive-timeouts (default 3) timeouts in a row,
a run's remaining repetitions are skipped for this invocation (summary.json says so).

A real run (not --dry-run or --estimate) holds the repo-level lock results/revision/.rev_run.lock
(scripts/revision/runlock.py) for its whole duration, or the one run_epyc.sh passes down
(REV_RUN_LOCK_FD); while another run holds it, the invocation is refused (exit 2) with the lock
file and the holder's PID.

Exit status: 0 every run complete; 3 the phase finished but runs failed (rerun the shortfall
with --resume); 2 refused to start (also: another revision run holds the lock); 4 phase aborted
(build failure, CONFIG mismatch); 130 interrupted.
"""
import argparse
import collections
import contextlib
import dataclasses
import glob
import json
import os
import re
import shlex
import shutil
import signal
import statistics
import subprocess
import sys
import time

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from scripts.revision import experiments as ex  # noqa: E402
from scripts.revision import cpusel, mcats_run, revlib, runlock  # noqa: E402

REPO_ROOT = ex.REPO_ROOT
STAMP_DIR = os.path.join(REPO_ROOT, 'stamp-master')
DEFAULT_OUT_ROOT = os.path.join(REPO_ROOT, 'results', 'revision')
CONFIG_FILES = ['tinySTM/Makefile', 'stamp-master/common/Makefile.stm', 'tinySTM/include/param.h']
SOURCE_PATHS = ['tinySTM/src', 'tinySTM/include', 'stamp-master/lib']
ALLOWED_DIRTY = {'tinySTM/include/param.h'}
ENV_FLAGS = ('CFLAGS', 'CPPFLAGS', 'DEFINES')
TIMEOUT = 600
REBUILD_S = 60.0
RUNNER = 'scripts/revision/rev_run.py'   # meta.json 'runner': marks a directory this script owns
MAX_CONSEC_TIMEOUTS = 3
CONFIG_DIFF_NAME = 'config_diff_before_restore'

RC_OK, RC_REFUSED, RC_FAILED_RUNS, RC_ABORTED, RC_INTERRUPTED = 0, 2, 3, 4, 130


class Refused(Exception):
    """The phase cannot start (nothing was run)."""


class PhaseAborted(Exception):
    """Build failure or CONFIG mismatch: the phase stops."""


# ---------------------------------------------------------------------------------------
# Log blocks
# ---------------------------------------------------------------------------------------

def iter_blocks(log_text):
    """Yield (command, block_text) for every 'Executing: ' block of a log."""
    cmd, buf = None, []
    for line in log_text.splitlines(keepends=True):
        if line.startswith('Executing: '):
            if cmd is not None:
                yield cmd, ''.join(buf)
            cmd, buf = line[len('Executing: '):].strip(), [line]
        elif cmd is not None:
            buf.append(line)
    if cmd is not None:
        yield cmd, ''.join(buf)


def config_diff(expected, got):
    return sorted(k for k, v in expected.items() if got.get(k) != v)


def block_status(cmd, text, expected_cfg=None):
    """'ok' for a complete run, else the reason it is not."""
    m = re.search(r'^RUN_FAILED: (\S+)', text, re.MULTILINE)
    if m:
        return m.group(1)
    if 'Timeout occurred' in text:                 # simulation_function.run_tests' marker
        return 'timeout'
    if re.search(r'^An error occurred', text, re.MULTILINE):
        return 'error'
    if expected_cfg is not None and config_diff(expected_cfg, revlib.parse_config_line(text)):
        return 'config_mismatch'
    if not re.search(ex.time_pattern(cmd), text):
        return 'no_time'
    if ex.is_mcats_cmd(cmd) and not re.search(r'Commits:\s*\d+', text):
        return 'no_commits'                        # died before TM_SHUTDOWN
    if ex.binary_of(cmd) == 'txbench' and 'txbench verify: PASS' not in text:
        return 'verify_fail'
    if 'Sequence matches gene: no' in text:
        return 'genome_mismatch'
    return 'ok'


def count_complete_runs(log_text, bench_cmd, expected_cfg=None):
    """Complete blocks of `bench_cmd` (the full 'Executing:' command). With expected_cfg, a
    block whose CONFIG: line disagrees does not count either."""
    bench_cmd = bench_cmd.strip()
    return sum(1 for c, t in iter_blocks(log_text)
               if c == bench_cmd and block_status(c, t, expected_cfg) == 'ok')


def stamp_compile_lines(log_text):
    """Token lists of the STAMP compile commands in a build log: compiler invocations with -c
    and STAMP's -DSTM (libstm's compile lines have no -DSTM; link lines have no -c)."""
    out = []
    for line in log_text.splitlines():
        if '-DSTM' not in line or ' -c ' not in line:
            continue
        try:
            toks = shlex.split(line)
        except ValueError:
            toks = line.split()
        if toks and os.path.basename(toks[0]) in ('gcc', 'g++', 'cc', 'c++') and '-DSTM' in toks \
                and '-c' in toks:
            out.append(toks)
    return out


def _source_of(toks):
    i = toks.index('-c')
    return toks[i + 1] if i + 1 < len(toks) else '?'


def check_stamp_flags(log_text, expected):
    """Problems with the -D flags of the STAMP compile lines of a build log. expected maps a
    flag to True (every line must have -D<flag>) or False (no line may have it)."""
    lines = stamp_compile_lines(log_text)
    if not lines:
        return ['no STAMP compile line in the build log']
    problems = []
    for flag, want in expected.items():
        bad = [_source_of(t) for t in lines if (('-D' + flag) in t) != want]
        if bad:
            problems.append(f"-D{flag} {'missing from' if want else 'present in'} {len(bad)} of "
                            f"{len(lines)} STAMP compile lines (e.g. {bad[0]})")
    return problems


def _read(path):
    try:
        with open(path, errors='replace') as f:
            return f.read()
    except FileNotFoundError:
        return ''


# ---------------------------------------------------------------------------------------
# Preflight
# ---------------------------------------------------------------------------------------

def dirty_source_paths(porcelain):
    """Paths under SOURCE_PATHS (except param.h) from 'git status --porcelain' output."""
    out = []
    for line in porcelain.splitlines():
        if len(line) < 4:
            continue
        path = line[3:]
        if ' -> ' in path:
            path = path.split(' -> ', 1)[1]
        path = path.strip().strip('"')
        if path in ALLOWED_DIRTY:
            continue
        if any(path == p or path.startswith(p + '/') for p in SOURCE_PATHS):
            out.append(path)
    return out


def git_dirty_sources():
    p = subprocess.run(['git', 'status', '--porcelain', '--untracked-files=all', '--'] + SOURCE_PATHS,
                       cwd=REPO_ROOT, capture_output=True, text=True)
    if p.returncode != 0:
        return [f'(git status failed: {p.stderr.strip()})']
    return dirty_source_paths(p.stdout)


def git_changed_config_files():
    p = subprocess.run(['git', 'status', '--porcelain', '--'] + CONFIG_FILES,
                       cwd=REPO_ROOT, capture_output=True, text=True)
    return [l[3:].strip() for l in p.stdout.splitlines() if len(l) > 3]


def git_head():
    p = subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=REPO_ROOT, capture_output=True, text=True)
    return p.stdout.strip() or None


def read_meta(out_dir):
    try:
        with open(os.path.join(out_dir, 'meta.json')) as f:
            meta = json.load(f)
        return meta if isinstance(meta, dict) else None
    except (OSError, ValueError):
        return None


def resume_problem(out_dir, resume, has_results, has_work, across_commits, head):
    """Why existing results in out_dir must not be continued, or None.
    - Results not written by this runner (meta.json missing or without runner=RUNNER, e.g.
      Task 2's E2 logs) are never counted, with or without --resume.
    - Without --resume, the runner's own results are not appended to.
    - With --resume, a directory last written at another SwitchSTM commit is refused unless
      --resume-across-commits, because new runs would mix two commits in one directory. A phase
      with nothing left to run writes nothing new, so it is not refused for that."""
    if not has_results:
        return None
    meta = read_meta(out_dir)
    if meta is None or meta.get('runner') != RUNNER:
        why = 'no meta.json' if meta is None else f"meta.json runner is {meta.get('runner')!r}"
        return (f'{out_dir} has results not written by rev_run.py ({why}). They cannot be counted '
                'as complete runs; move the directory away and run the phase from scratch.')
    recorded = (meta.get('switchstm') or {}).get('hash')
    if not resume:
        return (f'{out_dir} already has results of this phase (rev_run.py, commit {recorded}); '
                'pass --resume to run only the shortfall, or move the directory away')
    if has_work and recorded != head and not across_commits:
        return (f'{out_dir} was last written at SwitchSTM commit {recorded}, but HEAD is {head}: '
                'resuming would mix runs of two commits in one directory. Pass '
                '--resume-across-commits to resume anyway (runs.jsonl records the commit of every '
                'execution), or move the directory away.')
    return None


def yada_fix_state(stamp_dir=STAMP_DIR):
    """R13: the yada boundary fix is on unless -DYADA_NO_BOUNDARY_FIX reaches STAMP's CFLAGS
    ('absent' if the tree's region.c does not have the fix, as in stmMCATS)."""
    region = _read(os.path.join(stamp_dir, 'yada', 'region.c'))
    if 'YADA_NO_BOUNDARY_FIX' not in region:
        return 'absent'
    stm = _read(os.path.join(stamp_dir, 'common', 'Makefile.stm'))
    active = [l for l in stm.splitlines() if not l.lstrip().startswith('#')]
    flags = '\n'.join(active) + ' ' + ' '.join(os.environ.get(v, '') for v in ENV_FLAGS)
    return 'off' if '-DYADA_NO_BOUNDARY_FIX' in flags else 'on'


def input_files(run):
    """Input files named with '-i <path>' (relative to the run's working directory)."""
    toks = shlex.split(run.full_cmd)
    base = STAMP_DIR if run.kind == 'stamp' else '/'
    return [os.path.join(base, toks[i + 1]) for i, t in enumerate(toks[:-1]) if t == '-i']


def preflight(runs, args):
    """Problems that make a real run refuse to start."""
    problems = []
    dirty = git_dirty_sources()
    if dirty:
        problems.append('uncommitted changes in tinySTM/src, tinySTM/include (param.h excepted) '
                        'or stamp-master/lib:\n    ' + '\n    '.join(dirty))
    env = [f'{v}={os.environ[v]!r}' for v in ENV_FLAGS if os.environ.get(v)]
    if env:
        problems.append('compiler flags in the environment would reach every build: '
                        + ', '.join(env) + ' (unset them)')
    problems += revlib.compiler_problems()
    # yada's -i is a prefix (.node/.ele/.poly), so a prefix of existing files also counts.
    missing = sorted({p for r in runs for p in input_files(r)
                      if not os.path.exists(p) and not glob.glob(glob.escape(p) + '.*')})
    if missing:
        problems.append('missing input files:\n    ' + '\n    '.join(missing))
    if any(r.kind == 'mcats' for r in runs) and not os.path.isfile(os.path.join(ex.MCATS_DIR, 'compile.sh')):
        problems.append(f'MCATS tree not found at {ex.MCATS_DIR}')
    try:
        ncpu = len(os.sched_getaffinity(0))      # honours taskset / cgroup CPU limits
    except AttributeError:
        ncpu = os.cpu_count() or 1
    if any(r.pinned for r in runs):
        try:
            cpu = pin_cpu_for(runs)
        except (OSError, subprocess.SubprocessError, ValueError, IndexError) as e:
            problems.append(f'cannot pick the CPU to pin to from lscpu: {e}')
        else:
            if not shutil.which('taskset'):
                problems.append('taskset not found (needed to pin the pinned runs)')
            elif hasattr(os, 'sched_getaffinity') and cpu not in os.sched_getaffinity(0):
                problems.append(f'CPU {cpu} (pinned runs) is not in this process\'s CPU set')
    tmax = max((r.threads for r in runs), default=1)
    if tmax > ncpu and not args.allow_oversubscribe:
        problems.append(f'{tmax} threads on a machine with {ncpu} CPUs (wrong --profile? '
                        'pass --allow-oversubscribe to run anyway)')
    return problems


# ---------------------------------------------------------------------------------------
# Builds and executions
# ---------------------------------------------------------------------------------------

@contextlib.contextmanager
def redirect_output(path):
    """Send this process's fds 1 and 2 (make, gcc, simulate_* prints) to `path`."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    sys.stdout.flush()
    sys.stderr.flush()
    saved = os.dup(1), os.dup(2)
    with open(path, 'a') as f:
        os.dup2(f.fileno(), 1)
        os.dup2(f.fileno(), 2)
        try:
            yield
        finally:
            sys.stdout.flush()
            sys.stderr.flush()
            os.dup2(saved[0], 1)
            os.dup2(saved[1], 2)
            os.close(saved[0])
            os.close(saved[1])


def _tail(path, n=15):
    return ''.join(_read(path).splitlines(keepends=True)[-n:])


def _check_rebuilt(paths, t0, what, log_path):
    stale = [p for p in paths if not os.path.exists(p) or os.path.getmtime(p) < t0 - 1.0]
    if stale:
        raise PhaseAborted(f'build of {what} failed, not rebuilt: {", ".join(stale)}\n'
                           f'--- tail of {log_path} ---\n{_tail(log_path)}')


def restore_config_files():
    p = subprocess.run(['git', 'checkout', '--'] + CONFIG_FILES, cwd=REPO_ROOT,
                       capture_output=True, text=True)
    if p.returncode != 0:
        raise PhaseAborted(f'git checkout of {CONFIG_FILES} failed: {p.stderr.strip()}')


def git_config_diff():
    p = subprocess.run(['git', 'diff', '--'] + CONFIG_FILES, cwd=REPO_ROOT,
                       capture_output=True, text=True)
    if p.returncode != 0:
        raise PhaseAborted(f'git diff of {CONFIG_FILES} failed: {p.stderr.strip()}')
    return p.stdout


def save_config_diff(out_dir, diff, log=print):
    """Save a non-empty diff of the config files to <out_dir>/config_diff_before_restore.patch
    (.2.patch, .3.patch, ... if earlier invocations left one). Returns the path or None."""
    if not diff.strip():
        return None
    os.makedirs(out_dir, exist_ok=True)
    path, k = os.path.join(out_dir, CONFIG_DIFF_NAME + '.patch'), 1
    while os.path.exists(path):
        k += 1
        path = os.path.join(out_dir, f'{CONFIG_DIFF_NAME}.{k}.patch')
    with open(path, 'w') as f:
        f.write(diff)
    files = re.findall(r'^diff --git a/(\S+) ', diff, flags=re.MULTILINE) or CONFIG_FILES
    log(f'note: {", ".join(files)} differed from HEAD before the first restore '
        f'(an interrupted run or a manual edit?); the diff is saved in {path}')
    return path


def pin_cpu_for(runs):
    """The CPU pinned runs use (cpusel's rule, as microbench/run_all.sh), or None."""
    if not any(r.pinned for r in runs):
        return None
    return cpusel.default_cpus()[0]


class Builder:
    """Configure+build one configuration. R7: every simulate_* resets the config files,
    configures, builds libstm and all STAMP apps, and only then enters its run loop, so
    simulation_times=0 leaves binaries that match the label, provided the build starts from
    the committed config files (restore_config_files). The CONFIG: check of every run and the
    rebuilt-binaries check below catch any remaining mismatch or build failure."""

    def __init__(self, log=print):
        self.touched_stamp = False
        self.mcats_makefile = None       # saved content of MCATS's tinySTM/Makefile
        self.log = log

    def __call__(self, key, runs, out_dir):
        r0 = runs[0]
        log_path = os.path.join(out_dir, 'build', f'{r0.tag}.log')
        t0 = time.time()
        if r0.kind == 'mcats':
            # mcats_run.build writes the log itself: create build/ here, since MCATS can be a
            # phase's first configuration (E7), before any STAMP build has created it
            os.makedirs(os.path.dirname(log_path), exist_ok=True)
            mk = os.path.join(ex.MCATS_DIR, 'tinySTM', 'Makefile')
            if self.mcats_makefile is None:
                self.mcats_makefile = _read(mk)
            if not mcats_run.build(ex.MCATS_DIR, ex.TS in r0.extra, log_path):
                raise PhaseAborted(f'MCATS build failed\n--- tail of {log_path} ---\n{_tail(log_path)}')
            bins = {os.path.join(ex.MCATS_DIR, 'stamp', ex.binary_of(r.cmd), ex.binary_of(r.cmd))
                    for r in runs}
            _check_rebuilt([os.path.join(ex.MCATS_DIR, 'tinySTM', 'lib', 'libstm.a')] + sorted(bins),
                           t0, 'mcats', log_path)
            return
        sf = ex.sf
        if not self.touched_stamp:       # R22 m2: keep what the first restore would discard
            save_config_diff(out_dir, git_config_diff(), self.log)
        self.touched_stamp = True
        # Start every build from the committed config files, so that a build never depends on
        # what an earlier build or an interrupted run left in them (the CONFIG: check and the
        # STAMP flag check below verify the result).
        restore_config_files()
        label, cmax, extra = key
        log_start = os.path.getsize(log_path) if os.path.exists(log_path) else 0
        kw = dict(simulation_times=0, threads_list=[], log_path=os.path.dirname(log_path),
                  benchmarks=None, RSS=False, extra_defines=list(extra))
        with redirect_output(log_path):
            if label == 'suicide':
                sf.simulate_suicide(**kw)
            elif label == 'polka':
                sf.simulate_polka(**kw)
            elif label == 'shrink':
                sf.simulate_shrink(**kw)
            elif label == 'ats':
                sf.simulate_ats(**kw)
            elif r0.policy:
                sf.simulate_switch_stm(schedule_policy=r0.policy, CI=r0.ci, TP=False,
                                       PROFILE=False, cmax=cmax, **kw)
            else:
                raise PhaseAborted(f'no build for label {label}')
        bins = {os.path.join(STAMP_DIR, ex.binary_of(r.cmd), ex.binary_of(r.cmd)) for r in runs}
        _check_rebuilt([os.path.join(REPO_ROOT, 'tinySTM', 'lib', 'libstm.a')] + sorted(bins),
                       t0, r0.tag, log_path)
        with open(log_path, errors='replace') as f:      # this build's part of the log only
            f.seek(log_start)
            problems = check_stamp_flags(f.read(), ex.expected_stamp_flags_for(r0))
        if problems:
            raise PhaseAborted(f'STAMP build flags do not match {r0.tag} '
                               f'({ex.describe_config(key)}): ' + '; '.join(problems) +
                               f' (see {log_path})')

    def restore(self):
        if self.touched_stamp:
            restore_config_files()
        if self.mcats_makefile is not None:
            with open(os.path.join(ex.MCATS_DIR, 'tinySTM', 'Makefile'), 'w') as f:
                f.write(self.mcats_makefile)


def _kill_group(proc):
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def run_command(cmd, cwd, env=None, timeout=TIMEOUT):
    """Run cmd; returns (output, status, wall_s) with status 'ok', 'exit=<n>' or 'timeout'.
    The whole process group is killed on a timeout or an interrupt."""
    t0 = time.monotonic()
    try:
        proc = subprocess.Popen(shlex.split(cmd), cwd=cwd, env=env, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True, errors='replace',
                                start_new_session=True)
    except OSError as e:                      # e.g. a missing binary: a failed run, not a crash
        return f'{e}\n', 'exec_failed', time.monotonic() - t0
    try:
        out, _ = proc.communicate(timeout=timeout)
        status = 'ok' if proc.returncode == 0 else f'exit={proc.returncode}'
    except subprocess.TimeoutExpired:
        _kill_group(proc)
        out, _ = proc.communicate()
        status = 'timeout'
    except BaseException:
        _kill_group(proc)
        proc.wait()
        raise
    return out or '', status, time.monotonic() - t0


def execute(run, out_dir, pin_cpu=None):
    """Run one execution; pin_cpu runs it under 'taskset -c <pin_cpu>' (the logged command
    stays run.full_cmd)."""
    if run.kind == 'mcats':
        # As mcats_run.run_one: STM_STATS=1, cwd = a run directory holding the benchmark's own
        # mcats_conf.txt (mcats_run.conf_for, ruling R30; expected_config_for expects it).
        rundir = os.path.join(out_dir, 'rundir')
        os.makedirs(rundir, exist_ok=True)
        mcats_run.write_conf(rundir, run.bench, ex.MCATS_DIR)
        return run_command(run.full_cmd, rundir, dict(os.environ, STM_STATS='1'),
                           timeout=mcats_run.TIMEOUT)
    cmd = run.full_cmd if pin_cpu is None else f'taskset -c {int(pin_cpu)} {run.full_cmd}'
    return run_command(cmd, STAMP_DIR)


# ---------------------------------------------------------------------------------------
# Phase
# ---------------------------------------------------------------------------------------

def run_record(run, profile, status, wall, t_start, git_hash=None):
    rec = {'t_start': round(t_start, 3), 'profile': profile, 'label': run.label, 'tag': run.tag,
           'cmax': run.cmax, 'extra': list(run.extra), 'bench': run.bench, 'threads': run.threads,
           'cmd': run.full_cmd, 'status': status, 'wall_s': round(wall, 3), 'git_hash': git_hash}
    if run.kind == 'mcats':                 # the conf execute() wrote for this run (R30)
        rec['mcats_conf'] = mcats_run.conf_record(run.bench, ex.MCATS_DIR)
    return rec


def mcats_conf_meta(runs):
    """meta.json 'mcats_conf' of a phase with MCATS runs (the rule and each benchmark's conf),
    or None without MCATS runs."""
    benches = sorted({r.bench for r in runs if r.kind == 'mcats'})
    if not benches:
        return None
    return {'rule': mcats_run.CONF_RULE,
            'per_bench': {b: mcats_run.conf_record(b, ex.MCATS_DIR) for b in benches}}


def _append(path, text):
    with open(path, 'a') as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())


def record_block(run, output, status, out_dir):
    """Append one run's block to its log, or move it to rejected/ and abort the phase."""
    text = f'Executing: {run.full_cmd}\n{output}'
    if output and not output.endswith('\n'):
        text += '\n'
    if status != 'ok':
        text += f'RUN_FAILED: {status} cmd={run.full_cmd}\n'
    expected = ex.expected_config_for(run)
    got = revlib.parse_config_line(output)
    if (got or status == 'ok') and config_diff(expected, got):
        rejected = os.path.join(out_dir, 'rejected')
        os.makedirs(rejected, exist_ok=True)
        _append(os.path.join(rejected, run.log_name), text)
        detail = ', '.join(f'{k}: expected {expected[k]} got {got.get(k, "<none>")}'
                           for k in config_diff(expected, got)) if got else 'no CONFIG: line'
        raise PhaseAborted(f'CONFIG mismatch for {run.tag} ({run.full_cmd}): {detail}; '
                           f'block moved to {os.path.join(rejected, run.log_name)}')
    _append(os.path.join(out_dir, run.log_name), text)


def scan(runs, out_dir):
    """Per run ident: list of block statuses in its log, and rejected block count."""
    texts, rejected = {}, {}
    status = {}
    for r in runs:
        if r.log_name not in texts:
            texts[r.log_name] = _read(os.path.join(out_dir, r.log_name))
            rejected[r.log_name] = _read(os.path.join(out_dir, 'rejected', r.log_name))
        exp_cfg = ex.expected_config_for(r)
        st = [block_status(c, t, exp_cfg) for c, t in iter_blocks(texts[r.log_name]) if c == r.full_cmd]
        nrej = sum(1 for c, _ in iter_blocks(rejected[r.log_name]) if c == r.full_cmd)
        status[r.ident] = (st, nrej)
    return status


def write_summary(exp, runs, out_dir, required, skipped=()):
    rows = []
    status = scan(runs, out_dir)
    for r in runs:
        st, nrej = status[r.ident]
        fails = collections.Counter(s for s in st if s != 'ok')
        rows.append({'label': r.label, 'tag': r.tag, 'bench': r.bench, 'threads': r.threads,
                     'cmax': r.cmax, 'extra': list(r.extra), 'cmd': r.full_cmd, 'log': r.log_name,
                     'required': required, 'complete': st.count('ok'), 'failed': sum(fails.values()),
                     'failures': dict(fails), 'rejected_config_mismatch': nrej,
                     'skipped_after_timeouts': r.ident in skipped})
    summary = {'experiment': exp, 'host': ex.hostname(), 'updated': time.strftime('%Y-%m-%dT%H:%M:%S%z'),
               'required': required, 'runs': rows,
               'totals': {'runs': len(rows), 'complete': sum(x['complete'] for x in rows),
                          'failed': sum(x['failed'] for x in rows),
                          'shortfall': sum(max(0, required - x['complete']) for x in rows)}}
    tmp = os.path.join(out_dir, 'summary.json.tmp')
    with open(tmp, 'w') as f:
        json.dump(summary, f, indent=1)
    os.replace(tmp, os.path.join(out_dir, 'summary.json'))
    return summary


def plan(runs, out_dir, required):
    """(need, done, existing) per run ident."""
    status = scan(runs, out_dir)
    done = {i: st.count('ok') for i, (st, _) in status.items()}
    existing = {i: len(st) + nrej for i, (st, nrej) in status.items()}
    need = {r.ident: max(0, required - done[r.ident]) for r in runs}
    return need, done, existing


def round_slices(runs, need, rounds=1):
    """The builds of a phase, in order: [(round, config key, its runs, lo, hi)]. A build is
    followed by the repetitions lo <= rep < hi of its runs' shortfall (need). With rounds = 1
    that is every repetition of one configuration after the other. With more, the shortfall is
    cut into that many rounds (at most one per repetition) and every round builds each
    configuration that still has work in it, so the configurations alternate."""
    todo = [r for r in runs if need[r.ident] > 0]
    most = max((need[r.ident] for r in todo), default=0)
    n = max(1, min(rounds, most))
    slices = []
    for j in range(n):
        lo, hi = j * most // n, (j + 1) * most // n
        for key, group in ex.configs(todo).items():
            if any(need[r.ident] > lo for r in group):
                slices.append((j, key, group, lo, hi))
    return slices


def write_meta(out_dir, meta):
    argv, extra = meta
    path = revlib.write_meta(out_dir, argv, dict(extra, runner=RUNNER))
    with open(path) as f:
        rec = json.load(f)
    with open(os.path.join(out_dir, 'meta_history.jsonl'), 'a') as f:
        f.write(json.dumps(rec) + '\n')


def run_phase(exp, runs, out_dir, required, resume, builder, executor, profile='test', meta=None,
              max_consec_timeouts=MAX_CONSEC_TIMEOUTS, log=print, across_commits=False, rounds=1):
    """Run the shortfall of every Run; return RC_OK or RC_FAILED_RUNS. Raises Refused or
    PhaseAborted. builder(key, runs, out_dir) builds one configuration; executor(run)
    returns (output, status, wall_s). meta = (argv, extra fields) for meta.json. rounds: see
    round_slices."""
    need, done, existing = plan(runs, out_dir, required)
    head = git_head()
    problem = resume_problem(out_dir, resume, any(existing.values()), any(need.values()),
                             across_commits, head)
    if problem:
        raise Refused(problem)
    todo = [r for r in runs if need[r.ident] > 0]
    if not todo:
        if os.path.isdir(out_dir):
            write_summary(exp, runs, out_dir, required)
        log(f'[{exp}] nothing to do: all {len(runs)} runs have {required} complete repetitions')
        return RC_OK
    os.makedirs(out_dir, exist_ok=True)
    write_meta(out_dir, meta or ([RUNNER], {}))
    slices = round_slices(runs, need, rounds)
    n_rounds = slices[-1][0] + 1
    skipped = set()
    timeouts = collections.Counter()      # per run, so it carries over the rounds
    total = sum(need[r.ident] for r in todo)
    k = 0
    try:
        for bi, (j, key, group, lo, hi) in enumerate(slices, 1):
            if all(need[r.ident] <= lo or r.ident in skipped for r in group):
                continue                  # every run of it left was given up in an earlier round
            which = f'round {j + 1}/{n_rounds}, ' if n_rounds > 1 else ''
            log(f'[{exp}] {stamp()} {which}build {bi}/{len(slices)}: {ex.describe_config(key)}',
                flush=True)
            builder(key, group, out_dir)
            for rep in range(lo, hi):
                for r in group:
                    if need[r.ident] <= rep or r.ident in skipped:
                        continue
                    k += 1
                    log(f'[{exp}] {stamp()} run {k}/{total} {r.tag} {r.bench} t={r.threads} '
                        f'(rep {done[r.ident] + rep + 1}/{required})', flush=True)
                    t_start = time.time()
                    output, status, wall = executor(r)
                    runs_log = os.path.join(out_dir, 'runs.jsonl')
                    try:
                        record_block(r, output, status, out_dir)
                    except PhaseAborted:
                        _append(runs_log, json.dumps(run_record(r, profile, 'config_mismatch', wall,
                                                                t_start, head)) + '\n')
                        raise
                    _append(runs_log, json.dumps(run_record(r, profile, status, wall, t_start,
                                                            head)) + '\n')
                    if status != 'ok':
                        log(f'[{exp}]   FAILED: {status} ({wall:.1f} s)', flush=True)
                    timeouts[r.ident] = timeouts[r.ident] + 1 if status == 'timeout' else 0
                    if max_consec_timeouts and timeouts[r.ident] >= max_consec_timeouts:
                        skipped.add(r.ident)
                        log(f'[{exp}]   WARNING: {timeouts[r.ident]} consecutive timeouts, skipping '
                            f'the remaining repetitions of {r.tag} {r.bench} t={r.threads}', flush=True)
    finally:
        summary = write_summary(exp, runs, out_dir, required, skipped)
    t = summary['totals']
    log(f'[{exp}] {stamp()} done: {t["complete"]} complete, {t["failed"]} failed blocks, '
        f'shortfall {t["shortfall"]} (summary.json)', flush=True)
    return RC_OK if t['shortfall'] == 0 else RC_FAILED_RUNS


def stamp():
    return time.strftime('%Y-%m-%d %H:%M:%S')


# ---------------------------------------------------------------------------------------
# E5 (microbenchmarks): one run_all.sh invocation, its own meta.json and mb.csv
# ---------------------------------------------------------------------------------------

def e5_complete(out_dir):
    meta = _read(os.path.join(out_dir, 'meta.json'))
    try:
        ok = json.loads(meta).get('experiment') == 'E5-microbench' if meta else False
    except ValueError:
        ok = False
    return 1 if ok and _read(os.path.join(out_dir, 'mb.csv')).strip() else 0


def run_e5(run, out_dir, resume, profile, argv, log=print):
    head = git_head()
    if e5_complete(out_dir):
        problem = resume_problem(out_dir, resume, True, False, False, head)
        if problem:
            raise Refused(problem)
        log('[E5] nothing to do: mb.csv and meta.json are complete')
        return RC_OK
    os.makedirs(out_dir, exist_ok=True)
    meta_path = os.path.join(out_dir, 'meta.json')
    if os.path.exists(meta_path):          # an interrupted run_all.sh must not look complete
        os.remove(meta_path)
    log(f'[E5] {stamp()} microbench/run_all.sh --out-dir {out_dir}', flush=True)
    t_start, t0 = time.time(), time.monotonic()
    with open(os.path.join(out_dir, 'run_all.log'), 'a') as f:
        p = subprocess.run([os.path.join(REPO_ROOT, ex.MICROBENCH_CMD), '--out-dir', out_dir],
                           cwd=REPO_ROOT, stdout=f, stderr=subprocess.STDOUT)
    status = 'ok' if p.returncode == 0 else f'exit={p.returncode}'
    _append(os.path.join(out_dir, 'runs.jsonl'),
            json.dumps(run_record(run, profile, status, time.monotonic() - t0, t_start, head)) + '\n')
    if p.returncode != 0 or not e5_complete(out_dir):
        log(f'[E5] FAILED: {status}, see {os.path.join(out_dir, "run_all.log")}')
        return RC_FAILED_RUNS
    with open(meta_path) as f:
        meta = json.load(f)
    meta['rev_run'] = {'argv': list(argv), 'profile': profile}
    meta['runner'] = RUNNER
    with open(meta_path, 'w') as f:
        json.dump(meta, f, indent=2)
    log(f'[E5] {stamp()} done')
    return RC_OK


# ---------------------------------------------------------------------------------------
# Estimate (run_epyc.sh header)
# ---------------------------------------------------------------------------------------

def load_local_samples(results_root):
    """Wall times of local-profile executions from every results/revision/*/*/runs.jsonl."""
    samples = collections.defaultdict(list)
    for path in glob.glob(os.path.join(results_root, '*', '*', 'runs.jsonl')):
        for line in _read(path).splitlines():
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if rec.get('profile') != 'local':
                continue
            cmax = rec['cmax'] if rec['label'].startswith('switch_') else None
            key = (rec['label'], cmax, rec['bench'], rec['threads'], tuple(sorted(rec['extra'])))
            samples[key].append(float(rec['wall_s']))
    return samples


def lookup_time(samples, run):
    """Median local wall time for the run's (config, bench), x1.0. Same thread count if
    measured, else the largest local thread count (local 32 stands for EPYC 128); the same
    instrumentation flags if measured, else any."""
    cmax = run.cmax if run.policy else None
    extra = tuple(sorted(run.extra))
    cands = {k: v for k, v in samples.items() if k[:3] == (run.label, cmax, run.bench)}
    if not cands:
        return None
    threads = run.threads if any(k[3] == run.threads for k in cands) else max(k[3] for k in cands)
    same_t = {k: v for k, v in cands.items() if k[3] == threads}
    vals = [w for k, v in same_t.items() if k[4] == extra for w in v] or \
           [w for v in same_t.values() for w in v]
    return statistics.median(vals)


def estimate_phase(exp, runs, required, results_root, need=None, rounds=1):
    samples = load_local_samples(results_root)
    total, missing, counted, execs = 0.0, 0, 0, 0
    if need is None:
        need = {r.ident: required for r in runs}
    rebuilds = round_slices(runs, need, rounds)
    for r in runs:
        n = need[r.ident]
        if n <= 0:
            continue
        execs += n
        t = lookup_time(samples, r)
        if t is None:
            missing += 1
        else:
            total += t * n
            counted += 1
    seconds = None if counted == 0 and execs else total + REBUILD_S * len(rebuilds)
    return {'exp': exp, 'seconds': seconds, 'missing': missing, 'runs': len(runs),
            'executions': execs, 'rebuilds': len(rebuilds)}


def format_estimate(est):
    if est['seconds'] is None:
        return 'unknown'
    s = f'{est["seconds"] / 3600:.1f} h'
    if est['missing']:
        s = f'>= {s} ({est["missing"]} runs without local data)'
    return s


# ---------------------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------------------

def apply_overrides(runs, threads, benches):
    if benches:
        unknown = sorted(set(benches) - {r.bench for r in runs})
        if unknown:
            raise ValueError(f'--bench: no run named {unknown} (have {sorted({r.bench for r in runs})})')
        runs = [r for r in runs if r.bench in benches]
    if threads:
        out, seen = [], set()
        for r in runs:
            for t in threads:
                n = dataclasses.replace(r, threads=t)
                if n.ident not in seen:
                    seen.add(n.ident)
                    out.append(n)
        runs = out
    return runs


def parse_threads(s):
    ts = [int(t) for t in s.split()]
    bad = [t for t in ts if t < 1 or t & (t - 1)]
    if bad:
        raise argparse.ArgumentTypeError(f'thread counts must be powers of two: {bad}')
    return ts


def print_plan(exp, runs, required, out_dir, resume, need, existing, profile, out_root,
               pin_cpu=None, rounds=1):
    groups = ex.configs(runs)
    execs = sum(need[r.ident] for r in runs) if resume else len(runs) * required
    full = round_slices(runs, {r.ident: required for r in runs}, rounds)
    print(f'== {exp} (profile {profile}): {len(runs)} runs x {required} = {len(runs) * required} '
          f'executions, {len(groups)} configurations ({len(full)} rebuilds), out: {out_dir}')
    if rounds > 1:
        print(f'   interleaved: {min(rounds, required)} rounds; a round builds every configuration '
              'and runs its share of the repetitions, so the configurations alternate')
    if resume:
        print(f'   --resume: {execs} executions to go, {len(round_slices(runs, need, rounds))} rebuilds')
    if pin_cpu is not None:
        print(f'   pinned runs: pinned with taskset -c {pin_cpu} (the CPU of microbench/run_all.sh)')
    for gi, (key, group) in enumerate(groups.items(), 1):
        print(f'config {gi}/{len(groups)}: {ex.describe_config(key)} ({len(group)} runs)')
        for r in group:
            n = f'x{need[r.ident]} of {required}' if resume else f'x{required}'
            print(f'  [{n}] {r.full_cmd}  -> {r.log_name}')
    est = estimate_phase(exp, runs, required, out_root, need if resume else None, rounds)
    print(f'estimate ({exp}): {format_estimate(est)}')


def do_experiment(exp, args, argv):
    runs = ex.build(exp, args.profile, args.default_policy)
    if exp != 'E5':
        runs = apply_overrides(runs, args.threads, args.bench)
    required = args.runs or ex.runs_required(exp, args.profile)
    out_dir = os.path.join(args.out_root, exp, ex.hostname())
    if exp == 'E5':
        done = {runs[0].ident: e5_complete(out_dir)}
        need = {runs[0].ident: 0 if done[runs[0].ident] else 1}
        existing = done
    else:
        need, done, existing = plan(runs, out_dir, required)
    problems = preflight(runs, args)
    link_note = None if exp == 'E5' else revlib.linker_note()     # E5 builds no STAMP binary
    if link_note:
        print(f'[{exp}] note: {link_note}')
    if args.dry_run:
        problem = resume_problem(out_dir, args.resume, any(existing.values()), any(need.values()),
                                 args.resume_across_commits, git_head())
        problems += [problem] if problem else []
        try:
            pin_cpu = pin_cpu_for(runs)
        except (OSError, subprocess.SubprocessError, ValueError, IndexError):
            pin_cpu = None                  # preflight reports it
        print_plan(exp, runs, required, out_dir, args.resume, need, existing, args.profile,
                   args.out_root, pin_cpu, ex.rounds(exp, required))
        for p in problems:
            print(f'WARNING: a real run would refuse to start: {p}')
        return RC_OK
    if problems:
        for p in problems:
            print(f'[{exp}] REFUSED: {p}', file=sys.stderr)
        return RC_REFUSED
    if exp == 'E5':
        return run_e5(runs[0], out_dir, args.resume, args.profile, argv)
    changed = git_changed_config_files()
    if changed and any(need.values()):
        print(f'[{exp}] note: {", ".join(changed)} differ from HEAD (an interrupted run?); every '
              'build starts from a git checkout of them, and they are restored at the end')
    meta_extra = {'experiment': exp, 'profile': args.profile, 'runs_required': required,
                  'yada_fix': yada_fix_state(), 'timeout_s': TIMEOUT,
                  'env_CC': os.environ.get('CC')}
    if exp == 'E8':
        meta_extra['new_default'] = args.default_policy or ex.NEW_DEFAULT
    rounds = ex.rounds(exp, required)
    if rounds > 1:
        meta_extra['rounds'] = rounds
    if any(r.kind == 'mcats' for r in runs):
        meta_extra['yada_fix_mcats'] = yada_fix_state(os.path.join(ex.MCATS_DIR, 'stamp'))
        meta_extra['mcats_conf'] = mcats_conf_meta(runs)
    pin_cpu = pin_cpu_for(runs)
    if pin_cpu is not None:
        meta_extra['pin_cpu'] = pin_cpu
        meta_extra['pin_rule'] = ('taskset -c pin_cpu for the pinned runs: first CPU of the '
                                  'max-MAXMHZ group of lscpu -e (scripts/revision/cpusel.py, as '
                                  'microbench/run_all.sh)')
        meta_extra['pin_override'] = os.environ.get('REV_PIN_CPU') or None
    builder = Builder()
    try:
        return run_phase(exp, runs, out_dir, required, args.resume, builder,
                         lambda r: execute(r, out_dir, pin_cpu if r.pinned else None),
                         profile=args.profile,
                         meta=(argv, meta_extra), max_consec_timeouts=args.max_consecutive_timeouts,
                         across_commits=args.resume_across_commits, rounds=rounds)
    finally:
        builder.restore()


def _raise_interrupt(signum, frame):
    raise KeyboardInterrupt(f'signal {signum}')


def main(argv=None):
    argv = sys.argv if argv is None else argv
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('exp', nargs='+', choices=ex.EXPERIMENTS, metavar='EXP',
                    help='one of ' + ' '.join(ex.EXPERIMENTS) + ' (several only with --dry-run/--estimate)')
    ap.add_argument('--profile', required=True, choices=sorted(ex.THREADS))
    ap.add_argument('--runs', type=int, default=None, help='repetitions per run (default: RUNS / 3 local)')
    ap.add_argument('--resume', action='store_true', help='run only the shortfall of complete runs')
    ap.add_argument('--resume-across-commits', action='store_true',
                    help='with --resume, continue a directory last written at another SwitchSTM commit')
    ap.add_argument('--dry-run', action='store_true', help='print the runs and the estimate, touch nothing')
    ap.add_argument('--estimate', action='store_true', help='print only the wall-time estimate per experiment')
    ap.add_argument('--threads', type=parse_threads, default=None, help='replace every run\'s thread count')
    ap.add_argument('--bench', type=str.split, default=None, help='keep only these benchmarks')
    ap.add_argument('--default-policy', default=None, help=f'E8 switch label (default {ex.NEW_DEFAULT})')
    ap.add_argument('--out-root', default=DEFAULT_OUT_ROOT, help='results root (default results/revision)')
    ap.add_argument('--max-consecutive-timeouts', type=int, default=MAX_CONSEC_TIMEOUTS,
                    help='skip a run\'s remaining repetitions after this many timeouts in a row (0: never)')
    ap.add_argument('--allow-oversubscribe', action='store_true',
                    help='run even if the thread count exceeds the CPU count')
    args = ap.parse_args(argv[1:])
    args.out_root = os.path.abspath(args.out_root)
    if args.runs is not None and args.runs < 1:
        ap.error('--runs must be >= 1')
    if args.default_policy:
        try:
            if ex.parse_label(args.default_policy)[0] is None:
                raise ValueError('not a switch label')
        except ValueError as e:
            ap.error(f'--default-policy {args.default_policy}: {e}')
    if len(args.exp) > 1 and not (args.dry_run or args.estimate):
        ap.error('several experiments only with --dry-run or --estimate')
    os.chdir(REPO_ROOT)

    if args.estimate:
        total, unknown, nodata = 0.0, [], 0
        for exp in args.exp:
            try:
                runs = ex.build(exp, args.profile, args.default_policy)
                if exp != 'E5':
                    runs = apply_overrides(runs, args.threads, args.bench)
            except (RuntimeError, ValueError) as e:
                print(f'  {exp:6s} ERROR: {e}')
                unknown.append(exp)
                continue
            required = args.runs or ex.runs_required(exp, args.profile)
            out_dir = os.path.join(args.out_root, exp, ex.hostname())
            if exp == 'E5':
                need = {runs[0].ident: 0 if e5_complete(out_dir) else 1}
            else:
                need = plan(runs, out_dir, required)[0]
            est = estimate_phase(exp, runs, required, args.out_root, need if args.resume else None,
                                 ex.rounds(exp, required))
            print(f'  {exp:6s} {est["runs"]:5d} runs x{required:<3d} {est["executions"]:6d} executions '
                  f'{est["rebuilds"]:3d} rebuilds  {format_estimate(est)}')
            if est['seconds'] is None or est['missing']:
                unknown.append(exp)
            nodata += est['seconds'] is None
            total += est['seconds'] or 0.0
        if nodata == len(args.exp):
            print('  TOTAL  unknown (no local data: run the local profile first)')
        else:
            more = f' (incomplete: {" ".join(unknown)})' if unknown else ''
            print(f'  TOTAL  {">= " if unknown else ""}{total / 3600:.1f} h{more}')
        return RC_OK

    lock = None
    if not args.dry_run:          # a real run: one at a time per checkout (runlock.py, I3)
        try:
            lock = runlock.acquire('rev_run.py ' + ' '.join(argv[1:]))
        except runlock.LockHeld as e:
            print(f'[{" ".join(args.exp)}] REFUSED: {e}', file=sys.stderr)
            return RC_REFUSED
    for sig in (signal.SIGTERM, signal.SIGHUP):
        if signal.getsignal(sig) not in (signal.SIG_IGN, None):
            signal.signal(sig, _raise_interrupt)
    rc = RC_OK
    try:
        for exp in args.exp:
            try:
                rc = max(rc, do_experiment(exp, args, argv))
            except Refused as e:
                print(f'[{exp}] REFUSED: {e}', file=sys.stderr)
                return RC_REFUSED
            except PhaseAborted as e:
                print(f'[{exp}] ABORTED: {e}', file=sys.stderr)
                return RC_ABORTED
            except (RuntimeError, ValueError) as e:
                print(f'[{exp}] ERROR: {e}', file=sys.stderr)
                return RC_REFUSED
            except KeyboardInterrupt:
                print(f'[{exp}] INTERRUPTED (config files restored; rerun with --resume)', file=sys.stderr)
                return RC_INTERRUPTED
        return rc
    finally:
        if lock is not None:
            lock.release()


if __name__ == '__main__':
    try:
        rc = main()
        sys.stdout.flush()
    except BrokenPipeError:            # e.g. '--dry-run | head'; flushed here, not at exit
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        rc = 0
    sys.exit(rc)
