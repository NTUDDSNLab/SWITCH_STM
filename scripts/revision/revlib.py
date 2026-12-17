"""Shared helpers for the PARCO revision experiments."""
import datetime
import json
import os
import socket
import subprocess
import sys

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

POLICY_IDS = {'rnd': 0, 'seq': 1, 'laf': 2, 'maf': 3, 'rndpc': 4, 'lafpc': 5, 'lafb': 6,
              'lafpcw': 7, 'lafpcn': 8}
CONFIG_KEYS = ['SWITCH_STM', 'POLICY', 'CMAX', 'CI', 'CM', 'POLKA', 'SHRINK', 'ATS',
               'DESIGN', 'LAT', 'TS', 'SWDBG', 'TP', 'MP', 'SWC', 'FC']
EXTRA_KEYS = {'STM_LATENCY_PROFILE': 'LAT', 'STM_THROUGHPUT_SAMPLE': 'TS',
              'SWITCH_STM_DEBUG_STATS': 'SWDBG', 'SWITCH_STM_METRIC_PROFILE': 'MP',
              'SWITCH_STM_COST_PROFILE': 'SWC', 'SWITCH_STM_FULL_CTX': 'FC'}
# -D flags whose presence on STAMP's compile lines follows from a run label and its extra flags
# (rev_run.py checks the build log). SWITCH_STM_TIME_PROFILE is never on in rev_run builds.
STAMP_CHECK_FLAGS = ['SWITCH_STM', 'CONTENTION_INTENSITY', 'EPOCH_GC', 'SHRINK_ENABLE',
                     'SWITCH_STM_TIME_PROFILE', 'STM_LATENCY_PROFILE', 'STM_THROUGHPUT_SAMPLE',
                     'SWITCH_STM_DEBUG_STATS', 'SWITCH_STM_METRIC_PROFILE', 'SWITCH_STM_COST_PROFILE',
                     'SWITCH_STM_FULL_CTX']


def _run(cmd, cwd=None):
    try:
        return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True).stdout.strip()
    except OSError:
        return ''


# Who compiles what (final review 2, I-4). libstm and the microbenchmarks use make's builtin CC:
# 'cc', or $CC from the environment. STAMP's Defines.common.mk sets 'CC := gcc' and 'LD := g++',
# which the environment cannot override. So CC=gcc-12 would build libstm with one compiler and
# STAMP with another; the supported way to choose a compiler is to put it first in PATH under
# all three names (docs/revision/EPYC-RUNBOOK.md §1).
COMPILERS = ('cc', 'gcc', 'g++')


def compiler_versions():
    """{'cc', 'gcc', 'g++'} -> the '--version' output ('' if the program is not found)."""
    return {c: _run([c, '--version']) for c in COMPILERS}


def _compiler_id(version):
    """The first '--version' line without its first word: gcc prints the name it was called by
    there ('cc', 'gcc', 'gcc-12', 'g++'), so the rest identifies the compiler behind the name."""
    first = version.splitlines()[0] if version else ''
    parts = first.split(None, 1)
    return parts[1] if len(parts) == 2 else first


def compiler_problems():
    """Reasons why a build would not be made by one known C compiler (rev_run.py refuses)."""
    problems = []
    if os.environ.get('CC'):
        problems.append(f"CC={os.environ['CC']!r} in the environment would change the compiler of "
                        "libstm and the microbenchmarks but not of STAMP, which always calls 'gcc' "
                        "(unset it; to choose a compiler, put it first in PATH as cc, gcc and g++)")
    v = compiler_versions()
    missing = [c for c in ('cc', 'gcc') if not v[c]]
    if missing:
        problems.append('compiler not found: ' + ', '.join(missing))
    elif _compiler_id(v['cc']) != _compiler_id(v['gcc']):
        problems.append("'cc' (libstm, microbenchmarks) and 'gcc' (STAMP) are different compilers: "
                        f"{v['cc'].splitlines()[0]!r} vs {v['gcc'].splitlines()[0]!r}")
    return problems


def linker_note():
    """A sentence if 'g++', which only links STAMP's C objects, is not the 'gcc' that compiles
    them; None otherwise. Recorded and reported, not refused."""
    v = compiler_versions()
    if v['gcc'] and v['g++'] and _compiler_id(v['gcc']) != _compiler_id(v['g++']):
        return ("STAMP is compiled by 'gcc' but linked by a different 'g++': "
                f"{v['gcc'].splitlines()[0]!r} vs {v['g++'].splitlines()[0]!r}")
    return None


# stmMCATS tracks its build artefact tinySTM/lib/libstm.a, which every compile.sh rewrites, so
# its dirty flag would always be true after an MCATS build and hide a real source edit
# (final review m4, ruling R32: stmMCATS itself is not changed). Used for stmMCATS only.
MCATS_DIRTY_EXCLUDE = [':(top,exclude)tinySTM/lib/libstm.a']


def _git_info(path, exclude=()):
    """{'hash', 'dirty'} of the git tree at path. exclude: pathspecs (':(top,exclude)<path>')
    whose changes do not make the tree dirty."""
    if not path or not os.path.exists(path):
        return {'hash': None, 'dirty': None}
    h = _run(['git', 'rev-parse', 'HEAD'], cwd=path)
    spec = (['--', ':(top)'] + list(exclude)) if exclude else []
    dirty = bool(_run(['git', 'status', '--porcelain', '-uno'] + spec, cwd=path))
    return {'hash': h or None, 'dirty': dirty}


