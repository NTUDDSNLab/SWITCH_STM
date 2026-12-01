"""Long benchmark inputs for the E4/E7 revision experiments (ruling R4/R14).

Maps a benchmark name to its argument string, without the binary path and without the
thread count (the caller appends the thread count right after the trailing '-t'/'-c'
option letter, as simulation_function.run_tests and stmMCATS run_experiments.py do).
The flags are accepted by both STAMP trees (stamp-master and stmMCATS/stamp).

Standard inputs (simulation_function.run_tests) versus the long inputs:
  intruder       -n262144   -> -n1048576            (4x flows)
  vacation_high  -t4194304  -> -t33554432           (8x transactions)
  genome         -g16384 -n16777216 -> -g131072 -n268435456  (8x gene length, 16x segments)

How the time grows with the arguments (suicide, i9-14900, 32 threads, 1 run each, the
benchmark's own timer):
  intruder       about linear in -n: -n262144 8.2 s, -n2097152 64.0 s.
  vacation_high  more than linear in -t: -t4194304 1.46 s, -t16777216 7.0 s, -t33554432
                 20.6 s, -t67108864 152.7 s (33.5 s with -r4194304 as well).
  genome         -g decides, -n hardly matters (the segment dedup saturates once n >> g):
                 -g65536 -n134217728 6.4 s, -g65536 -n268435456 8.1 s, -g131072 -n268435456
                 31.1 s, -g262144 -n268435456 233.6 s. Peak RSS 22 GB at -n268435456.
MCATS grows faster than suicide on vacation_high: 86.7 s at -t16777216 and 307 s at
-t33554432 on the i9 (1.5e10 aborts).

EPYC calibration at 128 threads, 2026-12-01, 1 run, with the first long inputs
(intruder -n2097152, vacation_high -t16777216, genome -g65536 -n134217728):
                      suicide    MCATS    laf_CI
  intruder            216.0 s  201.4 s    91.8 s
  vacation_high         6.6 s   44.9 s     4.7 s
  genome               16.0 s   43.0 s    11.0 s
The values below follow from it and are NOT yet measured on EPYC (expected suicide / MCATS:
intruder 108 / 100 s, vacation_high 19 / 160 s, genome 78 / 210 s):
- intruder is halved: 216 s was 3.6x the 60 s that suicide needs (author, to limit EC2 cost).
- genome raises -g, which is what its time depends on.
- vacation_high does not reach "suicide at 128 threads >= 60 s" (spec section 6 E7): MCATS is
  6.8x slower than suicide there and the ratio grows with -t, so an input that gives suicide
  60 s would put MCATS past the 600 s timeout. It is sized by MCATS's own run time instead
  (150-300 s), which is the time MCATS has to calibrate.
Recalibrate with the runbook's section 3 command and replace this paragraph by the result.
"""

LONG_INPUTS = {
    'intruder': '-a10 -l128 -n1048576 -s1 -t',
    'vacation_high': '-n4 -q60 -u90 -r1048576 -t33554432 -c',
    'genome': '-g131072 -s64 -n268435456 -t',
}
