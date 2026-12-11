#!/usr/bin/env bash
# Weeknight minute bars (option_bars_1m, stock_bars_1m) for the days not covered yet, then their gold tables:
#   seed_minute_bars.py  from the first day of last month: jobs for every id with daily bars (option_bars, SIP prices)
#                        in that month, each over its uncovered days through today. An id whose first daily bar this
#                        month is today's (loaded by tomorrow's morning.sh) is picked up the next night.
#   worker               one process, 10 threads, every Alpaca request paced to ALPACA_MAX_RPM (195/min). It exits
#                        when nothing is claimable: a long catch-up stops at the 08:50 ET weekday blackout, before
#                        morning.sh, and resumes the next night. scripts/maintain_loop.sh kills it by this exact command
#                        line when the lake passes its cap.
#   derive.py --only option_intraday_daily,stock_bars_1h   incremental minute gold
# Cron fires at both possible UTC offsets; this exits unless it's 21:xx ET on a weekday.
#   FORCE=1 scripts/nightly.sh     # run now
set -euo pipefail
cd "$(dirname "$0")/.."
export TZ=America/New_York
if [ -z "${FORCE:-}" ]; then
  [ "$(date +%u)" -le 5 ] || exit 0
  [ "$(date +%H)" = 21 ] || exit 0
fi
echo "== $(date -Is) nightly minute bars"
# --start bounds the scan: without it the seeder rescans every month back to 2024.
.venv/bin/python scripts/seed_minute_bars.py --stage both --start "$(date -d "$(date +%Y-%m-01) -1 month" +%F)" \
  || echo "== seed_minute_bars exit $?"
.venv/bin/python pipeline.py worker --stages option_bars_1m,stock_bars_1m --threads 10 --max-jobs 0 \
  || echo "== minute bars worker exit $?"
.venv/bin/python scripts/derive.py --only option_intraday_daily,stock_bars_1h || echo "== minute gold exit $?"
echo "== $(date -Is) nightly done"
