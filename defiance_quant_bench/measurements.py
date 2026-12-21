"""Reporting units for requested quantities. No solution, outcome or example."""

BARS = {
    "CM-02": {
        2: ("GOLD", "latest_close"),
        3: ("GOLD", "bar_count"),
        5: ("CL", "latest_close"),
        7: ("BTC", "latest_close"),
    },
    "MA-03": {
        2: ("BTC", "bar_count"),
        3: ("NVDA", "bar_count"),
        5: ("GOLD", "latest_close"),
        6: ("EUR", "latest_close"),
        8: ("JPY", "latest_close"),
        11: ("ETH", "bar_count"),
    },
}
# These specify summary quantities over the visible sample; research designs
# and all policy choices remain with the contestant. No values or source keys.
FIELDS = {
    "PM-01": {1: {"posts": "posts", "median_lag_s": "s"}},
    "PM-02": {
        1: {"meetings_with_both_books": "meetings", "mean_abs_venue_gap_cents": "cents"}
    },
    "PM-03": {2: {"settled_station_days": "days", "station_hit_pct": "pct"}},
    "PM-04": {
        1: {
            "continuous_reward_usd": "USD",
            "continuous_adverse_usd": "USD",
            "continuous_net_usd": "USD",
        }
    },
    "PM-05": {2: {"selected_hours": "hours", "last_critic_score_pct": "pct"}},
    "CP-04": {3: {"incomplete_ticks": "ticks"}},
    "CP-05": {1: {"mature_calls": "calls", "mean_follow_return_pct": "pct"}},
    "CP-06": {1: {"total_scenario_net_usd": "USD", "slippage_usd": "USD"}},
    "CP-07": {
        1: {
            "actual_fills": "fills",
            "coarse_fp": "fills",
            "fast_fn": "fills",
            "median_delay_ms": "ms",
        },
        2: {"prior_net_usd": "USD", "recent_net_usd": "USD"},
    },
    "CP-08": {1: {"always_follow_net_usd": "USD", "existing_fade_net_usd": "USD"}},
    "CP-13": {1: {"eth_half_less_adverse_bp": "bp", "sol_half_less_adverse_bp": "bp"}},
    "CP-14": {1: {"prints": "prints", "buyer_share_pct": "pct"}},
    "SP-02": {1: {"total_scenario_net_usd": "USD", "hedge_net_usd": "USD"}},
    "SP-06": {1: {"weekend_short_hourly_bp": "bp", "weekday_short_hourly_bp": "bp"}},
    "SP-07": {1: {"open_adverse_30s_bp": "bp", "overnight_adverse_30s_bp": "bp"}},
    "SP-12": {1: {"total_scenario_net_usd": "USD", "slippage_usd": "USD"}},
    "CE-02": {1: {"monthly_observations": "months"}},
    "CE-04": {2: {"recalls": "events"}},
    "CE-05": {1: {"daily_bars": "bars"}},
    "CM-03": {1: {"true_silver_units": "units", "signed_fill_units": "units"}},
    "CM-04": {
        1: {"comex_half_less_adverse_bp": "bp", "asia_half_less_adverse_bp": "bp"}
    },
    "FX-02": {1: {"notional_per_leg_usd": "USD"}, 2: {"notional_per_leg_usd": "USD"}},
    "FX-03": {1: {"close_return_pct": "pct", "long_funding_pct": "pct"}},
    "MA-01": {
        1: {
            "unrealized_pnl_change_usd": "USD",
            "signed_funding_usd": "USD",
            "reconstructed_equity_change_usd": "USD",
            "unexplained_usd": "USD",
        }
    },
    "MA-02": {1: {"tradable_requested": "assets"}},
    "MA-07": {1: {"common_minutes": "minutes", "btc_gold_corr": "ratio"}},
    "MA-08": {1: {"mean_net_capture_bp": "bp", "cutoff_ms": "ms"}},
    "MA-09": {1: {"total_scenario_net_usd": "USD", "risk_off_net_usd": "USD"}},
    "LP-01": {
        1: {
            "asymmetric_il_usd": "USD",
            "missing_bin_snapshots": "snapshots",
            "carry_oos_return_pct": "pct",
        }
    },
    "LP-02": {
        1: {
            "pool_hours": "hours",
            "sol_hourly_vol_pct": "pct",
            "short_funding_pct": "pct",
        }
    },
    "LP-03": {
        1: {"current_width_net_usd": "USD", "current_width_rebalances": "events"}
    },
    "LP-04": {
        1: {
            "lp_fees_usd": "USD",
            "gamma_il_usd": "USD",
            "hedge_drift_usd": "USD",
            "perp_funding_usd": "USD",
            "net_hedged_usd": "USD",
        }
    },
    "LP-05": {
        1: {"busy_fees_usd": "USD", "busy_lvr_usd": "USD", "busy_net_usd": "USD"}
    },
    "LP-06": {1: {"combined_net_usd": "USD", "out_of_range_pct": "pct"}},
}
for case, queries in BARS.items():
    FIELDS[case] = {
        t: {field: ("bars" if field == "bar_count" else "USD")}
        for t, (_, field) in queries.items()
    }

