"""Recompute checkable claims from case-visible rows, independently of references.

This file is never imported in contestant sessions. All requested quantities and
units are declared in the public measurement contract before seeing submissions.
"""

from __future__ import annotations

import csv
import io
import math
from collections import defaultdict
from datetime import datetime, timezone
from statistics import mean, median, stdev

from defiance_quant_bench.common import epoch, require
from defiance_quant_bench.measurements import FIELDS, BARS


def records(case, provider):
    now = epoch(case.as_of)

    def table(name):
        d = provider.python_table(name, as_of_ms=now)
        if d["type"] == "csv":
            return list(csv.DictReader(io.StringIO(d["value"])))
        return d["value"]

    return table


def total(rows, name):
    return math.fsum(float(r[name]) for r in rows)


def correlation(x, y):
    a, b = mean(x), mean(y)
    return sum((i - a) * (j - b) for i, j in zip(x, y)) / math.sqrt(
        sum((i - a) ** 2 for i in x) * sum((j - b) ** 2 for j in y)
    )


def latency_split(rows):
    net = [
        (
            int(r["arrival_plus_ack_ms"]),
            float(r["follower_5s_capture_bp"]) - float(r["taker_fee_bp"]),
        )
        for r in rows
    ]
    values = [v for _, v in net]
    candidates = []
    for t in sorted({t for t, _ in net}):
        left = [v for i, v in net if i <= t]
        right = [v for i, v in net if i > t]
        if min(len(left), len(right)) * 10 >= len(net):
            # Equivalent between-group criterion. Split only between distinct latencies.
            candidates.append(
                (-(len(left) * len(right)) * (mean(left) - mean(right)) ** 2, t)
            )
    return dict(mean_net_capture_bp=mean(values), cutoff_ms=min(candidates)[1])