def write_meta(out_dir, argv, extra=None):
    """Write meta.json into out_dir and return its path. `extra` (a dict) adds or overrides
    fields, e.g. the experiment name, profile and yada_fix of rev_run.py."""
    os.makedirs(out_dir, exist_ok=True)
    meta = {
        'hostname': socket.gethostname(),
        'lscpu': _run(['lscpu']),
        **compiler_versions(),          # keys 'cc', 'gcc', 'g++'
        'kernel': _run(['uname', '-r']),
        'switchstm': _git_info(REPO_ROOT),
        'stmMCATS': _git_info(os.path.realpath(os.path.join(REPO_ROOT, 'MCATS')), MCATS_DIRTY_EXCLUDE),
        'date': datetime.datetime.now().astimezone().isoformat(),
        'argv': list(argv),
    }
    meta.update(extra or {})
    path = os.path.join(out_dir, 'meta.json')
    with open(path, 'w') as f:
        json.dump(meta, f, indent=2)
    return path


def parse_config_line(text):
    """Parse the first 'CONFIG:' record of text into a key->value dict. The record may follow
    other output on the same line: genome prints 'Creating gene and segments... ' without a
    newline before TM_STARTUP prints the CONFIG line."""
    for line in text.splitlines():
        pos = line.find('CONFIG:')
        if pos >= 0:
            d = {}
            for tok in line[pos + len('CONFIG:'):].split():
                if '=' in tok:
                    k, v = tok.split('=', 1)
                    d[k] = v
            return d
    return {}


# The record of SWITCH_STM_COST_PROFILE builds (tinySTM/src/switch_cost.h), one per process.
SWCOST_KEYS = ['yields', 'n', 'big', 'n_diff', 'ctx_ticks', 'wait_ticks', 'decide_ticks',
               'pre_ticks', 'pre_n', 'stamp_ticks', 'tsc_khz']


def parse_swcost(text):
    """The first 'SWCOST' record of text as {key: int}, or None if there is none or it lacks a
    key. Like CONFIG:, the record may follow other output on the same line."""
    for line in text.splitlines():
        pos = line.find('SWCOST ')
        if pos >= 0:
            d = {}
            for tok in line[pos + len('SWCOST '):].split():
                k, _, v = tok.partition('=')
                if v.isdigit():
                    d[k] = int(v)
            return {k: d[k] for k in SWCOST_KEYS} if all(k in d for k in SWCOST_KEYS) else None
    return None


def swcost_ns(sw):
    """Mean time of one timed switch in ns, split into 'ctx' (both context switches), 'wait'
    (the random wait), 'pre' (the prechecks) and 'rest' (the decision without them), plus their
    sum 'total'. None without a record, a timed switch or a TSC frequency.

    Every interval contains one clock read, stamp_ticks long: two per switch in ctx, one in wait,
    one per precheck call in pre, and one per switch plus one per precheck call in rest. They are
    subtracted; a part that comes out negative is returned as it is."""
    if not sw or not sw['n'] or not sw['tsc_khz']:
        return None
    n, s, pre_n = sw['n'], sw['stamp_ticks'], sw['pre_n']
    tick_ns = 1e6 / sw['tsc_khz']
    d = {'ctx': sw['ctx_ticks'] - 2 * s * n,
         'wait': sw['wait_ticks'] - s * n,
         'pre': sw['pre_ticks'] - s * pre_n,
         'rest': sw['decide_ticks'] - sw['pre_ticks'] - s * n - s * pre_n}
    d = {k: v / n * tick_ns for k, v in d.items()}
    d['total'] = sum(d.values())
    return d


def expected_config(label, cmax, extra):
    """Map a run label (e.g. 'switch_lafpc_CI') to the expected CONFIG keys."""
    d = {'SWITCH_STM': '0', 'POLICY': '-', 'CMAX': '-', 'CI': '0', 'CM': 'SUICIDE',
         'POLKA': '0', 'SHRINK': '0', 'ATS': '0', 'DESIGN': 'WBETL',
         'LAT': '0', 'TS': '0', 'SWDBG': '0', 'TP': '0', 'MP': '0'}
    parts = label.split('_')
    if parts[0] == 'switch':
        if len(parts) < 2 or parts[1] not in POLICY_IDS:
            raise ValueError(f"unknown label: {label}")
        d['SWITCH_STM'] = '1'
        d['POLICY'] = str(POLICY_IDS[parts[1]])
        d['CMAX'] = str(cmax)
        d['CI'] = '1' if 'CI' in parts[2:] else '0'
    elif label == 'suicide':
        pass
    elif label == 'polka':
        d['CM'] = 'MODULAR'
        d['POLKA'] = '1'
    elif label == 'shrink':
        d['SHRINK'] = '1'
    elif label == 'ats':
        d['ATS'] = '1'
    else:
        raise ValueError(f"unknown label: {label}")
    for flag in extra:
        d[EXTRA_KEYS[flag]] = '1'
    return d


def expected_stamp_flags(label, extra):
    """For each of STAMP_CHECK_FLAGS, whether STAMP's compile lines must carry -D<flag> (True)
    or must not (False) for a run label: SWITCH_STM for switch labels, CONTENTION_INTENSITY for
    _CI, EPOCH_GC for policies >= 4 (libstm's coroutine_t layout), SHRINK_ENABLE for shrink, and
    the extra flags. ATS_ENABLE and CM_POLKA have no STAMP line."""
    cfg = expected_config(label, 5, extra)          # ValueError: unknown label; KeyError: unknown flag
    d = {flag: False for flag in STAMP_CHECK_FLAGS}
    d['SWITCH_STM'] = cfg['SWITCH_STM'] == '1'
    d['CONTENTION_INTENSITY'] = cfg['CI'] == '1'
    d['EPOCH_GC'] = d['SWITCH_STM'] and int(cfg['POLICY']) >= 4
    d['SHRINK_ENABLE'] = cfg['SHRINK'] == '1'
    for flag in extra:
        d[flag] = True
    return d
