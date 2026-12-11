#!/usr/bin/env bash
# Periodic lake maintenance for when scripts/backfill.py (which normally schedules it) is not running, e.g. during
# the minute-bar backfill: a `maintain_lake.py --small-only 8` pass every 15 min and a full pass every 4th time
# (hourly). maintain_lake.py takes data/maintain.lock, so it never overlaps a manual run.
# Storage guard: after each pass, if the lake host's SeaweedFS dir exceeds CAP_GB (default 150, like backfill.py's
# --cap-gb), the minute-bar workers are stopped.
#
#   nohup scripts/maintain_loop.sh > data/logs/maintain_loop.log 2>&1 &
#   pkill -f '^bash scripts/maintain_loop\.sh$'          # stop
cd "$(dirname "$0")/.." || exit 1
CAP_GB=${CAP_GB:-150}
i=0
while true; do
  echo "== $(date -Is) pass $i"
  if [ $((i % 4)) -eq 0 ]; then
    .venv/bin/python scripts/maintain_lake.py
  else
    .venv/bin/python scripts/maintain_lake.py --small-only 8
  fi
  bytes=$(ssh -o BatchMode=yes ci-runners 'sudo du -sb /srv/seaweedfs' 2>/dev/null | cut -f1)
  echo "== $(date -Is) lake host: ${bytes:-?} bytes"
  if [ -n "$bytes" ] && [ "$bytes" -gt $((CAP_GB * 1000000000)) ]; then
    echo "== cap ${CAP_GB} GB reached: stopping minute-bar workers"
    pkill -f '^\.venv/bin/python pipeline\.py worker --stages option_bars_1m,stock_bars_1m'
  fi
  i=$((i + 1))
  sleep 900
done
