-- data_issues triage: open issues by type and severity, how many are new in the last 7 days, newest last_seen
-- (= the last derive.py run; older than ~1 day on a weekday means derive stopped).
SELECT issue_type, severity, count(*) AS open,
       count(*) FILTER (WHERE first_seen > now() - INTERVAL 7 DAY) AS new_7d,
       max(last_seen) AS last_seen
FROM lake.data_issues WHERE status = 'open'
GROUP BY ALL ORDER BY any_value(severity) = 'error' DESC, open DESC
