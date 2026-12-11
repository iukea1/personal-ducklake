"""Build the option contract list from Alpaca and queue option_bars jobs in batches.

Pages through every option contract (expired + active) expiring on/after Alpaca's first
historical option bar date, writes the list to data/contracts/contracts.csv, and enqueues one
option_bars job per (underlying, expiration, up to --batch contracts). Jobs are queued as pages
arrive so workers can start right away. Resumable: the page token is checkpointed, job keys are
unique, and contracts whose window is already covered are skipped.

    .venv/bin/python scripts/seed_option_bars.py
    .venv/bin/python scripts/seed_option_bars.py --underlyings AAPL,SPY   # subset
"""
from __future__ import annotations

import argparse
import csv
import json
from typing import Any

from stock_lake.ingest import collectors as c  # noqa: E402
from stock_lake.ingest.coverage import covered_by_scope, gaps, last_final_session  # noqa: E402
from stock_lake.ingest.pipeline import OPTION_BARS_START  # noqa: E402
from stock_lake.ingest.queue_store import Queue  # noqa: E402

OUT = c.ROOT / 'contracts'


def contract_pages(status: str, underlyings: str, state: dict[str, Any]):
    """Yield contract pages (collectors.pages, resuming from the saved token); checkpoint the token after each."""
    token = state.get(status)
    if token == 'done':
        return
    params = {'status': status, 'expiration_date_gte': OPTION_BARS_START, 'limit': 10000}
    if underlyings:
        params['underlying_symbols'] = underlyings
    for body in c.pages(c.TRADE_API + '/v2/options/contracts', params, token):
        yield body.get('option_contracts') or []
        nxt = body.get('next_page_token')
        token = state[status] = nxt if nxt and nxt != token else 'done'  # pages() stops on the same condition


def enqueue_batches(q: Queue, items: list[tuple[str, str]], batch: int, today: str):
    """Pack (expiration, contract) pairs into jobs of up to `batch` contracts, across underlyings
    and expirations. Sorting by expiration keeps each job's date window tight."""
    items = sorted(set(items))
    n = 0
    for i in range(0, len(items), batch):
        chunk = items[i:i + batch]
        end = min(max(exp for exp, _ in chunk), today)
        contracts = [sym for _, sym in chunk]
        key = f'option_bars:batch:{contracts[0]}:{len(contracts)}:{OPTION_BARS_START}:{end}'
        n += q.enqueue('option_bars', key, {'contracts': contracts, 'start': OPTION_BARS_START, 'end': end})
    return n


def main():
    p = argparse.ArgumentParser()
    # Options trade sparsely (~11 daily bars per contract), so 1,000 contracts are needed to fill one
    # 10,000-bar response page. Alpaca accepts 1,000+ symbols per request at about the same latency.
    p.add_argument('--batch', type=int, default=1000, help='contracts per job (Alpaca multi-symbol bars)')
    p.add_argument('--underlyings', default='', help='comma-separated subset; default all')
    a = p.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    state_path = OUT / ('state.json' if not a.underlyings else f'state-{a.underlyings}.json')
    state = json.loads(state_path.read_text()) if state_path.exists() else {}
    q = Queue(c.ROOT / 'jobs.sqlite')
    today = last_final_session()  # bars of an unfinished session are partial
    total_contracts = total_jobs = 0
    with open(OUT / 'contracts.csv', 'a', newline='') as f:
        w = csv.writer(f)
        if f.tell() == 0:
            w.writerow(['contract', 'underlying', 'expiration', 'status'])
        for status in ('inactive', 'active'):
            for page in contract_pages(status, a.underlyings, state):
                listed = []
                for x in page:
                    sym, und, exp = x.get('symbol'), x.get('underlying_symbol') or x.get('root_symbol'), x.get('expiration_date')
                    if not (sym and und and exp) or not c.ALPACA_OCC.fullmatch(sym):  # skip adjusted contracts
                        continue
                    w.writerow([sym, und, exp, x.get('status')])
                    if min(exp, today) >= OPTION_BARS_START:
                        listed.append((exp, sym))
                covered = covered_by_scope(q, [f'option_bars:{sym}:historical' for _, sym in listed])  # one lookup per page
                items = [(exp, sym) for exp, sym in listed
                         if any(gaps(OPTION_BARS_START, min(exp, today), covered[f'option_bars:{sym}:historical']))]
                total_contracts += len(page)
                total_jobs += enqueue_batches(q, items, a.batch, today)
                f.flush()
                state_path.write_text(json.dumps(state))
                print(f'{status}: {total_contracts:,} contracts listed, {total_jobs:,} jobs queued', flush=True)
    q.db.close()
    print('contract list complete', flush=True)


if __name__ == '__main__':
    main()
