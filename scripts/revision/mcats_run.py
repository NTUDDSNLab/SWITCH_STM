#!/usr/bin/env python3
"""Run STAMP benchmarks on MCATS (stmMCATS) for the revision experiments (E4/E7).

Toggles STM_THROUGHPUT_SAMPLE in MCATS's tinySTM/Makefile, rebuilds with compile.sh, runs
each benchmark with STM_STATS=1 and appends the raw output to <out>/mcats_<threads>.stm. Before
every run it writes the benchmark's own mcats_conf.txt into the run directory (conf_for: MCATS's
stamp/<folder>/mcats_conf.txt, else MCATS_CONF; TX_PER_CYCLE=10 for bayes and labyrinth, 1000
for the rest), as stmMCATS's run_experiments.py does; meta.json records the conf per benchmark.
A failed build, a non-zero exit and a 600 s timeout are all recorded in the log (and the
build failure also in <out>/build_failed.txt); none are dropped silently.

Usage:
  python3 scripts/revision/mcats_run.py --threads "4 32" --bench "intruder genome" \
      --runs 1 --tput [--long] [--out DIR]
"""
import argparse
import importlib.util
import os
import re
import signal
import socket
import subprocess
import sys

sys.dont_write_bytecode = True

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from scripts.revision import revlib  # noqa: E402
from scripts.revision.inputs import LONG_INPUTS  # noqa: E402

MCATS_DIR = os.path.realpath(os.path.join(revlib.REPO_ROOT, 'MCATS'))
TIMEOUT = 600
# The fallback conf: stmMCATS's root mcats_conf.txt. A benchmark whose app folder has its own
# stamp/<folder>/mcats_conf.txt runs with that one instead (conf_for, ruling R30).
MCATS_CONF = 'TX_PER_CYCLE=1000 INITIAL_MAX_ADMITTED_TX=8\n'
CONF_KEYS = ('TX_PER_CYCLE', 'INITIAL_MAX_ADMITTED_TX')
CONF_RULE = ('per benchmark: MCATS/stamp/<bench folder>/mcats_conf.txt (folder = benchmark name up to '
             'the first "_", e.g. kmeans_low -> kmeans, genome_long -> genome) copied into the run '
             'directory before every run, else mcats_run.MCATS_CONF (as stmMCATS run_experiments.py)')
FLAG = 'STM_THROUGHPUT_SAMPLE'


def toggle_define(content, flag, on):
    """Line-anchored toggle of the '-D<flag>' / '-U<flag>' pair in MCATS's tinySTM/Makefile."""
    for d, active in (('D', on), ('U', not on)):
        pat = r'^(?:#[ \t]*)*DEFINES[ \t]*\+=[ \t]*-' + d + re.escape(flag) + r'[ \t]*$'
        new = ('' if active else '# ') + f'DEFINES += -{d}{flag}'
        content, n = re.subn(pat, new, content, flags=re.MULTILINE)
        if n != 1:
            raise RuntimeError(f"Expected exactly one '-{d}{flag}' line, found {n}")
    return content


def parse_conf(text):
    """'TX_PER_CYCLE=10 INITIAL_MAX_ADMITTED_TX=8' -> {'TX_PER_CYCLE': '10', ...}."""
    return dict(tok.split('=', 1) for tok in text.split() if '=' in tok)


def conf_for(bench, mcats_dir=MCATS_DIR):
    """The mcats_conf.txt a run of benchmark `bench` uses, the way stmMCATS's own
    run_experiments.py picks it (l.156-172): stamp/<bench.split('_')[0]>/mcats_conf.txt if that
    file exists, else MCATS_CONF. Returns {'text', 'source', 'values'}; source is the path
    relative to the MCATS tree, or 'MCATS_CONF'. Today bayes and labyrinth have TX_PER_CYCLE=10,
    every other benchmark 1000. One helper for rev_run.py, experiments.expected_config_for and
    this script's CLI."""
    rel = f"stamp/{bench.split('_')[0]}/mcats_conf.txt"
    path = os.path.join(mcats_dir, rel)
    if os.path.isfile(path):
        with open(path) as f:
            text, source = f.read(), rel
    else:
        text, source = MCATS_CONF, 'MCATS_CONF'
    values = parse_conf(text)
    missing = [k for k in CONF_KEYS if k not in values]
    if missing:
        raise RuntimeError(f'{os.path.join(mcats_dir, rel) if source == rel else source} has no {missing}')
    return {'text': text, 'source': source, 'values': values}


def write_conf(rundir, bench, mcats_dir=MCATS_DIR):
    """Write the benchmark's conf (conf_for) to <rundir>/mcats_conf.txt; return it."""
    conf = conf_for(bench, mcats_dir)
    with open(os.path.join(rundir, 'mcats_conf.txt'), 'w') as f:
        f.write(conf['text'])
    return conf


def conf_record(bench, mcats_dir=MCATS_DIR):
    """{'source', 'TX_PER_CYCLE', 'INITIAL_MAX_ADMITTED_TX'} for runs.jsonl and meta.json."""
    conf = conf_for(bench, mcats_dir)
    return dict({'source': conf['source']}, **{k: conf['values'][k] for k in CONF_KEYS})


def set_flag(mcats_dir, on):
    path = os.path.join(mcats_dir, 'tinySTM', 'Makefile')
    with open(path) as f:
        content = f.read()
    with open(path, 'w') as f:
        f.write(toggle_define(content, FLAG, on))


