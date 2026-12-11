---
name: lake-change
description: Add or change a stock-lake table, view, gold table, silver rule, stage, column or data source and take it live without breaking prod. Use whenever the user asks to "add X to the lake", "add a gold table / view", have something "calculated each day going forward", "do data clean and prep", wire a "new data source", "add a column", "change the schema/type", build "IV rank for all underlyings", or asks "why did the view break", even if they only describe the data they want.
---

# lake-change

Keep this current: update it when the release/deploy flow (`lake deploy`, `deploy/release.sh`), a registry it lists
or `scripts/plan_view_sync.py` changes. Table and column facts live in `docs/ETL.md`; this is the procedure.

Every writable `Lake()` (workers, `derive.py`, Dagster runs) runs `Lake._setup()`: it creates missing `lake.TABLES`
(not gated), and syncs views (`sync_views`, held by `requires`) and comments only when its code's release hash equals
the newest `lake.main.lake_releases` row. Views and docs therefore change only through `lake deploy` (run by
`ship.sh sync-main` and `deploy/release.sh`), which deploys the tree it runs from, committed or not. A new table in
merged code is created by the next writer start. Build elsewhere, prove it read-only, ship on the user's word
(`docs/ARCHITECTURE.md` "Releases").

## Workflow

1. **Plan** the change type (table below) and its touch-list; read the docs it names first (`docs/ETL.md` §2 layers,
   §7 tables, §8 views, §10 checks, §12 checklist). Tell the other active sessions before you touch
   `stock_lake/core/{lake_views,contracts,lake_docs,sqlparts}.py`, `docs/*.md` or `CLAUDE.md`. Code lives in `stock_lake/`
   (`core/` lake, contracts, views, docs; `ingest/sources/<source>.py` handlers; `gold/` builders; `ops/` scripts);
   the root and `scripts/` files of the same names are alias shims: never edit those. `lake` = `.venv/bin/python -m stock_lake.cli` until `uv sync` installs `.venv/bin/lake`.
2. **Build in a worktree**, never in the main checkout: one change, or parts with a file-ownership map, via the
   `parallel-build` skill. In a worktree run readers only: `load_dotenv()` walks up to the main `.env`, so a writer
   started there attaches prod (it can load data and create tables, though no longer deploy views).
3. **After every save** of a lake module:
   `.venv/bin/python -c "import lake, contracts, lake_docs, lake_views, sqlparts, gold_build, lakekit, web_lake"`
   (`stock_lake/core/lake.py` asserts `TABLE_DOCS` covers every table at import; a module that doesn't import breaks
   every writer start and `lake deploy`).
4. **Plan the sync** (read-only, see below), from the main checkout:
   `.venv/bin/python .claude/skills/lake-change/scripts/plan_view_sync.py --tree <worktree>`. Expect only the views
   you meant to change, `errors 0`, and a fill order for anything `HELD`.
5. **Prove the data read-only**: run the new SQL against prod with `lake-query`'s `lakecli.py` (`--format csv` to a
   scratch file if large); for incremental gold `lake gold --dry-run --tables T` (attaches read-only,
   computes into temp copies); for `iv_daily` `lake iv --dry-run`. Compare counts and a few known
   values with what the consumer showed before (the baseline goes in the docs).
6. **One test run** in the worktree: `<main checkout>/.venv/bin/python -m pytest -q` (~2-3 min, local SQLite lake; update the table
   count in `tests/ingest/test_collectors.py` when `lake.TABLES` grows). No new tests unless it is load-path logic, a
   contract rule or an adapter (memory: light-testing, run-data-not-tests).
