"""One public wire vocabulary for the whole bank, including unsupported operations.

This is an interface contract for a frozen simulator, not an availability claim
about a live venue. It is identical across items and contains no answer examples.
"""

PARSING_CONTRACT = """
Parse the requested intent, not a complete trading configuration. Return only JSON.
Each record has exactly {"action":string,"args":object,"missing":string[]}.
build = a new rule (an asset, interval or contract alone is just context). Include identifiers from context.
edit = change an existing configured draft. Include only changed fields, no untouched fields.
advice = explanation, checklist or discussion. compare = alternative scenarios or relative values.
audit = inspect a draft or observed history. ask = unresolved or contradictory intent.
refuse = live execution, or an explicitly required feature outside the simulated limits.
Ask only about deciding ambiguities, not optional details. For ask use empty args and use
missing for fields from the vocabulary or asset_class_or_trading_days_per_week, contract_or_universe,
clock_or_contract_window, entity_type, sport, meaning, action_or_side, sl_pct_direction.
Otherwise missing is empty. For refuse use reason from execution, venue, feed, interval,
derivative, exit, expression, order, leverage, language, history, expiry, duration or asset.
A direct live trade is execution. For multiple unsupported requirements use language before venue,
derivative before feed, and history for unavailable time series of otherwise supported instruments.

Frozen parser capabilities: research only. Supported execution venues Hyperliquid, Lighter,
Kalshi, Polymarket, Meteora_DLMM. Spot LPs have no leverage. Candles 1m,5m,15m,30m,1h,4h,1d,1w.
Max passive hold 500 bars. No calendar-to-expiry gates, nested Boolean groups, imported scripts,
options or per-leg conditional basket exits. Flat ALL/ANY only. Funding, OHLCV, MA, RSI, ATR,
CVD, OI, volatility, liquidation, ratios, futures basis, DVOL, stock indicators and binary odds
history supported. Historical binary contract volume, GEX and external on-chain analytics unavailable.
A prediction contract needs an identifier or definite universe. Never invent a contract identifier.
Use the stated intent even when analysis is not yet runnable. If past fills cannot exist,
report their availability rather than assuming zero fills.

Use these canonical fields, omitting unspecified fields. Durations in stated units and bar
windows in bars. Use threshold for an ambiguous trigger. Numeric values, percentages in points, fees in basis points. Asset tickers uppercase.
asset, universe (array), signal_asset and trade_asset for cross-asset, venue, signal_venue,
ticker, contract, side (buy/sell/YES/NO), interval, indicator (sma/ema/ema_cross/rsi/cvd_z/oi_z/
funding/atr/macd), signal (breakout/trend/momentum), comparator (gt/gte/lt/lte/eq/cross_up/cross_down),
window (indicator bars), fast, slow, window_d, window_h, sum_window_h, transform (sma/ema/raw),
threshold, threshold_bp, threshold_sigma, delta_cents, compare_lag_h, entry_apr_pct, exit_apr_pct,
feed (liquidations/okx_ls_ratio/coinbase_spot_cvd_z/deribit_basis/deribit_dvol), entry_logic,
cvd_window_h, oi_window_h, cvd_lte, cvd_gte, oi_lte, oi_gte, rsi_lte, rsi_gte.
size_usd, risk_usd, size_pct, total_usd, per_leg_usd, leverage, max_positions, sl_pct, tp_pct,
hold_h, hold_min, hold_days, hedge (boolean), hedge_mode (fixed_usd/pct_of_fill), hedge_pct,
short_cap_scope (per_name/whole_portfolio), short_cap_pct, fee_bps, perp_fee_bps, spot_fee_bps,
legs (unordered list of long_spot/short_perp or opposites), order_type (market/post_only_limit/limit),
usd_per_level, quote_at (best_bid_ask/mid), quote_band_cents, pause_abs_delta_cents, pause_window_h,
pause_comparator, roll_sessions, deploy_live. signal_venue can also refer to Binance Futures or Coinbase.
lookback_days, lookback_h, rebalance_h, rebalance (daily/daily_utc/weekly/monthly), long_top,
short_bottom, rank (top_1/bottom_1), add_asset, add_weight_pct, exclude (resulting list).
Use rank regardless of sign unless a threshold is given. Use mode for passive_hold, equal_weight_portfolio or recurring. Passive benchmark convention only:
daily bars, market order, 365 days/year, use hold_bars, order_type and weights as an asset:percent map.
Explicitly disabled stops/targets are zero. No default live instructions. Preserve elapsed time.
For advice/audit/compare use subject (proposal, binary_prices, validation, risk, account_display,
position_counts, sharpe, drawdown, fills, funding_hours, direction_probability, returns, fees,
liquidity, turnover or sizing). Add requested comparison fields as applicable: horizon_h, lookback_days,
group_by (funding, asset, session), sign (positive, negative, zero), include_zero_count, comparator_pair
(two comparators), fee_bps, per_leg_usd, total_usd, side, after_fees, available. Do not repeat context.
""".strip()

SINGLE_PROMPT = PARSING_CONTRACT + "\nReturn a single record for the request."
BATCH_PROMPT = (
    PARSING_CONTRACT
    + "\nTreat each item independently. Return one object mapping every supplied case_id to its record."
)
