-- NVDA 10:1 split canary (2024-06-10): close_adj on 2024-06-07 must be close / 10 (split_factor 0.1). Anything else
-- means prices_adjusted lost its factors (corporate_events empty or a bad view sync): stop and report.
SELECT trade_date, close, close_adj, split_factor,
       CASE WHEN abs(close_adj - close / 10) < 0.01 THEN 'OK' ELSE 'ADJUSTMENT BROKEN' END AS verdict
FROM lake.prices_adjusted WHERE symbol = 'NVDA' AND trade_date = DATE '2024-06-07'