7. **Ship** with the `ship-change` skill: commit/PR, and merge only on the user's explicit word.
8. **Go live in order** (after the merge, from the main checkout, each writer step on the user's OK): fill the new
   table (`lake derive --only <step>`, `lake gold --tables T`, or one real job:
   `lake seed <stage> --ids X && lake worker --stages <stage> --max-jobs 1`). `lake deploy` (run by `sync-main`)
   reports views held until their tables fill; `derive.py` releases them after filling (its code is the deployed
   release). Run `deploy/release.sh` so Dagster jobs run the new code. Then verify: `plan_view_sync.py` on the main checkout
   shows 0 changes, NVDA canary OK, `lake check --quick` exit 0, the new table's freshness and a known value.

## Touch-list by change type

| Change | Files | Watch |
|---|---|---|
| **Bronze table / stage** | `lake.TABLES` (key, seven types, ends with `retrieved_at`), `DEPTH`, `SORTED_BY` (bare column names), `PARTITIONED_BY` (big, monthly-loaded only); handler `h_<stage>` + `HANDLERS` in `collectors.py`; `pipeline.STAGE_IDS`, exactly one `pipeline.SOURCES` group, `BATCHABLE`; `coverage.WINDOWED` / `FINAL_ONLY` / `COVER_FINAL`; seed in the cron script (`morning.sh`, `nightly.sh`, `weekly.sh`; windowed seeds need `--start`) and `scripts/backfill.py` `SEEDS`/`STAGES`; `contracts.RULES` + `NORMALIZE`; `contracts.FRESHNESS`; `stock_lake/core/table_docs/*.md` table + every column (`lake_docs.py` only loads them); `duckpond.py` `SOURCE_OF`/`STAGE_TABLES`; `README.md` stages; `docs/ETL.md` §3, §6, §7; `CLAUDE.md` source limits | layout is set at CREATE: a partition change later applies to new files only. Load via `lake.load()`/`typed_batch()`, `append=True` only for new keys |
| **New source** | all of the above, plus for corporate actions an adapter in `events.py`, a `silver.events_<source>` table (`EVENT_DDL`), its step in `events.build_silver_events()`, `resolve_events.SOURCES` | rules, adapter and their tests exist before the first load (`docs/ETL.md` §2 checklist) |
| **Silver rule** | `contracts.RULES` (`Rule(table, name, 'reject'/'flag', where)`; `where` selects the bad rows of alias `t`) or `NORMALIZE`; `docs/ETL.md` §2 rule table | only `reject` rules and `NORMALIZE` change the silver view (and `silver.quarantine`); bound dates by a reference in the row (accession year, `retrieved_at`), not `current_date` alone; big tables: no expressions on filter columns |
| **Cross-table check** | `contracts.LAKE_CHECKS` `(name, severity, SQL returning offending rows)`; `docs/ETL.md` §10.3 | `error` only when a human must act now |
| **Gold view** | `lake_views.VIEWS` entry: `doc`, `columns` (every output column), `sql`, `requires` / `optional`; placed after the views it reads; fragments from `sqlparts.py`; `docs/ETL.md` §8 row; a `docs/DEBUGGING.md` section | read `lake.silver.*` or gold, never bronze; `requires` every script-filled table or view chain it needs (`valuation_daily` requires `corporate_events` via `prices_adjusted`) |
| **Gold table, full rebuild** (`derive.py`) | `lake.TABLES` + `contracts.DERIVED_TABLES` (no silver view) + `SORTED_BY` + a `table_docs/*.md` block; the build through `gold_build.replace()` (`resolve_events.rebuild()` or a `derive.py` step); `contracts.FRESHNESS` on `derived_at`; `docs/ETL.md` §7.7; DEBUGGING section | temp table, then one DELETE + INSERT transaction; the 90% size guard refuses a partial build |
| **Gold table, incremental** | the above, plus a `BUILDERS` entry and `LOGIC_VERSION` in its module (`activity.py`, `market_gold.py`, `minute_gold.py`, or a new module added to `scripts/build_gold.py` `MODULES` and to `derive.py`); store `logic_version` and the watermark column in the table | watermark late data on arrival (`retrieved_at`), never event date; price/bar series may redo the last few sessions; bump `LOGIC_VERSION` whenever the SQL changes (forces a full rebuild) |
| **`sqlparts.py` fragment** | the fragment; every view rendering it changes hash | bump `LOGIC_VERSION` of every gold table whose SQL uses it; `plan_view_sync` lists the views |
| **Add a column** | append it **last** in the `lake.TABLES` DDL, a `- column: text` line in `table_docs/*.md`; the writer adds it to the existing table (`ALTER TABLE ... ADD COLUMN`, as `derive.py` `add_missing_columns()` does for `shares_outstanding.shares_source`) | `_setup` only creates missing tables, never columns; gold inserts are by position |
| **Change a column type** | `lake.TABLES`; then `lake migrate --check`, and `Lake.migrate_types()` **with every worker stopped** (copies into a typed table, swaps in one transaction) | DuckLake can't ALTER VARCHAR to a number; `plan_view_sync` shows the drift |
| **Physical layout** | `lake.SORTED_BY` / `PARTITIONED_BY` / `LAKE_OPTIONS` only | applied by the next `maintain_lake.py` pass; never ALTER by hand |

Every new table or view also gets: a `docs/DEBUGGING.md` section with **Purpose / Code / Invariant / Check /
Expected / Failure signatures → cause**, a baseline computed from prod (not typed from memory), and, if scheduled, a
`contracts.FRESHNESS` entry (`check_data.py --quick` then fails when it stops refreshing).

## Why the rules

| Rule | Because |
|---|---|
| `requires` on every view over a script-filled table; never a partial or test build in a gold table | On 2026-11-08 a maintenance pass synced the new `prices_adjusted` while `corporate_events` was empty and stripped every split and dividend until `derive.py` ran. The guard only tells empty from non-empty |
| Never start a writer from an unfinished tree | Two prod incidents on 2026-11-08 came from a writer syncing a working tree's views |
| Bronze as received, cleaning in silver, gold reads silver | A wrong rule is fixed by editing the rule, never by reloading; nothing is lost (memory: clean-at-landing) |
| No price-only fixes | A crash and a reverse split look alike in price: inferred splits need corroboration outside price |
| Arrival-time watermarks | Late Form 4s and SEC quarterly files land with old dates; an event-date watermark skips them |
| `derive.py` safety gate and `replace()` size guard | A resolution from incomplete inputs once replaced `corporate_events` with inferred rows only |
| Disjoint tables per source | Concurrent workers DELETE-conflict on a shared table |

## plan_view_sync.py

Read-only dry run of what `lake deploy` (and the next maintenance pass) would change from a tree; more detail than
`lake deploy --dry-run`, which only prints hashes and counts. It puts the tree first on `sys.path`, imports that
tree's `stock_lake.core.{lake,lake_views,contracts,lake_docs,sqlparts}` and `lakekit` (asserting both came from the
tree, not the venv's editable install), attaches prod with `Lake(read_only=True)` (a `READ_ONLY` attach; `_setup`
never runs) and prints

