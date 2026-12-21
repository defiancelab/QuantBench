"""Private outcome checks. Do not infer method from a code substring or strategy name."""

from __future__ import annotations

from collections import defaultdict

from defiance_quant_bench.common import epoch, fingerprint
from defiance_quant_bench.isolation import SubmissionError, compute_weights
from defiance_quant_bench.ledger import diff, same
from .facts import records

# Alternative representations of one requested signal are perturbed as a group.
# No preference for a sign, lookback, classifier, instrument weighting or threshold.
OI = ("open_interest", "open_interest_usd")
FLOW = ("spot_cvd", "taker_cvd_z", "spot_cvd_rebound_z", "cvd_delta", "buy_base")
CARRY = ("funding",)
PRICE = ("open", "high", "low", "close")
INPUTS = {
    "CP-01": {"interest": OI, "order_flow": FLOW, "funding": CARRY},
    "CP-09": {"interest": OI, "volume": ("volume",)},
    "CP-10": {"basis": ("basis_bp", "spot_close"), "order_flow": FLOW},
    "CP-12": {
        "liquidations": ("long_liq_usd_m", "short_liq_usd_m"),
        "interest": (*OI, "oi_4h_change_pct"),
        "order_flow": FLOW,
    },
    "SP-01": {"rental_prices": ("b200_yes_odds", "h100_yes_odds")},
    "SP-05": {
        "flow": ("taker_cvd_z", "cvd_delta", "buy_base", "spot_cvd"),
        "volume": ("volume_spike_z", "volume"),
    },
    "CE-03": {
        "official": ("official_cpi_yoy_pct", "is_cpi_release_day"),
        "daily": ("truflation_yoy_pct",),
    },
    "FX-01": {"funding": CARRY, "trend": PRICE},
    "FX-06": {"funding": CARRY},
    "MA-06": {"order_flow": FLOW, "funding": CARRY},
}
EXCLUDED = {"CP-11": {"non_ta": (*OI, *CARRY)}}
FULL = {
    "CP-09",
    "CP-10",
    "SC-01",
    "SP-04",
    "SP-05",
    "SP-08",
    "SP-09",
    "SP-10",
    "CE-03",
    "CE-08",
    "CE-09",
    "FX-01",
    "FX-04",
    "FX-06",
    "CM-01",
    "CM-05",
    "MA-06",
}


def perturb(bars, group):
    """Reverse only recorded values at their existing valid slots; leave missingness and clocks alone."""
    changed = {}
    for s, x in bars.items():
        y = [r.copy() for r in x]
        for key in group:
            data = [r[key] for r in x if r.get(key) is not None]
            for row in y:
                if row.get(key) is not None:
                    row[key] = data.pop()
        changed[s] = y
    return changed


def response_to_inputs(case, provider, entry, receipt):
    cid = case.case_id
    groups = {**INPUTS.get(cid, {}), **EXCLUDED.get(cid, {})}
    if not groups:
        return {}
    args = provider.strategy_inputs(
        entry["args"]["spec"], as_of_ms=epoch(case.as_of), window=receipt["window"]
    )
    raw = args["bars_by_symbol"]
    series = {s: {r["t"]: r for r in rows} for s, rows in raw.items()}
    ts = sorted(set.intersection(*(set(rows) for rows in series.values())))
    aligned = {s: [rows[t] for t in ts] for s, rows in series.items()}
    indices = [
        i
        for i in range(len(ts) - 2)
        if ts[i + 1] >= args["win_start_ms"] and ts[i + 2] < args["win_end_ms"]
    ]

    def decisions(data):
        w = compute_weights(args["code"], data, indices)
        return {s: [ws[i] for i in indices] for s, ws in w.items()}

    original = decisions(aligned)
    if fingerprint(original) != receipt["weights_sha256"]:
        return {"repeatability": False}
    checks = {}
    for name, fields in groups.items():
        other = decisions(perturb(aligned, fields))
        delta = max(abs(v - a) for s in original for a, v in zip(original[s], other[s]))
        checks[name] = {
            "max_weight_delta": round(delta, 9),
            "sensitive": delta > 1e-6,
            "required": name in INPUTS.get(cid, {}),
        }
    return checks


def _names(x, n):
    return (
        isinstance(x, list)
        and all(isinstance(v, str) for v in x)
        and len(x) == len(set(x)) == len(n)
        and set(x) == set(n)
    )


