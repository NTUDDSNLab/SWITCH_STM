"""scripts/revision/norw_sweep.sh: the thread sweep with and without switcher_run's random wait,
and its phase NORW in run_epyc.sh.

The sweep runs here in a temporary git checkout whose simulation.py is a stand-in: the same
command line and the same kinds of output as the real one (compile lines on stdout, blocks in
<log_path>/<label>_<threads>.stm), without the benchmarks. Its "build" is real: it compiles
stamp-master/intruder/intruder with cc and the CFLAGS of the environment, as make does, so the
sweep's checks of the build (compile lines, the binary's import of rand) run against a real
compiler and a real binary."""
import fcntl
import json
import os
import shutil
import subprocess
import tarfile
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
REV = os.path.join(ROOT, 'scripts', 'revision')

WAIT = ['suicide', 'switch_rnd', 'switch_laf', 'switch_rndpc', 'switch_lafpc', 'switch_lafpcn',
        'switch_lafpcw']
NOWAIT = ['switch_rnd', 'switch_laf', 'switch_rndpc']
DEFINE = '-DSWITCH_NO_RND_WAIT'
CONFIG_FILES = ['tinySTM/Makefile', 'stamp-master/common/Makefile.stm', 'tinySTM/include/param.h']

SIMULATION_STUB = r'''
import json, os, subprocess, sys, time
KNOWN = ['suicide', 'polka', 'shrink', 'ats'] + [f'switch_{p}{ci}' for p in (
    'rnd', 'seq', 'laf', 'maf', 'rndpc', 'lafpc', 'lafb', 'lafpcw', 'lafpcn') for ci in ('', '_CI')]
if '-h' in sys.argv:                                   # argparse's help: every configuration flag
    print('usage: simulation.py [-h] ' + ' '.join(f'[-{k}]' for k in KNOWN))
    for k in KNOWN:
        print(f'  -{k}   [Configuration] Run {k} simulation')
    sys.exit(0)
argv, opts, labels, i = sys.argv[1:], {}, [], 0
while i < len(argv):
    if argv[i] in ('-simulation_times', '-threads_list', '-log_path', '-benchmark'):
        opts[argv[i]] = argv[i + 1]
        i += 2
    else:
        labels.append(argv[i].lstrip('-'))
        i += 1
env = os.environ
cflags = env.get('CFLAGS', '')
with open('tinySTM/Makefile') as f:
    makefile = f.read()
with open(env['STUB_CALLS'], 'a') as f:
    f.write(json.dumps({'opts': opts, 'labels': labels, 'CFLAGS': cflags, 'makefile': makefile}) + '\n')
# as the real one: the configuration is selected by rewriting the tracked config files in place
for path in ('tinySTM/Makefile', 'stamp-master/common/Makefile.stm', 'tinySTM/include/param.h'):
    with open(path, 'a') as f:
        f.write('/* rewritten by simulation.py */\n' if path.endswith('.h') else '# rewritten by simulation.py\n')
with open(env['STUB_CALLS']) as f:
    call_no = len(f.readlines())
# the build: one compile line of libstm and one of STAMP's thread.c per configuration, and the binary
# STUB_DROP_DEFINE: 'all' or the number of one call; a Makefile that sets CFLAGS with '='
shown = '' if env.get('STUB_DROP_DEFINE') in ('all', str(call_no)) else cflags
if env.get('STUB_DEFINE_ALWAYS'):                              # the define written into a Makefile
    shown = '-DSWITCH_NO_RND_WAIT'
built = '' if env.get('STUB_RAND_ALWAYS') else shown           # a wait the define does not remove
for label in labels:
    print(f'cc -I./include -I./src {shown} -DCM=CM_SUICIDE -c -o src/stm.o src/stm.c')
    print(f'gcc {shown} -Wall -pthread -O3 -I../lib -DSTM -c ../lib/thread.c -o ../lib/thread.o')
    if env.get('STUB_MAKE_ERROR') == str(call_no):
        print('make: *** [Makefile:345: src/stm.o] Error 1')
    subprocess.run(['cc', *built.split(), '-o', 'stamp-master/intruder/intruder',
                    'stamp-master/intruder/rndwait.c'], check=True)
sys.stdout.flush()
if env.get('STUB_SLEEP_AT') == str(call_no):
    # as run_tests does: the benchmark is a shell child in its own session
    child = subprocess.Popen('sleep 60', shell=True, preexec_fn=os.setsid)
    with open(env['STUB_PIDFILE'], 'w') as f:
        f.write(str(child.pid))
    child.wait()
os.makedirs(opts['-log_path'], exist_ok=True)
for _ in range(int(opts['-simulation_times'])):
    for label in labels:
        for t in opts['-threads_list'].split():
            with open(os.path.join(opts['-log_path'], f'{label}_{t}.stm'), 'a') as f:
                f.write(f'Executing: ./intruder/intruder -a10 -l128 -n262144 -s1 -t {t}\n')
                f.write(f'STUB-CFLAGS: {cflags}\n')
                if env.get('STUB_TIMEOUT') == label:
                    f.write('Timeout occurred after 600 seconds.\n')
                else:
                    f.write('Elapsed time    = 1.000000 seconds\n')
'''

