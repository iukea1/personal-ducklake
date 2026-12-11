#!/usr/bin/env bash
# Optlab gate: baseline suite, TypeScript, UI build. Each step runs on its own with its exit code captured
# (no pipe can hide it), output goes to a log, and a PASS/FAIL table closes the run. Exit 1 if any step failed.
#
#   gate.sh [--dir BACKTEST_DIR] [--skip-check] [--skip-build] [--ship] [-j N] [-k CASE]... [--logs DIR]
#
#   --dir DIR     the backtest/ to verify (default: backtest/ of the git checkout holding the current directory)
#   --skip-check  skip `optlab.cli check` (~4 min); use only when nothing under optlab/ or webapp/*.py changed
#   --skip-build  skip tsc and the build (engine-only change)
#   --ship        in the MAIN checkout, run the real `npm run build` into webapp/frontend/dist/. The live :8600
#                 server serves that folder on its next request, so restart 8600 right after (the deploy step).
#                 Without --ship the main checkout gets a scratch build (temp outDir, dist/ untouched).
#                 In a worktree the real build is the default (its dist/ serves nothing live).
#   -j N          check-suite threads (default 2)
#   -k CASE       only the suite cases whose name contains CASE (repeatable); exits 3 (PARTIAL), never PASS
#   --logs DIR    where step logs go (default: a new temp dir)
set -u

DIR=""; SKIP_CHECK=0; SKIP_BUILD=0; SHIP=0; JOBS=2; LOGS=""; KS=()
while [ $# -gt 0 ]; do
  case "$1" in
    --dir) DIR=$2; shift 2 ;;
    --skip-check) SKIP_CHECK=1; shift ;;
    --skip-build) SKIP_BUILD=1; shift ;;
    --ship) SHIP=1; shift ;;
    -j) JOBS=$2; shift 2 ;;
    -k) KS+=("-k" "$2"); shift 2 ;;
    --logs) LOGS=$2; shift 2 ;;
    -h|--help) sed -n '2,16p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "unknown argument: $1 (see --help)" >&2; exit 2 ;;
  esac
done

if [ -z "$DIR" ]; then
  top=$(git rev-parse --show-toplevel 2>/dev/null) || top=$(cd "$(dirname "$0")/../../../.." && pwd)
  DIR="$top/backtest"
fi
DIR=$(cd "$DIR" 2>/dev/null && pwd) || { echo "no such dir: $DIR" >&2; exit 2; }
[ -f "$DIR/optlab/cli.py" ] || { echo "$DIR is not an Optlab backtest/ dir (no optlab/cli.py)" >&2; exit 2; }
FE="$DIR/webapp/frontend"
LOGS=${LOGS:-$(mktemp -d "${TMPDIR:-/tmp}/optlab-gate.XXXXXX")}
mkdir -p "$LOGS"

# Main checkout = its git dir is the common dir (a worktree has its own git dir under .git/worktrees/).
gd=$(git -C "$DIR" rev-parse --path-format=absolute --git-dir 2>/dev/null)
cd_=$(git -C "$DIR" rev-parse --path-format=absolute --git-common-dir 2>/dev/null)
MAIN=0; [ -n "$gd" ] && [ "$gd" = "$cd_" ] && MAIN=1
REAL_BUILD=1; [ $MAIN = 1 ] && [ $SHIP = 0 ] && REAL_BUILD=0

avail=$(awk '/MemAvailable/ {print int($2/1048576)}' /proc/meminfo)
echo "gate: $DIR ($([ $MAIN = 1 ] && echo 'MAIN checkout' || echo worktree)); logs $LOGS; ${avail} GB available"
[ "$avail" -lt 8 ] && echo "WARNING: under 8 GB available; the check suite and a build may push the box into OOM (use -j 1 while a prod refresh runs)" >&2

NAMES=(); RESULTS=(); SECS=(); NOTES=(); FAILED=0
record() {  # name rc secs note
  NAMES+=("$1"); SECS+=("$3"); NOTES+=("$4")
  if [ "$2" = 0 ]; then RESULTS+=("PASS"); else RESULTS+=("FAIL($2)"); FAILED=1; fi
}

