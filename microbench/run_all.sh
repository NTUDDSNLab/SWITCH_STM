#!/bin/bash
# Run all microbenchmarks pinned to one CPU; write mb.csv and meta.json.
#   run_all.sh [--cpu N] [--cpu2 N] [--out-dir DIR]
# Default CPU: the first CPU of the max-MAXMHZ group of `lscpu -e`. Default cpu2 (the partner
# thread of m1 condvar_pingpong): the first CPU of the same group on a different physical core
# (never the SMT sibling). REV_PIN_CPU / REV_PIN_CPU2 override both (scripts/revision/cpusel.py;
# rev_run.py's E6m4 pin honours them too). MB_QUICK=1 -> 5 repetitions instead of 30.
# Default out dir: results/revision/E5/<hostname>.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(dirname "$HERE")"
CPU=""; CPU2=""; OUT=""
while [ $# -gt 0 ]; do
  case "$1" in
    --cpu) CPU="$2"; shift 2;;
    --cpu2) CPU2="$2"; shift 2;;
    --out-dir) OUT="$2"; shift 2;;
    *) echo "unknown argument $1" >&2; exit 2;;
  esac
done
[ -n "$OUT" ] || OUT="$ROOT/results/revision/E5/$(hostname)"
case "$OUT" in /*) ;; *) OUT="$PWD/$OUT";; esac

# CPU choice: first CPU in the max-MAXMHZ group; partner on another core of that group.
# The rule lives in scripts/revision/cpusel.py, which rev_run.py also uses to pin E6m4 (M4).
read -r DEF_CPU DEF_CPU2 < <(lscpu -e=CPU,CORE,MAXMHZ | python3 "$ROOT/scripts/revision/cpusel.py")
CPU="${CPU:-$DEF_CPU}"
if [ -z "$CPU2" ]; then
  if [ "$CPU" = "$DEF_CPU" ]; then CPU2="$DEF_CPU2"; else CPU2=$((CPU + 2)); fi
fi
export MB_CPU="$CPU" MB_CPU2="$CPU2"

make -C "$HERE" -s all >&2
mkdir -p "$OUT"
CSV="$OUT/mb.csv"; ERR="$OUT/mb.stderr"
: > "$CSV"; : > "$ERR"
B="$HERE/build"
run() { echo "== $*" >&2; "$@" >> "$CSV" 2>> "$ERR"; }
run "$B/m1_switch"
for p in 0 1 2 3 4 5 6; do for c in 1 2 5 9 16; do run "$B/m2_p${p}_c${c}"; done; done
run "$B/m3_check"
for c in 1 2 5 9 16; do run "$B/m5_c${c}"; done

ROOT_DIR="$ROOT" python3 - "$OUT" "$CPU" "$CPU2" "$ERR" <<'PY'
import json, os, re, statistics, sys
sys.path.insert(0, os.path.join(os.environ.get('ROOT_DIR', '.'), 'scripts', 'revision'))
out, cpu, cpu2, err = sys.argv[1:5]
from revlib import write_meta
path = write_meta(out, sys.argv[:1] + ['--cpu', cpu, '--cpu2', cpu2])
mhz = [float(m.group(1)) for m in re.finditer(r'# tsc_mhz=([\d.]+)', open(err).read())]
meta = json.load(open(path))
meta.update({'experiment': 'E5-microbench', 'cpu': int(cpu), 'cpu2': int(cpu2),
             'pin_override': os.environ.get('REV_PIN_CPU') or None,
             'quick': bool(os.environ.get('MB_QUICK')),
             'tsc_mhz': statistics.median(mhz) if mhz else None,
             'tsc_mhz_min': min(mhz) if mhz else None, 'tsc_mhz_max': max(mhz) if mhz else None,
             'cycles_column': 'TSC ticks (lfence;rdtsc ... rdtscp;lfence)'})
json.dump(meta, open(path, 'w'), indent=2)
PY
echo "wrote $CSV" >&2
