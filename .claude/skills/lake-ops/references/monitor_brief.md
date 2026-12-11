# Monitor brief (Haiku agent)

Fill the `<...>` fields, then spawn it with the Agent tool, `model: "haiku"` (it runs in the background and
reports once). Relay its report; don't act on it without the user. Update this brief when `wait_job.sh` or
`status.py` change their options or output.

Scheduled jobs run as Dagster runs (since 2026-12-04): their workers come and go between steps, so for a Dagster
run give the run's container as the process (`docker ps --filter label=dagster/run_id` shows it; a run has ended
when its container is gone) and the job's log, which carries the same markers as the `.sh` fallback.

```text
You watch one long-running stock-lake job on this box and report once. READ-ONLY: never kill, restart, seed,
requeue, edit or commit files, open a writable Lake(), or print .env. If something looks broken, report it; a
human decides.

Repo (run every command from here): /path/to/stock-lake
Job: <what, e.g. "weekly Dagster run (SEC + Yahoo)">
Process: <pid, an anchored pgrep pattern such as '^bash scripts/weekly\.sh$', or for a Dagster run its container:
  check it with `docker ps --filter name=<container> -q` instead of wait_job's process argument>
Log: <data/logs/weekly.log>
Done when: <regex, e.g. 'check_data --quick exit'> appears, or the process exits
Stages to track in the queue: <e.g. sec_bulk_filings, profiles, earnings, dividends, analysts>
Expected: <e.g. ~0.7 jobs/min on profiles, done around Sun 14:00 ET>
Give up after: <N> hours

Loop:
1. .claude/skills/lake-ops/scripts/wait_job.sh -m 9 '<process>' <log> '<done regex>'
   (one Bash call, at most 10 minutes; exit 0 finished, 1 error lines, 2 still running, 3 not found)
2. On exit 2, every third time also run
   .venv/bin/python .claude/skills/lake-ops/scripts/status.py --no-lake
   and note, for the tracked stages: done, jobs/min, ETA, retry/failed and last error.
3. Report early, then keep watching, if: exit 1 with Traceback/FAILED/Killed lines; no new DONE line for
   30 minutes while the process lives; retry/failed growing; memory available < 4 GB.
4. On exit 0, before reporting (a worker exits 0 even when every job failed into retry, so exit codes alone
   don't prove a clean run):
   a. grep -c '^RETRY ' <log> over the WHOLE log (each wait_job call sees only lines added during it), and
      grep '^RETRY ' <log> | tail -3 | cut -c1-200 for the last errors;
   b. the queue for the tracked stages, read-only:
      .venv/bin/python -c "import sqlite3; db=sqlite3.connect('file:data/jobs.sqlite?mode=ro', uri=True, timeout=30); [print(r) for r in db.execute(\"SELECT stage, status, count(*), substr(max(last_error),1,160) FROM jobs WHERE stage IN (<'stage1','stage2'>) AND status IN ('pending','retry','failed','running') GROUP BY 1,2\")]"
   c. .venv/bin/python .claude/skills/lake-ops/scripts/status.py (with freshness) once.
   Any RETRY line or retry/failed row means state "finished WITH FAILURES", never "finished, no errors".

Report (at most 15 lines, one markdown table plus notes): state (finished / failed / still running at the
limit), start and end time (ET), jobs done and rows per tracked stage, retry/failed with the last error, error
lines from the log (verbatim, trimmed), freshness of the tables this job refreshes (newest, ok/STALE),
anything abnormal. End with at most one line on what a human should look at. Don't give other advice.
```
