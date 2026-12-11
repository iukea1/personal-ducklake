#!/usr/bin/env bash
# Weekday option snapshots. Snapshot jobs only succeed on their session date, 15:00-16:59 ET,
# so cron fires this at both possible UTC offsets and it exits unless it's 15:xx ET on a weekday.
#   SYMS=AAPL,KO scripts/option_snapshots.sh      # override symbols (16 strikes near spot, next Friday)
#   CHAIN_SYMS=SPY scripts/option_snapshots.sh    # override the chains (every 0-60 DTE expiry, strikes 75-105% of spot)
#   FORCE=1 scripts/option_snapshots.sh           # skip the time-window check
set -euo pipefail
cd "$(dirname "$0")/.."
export TZ=America/New_York
if [ -z "${FORCE:-}" ]; then
  [ "$(date +%u)" -le 5 ] || exit 0
  [ "$(date +%H)" = 15 ] || exit 0
fi
SYMS=${SYMS:-AAPL,MSFT,KO,NVDA,AMZN,GOOGL,META,TSLA}
# Chains: SPX index options are two snapshot underlyings at Alpaca (SPX = AM monthlies, SPXW = PM weeklies/dailies).
CHAIN_SYMS=${CHAIN_SYMS:-SPY,SPX,SPXW}
# Next Friday expiration (a week out if today is Friday)
EXP=$(python3 -I -c "import datetime as d;t=d.date.today();print(t+d.timedelta(days=(4-t.weekday())%7 or 7))")
echo "== $(date -Is) snapshots for $SYMS exp $EXP; chains $CHAIN_SYMS 0-60 DTE"
# Closes first: snapshot spot = the previous session's close (today's bar is only fetched after 20:15 ET)
.venv/bin/python pipeline.py seed prices --symbols "$SYMS" --start "$(date -d '-10 days' +%F)"
.venv/bin/python pipeline.py seed option_snapshots --symbols "$SYMS" --expiration "$EXP"
# Soft: a failed chain seed must not cost the stock snapshots. Spot: prices (SPY) / index_prices (SPX), from morning.
.venv/bin/python pipeline.py seed option_snapshots --symbols "$CHAIN_SYMS" --dte 0-60 --strike-range 0.75,1.05 \
  || echo "== seed option_snapshots chains exit $?"
# Only these stages: a long news/option_bars backlog must not push snapshot jobs past 16:59 ET.
.venv/bin/python pipeline.py worker --stages prices,option_snapshots --max-jobs 0
