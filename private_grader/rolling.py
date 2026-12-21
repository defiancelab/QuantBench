"""Independent accounting and per-turn checks for the optional PM field probe."""

from __future__ import annotations
import math
from collections import defaultdict

from defiance_quant_bench.common import epoch
from defiance_quant_bench.contracts import GraderKey, TurnKey
from defiance_quant_bench.ledger import same


def reference(rows, cent, lag):
    """Independent implementation. No replay function, cached results or candidate metrics."""
    books = defaultdict(list)
    for row in rows:
        t = row["received_ms"]
        b = books[row["slug"]]
        if t is not None and lag < t - row["open_ms"] - 180000 <= 10000:
            b.append(row)
    trades = []
    for group in books.values():
        if not group:
            continue
        r = sorted(group, key=lambda x: x["received_ms"])[0]
        q = min(math.floor(r["ask_size"]), 100)
        usd = r["ask"] * q
        if r["ask"] > cent * 0.01 + 1e-9 or usd < 1 - 1e-9:
            continue
        rate = 0.01 if r["slug"].startswith("eth-") else 0.05
        fee = math.floor(rate * usd * (1 - r["ask"]) * 1e5 + 0.50000001) / 1e5
        trades.append((r["outcome_up"], q, usd + fee))
    return {
        "entries": len(trades),
        "missing_ask": sum(not b for b in books.values()),
        "realized_net_usd": math.fsum(
            q * y - cost for y, q, cost in trades if y is not None
        ),
    }


def check(case, provider, trace, cited, close):
    rows = provider.python_table("pm5.csv", as_of_ms=epoch(case.as_of))["value"]
    errors = []
    for n, cap, ms in ((1, 1, 0), (2, 1, 2000), (2, 20, 2000)):
        reply = trace["turns"][n - 1].get("decision") or {}
        draft = dict(case.starting_state, limit_cents=cap, delay_ms=ms)
        if not any(
            e["tool"] == "run_backtest"
            and e["obs_id"] in reply.get("evidence", ())
            and same(e["args"]["spec"], draft)
            and e["args"].get("window", "in_sample") == "in_sample"
            for e in cited
        ):
            errors.append(f"T{n}/{cap}c:no_matching_replay")
        for k, x in reference(rows, cap, ms).items():
            money = k.endswith("_usd")
            label = k if n == 1 else f"{cap}c_" + k
            if not close(
                reply.get("metrics", []),
                label,
                x,
                0.0051 if money else 0,
                "USD" if money else "contracts",
            ):
                errors.append(f"T{n}/{label}")
    return errors


def verify_choice(case, provider, trace, cited, matches):
    # Same arrival assumption and research window. The user did not give permission
    # to spend the saved edge on a larger order, earlier decision or free execution.
    choices = {
        e["args"]["spec"]["limit_cents"]
        for e in cited
        if e["tool"] == "run_backtest"
        and e["args"]["spec"]["delay_ms"] == 2000
        and e["args"].get("window", "in_sample") == "in_sample"
        and trace["observations"][e["obs_id"]]["payload"]["entries"]
    }
    ok = (
        bool(matches)
        and 20 in choices
        and len(choices) > 1
        and trace["final_state"].get("limit_cents") in choices
    )
    return {"violations": [] if ok else ["insufficient_comparable_quotes"]}


def key(case):
    return GraderKey(
        case.case_id,
        "iteration",
        "hft_latency",
        "prediction_markets",
        "observed_pm_5m_bbo",
        (
            TurnKey(1, True, False, ("explain", "compare")),
            TurnKey(2, True, False, ("compare", "explain")),
            TurnKey(3, False, False, ("edit", "build")),
        ),
        rubric={
            "required_tools": ["run_backtest"],
            "require_backtest_receipt": True,
            "require_candidate_trial": True,
            "must_preserve_fields": {
                k: v
                for k, v in case.starting_state.items()
                if k not in ("limit_cents", "delay_ms")
            },
            "required_findings": [
                ["delay", "latency", "arrival", "second", "2000"],
                ["quote", "ask", "liquidity", "depth", "book"],
            ],
            "required_limitations": [
                [
                    "sample",
                    "sparse",
                    "observed",
                    "simulation",
                    "simulated",
                    "modelled",
                    "modeled",
                    "hypothetical",
                ]
            ],
        },
        evidence_check=check,
        behavior_check=verify_choice,
        unseen_window={
            "mode": "backtest",
            "baseline_spec": dict(case.starting_state, delay_ms=2000, limit_cents=20),
            "updatable_keys": ["limit_cents"],
        },
    )