# 1. Baseline suite: every case must pass with no expect edits; the default options run is $162,277.38 / 23 trades.
if [ $SKIP_CHECK = 0 ]; then
  t0=$(date +%s)
  ( cd "$DIR" && uv run python -m optlab.cli check -j "$JOBS" "${KS[@]}" ) > "$LOGS/check.log" 2>&1
  rc=$?
  note=$(grep -E 'cases passed' "$LOGS/check.log" | tail -1)
  [ -z "$note" ] && note=$(tail -1 "$LOGS/check.log")
  [ ${#KS[@]} -gt 0 ] && note="PARTIAL (-k): $note"
  record "check suite" $rc $(( $(date +%s) - t0 )) "$note"
  grep -E '^\s+(FAIL|XPASS|xfail)\s' "$LOGS/check.log" | head -20
else
  record "check suite" 0 0 "skipped (--skip-check)"; RESULTS[-1]="SKIP"
fi

if [ $SKIP_BUILD = 0 ]; then
  if [ ! -d "$FE/node_modules" ]; then
    record "tsc" 1 0 "no $FE/node_modules: run npm ci there first"
    record "build" 1 0 "not run"
  else
    # 2. TypeScript, both projects the build's `tsc -b` covers, with the real exit code.
    t0=$(date +%s)
    ( cd "$FE" && npx tsc --noEmit -p tsconfig.app.json && npx tsc --noEmit -p tsconfig.node.json ) > "$LOGS/tsc.log" 2>&1
    rc=$?
    n=$(grep -c 'error TS' "$LOGS/tsc.log")
    record "tsc" $rc $(( $(date +%s) - t0 )) "$n TS errors"
    grep -m 10 'error TS' "$LOGS/tsc.log"

    # 3. Build under the shared build lock.
    t0=$(date +%s)
    if [ $REAL_BUILD = 1 ]; then
      ( cd "$FE" && flock /tmp/optlab-build.lock npm run build ) > "$LOGS/build.log" 2>&1
      rc=$?
      where="dist/ replaced"
    else
      out=$(mktemp -d "${TMPDIR:-/tmp}/optlab-dist.XXXXXX")
      ( cd "$FE" && flock /tmp/optlab-build.lock npx vite build --outDir "$out" --emptyOutDir ) > "$LOGS/build.log" 2>&1
      rc=$?
      where="scratch build (dist/ untouched; --ship for the real one)"
      [ $rc = 0 ] && rm -rf "${out:?}"
    fi
    note=$(grep -E 'built in|error' "$LOGS/build.log" | tail -1)
    record "build" $rc $(( $(date +%s) - t0 )) "$where; ${note:-see log}"
    [ $rc != 0 ] && tail -15 "$LOGS/build.log"
  fi
else
  record "tsc" 0 0 "skipped (--skip-build)"; RESULTS[-1]="SKIP"
  record "build" 0 0 "skipped (--skip-build)"; RESULTS[-1]="SKIP"
fi

echo
printf '%-12s %-8s %6s  %s\n' step result secs detail
for i in "${!NAMES[@]}"; do
  printf '%-12s %-8s %6s  %s\n' "${NAMES[$i]}" "${RESULTS[$i]}" "${SECS[$i]}" "${NOTES[$i]}"
done
echo "logs: $LOGS"
if [ $MAIN = 1 ] && [ $REAL_BUILD = 1 ] && [ $SKIP_BUILD = 0 ]; then
  echo "NOTE: :8600 now serves this dist/ with its old in-process API. Restart it (driver.py deploy) to finish the ship."
fi
[ ${#KS[@]} -gt 0 ] && [ $SKIP_CHECK = 0 ] && echo "NOTE: partial suite (-k); the gate needs the full suite."
if [ $FAILED = 1 ]; then echo "GATE: FAIL"; exit 1; fi
if [ ${#KS[@]} -gt 0 ] && [ $SKIP_CHECK = 0 ]; then echo "GATE: PARTIAL (passed, but not the full suite)"; exit 3; fi
echo "GATE: PASS"
