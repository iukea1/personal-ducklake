-- Rows left out of silver per (table, rule), and flagged rows kept, as of the last derive.py run (no scan).
-- option_bars and financial_facts are not counted here: check_data.py counts them; drill down with
-- SELECT ... FROM lake.silver.quarantine WHERE table_name = '<t>' AND rule = '<r>' LIMIT 20.
SELECT table_name, rule, action, rows, derived_at FROM lake.quarantine_summary WHERE rows > 0
ORDER BY action, rows DESC