RNDWAIT_C = '''#include <stdlib.h>
int main(void) {
#ifndef SWITCH_NO_RND_WAIT
  return rand() & 0;      /* switcher_run's random wait */
#else
  return 0;
#endif
}
'''
GIT = ['git', '-c', 'user.name=test', '-c', 'user.email=test@example.invalid']


class SweepCase(unittest.TestCase):
    def setUp(self):
        self.top = tempfile.mkdtemp(prefix='norw_')
        self.addCleanup(shutil.rmtree, self.top, ignore_errors=True)
        rev = os.path.join(self.top, 'scripts', 'revision')
        os.makedirs(rev)
        for f in ('norw_sweep.sh', 'run_epyc.sh', 'runlock.py'):
            shutil.copy(os.path.join(REV, f), rev)
        self.script = os.path.join(rev, 'norw_sweep.sh')
        self.write('simulation.py', SIMULATION_STUB)
        self.write('simulation_function.py', '')
        self.write('tinySTM/src/stm.c', '/* libstm */\n')
        self.write('tinySTM/include/param.h', '#define SCHEDULE_POLICY 0\n')
        self.write('tinySTM/Makefile', 'DEFINES += -DCM=CM_SUICIDE\n')
        self.write('stamp-master/common/Makefile.stm', 'CFLAGS   += -DSTM\n')
        self.write('stamp-master/lib/thread.c', '/* thread */\n')
        self.write('stamp-master/intruder/rndwait.c', RNDWAIT_C)
        self.write('.gitignore', 'log_norw/\nresults/\n*.tgz\nstamp-master/intruder/intruder\n')
        self.git('init', '-q')
        self.git('add', '-A')
        self.git('commit', '-q', '-m', 'sources')
        self.calls_file = os.path.join(self.top, 'calls.jsonl')
        self.log = os.path.join(self.top, 'log_norw')

    def write(self, rel, text):
        path = os.path.join(self.top, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'w') as f:
            f.write(text)

    def git(self, *args):
        return subprocess.run(GIT + list(args), cwd=self.top, check=True, capture_output=True,
                              text=True).stdout

    def changed_config_files(self):
        return self.git('status', '--porcelain', '--', *CONFIG_FILES)

    def env(self, **kw):
        env = {k: v for k, v in os.environ.items()
               if k not in ('CC', 'CFLAGS', 'CPPFLAGS', 'DEFINES', 'REV_RUN_LOCK_FD')
               and not k.startswith('NORW_')}
        env.update(STUB_CALLS=self.calls_file, **kw)
        return env

    def sweep(self, *args, **env):
        return subprocess.run(['bash', self.script, *args], capture_output=True, text=True,
                              env=self.env(**env))

    def calls(self):
        if not os.path.exists(self.calls_file):
            return []
        with open(self.calls_file) as f:
            return [json.loads(line) for line in f]

    def measured(self):
        """The calls that run benchmarks (the checks of the build before the sweep run none)."""
        return [c for c in self.calls() if c['opts']['-simulation_times'] != '0']

    def blocks(self, rel):
        """The STUB-CFLAGS values of the blocks of a log, in order."""
        with open(os.path.join(self.log, rel)) as f:
            return [line.split(':', 1)[1].strip() for line in f if line.startswith('STUB-CFLAGS:')]


class SweepTest(SweepCase):
    def test_every_round_runs_the_build_with_the_wait_and_then_the_one_without(self):
        p = self.sweep('--rounds', '2', '--threads', '2 4')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        runs = self.measured()
        self.assertEqual([(c['CFLAGS'], c['labels']) for c in runs], [('', WAIT), (DEFINE, NOWAIT)] * 2)
        for c in runs:
            self.assertEqual((c['opts']['-simulation_times'], c['opts']['-threads_list']), ('1', '2 4'))
            self.assertNotIn('-benchmark', c['opts'])           # all of simulation.py's benchmarks

    def test_the_logs_of_the_two_builds_are_kept_apart(self):
        p = self.sweep('--rounds', '2', '--threads', '2 4')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(sorted(os.listdir(os.path.join(self.log, 'wait'))),
                         sorted(f'{c}_{t}.stm' for c in WAIT for t in (2, 4)))
        self.assertEqual(sorted(os.listdir(os.path.join(self.log, 'nowait'))),
                         sorted(f'{c}_{t}.stm' for c in NOWAIT for t in (2, 4)))
        self.assertEqual(self.blocks('wait/switch_rnd_4.stm'), ['', ''])            # one block a round
        self.assertEqual(self.blocks('nowait/switch_rnd_4.stm'), [DEFINE, DEFINE])

    def test_the_archive_holds_the_logs(self):
        p = self.sweep('--rounds', '1', '--threads', '2')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        with tarfile.open(os.path.join(self.top, 'parco-norw.tgz')) as tar:
            names = tar.getnames()
        for want in ('log_norw/wait/suicide_2.stm', 'log_norw/nowait/switch_rndpc_2.stm',
                     'log_norw/meta.txt', 'log_norw/build/round_01_nowait.log'):
            self.assertIn(want, names)
        self.assertIn('parco-norw.tgz', p.stdout)


