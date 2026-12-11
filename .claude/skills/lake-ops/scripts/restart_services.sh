#!/usr/bin/env bash
# Bring the stock-lake services back after a reboot (or check them): duckpond (:8765) and Optlab (:8600).
# Idempotent: starts only what isn't running. Cron (the jobs not yet moved to Dagster), docker with the Dagster stack
# (compose project lake-orch, restart policy; maintenance and the moved jobs are its schedules) and tailscale (incl.
# `tailscale serve` on 18765/18600/13070) come back on their own: this script only reports them.
#   .claude/skills/lake-ops/scripts/restart_services.sh          # start what's missing, then report
#   .claude/skills/lake-ops/scripts/restart_services.sh --check  # report only
set -uo pipefail
cd "$(git -C "$(dirname "$0")" rev-parse --show-toplevel)"
CHECK=${1:-}
up() { pgrep -f "$1" >/dev/null; }
start() {  # $1 name, $2 pgrep pattern, $3 command
  if up "$2"; then echo "ok       $1 already running"
  elif [ "$CHECK" = --check ]; then echo "DOWN     $1"
  else bash -c "$3"; sleep 3; up "$2" && echo "started  $1" || echo "FAILED   $1 (see its log)"; fi
}
start duckpond '^\.venv/bin/python duckpond\.py$' \
  'nohup .venv/bin/python duckpond.py >> data/logs/duckpond.log 2>&1 &'
start optlab 'webapp\.server --port 8600' \
  "flock -o /tmp/optlab-restart2.lock bash -c 'fuser -k 8600/tcp; sleep 1; cd backtest && nohup uv run python -m webapp.server --port 8600 --host 0.0.0.0 > logs/webapp.log 2>&1 &'"
sleep 5
for p in 8765 8600; do printf 'http     :%s %s\n' "$p" "$(curl -s -o /dev/null -m 10 -w '%{http_code}' "http://127.0.0.1:$p/")"; done
printf 'kernel   %s\n' "$(uname -r)"
if up '^bash scripts/maintain_loop\.sh$'; then echo "WARN     maintain_loop.sh is running: maintenance is the Dagster maintain_* schedules now"; fi
printf 'dagster  %s\n' "$(curl -s -o /dev/null -m 5 -w '%{http_code}' http://127.0.0.1:${DAGSTER_UI_PORT:-3070}/server_info)"
.venv/bin/python stock_lake/ops/dagster_state.py 2>/dev/null | sed -n '/^schedules:/,$p'
crontab -l 2>/dev/null | grep -c 'stock-lake/scripts' | xargs printf 'cron     %s stock-lake lines\n'
