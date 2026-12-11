# Fama-French factors (Ken French Data Library)

## factor_returns
Daily Fama-French factor returns from Kenneth French's data library at Dartmouth (stage ff_factors, weekly: two zips,
the whole history each run, upserted on the key). Datasets: 'F-F_Research_Data_5_Factors_2x3_daily' (Mkt-RF, SMB,
HML, RMW, CMA, RF; 1963-07-01 onward) and 'F-F_Momentum_Factor_daily' (Mom; 1926-11-03 onward). Built by French from
CRSP, so the newest date lags ~2 months (crsp_vintage says which CRSP month); French revises history with each
vintage. Bronze: as received, typed only, long form. Grain: one row per (dataset, factor, trade_date). Values are
percent per day; French marks missing values -99.99 or -999 (kept here, rejected in silver). Silver maps factor
names to short keys (mkt_rf, smb, hml, rmw, cma, rf, mom). Read gold factor_returns_daily (one row per session,
fractions), never this table.

- dataset: Key part. The CSV inside French's zip, without .csv: 'F-F_Research_Data_5_Factors_2x3_daily' or
  'F-F_Momentum_Factor_daily'.
- factor: Key part. French's column name: 'Mkt-RF', 'SMB', 'HML', 'RMW', 'CMA', 'RF' or 'Mom' (silver: lower case,
  '-' -> '_').
- trade_date: Key part. Session DATE of the return (CRSP trading days; equal to lake.trading_calendar from 1986).
- return_pct: Daily return in PERCENT as published (-0.67 = -0.67 %), 2 decimals. RF is the daily T-bill rate.
  -99.99 / -999 = missing.
- crsp_vintage: CRSP database month the file was built from ('YYYYMM', e.g. '202609'), from the file's first line;
  NULL when the line is absent.
- retrieved_at: @LOAD
