"""Parse the SWDBG record printed by SwitchSTM builds with SWITCH_STM_DEBUG_STATS.

Record format (one line per process):
  SWDBG resumes=<r0>,...,<r(cmax-1)> unswitchable_excl=<n> max_bypass=<n>
        destroyed_unfinished=<n> prechecks=<n> precheck_hits=<n> fallbacks=<n>

Usage: python3 scripts/revision/check_swdbg.py <log> [<log> ...]
prints one summary line per SWDBG record found in each log.
"""
import re
import sys

SCALAR_KEYS = ['unswitchable_excl', 'max_bypass', 'destroyed_unfinished',
               'prechecks', 'precheck_hits', 'fallbacks']

_SWDBG_RE = re.compile(
    r'^SWDBG resumes=(?P<resumes>\d+(?:,\d+)*)'
    + ''.join(r' {0}=(?P<{0}>\d+)'.format(k) for k in SCALAR_KEYS)
    + r'\s*$',
    re.MULTILINE)


def _to_dict(m):
    d = {'resumes': [int(x) for x in m.group('resumes').split(',')]}
    for k in SCALAR_KEYS:
        d[k] = int(m.group(k))
    return d


def parse_all_swdbg(text):
    """Return a list of dicts, one per SWDBG record in text (log files append runs)."""
    return [_to_dict(m) for m in _SWDBG_RE.finditer(text)]


def parse_swdbg(text):
    """Parse the first SWDBG record in text. Raises ValueError if there is none."""
    m = _SWDBG_RE.search(text)
    if m is None:
        raise ValueError('no SWDBG record found')
    return _to_dict(m)


def main(argv):
    rc = 0
    for path in argv:
        with open(path) as f:
            recs = parse_all_swdbg(f.read())
        if not recs:
            print('{}: no SWDBG record'.format(path))
            rc = 1
        for i, d in enumerate(recs):
            total = sum(d['resumes'])
            share0 = d['resumes'][0] / total if total else 0.0
            print('{} run{}: resumes={} sum={} share0={:.3f} '.format(
                path, i, ','.join(map(str, d['resumes'])), total, share0)
                + ' '.join('{}={}'.format(k, d[k]) for k in SCALAR_KEYS))
    return rc


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
