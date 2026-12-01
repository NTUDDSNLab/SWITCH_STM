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

EPYC calibration at 128 threads, 2026-12-01, 1 run each, the benchmark's own timer:
                                              suicide    MCATS    laf_CI
  intruder       -n2097152 (first value)      216.0 s  201.4 s    91.8 s
  intruder       -n1048576                    not measured: half of the row above
  vacation_high  -t16777216 (first value)       6.6 s   44.9 s     4.7 s
  vacation_high  -t33554432                    63.8 s  201.3 s    35.7 s
  genome         -g65536 -n134217728 (first)   16.0 s   43.0 s    11.0 s
  genome         -g131072 -n268435456          44.0 s  185.7 s    45.8 s
On EPYC, doubling vacation_high's -t made suicide 9.7x slower (2.9x on the i9).

The rule is "suicide at 128 threads >= 60 s" (spec section 6 E7):
- intruder was halved from the first value (author, to limit the EC2 cost); a second run of
  the first value took suicide 224 s, so half of it is expected near 110 s.
- vacation_high meets the rule.
- genome does not (44 s). MCATS is 4.2x slower than suicide there, and was 2.7x at the first
  value, so an input that gives suicide 60 s would put MCATS near or past 300 s of a 600 s
  timeout (on the i9, one of two MCATS runs of the first value hit that timeout). It is sized
  by MCATS's own run time instead (186 s), which is the time MCATS has to calibrate. The
  paper must say so.
"""

LONG_INPUTS = {
    'intruder': '-a10 -l128 -n1048576 -s1 -t',
    'vacation_high': '-n4 -q60 -u90 -r1048576 -t33554432 -c',
    'genome': '-g131072 -s64 -n268435456 -t',
}
