#!/usr/bin/env bash
# check_old_policies_unchanged.sh: spec §8.2 / ruling R2.
#
# For SCHEDULE_POLICY 0-3 with the switch + CI configuration and no new flag, the
# preprocessed STAMP lib/thread.c must be identical to master, and the preprocessed
# tinySTM src/stm.c may differ only in lines matching /config/i (ruling R1: the
# stm_print_config() call and declaration). stm.c is preprocessed with -DNDEBUG, as
# libstm is built.
# Guards against a vacuous PASS: the derived libstm and STAMP flags must both contain
# -DSWITCH_STM and -DCONTENTION_INTENSITY, and no preprocessed output may be empty (exit 2).
#
# Usage: scripts/revision/check_old_policies_unchanged.sh [scratch_dir] [master_ref]
#   scratch_dir: where master-wt/ and the working-tree copy go (default: mktemp -d, removed on
#                exit; a given scratch_dir is kept, only its master-wt/, branch/ and pp/ go)
#   master_ref:  baseline ref (default: master, or origin/master where there is no local
#                master branch, as in a 'git clone -b revision/...' of the repository)
# Prints PASS/FAIL per policy and file, then PASS or FAIL; exits non-zero on FAIL.
set -u

REPO=$(cd "$(dirname "$0")/../.." && pwd)
if [ -n "${1:-}" ]; then
  SCRATCH=$1; MADE_SCRATCH=0
else
  SCRATCH=$(mktemp -d "${TMPDIR:-/tmp}/check_old_policies.XXXXXX") || exit 2; MADE_SCRATCH=1
fi
if [ -n "${2:-}" ]; then
  REF=$2
elif git -C "$REPO" rev-parse --verify --quiet 'master^{commit}' >/dev/null; then
  REF=master
else
  REF=origin/master
fi
WT="$SCRATCH/master-wt"
BR="$SCRATCH/branch"
OUT="$SCRATCH/pp"

cleanup() {
  git -C "$REPO" worktree remove --force "$WT" >/dev/null 2>&1
  git -C "$REPO" worktree prune
  rm -rf "$BR" "$OUT"
  if [ "$MADE_SCRATCH" = 1 ]; then rm -rf "$SCRATCH"; fi
}
trap cleanup EXIT

mkdir -p "$SCRATCH" "$OUT"
echo "baseline: $REF ($(git -C "$REPO" rev-parse --short --verify --quiet "$REF^{commit}" || echo unresolved))"
if ! git -C "$REPO" worktree add --detach "$WT" "$REF" >/dev/null 2>&1; then
  echo "FAIL: cannot create worktree $WT for $REF"
  exit 2
