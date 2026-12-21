"""Public research interface. Never import grading keys here."""

from __future__ import annotations

from dataclasses import asdict
from .common import fingerprint
from .measurements import reporting_fields
from .evidence import case_origin, PINS

VERSION = "ed1-audit-3"
TOOLS_WITH_RECEIPTS = ("run_backtest", "run_custom_strategy", "run_ladder")
CUSTOM_FIELDS = (
    "code",
    "symbols",
    "fee_bps",
    "slip_bps",
    "max_leverage",
    "net_exposure_cap",
)


def context(case, turn):
    """Neutral serialization instructions only. Catalog discovery stays a task."""
    info = {
        "metrics": "Use [{key,value,unit}]. Report percentages in percentage points."
    }
    if case.case_id == "PM-X1":
        from .rolling_books import RULES

        info.update(replay_convention=RULES)
        if turn == 3:
            info["metric_fields"] = {"return_pct": "pct"}
        if turn == 1:
            info["metric_fields"] = {
                "entries": "contracts",
                "missing_ask": "contracts",
                "realized_net_usd": "USD",
            }
        if turn == 2:
            info["metric_fields"] = {
                str(cent) + "c_" + k: u
                for cent in (1, 20)
                for k, u in (
                    ("entries", "contracts"),
                    ("missing_ask", "contracts"),
                    ("realized_net_usd", "USD"),
                )
            }
    if case.raw_tables:
        info["data_notice"] = (
            "Scenario tables are simulated exercises. Market series have source-specific coverage in get_catalog."
        )
    info.update(reporting_fields(case.case_id, turn))
    return info


def trace_identity(case, provider, budget):
    return {
        "protocol": VERSION,
        "task_sha256": fingerprint(asdict(case)),
        "input_content_id": provider.manifest.get("content_id"),
        "input_pins_sha256": fingerprint(PINS),
        "data_kind": case_origin(case),
        "budget": asdict(budget),
    }


def state_id(state):
    return "st_" + fingerprint(state)[:12]


def observation_id(n, tool, args, payload):
    return (
        f"obs_{n:03d}_"
        + fingerprint({"tool": tool, "args": args, "payload": payload})[:16]
    )


def trace_digest(trace):
    return fingerprint({k: v for k, v in trace.items() if k != "trace_sha256"})
