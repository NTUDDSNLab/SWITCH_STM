#!/usr/bin/env bash
# repro_yada.sh <label> <runs> [threads=32]
#
# Builds <label> through simulation_function.py (same reset/toggle path as
# simulation.py), then runs yada (benchmark_map['yada']) <runs> times with
# `ulimit -c unlimited` and prints `crashes=<k>/<runs>`.
# The stdout of every crashing run and its core file are kept under
# results/revision/yada_crash/<host>/<label>[_<TAG>]/.
#
# label:   suicide | switch_{rnd,seq,laf,maf}[_CI]
# Environment (optional):
#   STAMP_CFLAGS  extra CFLAGS for the build (passed as CFLAGS to both makes;
#                 e.g. "-DEPOCH_GC" gives the layout-consistent build B,
#                 "-g" a debug build). Not written into any Makefile.
#   TAG           suffix for the result directory (e.g. "B", "g").
#   CMAX          MAX_COR_PER_THREAD for switch labels (default 5).
#   NOBUILD=1     reuse the binaries currently built (skip the build step).
#   TIMEOUT       per-run timeout in seconds (default 600).
#   KEEP_ALL=1    also keep the stdout of runs that did not crash.
#   MAX_CORES     keep at most this many core files (default 3). yada cores
#                 are 2-4 GB and take apport ~1 min each, so after MAX_CORES
#                 crashes the remaining runs use `ulimit -c 0` (the crash is
#                 still counted and its stdout kept). MAX_CORES=0: no cores.
#
# Like simulation.py, a build leaves tinySTM/Makefile, stamp-master/common/
# Makefile.stm and tinySTM/include/param.h in the run-modified state.
#
# Exit status: 0. A run counts as a crash when yada exits non-zero, dies on a
# signal or times out; the reason is in runs.tsv.
set -u
if [ $# -lt 2 ]; then
    echo "usage: $0 <label> <runs> [threads=32]" >&2
    exit 2
fi
LABEL=$1
RUNS=$2
THREADS=${3:-32}
REPO=$(cd "$(dirname "$0")/../.." && pwd)
HOST=$(hostname)
TIMEOUT=${TIMEOUT:-600}
CMAX=${CMAX:-5}
MAX_CORES=${MAX_CORES:-3}
DIRNAME=$LABEL${TAG:+_$TAG}
OUT=$REPO/results/revision/yada_crash/$HOST/$DIRNAME
mkdir -p "$OUT"
cd "$REPO" || exit 2

if [ "${NOBUILD:-0}" != "1" ]; then
    echo "[repro_yada] building $LABEL (STAMP_CFLAGS='${STAMP_CFLAGS:-}', CMAX=$CMAX)"
    CFLAGS="${STAMP_CFLAGS:-}" python3 - "$LABEL" "$CMAX" > "$OUT/build.log" 2>&1 <<'PY'
import sys
import simulation_function as sf
label, cmax = sys.argv[1], int(sys.argv[2])
sf.directories = ['stamp-master/yada']          # build only yada
if label == 'suicide':
    sf.simulate_suicide(simulation_times=0, threads_list=[], benchmarks=['yada'])
elif label.startswith('switch_'):
    parts = label.split('_')
    pol, ci = parts[1], ('CI' in parts[2:])
    if pol not in sf.SCHEDULE_POLICY_MAP:
        sys.exit(f"unknown policy in label {label}")
    sf.simulate_switch_stm(simulation_times=0, threads_list=[], schedule_policy=pol,
                           CI=ci, benchmarks=['yada'], cmax=cmax)
else:
    sys.exit(f"unsupported label {label}")
PY
    if [ $? -ne 0 ] || [ ! -x stamp-master/yada/yada ]; then
        echo "[repro_yada] build failed, see $OUT/build.log" >&2
        exit 1
    fi
fi

# The yada command line from benchmark_map (run from stamp-master/).
YADA_CMD=$(python3 -c "
import re,sys
src=open('simulation_function.py').read()
m=re.search(r'\"yada\":\s*\"([^\"]+)\"',src)
print(m.group(1))")
echo "[repro_yada] $DIRNAME: $RUNS runs of '$YADA_CMD $THREADS' -> $OUT"
COREDIR=/var/lib/apport/coredump
crashes=0
ncores=0
printf "run\tstatus\trc\ttime_s\treason\n" > "$OUT/runs.tsv"
for i in $(seq 1 "$RUNS"); do
    tmp=$(mktemp)
    if [ "$ncores" -lt "$MAX_CORES" ]; then climit=unlimited; else climit=0; fi
    (
        cd stamp-master || exit 2
        ulimit -c "$climit"
        exec $YADA_CMD "$THREADS"
    ) > "$tmp" 2>&1 &
    pid=$!
    ( sleep "$TIMEOUT"; kill -KILL "$pid" ) >/dev/null 2>&1 &
    wd=$!
    wait "$pid"
    rc=$?
    pkill -P "$wd" 2>/dev/null; kill "$wd" 2>/dev/null; wait "$wd" 2>/dev/null
    t=$(sed -n 's/^Elapsed time *= *//p' "$tmp" | head -1)
    status=ok; reason=-
    if [ "$rc" -ne 0 ]; then
        status=crash
        crashes=$((crashes + 1))
        reason=$(grep -m1 -E "Assertion|Segmentation|error" "$tmp" | tr '\t' ' ')
        [ -z "$reason" ] && reason="rc=$rc"
        [ "$rc" -eq 137 ] && reason="killed (timeout ${TIMEOUT}s?)"
        cp "$tmp" "$OUT/run${i}.out"
        if [ "$climit" != 0 ]; then
            sleep 2   # let apport finish writing the core
            core=$(ls -t "$COREDIR"/core.*."$pid".* 2>/dev/null | head -1)
            [ -z "$core" ] && [ -f "stamp-master/core" ] && core=stamp-master/core
            if [ -n "$core" ]; then
                cp "$core" "$OUT/core.run${i}.$pid" && echo "core=$OUT/core.run${i}.$pid" >> "$OUT/run${i}.out"
                ncores=$((ncores + 1))
            fi
        fi
    fi
    [ "${KEEP_ALL:-0}" = "1" ] && [ "$status" = ok ] && cp "$tmp" "$OUT/run${i}.out"
    printf "%s\t%s\t%s\t%s\t%s\n" "$i" "$status" "$rc" "${t:--}" "$reason" >> "$OUT/runs.tsv"
    echo "[repro_yada] run $i/$RUNS: $status rc=$rc time=${t:--} $([ "$status" = crash ] && echo "$reason")"
    rm -f "$tmp"
done
# keep the binary and the library of this build next to the cores (for gdb)
cp stamp-master/yada/yada "$OUT/yada.bin" 2>/dev/null
echo "crashes=$crashes/$RUNS" | tee "$OUT/summary.txt"
