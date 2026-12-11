# Common stock-lake tasks. `lake` (stock_lake/cli.py) is the full command set; these are shortcuts.
PY   := .venv/bin/python
LAKE := $(PY) -m stock_lake.cli

.PHONY: help install test check status ops dashboard gold-dry morning nightly

help:            ## list targets
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-10s %s\n", $$1, $$2}'

install:         ## uv sync (also installs the `lake` command into .venv/bin)
	uv sync

test:            ## full pytest on a local SQLite lake (~2-3 min, never touches prod)
	$(PY) -m pytest -q

check:           ## read-only data checks on prod: failing checks only
	$(LAKE) check --quick --summary

status:          ## queue: jobs and rows per stage
	$(LAKE) status

ops:             ## processes, freshness, cron logs (read-only)
	$(LAKE) ops

dashboard:       ## Duck Pond on :8765, in the background (log: data/logs/duckpond.log)
	nohup $(PY) duckpond.py >> data/logs/duckpond.log 2>&1 &

gold-dry:        ## what an incremental gold build would do (read-only)
	$(LAKE) gold --dry-run

morning:         ## run the 09:05 ET cron job now (writes to prod)
	FORCE=1 scripts/morning.sh >> data/logs/morning.log 2>&1

nightly:         ## run the 21:05 ET minute-bar job now, in the background (writes to prod)
	FORCE=1 nohup scripts/nightly.sh >> data/logs/nightly.log 2>&1 &
