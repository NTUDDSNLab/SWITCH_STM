#!/usr/bin/env python3
"""CPU choice for pinned measurements, shared by microbench/run_all.sh (E5: M1-M3, M5) and
rev_run.py (E6m4: M4 txbench), so that spec §8.9 compares M4 with M1-M3 on the same CPU.

Rule: the first CPU of the max-MAXMHZ group of `lscpu -e=CPU,CORE,MAXMHZ`; the partner (cpu2,
used by M1's condvar ping-pong) is the first CPU of that group on a different physical core, never
the SMT sibling (cpu itself if the group has a single core). A MAXMHZ that lscpu cannot report
('-') counts as 0, so without frequency data every CPU is in one group.

CLI (as run_all.sh calls it): lscpu -e=CPU,CORE,MAXMHZ | python3 cpusel.py   -> "cpu cpu2"
"""
import subprocess
import sys

LSCPU = ['lscpu', '-e=CPU,CORE,MAXMHZ']


def _mhz(field):
    try:
        return float(field)
    except ValueError:
        return 0.0


def pick(lscpu_text):
    """(cpu, cpu2) from the output of `lscpu -e=CPU,CORE,MAXMHZ`."""
    rows = [l.split() for l in lscpu_text.splitlines()[1:] if l.strip()]
    rows = [(int(r[0]), int(r[1]), _mhz(r[2])) for r in rows]
    top = max(r[2] for r in rows)
    grp = [r for r in rows if r[2] == top]
    c = grp[0]
    p = next((r for r in grp if r[1] != c[1]), c)
    return c[0], p[0]


def default_cpus():
    """(cpu, cpu2) for this machine."""
    out = subprocess.run(LSCPU, capture_output=True, text=True, check=True).stdout
    return pick(out)


if __name__ == '__main__':
    print(*pick(sys.stdin.read()))
