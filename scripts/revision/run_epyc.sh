#!/usr/bin/env bash
# run_epyc.sh: run every PARCO revision experiment with the EPYC profile (128 threads).
#
#   scripts/revision/run_epyc.sh [--dry-run] [--resume] [--only E3,E4] [--default-policy LABEL]
#        [--resume-across-commits] [--allow-oversubscribe] [--max-consecutive-timeouts N]
#        [--shutdown]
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
# One more phase runs only when --only names it, after the others: NORW, the thread sweep with and
# without switcher_run's random wait. It is norw_sweep.sh, which uses simulation.py and not
# rev_run.py (see its header for what it runs, its results in log_norw/ and parco-norw.tgz, and
# its parameters NORW_ROUNDS, NORW_THREADS, NORW_WAIT, NORW_NOWAIT, NORW_BENCHMARK,
# NORW_BASELINES). Of the options above
# it takes --dry-run, --resume (the rounds that are missing) and --allow-oversubscribe; the lock,
# the signal handling and --shutdown cover it like any phase.
# A real run (not --dry-run) holds the repo-level lock results/revision/.rev_run.lock
# (scripts/revision/runlock.py) for the whole campaign and passes it to its phases
# (REV_RUN_LOCK_FD); a second run_epyc.sh, rev_run.py, perturbation.py or m4_probe.py started
# meanwhile is refused (exit 2) with the lock file and this script's PID.
# --shutdown, for an EC2 instance that must not idle (and bill) after the campaign: when the
# campaign ends, whatever its outcome (complete, failed runs, a refused or aborted phase), the
# script schedules a power-off 5 minutes later with `sudo -n shutdown -h +5`. `sudo shutdown -c`
# within those minutes keeps the machine up. No power-off after a signal or an interrupted phase
# (exit 130: someone is there), with --dry-run, or when the script is refused before the campaign
# starts (bad arguments, the lock held by another campaign). Refused at the start (exit 2) unless
# this is an EC2 instance (/sys/devices/virtual/dmi/id/board_asset_tag holds an instance id) and
# `sudo -n` works. A --shutdown campaign first cancels a power-off still pending from an earlier
# one. The instance's shutdown behavior must be "stop", the EC2 default, which keeps its disk;
# with "terminate" the instance and the results on it are deleted. To get the results, start the
# instance again.
set -u
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
ARGV="$*"
PHASES=(E8 E1 E7 E3 E4 E2 E5 E6abl E6m4 E6m6 E9cmax)
EXTRA=(NORW)             # only with --only; not rev_run.py phases
DRY=0
OPTS=()
NORW_OPTS=()
ONLY=""
SHUTDOWN=0
SHUTDOWN_MIN=5
ASSET_TAG=${REV_ASSET_TAG_FILE:-/sys/devices/virtual/dmi/id/board_asset_tag}   # the variable: for the tests
while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) DRY=1; shift;;
    --resume) OPTS+=(--resume); NORW_OPTS+=(--resume); shift;;
    --only) ONLY="${2:-}"; shift 2 || { echo "--only needs a list, e.g. E3,E4" >&2; exit 2; };;
    --default-policy) OPTS+=(--default-policy "${2:-}"); shift 2 || exit 2;;
    --resume-across-commits) OPTS+=("$1"); shift;;
    --allow-oversubscribe) OPTS+=("$1"); NORW_OPTS+=("$1"); shift;;
    --max-consecutive-timeouts)
      case "${2:-}" in ''|*[!0-9]*) echo "--max-consecutive-timeouts needs a number" >&2; exit 2;; esac
      OPTS+=(--max-consecutive-timeouts "$2"); shift 2;;
    --shutdown) SHUTDOWN=1; shift;;
    -h|--help) sed -n '2,/^set -u$/{/^set -u$/!p}' "$0"; exit 0;;
    *) echo "unknown argument: $1" >&2; exit 2;;
  esac
done

SEL=()
if [ -n "$ONLY" ]; then
  IFS=',' read -r -a WANT <<<"$ONLY"
  for w in "${WANT[@]}"; do
    case " ${PHASES[*]} ${EXTRA[*]} " in *" $w "*) ;; *) echo "--only: unknown phase '$w' (have ${PHASES[*]} ${EXTRA[*]})" >&2; exit 2;; esac
  done
  for p in "${PHASES[@]}" "${EXTRA[@]}"; do
    for w in "${WANT[@]}"; do [ "$p" = "$w" ] && SEL+=("$p"); done
  done
else
  SEL=("${PHASES[@]}")
fi
# The selected phases that rev_run.py runs, and whether the sweep is one of the others.
REV_SEL=()
NORW=0
for p in "${SEL[@]}"; do
  if [ "$p" = NORW ]; then NORW=1; else REV_SEL+=("$p"); fi
