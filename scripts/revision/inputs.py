"""Long benchmark inputs for the E4/E7 revision experiments (ruling R4/R14).

Maps a benchmark name to its argument string, without the binary path and without the
thread count (the caller appends the thread count right after the trailing '-t'/'-c'
option letter, as simulation_function.run_tests and stmMCATS run_experiments.py do).
The flags are accepted by both STAMP trees (stamp-master and stmMCATS/stamp).

Standard inputs (simulation_function.run_tests) versus the long inputs:
  intruder       -n262144   -> -n2097152            (8x flows)
  vacation_high  -t4194304  -> -t16777216           (4x transactions)
  genome         -g16384 -n16777216 -> -g65536 -n134217728  (4x gene length, 8x segments)

Local calibration, i9-14900, 32 threads, 1 run, wall time of the benchmark's own timer
(standard input -> long input):
  suicide (SwitchSTM): intruder 8.2 -> 64.0 s   vacation_high 1.46 -> 7.0 s   genome 0.53 -> 5.9 s
  MCATS (stmMCATS):    intruder 7.7 -> 68.4 s   vacation_high 4.2 -> 86.7 s   genome 1.8-6.3 -> 44.1 s

Why not a pure 8x in the argument: the time is not linear in -t / -n. Scaling only -n for
genome gives about 3x (suicide 1.6 s: the segment dedup saturates once n >> g), so -g is
raised as well, keeping the same order of work. vacation_high -t33554432 (8x) took 22 s
with suicide (15x) but 307 s with MCATS (73x, 1.5e10 aborts), too close to the 600 s
timeout once EPYC's 128 threads are involved, so 4x is used here.
Exact EPYC values (suicide at 128 threads >= 60 s) get calibrated later on EPYC.
"""

LONG_INPUTS = {
    'intruder': '-a10 -l128 -n2097152 -s1 -t',
    'vacation_high': '-n4 -q60 -u90 -r1048576 -t16777216 -c',
    'genome': '-g65536 -s64 -n134217728 -t',
}