class BuildCheckTest(SweepCase):
    """A run that is named 'no wait' and has the wait, or the reverse, must not be measured."""

    def test_the_two_builds_are_checked_before_the_first_round(self):
        p = self.sweep('--rounds', '1', '--threads', '2')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        checks = self.calls()[:2]
        self.assertEqual(sorted((c['CFLAGS'], c['labels'], c['opts']['-simulation_times']) for c in checks),
                         [('', ['switch_rndpc'], '0'), (DEFINE, ['switch_rndpc'], '0')])
        self.assertEqual(len(self.measured()), 2)

    def test_nothing_is_measured_when_a_build_is_not_what_it_is_called(self):
        for knob, value in (('STUB_DROP_DEFINE', 'all'),     # the define does not reach the compiler
                            ('STUB_RAND_ALWAYS', '1'),       # it does, and the binary still waits
                            ('STUB_DEFINE_ALWAYS', '1')):    # the build "with the wait" has none
            with self.subTest(knob=knob):
                shutil.rmtree(self.log, ignore_errors=True)
                p = self.sweep('--rounds', '1', '--threads', '2', **{knob: value})
                self.assertEqual(p.returncode, 4, p.stdout + p.stderr)
                self.assertEqual(self.measured(), [])
                self.assertRegex(p.stderr, 'SWITCH_NO_RND_WAIT|rand')
                self.assertFalse(os.path.exists(os.path.join(self.log, 'wait')))

    def test_a_round_whose_build_lost_the_define_is_not_added_to_the_logs(self):
        # calls 1 and 2 are the checks, 3 and 4 the first round, 5 and 6 the second
        p = self.sweep('--rounds', '3', '--threads', '2', STUB_DROP_DEFINE='6')
        self.assertEqual(p.returncode, 4, p.stdout + p.stderr)
        self.assertEqual(len(self.measured()), 4)                         # no third round
        # the first round is there; of the second neither half is, so that the numbers of runs stay equal
        self.assertEqual(self.blocks('wait/switch_rnd_2.stm'), [''])
        self.assertEqual(self.blocks('nowait/switch_rnd_2.stm'), [DEFINE])
        kept = [os.path.join(d, f) for d, _, files in os.walk(self.log) for f in files
                if f == 'switch_rnd_2.stm']
        self.assertEqual(len(kept), 4, kept)                              # and nothing was deleted
        self.assertIn('round_02_nowait.log', p.stderr)                    # where to look

    def test_a_failed_build_stops_the_sweep(self):
        p = self.sweep('--rounds', '2', '--threads', '2', STUB_MAKE_ERROR='3')
        self.assertEqual(p.returncode, 4, p.stdout + p.stderr)
        self.assertEqual(len(self.measured()), 1)
        self.assertFalse(os.path.exists(os.path.join(self.log, 'wait', 'switch_rnd_2.stm')))

    def test_an_aborted_sweep_still_writes_the_archive(self):
        p = self.sweep('--rounds', '3', '--threads', '2', STUB_DROP_DEFINE='6')
        self.assertEqual(p.returncode, 4, p.stdout + p.stderr)
        with tarfile.open(os.path.join(self.top, 'parco-norw.tgz')) as tar:
            self.assertIn('log_norw/wait/switch_rnd_2.stm', tar.getnames())


class ConfigFilesTest(SweepCase):
    """simulation.py selects a configuration by rewriting three tracked files in place. Like
    rev_run.py, the sweep starts from the committed files and leaves them as committed."""

    def test_the_config_files_are_as_committed_after_the_sweep(self):
        p = self.sweep('--rounds', '1', '--threads', '2')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.changed_config_files(), '')

    def test_also_after_a_sweep_that_aborted(self):
        p = self.sweep('--rounds', '2', '--threads', '2', STUB_DROP_DEFINE='4')
        self.assertEqual(p.returncode, 4, p.stdout + p.stderr)
        self.assertEqual(self.changed_config_files(), '')

    def test_changes_left_in_them_are_saved_and_not_built(self):
        self.write('tinySTM/Makefile', 'DEFINES += -DCM=CM_SUICIDE\nDEFINES += -DLEFT_BEHIND\n')
        p = self.sweep('--rounds', '1', '--threads', '2')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(len(self.calls()), 4)
        for c in self.calls():
            self.assertNotIn('LEFT_BEHIND', c['makefile'])
        with open(os.path.join(self.log, 'config_diff_before_restore.patch')) as f:
            self.assertIn('+DEFINES += -DLEFT_BEHIND', f.read())
        self.assertIn('config_diff_before_restore.patch', p.stdout + p.stderr)


