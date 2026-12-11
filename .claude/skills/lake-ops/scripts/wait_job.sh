#!/usr/bin/env bash
# Wait for a long stock-lake job, then report: read-only (kill -0 / pgrep / reading the log; never signals anything).
#
#   wait_job.sh [-m MAX_MIN] [-i SECONDS] [-n TAIL] PID|PATTERN LOG [REGEX_DONE]
#
#   PID|PATTERN  a pid, or a pgrep -f pattern; anchor it like CLAUDE.md does, e.g. '^bash scripts/weekly\.sh$'
#                or '^\.venv/bin/python pipeline\.py worker --stages option_bars_1m' (this script excludes itself)
#   LOG          the job's log, e.g. data/logs/weekly.log (only lines appended after the start are scanned)
#   REGEX_DONE   optional grep -E regex that also ends the wait, e.g. 'check_data --quick exit|nightly done'
#   -m           give up after MAX_MIN minutes (default 9: fits one 10-minute Bash call; call it again to go on)
#   -i           seconds between checks (default 30)   -n  log lines to print at the end (default 15)
#
# Exit: 0 finished (process gone or REGEX_DONE seen) with no error lines, 1 finished or still running with error
# lines (^RETRY|Traceback|ERROR|FAILED|REFUSED|Killed|exit [1-9]), 2 still running at the time limit, 3 usage/not found.
set -uo pipefail
max=9; every=30; tailn=15
while getopts 'm:i:n:h' o; do
  case $o in m) max=$OPTARG ;; i) every=$OPTARG ;; n) tailn=$OPTARG ;; *) sed -n '2,15p' "$0"; exit 3 ;; esac
done
shift $((OPTIND - 1))
[ $# -ge 2 ] || { sed -n '2,15p' "$0"; exit 3; }
target=$1; log=$2; done_re=${3:-}
cd "$(dirname "$0")/../../../.." || exit 3   # repo root, so data/logs/... paths work

pids() {  # live pids for the target; never this script or the shell that launched it
  if [[ $target =~ ^[0-9]+$ ]]; then
    kill -0 "$target" 2>/dev/null && echo "$target"
  else
    for p in $(pgrep -f -- "$target"); do
      [ "$p" = $$ ] && continue
      tr '\0' ' ' < "/proc/$p/cmdline" 2>/dev/null | grep -q 'wait_job\.sh' && continue
      echo "$p"
    done
  fi
}

start=$(stat -c %s "$log" 2>/dev/null || echo 0)
new() { tail -c +$((start + 1)) "$log" 2>/dev/null; }
first=$(pids | tr '\n' ' ')
[ -n "$first" ] || [ -n "$done_re" ] || { echo "NOT FOUND: no process matches '$target'"; exit 3; }
echo "waiting on pids [${first:-none}] log=$log max=${max}m (started $(date -u +%FT%TZ))"
deadline=$(( $(date +%s) + max * 60 ))
state=TIMEOUT
while :; do
  if [ -n "$done_re" ] && new | grep -Eq -- "$done_re"; then state=DONE; break; fi
  [ -z "$first" ] || [ -n "$(pids)" ] || { state=EXITED; break; }   # no pid at the start: wait for the regex only
  [ "$(date +%s)" -lt "$deadline" ] || break
  sleep "$every"
done

# RETRY lines count as errors: a worker exits 0 after its jobs all fail into retry (2026-11-29: 382 jobs 403'd,
# every step "exit 0", and the monitor reported a clean run).
errs=$(new | grep -E '^RETRY |Traceback|ERROR|FAILED|REFUSED|Killed|exit [1-9]')
nerr=$( [ -n "$errs" ] && printf '%s\n' "$errs" | wc -l || echo 0)
echo "== $state after $(( ($(date +%s) - deadline + max * 60) / 60 )) min; pids now [$(pids | tr '\n' ' ')];" \
     "new log lines $(new | wc -l), DONE $(new | grep -c '^DONE '), RETRY $(new | grep -c '^RETRY '), error lines $nerr"
[ -n "$done_re" ] && [ $state = DONE ] && echo "matched: $(new | grep -E -- "$done_re" | tail -1)"
[ "$nerr" -gt 0 ] && { echo '-- error lines (last 10)'; printf '%s\n' "$errs" | tail -10 | cut -c1-240; }
echo "-- tail -$tailn $log"
tail -n "$tailn" "$log" | cut -c1-240
[ "$nerr" -gt 0 ] && exit 1
[ $state = TIMEOUT ] && exit 2
exit 0
