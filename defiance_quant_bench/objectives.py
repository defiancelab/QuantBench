"""Declared scoring profiles. No tuning on evaluated agents or return signs.

The denominator, reference and direction are fixed before a run. The same signed
metric is used for a profitable long, a profitable short or a profitable hedge.
A correct sizing task is not a contest to beat a larger dollar P&L.
"""

from __future__ import annotations

import math

from .common import require

WEIGHT = 0.45
VERSION = "objective-1"

# Visible mandates determine the reference. No choice by the contestant.
HOLD = {"CP-01", "CP-11", "SP-03", "SP-04", "CE-07", "FX-01", "CM-01", "CM-06", "CE-03"}
SPECIFIC = {
    "CE-01": {"eq20_QQQ.csv": 1.0},
    "CE-06": {"eq20_SPY.csv": 1.0},
    "CE-09": {"eq20_SPY.csv": 0.6, "eq20_TLT.csv": 0.4},
    "CE-10": {"eq20_SPY.csv": 1.0},
}
STRESS = {
    "CP-10": "stress_slip_2x_return_pct",
    "CP-12": "stress_slip_2x_return_pct",
    "SP-09": "stress_slip_2x_return_pct",
    "SC-01": "stress_fee_2x_return_pct",
}
# Values are relative weights within the outcome component only. Each
# standardized comparison is bounded. 50 = tie on a metric, not a pass.
PROFILES = {
    "growth": {
        "excess_return": 45,
        "risk_adjusted": 20,
        "stress_excess": 20,
        "shallower_drawdown": 15,
    },
    "defense": {
        "shallower_drawdown": 50,
        "risk_adjusted": 20,
        "excess_return": 15,
        "stress_excess": 15,
    },
    "risk_adjusted": {
        "risk_adjusted": 50,
        "shallower_drawdown": 20,
        "excess_return": 15,
        "stress_excess": 15,
    },
    "hedged": {
        "excess_return": 30,
        "risk_adjusted": 20,
        "low_beta": 35,
        "stress_excess": 15,
    },
    "net_edge": {
        "excess_return": 40,
        "risk_adjusted": 25,
        "stress_excess": 20,
        "shallower_drawdown": 15,
    },
    "friction": {
        "stress_excess": 45,
        "excess_return": 25,
        "risk_adjusted": 20,
        "shallower_drawdown": 10,
    },
    "edit": {"excess_return": 65, "shallower_drawdown": 35},
    "maker": {
        "net_edge_bp": 40,
        "net_gain": 25,
        "shallower_drawdown": 20,
        "inventory_relief": 15,
    },
}


def comparator(case_id, universe):
    if case_id in SPECIFIC:
        return SPECIFIC[case_id].copy()
    if case_id in HOLD and universe:
        return {s: 1 / len(universe) for s in sorted(universe)}
    return {}


def profile(cid):
    if cid == "FX-02":
        return "risk_sizing"
    if cid == "CP-03":
        return "maker"
    if cid in ("SP-02", "SC-02", "PM-X1"):
        return "edit"
    if cid in ("CM-01", "CE-07", "CM-06"):
        return "defense"
    if cid == "CE-06":
        return "risk_adjusted"
    if cid == "CE-01":
        return "hedged"
    if cid in STRESS or cid in {"FX-06", "CP-01"}:
        return "friction"
    if cid in HOLD or cid in SPECIFIC:
        return "growth"
    return "net_edge"


def _scaled(difference, scale):
    return 50 * (1 + math.tanh(difference / scale))