def load_standard_benchmarks(mcats_dir):
    """name -> command (relative to the MCATS root, thread count to be appended)."""
    spec = importlib.util.spec_from_file_location('mcats_run_experiments',
                                                  os.path.join(mcats_dir, 'run_experiments.py'))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return {b['name']: b['cmd'] for b in mod.BENCHMARKS}


def build_command(name, threads, standard, long_inputs, mcats_dir):
    """Full command line for one run. Binary and input paths become absolute so the run
    directory can hold its own mcats_conf.txt."""
    if long_inputs:
        if name not in LONG_INPUTS:
            raise KeyError(f"no long input for '{name}' (have {sorted(LONG_INPUTS)})")
        binary = name.split('_')[0]
        cmd = f"stamp/{binary}/{binary} {LONG_INPUTS[name]}"
    else:
        if name not in standard:
            raise KeyError(f"unknown benchmark '{name}' (have {sorted(standard)})")
        cmd = standard[name]
    cmd = re.sub(r'(^|\s)stamp/', lambda m: m.group(1) + mcats_dir + '/stamp/', cmd)
    return f"{cmd}{threads}"


def parse_ts(text):
    """Parse the TS block. Returns dict(interval_us, rows=[(t_us, commits, aborts, extras...)],
    cpu_us) or None when there is no TS_BEGIN."""
    interval = None
    rows = []
    cpu = None
    for line in text.splitlines():
        if line.startswith('TS_BEGIN'):
            m = re.search(r'interval_us=(\d+)', line)
            interval = int(m.group(1)) if m else None
        elif line.startswith('TS '):
            rows.append(tuple(int(x) for x in line.split()[1:]))
        elif line.startswith('TS_CPU_US='):
            cpu = int(line.split('=', 1)[1])
    if interval is None and not rows:
        return None
    return {'interval_us': interval, 'rows': rows, 'cpu_us': cpu}


def build(mcats_dir, tput, log_path):
    set_flag(mcats_dir, tput)
    p = subprocess.run(['./compile.sh'], cwd=mcats_dir, capture_output=True, text=True)
    with open(log_path, 'w') as f:
        f.write(p.stdout)
        f.write(p.stderr)
    return p.returncode == 0


def run_one(cmd, cwd, timeout=TIMEOUT):
    """Run cmd; returns (output, status) with status 'ok', 'exit=<n>' or 'timeout'."""
    env = dict(os.environ, STM_STATS='1')
    proc = subprocess.Popen(cmd, cwd=cwd, shell=True, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, env=env,
                            start_new_session=True)
    try:
        out, _ = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        out, _ = proc.communicate()
        return out or '', 'timeout'
    return out, ('ok' if proc.returncode == 0 else f'exit={proc.returncode}')


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--threads', default='4 32', help='space-separated thread counts')
    ap.add_argument('--bench', default='intruder', help='space-separated benchmark names')
    ap.add_argument('--runs', type=int, default=1)
    ap.add_argument('--tput', action='store_true', help='enable the throughput sampler (TS lines)')
    ap.add_argument('--long', action='store_true', help='use LONG_INPUTS instead of the standard inputs')
    ap.add_argument('--out', default=os.path.join(revlib.REPO_ROOT, 'results', 'revision', 'mcats',
                                                  socket.gethostname()))
    ap.add_argument('--mcats-dir', default=MCATS_DIR)
    ap.add_argument('--no-build', action='store_true', help='skip toggling the flag and compile.sh')
    args = ap.parse_args(argv)

    threads = [int(t) for t in args.threads.split()]
    benches = args.bench.split()
    mcats_dir = os.path.realpath(args.mcats_dir)
    standard = load_standard_benchmarks(mcats_dir)
    # Validate every command up front so a typo does not cost a build.
    for b in benches:
        build_command(b, 1, standard, args.long, mcats_dir)

    os.makedirs(args.out, exist_ok=True)
    revlib.write_meta(args.out, sys.argv if argv is None else argv,
                      {'mcats_conf': {'rule': CONF_RULE,
                                      'per_bench': {b: conf_record(b, mcats_dir) for b in benches}}})

    if not args.no_build:
        print(f"Building MCATS (tput={'on' if args.tput else 'off'}) ...", flush=True)
        if not build(mcats_dir, args.tput, os.path.join(args.out, 'build.log')):
            with open(os.path.join(args.out, 'build_failed.txt'), 'w') as f:
                f.write(f"MCATS build failed (tput={args.tput}); see build.log\n")
            print("BUILD FAILED, see", os.path.join(args.out, 'build.log'), file=sys.stderr)
            return 2

    rundir = os.path.join(args.out, 'rundir')
    os.makedirs(rundir, exist_ok=True)

    failures = 0
    for t in threads:
        log = os.path.join(args.out, f'mcats_{t}.stm')
        for b in benches:
            cmd = build_command(b, t, standard, args.long, mcats_dir)
            for r in range(args.runs):
                print(f"[{b} threads={t} run {r + 1}/{args.runs}] {cmd}", flush=True)
                write_conf(rundir, b, mcats_dir)        # the benchmark's own conf (R30)
                out, status = run_one(cmd, rundir)
                with open(log, 'a') as f:
                    f.write(f"Executing: {cmd}\n")
                    f.write(out)
                    if not out.endswith('\n'):
                        f.write('\n')
                    if status != 'ok':
                        f.write(f"RUN_FAILED: {status} cmd={cmd}\n")
                if status != 'ok':
                    failures += 1
                    print(f"  FAILED: {status}", file=sys.stderr)
    return 1 if failures else 0


if __name__ == '__main__':
    sys.exit(main())