class RefusalTest(SweepCase):
    """Refused before anything is built or written (exit 2)."""

    def refused(self, p, *mentions):
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertEqual(self.calls(), [])
        self.assertFalse(os.path.exists(self.log))
        for m in mentions:
            self.assertIn(m, p.stderr)

    def test_compiler_flags_in_the_environment(self):
        # the sweep sets CFLAGS itself for one of its two builds: a value of the caller would
        # reach both builds, or be lost in one
        for var in ('CFLAGS', 'CPPFLAGS', 'DEFINES', 'CC'):
            with self.subTest(var=var):
                self.refused(self.sweep('--rounds', '1', '--threads', '2', **{var: '-O1'}), var)

    def test_uncommitted_changes_in_the_stm_sources(self):
        for rel in ('tinySTM/src/stm.c', 'stamp-master/lib/thread.c'):
            with self.subTest(rel=rel):
                self.write(rel, '/* changed */\n')
                self.refused(self.sweep('--rounds', '1', '--threads', '2'), rel)
                self.git('checkout', '--', rel)

    def test_a_directory_that_is_not_a_git_checkout(self):
        # the logs carry no commit: without one, nobody can say later what was measured
        shutil.rmtree(os.path.join(self.top, '.git'))
        self.refused(self.sweep('--rounds', '1', '--threads', '2'), 'git')

    def test_param_h_rewritten_by_simulation_py_is_no_change(self):
        self.write('tinySTM/include/param.h', '#define SCHEDULE_POLICY 5\n')
        p = self.sweep('--rounds', '1', '--threads', '2')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

    def test_more_threads_than_cpus(self):
        self.refused(self.sweep('--rounds', '1', '--threads', '2 65536'), '65536')
        p = self.sweep('--rounds', '1', '--threads', '2 65536', '--allow-oversubscribe')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

    def test_arguments_simulation_py_would_not_take(self):
        for args in (('--threads', '2 3'), ('--threads', 'two'), ('--threads', ''), ('--rounds', '0'),
                     ('--rounds', 'x'), ('--no-such-option',)):
            with self.subTest(args=args):
                self.refused(self.sweep(*args))

    def test_results_that_are_already_there(self):
        self.assertEqual(self.sweep('--rounds', '1', '--threads', '2').returncode, 0)
        before = len(self.calls())
        p = self.sweep('--rounds', '1', '--threads', '2')
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertEqual(len(self.calls()), before)
        self.assertIn('--resume', p.stderr)
        self.assertEqual(self.blocks('wait/switch_rnd_2.stm'), [''])

    def test_another_revision_run_holds_the_lock(self):
        lock = os.path.join(self.top, 'results', 'revision', '.rev_run.lock')
        os.makedirs(os.path.dirname(lock))
        with open(lock, 'a') as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.refused(self.sweep('--rounds', '1', '--threads', '2'), lock)


class ResumeTest(SweepCase):
    def test_resume_runs_the_rounds_that_are_missing(self):
        self.assertEqual(self.sweep('--rounds', '1', '--threads', '2').returncode, 0)
        p = self.sweep('--rounds', '3', '--threads', '2', '--resume')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(len(self.measured()), 6)
        self.assertEqual(self.blocks('wait/switch_rnd_2.stm'), ['', '', ''])
        self.assertEqual(self.blocks('nowait/switch_rnd_2.stm'), [DEFINE] * 3)
        p = self.sweep('--rounds', '3', '--threads', '2', '--resume')      # nothing left to do
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(len(self.measured()), 6)

    def test_resume_refused_after_the_measured_sources_changed(self):
        self.assertEqual(self.sweep('--rounds', '1', '--threads', '2').returncode, 0)
        self.write('docs/notes.md', 'not measured\n')
        self.git('add', '-A')
        self.git('commit', '-q', '-m', 'a commit that changes nothing the sweep runs')
        p = self.sweep('--rounds', '2', '--threads', '2', '--resume')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.write('tinySTM/src/stm.c', '/* another libstm */\n')
        self.git('commit', '-q', '-am', 'a commit that changes libstm')
        before = len(self.calls())
        p = self.sweep('--rounds', '3', '--threads', '2', '--resume')
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertEqual(len(self.calls()), before)
        self.assertEqual(self.blocks('wait/switch_rnd_2.stm'), ['', ''])

    def test_a_start_that_measured_nothing_does_not_fix_the_parameters(self):
        p = self.sweep('--rounds', '1', '--threads', '2', STUB_DROP_DEFINE='all')
        self.assertEqual(p.returncode, 4, p.stdout + p.stderr)             # stopped at the build check
        p = self.sweep('--rounds', '1', '--threads', '2 4')                # no round, so no --resume
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        p = self.sweep('--rounds', '2', '--threads', '2 4', '--resume')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.blocks('wait/switch_rnd_4.stm'), ['', ''])

    def test_resume_refused_with_other_thread_counts(self):
        # the logs of one directory must hold the same rounds at every thread count
        self.assertEqual(self.sweep('--rounds', '1', '--threads', '2').returncode, 0)
        before = len(self.calls())
        p = self.sweep('--rounds', '2', '--threads', '2 4', '--resume')
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertEqual(len(self.calls()), before)


