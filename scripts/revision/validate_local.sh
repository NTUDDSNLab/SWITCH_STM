#!/usr/bin/env bash
# validate_local.sh: spec §8 local validation (32 threads, 3 runs) of the PARCO revision
# experiments. Steps, in this order (names for --only):
#   tests       python3 -m unittest discover tests/revision; make -C tests/{switcher,lat,tput,swcost,fullctx} check;
#               make -C microbench check
#   oldpol      scripts/revision/check_old_policies_unchanged.sh            (§8.2)
#   txbench     scripts/revision/check_txbench.sh                           (§8.8)
#   pert        scripts/revision/perturbation.py                            (§8.7)
#   E1 E8 E2 E3 E4 E5 E6abl E6m4 E6m6 E7
#               rev_run.py <E> --profile local (E1 before E8: E8 runs experiments.NEW_DEFAULT,
#               chosen from E1; E5 runs microbench/run_all.sh; E7 runs MCATS through
#               mcats_run.py with the sampler at 1 2 4 8 16 32 threads on the standard inputs,
#               and MCATS, suicide and laf_CI on the long inputs at 32; local E6m6 is the
#               reduced sweep R+W in {2,32,512}, theta in {0,1.2})
#   mcats_nots  mcats_run.py without the sampler (32 threads, intruder and genome, 1 run):
#               the build without STM_THROUGHPUT_SAMPLE, CONFIG TS=0, 'Commits:' printed (§8.10)
#   dryrun      scripts/revision/run_epyc.sh --dry-run: every phase's command list and an
#               estimate that is not 'unknown' (§8.11)
# Then always: tables/parse_revision.py results/revision --exp all, every checks.csv row, and
# the §8 summary (scripts/revision/section8.py).
#
#   scripts/revision/validate_local.sh [--resume] [--resume-across-commits] [--only a,b,...]
#
# --resume and --resume-across-commits go to rev_run.py (and --resume to perturbation.py), so
# an interrupted validation continues where it stopped and finished phases are not rerun.
# Without --resume a phase whose results directory already holds results refuses (exit 2).
# Output: results/revision/_validate/<host>/ (steps.tsv, one log per step, csv/ from the
# parser, summary.txt). Exit 0 iff every §8 item PASSes.
set -u
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
ROOT=$(cd "$HERE/../.." && pwd)
HOST=$(hostname)
RES="$ROOT/results/revision"
VAL="$RES/_validate/$HOST"
ALL=(tests oldpol txbench pert E1 E8 E2 E3 E4 E5 E6abl E6m4 E6m6 E7 mcats_nots dryrun)
RESUME=()
PERT_OPTS=()
ONLY=""
while [ $# -gt 0 ]; do
  case "$1" in
    --resume) RESUME+=(--resume); PERT_OPTS+=(--resume); shift;;
    --resume-across-commits) RESUME+=(--resume-across-commits); shift;;
    --only) ONLY="${2:-}"; shift 2 || { echo "--only needs a list" >&2; exit 2; };;
    -h|--help) sed -n '2,29p' "$0"; exit 0;;
    *) echo "unknown argument: $1" >&2; exit 2;;
  esac
done
SEL=()
if [ -n "$ONLY" ]; then
  IFS=',' read -r -a WANT <<<"$ONLY"
  for w in "${WANT[@]}"; do
    case " ${ALL[*]} " in *" $w "*) ;; *) echo "--only: unknown step '$w' (have ${ALL[*]})" >&2; exit 2;; esac
  done
  for s in "${ALL[@]}"; do for w in "${WANT[@]}"; do [ "$s" = "$w" ] && SEL+=("$s"); done; done
else
  SEL=("${ALL[@]}")
fi

mkdir -p "$VAL/logs"
STEPS="$VAL/steps.tsv"
touch "$STEPS"
ts() { date '+%Y-%m-%d %H:%M:%S'; }
# record <step> <rc> [note]: replaces the step's earlier line, so steps.tsv holds the latest result
record() {
  local tmp="$STEPS.tmp"
  grep -v -P "^$1\t" "$STEPS" > "$tmp" 2>/dev/null
  printf '%s\t%s\t%s\n' "$1" "$2" "${3:-}" >> "$tmp"
  mv "$tmp" "$STEPS"
}

step_tests() {
  local rc=0
  python3 -m unittest discover tests/revision || rc=1
  for d in switcher lat tput swcost fullctx; do make -C "tests/$d" check || rc=1; done
  make -C microbench check || rc=1
  return $rc
}