fi
# libaco is a submodule (not populated in a fresh worktree); master and the branch
# point to the same libaco commit, so both trees use the working tree's headers.
cp "$REPO"/tinySTM/libaco/*.h "$WT/tinySTM/libaco/"

# Copy of the working tree (uncommitted changes included) with the same relative layout,
# so that __FILE__ expands identically in both trees.
mkdir -p "$BR/tinySTM/libaco" "$BR/stamp-master"
cp -r "$REPO/tinySTM/include" "$REPO/tinySTM/src" "$BR/tinySTM/"
cp "$REPO"/tinySTM/libaco/*.h "$BR/tinySTM/libaco/"
cp -r "$REPO/stamp-master/lib" "$BR/stamp-master/"

# Flags of the switch + CI configuration, taken from the branch's Makefiles after the
# reset and enable_switch_flags(ci=True), on temporary copies (no new flag is on).
FLAGS=$(cd "$REPO" && python3 - "$OUT" <<'EOF'
import os, re, shutil, sys
sys.path.insert(0, os.getcwd())
import simulation_function as sf
out = sys.argv[1]
mk, stm = os.path.join(out, 'Makefile'), os.path.join(out, 'Makefile.stm')
shutil.copy('tinySTM/Makefile', mk)
shutil.copy('stamp-master/common/Makefile.stm', stm)
sf.reset_makefile_config_to_suicide(mk)
sf.reset_makefile_stm_config_to_suicide(stm)
sf.enable_switch_flags(True, mk, stm)
defines = re.findall(r'^DEFINES\s*\+=\s*(.*?)\s*$', open(mk).read(), flags=re.M)
cflags = re.findall(r'^CFLAGS\s*\+=\s*(.*?)\s*$', open(stm).read(), flags=re.M)
print(' '.join(defines))
print(' '.join(cflags))
EOF
)
if [ -z "$FLAGS" ]; then
  echo "FAIL: could not derive the configuration flags"
  exit 2
fi
STM_DEFINES=$(sed -n 1p <<<"$FLAGS")
STAMP_CFLAGS=$(sed -n 2p <<<"$FLAGS")
has_token() { # word token
  local t
  for t in $1; do [ "$t" = "$2" ] && return 0; done
  return 1
}
for want in -DSWITCH_STM -DCONTENTION_INTENSITY; do
  for side in libstm STAMP; do
    flags=$STM_DEFINES; [ "$side" = STAMP ] && flags=$STAMP_CFLAGS
    if ! has_token "$flags" "$want"; then
      echo "FAIL: the derived $side flags lack $want (the switch + CI configuration was not applied):"
      echo "    $flags"
      exit 2
    fi
  done
done
# STAMP: $(STM) and $(LIB) relative to the tree root; Defines.common.mk adds the rest.
STAMP_CFLAGS=${STAMP_CFLAGS//\$(STM)/tinySTM}
STAMP_FLAGS="-Wall -pthread -O3 -Istamp-master/lib $STAMP_CFLAGS"
# libstm: Makefile.common + Makefile.gcc + tinySTM/Makefile CPPFLAGS, then DEFINES.
STM_FLAGS="-ItinySTM/include -ItinySTM/src -DNDEBUG -U_FORTIFY_SOURCE -D_REENTRANT"
STM_FLAGS="$STM_FLAGS -O2 -march=native -fno-strict-aliasing -fno-stack-protector"
STM_FLAGS="$STM_FLAGS -ItinySTM/src/atomic_ops -ItinySTM/src -ItinySTM/libaco -Istamp-master/lib"
STM_FLAGS="$STM_FLAGS $STM_DEFINES -DCOMPILE_FLAGS=check"
echo "thread.c flags: $STAMP_FLAGS"
echo "stm.c flags:    $STM_FLAGS"

set_policy() { # tree policy
  sed -i -E "s/^([[:space:]]*#[[:space:]]*define[[:space:]]+SCHEDULE_POLICY[[:space:]]+)[0-9]+/\1$2/" \
    "$1/tinySTM/include/param.h"
  grep -Eq "^[[:space:]]*#[[:space:]]*define[[:space:]]+SCHEDULE_POLICY[[:space:]]+$2([[:space:]]|$)" \
    "$1/tinySTM/include/param.h"
}

pp() { # tree file flags out
  (cd "$1" && gcc -E -P $3 "$2" -o "$4")
}

fail=0
for pol in 0 1 2 3; do
  for t in "$WT" "$BR"; do
    if ! set_policy "$t" "$pol"; then
      echo "FAIL: cannot set SCHEDULE_POLICY=$pol in $t"
      exit 2
    fi
  done
  for side in master branch; do
    t=$WT; [ "$side" = branch ] && t=$BR
    pp "$t" stamp-master/lib/thread.c "$STAMP_FLAGS" "$OUT/thread.$side.$pol.i" || { echo "FAIL: preprocessing thread.c ($side)"; exit 2; }
    pp "$t" tinySTM/src/stm.c "$STM_FLAGS" "$OUT/stm.$side.$pol.i" || { echo "FAIL: preprocessing stm.c ($side)"; exit 2; }
    for f in "$OUT/thread.$side.$pol.i" "$OUT/stm.$side.$pol.i"; do
      if [ ! -s "$f" ] || ! grep -q '[^[:space:]]' "$f"; then
        echo "FAIL: empty preprocessed output $f"
        exit 2
      fi
    done
  done

  if cmp -s "$OUT/thread.master.$pol.i" "$OUT/thread.branch.$pol.i"; then
    echo "policy $pol thread.c: PASS (identical)"
  else
    echo "policy $pol thread.c: FAIL"
    diff "$OUT/thread.master.$pol.i" "$OUT/thread.branch.$pol.i" | head -20
    fail=1
  fi

  # Changed lines of either side.
  changed=$(diff "$OUT/stm.master.$pol.i" "$OUT/stm.branch.$pol.i" | grep -E '^[<>]')
  bad=$(grep -viE 'config' <<<"$changed" | grep -v '^$')
  nallowed=$(grep -ciE 'config' <<<"$changed")
  if [ -z "$bad" ]; then
    echo "policy $pol stm.c:    PASS ($nallowed changed line(s), all matching /config/i)"
    grep -iE 'config' <<<"$changed" | sed 's/^/    /'
  else
    echo "policy $pol stm.c:    FAIL (lines not matching /config/i):"
    head -20 <<<"$bad" | sed 's/^/    /'
    fail=1
  fi
done

if [ $fail -eq 0 ]; then
  echo "PASS"
  exit 0
fi
echo "FAIL"
exit 1
