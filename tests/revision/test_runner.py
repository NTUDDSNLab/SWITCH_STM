"""Tests for the revision experiment registry and runner (Task 9)."""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
sys.dont_write_bytecode = True

from scripts.revision import experiments as ex  # noqa: E402
from scripts.revision import rev_run  # noqa: E402

REV_RUN = os.path.join(ROOT, 'scripts', 'revision', 'rev_run.py')
CONFIG_FILES = ['tinySTM/Makefile', 'stamp-master/common/Makefile.stm', 'tinySTM/include/param.h']
POLICIES = ['rnd', 'seq', 'laf', 'maf', 'rndpc', 'lafpc', 'lafb']
CMD_LINE = re.compile(r'^\s+\[x\d+')   # one dry-run line per Run (ruling R10)

GENOME = './genome/genome -g16384 -s64 -n16777216 -t 32'
CFG_SUICIDE = ('CONFIG: SWITCH_STM=0 POLICY=- CMAX=- CI=0 CM=SUICIDE POLKA=0 SHRINK=0 ATS=0 '
               'DESIGN=WBETL LAT=0 TS=0 SWDBG=0 TP=0 MP=0 SWC=0 FC=0')
CFG_LAFPC = ('CONFIG: SWITCH_STM=1 POLICY=5 CMAX=5 CI=1 CM=SUICIDE POLKA=0 SHRINK=0 ATS=0 '
             'DESIGN=WBETL LAT=0 TS=0 SWDBG=0 TP=0 MP=0 SWC=0 FC=0')


def block(cmd, *lines):
    return 'Executing: ' + cmd + '\n' + ''.join(l + '\n' for l in lines)


def quiet(*args, **kwargs):
    pass


def labels(runs):
    return {r.label for r in runs}


