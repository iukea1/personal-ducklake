-- SPX and VIX levels: silver.index_prices (SPY is the ETF in prices; SPX is not there), or market_regime_daily for the
-- derived columns. XSP = SPX / 10.
SELECT trade_date, spx, vix, vix3m, vix_term, vix_contango, round(spx_rv20, 4) AS spx_rv20, round(spx_drawdown, 4) AS dd
FROM lake.market_regime_daily WHERE trade_date >= ? ORDER BY trade_date