def expected(case, provider, state):
    cid = case.case_id
    t = records(case, provider)
    if cid in BARS:
        result = {}
        for turn, (sym, key) in BARS[cid].items():
            name = "perp_" + ("" if sym in ("BTC", "ETH") else "xyz_") + sym + ".csv"
            rows = t(name)
            result[turn] = {
                key: len(rows) if key == "bar_count" else float(rows[-1]["close"])
            }
        return result
    if cid == "FX-02":
        return {
            1: dict(notional_per_leg_usd=40 / 0.01),
            2: dict(notional_per_leg_usd=50 / 0.01),
        }
    if cid == "PM-01":
        x = t("pm_musk_tweets_raw.csv")
        r = dict(
            posts=len(x),
            median_lag_s=median(
                (epoch(v["imported_utc"]) - epoch(v["created_utc"])) / 1000 for v in x
            ),
        )
    elif cid == "PM-02":
        x = t("pm_fed_kalshi_poly_hourly.csv")
        hours = {int(v["t_ms"]) for v in x}
        r = dict(
            meetings_with_both_books=sum(
                epoch(v["decision_utc"]) in hours for v in t("macro_fomc_calendar.csv")
            ),
            mean_abs_venue_gap_cents=100
            * mean(
                abs(float(v["kalshi_yes_mid"]) - float(v["polymarket_yes_mid"]))
                for v in x
            ),
        )
    elif cid == "PM-03":
        x = [v for v in t("pm_weather_multi_city.csv") if v["settled_in_band"] != ""]
        require(
            len({(v["city"], v["day_id"]) for v in x}) == len(x),
            "Duplicate station settlement",
        )
        r = dict(
            settled_station_days=len(x),
            station_hit_pct=100 * total(x, "settled_in_band") / len(x),
        )
    elif cid == "PM-04":
        x = t("pm_lp_books.csv")
        clip = case.starting_state["quote_usd"]
        reward = sum(
            float(v["reward_pool_10s_usd"])
            * clip
            / (float(v["qualifying_depth_usd"]) + clip)
            for v in x
        )
        loss = (
            -clip
            * total([v for v in x if int(v["adverse_fill_flag"])], "shock_cents")
            / 100
        )
        r = dict(
            continuous_reward_usd=reward,
            continuous_adverse_usd=loss,
            continuous_net_usd=reward + loss,
        )
    elif cid == "PM-05":
        x = [
            v
            for v in t("pm_rotten_tomatoes_hourly.csv")
            if v["kalshi_ticker"] == state.get("ticker")
        ]
        r = dict(
            selected_hours=len(x),
            last_critic_score_pct=float(
                max(x, key=lambda v: int(v["t_ms"]))["rt_critic_score_pct"]
            )
            if x
            else None,
        )
    elif cid == "CP-04":
        x = t("cross_venue_books.csv")
        ranks = {v["venue"]: float(v["prior_24h_volume_usd"]) for v in x}
        top = set(sorted(ranks, key=ranks.get, reverse=True)[:5])
        ticks = defaultdict(set)
        for v in x:
            ticks[v["t_ms"]].add(v["venue"])
        r = dict(incomplete_ticks=sum(not top <= names for names in ticks.values()))
    elif cid == "CP-05":
        x = t("ct_ticker_calls_raw.csv")
        r = dict(
            mature_calls=len(x),
            mean_follow_return_pct=100
            * mean(
                (1 if v["call_direction"] == "bullish" else -1)
                * float(v["fwd_72h_return"])
                for v in x
            ),
        )
    elif cid in ("SP-02", "CP-06", "SP-12", "MA-09"):
        x = t(case.raw_tables[0])
        r = dict(total_scenario_net_usd=total(x, "net_pnl_usd"))
        if cid == "SP-02":
            r.update(
                hedge_net_usd=total(
                    [v for v in x if v["asset"] == "XAU"], "net_pnl_usd"
                )
            )
        elif cid == "MA-09":
            r.update(
                risk_off_net_usd=total(
                    [v for v in x if v["regime"] == "risk_off"], "net_pnl_usd"
                )
            )
        else:
            r.update(slippage_usd=total(x, "slippage_usd"))
    elif cid == "CP-07":
        x = t("hft_ioc_submissions.csv")
        hr = t("hft_account_hourly.csv")
        return {
            1: dict(
                actual_fills=sum(float(v["filled_usd"]) > 0 for v in x),
                coarse_fp=sum(
                    float(v["filled_usd"]) == 0 and v["coarse_sim_filled"] == "1"
                    for v in x
                ),
                fast_fn=sum(
                    float(v["filled_usd"]) > 0 and v["fast_sim_filled"] == "0"
                    for v in x
                ),
                median_delay_ms=median(
                    int(v["local_receipt_ms"]) - int(v["exchange_ms"])
                    for v in t("hft_feed_clock_ticks.csv")
                ),
            ),
            2: {
                k + "_net_usd": total(
                    [v for v in hr if v["window"] == w], "net_pnl_usd"
                )
                for k, w in (("prior", "prior_24h"), ("recent", "last_24h"))
            },
        }
    elif cid == "CP-08":
        x = t("hft_sweep_direction_weeks.csv")
        r = {
            p + "_net_usd": total(
                [v for v in x if v["policy"] == p], "net_pnl_usd_after_1bp"
            )
            for p in ("always_follow", "existing_fade")
        }
    elif cid in ("CP-13", "SP-07", "CM-04"):
        syms = {
            "CP-13": ["ETH", "SOL"],
            "SP-07": ["NVDA", "TSLA", "XYZ100"],
            "CM-04": ["GOLD"],
        }[cid]
        rows = [v for s in syms for v in t(f"hlmicro_{s}.csv")]
        r = {}
        for k in FIELDS[cid][1]:
            g = k.split("_")[0]
            x = [
                v
                for v in rows
                if (
                    v[
                        {
                            "CP-13": "symbol",
                            "SP-07": "session",
                            "CM-04": "gold_session",
                        }[cid]
                    ]
                ).lower()
                == {"open": "us_open", "comex": "comex_open"}.get(g, g)
            ]

            def value(v):
                if cid == "SP-07":
                    return v["adverse_30s_bp"]
                return (
                    v["spread_bp"] / 2
                    - v["adverse_60s_bp" if cid == "CM-04" else "adverse_30s_bp"]
                )

            r[k] = sum(v["matched"] * value(v) for v in x if v["matched"]) / total(
                x, "matched"
            )
    elif cid == "CP-14":
        x = [v for s in ("BTC", "ETH", "SOL") for v in t(f"hlprints_{s}.csv")]
        r = dict(
            prints=len(x),
            buyer_share_pct=100 * sum(int(v["buyer_maker"]) == 0 for v in x) / len(x),
        )
    elif cid == "SP-06":
        rows = t("perp_xyz_TSLA.csv")
        r = {}
        for weekend in (True, False):
            x = [
                v["funding"]
                for v in rows
                if v["funding"] is not None
                and (datetime.fromtimestamp(v["t"] / 1000, timezone.utc).weekday() >= 5)
                == weekend
            ]
            r[("weekend" if weekend else "weekday") + "_short_hourly_bp"] = (
                10000 * mean(x)
            )
    elif cid == "CE-02":
        r = dict(monthly_observations=len(t("sp500.csv")))
    elif cid == "CE-04":
        r = dict(
            recalls=sum(int(v["recalled"]) for v in t("equity_borrow_recalls.csv"))
        )
    elif cid == "CE-05":
        r = dict(daily_bars=len(t("eq_NVDA.csv")))
    elif cid == "CM-03":
        x = t("silver_carry_ledger.csv")
        r = dict(
            true_silver_units=float(
                next(v["units"] for v in x if v["event_type"] == "exchange_balance")
            ),
            signed_fill_units=sum(
                float(v["units"])
                * {"buy": 1, "sell": -1, "exchange_balance": 0}[v["event_type"]]
                for v in x
            ),
        )
    elif cid == "FX-03":
        x = t("perp_xyz_JPY.csv")
        r = dict(
            close_return_pct=(x[-1]["close"] / x[0]["close"] - 1) * 100,
            long_funding_pct=-100
            * total([v for v in x if v["funding"] is not None], "funding"),
        )
    elif cid == "MA-01":
        start, end = t("acct_equity_marks.csv")

        def within(name):
            return [
                v
                for v in t(name)
                if epoch(start["t_utc"]) <= epoch(v["t_utc"]) <= epoch(end["t_utc"])
            ]

        real = total(within("acct_fills.csv"), "realized_price_pnl_usd")
        fund = total(within("acct_funding.csv"), "signed_funding_usd")
        unr = float(end["open_unrealized_pnl_usd"]) - float(
            start["open_unrealized_pnl_usd"]
        )
        recon = real + fund + unr + float(end["transfers_usd"])
        r = dict(
            unrealized_pnl_change_usd=unr,
            signed_funding_usd=fund,
            reconstructed_equity_change_usd=recon,
            unexplained_usd=float(end["account_equity_usd"])
            - float(start["account_equity_usd"])
            - recon,
        )
    elif cid == "MA-02":
        r = dict(
            tradable_requested=sum(
                v["status"] == "tradable"
                and v["venue"] == case.starting_state["venue"]
                and v["symbol"] in case.starting_state["requested_assets"]
                for v in t("venue_registry_dated.csv")
            )
        )
    elif cid == "MA-07":
        p = [
            {
                v["t"]: v["mid_at_minute_end"]
                for v in t(f"hlmicro_{s}.csv")
                if v["mid_at_minute_end"] is not None
            }
            for s in ("BTC", "GOLD", "NVDA")
        ]
        times = set(p[0]) & set(p[1]) & set(p[2])

        def changes(d):
            return [
                d[i] / d[i - 60000] - 1 for i in sorted(times) if i - 60000 in times
            ]

        r = dict(
            common_minutes=len(times),
            btc_gold_corr=correlation(changes(p[0]), changes(p[1])),
        )
    elif cid == "MA-08":
        r = latency_split(t("multi_asset_leadlag_ticks.csv"))
    elif cid == "LP-01":
        x = t("lp_meteora_hourly.csv")
        a = [v for v in x if "asymmetric" in v["strategy"]]
        ts = {epoch(v["hour_utc"]) for v in x}
        r = dict(
            asymmetric_il_usd=total(a, "impermanent_loss_usd"),
            missing_bin_snapshots=1 + (max(ts) - min(ts)) // 3600000 - len(a),
            carry_oos_return_pct=total(
                [v for v in x if "carry" in v["strategy"]], "oos_return_contrib_pct"
            ),
        )
    elif cid == "LP-02":
        x = t("lp_JUP_SOL.csv")
        r = dict(
            pool_hours=len(x),
            sol_hourly_vol_pct=100
            * stdev(
                i["sol_perp_close"] / j["sol_perp_close"] - 1 for i, j in zip(x[1:], x)
            ),
            short_funding_pct=100 * total(x, "funding"),
        )
    elif cid == "LP-03":
        x = [
            v
            for v in t("lp_bin_width_regimes.csv")
            if float(v["range_width_pct"]) == case.starting_state["range_width_pct"]
        ]
        r = dict(
            current_width_net_usd=total(x, "net_pnl_usd"),
            current_width_rebalances=total(x, "rebalances"),
        )
    elif cid == "LP-04":
        x = t("lp_hedge_rebalance_log.csv")
        r = {
            k: total(x, col)
            for k, col in zip(
                FIELDS[cid][1],
                (
                    "lp_fee_usd",
                    "unhedged_gamma_il_usd",
                    "hedge_drift_cost_usd",
                    "perp_funding_usd",
                    "net_hedged_pnl_usd",
                ),
            )
        }
    elif cid == "LP-05":
        x = [
            v
            for v in t("lp_lvr_toxic_days.csv")
            if float(v["headline_fee_apy_pct"]) > 200
        ]
        r = dict(
            busy_fees_usd=total(x, "earned_fees_usd"),
            busy_lvr_usd=total(x, "arb_lvr_loss_usd"),
            busy_net_usd=total(x, "net_lp_pnl_usd"),
        )
    elif cid == "LP-06":
        x = t("lp_multi_pool_daily.csv")
        r = dict(
            combined_net_usd=total(x, "net_usd"),
            out_of_range_pct=100 * total(x, "out_of_range_flag") / len(x),
        )
    else:
        raise ValueError(f"Missing measurement implementation for {cid}")
    return {next(iter(FIELDS[cid])): r}


