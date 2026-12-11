#!/usr/bin/env bash
# Saturday refresh of the slow-moving sources (backfill.py's seeds that morning.sh doesn't run):
#   identities, sec_tickers   Alpaca asset lists + SEC ticker map; loaded first because the seeds below read them
#   asset_lookup              priced symbols missing from Alpaca's asset lists
#   sec_bulk_financials, sec_bulk_filings, sec_entities   SEC nightly zips: companyfacts (~1.4 GB) and submissions
#                             (~1.6 GB), each downloaded once and shared by all parts; each part replaces its CIK shard
#   insider_bulk              Form 345 quarterly data sets not loaded yet (one job per file, so usually none)
#   profiles, earnings, dividends, analysts, fund_profiles   Yahoo, 50 symbols per job (~57k calls)
#   news                      days in the last 30 that the morning runs missed (normally none)
#   sp500                     Wikipedia S&P 500 list + change history (2 requests, run first; derive.py builds
#                             sp500_membership from it)
#   ff_factors                Ken French's daily Fama-French factors (2 zips, the whole history reloaded each run)
# then one worker per source (one SEC worker, as in backfill.py's pools: it moves on to Yahoo jobs when the SEC jobs
# are done), drops superseded SEC zips, derive.py and check_data.py --quick. Takes ~15-20 h, mostly Yahoo.
# The whole run is capped at 48 h (Saturday 06:05 -> Monday 06:05 ET), ahead of Monday's 08:50 ET minute-bar
# blackout and morning.sh: on timeout every process of the run gets SIGTERM, unfinished jobs stay queued.
# Cron fires at both possible UTC offsets; this exits unless it's 06:xx ET on a Saturday.
#   FORCE=1 scripts/weekly.sh      # run now
set -euo pipefail
export TZ=America/New_York
if [ -z "${FORCE:-}" ]; then
  [ "$(date +%u)" = 6 ] || exit 0
  [ "$(date +%H)" = 06 ] || exit 0
fi
if [ -z "${WEEKLY_CAPPED:-}" ]; then  # rerun this script under the cap (timeout signals its whole process group)
  status=0
  WEEKLY_CAPPED=1 FORCE=1 timeout --kill-after=5m 48h bash "$0" "$@" || status=$?
  [ "$status" != 124 ] || echo "== $(date -Is) weekly run stopped by its 48 h cap"
  exit "$status"
fi
cd "$(dirname "$0")/.."

unfinished() {  # jobs of these stages or sources still to run: pending, deferred, retrying or running
  .venv/bin/python - "$1" <<'EOF'
import sqlite3, sys
from pipeline import ROOT, expand_stages
stages = expand_stages(sys.argv[1])
db = sqlite3.connect(f'file:{ROOT}/jobs.sqlite?mode=ro', uri=True, timeout=30)
print(db.execute(f"SELECT count(*) FROM jobs WHERE status IN ('pending', 'retry', 'running') "
                 f"AND stage IN ({','.join('?' * len(stages))})", stages).fetchone()[0])
EOF
}

drain() {  # a worker without --loop also exits while jobs are only deferred (commit conflict, rate limit): rerun it
  while :; do
    # Save the status first: $(date) inside the message would reset $? to 0 (every failure logged "exit 0").
    .venv/bin/python pipeline.py worker --stages "$1" --max-jobs 0 || { rc=$?; echo "== $(date -Is) worker $1 exit $rc"; }
    [ "$(unfinished "$1" || echo 0)" -gt 0 ] || break
    sleep 60
  done
}

echo "== $(date -Is) weekly refresh"
.venv/bin/python pipeline.py seed identities || echo "== seed identities exit $?"
.venv/bin/python pipeline.py seed sec_tickers || echo "== seed sec_tickers exit $?"
.venv/bin/python pipeline.py worker --stages identities,sec_tickers --max-jobs 0 || echo "== universe worker exit $?"
.venv/bin/python pipeline.py seed sp500 || echo "== seed sp500 exit $?"
.venv/bin/python pipeline.py worker --stages sp500 --max-jobs 0 || echo "== sp500 worker exit $?"
.venv/bin/python pipeline.py seed ff_factors || echo "== seed ff_factors exit $?"
.venv/bin/python pipeline.py worker --stages ff_factors --max-jobs 0 || echo "== ff_factors worker exit $?"
today="$(date +%F)"
for stage in sec_bulk_financials sec_bulk_filings sec_entities; do
  .venv/bin/python pipeline.py seed "$stage" --as-of "$today" || echo "== seed $stage exit $?"
done
# From January of last year: a Q4 file published in January is still picked up.
.venv/bin/python pipeline.py seed insider_bulk --start "$(( $(date +%Y) - 1 ))-01-01" || echo "== seed insider_bulk exit $?"
for stage in asset_lookup profiles earnings dividends analysts fund_profiles; do
  .venv/bin/python pipeline.py seed "$stage" --from-lake --limit 100000 --batch 50 || echo "== seed $stage exit $?"
done
.venv/bin/python pipeline.py seed news --start "$(date -d '-30 days' +%F)" || echo "== seed news exit $?"

echo "== $(date -Is) workers"
drain asset_lookup,news &
alpaca=$!
drain sec,yfinance &
sec=$!
drain yfinance &
yahoo=$!
wait "$alpaca" || echo "== alpaca workers exit $?"
wait "$sec" || echo "== sec workers exit $?"
wait "$yahoo" || echo "== yfinance workers exit $?"
echo "== $(date -Is) workers done"
# Keep only the newest SEC zip of each kind (the raw archive): ~3 GB a week otherwise.
.venv/bin/python -c 'import sys; sys.path.insert(0, "scripts"); import backfill; backfill.prune_bulk_cache()' \
  || echo "== prune SEC cache exit $?"
.venv/bin/python scripts/derive.py || echo "== derive exit $?"
status=0
.venv/bin/python scripts/check_data.py --quick || status=$?
echo "== $(date -Is) check_data --quick exit $status"