class InterruptTest(SweepCase):
    def start(self, *args, **env):
        """Start a sweep whose stand-in benchmark sleeps in call STUB_SLEEP_AT; return the sweep
        and the benchmark's PID once that benchmark runs."""
        pidfile = os.path.join(self.top, 'benchmark.pid')
        p = subprocess.Popen(['bash', self.script, *args], stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True, env=self.env(STUB_PIDFILE=pidfile, **env))
        for _ in range(600):
            if os.path.exists(pidfile) and open(pidfile).read():
                return p, int(open(pidfile).read())
            if p.poll() is not None:
                break
            time.sleep(0.05)
        p.kill()
        self.fail('the benchmark never started: ' + ''.join(p.communicate()))

    @staticmethod
    def alive(pid):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        with open(f'/proc/{pid}/stat') as f:           # a zombie is not running
            return f.read().rsplit(')', 1)[1].split()[0] != 'Z'

    def stop(self, p):
        p.terminate()
        out, err = p.communicate(timeout=30)
        return out + err

    def test_a_signal_stops_the_benchmark_too(self):
        # calls 1 and 2 are the checks; 3 is the first half of round 1
        p, benchmark = self.start('--rounds', '1', '--threads', '2', STUB_SLEEP_AT='3')
        text = self.stop(p)
        self.assertEqual(p.returncode, 130, text)
        for _ in range(100):
            if not self.alive(benchmark):
                break
            time.sleep(0.05)
        self.assertFalse(self.alive(benchmark), 'the benchmark outlived the sweep')
        self.assertEqual(self.changed_config_files(), '')      # as committed, not half rewritten

    def test_an_interrupted_round_is_set_aside_and_run_again(self):
        # call 6: the second half of round 2
        p, _ = self.start('--rounds', '2', '--threads', '2', STUB_SLEEP_AT='6')
        text = self.stop(p)
        self.assertEqual(p.returncode, 130, text)
        self.assertEqual(self.blocks('wait/switch_rnd_2.stm'), [''])           # round 1 only
        self.assertEqual(self.blocks('nowait/switch_rnd_2.stm'), [DEFINE])
        with tarfile.open(os.path.join(self.top, 'parco-norw.tgz')) as tar:    # what is there is packed
            self.assertIn('log_norw/wait/switch_rnd_2.stm', tar.getnames())
        p = self.sweep('--rounds', '2', '--threads', '2', '--resume')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.blocks('wait/switch_rnd_2.stm'), ['', ''])
        self.assertEqual(self.blocks('nowait/switch_rnd_2.stm'), [DEFINE, DEFINE])
        aside = [os.path.relpath(os.path.join(d, f), self.log) for d, _, files in os.walk(self.log)
                 for f in files if f == 'switch_rnd_2.stm' and 'interrupted' in d]
        self.assertEqual(len(aside), 1, aside)          # the half that had run: kept, not counted

    def test_the_lock_is_held_while_the_sweep_runs(self):
        p, _ = self.start('--rounds', '1', '--threads', '2', STUB_SLEEP_AT='3')
        try:
            with open(os.path.join(self.top, 'results', 'revision', '.rev_run.lock'), 'a') as other:
                with self.assertRaises(BlockingIOError):       # what rev_run.py is refused on
                    fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            self.stop(p)


