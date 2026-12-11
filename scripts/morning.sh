#!/usr/bin/env bash
# Weekday morning refresh, after OCC publishes the previous session's open interest:
#   option_contracts  open interest + prior close for every active contract (Alpaca keeps no history)
#   calendar          trading calendar (one request; picks up newly announced holidays)
#   cboe_options      Cboe's daily market statistics (volume, open interest, put/call per product), sessions not covered
#   treasury, actions par yield curve and corporate actions (splits, dividends) for days not covered yet,
#                     loaded before derive.py so new splits reach prices_adjusted the same morning
#   news              any days not covered yet
#   index_prices      VIX/SPX/... daily bars for sessions not covered yet (Yahoo, final sessions only)
#   prices, option_bars  daily bars for every active symbol and every live contract, sessions not covered yet
# Cron fires at both possible UTC offsets; this exits unless it's 09:xx ET on a weekday.
#   FORCE=1 scripts/morning.sh     # run now
# Only the open-interest step can abort the run; every later step logs its exit code and the run goes on,
# so derive.py and check_data.py always run.
set -euo pipefail
cd "$(dirname "$0")/.."
export TZ=America/New_York
if [ -z "${FORCE:-}" ]; then
  [ "$(date +%u)" -le 5 ] || exit 0
  [ "$(date +%H)" = 09 ] || exit 0
fi
echo "== $(date -Is) morning refresh"
.venv/bin/python pipeline.py seed option_contracts
.venv/bin/python pipeline.py seed calendar
# Open interest first: jobs run oldest-first, so a news backlog in the same worker would delay it for hours.
.venv/bin/python pipeline.py worker --stages option_contracts,calendar --max-jobs 0
# Cboe market statistics for the sessions not covered yet (normally the previous one; ~1 request a session). A
# session Cboe has not published yet fails its job, so the next morning fetches it again.
since="$(date -d '-10 days' +%F)"
.venv/bin/python pipeline.py seed cboe_options --start "$since" || echo "== seed cboe_options exit $?"
.venv/bin/python pipeline.py worker --stages cboe_options --max-jobs 0 || echo "== cboe_options worker exit $?"
# Rates and corporate actions. --start bounds the gap scan (a bare seed back-fills every uncovered day to 1970).
# Today is fetched but only covered once final (coverage.COVER_FINAL), so the next run fetches it again.
month="$(date -d '-30 days' +%F)"
.venv/bin/python pipeline.py seed treasury --start "$month" || echo "== seed treasury exit $?"
.venv/bin/python pipeline.py seed actions --start "$month" || echo "== seed actions exit $?"
.venv/bin/python pipeline.py worker --stages treasury,actions --max-jobs 0 || echo "== treasury/actions worker exit $?"
# Daily bars for the whole universe (nothing else refreshes them; they stalled 2026-11-06 to 11-23). Coverage skips
# loaded sessions, so a missed morning heals the next one. Contracts come from the open-interest snapshots just
# loaded; 10,000 per job = several requests, one commit (~230 jobs).
.venv/bin/python pipeline.py seed prices --from-lake --limit 100000 --batch 100 --start "$since" || echo "== seed prices exit $?"
.venv/bin/python pipeline.py seed option_bars --from-lake --limit 10000000 --batch 10000 --start "$since" || echo "== seed option_bars exit $?"
.venv/bin/python pipeline.py worker --stages prices,option_bars --threads 4 --max-jobs 0 || echo "== daily bars worker exit $?"
.venv/bin/python pipeline.py seed news --start "$(date -d '-7 days' +%F)" || echo "== seed news exit $?"
.venv/bin/python pipeline.py worker --stages news --max-jobs 0 || echo "== news worker exit $?"
.venv/bin/python pipeline.py seed index_prices || echo "== seed index_prices exit $?"
.venv/bin/python pipeline.py worker --stages index_prices --max-jobs 0 || echo "== index_prices worker exit $?"
# FOMC/CPI/NFP dates from overrides/macro_events.csv (full replace; a missing CSV changes nothing)
.venv/bin/python scripts/load_macro_events.py || echo "== load_macro_events exit $?"
# Resolve corporate events against prices, then rebuild split_history / eps_quarterly / shares_outstanding and
# data_issues (new issues are also appended to data/logs/issues.log). Exit 2 = its input gate refused (gold untouched).
.venv/bin/python scripts/derive.py || echo "== derive exit $?"
# 30-day ATM implied vol (gold iv_daily) for the last 5 sessions: catches option_bars that landed late.
.venv/bin/python scripts/build_iv_daily.py --days 5 || echo "== build_iv_daily exit $?"
# derive.py ran before iv_daily had the newest session: recompute implied correlation's last sessions.
.venv/bin/python scripts/build_gold.py --tables implied_correlation_daily || echo "== build_gold exit $?"
# Per-contract IV and greeks (gold option_greeks_daily) for the option bars that arrived since its last run.
.venv/bin/python scripts/build_gold.py --tables option_greeks_daily || echo "== build_gold option_greeks_daily exit $?"
# Covered-call / short-put candidates on overrides/holdings.csv (gold holdings_option_candidates) from those greeks.
.venv/bin/python scripts/build_gold.py --tables holdings_option_candidates || echo "== build_gold holdings_option_candidates exit $?"
# Data-quality gate: exit 1 = an open error issue or a load bug. Logged, never aborts the morning run.
status=0
.venv/bin/python scripts/check_data.py --quick || status=$?
echo "== $(date -Is) check_data --quick exit $status"
