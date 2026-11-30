"""Shared helpers for the PARCO revision experiments."""
import datetime
import json
import os
import socket
import subprocess
import sys

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

POLICY_IDS = {'rnd': 0, 'seq': 1, 'laf': 2, 'maf': 3, 'rndpc': 4, 'lafpc': 5, 'lafb': 6}
CONFIG_KEYS = ['SWITCH_STM', 'POLICY', 'CMAX', 'CI', 'CM', 'POLKA', 'SHRINK', 'ATS',
               'DESIGN', 'LAT', 'TS', 'SWDBG']
EXTRA_KEYS = {'STM_LATENCY_PROFILE': 'LAT', 'STM_THROUGHPUT_SAMPLE': 'TS',
              'SWITCH_STM_DEBUG_STATS': 'SWDBG'}


def _run(cmd, cwd=None):
    try:
        return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True).stdout.strip()
    except OSError:
        return ''


def _git_info(path):
    if not path or not os.path.exists(path):
        return {'hash': None, 'dirty': None}
    h = _run(['git', 'rev-parse', 'HEAD'], cwd=path)
    dirty = bool(_run(['git', 'status', '--porcelain', '-uno'], cwd=path))
    return {'hash': h or None, 'dirty': dirty}


def write_meta(out_dir, argv, extra=None):
    """Write meta.json into out_dir and return its path. `extra` (a dict) adds or overrides
    fields, e.g. the experiment name, profile and yada_fix of rev_run.py."""
    os.makedirs(out_dir, exist_ok=True)
    meta = {
        'hostname': socket.gethostname(),
        'lscpu': _run(['lscpu']),
        'gcc': _run(['gcc', '--version']),
        'kernel': _run(['uname', '-r']),
        'switchstm': _git_info(REPO_ROOT),
        'stmMCATS': _git_info(os.path.realpath(os.path.join(REPO_ROOT, 'MCATS'))),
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


def expected_config(label, cmax, extra):
    """Map a run label (e.g. 'switch_lafpc_CI') to the expected CONFIG keys."""
    d = {'SWITCH_STM': '0', 'POLICY': '-', 'CMAX': '-', 'CI': '0', 'CM': 'SUICIDE',
         'POLKA': '0', 'SHRINK': '0', 'ATS': '0', 'DESIGN': 'WBETL',
         'LAT': '0', 'TS': '0', 'SWDBG': '0'}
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
