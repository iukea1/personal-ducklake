-- Newest open issues with their ready override line (paste into overrides/corporate_events.csv after checking the
-- source, then derive.py). Filter by issue_type / symbol as needed.
SELECT first_seen::DATE AS first_seen, severity, issue_type, symbol, event_date, suggested_override,
       left(details, 120) AS details
FROM lake.data_issues
WHERE status = 'open' AND severity IN ('error', 'warn')
ORDER BY first_seen DESC, severity, issue_type LIMIT 30