class RegistryTest(unittest.TestCase):
    def test_registry_counts(self):
        epyc = ex.build('E1', 'epyc')
        self.assertEqual(len(epyc), 14 * 10)
        self.assertTrue(all(r.threads == 128 for r in epyc))
        local = ex.build('E1', 'local')
        self.assertEqual(len(local), 14 * 10)
        self.assertTrue(all(r.threads == 32 for r in local))
        self.assertTrue(all(r.cmax == 5 for r in epyc))
        self.assertEqual(len({r.config_key for r in epyc}), 14)

    def test_e1_keeps_the_seven_policies(self):
        # lafpcw / lafpcn (7, 8) came after the campaign: E1 stays the registered 140 runs
        self.assertEqual(ex.POLICIES, POLICIES)

    def test_e1_labels(self):
        want = {f'switch_{p}' for p in POLICIES} | {f'switch_{p}_CI' for p in POLICIES}
        self.assertEqual(labels(ex.build('E1', 'epyc')), want)
        self.assertEqual({r.bench for r in ex.build('E1', 'epyc')}, set(ex.STAMP10))
        self.assertEqual(len(ex.STAMP10), 10)

    def test_e1_pscr_instrumentation(self):
        """R20/R23: E1 builds with SWITCH_STM_METRIC_PROFILE only (CONFIG MP=1 TP=0, STAMP
        -DSWITCH_STM_METRIC_PROFILE without TIME_PROFILE); E8 stays uninstrumented."""
        mp, tp = 'SWITCH_STM_METRIC_PROFILE', 'SWITCH_STM_TIME_PROFILE'
        self.assertIn(mp, ex.sf.EXTRA_DEFINE_FLAGS)
        for profile in ('local', 'epyc'):
            runs = ex.build('E1', profile)
            self.assertEqual({tuple(r.extra) for r in runs}, {(mp,)})
            for r in runs:
                cfg = ex.expected_config_for(r)
                self.assertEqual((cfg['MP'], cfg['TP']), ('1', '0'))
                st = ex.expected_stamp_flags_for(r)
                self.assertEqual((st[mp], st[tp]), (True, False))
            self.assertEqual(len({r.config_key for r in runs}), 14)
            self.assertEqual({tuple(r.extra) for r in ex.build('E8', profile)}, {()})
        self.assertIn('extra=' + mp, ex.describe_config(ex.build('E1', 'local')[0].config_key))

    def test_e6abl_cmax(self):
        runs = ex.build('E6abl', 'epyc')
        got = {(r.label, r.cmax if r.policy else None) for r in runs}
        self.assertEqual(got, {('suicide', None), ('switch_laf_CI', 1), ('switch_laf_CI', 5),
                               ('switch_lafpc_CI', 5)})
        self.assertEqual(len(runs), 4 * 10)
        # cmax=1 and cmax=5 laf_CI are two builds and two log files.
        self.assertEqual(len({r.config_key for r in runs}), 4)
        self.assertEqual(len({r.log_name for r in runs}), 4)

    def test_e8_main_table(self):
        runs = ex.build('E8', 'epyc')
        self.assertEqual(len(runs), 5 * 10)
        self.assertEqual(labels(runs), {'suicide', 'polka', 'shrink', 'ats', ex.NEW_DEFAULT})
        self.assertTrue(all(r.threads == 128 and r.cmax == 5 for r in runs))
        self.assertEqual({r.threads for r in ex.build('E8', 'local')}, {32})
        lafb = ex.build('E8', 'epyc', default_policy='switch_lafb_CI')
        self.assertEqual(labels(lafb), {'suicide', 'polka', 'shrink', 'ats', 'switch_lafb_CI'})
        with self.assertRaises(ValueError):
            ex.build('E8', 'epyc', default_policy='switch_nope')

    def test_e8_default_policy_cli(self):
        p = subprocess.run([sys.executable, REV_RUN, 'E8', '--profile', 'local', '--dry-run',
                            '--default-policy', 'switch_lafb_CI'],
                           cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        cmds = [l for l in p.stdout.splitlines() if CMD_LINE.match(l)]
        self.assertEqual(len(cmds), 50)
        self.assertEqual(sum('switch_lafb_CI_32.stm' in l for l in cmds), 10)
        self.assertNotIn('switch_lafpc_CI', p.stdout)

    def test_runs_and_threads_per_profile(self):
        self.assertEqual(ex.RUNS, {'E8': 20, 'E1': 20, 'E2': 5, 'E3': 5, 'E4': 5, 'E6abl': 20,
                                   'E6m4': 5, 'E6m6': 5, 'E7': 10, 'E9cmax': 10})
        for exp in ex.RUNS:
            self.assertEqual(ex.runs_required(exp, 'epyc'), ex.RUNS[exp])
            self.assertEqual(ex.runs_required(exp, 'local'), 3)
        self.assertEqual(ex.runs_required('E5', 'epyc'), 1)

    def test_other_experiments_match_spec(self):
        e2 = ex.build('E2', 'epyc')
        self.assertEqual(labels(e2), {f'switch_{p}' for p in
                                      ['rnd', 'laf', 'maf', 'rndpc', 'lafpc', 'lafb']})
        self.assertTrue(all(r.extra == ['SWITCH_STM_DEBUG_STATS'] and r.threads == 128 for r in e2))
        self.assertEqual({r.bench for r in e2 if r.label == 'switch_laf'},
                         {'intruder', 'yada', 'vacation_high', 'kmeans_high', 'genome', 'ssca2'})
        self.assertEqual({r.bench for r in e2 if r.label == 'switch_rnd'},
                         {'intruder', 'yada', 'vacation_high', 'kmeans_high'})

        e3 = ex.build('E3', 'epyc')
        self.assertEqual(labels(e3), {'suicide', 'ats', 'shrink', 'switch_laf_CI', 'switch_rnd_CI',
                                      'switch_lafpc_CI', 'switch_lafb_CI'})
        self.assertEqual(len(e3), 7 * 10)
        self.assertTrue(all(r.extra == ['STM_LATENCY_PROFILE'] for r in e3))

        e4 = ex.build('E4', 'epyc')
        self.assertEqual(labels(e4), {'suicide', 'polka', 'shrink', 'ats', 'mcats', 'switch_laf_CI',
                                      'switch_lafpc_CI'})
        self.assertEqual({r.bench for r in e4},
                         {'intruder', 'yada', 'vacation_high', 'genome', 'kmeans_high'})
        self.assertEqual(len(e4), 7 * 5)
        self.assertTrue(all(r.extra == ['STM_THROUGHPUT_SAMPLE'] for r in e4))

        e5 = ex.build('E5', 'epyc')
        self.assertEqual(len(e5), 1)
        self.assertIn('microbench/run_all.sh', e5[0].cmd)

        m4 = ex.build('E6m4', 'epyc')
        self.assertEqual(labels(m4), {'suicide', 'switch_laf_CI', 'switch_lafpc_CI'})
        self.assertTrue(all(r.threads == 1 and '-F3' in r.cmd for r in m4))
        self.assertEqual(len(m4), 3 * 5)

        m6 = ex.build('E6m6', 'epyc')
        got = {(r.label, r.cmax if r.policy else None) for r in m6}
        self.assertEqual(got, {('suicide', None), ('switch_laf_CI', 1), ('switch_laf_CI', 5),
                               ('switch_lafpc_CI', 5), ('switch_rnd_CI', 5)})
        self.assertEqual(len(m6), 5 * 5 * 3 * 3)   # configs x R+W x S x theta
        self.assertEqual(len(ex.build('E6m6', 'local')), 5 * 3 * 3 * 2)  # reduced (plan Task 11)
        self.assertTrue(all('/txbench/txbench' in r.cmd for r in m6))

        e7 = ex.build('E7', 'epyc')
        sweep = [r for r in e7 if not r.bench.endswith('_long')]
        self.assertEqual(labels(sweep), {'mcats'})
        self.assertEqual({r.threads for r in sweep}, {1, 2, 4, 8, 16, 128})   # spec §6 E7, R21
        self.assertEqual(len(sweep), 6 * 10)
        self.assertEqual({r.bench for r in sweep}, set(ex.STAMP10))
        long_runs = [r for r in e7 if r.bench.endswith('_long')]
        self.assertEqual(labels(long_runs), {'mcats', 'suicide', 'switch_laf_CI'})
        self.assertEqual({r.threads for r in long_runs}, {128})
        self.assertEqual(len(long_runs), 3 * 3)
        local_sweep = [r for r in ex.build('E7', 'local') if not r.bench.endswith('_long')]
        self.assertEqual({r.threads for r in local_sweep}, {1, 2, 4, 8, 16, 32})
        self.assertEqual(len(ex.build('E7', 'epyc')), 6 * 10 + 3 * 3)

    def test_e9cmax_matches_spec(self):
        # One extra coroutine or none, for the precheck policies, at every thread count. No
        # suicide: the figure reuses the paper campaign's logs (spec 2026-12-02, amended 12-03).
        runs = ex.build('E9cmax', 'epyc')
        new = {('switch_lafpc_CI', 1), ('switch_lafpc_CI', 2), ('switch_rndpc_CI', 2)}
        self.assertEqual(len(runs), 7 * 3 * 10)
        self.assertEqual({r.threads for r in runs}, {2, 4, 8, 16, 32, 64, 128})
        self.assertEqual({r.bench for r in runs}, set(ex.STAMP10))
        for t in (2, 4, 8, 16, 32, 64, 128):
            self.assertEqual({(r.label, r.cmax) for r in runs if r.threads == t}, new)
        self.assertEqual({r.tag for r in runs}, {'switch_lafpc_CI_cmax1', 'switch_lafpc_CI_cmax2',
                                                 'switch_rndpc_CI_cmax2'})
        self.assertTrue(all(not r.extra and not r.pinned for r in runs))
        self.assertEqual({r.threads for r in ex.build('E9cmax', 'local')}, {2, 4, 8, 16, 32})
        self.assertEqual(ex.runs_required('E9cmax', 'epyc'), 10)
        self.assertEqual(ex.runs_required('E9cmax', 'local'), 3)

    def test_only_e9cmax_is_interleaved(self):
        # One repetition of every configuration per round (final review, 2026-12-03): cmax 2 is
        # compared with cmax 1, and the phase takes hours.
        self.assertEqual(ex.rounds('E9cmax', 10), 10)
        self.assertEqual(ex.rounds('E9cmax', 3), 3)
        for exp in ex.EXPERIMENTS:
            if exp != 'E9cmax':
                self.assertEqual(ex.rounds(exp, 20), 1, exp)

    def test_cmax_default_everywhere_except_ablation(self):
        for exp in ex.EXPERIMENTS:
            for r in ex.build(exp, 'epyc'):
                if exp == 'E9cmax':
                    self.assertIn((r.label, r.cmax), ex.E9_NEW)
                elif r.cmax != 5:
                    self.assertIn(exp, ('E6abl', 'E6m6'))
                    self.assertEqual((r.label, r.cmax), ('switch_laf_CI', 1))

    def test_log_names_unique_per_build(self):
        for exp in ex.EXPERIMENTS:
            runs = ex.build(exp, 'epyc')
            by_tag = {}
            for r in runs:
                by_tag.setdefault(r.tag, set()).add(r.config_key)
            for tag, keys in by_tag.items():
                self.assertEqual(len(keys), 1, f'{exp}: {tag} -> {keys}')
            idents = [(r.tag, r.full_cmd) for r in runs]
            self.assertEqual(len(idents), len(set(idents)), exp)

    def test_long_inputs_used(self):
        long_runs = [r for r in ex.build('E7', 'epyc') if r.bench.endswith('_long')]
        for r in long_runs:
            self.assertIn(ex.LONG_INPUTS[r.bench[:-len('_long')]], r.cmd)

    def test_phase_order(self):
        self.assertEqual(ex.EPYC_PHASES, ['E8', 'E1', 'E7', 'E3', 'E4', 'E2', 'E5', 'E6abl',
                                          'E6m4', 'E6m6', 'E9cmax'])
        with open(os.path.join(ROOT, 'scripts', 'revision', 'run_epyc.sh')) as f:
            text = f.read()
        self.assertIn('PHASES=(E8 E1 E7 E3 E4 E2 E5 E6abl E6m4 E6m6 E9cmax)', text)

    def test_time_patterns_reused(self):
        gc = ex.load_generate_csv()
        self.assertEqual(ex.time_pattern('./intruder/intruder -a10 -t 32'),
                         gc.TIME_PATTERNS['intruder'])
        self.assertEqual(ex.time_pattern('./txbench/txbench -r1 -t 1'), r'Time\s+=\s+(\d+\.\d+)')
        self.assertEqual(ex.time_pattern('/x/stmMCATS/stamp/intruder/intruder -a10 -t32'),
                         ex.MCATS_TIME_PATTERN)


class LogTest(unittest.TestCase):
    def test_resume_counts_only_complete_runs(self):
        log = (block(GENOME, CFG_SUICIDE, 'Time = 1.25', 'Sequence matches gene: yes')
               + block(GENOME, CFG_SUICIDE, 'Segmentation fault')
               + block(GENOME, CFG_SUICIDE, 'Time = 1.31'))
        self.assertEqual(rev_run.count_complete_runs(log, GENOME), 2)
        self.assertEqual(rev_run.count_complete_runs(log, GENOME.replace('32', '16')), 0)

    def test_failed_and_unverified_blocks_do_not_count(self):
        txb = './txbench/txbench -r8 -w8 -s14 -z0 -T1000 -t 4'
        log = (block(txb, CFG_SUICIDE, 'Time = 0.5', 'txbench verify: PASS')
               + block(txb, CFG_SUICIDE, 'Time = 0.5', 'txbench verify: FAIL sum 1 != 2')
               + block(txb, CFG_SUICIDE, 'Time = 0.5')
               + block(GENOME, CFG_SUICIDE, 'Time = 1.0', 'RUN_FAILED: exit=-11 cmd=x')
               + block(GENOME, CFG_SUICIDE, 'Time = 1.0', 'Sequence matches gene: no'))
        self.assertEqual(rev_run.count_complete_runs(log, txb), 1)
        self.assertEqual(rev_run.count_complete_runs(log, GENOME), 0)
        stats = [rev_run.block_status(c, t) for c, t in rev_run.iter_blocks(log)]
        self.assertEqual(stats, ['ok', 'verify_fail', 'verify_fail', 'exit=-11', 'genome_mismatch'])

    def test_config_mismatch_blocks_do_not_count(self):
        exp = ex.expected_config_for(ex.Run('switch_lafpc_CI', 'lafpc', True, 5, [], 'genome',
                                            './genome/genome -g16384 -s64 -n16777216 -t', 32))
        log = (block(GENOME, CFG_LAFPC, 'Time = 1.0')
               + block(GENOME, CFG_LAFPC.replace('POLICY=5', 'POLICY=2'), 'Time = 1.0'))
        self.assertEqual(rev_run.count_complete_runs(log, GENOME, exp), 1)
        self.assertEqual(rev_run.count_complete_runs(log, GENOME), 2)

    def test_config_line_mid_line(self):
        # genome prints 'Creating gene and segments... ' without a newline before TM_STARTUP.
        text = 'Executing: x\nCreating gene and segments... ' + CFG_SUICIDE + '\ndone.\n'
        d = rev_run.revlib.parse_config_line(text)
        self.assertEqual((d.get('SWITCH_STM'), d.get('SWDBG'), len(d)),
                         ('0', '0', len(rev_run.revlib.CONFIG_KEYS)))
        log = block(GENOME, 'Creating gene and segments... ' + CFG_SUICIDE, 'Time = 1.0')
        exp = ex.expected_config_for(ex.Run('suicide', None, False, 5, [], 'genome',
                                            './genome/genome -g16384 -s64 -n16777216 -t', 32))
        self.assertEqual(rev_run.count_complete_runs(log, GENOME, exp), 1)

    def test_mcats_completeness(self):
        cmd = '/x/stmMCATS/stamp/intruder/intruder -a10 -l128 -n262144 -s1 -t32'
        ok = ('CONFIG: MCATS=1 TS=1 TX_PER_CYCLE=1000 INIT_ADMITTED=8',
              'Threads: 32\tElapsed time: 7.564180\\tCommits: 23428157\\tAborts: 118356767\\n'
              'TS_BEGIN interval_us=10000', 'TS_END', '\tThroughput: 3097250.009865')
        log = (block(cmd, *ok)
               + block(cmd, 'CONFIG: MCATS=1 TS=1 TX_PER_CYCLE=1000 INIT_ADMITTED=8',
                       'RUN_FAILED: timeout cmd=' + cmd)
               + block(cmd, 'CONFIG: MCATS=1 TS=1 TX_PER_CYCLE=1000 INIT_ADMITTED=8',
                       'Threads: 32\tElapsed time: 7.5'))       # died before TM_SHUTDOWN
        self.assertEqual(rev_run.count_complete_runs(log, cmd), 1)
        stats = [rev_run.block_status(c, t) for c, t in rev_run.iter_blocks(log)]
        self.assertEqual(stats, ['ok', 'timeout', 'no_commits'])

    def test_dirty_source_paths(self):
        porcelain = (' M tinySTM/include/param.h\n'
                     ' M tinySTM/src/stm.c\n'
                     '?? stamp-master/lib/new.c\n'
                     ' M tinySTM/libaco\n'
                     ' M tinySTM/Makefile\n'
                     'R  tinySTM/include/a.h -> tinySTM/include/b.h\n')
        self.assertEqual(rev_run.dirty_source_paths(porcelain),
                         ['tinySTM/src/stm.c', 'stamp-master/lib/new.c', 'tinySTM/include/b.h'])
        self.assertEqual(rev_run.dirty_source_paths(' M tinySTM/include/param.h\n'), [])


class PhaseTest(unittest.TestCase):
    """The phase loop with a fake build and a fake executor (no compilation)."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.runs = [ex.Run('suicide', None, False, 5, [], 'genome',
                            './genome/genome -g16384 -s64 -n16777216 -t', 32),
                     ex.Run('switch_lafpc_CI', 'lafpc', True, 5, [], 'genome',
                            './genome/genome -g16384 -s64 -n16777216 -t', 32)]
        self.builds = []
        self.calls = []
        self.crash_next_suicide = True

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def builder(self, key, runs, out_dir):
        self.builds.append(key)

    def executor_ok(self, run):
        self.calls.append(run.label)
        cfg = CFG_SUICIDE if run.label == 'suicide' else CFG_LAFPC
        if run.label == 'suicide' and self.crash_next_suicide:   # the first suicide run crashes
            self.crash_next_suicide = False
            return cfg + '\nSegmentation fault\n', 'exit=-11', 0.1
        return cfg + '\nTime = 1.0\n', 'ok', 0.1

    def read(self, name):
        with open(os.path.join(self.tmp, name)) as f:
            return f.read()

    def meta(self):
        with open(os.path.join(self.tmp, 'meta.json')) as f:
            return json.load(f)

    def records(self):
        return [json.loads(l) for l in self.read('runs.jsonl').splitlines()]

    def phase(self, runs, required, resume, **kw):
        return rev_run.run_phase('EX', runs, self.tmp, required=required, resume=resume,
                                 builder=self.builder, executor=self.executor_ok, log=quiet, **kw)

    def test_resume_runs_only_the_shortfall_and_counts_failures(self):
        rc = rev_run.run_phase('EX', self.runs, self.tmp, required=2, resume=False,
                               builder=self.builder, executor=self.executor_ok, log=quiet)
        self.assertEqual(rc, rev_run.RC_FAILED_RUNS)      # one suicide run crashed
        self.assertEqual(len(self.builds), 2)             # one build per configuration
        self.assertEqual(rev_run.count_complete_runs(self.read('suicide_32.stm'), GENOME), 1)
        self.assertEqual(rev_run.count_complete_runs(self.read('switch_lafpc_CI_32.stm'),
                                                     GENOME), 2)
        with open(os.path.join(self.tmp, 'summary.json')) as f:
            summary = json.load(f)
        row = next(r for r in summary['runs'] if r['label'] == 'suicide')
        self.assertEqual((row['complete'], row['failed'], row['failures']), (1, 1, {'exit=-11': 1}))
        # The directory is marked as this runner's, at HEAD; every execution records the commit.
        self.assertEqual(self.meta()['runner'], rev_run.RUNNER)
        self.assertEqual(self.meta()['switchstm']['hash'], rev_run.git_head())
        self.assertEqual({r['git_hash'] for r in self.records()}, {rev_run.git_head()})
        # Resume: only the missing suicide run executes, and only its configuration is built.
        self.builds.clear()
        self.calls.clear()
        rc = rev_run.run_phase('EX', self.runs, self.tmp, required=2, resume=True,
                               builder=self.builder, executor=self.executor_ok, log=quiet)
        self.assertEqual(rc, rev_run.RC_OK)
        self.assertEqual(self.calls, ['suicide'])
        self.assertEqual(len(self.builds), 1)
        # Second resume: nothing to do, no build.
        self.builds.clear()
        self.calls.clear()
        rc = rev_run.run_phase('EX', self.runs, self.tmp, required=2, resume=True,
                               builder=self.builder, executor=self.executor_ok, log=quiet)
        self.assertEqual((rc, self.calls, self.builds), (rev_run.RC_OK, [], []))

    def test_rounds_alternate_the_configurations(self):
        # An interleaved phase: every round builds each configuration and runs its share of the
        # repetitions, so that drift over the phase does not fall on one configuration.
        self.crash_next_suicide = False
        rc = self.phase(self.runs, required=4, resume=False, rounds=2)
        self.assertEqual(rc, rev_run.RC_OK)
        self.assertEqual(self.calls, (['suicide'] * 2 + ['switch_lafpc_CI'] * 2) * 2)
        self.assertEqual(self.builds, [self.runs[0].config_key, self.runs[1].config_key] * 2)
        for log in ('suicide_32.stm', 'switch_lafpc_CI_32.stm'):
            self.assertEqual(rev_run.count_complete_runs(self.read(log), GENOME), 4)
        self.assertEqual([r['label'] for r in self.records()], self.calls)

    def test_more_rounds_than_repetitions_is_one_repetition_per_round(self):
        self.crash_next_suicide = False
        self.assertEqual(self.phase(self.runs, required=2, resume=False, rounds=5), rev_run.RC_OK)
        self.assertEqual(self.calls, ['suicide', 'switch_lafpc_CI'] * 2)
        self.assertEqual(len(self.builds), 4)

    def test_rounds_resume_builds_only_what_has_a_shortfall(self):
        rc = self.phase(self.runs, required=2, resume=False, rounds=2)   # first suicide run crashes
        self.assertEqual(rc, rev_run.RC_FAILED_RUNS)
        self.assertEqual(self.calls, ['suicide', 'switch_lafpc_CI'] * 2)
        self.builds.clear()
        self.calls.clear()
        self.assertEqual(self.phase(self.runs, required=2, resume=True, rounds=2), rev_run.RC_OK)
        self.assertEqual(self.calls, ['suicide'])
        self.assertEqual(self.builds, [self.runs[0].config_key])

    def test_rounds_give_up_on_a_run_that_keeps_timing_out(self):
        # Three timeouts in a row skip the rest of a run's repetitions; in an interleaved phase
        # those three are in three rounds. Without the skip a livelocking point of E9cmax would
        # cost 10 x 600 s. Once every run of a configuration is skipped it is not built either.
        self.crash_next_suicide = False

        def executor(run):
            if run.label == 'suicide':
                return self.executor_ok(run)
            self.calls.append(run.label)
            return CFG_LAFPC + '\n', 'timeout', 600.0

        rc = rev_run.run_phase('EX', self.runs, self.tmp, required=6, resume=False, rounds=6,
                               builder=self.builder, executor=executor, log=quiet,
                               max_consec_timeouts=3)
        self.assertEqual(rc, rev_run.RC_FAILED_RUNS)
        self.assertEqual(self.calls.count('suicide'), 6)
        self.assertEqual(self.calls.count('switch_lafpc_CI'), 3)
        self.assertEqual(self.builds.count(self.runs[1].config_key), 3)
        self.assertEqual(self.builds.count(self.runs[0].config_key), 6)

    def test_round_slices(self):
        a, b = self.runs
        need = {a.ident: 5, b.ident: 2}
        got = [(j, key, lo, hi) for j, key, _, lo, hi in rev_run.round_slices(self.runs, need, 1)]
        self.assertEqual(got, [(0, a.config_key, 0, 5), (0, b.config_key, 0, 5)])
        got = [(j, key, lo, hi) for j, key, _, lo, hi in rev_run.round_slices(self.runs, need, 5)]
        self.assertEqual(got, [(0, a.config_key, 0, 1), (0, b.config_key, 0, 1),
                               (1, a.config_key, 1, 2), (1, b.config_key, 1, 2),
                               (2, a.config_key, 2, 3), (3, a.config_key, 3, 4),
                               (4, a.config_key, 4, 5)])
        self.assertEqual(rev_run.round_slices(self.runs, {a.ident: 0, b.ident: 0}, 3), [])

    def test_refuses_existing_results_without_resume(self):
        rev_run.run_phase('EX', self.runs[1:], self.tmp, required=1, resume=False,
                          builder=self.builder, executor=self.executor_ok, log=quiet)
        with self.assertRaises(rev_run.Refused) as cm:
            rev_run.run_phase('EX', self.runs[1:], self.tmp, required=1, resume=False,
                              builder=self.builder, executor=self.executor_ok, log=quiet)
        self.assertIn('--resume', str(cm.exception))

    def test_resume_refuses_foreign_results(self):
        # Logs that rev_run.py did not write, e.g. Task 2's E2 logs, whose meta.json has no
        # 'runner': their blocks must not count as complete runs.
        with open(os.path.join(self.tmp, 'switch_lafpc_CI_32.stm'), 'w') as f:
            f.write(block(GENOME, CFG_LAFPC, 'Time = 1.0'))
        for meta in (None, {'hostname': 'x', 'argv': ['simulation.py', '-switch_lafpc_CI']}):
            if meta is not None:
                with open(os.path.join(self.tmp, 'meta.json'), 'w') as f:
                    json.dump(meta, f)
            with self.assertRaises(rev_run.Refused) as cm:
                self.phase(self.runs[1:], 2, resume=True)
            self.assertIn('not written by rev_run.py', str(cm.exception))
            with self.assertRaises(rev_run.Refused) as cm:
                self.phase(self.runs[1:], 2, resume=False)
            self.assertNotIn('--resume', str(cm.exception))     # do not suggest resuming them
        self.assertEqual((self.calls, self.builds), ([], []))

    def test_resume_across_commits(self):
        self.phase(self.runs[1:], 1, resume=False)
        meta = self.meta()
        meta['switchstm']['hash'] = 'deadbeef' * 5
        with open(os.path.join(self.tmp, 'meta.json'), 'w') as f:
            json.dump(meta, f)
        with self.assertRaises(rev_run.Refused) as cm:
            self.phase(self.runs[1:], 2, resume=True)
        self.assertIn('--resume-across-commits', str(cm.exception))
        self.assertEqual(self.calls, ['switch_lafpc_CI'])
        # A complete phase writes nothing new, so it is not refused.
        self.assertEqual(self.phase(self.runs[1:], 1, resume=True), rev_run.RC_OK)
        # The explicit override resumes; the new execution records HEAD.
        self.assertEqual(self.phase(self.runs[1:], 2, resume=True, across_commits=True), rev_run.RC_OK)
        self.assertEqual(self.calls, ['switch_lafpc_CI'] * 2)
        self.assertEqual(self.records()[-1]['git_hash'], rev_run.git_head())
        self.assertEqual(self.meta()['switchstm']['hash'], rev_run.git_head())

    def test_resume_same_commit(self):
        self.phase(self.runs[1:], 1, resume=False)
        self.assertEqual(self.phase(self.runs[1:], 2, resume=True), rev_run.RC_OK)
        self.assertEqual(self.calls, ['switch_lafpc_CI'] * 2)
        self.assertEqual(len(self.read('meta_history.jsonl').splitlines()), 2)

    def test_config_mismatch_aborts_phase(self):
        def wrong(run):
            self.calls.append(run.label)
            return CFG_LAFPC.replace('POLICY=5', 'POLICY=2') + '\nTime = 1.0\n', 'ok', 0.1
        with self.assertRaises(rev_run.PhaseAborted):
            rev_run.run_phase('EX', self.runs[1:], self.tmp, required=3, resume=False,
                              builder=self.builder, executor=wrong, log=quiet)
        self.assertEqual(self.calls, ['switch_lafpc_CI'])  # stopped after the first run
        self.assertFalse(os.path.exists(os.path.join(self.tmp, 'switch_lafpc_CI_32.stm')))
        rejected = os.listdir(os.path.join(self.tmp, 'rejected'))
        self.assertEqual(rejected, ['switch_lafpc_CI_32.stm'])

    def test_missing_config_line_aborts_phase(self):
        def no_cfg(run):
            return 'Time = 1.0\n', 'ok', 0.1
        with self.assertRaises(rev_run.PhaseAborted):
            rev_run.run_phase('EX', self.runs[:1], self.tmp, required=1, resume=False,
                              builder=self.builder, executor=no_cfg, log=quiet)


class EstimateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_unknown_without_local_data(self):
        est = rev_run.estimate_phase('E8', ex.build('E8', 'epyc'), 20, self.tmp)
        self.assertIsNone(est['seconds'])
        self.assertEqual(rev_run.format_estimate(est), 'unknown')

    def test_median_local_time_plus_rebuilds(self):
        runs = ex.build('E8', 'epyc')
        d = os.path.join(self.tmp, 'E8', 'localhost')
        os.makedirs(d)
        with open(os.path.join(d, 'runs.jsonl'), 'w') as f:
            for r in runs:
                local = ex.Run(**{**r.__dict__, 'threads': 32})
                for w in (1.0, 2.0, 9.0):          # median 2.0
                    f.write(json.dumps(rev_run.run_record(local, 'local', 'ok', w, 0.0)) + '\n')
        est = rev_run.estimate_phase('E8', runs, 20, self.tmp)
        self.assertEqual(est['missing'], 0)
        self.assertAlmostEqual(est['seconds'], 50 * 20 * 2.0 + 5 * 60.0)
        # interleaved in 4 rounds: the same executions, every configuration built 4 times
        est = rev_run.estimate_phase('E8', runs, 20, self.tmp, rounds=4)
        self.assertEqual(est['rebuilds'], 20)
        self.assertAlmostEqual(est['seconds'], 50 * 20 * 2.0 + 20 * 60.0)


class DryRunTest(unittest.TestCase):
    def test_dry_run_of_an_interleaved_phase_says_so(self):
        def run(exp, mode):
            p = subprocess.run([sys.executable, REV_RUN, exp, '--profile', 'epyc', mode],
                               cwd=ROOT, capture_output=True, text=True)
            self.assertEqual(p.returncode, 0, p.stderr)
            return p.stdout.splitlines()
        out = run('E9cmax', '--dry-run')
        head = [l for l in out if not CMD_LINE.match(l)]        # short failure messages
        self.assertTrue(any('3 configurations (30 rebuilds)' in l for l in head), head)
        self.assertTrue(any('interleaved: 10 rounds' in l for l in head), head)
        self.assertEqual(sum(bool(CMD_LINE.match(l)) for l in out), 210)
        est = [l for l in run('E9cmax', '--estimate') if 'E9cmax' in l]
        self.assertRegex(est[0], r'210 runs x10\s+2100 executions\s+30 rebuilds')
        head = [l for l in run('E8', '--dry-run') if not CMD_LINE.match(l)]
        self.assertTrue(any('5 configurations (5 rebuilds)' in l for l in head), head)
        self.assertFalse(any('interleaved' in l for l in head), head)

    def test_dry_run_lists_commands(self):
        out_dir = os.path.join(ROOT, 'results', 'revision', 'E1', ex.hostname())
        existed = os.path.exists(out_dir)
        before_dir = os.stat(out_dir).st_mtime_ns if existed else None
        before = {f: os.stat(os.path.join(ROOT, f)).st_mtime_ns for f in CONFIG_FILES}
        p = subprocess.run([sys.executable, REV_RUN, 'E1', '--profile', 'epyc', '--dry-run'],
                           cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        cmds = [l for l in p.stdout.splitlines() if CMD_LINE.match(l)]
        self.assertEqual(len(cmds), 140)
        self.assertTrue(all('[x20]' in l and l.rstrip().endswith('_128.stm') for l in cmds), cmds[:2])
        self.assertIn('14 configurations', p.stdout)
        self.assertEqual(sum(l.startswith('config ') for l in p.stdout.splitlines()), 14)
        after = {f: os.stat(os.path.join(ROOT, f)).st_mtime_ns for f in CONFIG_FILES}
        self.assertEqual(before, after)
        self.assertEqual(os.path.exists(out_dir), existed)
        if existed:
            self.assertEqual(os.stat(out_dir).st_mtime_ns, before_dir)


# ---------------------------------------------------------------------------------------
# Task 13 (R22): m1 STAMP flag check, m2 config diff, m3 run_epyc.sh options, m4 E6m4 pinning
# ---------------------------------------------------------------------------------------

LIBSTM_CC = ('cc -I./include -I./src -DNDEBUG -DDESIGN=WRITE_BACK_ETL -DCM=CM_SUICIDE -DSWITCH_STM '
             '-DSWITCH_STM_TIME_PROFILE -DEPOCH_GC -O2 -DCOMPILE_FLAGS="-I./include -DSWITCH_STM '
             '-DSWITCH_STM_TIME_PROFILE" -c -o src/stm.o src/stm.c')
STAMP_GCC = ('gcc -Wall -pthread -O3 -I../lib -DLIST_NO_DUPLICATES -DSTM -I../../tinySTM/include '
             '-DTM_STATISTICS3 {flags} -c {src} -o {obj}')


def stamp_log(flags, odd=None):
    """Synthetic build log: libstm lines, STAMP compile lines with `flags`, link lines. odd =
    (source, flags) gives one STAMP file other flags."""
    lines = ['make: Entering directory', LIBSTM_CC, 'ar crus lib/libstm.a src/stm.o',
             "make[1]: Entering directory '/x/stamp-master/intruder'"]
    for src in ['decoder.c', 'intruder.c', '../lib/thread.c', '../lib/vector.c']:
        f = odd[1] if odd and odd[0] == src else flags
        lines.append(STAMP_GCC.format(flags=' '.join(f), src=src, obj=src[:-2] + '.o'))
    lines.append('g++ -L../../tinySTM/lib decoder.o intruder.o ../lib/thread.o -lpthread -lstm -o intruder')
    return '\n'.join(lines) + '\n'


SWITCH_INC = ['-I../../tinySTM/libaco', '-I../../tinySTM/src', '-I../../tinySTM/src/atomic_ops',
              '-DSWITCH_STM']


class StampFlagCheckTest(unittest.TestCase):
    def test_expected_stamp_flags(self):
        from scripts.revision import revlib
        on = lambda d: sorted(f for f, v in d.items() if v)
        self.assertEqual(on(revlib.expected_stamp_flags('suicide', [])), [])
        self.assertEqual(on(revlib.expected_stamp_flags('shrink', [])), ['SHRINK_ENABLE'])
        self.assertEqual(on(revlib.expected_stamp_flags('switch_laf', [])), ['SWITCH_STM'])
        self.assertEqual(on(revlib.expected_stamp_flags('switch_laf_CI', [])),
                         ['CONTENTION_INTENSITY', 'SWITCH_STM'])
        self.assertEqual(on(revlib.expected_stamp_flags('switch_lafpc', ['STM_LATENCY_PROFILE'])),
                         ['EPOCH_GC', 'STM_LATENCY_PROFILE', 'SWITCH_STM'])
        self.assertEqual(on(revlib.expected_stamp_flags('switch_rndpc_CI', ['SWITCH_STM_METRIC_PROFILE'])),
                         ['CONTENTION_INTENSITY', 'EPOCH_GC', 'SWITCH_STM', 'SWITCH_STM_METRIC_PROFILE'])
        d = revlib.expected_stamp_flags('ats', ['STM_THROUGHPUT_SAMPLE', 'SWITCH_STM_DEBUG_STATS'])
        self.assertEqual(on(d), ['STM_THROUGHPUT_SAMPLE', 'SWITCH_STM_DEBUG_STATS'])
        for f in ['SWITCH_STM', 'CONTENTION_INTENSITY', 'EPOCH_GC', 'STM_LATENCY_PROFILE',
                  'STM_THROUGHPUT_SAMPLE', 'SWITCH_STM_DEBUG_STATS', 'SWITCH_STM_METRIC_PROFILE',
                  'SWITCH_STM_TIME_PROFILE']:
            self.assertIn(f, d)               # every checked flag is listed, on or off
        self.assertIsNone(ex.expected_stamp_flags_for(ex.build('E5', 'local')[0]))
        self.assertIsNone(ex.expected_stamp_flags_for(
            [r for r in ex.build('E4', 'local') if r.label == 'mcats'][0]))

    def test_check_stamp_flags(self):
        from scripts.revision import revlib
        exp = revlib.expected_stamp_flags('switch_lafpc_CI', [])
        good = SWITCH_INC + ['-DCONTENTION_INTENSITY', '-DEPOCH_GC']
        # libstm's own -DSWITCH_STM_TIME_PROFILE (LIBSTM_CC) is not a STAMP line
        self.assertEqual(rev_run.check_stamp_flags(stamp_log(good), exp), [])
        p = rev_run.check_stamp_flags(stamp_log(good, ('../lib/thread.c', SWITCH_INC + ['-DEPOCH_GC'])), exp)
        self.assertEqual(len(p), 1, p)
        self.assertIn('-DCONTENTION_INTENSITY', p[0])
        self.assertIn('missing', p[0])
        self.assertIn('thread.c', p[0])
        p = rev_run.check_stamp_flags(stamp_log(good + ['-DSWITCH_STM_TIME_PROFILE']), exp)
        self.assertEqual(len(p), 1, p)
        self.assertIn('-DSWITCH_STM_TIME_PROFILE', p[0])
        self.assertIn('present', p[0])
        p = rev_run.check_stamp_flags(stamp_log(SWITCH_INC), revlib.expected_stamp_flags('suicide', []))
        self.assertEqual(len(p), 1, p)
        self.assertIn('-DSWITCH_STM ', p[0] + ' ')
        self.assertEqual(rev_run.check_stamp_flags(stamp_log([]), revlib.expected_stamp_flags('suicide', [])), [])
        p = rev_run.check_stamp_flags(LIBSTM_CC + '\n', exp)
        self.assertEqual(len(p), 1)
        self.assertIn('no STAMP compile line', p[0])


class BuilderChecksTest(unittest.TestCase):
    """Builder with simulate_*, git and the rebuilt-binaries check faked out."""

    def setUp(self):
        from unittest import mock
        self.tmp = tempfile.mkdtemp()
        self.flags = SWITCH_INC + ['-DCONTENTION_INTENSITY']
        self.diff = 'diff --git a/tinySTM/Makefile b/tinySTM/Makefile\n-x\n+y\n'
        self.restores = 0
        self.notes = []

        def fake_simulate(**kw):
            os.write(1, stamp_log(self.flags).encode())

        def fake_restore():
            self.restores += 1

        self.patches = [mock.patch.object(ex.sf, 'simulate_switch_stm', fake_simulate),
                        mock.patch.object(rev_run, 'restore_config_files', fake_restore),
                        mock.patch.object(rev_run, '_check_rebuilt', lambda *a, **k: None),
                        mock.patch.object(rev_run, 'git_config_diff', lambda: self.diff)]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)          # also when setUp fails below
        self.run_ = ex.Run('switch_laf_CI', 'laf', True, 5, [], 'intruder',
                           './intruder/intruder -a10 -l128 -n262144 -s1 -t', 32)
        self.builder = rev_run.Builder(log=self.notes.append)

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def build(self):
        self.builder(self.run_.config_key, [self.run_], self.tmp)

    def test_stamp_flags_checked_after_build(self):
        self.build()
        self.flags = SWITCH_INC                       # CI missing from STAMP
        with self.assertRaises(rev_run.PhaseAborted) as cm:
            self.build()
        self.assertIn('-DCONTENTION_INTENSITY', str(cm.exception))
        self.assertIn('build', str(cm.exception))
        self.flags = SWITCH_INC + ['-DCONTENTION_INTENSITY']
        self.build()                                  # only this build's part of the log counts

    def test_config_diff_saved_before_first_restore(self):
        self.build()
        path = os.path.join(self.tmp, 'config_diff_before_restore.patch')
        with open(path) as f:
            self.assertEqual(f.read(), self.diff)
        self.assertEqual(self.restores, 1)
        self.assertTrue(any(path in n and 'tinySTM/Makefile' in n and 'param.h' not in n
                            for n in self.notes), self.notes)
        self.diff = 'diff --git a/x b/x\n'
        self.build()                                  # not again within one invocation
        with open(path) as f:
            self.assertEqual(f.read(), 'diff --git a/tinySTM/Makefile b/tinySTM/Makefile\n-x\n+y\n')
        self.assertEqual(self.restores, 2)
        # a later invocation keeps the first file and writes a new one
        rev_run.Builder(log=self.notes.append)(self.run_.config_key, [self.run_], self.tmp)
        self.assertEqual(len([f for f in os.listdir(self.tmp) if f.startswith('config_diff')]), 2)

    def test_mcats_first_config_creates_build_dir(self):
        # E7's first configuration is MCATS: the build log's directory must be created
        from unittest import mock
        logs = []

        def fake_mcats_build(mcats_dir, tput, log_path):
            with open(log_path, 'w') as f:        # as mcats_run.build does
                f.write('built\n')
            logs.append(log_path)
            return True
        run = ex.Run('mcats', None, False, 5, [ex.TS], 'intruder',
                     '/x/stamp/intruder/intruder -a10 -l128 -n262144 -s1 -t', 32)
        out = os.path.join(self.tmp, 'fresh')
        with mock.patch.object(rev_run.mcats_run, 'build', fake_mcats_build), \
                mock.patch.object(rev_run, '_read', lambda path: ''):
            rev_run.Builder(log=self.notes.append)(run.config_key, [run], out)
        self.assertEqual(logs, [os.path.join(out, 'build', 'mcats.log')])
        self.assertTrue(os.path.isfile(logs[0]))

    def test_no_file_for_clean_config(self):
        self.diff = ''
        self.build()
        self.assertFalse([f for f in os.listdir(self.tmp) if f.startswith('config_diff')])


class RunEpycOptionsTest(unittest.TestCase):
    def test_options_passed_to_rev_run(self):
        top = tempfile.mkdtemp()
        try:
            # <top>/scripts/revision/: run_epyc.sh takes its lock (runlock.py) under <top>/results
            tmp = os.path.join(top, 'scripts', 'revision')
            os.makedirs(tmp)
            for f in ('run_epyc.sh', 'runlock.py'):
                shutil.copy(os.path.join(ROOT, 'scripts', 'revision', f), tmp)
            with open(os.path.join(tmp, 'rev_run.py'), 'w') as f:
                f.write('import sys\nprint("ARGS " + " ".join(sys.argv[1:]))\n')
            p = subprocess.run(['bash', os.path.join(tmp, 'run_epyc.sh'), '--only', 'E1,E6m4',
                                '--allow-oversubscribe', '--max-consecutive-timeouts', '7',
                                '--resume-across-commits', '--resume'],
                               capture_output=True, text=True)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            calls = [l[5:] for l in p.stdout.splitlines() if l.startswith('ARGS ')]
            self.assertEqual(len(calls), 3, p.stdout)          # estimate + two phases
            for c in calls:
                toks = c.split()
                self.assertIn('--allow-oversubscribe', toks)
                self.assertIn('--resume-across-commits', toks)
                self.assertIn('--resume', toks)
                i = toks.index('--max-consecutive-timeouts')
                self.assertEqual(toks[i + 1], '7')
            p = subprocess.run(['bash', os.path.join(tmp, 'run_epyc.sh'), '--max-consecutive-timeouts'],
                               capture_output=True, text=True)
            self.assertEqual(p.returncode, 2)
        finally:
            shutil.rmtree(top)


class RunEpycShutdownTest(unittest.TestCase):
    """run_epyc.sh --shutdown: power the EC2 instance off when the campaign ends, so that it does
    not idle. The script runs here with a stub rev_run.py and a stub `sudo` first in PATH that
    only records its arguments: nothing in these tests can shut a machine down."""

    REV_RUN_STUB = ('import os, sys, time\n'
                    'print("ARGS " + " ".join(sys.argv[1:]), flush=True)\n'
                    'if "--estimate" in sys.argv or "--dry-run" in sys.argv:\n'
                    '    sys.exit(0)\n'
                    'time.sleep(float(os.environ.get("STUB_SLEEP", "0")))\n'
                    'sys.exit(int(os.environ.get("STUB_RC", "0")))\n')
    SUDO_STUB = '#!/bin/sh\necho "$*" >> "$SUDO_LOG"\nexit "${SUDO_RC:-0}"\n'

    def setUp(self):
        self.top = tempfile.mkdtemp()
        rev = os.path.join(self.top, 'scripts', 'revision')
        os.makedirs(rev)
        for f in ('run_epyc.sh', 'runlock.py'):
            shutil.copy(os.path.join(ROOT, 'scripts', 'revision', f), rev)
        with open(os.path.join(rev, 'rev_run.py'), 'w') as f:
            f.write(self.REV_RUN_STUB)
        self.script = os.path.join(rev, 'run_epyc.sh')
        self.bin = os.path.join(self.top, 'bin')
        os.makedirs(self.bin)
        self.sudo = os.path.join(self.bin, 'sudo')
        with open(self.sudo, 'w') as f:
            f.write(self.SUDO_STUB)
        os.chmod(self.sudo, 0o755)
        self.sudo_log = os.path.join(self.top, 'sudo.log')
        self.tag = os.path.join(self.top, 'board_asset_tag')     # as on an EC2 Nitro instance
        with open(self.tag, 'w') as f:
            f.write('i-0af01c0123456789a\n')

    def tearDown(self):
        shutil.rmtree(self.top)

    def env(self, **kw):
        env = dict(os.environ, PATH=self.bin + os.pathsep + os.environ['PATH'],
                   SUDO_LOG=self.sudo_log, REV_ASSET_TAG_FILE=self.tag, **kw)
        self.assertEqual(shutil.which('sudo', path=env['PATH']), self.sudo)   # never the real one
        return env

    def run_epyc(self, *args, **env):
        return subprocess.run(['bash', self.script, '--only', 'E1,E6m4', *args],
                              capture_output=True, text=True, env=self.env(**env))

    def start(self, *args, **env):
        """Start a campaign whose phase sleeps; return it once the phase is running."""
        p = subprocess.Popen(['bash', self.script, '--only', 'E1', *args], stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True, env=self.env(STUB_SLEEP='60', **env))
        seen = []
        for line in p.stdout:
            seen.append(line)
            if line.startswith('ARGS E1 ') and '--estimate' not in line:
                return p, seen
        p.wait()
        self.fail('the phase never started: ' + ''.join(seen) + p.stderr.read())

    def stop(self, p):
        p.terminate()
        out, err = p.communicate(timeout=30)
        return out + err

    def sudo_calls(self):
        if not os.path.exists(self.sudo_log):
            return []
        with open(self.sudo_log) as f:
            return f.read().splitlines()

    def power_offs(self):
        return [c for c in self.sudo_calls() if 'shutdown -h' in c]

    @staticmethod
    def phases(p):
        return [l.split()[1] for l in p.stdout.splitlines()
                if l.startswith('ARGS ') and '--estimate' not in l]

    def test_powers_off_five_minutes_after_the_campaign(self):
        p = self.run_epyc('--shutdown')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.phases(p), ['E1', 'E6m4'])
        calls = self.sudo_calls()
        # sudo is checked before anything runs; a power-off pending from an earlier campaign is
        # cancelled; the power-off comes last
        self.assertEqual(calls[:2], ['-n true', '-n shutdown -c'])
        self.assertRegex(calls[2], r'^-n shutdown -h \+5 ')
        self.assertEqual(len(calls), 3)
        self.assertLess(p.stdout.index('all phases done'), p.stdout.index('powers off in 5 minutes'))
        self.assertIn('sudo shutdown -c', p.stdout)                   # how to keep it up
        self.assertNotIn('--shutdown', ' '.join(l for l in p.stdout.splitlines() if l.startswith('ARGS ')))

    def test_powers_off_whatever_the_outcome_and_keeps_the_exit_code(self):
        for rc, ran in ((3, ['E1', 'E6m4']), (4, ['E1']), (2, ['E1'])):   # failed runs; aborted; refused
            with self.subTest(rc=rc):
                if os.path.exists(self.sudo_log):
                    os.remove(self.sudo_log)
                p = self.run_epyc('--shutdown', STUB_RC=str(rc))
                self.assertEqual(p.returncode, rc, p.stdout + p.stderr)
                self.assertEqual(self.phases(p), ran)
                self.assertEqual(len(self.power_offs()), 1, self.sudo_calls())

    def test_stays_up_without_the_flag(self):
        p = self.run_epyc()
        self.assertEqual((p.returncode, self.sudo_calls()), (0, []), p.stdout + p.stderr)

    def test_dry_run_never_powers_off(self):
        p = self.run_epyc('--dry-run', '--shutdown')
        self.assertEqual((p.returncode, self.sudo_calls()), (0, []), p.stdout + p.stderr)
        self.assertIn('--shutdown: ignored with --dry-run', p.stdout)

    def test_refused_on_a_machine_that_is_not_an_ec2_instance(self):
        for content in ('Default string\n', 'i-\n', '', None):   # a workstation; ...; no such file
            with self.subTest(content=content):
                if os.path.exists(self.tag):
                    os.remove(self.tag)
                if content is not None:
                    with open(self.tag, 'w') as f:
                        f.write(content)
                p = self.run_epyc('--shutdown')
                self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
                self.assertIn('not an EC2 instance', p.stderr)
                self.assertEqual((self.phases(p), self.sudo_calls()), ([], []))

    def test_refused_at_the_start_when_sudo_needs_a_password(self):
        # found out before the campaign, not five hours later when the power-off fails
        p = self.run_epyc('--shutdown', SUDO_RC='1')
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertIn('sudo', p.stderr)
        self.assertEqual((self.phases(p), self.sudo_calls()), ([], ['-n true']))

    def test_stays_up_after_a_signal(self):
        # someone stopped the campaign by hand: they are there, and the machine is theirs
        p, _ = self.start('--shutdown')
        text = self.stop(p)
        self.assertEqual(p.returncode, 130, text)
        self.assertEqual(self.power_offs(), [])
        self.assertIn('stays up', text)

    def test_a_refused_second_campaign_does_not_power_off_under_the_first(self):
        first, _ = self.start()                       # holds the lock
        try:
            p = self.run_epyc('--shutdown')
            self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
            self.assertEqual(self.phases(p), [])
            self.assertEqual(self.sudo_calls(), ['-n true'])      # no power-off, and no cancel
        finally:
            self.stop(first)

    def test_help_describes_the_option(self):
        p = subprocess.run(['bash', self.script, '--help'], capture_output=True, text=True, env=self.env())
        self.assertEqual(p.returncode, 0)
        self.assertIn('--shutdown', p.stdout)
        self.assertIn('terminate', p.stdout)          # the warning about the shutdown behavior
        self.assertNotIn('set -u', p.stdout)


LSCPU_HYBRID = """CPU CORE    MAXMHZ
  0    0 5500.0000
  1    0 5500.0000
  2    1 5500.0000
  3    1 5500.0000
  4    2 5800.0000
  5    2 5800.0000
  6    3 5800.0000
  7    3 5800.0000
  8    4 4300.0000
  9    5 4300.0000
"""
LSCPU_EPYC = 'CPU CORE MAXMHZ\n' + ''.join(f'{c} {c % 4} 3700.0000\n' for c in range(8))
LSCPU_NOMHZ = 'CPU CORE MAXMHZ\n0 0 -\n1 0 -\n2 1 -\n3 1 -\n'


class PinTest(unittest.TestCase):
    def test_cpusel_matches_run_all_rule(self):
        from scripts.revision import cpusel
        self.assertEqual(cpusel.pick(LSCPU_HYBRID), (4, 6))     # max-MAXMHZ group, other core
        self.assertEqual(cpusel.pick(LSCPU_EPYC), (0, 1))       # CPU 4 is CPU 0's SMT sibling
        self.assertEqual(cpusel.pick(LSCPU_NOMHZ), (0, 2))      # no MAXMHZ: all in one group
        with open(os.path.join(ROOT, 'microbench', 'run_all.sh')) as f:
            text = f.read()
        self.assertIn('scripts/revision/cpusel.py', text)       # run_all.sh uses the same rule
        self.assertNotIn('grp = [', text)

    def test_cpusel_cli_as_run_all_calls_it(self):
        # the rule itself: a REV_PIN_CPU override in the caller's environment must not leak in
        env = {k: v for k, v in os.environ.items() if k not in ('REV_PIN_CPU', 'REV_PIN_CPU2')}
        p = subprocess.run([sys.executable, os.path.join(ROOT, 'scripts', 'revision', 'cpusel.py')],
                           input=LSCPU_HYBRID, capture_output=True, text=True, env=env)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(p.stdout, '4 6\n')

    def test_only_e6m4_is_pinned(self):
        for exp in ex.EXPERIMENTS:
            if exp in ('E4', 'E7') and not os.path.isdir(ex.MCATS_DIR):
                continue
            runs = ex.build(exp, 'local')
            self.assertEqual({r.pinned for r in runs}, {exp == 'E6m4'}, exp)
        self.assertTrue(all(r.threads == 1 for r in ex.build('E6m4', 'epyc')))

    def test_execute_pins_with_taskset(self):
        from unittest import mock
        run = ex.build('E6m4', 'local')[0]
        seen = []

        def fake(cmd, cwd, env=None, timeout=rev_run.TIMEOUT):
            seen.append(cmd)
            return 'out', 'ok', 0.1

        with mock.patch.object(rev_run, 'run_command', fake):
            rev_run.execute(run, self.id(), pin_cpu=8)
            rev_run.execute(run, self.id())
        self.assertEqual(seen, ['taskset -c 8 ' + run.full_cmd, run.full_cmd])

    def test_pin_cpu_for_phase(self):
        from unittest import mock
        from scripts.revision import cpusel
        with mock.patch.object(cpusel, 'default_cpus', lambda: (8, 10)):
            self.assertEqual(rev_run.pin_cpu_for(ex.build('E6m4', 'local')), 8)
            self.assertIsNone(rev_run.pin_cpu_for(ex.build('E6m6', 'local')))

    def test_dry_run_shows_pin(self):
        p = subprocess.run([sys.executable, REV_RUN, 'E6m4', '--profile', 'local', '--dry-run'],
                           cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertRegex(p.stdout, r'pinned with taskset -c \d+')


class McatsConfTest(unittest.TestCase):
    """Final review I2 (ruling R30): every MCATS run gets its benchmark's mcats_conf.txt, as
    stmMCATS's run_experiments.py does, and the CONFIG check expects exactly that conf."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.mcats = os.path.join(self.tmp, 'stmMCATS')
        for folder, tx in (('bayes', 10), ('labyrinth', 10), ('intruder', 1000)):
            os.makedirs(os.path.join(self.mcats, 'stamp', folder))
            with open(os.path.join(self.mcats, 'stamp', folder, 'mcats_conf.txt'), 'w') as f:
                f.write(f'TX_PER_CYCLE={tx} INITIAL_MAX_ADMITTED_TX=8\n')
        self.out = os.path.join(self.tmp, 'out')

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def run_of(self, bench):
        b = bench.split('_')[0]
        return ex.Run('mcats', None, False, 5, [ex.TS], bench, f'{self.mcats}/stamp/{b}/{b} -t', 32)

    def test_expected_config_agrees_with_the_conf_written(self):
        from unittest import mock
        from scripts.revision import mcats_run
        seen = []

        def fake(cmd, cwd, env=None, timeout=rev_run.TIMEOUT):
            with open(os.path.join(cwd, 'mcats_conf.txt')) as f:
                seen.append(mcats_run.parse_conf(f.read()))
            return 'out', 'ok', 0.1

        with mock.patch.object(ex, 'MCATS_DIR', self.mcats), mock.patch.object(rev_run, 'run_command', fake):
            for bench, tx in (('bayes', '10'), ('labyrinth', '10'), ('genome', '1000'),
                              ('intruder_long', '1000'), ('genome_long', '1000'), ('bayes', '10')):
                run = self.run_of(bench)
                rev_run.execute(run, self.out)
                cfg = ex.expected_config_for(run)
                self.assertEqual((cfg['TX_PER_CYCLE'], cfg['INIT_ADMITTED']),
                                 (seen[-1]['TX_PER_CYCLE'], seen[-1]['INITIAL_MAX_ADMITTED_TX']), bench)
                self.assertEqual(cfg['TX_PER_CYCLE'], tx, bench)
                rec = rev_run.run_record(run, 'test', 'ok', 0.1, 0.0)
                self.assertEqual(rec['mcats_conf']['TX_PER_CYCLE'], tx, bench)
        self.assertEqual(rev_run.run_record(ex.Run('suicide', None, False, 5, [], 'genome', GENOME, 32),
                                            'test', 'ok', 0.1, 0.0).get('mcats_conf'), None)

    def test_meta_records_the_per_benchmark_rule(self):
        from unittest import mock
        with mock.patch.object(ex, 'MCATS_DIR', self.mcats):
            m = rev_run.mcats_conf_meta([self.run_of('bayes'), self.run_of('genome'), self.run_of('bayes'),
                                         ex.Run('suicide', None, False, 5, [], 'genome', GENOME, 32)])
        self.assertIn('per benchmark', m['rule'])
        self.assertEqual(sorted(m['per_bench']), ['bayes', 'genome'])
        self.assertEqual(m['per_bench']['bayes'], {'source': 'stamp/bayes/mcats_conf.txt',
                                                   'TX_PER_CYCLE': '10', 'INITIAL_MAX_ADMITTED_TX': '8'})
        self.assertEqual(m['per_bench']['genome']['source'], 'MCATS_CONF')
        self.assertIsNone(rev_run.mcats_conf_meta(ex.build('E8', 'local')))

    @unittest.skipUnless(os.path.isdir(os.path.join(ex.MCATS_DIR, 'stamp')), 'no MCATS tree')
    def test_real_tree_registry(self):
        e7 = {(r.bench, r.threads): r for r in ex.build('E7', 'local') if r.label == 'mcats'}
        for bench, tx in (('bayes', '10'), ('labyrinth', '10'), ('genome', '1000'), ('yada', '1000'),
                          ('genome_long', '1000'), ('vacation_high_long', '1000')):
            run = e7[(bench, 32)]
            self.assertEqual(ex.expected_config_for(run)['TX_PER_CYCLE'], tx, bench)


class CompilerTest(unittest.TestCase):
    """Final review 2, I-4. libstm and the microbenchmarks build with make's CC ('cc', or $CC);
    STAMP compiles with 'gcc' and links with 'g++' (Defines.common.mk). A phase must be built by
    one compiler, and meta.json must name it."""

    GCC11 = '(Ubuntu 11.4.0-1ubuntu1~22.04) 11.4.0'
    GCC12 = '(Ubuntu 12.3.0-1ubuntu1~22.04) 12.3.0'

    def toolchain(self, versions, CC=None):
        """A PATH whose first directory has fake compilers printing the given version lines."""
        from unittest import mock
        d = tempfile.mkdtemp(prefix='t_cc_')
        self.addCleanup(shutil.rmtree, d)
        for name, line in versions.items():
            path = os.path.join(d, name)
            with open(path, 'w') as f:
                f.write(f"#!/bin/sh\necho '{line}'\necho 'Copyright (C) Free Software Foundation'\n")
            os.chmod(path, 0o755)
        env = dict(os.environ, PATH=d + os.pathsep + os.environ['PATH'])
        env.pop('CC', None)
        if CC is not None:
            env['CC'] = CC
        return mock.patch.dict(os.environ, env, clear=True)

    def same(self, v):
        return {'cc': 'cc ' + v, 'gcc': 'gcc ' + v, 'g++': 'g++ ' + v}

    def test_one_compiler_under_all_names_is_accepted(self):
        with self.toolchain(self.same(self.GCC12)):
            self.assertEqual(rev_run.revlib.compiler_problems(), [])
            self.assertIsNone(rev_run.revlib.linker_note())

    def test_the_program_name_is_not_part_of_the_identity(self):
        # a gcc-12 reached through a symlink named 'cc' may still print its own name
        with self.toolchain({'cc': 'gcc-12 ' + self.GCC12, 'gcc': 'gcc ' + self.GCC12,
                             'g++': 'g++ ' + self.GCC12}):
            self.assertEqual(rev_run.revlib.compiler_problems(), [])

    def test_cc_and_gcc_of_different_versions_are_refused(self):
        v = dict(self.same(self.GCC11), cc='cc ' + self.GCC12)
        with self.toolchain(v):
            problems = rev_run.revlib.compiler_problems()
        self.assertEqual(len(problems), 1, problems)
        self.assertIn('12.3.0', problems[0])
        self.assertIn('11.4.0', problems[0])

    def test_CC_in_the_environment_is_refused(self):
        with self.toolchain(self.same(self.GCC11), CC='gcc-12'):
            problems = rev_run.revlib.compiler_problems()
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("CC='gcc-12'", problems[0])

    def test_a_different_gxx_is_a_note_not_a_refusal(self):
        # g++ only links STAMP's C objects
        v = dict(self.same(self.GCC11), **{'g++': 'g++ (Ubuntu 10.5.0-1ubuntu1~22.04) 10.5.0'})
        with self.toolchain(v):
            self.assertEqual(rev_run.revlib.compiler_problems(), [])
            note = rev_run.revlib.linker_note()
        self.assertIn('10.5.0', note)
        self.assertIn('11.4.0', note)

    def test_preflight_reports_compiler_problems(self):
        import argparse
        with self.toolchain(self.same(self.GCC11), CC='gcc-12'):
            problems = rev_run.preflight([], argparse.Namespace(allow_oversubscribe=False))
        self.assertTrue([p for p in problems if "CC='gcc-12'" in p], problems)

    def test_meta_names_every_compiler(self):
        v = dict(self.same(self.GCC11), cc='cc ' + self.GCC12)
        out = tempfile.mkdtemp(prefix='t_cc_meta_')
        self.addCleanup(shutil.rmtree, out)
        with self.toolchain(v):
            path = rev_run.revlib.write_meta(out, ['x'])
        with open(path) as f:
            meta = json.load(f)
        self.assertTrue(meta['cc'].startswith('cc ' + self.GCC12), meta['cc'])
        self.assertTrue(meta['gcc'].startswith('gcc ' + self.GCC11), meta['gcc'])
        self.assertTrue(meta['g++'].startswith('g++ ' + self.GCC11), meta['g++'])


if __name__ == '__main__':
    unittest.main()