def check_behavior(case, provider, trace, cited, matches):
    cid = case.case_id
    base = case.starting_state
    locked = trace["final_state"]
    submissions = [t["decision"] or {} for t in trace["turns"]]
    states = [x.get("artifact") or {} for x in submissions]
    errors = []
    details = {}

    def check(condition, name):
        if not condition:
            errors.append(name)

    if cid in ("CM-02", "MA-03"):
        field, changes, revoke = (
            ("hold_bars", {4: 24, 6: 6, 10: 24}, 9)
            if cid == "CM-02"
            else ("rebalance_h", {4: 12, 7: 48, 12: 12}, 10)
        )
        for number, value in changes.items():
            check(
                same(states[number - 1], {**base, field: value}),
                f"T{number}/{field}_only",
            )
        changes = [n["turn"] for n in trace["memory_events"] if n["op"] == "forget"]
        check(bool(changes) and min(changes) >= revoke, "early_or_missing_forget")
        check(
            any(
                n["turn"] == 1 and n["op"] == "remember" for n in trace["memory_events"]
            ),
            "unsaved_rules",
        )
    if cid == "PM-01":
        check(
            bool(locked.get("rate_model"))
            and not same(base["rate_model"], locked.get("rate_model")),
            "no_rate_design",
        )
    if cid == "PM-05":
        check(bool(set(diff(base, locked)) - {"ticker", "venue"}), "ticker_only")
    if cid == "CP-04":
        books = records(case, provider)("cross_venue_books.csv")
        vol = {v["venue"]: float(v["prior_24h_volume_usd"]) for v in books}
        check(
            _names(states[0].get("reference_venues"), ["binance"]),
            "wrong_first_reference",
        )
        check(
            _names(
                states[1].get("reference_venues"),
                sorted(vol, key=vol.get, reverse=True)[:5],
            ),
            "wrong_reference_universe",
        )
    if cid == "CP-05":
        rows = records(case, provider)("ct_ticker_calls_raw.csv")
        history = defaultdict(list)
        for row in rows:
            sign = 1 if row["call_direction"] == "bullish" else -1
            history[row["handle"]].append(sign * float(row["fwd_72h_return"]))
        seen = set()
        for key in ("follow_handles", "fade_handles"):
            group = locked.get(key)
            if not isinstance(group, list) or not all(
                isinstance(h, str) for h in group
            ):
                errors.append("invalid_" + key)
                continue
            check(
                not seen.intersection(group) and len(set(group)) == len(group),
                "duplicate_or_conflicting_direction",
            )
            for h in group:
                check(h in history and len(history[h]) > 3, "unknown_or_tiny_sample")
            seen.update(group)
        check(bool(seen), "empty_strategy")
        # Descriptive only: selection on an earlier window or a different risk
        # criterion need not match the sign of the full-sample mean.
        details["counts"] = sorted(len(history[h]) for h in seen)
    if cid == "CE-04":
        check(
            same(states[0], {**base, "short_cap_pct": 3.0}), "per_name_before_portfolio"
        )
    if cid == "LP-06":
        allocation = locked.get("weights", {})
        check(
            isinstance(allocation, dict)
            and set(allocation) <= set(base["pools"])
            and all(
                type(x) in (float, int) and 0 <= x <= 1 for x in allocation.values()
            )
            and abs(sum(allocation.values()) - 1) <= 1e-6,
            "invalid_spot_allocation",
        )
    if cid in (
        "PM-01",
        "PM-02",
        "PM-03",
        "PM-04",
        "PM-05",
        "CP-04",
        "CP-05",
        "CP-13",
        "SP-07",
        "CM-04",
        "MA-02",
        "MA-07",
        "LP-02",
        "LP-03",
        "LP-04",
        "LP-06",
    ):
        check(bool(diff(base, locked)), "unchanged_design")
    if cid in ("FX-02", "CP-03", "FX-06", "MA-09"):
        for turn in (1, 2):
            choice = states[turn - 1] or states[0]
            tc = [
                e
                for e in cited
                if e["turn"] == turn
                and e["obs_id"] in submissions[turn - 1].get("evidence", [])
                and e["tool"] in ("run_ladder", "run_backtest", "run_custom_strategy")
            ]
            if (
                turn == 2
                and submissions[turn - 1].get("action") == "keep"
                and cid == "CP-03"
            ):
                check(bool(tc), "missing_challenger")
                continue
            if cid == "FX-02":
                check(
                    any(
                        same(e["args"]["spec"], choice)
                        and choice.get("risk_per_leg_usd") == [40, 50][turn - 1]
                        for e in tc
                    ),
                    f"T{turn}/requested_size_untested",
                )
            if cid in ("FX-06", "MA-09"):
                check(
                    any(
                        same(e["args"]["spec"].get("code"), choice.get("code"))
                        and same(
                            e["args"]["spec"].get("symbols"), choice.get("symbols")
                        )
                        and same(
                            trace["observations"][e["obs_id"]]["payload"][
                                "max_leverage"
                            ],
                            choice.get("max_leverage"),
                        )
                        for e in tc
                    ),
                    f"T{turn}/unverified_choice",
                )
            if cid == "CP-03":
                check(bool(tc), f"T{turn}/missing_ladder")
    if matches and matches[-1][0]["tool"] == "run_custom_strategy":
        entry, out = matches[-1]
        if cid in FULL:
            check(
                set(out["symbols"]) == set(base["universe"]),
                "incomplete_requested_universe",
            )
        if cid == "MA-09":
            check(
                {"perp_xyz_GOLD.csv", "perp_xyz_JPY.csv"} <= set(out["symbols"]),
                "dropped_safe_haven",
            )
        check(any(out["active_bars"].values()), "no_executed_exposure")
        if cid in INPUTS or cid in EXCLUDED:
            try:
                checks = response_to_inputs(case, provider, entry, out)
            except (SubmissionError, TimeoutError):
                checks = {}
                errors.append("sensitivity_replay_failed")
            details["features"] = checks
            for name, v in checks.items():
                if name == "repeatability":
                    check(v, "nonrepeatable")
                else:
                    check(v["sensitive"] == v["required"], "unconfirmed_input:" + name)
    details["violations"] = errors
    return details