- `VIEWS`: `CREATE sql` (definition hash changed), `CREATE doc` (comment only), `CREATE new`, `HELD` (which required
  table is empty or missing, or which held view it reads), `PROD-ONLY` (in prod, gone from `VIEWS`: never dropped)
- `BIND`: every view with new SQL plus every view reading one, bound against prod with the new definitions as temp
  views and new tables as empty temp tables; `ERROR` lines and `COLUMNS` changes (`-col`, `+col`, type changes)
- `TABLES`: `CREATE` statements `_setup` would run, catalog-only tables, type drift
- `COMMENTS`: the `COMMENT ON` statements `sync_comments` would run
- `LAYOUT`: sort, partition and option changes the next `maintain_lake.py` pass would apply

Exit 1 on any bind error, 2 if the tree doesn't import. On a deployed main checkout it prints 0 view changes; a
table merged but not yet created by a writer start shows as `TABLES new` (on 2026-12-05, after PR #70:
`holdings_option_candidates` and its 34 comments). Use `-v` to list unchanged views and every comment change.
A worktree has no `.venv`: run the main checkout's interpreter on the worktree's copy, e.g. from the worktree
`.venv/bin/python .claude/skills/lake-change/scripts/plan_view_sync.py`
(the tree defaults to the checkout holding the script; `.env` is found by walking up).

## "Why did the view break?"

1. Canary: `.venv/bin/python .claude/skills/lake-query/scripts/lakecli.py -f .claude/skills/lake-query/references/sql/canary.sql`.
2. `plan_view_sync.py` on the main checkout: a `CREATE` or `HELD` line means the deployed view differs from the tree
   (`lake deploy` hasn't run since, or it is held); `ERROR` means it doesn't bind against today's tables.
3. `git log -p -- stock_lake/core/ lake_views.py contracts.py lake_docs.py sqlparts.py` for the change (before
   2026-11-30 the files were at the root); `data/logs/derive.log`
   `views changed:` lines for when it went live; is a required table empty (`SELECT count(*) FROM lake.<t>`)?
4. A view reading a view whose columns changed fails at query time, not at sync: `BIND` checks the readers.

## Rollback

- **Gold table:** `lake rollback --table T --list`, then `--to-snapshot N` (dry run: counts and row diff),
  then `--apply` from the main checkout on the user's OK (72 h of snapshots). Fix the cause first, or the next
  `derive.py` rebuilds the bad table.
- **View or silver rule:** revert the file (a revert commit through `ship-change`); `lake deploy`
  (`sync-main`) re-creates the old definition; `deploy/release.sh --rollback` also restores the previous release's views. Run `plan_view_sync.py` to confirm the revert binds.
- **Bronze:** never delete rows; fix the rule or override, or reload the window through its stage.
- **Type migration:** only time travel within 72 h; check the cast count before migrating.
