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
               'DESIGN=WBETL LAT=0 TS=0 SWDBG=0')
CFG_LAFPC = ('CONFIG: SWITCH_STM=1 POLICY=5 CMAX=5 CI=1 CM=SUICIDE POLKA=0 SHRINK=0 ATS=0 '
             'DESIGN=WBETL LAT=0 TS=0 SWDBG=0')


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

    def test_e1_labels(self):
        want = {f'switch_{p}' for p in POLICIES} | {f'switch_{p}_CI' for p in POLICIES}
        self.assertEqual(labels(ex.build('E1', 'epyc')), want)
        self.assertEqual({r.bench for r in ex.build('E1', 'epyc')}, set(ex.STAMP10))
        self.assertEqual(len(ex.STAMP10), 10)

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
                                   'E6m4': 5, 'E6m6': 5, 'E7': 20})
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

    def test_cmax_default_everywhere_except_ablation(self):
        for exp in ex.EXPERIMENTS:
            for r in ex.build(exp, 'epyc'):
                if r.cmax != 5:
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
                                          'E6m4', 'E6m6'])
        with open(os.path.join(ROOT, 'scripts', 'revision', 'run_epyc.sh')) as f:
            text = f.read()
        self.assertIn('PHASES=(E8 E1 E7 E3 E4 E2 E5 E6abl E6m4 E6m6)', text)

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
        self.assertEqual((d.get('SWITCH_STM'), d.get('SWDBG'), len(d)), ('0', '0', 12))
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


class DryRunTest(unittest.TestCase):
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


if __name__ == '__main__':
    unittest.main()
