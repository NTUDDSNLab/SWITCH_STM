#!/usr/bin/env bash
# check_txbench.sh: Task 7 check for stamp-master/txbench.
#
# Builds txbench under each config (via simulation.py with an unknown -benchmark name, so
# that it only reconfigures and rebuilds), then runs the verification cases. Every run must
# print "txbench verify: PASS"; access_hash must be identical across configs and thread
# counts for the same parameters; -F3 -T10000 at 1 thread must report aborted:30000.
#
# Usage: scripts/revision/check_txbench.sh [scratch_dir]
# Env:   TXB_CONFIGS  space-separated simulation.py flags without the dash
#                     (default: "suicide switch_laf_CI")
#        TXB_BUILD_ONLY=1  only build under every config, run the smoke case, no matrix
# The three config files (tinySTM/Makefile, stamp-master/common/Makefile.stm,
# tinySTM/include/param.h) are restored on exit.
set -u

REPO=$(cd "$(dirname "$0")/../.." && pwd)
SCRATCH=${1:-$(mktemp -d "${TMPDIR:-/tmp}/check_txbench.XXXXXX")}
CONFIGS=${TXB_CONFIGS:-"suicide switch_laf_CI"}
CFGFILES="tinySTM/Makefile stamp-master/common/Makefile.stm tinySTM/include/param.h"
mkdir -p "$SCRATCH/saved" "$SCRATCH/bin"
cd "$REPO" || exit 2
for f in $CFGFILES; do mkdir -p "$SCRATCH/saved/$(dirname "$f")"; cp "$f" "$SCRATCH/saved/$f"; done
restore() { for f in $CFGFILES; do cp "$SCRATCH/saved/$f" "$f"; done; }
trap restore EXIT

FAIL=0
fail() { echo "FAIL: $*"; FAIL=1; }

# --- build --------------------------------------------------------------------------
for cfg in $CONFIGS; do
  if ! python3 simulation.py "-$cfg" -benchmark "txbench_build_only" -threads_list "1" \
        -log_path "$SCRATCH/buildlog" >"$SCRATCH/build.$cfg.log" 2>&1; then
    fail "simulation.py -$cfg"; continue
  fi
  if [ ! -x stamp-master/txbench/txbench ]; then
    fail "no stamp-master/txbench/txbench binary after building $cfg"; continue
  fi
  cp stamp-master/txbench/txbench "$SCRATCH/bin/txbench.$cfg"
  if grep -E "txbench\.c.*warning" "$SCRATCH/build.$cfg.log" >/dev/null; then
    fail "compiler warnings in txbench.c under $cfg"
  fi
done

[ "${TXB_BUILD_ONLY:-0}" = 1 ] && { [ $FAIL = 0 ] && echo "BUILD PASS" || echo "BUILD FAIL"; exit $FAIL; }

# --- cases: "name|params|threads" -----------------------------------------------------
CASES=(
  "uniform|-r8 -w8 -s14 -z0 -T200000|1 4 32"
  "zipf120|-r8 -w8 -s10 -z120 -T20000|1 4 32"
  "forced|-r8 -w8 -s14 -z0 -F3 -T10000|1"
  "chain|-r8 -w8 -s14 -z0 -c4 -T20000|1 4"
  "tiny|-r8 -w8 -s14 -z0 -T10|32"
  "work|-r4 -w4 -s12 -z90 -u2000 -e -T20000|4"
)
declare -A HASH
printf "%-8s %-22s %-4s %-6s %-18s %-20s %s\n" case config thr verify access_hash "committed/aborted" time
for c in "${CASES[@]}"; do
  IFS='|' read -r name params threads <<<"$c"
  for cfg in $CONFIGS; do
    bin="$SCRATCH/bin/txbench.$cfg"
    for t in $threads; do
      if [ ! -x "$bin" ]; then fail "$name/$cfg: no binary"; continue; fi
      out=$(timeout 300 "$bin" $params -t "$t" 2>&1); rc=$?
      verify=$(grep -o 'txbench verify: .*' <<<"$out" | head -1)
      hash=$(grep -o 'access_hash=0x[0-9a-f]\{16\}' <<<"$out" | head -1)
      ca=$(grep -o 'committed:[0-9]*, *aborted:[0-9]*' <<<"$out" | head -1)
      tm=$(grep -oE 'Time = [0-9]+\.[0-9]+' <<<"$out" | head -1)
      printf "%-8s %-22s %-4s %-6s %-18s %-20s %s\n" "$name" "$cfg" "$t" "${verify#txbench verify: }" "${hash#access_hash=}" "$ca" "${tm#Time = }"
      [ $rc = 0 ] || fail "$name/$cfg/$t: exit status $rc"
      [ "$verify" = "txbench verify: PASS" ] || fail "$name/$cfg/$t: $verify"
      [ -n "$tm" ] || fail "$name/$cfg/$t: no 'Time = x.y' line"
      if [ -z "$hash" ]; then fail "$name/$cfg/$t: no access_hash"
      elif [ -z "${HASH[$name]:-}" ]; then HASH[$name]=$hash
      elif [ "${HASH[$name]}" != "$hash" ]; then fail "$name/$cfg/$t: access_hash $hash != ${HASH[$name]}"; fi
      if [ "$name" = forced ]; then
        [[ "$ca" == *"aborted:30000" ]] || fail "$name/$cfg/$t: expected aborted:30000, got '$ca'"
      fi
    done
  done
done

if [ $FAIL = 0 ]; then echo "PASS"; else echo "FAIL"; fi
exit $FAIL