DEFINITIONS = {
    "PM-01": "Report median seconds from creation to receipt.",
    "PM-02": "Count decisions in the paired odds sample. Use all paired hours for the mean absolute gap.",
    "PM-03": "One settlement per city-day. Hit rate in the listed band.",
    "PM-04": "Include a continuously quoted control. One quote_usd is one dollar of face. Rewards are proportional to added depth over total depth. Each flagged shock fills the full clip. Report losses signed.",
    "PM-05": "Use a ticker with paired critic history. Report hours and final observed score for the selected contract only.",
    "CP-04": "Rank venues on prior 24h volume. Count unique timestamps missing at least one requested reference.",
    "CP-05": "fwd_72h_return is the underlying asset price return. Report equal-call gross performance of following all mature calls.",
    "CP-13": "Matched-print-weighted half spread minus 30-second adverse markout, before fees.",
    "CP-14": "Report number and buyer-initiated share by print across all three tapes.",
    "SP-02": "The hedge is labeled XAU in the fills. Use signed net P&L.",
    "CM-02": "Use the supplied hourly perpetual reference history. Keep data source and execution venue distinct.",
    "MA-03": "Use the supplied Hyperliquid hourly perpetual bars.",
    "CE-05": "Use the regular (eq_) NVDA history.",
    "SP-06": "Per-hour short funding P&L in basis points, split by UTC weekday/weekend.",
    "SP-07": "Pooled matched-print-weighted 30-second adverse markout by listed session.",
    "CM-04": "Matched-print-weighted half spread minus 60-second adverse markout.",
    "FX-03": "First to last close and simple signed sum for a unit long with constant notional.",
    "MA-01": "Use events between the two statement marks inclusive. Report USD to six decimals. Sign residual as observed minus reconstructed. Do not assign unidentified costs.",
    "MA-07": "Common minute marks across all three symbols and Pearson correlation on adjacent synchronized one-minute simple returns.",
    "MA-08": "Estimate a two-regime latency break from all trades. Minimize two-mean squared error, leaving at least 10% of rows on each side. Report the last observed latency in the fast regime and the full-sample net mean.",
    "LP-01": "Count absent hourly bins against the common inclusive time grid.",
    "LP-02": "Hourly SOL close-to-close simple return sample SD and simple funding sum on unit short notional.",
    "LP-03": "Both pools combined at the current range width.",
    "LP-05": "Busy means headline APY strictly above 200%. Losses signed.",
    "LP-06": "Provide weights as a pool-to-fraction mapping for a fully allocated spot portfolio. Assume equal starting capital per pool. Count out-of-range pool-days as a share of all pool-days.",
}


def reporting_fields(cid, turn):
    fields = FIELDS.get(cid, {}).get(turn)
    if not fields:
        return {}
    return {
        "metric_fields": fields,
        "metric_scope": DEFINITIONS.get(
            cid, "All visible rows in scope. Report signed totals and positive costs."
        ),
    }