def result_credit(cid, candidate, base):
    kind = profile(cid)
    if kind == "risk_sizing":
        expected = {"perp_xyz_EUR.csv": 5000.0, "perp_xyz_JPY.csv": 5000.0}
        observed = candidate["notional_per_leg_usd"]
        exact = observed == expected and candidate["closed_trades"] > 0
        return {
            "objective": kind,
            "version": VERSION,
            "score": 100.0 if exact else 0.0,
            "notional_per_leg_usd": observed,
            "risk_per_leg_before_costs": 50.0,
            "exact": exact,
        }
    weights = PROFILES[kind]
    terms = {}

    def metric(key, margin, scale, unit):
        if key in weights:
            require(
                math.isfinite(margin) and math.isfinite(scale) and scale > 0,
                "Invalid objective term",
            )
            terms[key] = dict(
                margin=margin,
                unit=unit,
                scale=scale,
                credit=round(_scaled(margin, scale), 6),
                weight=weights[key],
            )

    ret = candidate["return_pct"]
    dd = candidate["max_drawdown_pct"]
    upper = base["return_pct"]
    base_dd = base["max_drawdown_pct"]
    # The scale uses only the exogenous comparator and the interval length.
    # Even if a challenger blows up or avoids risk this yardstick stays fixed.
    if kind == "maker":
        # Includes the terminal inventory mark. Never equate notional with profit.
        filled = candidate["filled_usd"]
        participation = min(1.0, filled / max(1.0, base["filled_usd"]))
        target_net = base["net_pnl_usd"]
        net = candidate["net_pnl_usd"]
        baseline_edge = 10000 * target_net / max(1.0, base["filled_usd"])
        edge = 10000 * net / max(1.0, filled)
        metric("net_edge_bp", edge - baseline_edge, 1.0, "bp of filled notional")
        metric(
            "net_gain", net - target_net, max(1.0, base["filled_usd"] * 0.0001), "USD"
        )
        metric(
            "inventory_relief",
            base["peak_inventory_usd"] - candidate["peak_inventory_usd"],
            base["terms"]["inventory"] * 0.5,
            "USD",
        )
        metric(
            "shallower_drawdown", base_dd - dd, max(0.01, base_dd), "percentage points"
        )
    else:
        span = base.get("elapsed_days", 30)
        scale = max(0.5, 3.0 * math.sqrt(span / 30), base_dd * 0.5)
        metric("excess_return", ret - upper, scale, "percentage points")
        metric("shallower_drawdown", base_dd - dd, scale, "percentage points")
        if kind == "edit":
            participation = min(
                1.0, candidate["closed_trades"] / max(1.0, 0.25 * base["closed_trades"])
            )
        else:
            metric(
                "risk_adjusted",
                candidate["sharpe"] - base["sharpe"],
                1.5,
                "annual Sharpe",
            )
            metric(
                "stress_excess",
                candidate[STRESS.get(cid, "stress_2x_return_pct")] - upper,
                scale,
                "percentage points",
            )
            if kind == "hedged":
                metric(
                    "low_beta",
                    0.15
                    - abs(
                        candidate["benchmark_beta"]
                        if candidate["benchmark_beta"] is not None
                        else 10
                    ),
                    0.15,
                    "absolute beta below 0.15",
                )
            # One dust trade or a tiny constant bankroll cannot collect full
            # downside-protection or Sharpe credit from sitting out a crash.
            participation = min(
                1.0, candidate["turnover"] / 0.2, candidate["max_gross"] / 0.1
            )
    require(
        set(terms) == set(weights) and sum(weights.values()) == 100,
        "Incomplete objective profile",
    )
    if (
        candidate.get("insolvent")
        or candidate["final_equity"] <= 0
        or candidate.get("unliquidated")
    ):
        participation = 0.0
    score = round(
        participation * sum(t["weight"] * t["credit"] for t in terms.values()) / 100, 4
    )
    return {
        "objective": kind,
        "version": VERSION,
        "terms": terms,
        "participation": round(participation, 6),
        "score": score,
    }


def blend(process, performance, weight=WEIGHT):
    require(
        type(weight) in (int, float) and 0 <= weight <= 1,
        "Performance weight must be in [0,1]",
    )
    if performance is None:
        return process
    require(0 <= performance <= 100 and 0 <= process <= 100, "Invalid points")
    return round((1 - weight) * process + weight * performance, 4)
