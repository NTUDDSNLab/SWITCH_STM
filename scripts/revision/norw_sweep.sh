#!/usr/bin/env bash
# norw_sweep.sh: the STAMP thread sweep with and without switcher_run's random wait (NORW).
#
#   scripts/revision/norw_sweep.sh [--rounds N] [--threads "2 4 8 16 32 64 128"]
#        [--wait "suicide switch_laf"|none] [--nowait "switch_laf"|none]
#        [--benchmark "intruder yada"] [--baselines] [--resume] [--allow-oversubscribe]
#        [--dry-run] [--estimate]
#
# switcher_run waits rand() % threads loop iterations after every yield. This sweep times the
# switching policies with that wait and without it, with simulation.py, at every thread count.
# The configurations are simulation.py's, named without the leading dash:
#
#   --wait LIST      built as they are. Default: suicide switch_rnd switch_laf switch_rndpc
#                    switch_lafpc switch_lafpcn (policy 8: never waits) switch_lafpcw (policy 7:
#                    waits only when every candidate conflicts). --baselines adds polka shrink ats.
#   --nowait LIST    built with CFLAGS=-DSWITCH_NO_RND_WAIT in the environment, which reaches
#                    libstm and STAMP (both compile switcher_run). Default: switch_rnd switch_laf
#                    switch_rndpc. Only switch_* configurations: the others have no such wait.
#
# 'none' leaves a kind out: --wait none --nowait switch_laf runs switch_laf without the wait and
# nothing else. A round is one simulation.py call of each kind, one repetition of every
# configuration, so the two kinds alternate and a drift of the machine does not fall on their
# comparison. Default: 10 rounds, 2 to 128 threads, all 10 of simulation.py's benchmarks; one
# configuration is then 10 x 10 x 7 = 700 runs. The defaults can also be given as NORW_ROUNDS,
# NORW_THREADS, NORW_WAIT, NORW_NOWAIT, NORW_BENCHMARK and NORW_BASELINES=1 (for run_epyc.sh
# --only NORW).
#
# Results, in <repo>/log_norw:
#   wait/<label>_<threads>.stm     simulation.py's logs of the builds with the wait
#   nowait/<label>_<threads>.stm   the same labels built without it. Neither the file name nor
#                                  the CONFIG: line says so: the directory is the only mark
#   build/                         simulation.py's output (build and progress) of every call
#   meta.txt, rounds.log           host, commit and parameters of every start; the complete rounds
#   sweep.txt                      what the directory is the sweep of (--resume must match it)
#   config_diff_before_restore.patch  only if the three config files differed from the commit
#                                  at a start (see below)
#   interrupted/                   what a round that did not finish had written (not in the logs)
# and <repo>/parco-norw.tgz, that directory packed, written when the sweep ends: complete,
# aborted or interrupted. A round is added to wait/ and nowait/ only when both of its halves are
# done, so the two always hold the same number of runs of every configuration.
#
# simulation.py selects a configuration by rewriting tinySTM/Makefile,
# stamp-master/common/Makefile.stm and tinySTM/include/param.h in place. As rev_run.py does, the
# sweep restores the three with git checkout before its first build (a difference found there is
# saved as a diff first) and when it ends, however it ends.
#
# With a --nowait list, before the first round it builds switch_rndpc both ways and checks the
# binaries: the one with the wait imports rand, the one without does not. In every round it
# checks the compile lines: the define on every line of stm.c and thread.c without the wait, on
# none with it.
#
# Exit codes: 0 complete (runs that hit simulation.py's 600 s timeout are counted in the last
# lines, they do not fail the sweep); 2 refused, nothing was run: a configuration that
# simulation.py does not have, compiler flags in the
# environment, uncommitted changes in the STM sources, more threads than CPUs, results already
# there without --resume, a --resume with other parameters or other sources than the first
# start, or another revision run holding the lock (runlock.py); 4 aborted on a build that is not
# what its kind says; 130 interrupted.
# --resume runs the rounds that are missing. --dry-run prints the commands and runs nothing;
# --estimate prints the expected duration. Neither takes the lock.
set -u
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
ROOT=$(cd "$HERE/../.." && pwd)
DEFINE=-DSWITCH_NO_RND_WAIT
BASELINES_LIST="polka shrink ats"
CHECK_BIN=stamp-master/intruder/intruder
ENV_FLAGS=(CC CFLAGS CPPFLAGS DEFINES)
SOURCE_PATHS=(tinySTM/src tinySTM/include stamp-master/lib)    # as rev_run.py: param.h excepted
CONFIG_FILES=(tinySTM/Makefile stamp-master/common/Makefile.stm tinySTM/include/param.h)
MEASURED=(tinySTM stamp-master simulation.py simulation_function.py)
ALL_BENCHMARKS=10        # simulation.py without -benchmark
RUN_S=7.6                # wall time of one run on EPYC: E9cmax, 2100 runs at 2 to 128 threads in 4.44 h
LOG=log_norw             # relative to the repository root, where simulation.py runs
ARCHIVE=parco-norw.tgz
STAGE=$LOG/.round