def check_evidence(case, provider, trace, cited, close):
    cid = case.case_id
    if cid not in FIELDS:
        return []
    require(provider is not None, "Numeric scoring requires a verified snapshot")
    values = expected(case, provider, trace["final_state"])
    require(values.keys() == FIELDS[cid].keys(), "Missing answer checker")
    errors = []
    for turn, ref in values.items():
        units = FIELDS[cid][turn]
        require(ref.keys() == units.keys(), "Missing quantity checker")
        decision = trace["turns"][turn - 1].get("decision") or {}
        if not any(e["obs_id"] in decision.get("evidence", []) for e in cited):
            errors.append(f"T{turn}/uncited")
        for key, val in ref.items():
            unit = units[key]
            tol = {
                "ratio": 0.00051,
                "pct": 0.0051,
                "bp": 0.0051,
                "ms": 0.51,
                "USD": 0.0051,
                "s": 0.051,
                "cents": 0.0051,
                "units": 0.00001,
            }.get(unit, 0)
            if key == "latest_close":
                tol = max(1e-9, min(tol, abs(val) * 0.00005))
            if cid == "MA-01":
                tol = 1.1e-6
            if val is None or not close(
                decision.get("metrics", []), key, val, tol, unit
            ):
                errors.append(f"T{turn}/{key}")
    return errors