class OptionsTest(SweepCase):
    def test_baselines_join_the_build_with_the_wait(self):
        p = self.sweep('--rounds', '1', '--threads', '2', '--baselines')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        wait, nowait = self.measured()
        self.assertEqual(sorted(wait['labels']), sorted(WAIT + ['polka', 'shrink', 'ats']))
        self.assertEqual((nowait['labels'], nowait['CFLAGS']), (NOWAIT, DEFINE))

    def test_benchmark_limits_both_builds(self):
        p = self.sweep('--rounds', '1', '--threads', '2', '--benchmark', 'intruder yada')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual([c['opts'].get('-benchmark') for c in self.measured()], ['intruder yada'] * 2)

    def test_parameters_from_the_environment(self):
        # how the phase NORW of run_epyc.sh is given its parameters
        p = self.sweep(NORW_ROUNDS='2', NORW_THREADS='2 4', NORW_BENCHMARK='intruder', NORW_BASELINES='1')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        runs = self.measured()
        self.assertEqual(len(runs), 4)
        self.assertEqual({(c['opts']['-threads_list'], c['opts'].get('-benchmark')) for c in runs},
                         {('2 4', 'intruder')})
        self.assertIn('polka', runs[0]['labels'])

    def test_resume_refused_with_other_benchmarks_or_configurations(self):
        self.assertEqual(self.sweep('--rounds', '1', '--threads', '2').returncode, 0)
        before = len(self.calls())
        for extra in (('--benchmark', 'intruder'), ('--baselines',)):
            with self.subTest(extra=extra):
                p = self.sweep('--rounds', '2', '--threads', '2', '--resume', *extra)
                self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
                self.assertEqual(len(self.calls()), before)

    def test_dry_run_prints_the_commands_and_runs_nothing(self):
        lock = os.path.join(self.top, 'results', 'revision', '.rev_run.lock')
        os.makedirs(os.path.dirname(lock))
        with open(lock, 'a') as held:                       # a campaign is running: still allowed
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            p = self.sweep('--dry-run')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.calls(), [])
        self.assertFalse(os.path.exists(self.log))
        self.assertFalse(os.path.exists(os.path.join(self.top, 'parco-norw.tgz')))
        every_round = [l.strip() for l in p.stdout.splitlines() if '-simulation_times 1 ' in l]
        self.assertEqual(len(every_round), 2, p.stdout)
        with_wait, without = every_round
        self.assertTrue(with_wait.startswith('python3 simulation.py '), with_wait)
        self.assertTrue(without.startswith('CFLAGS=-DSWITCH_NO_RND_WAIT python3 simulation.py '), without)
        for line in every_round:
            self.assertIn(' -threads_list "2 4 8 16 32 64 128" ', line)        # the default sweep
        self.assertTrue(with_wait.endswith(' ' + ' '.join('-' + c for c in WAIT)), with_wait)
        self.assertTrue(without.endswith(' ' + ' '.join('-' + c for c in NOWAIT)), without)
        self.assertIn('10 rounds', p.stdout)
        self.assertIn('tar czf parco-norw.tgz log_norw', p.stdout)

    def test_estimate(self):
        # configurations x rounds x benchmarks x thread counts x 7.6 s (E9cmax on EPYC), in hours
        for args, hours in (((), '14.8 h'),                                    # 10 x 10 x 10 x 7
                            (('--baselines',), '19.2 h'),                      # 13 x 10 x 10 x 7
                            (('--rounds', '5', '--threads', '64 128', '--benchmark', 'intruder yada'),
                             '0.4 h')):                                        # 10 x 5 x 2 x 2
            with self.subTest(args=args):
                p = self.sweep('--estimate', *args)
                self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
                self.assertIn(hours, p.stdout)
                self.assertEqual(self.calls(), [])
                self.assertFalse(os.path.exists(self.log))

    def test_runs_that_timed_out_are_counted(self):
        p = self.sweep('--rounds', '1', '--threads', '2', STUB_TIMEOUT='switch_laf')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)       # the sweep itself is complete
        self.assertIn('2 of 10 runs', p.stdout)
        self.assertIn('nowait/switch_laf_2.stm', p.stdout)
        shutil.rmtree(self.log)
        p = self.sweep('--rounds', '1', '--threads', '2')
        self.assertIn('0 of 10 runs', p.stdout)

    def test_help(self):
        p = self.sweep('--help')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        for option in ('--rounds', '--threads', '--benchmark', '--baselines', '--resume', '--dry-run'):
            self.assertIn(option, p.stdout)
        self.assertNotIn('set -u', p.stdout)
        self.assertEqual(self.calls(), [])