ARGV="$*"
ROUNDS=${NORW_ROUNDS:-10}
THREADS=${NORW_THREADS:-2 4 8 16 32 64 128}
WAIT=${NORW_WAIT-suicide switch_rnd switch_laf switch_rndpc switch_lafpc switch_lafpcn switch_lafpcw}
NOWAIT=${NORW_NOWAIT-switch_rnd switch_laf switch_rndpc}
BENCHMARK=${NORW_BENCHMARK:-}
BASELINES=${NORW_BASELINES:-0}
RESUME=0
OVERSUBSCRIBE=0
MODE=run
while [ $# -gt 0 ]; do
  case "$1" in
    --rounds) ROUNDS="${2:-}"; shift 2 || exit 2;;
    --threads) THREADS="${2:-}"; shift 2 || exit 2;;
    --wait) WAIT="${2-}"; shift 2 || exit 2;;
    --nowait) NOWAIT="${2-}"; shift 2 || exit 2;;
    --benchmark) BENCHMARK="${2:-}"; shift 2 || exit 2;;
    --baselines) BASELINES=1; shift;;
    --resume) RESUME=1; shift;;
    --allow-oversubscribe) OVERSUBSCRIBE=1; shift;;
    --dry-run) MODE=dry; shift;;
    --estimate) MODE=estimate; shift;;
    -h|--help) sed -n '2,/^set -u$/{/^set -u$/!p}' "$0"; exit 0;;
    *) echo "unknown argument: $1" >&2; exit 2;;
  esac
done

ts() { date '+%Y-%m-%d %H:%M:%S'; }
say() { echo "[$(ts)] NORW: $*"; }
refuse() { echo "norw_sweep.sh: refused: $*" >&2; exit 2; }

case "$ROUNDS" in ''|*[!0-9]*|0*) refuse "--rounds needs a number from 1, not '$ROUNDS'";; esac
read -r -a THREAD_LIST <<<"$THREADS"
[ ${#THREAD_LIST[@]} -gt 0 ] || refuse "--threads needs a list, e.g. \"2 4 8\""
MAX_THREADS=0
for t in "${THREAD_LIST[@]}"; do
  case "$t" in ''|*[!0-9]*|0*) refuse "--threads: '$t' is not a thread count";; esac
  [ $((t & (t - 1))) = 0 ] || refuse "--threads: $t is not a power of two (simulation.py takes no other)"
  [ "$t" -gt "$MAX_THREADS" ] && MAX_THREADS=$t
done
THREADS="${THREAD_LIST[*]}"
read -r -a BENCH_LIST <<<"$BENCHMARK"
BENCHMARK="${BENCH_LIST[*]-}"

# The configurations of the two kinds, as simulation.py's flags. Each must be one of its
# configurations (its help lists them), and only a switch_* configuration has the wait.
cd "$ROOT" || exit 2
[ "$WAIT" = none ] && WAIT=""
[ "$NOWAIT" = none ] && NOWAIT=""
[ "$BASELINES" = 1 ] && for b in $BASELINES_LIST; do
  case " $WAIT " in *" $b "*) ;; *) WAIT="$WAIT $b";; esac
