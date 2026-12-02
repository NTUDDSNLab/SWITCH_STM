#!/usr/bin/env bash
# run_epyc.sh: run every PARCO revision experiment with the EPYC profile (128 threads).
#
#   scripts/revision/run_epyc.sh [--dry-run] [--resume] [--only E3,E4] [--default-policy LABEL]
#        [--resume-across-commits] [--allow-oversubscribe] [--max-consecutive-timeouts N]
#
# Phases, in this order (E8, the main table, first): E8 E1 E7 E3 E4 E2 E5 E6abl E6m4 E6m6 E9cmax.
# First prints the estimated wall time per phase: the median local-profile wall time of each
# run (runs.jsonl under results/revision/*/*/, x1.0), times its repetitions, plus 60 s per
# rebuild ('unknown' without local data). Then runs each phase with rev_run.py and timestamps
# its start and end.
# Exit codes of a phase: 0 complete; 3 finished with failed runs (the script goes on; rerun
# the shortfall later with --resume); anything else (2 refused, 4 aborted on a build failure
# or CONFIG mismatch, 130 interrupted) stops the script with that code.
# --dry-run prints every phase's run list and runs nothing. --resume runs only the shortfall.
# --resume-across-commits, --allow-oversubscribe and --max-consecutive-timeouts N are passed to
# every rev_run.py call (see rev_run.py --help).
# A real run (not --dry-run) holds the repo-level lock results/revision/.rev_run.lock
# (scripts/revision/runlock.py) for the whole campaign and passes it to its phases
# (REV_RUN_LOCK_FD); a second run_epyc.sh, rev_run.py, perturbation.py or m4_probe.py started
# meanwhile is refused (exit 2) with the lock file and this script's PID.
set -u
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
ARGV="$*"
PHASES=(E8 E1 E7 E3 E4 E2 E5 E6abl E6m4 E6m6 E9cmax)
DRY=0
OPTS=()
ONLY=""
while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) DRY=1; shift;;
    --resume) OPTS+=(--resume); shift;;
    --only) ONLY="${2:-}"; shift 2 || { echo "--only needs a list, e.g. E3,E4" >&2; exit 2; };;
    --default-policy) OPTS+=(--default-policy "${2:-}"); shift 2 || exit 2;;
    --resume-across-commits|--allow-oversubscribe) OPTS+=("$1"); shift;;
    --max-consecutive-timeouts)
      case "${2:-}" in ''|*[!0-9]*) echo "--max-consecutive-timeouts needs a number" >&2; exit 2;; esac
      OPTS+=(--max-consecutive-timeouts "$2"); shift 2;;
    -h|--help) sed -n '2,21p' "$0"; exit 0;;
    *) echo "unknown argument: $1" >&2; exit 2;;
  esac
done

SEL=()
if [ -n "$ONLY" ]; then
  IFS=',' read -r -a WANT <<<"$ONLY"
  for w in "${WANT[@]}"; do
    case " ${PHASES[*]} " in *" $w "*) ;; *) echo "--only: unknown phase '$w' (have ${PHASES[*]})" >&2; exit 2;; esac
  done
  for p in "${PHASES[@]}"; do
    for w in "${WANT[@]}"; do [ "$p" = "$w" ] && SEL+=("$p"); done
  done
else
  SEL=("${PHASES[@]}")
fi

ts() { date '+%Y-%m-%d %H:%M:%S'; }
REV_RUN=(python3 "$HERE/rev_run.py")

if [ "$DRY" = 0 ]; then
  # One campaign at a time: lock on an fd this shell keeps open until it exits; the phases
  # inherit the fd and accept it (runlock.acquire), anything else is refused.
  LOCK=$(python3 "$HERE/runlock.py" --path) || exit 2
  mkdir -p "$(dirname "$LOCK")" || exit 2
  exec {LOCK_FD}>>"$LOCK" || exit 2
  python3 "$HERE/runlock.py" --fd "$LOCK_FD" --pid $$ --what "run_epyc.sh $ARGV" || exit 2
  export REV_RUN_LOCK_FD=$LOCK_FD
fi
rev_run() { "${REV_RUN[@]}" "$@" ${OPTS[@]+"${OPTS[@]}"}; }

echo "[$(ts)] run_epyc.sh on $(hostname): phases ${SEL[*]} ${OPTS[*]:-}"
echo "Estimated wall time (median local wall time per run x1.0, +60 s per rebuild):"
rev_run "${SEL[@]}" --profile epyc --estimate

if [ "$DRY" = 1 ]; then
  rc=0
  for p in "${SEL[@]}"; do
    rev_run "$p" --profile epyc --dry-run || rc=$?
  done
  exit $rc
fi

# A signal to this script stops the running phase cleanly (rev_run.py restores the config
# files and kills the benchmark) before the script exits.
CHILD=""
on_signal() {
  echo "[$(ts)] run_epyc.sh: signal received, stopping phase ${CUR:-?}" >&2
  if [ -n "$CHILD" ]; then kill -TERM "$CHILD" 2>/dev/null; wait "$CHILD" 2>/dev/null; fi
  exit 130
}
trap on_signal INT TERM HUP

FAILED=()
for p in "${SEL[@]}"; do
  CUR=$p
  echo "[$(ts)] === phase $p: start"
  start=$(date +%s)
  "${REV_RUN[@]}" "$p" --profile epyc ${OPTS[@]+"${OPTS[@]}"} &   # python itself is $!
  CHILD=$!
  wait "$CHILD"
  rc=$?
  CHILD=""
  dur=$(( $(date +%s) - start ))
  printf '[%s] === phase %s: end, exit %d, %dh%02dm\n' "$(ts)" "$p" "$rc" $((dur / 3600)) $(((dur % 3600) / 60))
  case $rc in
    0) ;;
    3) FAILED+=("$p"); echo "[$(ts)] phase $p finished with failed runs (see its summary.json); continuing";;
    *) echo "[$(ts)] stopping after phase $p (exit $rc)" >&2; exit "$rc";;
  esac
done
echo "[$(ts)] all phases done"
if [ ${#FAILED[@]} -gt 0 ]; then
  echo "phases with failed runs: ${FAILED[*]}; run again with --resume to fill the shortfall"
  exit 3
fi