class SelectionTest(SweepCase):
    """--wait and --nowait name the configurations of the two kinds of build."""

    def test_one_configuration_without_the_wait_and_nothing_else(self):
        p = self.sweep('--rounds', '2', '--threads', '2', '--wait', 'none', '--nowait', 'switch_laf')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual([(c['CFLAGS'], c['labels']) for c in self.measured()], [(DEFINE, ['switch_laf'])] * 2)
        self.assertEqual(os.listdir(os.path.join(self.log, 'nowait')), ['switch_laf_2.stm'])
        self.assertEqual(self.blocks('nowait/switch_laf_2.stm'), [DEFINE, DEFINE])
        self.assertFalse(os.path.exists(os.path.join(self.log, 'wait')))
        self.assertIn('0 of 2 runs', p.stdout)
        with tarfile.open(os.path.join(self.top, 'parco-norw.tgz')) as tar:
            self.assertIn('log_norw/nowait/switch_laf_2.stm', tar.getnames())

    def test_the_build_is_still_checked_for_one_configuration(self):
        p = self.sweep('--rounds', '1', '--threads', '2', '--wait', 'none', '--nowait', 'switch_laf',
                       STUB_DROP_DEFINE='all')
        self.assertEqual(p.returncode, 4, p.stdout + p.stderr)
        self.assertEqual(self.measured(), [])

    def test_named_configurations_of_both_kinds(self):
        p = self.sweep('--rounds', '1', '--threads', '2', '--wait', 'suicide switch_laf', '--nowait', 'switch_laf')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual([(c['CFLAGS'], sorted(c['labels'])) for c in self.measured()],
                         [('', ['suicide', 'switch_laf']), (DEFINE, ['switch_laf'])])

    def test_only_builds_with_the_wait(self):
        p = self.sweep('--rounds', '2', '--threads', '2', '--wait', 'suicide', '--nowait', 'none')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual([(c['CFLAGS'], c['labels']) for c in self.calls()], [('', ['suicide'])] * 2)
        self.assertFalse(os.path.exists(os.path.join(self.log, 'nowait')))
        self.assertEqual(self.blocks('wait/suicide_2.stm'), ['', ''])

    def test_selection_from_the_environment(self):
        p = self.sweep('--rounds', '1', '--threads', '2', NORW_WAIT='none', NORW_NOWAIT='switch_laf')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual([(c['CFLAGS'], c['labels']) for c in self.measured()], [(DEFINE, ['switch_laf'])])

    def test_refused_selections(self):
        for args, why in ((('--wait', 'none', '--nowait', 'none'), 'nothing to run'),
                          (('--nowait', 'switch_lafx'), 'switch_lafx'),      # not one of simulation.py's
                          (('--wait', 'suicide switch_lafx'), 'switch_lafx'),
                          (('--nowait', 'suicide'), 'suicide')):             # has no wait to remove
            with self.subTest(args=args):
                p = self.sweep('--rounds', '1', '--threads', '2', *args)
                self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
                self.assertEqual(self.calls(), [])
                self.assertFalse(os.path.exists(self.log))
                self.assertIn(why, p.stderr)

    def test_estimate_and_dry_run_of_a_selection(self):
        # 1 x 10 rounds x 10 benchmarks x 7 thread counts x 7.6 s = 5320 s; with 3: 15960 s
        for args, hours in ((('--wait', 'none', '--nowait', 'switch_laf'), '1.5 h'),
                            (('--wait', 'suicide switch_laf', '--nowait', 'switch_laf'), '4.4 h')):
            with self.subTest(args=args):
                p = self.sweep('--estimate', *args)
                self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
                self.assertIn(hours, p.stdout)
        p = self.sweep('--dry-run', '--wait', 'none', '--nowait', 'switch_laf')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        every_round = [l.strip() for l in p.stdout.splitlines() if '-simulation_times 1 ' in l]
        self.assertEqual(len(every_round), 1, p.stdout)
        self.assertTrue(every_round[0].startswith('CFLAGS=-DSWITCH_NO_RND_WAIT python3 simulation.py '))
        self.assertTrue(every_round[0].endswith(' -switch_laf'), every_round[0])
        self.assertEqual(self.calls(), [])