done

ts() { date '+%Y-%m-%d %H:%M:%S'; }
REV_RUN=(python3 "$HERE/rev_run.py")
NORW_SWEEP=(bash "$HERE/norw_sweep.sh")

if [ "$SHUTDOWN" = 1 ] && [ "$DRY" = 1 ]; then
  echo "--shutdown: ignored with --dry-run (a real run powers this machine off $SHUTDOWN_MIN minutes after the campaign)"
  SHUTDOWN=0
fi
INSTANCE=""
if [ "$SHUTDOWN" = 1 ]; then
  # Checked before anything runs: not five hours later, when the power-off would fail.
  INSTANCE=$(head -n 1 "$ASSET_TAG" 2>/dev/null)
  if ! [[ "$INSTANCE" =~ ^i-[0-9a-f]+$ ]]; then
    echo "--shutdown: refused, this is not an EC2 instance ($ASSET_TAG holds '${INSTANCE:-nothing}'," \
         "not an instance id). To power another machine off after the campaign, run it as:" \
         "run_epyc.sh ... ; sudo shutdown -h +$SHUTDOWN_MIN" >&2
    exit 2
  fi
  if ! sudo -n true 2>/dev/null; then
    echo "--shutdown: refused, 'sudo -n' does not work here (the power-off needs sudo without a password)" >&2
    exit 2
  fi
fi

# EXIT trap of a --shutdown campaign: set once the lock is held, so a script that is refused
# before that never powers the machine off under a running campaign.
finish() {
  local rc=$?
  trap - EXIT
  if [ "$rc" = 130 ]; then
    echo "[$(ts)] --shutdown: the campaign was interrupted, this machine stays up"
  else
    sync
    echo "[$(ts)] --shutdown: campaign ended (exit $rc); instance $INSTANCE powers off in" \
         "$SHUTDOWN_MIN minutes. To keep it up: sudo shutdown -c"
    sudo -n shutdown -h "+$SHUTDOWN_MIN" "run_epyc.sh: campaign ended (exit $rc)" \
      || echo "[$(ts)] --shutdown: the shutdown command failed, this machine stays up" >&2
  fi
  exit "$rc"
}

if [ "$DRY" = 0 ]; then
  # One campaign at a time: lock on an fd this shell keeps open until it exits; the phases
  # inherit the fd and accept it (runlock.acquire), anything else is refused.
  LOCK=$(python3 "$HERE/runlock.py" --path) || exit 2
  mkdir -p "$(dirname "$LOCK")" || exit 2
  exec {LOCK_FD}>>"$LOCK" || exit 2
  python3 "$HERE/runlock.py" --fd "$LOCK_FD" --pid $$ --what "run_epyc.sh $ARGV" || exit 2
  export REV_RUN_LOCK_FD=$LOCK_FD
  if [ "$SHUTDOWN" = 1 ]; then
    sudo -n shutdown -c 2>/dev/null     # a power-off still pending from an earlier campaign
    trap finish EXIT
    echo "[$(ts)] --shutdown: instance $INSTANCE powers off $SHUTDOWN_MIN minutes after this campaign ends," \
         "whatever its outcome (not after a signal). Its shutdown behavior must be 'stop':" \
         "with 'terminate' the results on its disk are lost."
  fi
fi
rev_run() { "${REV_RUN[@]}" "$@" ${OPTS[@]+"${OPTS[@]}"}; }
norw_sweep() { "${NORW_SWEEP[@]}" ${NORW_OPTS[@]+"${NORW_OPTS[@]}"} "$@"; }

echo "[$(ts)] run_epyc.sh on $(hostname): phases ${SEL[*]} ${OPTS[*]:-}"
if [ ${#REV_SEL[@]} -gt 0 ]; then
  echo "Estimated wall time (median local wall time per run x1.0, +60 s per rebuild):"
  rev_run "${REV_SEL[@]}" --profile epyc --estimate
fi
[ "$NORW" = 1 ] && norw_sweep --estimate

if [ "$DRY" = 1 ]; then
  rc=0
  for p in ${REV_SEL[@]+"${REV_SEL[@]}"}; do
    rev_run "$p" --profile epyc --dry-run || rc=$?
  done
  if [ "$NORW" = 1 ]; then norw_sweep --dry-run || rc=$?; fi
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
  if [ "$p" = NORW ]; then
    # the script itself is $! (not a subshell); on SIGTERM it stops simulation.py and its benchmark
    "${NORW_SWEEP[@]}" ${NORW_OPTS[@]+"${NORW_OPTS[@]}"} &
  else
    "${REV_RUN[@]}" "$p" --profile epyc ${OPTS[@]+"${OPTS[@]}"} &   # python itself is $!
  fi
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