step_mcats_nots() {
  local out="$RES/_mcats_nots/$HOST/$(date +%Y%m%d-%H%M%S)"
  python3 "$HERE/mcats_run.py" --threads 32 --bench "intruder genome" --runs 1 --out "$out" || return 1
  # restore stmMCATS's committed Makefile (mcats_run.py leaves the flag toggled)
  git -C "$ROOT/MCATS" checkout -- tinySTM/Makefile || return 1
  python3 - "$out/mcats_32.stm" <<'PY'
import sys
sys.path.insert(0, '.')
from scripts.revision import revlib, rev_run
text = open(sys.argv[1]).read()
blocks = list(rev_run.iter_blocks(text))
bad = []
if len(blocks) != 2:
    bad.append(f'{len(blocks)} blocks, expected 2')
for cmd, b in blocks:
    cfg = revlib.parse_config_line(b)
    if cfg.get('MCATS') != '1' or cfg.get('TS') != '0':
        bad.append(f'{cmd}: CONFIG {cfg}')
    if 'Commits:' not in b or 'RUN_FAILED' in b:
        bad.append(f'{cmd}: no Commits: line or failed')
    if 'TS_BEGIN' in b:
        bad.append(f'{cmd}: TS records without the sampler')
print('mcats_nots: ' + ('PASS' if not bad else 'FAIL: ' + '; '.join(bad)))
sys.exit(1 if bad else 0)
PY
}

step_dryrun() {
  local f="$VAL/run_epyc_dryrun.txt"
  "$HERE/run_epyc.sh" --dry-run > "$f" 2>&1 || return 1
  python3 - "$f" <<'PY'
import re, sys
text = open(sys.argv[1]).read()
bad = []
for e in ['E8', 'E1', 'E7', 'E3', 'E4', 'E2', 'E5', 'E6abl', 'E6m4', 'E6m6']:
    if not re.search(rf'^== {e} \(profile epyc\)', text, re.M):
        bad.append(f'no command list for {e}')
    m = re.search(rf'^  {e} .*$', text, re.M)
    if not m or 'unknown' in m.group(0):
        bad.append(f'estimate for {e}: {m.group(0).strip() if m else "missing"}')
tot = re.search(r'^  TOTAL .*$', text, re.M)
if not tot or 'unknown' in tot.group(0):
    bad.append(f'TOTAL: {tot.group(0).strip() if tot else "missing"}')
else:
    print(tot.group(0).strip())
print('dryrun: ' + ('PASS' if not bad else 'FAIL: ' + '; '.join(bad)))
sys.exit(1 if bad else 0)
PY
}

cd "$ROOT" || exit 2
echo "[$(ts)] validate_local.sh on $HOST: steps ${SEL[*]} ${RESUME[*]:-}"
for s in "${SEL[@]}"; do
  log="$VAL/logs/$s.log"
  echo "[$(ts)] --- $s (log: $log)"
  start=$(date +%s)
  case "$s" in
    tests) step_tests > "$log" 2>&1; rc=$?;;
    oldpol) "$HERE/check_old_policies_unchanged.sh" > "$log" 2>&1; rc=$?;;
    txbench) "$HERE/check_txbench.sh" > "$log" 2>&1; rc=$?;;
    pert) python3 "$HERE/perturbation.py" ${PERT_OPTS[@]+"${PERT_OPTS[@]}"} > "$log" 2>&1; rc=$?;;
    mcats_nots) step_mcats_nots > "$log" 2>&1; rc=$?;;
    dryrun) step_dryrun > "$log" 2>&1; rc=$?;;
    *) python3 "$HERE/rev_run.py" "$s" --profile local ${RESUME[@]+"${RESUME[@]}"} > "$log" 2>&1; rc=$?;;
  esac
  dur=$(( $(date +%s) - start ))
  note="$(printf '%dh%02dm%02ds' $((dur / 3600)) $(((dur % 3600) / 60)) $((dur % 60)))"
  record "$s" "$rc" "$note"
  printf '[%s] --- %s: exit %d (%s); last lines:\n' "$(ts)" "$s" "$rc" "$note"
  tail -n 3 "$log" | sed 's/^/      /'
done

echo "[$(ts)] --- parse: tables/parse_revision.py $RES --exp all --out $VAL/csv"
python3 tables/parse_revision.py "$RES" --exp all --out "$VAL/csv" > "$VAL/logs/parse.log" 2>&1
prc=$?
tail -n 3 "$VAL/logs/parse.log"
echo "=== checks.csv ($VAL/csv/checks.csv) ==="
cat "$VAL/csv/checks.csv" 2>/dev/null || echo "(no checks.csv; parse exit $prc)"
python3 "$HERE/section8.py" --checks "$VAL/csv/checks.csv" --steps "$STEPS" \
  --pert "$RES/PERT/$HOST/summary.csv" | tee "$VAL/summary.txt"
src=${PIPESTATUS[0]}
if [ "$src" -ne 0 ] || [ "$prc" -ne 0 ]; then
  echo "[$(ts)] validate_local.sh: FAIL (parse exit $prc, §8 summary exit $src)"
  exit 1
fi
echo "[$(ts)] validate_local.sh: PASS"