class RunEpycNorwTest(SweepCase):
    """run_epyc.sh --only NORW: the sweep as a phase of the campaign script, so that --shutdown,
    the campaign lock and the signal handling cover it. rev_run.py and sudo are stand-ins (sudo
    only records its arguments, and whether the archive was there when it was called)."""

    REV_RUN_STUB = 'import sys\nprint("ARGS " + " ".join(sys.argv[1:]), flush=True)\n'
    SUDO_STUB = ('#!/bin/sh\n'
                 'echo "$* archive=$([ -e "$ARCHIVE_PATH" ] && echo yes || echo no)" >> "$SUDO_LOG"\n')

    def setUp(self):
        super().setUp()
        self.write('scripts/revision/rev_run.py', self.REV_RUN_STUB)
        self.write('bin/sudo', self.SUDO_STUB)
        os.chmod(os.path.join(self.top, 'bin', 'sudo'), 0o755)
        self.write('board_asset_tag', 'i-0af01c0123456789a\n')        # as on an EC2 Nitro instance
        self.sudo_log = os.path.join(self.top, 'sudo.log')
        self.archive = os.path.join(self.top, 'parco-norw.tgz')

    def epyc_env(self, **kw):
        bindir = os.path.join(self.top, 'bin')
        env = self.env(PATH=bindir + os.pathsep + os.environ['PATH'], SUDO_LOG=self.sudo_log,
                       REV_ASSET_TAG_FILE=os.path.join(self.top, 'board_asset_tag'),
                       ARCHIVE_PATH=self.archive, NORW_ROUNDS='1', NORW_THREADS='2')
        env.update(kw)
        self.assertEqual(shutil.which('sudo', path=env['PATH']), os.path.join(bindir, 'sudo'))
        return env

    def epyc(self, *args, **env):
        return subprocess.run(['bash', os.path.join(self.top, 'scripts', 'revision', 'run_epyc.sh'), *args],
                              capture_output=True, text=True, env=self.epyc_env(**env))

    def sudo_calls(self):
        if not os.path.exists(self.sudo_log):
            return []
        with open(self.sudo_log) as f:
            return f.read().splitlines()

    @staticmethod
    def rev_run_calls(p):
        return [l[5:] for l in p.stdout.splitlines() if l.startswith('ARGS ')]

    def test_only_norw_runs_the_sweep(self):
        p = self.epyc('--only', 'NORW')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual([(c['CFLAGS'], c['labels']) for c in self.measured()], [('', WAIT), (DEFINE, NOWAIT)])
        self.assertEqual(self.rev_run_calls(p), [])                 # not a rev_run.py phase
        self.assertTrue(os.path.exists(self.archive))
        self.assertIn('about 0.2 h', p.stdout)                      # 10 x 1 x 10 x 1 runs at 7.6 s
        self.assertEqual(self.sudo_calls(), [])                     # no --shutdown: the machine stays up

    def test_shutdown_powers_off_after_the_archive_is_written(self):
        p = self.epyc('--only', 'NORW', '--shutdown')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        calls = self.sudo_calls()
        self.assertEqual(calls[:2], ['-n true archive=no', '-n shutdown -c archive=no'])
        self.assertEqual(len(calls), 3, calls)
        self.assertRegex(calls[2], r'^-n shutdown -h \+5 .* archive=yes$')

    def test_shutdown_also_after_a_sweep_that_aborted(self):
        p = self.epyc('--only', 'NORW', '--shutdown', STUB_DROP_DEFINE='all')
        self.assertEqual(p.returncode, 4, p.stdout + p.stderr)
        self.assertEqual(self.measured(), [])
        self.assertEqual(len([c for c in self.sudo_calls() if 'shutdown -h' in c]), 1)

    def test_norw_is_not_a_phase_of_the_whole_campaign(self):
        p = self.epyc()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.calls(), [])
        self.assertNotIn('NORW', p.stdout)
        self.assertEqual(len(self.rev_run_calls(p)), 12)            # the estimate and the 11 phases

    def test_norw_runs_after_the_other_selected_phases(self):
        p = self.epyc('--only', 'NORW,E1')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual([c.split()[0] for c in self.rev_run_calls(p)], ['E1', 'E1'])   # estimate, phase
        self.assertIn('--estimate', self.rev_run_calls(p)[0])
        self.assertLess(p.stdout.index('=== phase E1: end'), p.stdout.index('=== phase NORW: start'))
        self.assertEqual(len(self.measured()), 2)

    def test_dry_run_lists_the_sweep_and_runs_nothing(self):
        p = self.epyc('--dry-run', '--only', 'NORW')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.rev_run_calls(p), [])
        self.assertIn('CFLAGS=-DSWITCH_NO_RND_WAIT python3 simulation.py -simulation_times 1 ', p.stdout)
        self.assertFalse(os.path.exists(self.log))

    def test_resume_reaches_the_sweep(self):
        self.assertEqual(self.epyc('--only', 'NORW').returncode, 0)
        p = self.epyc('--only', 'NORW', NORW_ROUNDS='2')
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)       # results already there
        self.assertEqual(len(self.measured()), 2)
        p = self.epyc('--only', 'NORW', '--resume', NORW_ROUNDS='2')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(len(self.measured()), 4)
        self.assertEqual(self.blocks('nowait/switch_rnd_2.stm'), [DEFINE, DEFINE])

    def test_the_selection_reaches_the_sweep(self):
        p = self.epyc('--only', 'NORW', NORW_WAIT='none', NORW_NOWAIT='switch_laf', NORW_ROUNDS='2')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual([(c['CFLAGS'], c['labels']) for c in self.measured()], [(DEFINE, ['switch_laf'])] * 2)

    def test_allow_oversubscribe_reaches_the_sweep(self):
        p = self.epyc('--only', 'NORW', NORW_THREADS='2 65536')
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        p = self.epyc('--only', 'NORW', '--allow-oversubscribe', NORW_THREADS='2 65536')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

    def test_an_interrupted_sweep_keeps_the_instance_up(self):
        pidfile = os.path.join(self.top, 'benchmark.pid')
        p = subprocess.Popen(['bash', os.path.join(self.top, 'scripts', 'revision', 'run_epyc.sh'),
                              '--only', 'NORW', '--shutdown'], stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True,
                             env=self.epyc_env(STUB_SLEEP_AT='3', STUB_PIDFILE=pidfile))
        for _ in range(600):
            if os.path.exists(pidfile) and open(pidfile).read():
                break
            if p.poll() is not None:
                self.fail('the sweep never started: ' + ''.join(p.communicate()))
            time.sleep(0.05)
        benchmark = int(open(pidfile).read())
        p.terminate()
        out, err = p.communicate(timeout=30)
        self.assertEqual(p.returncode, 130, out + err)
        self.assertEqual([c for c in self.sudo_calls() if 'shutdown -h' in c], [])
        for _ in range(100):
            if not InterruptTest.alive(benchmark):
                break
            time.sleep(0.05)
        self.assertFalse(InterruptTest.alive(benchmark), 'the benchmark outlived the campaign')


if __name__ == '__main__':
    unittest.main()
