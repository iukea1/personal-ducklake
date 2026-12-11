"""slbt: stock-lake backtest toolkit (personal building blocks, reads the lake READ_ONLY).

- lake:          typed loaders (prices, 1M rate, dividends, option chains with spot, contract bars)
- greeks:        vectorized Black-Scholes put price/delta, IV bisection, pick_by_delta, Nautilus cross-check
- margin:        Reg-T rules (short option requirement, stock 50% initial / 30% maintenance, buying power, calls)
- metrics:       stats(equity) and an equal-weight buy & hold benchmark
- wheel:         daily-close short-put / hold-assigned engine (Params -> Result)
- nautilus_ext:  NautilusTrader 1.231 pieces: Reg-T margin model, slippage+fee model, interest/dividend module,
                 basket catalog writer
"""
