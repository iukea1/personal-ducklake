"""Reg-T margin rules (USD, per position)."""
STOCK_INIT, STOCK_MAINT = 0.50, 0.30


def short_option(S, K, prem, kind='P'):
    """Requirement per short contract: 100 x (premium + max(20% S - OTM amount, 10% of K (put) or S (call)))."""
    if kind == 'P':
        return 100.0 * (prem + max(0.20 * S - max(S - K, 0.0), 0.10 * K))
    return 100.0 * (prem + max(0.20 * S - max(K - S, 0.0), 0.10 * S))


def buying_power(equity, option_margin, share_value, init=STOCK_INIT):
    """Equity left after option requirements and initial margin on held shares."""
    return equity - (option_margin + init * share_value)


def maintenance_call(equity, share_value, option_margin, maint=STOCK_MAINT, overshoot=1.10):
    """Dollars of shares to sell when equity < maint x shares + option margin (0 if compliant). Selling x lowers the
    requirement by maint x x, so sell (shortfall / maint) x overshoot, capped at the share value."""
    req = maint * share_value + option_margin
    if share_value > 0 and equity < req:
        return min(share_value, (req - equity) / maint * overshoot)
    return 0.0