done
KNOWN=$(python3 simulation.py -h 2>/dev/null) || refuse "cannot list simulation.py's configurations (python3 simulation.py -h failed)"
WAIT_LABELS=()
NOWAIT_LABELS=()
for l in $WAIT $NOWAIT; do
  l=${l#-}
  grep -qE -- "(^|[[:space:]]|\[)-$l([[:space:]]|\]|\$)" <<<"$KNOWN" \
    || refuse "'$l' is not a configuration of simulation.py (see python3 simulation.py -h)"
done
for l in $WAIT; do WAIT_LABELS+=("-${l#-}"); done
for l in $NOWAIT; do
  case "${l#-}" in switch_*) ;; *) refuse "--nowait: '${l#-}' has no random wait to remove (only switch_* configurations do)";; esac
  NOWAIT_LABELS+=("-${l#-}")
done
KINDS=()
[ ${#WAIT_LABELS[@]} -gt 0 ] && KINDS+=(wait)
[ ${#NOWAIT_LABELS[@]} -gt 0 ] && KINDS+=(nowait)
[ ${#KINDS[@]} -gt 0 ] || refuse "nothing to run: --wait and --nowait are both empty"

# The arguments of the two simulation.py calls of a round, and of the two build checks.
COMMON=(-simulation_times 1 -threads_list "$THREADS")
[ -n "$BENCHMARK" ] && COMMON+=(-benchmark "$BENCHMARK")
ROUND_WAIT=("${COMMON[@]}" -log_path "$STAGE/wait" ${WAIT_LABELS[@]+"${WAIT_LABELS[@]}"})
ROUND_NOWAIT=("${COMMON[@]}" -log_path "$STAGE/nowait" ${NOWAIT_LABELS[@]+"${NOWAIT_LABELS[@]}"})
CHECK=(-simulation_times 0 -threads_list 2 -log_path "$LOG/build" -switch_rndpc)

N_CONFIGS=$(( ${#WAIT_LABELS[@]} + ${#NOWAIT_LABELS[@]} ))
N_BENCH=${#BENCH_LIST[@]}
[ "$N_BENCH" = 0 ] && N_BENCH=$ALL_BENCHMARKS
HOURS=$(awk -v n=$((N_CONFIGS * ROUNDS * N_BENCH * ${#THREAD_LIST[@]})) -v s="$RUN_S" 'BEGIN { printf "%.1f", n * s / 3600 }')
ROUNDS_TEXT="$ROUNDS rounds"
[ "$ROUNDS" = 1 ] && ROUNDS_TEXT="1 round"
BENCH_TEXT="$N_BENCH benchmarks"
[ "$N_BENCH" = 1 ] && BENCH_TEXT="1 benchmark"
CONFIGS_TEXT="$N_CONFIGS configurations"
[ "$N_CONFIGS" = 1 ] && CONFIGS_TEXT="1 configuration"
SUMMARY="$ROUNDS_TEXT of $CONFIGS_TEXT (${#WAIT_LABELS[@]} with the wait, ${#NOWAIT_LABELS[@]} without), $BENCH_TEXT, threads $THREADS"
ESTIMATE="about $HOURS h ($N_CONFIGS x $ROUNDS x $N_BENCH x ${#THREAD_LIST[@]} runs at $RUN_S s, the mean of E9cmax on EPYC; a run that does not terminate costs 600 s)"

# show <kind> <simulation.py arguments>: the command as one would type it
show() {
  local kind=$1 a out="python3 simulation.py"
  shift
  [ "$kind" = nowait ] && out="CFLAGS=$DEFINE $out"
  for a in "$@"; do
    case "$a" in *' '*) out+=" \"$a\"";; *) out+=" $a";; esac
  done
  echo "$out"
}

if [ "$MODE" = estimate ]; then
  echo "NORW: $SUMMARY: $ESTIMATE"
  exit 0
fi
if [ "$MODE" = dry ]; then
  echo "NORW: $SUMMARY"
  echo "  estimate: $ESTIMATE"
  if [ ${#NOWAIT_LABELS[@]} -gt 0 ]; then
    echo "  before the first round, the two builds are checked (nothing is measured):"
    echo "    $(show nowait "${CHECK[@]}")"
    echo "    $(show wait "${CHECK[@]}")"
  fi
  echo "  every round:"
  [ ${#WAIT_LABELS[@]} -gt 0 ] && echo "    $(show wait "${ROUND_WAIT[@]}")"
  [ ${#NOWAIT_LABELS[@]} -gt 0 ] && echo "    $(show nowait "${ROUND_NOWAIT[@]}")"
  echo "    then the round's logs are added to ${KINDS[*]/#/$LOG/}"
  echo "  at the end:"
  echo "    tar czf $ARCHIVE $LOG"
  exit 0
fi

# simulation.py selects a configuration by rewriting the three config files in place. As
# rev_run.py does, the sweep starts from the committed files and leaves them as committed.
restore_config() {
  git checkout -q -- "${CONFIG_FILES[@]}" || echo "[$(ts)] NORW: could not restore ${CONFIG_FILES[*]}" >&2
}

# Every end of a sweep that started: the config files as committed, and the archive.
leave() {
  restore_config
  [ -d "$LOG" ] || return 0
  tar czf "$ARCHIVE" "$LOG" && say "archive: $ARCHIVE"
}

# The sweep stops: the complete rounds stay, and so does what the stopped round wrote.
abort() {
  echo "[$(ts)] NORW: aborted: $*" >&2
  leave
  exit 4
}

# simulate <kind> <log file> <simulation.py arguments>: one simulation.py call, its output (the
# build and the progress lines) in the log file. kind nowait: the build gets the define.
simulate() {
  local kind=$1 out=$2
  shift 2
  if [ "$kind" = nowait ]; then
    CFLAGS=$DEFINE python3 simulation.py "$@" > "$out" 2>&1 &
  else
    python3 simulation.py "$@" > "$out" 2>&1 &
  fi
  CHILD=$!
  wait "$CHILD"
  local rc=$?
  CHILD=""
  return $rc
}

# A signal stops simulation.py and what it started. simulation.py gives every benchmark a session
# of its own, so the processes are found by parent, not by process group.
descendants() {
  local p
  for p in $(pgrep -P "$1" 2>/dev/null); do
    echo "$p"
    descendants "$p"
  done
}
CHILD=""
on_signal() {
  trap '' INT TERM HUP
  echo "[$(ts)] NORW: signal received, stopping" >&2
  if [ -n "$CHILD" ]; then
    # shellcheck disable=SC2046
    kill -TERM "$CHILD" $(descendants "$CHILD") 2>/dev/null
    wait "$CHILD" 2>/dev/null
  fi
  leave
  exit 130
}

# built_as <kind> <log file>: the builds of that call are what the kind says. switcher_run, which
# holds the wait, is compiled into libstm (stm.c) and into STAMP (thread.c): with the define on
# every compile line of both (nowait), or on no line at all (wait). Prints the problem, if any.
built_as() {
  local kind=$1 out=$2 unit lines with
  if grep -qE '^make.*\*\*\*' "$out"; then
    echo "a build failed, see $out"
    return 1
  fi
  for unit in 'src/stm\.c' '\.\./lib/thread\.c'; do
    lines=$(grep -cE "(^| )$unit( |\$)" "$out")
    with=$(grep -E "(^| )$unit( |\$)" "$out" | grep -c -- "$DEFINE")
    if [ "$lines" = 0 ]; then
      echo "no compile line of ${unit//\\/} in $out"
      return 1
    fi
    if [ "$kind" = nowait ] && [ "$with" != "$lines" ]; then
      echo "$DEFINE is on $with of the $lines compile lines of ${unit//\\/} in $out: the build without the wait has the wait"
      return 1
    fi
  done
  if [ "$kind" = wait ] && grep -q -- "$DEFINE" "$out"; then
    echo "$DEFINE is on a compile line of $out: the build with the wait has none"
    return 1
  fi
}

# Before the first round: both builds of switch_rndpc, whose only call of rand() is the wait's.
# The binary of the build with the wait must import rand, the one without must not.
check_builds() {
  local kind out why imports
  for kind in nowait wait; do
    out="$LOG/build/check_$kind.log"
    say "checking the build of switch_rndpc: $kind"
    simulate "$kind" "$out" "${CHECK[@]}" || abort "simulation.py failed, see $out"
    why=$(built_as "$kind" "$out") || abort "$why"
    [ -x "$CHECK_BIN" ] || abort "the build left no $CHECK_BIN, see $out"
    imports=$(nm -D --undefined-only "$CHECK_BIN" 2>/dev/null | grep -cw rand)
    if [ "$kind" = nowait ] && [ "$imports" != 0 ]; then
      abort "$CHECK_BIN built with $DEFINE still imports rand: the wait is not compiled out"
    fi
    if [ "$kind" = wait ] && [ "$imports" = 0 ]; then
      abort "$CHECK_BIN built without $DEFINE does not import rand: the build with the wait has none" \
            "(or nm cannot read the binary)"
    fi
  done
}

# Refused before anything is built or written.
for v in "${ENV_FLAGS[@]}"; do
  [ -z "${!v:-}" ] || refuse "$v is set in the environment ($v='${!v}'). The sweep sets CFLAGS itself" \
                             "for the builds without the wait; unset $v"
done
COMMIT=$(git rev-parse HEAD 2>/dev/null) || refuse "$ROOT is not a git checkout (the sweep records the commit it measures)"
DIRTY=$(git diff --name-only HEAD -- "${SOURCE_PATHS[@]}" ':(exclude)tinySTM/include/param.h') || exit 2
# shellcheck disable=SC2086
[ -z "$DIRTY" ] || refuse "uncommitted changes in the STM sources:" $DIRTY
if [ "$OVERSUBSCRIBE" = 0 ] && [ "$MAX_THREADS" -gt "$(nproc)" ]; then
  refuse "$MAX_THREADS threads on $(nproc) CPUs (--allow-oversubscribe runs it anyway)"
fi
DONE=0
[ -f "$LOG/rounds.log" ] && DONE=$(wc -l < "$LOG/rounds.log")
MEASURED_BEFORE=0
if [ -e "$LOG/rounds.log" ] || [ -e "$LOG/wait" ] || [ -e "$LOG/nowait" ] || [ -e "$STAGE" ]; then
  MEASURED_BEFORE=1
fi
if [ "$RESUME" = 0 ] && [ "$MEASURED_BEFORE" = 1 ]; then
  refuse "$LOG already holds results ($DONE complete rounds). --resume continues them;" \
         "for a new sweep, move the directory away first"
fi
# What a directory of logs is the sweep of ($LOG/sweep.txt): the thread counts, the benchmarks,
# the configurations, and the committed trees of the STM, of STAMP and of simulation.py.
SOURCES=$(git rev-parse "${MEASURED[@]/#/HEAD:}" | tr '\n' ' ') || exit 2
SWEEP="threads=[$THREADS] benchmarks=[${BENCHMARK:-all}] wait=[${WAIT_LABELS[*]-}] nowait=[${NOWAIT_LABELS[*]-}] sources=${SOURCES% }"
if [ "$MEASURED_BEFORE" = 1 ] && [ -f "$LOG/sweep.txt" ]; then
  FIRST=$(cat "$LOG/sweep.txt")
  [ "$FIRST" = "$SWEEP" ] || refuse "$LOG holds another sweep. It has" \
      "'$FIRST', this one is '$SWEEP'. Rounds of two sweeps do not go into one directory"
fi

# One revision run at a time (runlock.py): the lock of run_epyc.sh when this is its phase NORW,
# else a lock of its own. Held on an fd that stays open until this script exits.
LOCK=$(python3 "$HERE/runlock.py" --path) || exit 2
if [ -z "${REV_RUN_LOCK_FD:-}" ] || ! [ "/proc/$$/fd/$REV_RUN_LOCK_FD" -ef "$LOCK" ]; then
  mkdir -p "$(dirname "$LOCK")" || exit 2
  exec {LOCK_FD}>>"$LOCK" || exit 2
  python3 "$HERE/runlock.py" --fd "$LOCK_FD" --pid $$ --what "norw_sweep.sh $ARGV" || exit 2
fi

trap on_signal INT TERM HUP
mkdir -p "$LOG/build" || exit 2
if [ -e "$STAGE" ]; then
  # a round that did not finish: kept, and not part of the logs
  mkdir -p "$LOG/interrupted" && mv "$STAGE" "$LOG/interrupted/round_$(date +%Y%m%d-%H%M%S)" || exit 2
fi
if ! git diff --quiet HEAD -- "${CONFIG_FILES[@]}"; then
  # left by an interrupted simulation.py, or edited by hand: kept as a diff, not built
  git diff HEAD -- "${CONFIG_FILES[@]}" >> "$LOG/config_diff_before_restore.patch"
  say "the config files differed from the commit: diff in $LOG/config_diff_before_restore.patch, restored"
  restore_config
fi
[ "$MEASURED_BEFORE" = 1 ] || echo "$SWEEP" > "$LOG/sweep.txt"
{
  echo "start: $(ts) on $(hostname), norw_sweep.sh $ARGV"
  echo "commit: $COMMIT"
  echo "sweep: $SWEEP"
  echo "rounds: $((DONE + 1)) to $ROUNDS"
  echo "compilers: cc $(cc -dumpfullversion 2>/dev/null), gcc $(gcc -dumpfullversion 2>/dev/null), g++ $(g++ -dumpfullversion 2>/dev/null); $(nproc) CPUs"
} >> "$LOG/meta.txt"
say "$SUMMARY"
if [ "$DONE" -ge "$ROUNDS" ]; then
  say "$ROUNDS_TEXT asked for, $DONE there: nothing to run"
  leave || exit 4
  exit 0
fi
say "running rounds $((DONE + 1)) to $ROUNDS; the whole sweep: $ESTIMATE"

[ ${#NOWAIT_LABELS[@]} -gt 0 ] && check_builds

# A round writes into $STAGE and is added to the logs when both of its halves are done, so that
# $LOG/wait and $LOG/nowait always hold the same number of runs of every configuration.
for round in $(seq $((DONE + 1)) "$ROUNDS"); do
  nn=$(printf '%02d' "$round")
  for kind in "${KINDS[@]}"; do
    if [ "$kind" = wait ]; then args=("${ROUND_WAIT[@]}"); else args=("${ROUND_NOWAIT[@]}"); fi
    out="$LOG/build/round_${nn}_$kind.log"
    say "round $round/$ROUNDS: $kind"
    simulate "$kind" "$out" "${args[@]}" || abort "simulation.py failed in round $round, see $out"
    why=$(built_as "$kind" "$out") || abort "round $round: $why"
  done
  for kind in "${KINDS[@]}"; do
    mkdir -p "$LOG/$kind"
    for f in "$STAGE/$kind"/*.stm; do
      cat "$f" >> "$LOG/$kind/$(basename "$f")" || abort "cannot add $f to $LOG/$kind"
    done
  done
  rm -r "$STAGE"
  echo "round $round done $(ts)" >> "$LOG/rounds.log"
done

LOGS=()
for kind in "${KINDS[@]}"; do LOGS+=("$LOG/$kind"/*.stm); done
RUNS=$(cat "${LOGS[@]}" | grep -c '^Executing: ')
TIMEOUTS=$(cat "${LOGS[@]}" | grep -c '^Timeout occurred')
say "complete, $ROUNDS_TEXT; $TIMEOUTS of $RUNS runs hit simulation.py's timeout"
[ "$TIMEOUTS" = 0 ] || grep -c '^Timeout occurred' /dev/null "${LOGS[@]}" | grep -v ':0$' | sed 's/^/    /'
leave || exit 4
