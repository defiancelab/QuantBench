"""Rehearse transport, accounting and grading with offline references, never live models.

This runs from the operator checkout only. Nothing in this script enters the runtime
package. Controls are identified as controls in both the journal and the report.
"""

from __future__ import annotations

import argparse
from dataclasses import replace
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from defiance_quant_bench.common import (
    canonical,
    fingerprint,
    read,
    require,
    save,
    strict,
)
from defiance_quant_bench.reporting import grade_saved_run, rescore_run
from defiance_quant_bench.runner import ScriptedAdapter
from defiance_quant_bench.runs import RunStore, run_benchmark_with_adapter, select_cases
from defiance_quant_bench.spend import api_config
from private_grader import (
    PARSING_KEYS,
    build_broken_control_adapter,
    build_broken_parsing_batch_adapter,
    build_gold_adapter,
    build_gold_parsing_batch_adapter,
)
from scripts.paired_comparison import compare

SNAP = Path(__file__).resolve().parents[1] / "snapshots" / "ed1_verified"


def exercise(dest, *, positive):
    cases, batches = select_cases(preset="all")
    model = "control-positive" if positive else "control-negative"
    research = build_gold_adapter if positive else build_broken_control_adapter
    replies = iter(
        [research(c) for c in cases]
        + [
            build_gold_parsing_batch_adapter(
                [PARSING_KEYS[item.case_id] for item in batch.items]
            )
            if positive
            else build_broken_parsing_batch_adapter()
            for batch in batches
        ]
    )
    active = None

    def respond(messages, tools):
        nonlocal active
        # A new conversation starts with its state and first user request.
        # A parsing batch has one message and no tools. Later turns retain history.
        if len(messages) == 1 or (
            len(messages) == 2
            and messages[-1]["role"] == "user"
            and strict(messages[-1]["content"]).get("turn") == 1
        ):
            active = next(replies)
        reply = active._handler(messages, tools)
        return replace(reply, served_model=model, cost_usd=0.0, cost_reported=True)

    adapter = ScriptedAdapter(model, respond)
    adapter.base_url = "https://controller.invalid"
    store = RunStore(dest / model)
    store.init_run(
        run_id=model,
        backend="api",
        model=model,
        effort=adapter.effort,
        preset="all",
        snapshot_dir=SNAP,
        research_ids=[c.case_id for c in cases],
        parsing_batch_ids=[b.batch_id for b in batches],
        provider_name="offline-control",
        api_config=api_config(adapter, 1, 0.01),
    )
    run = dict(
        store=store,
        adapter=adapter,
        snapshot_dir=SNAP,
        research_cases=cases,
        parsing_batches=batches,
        max_cost_usd=1,
        max_call_usd=0.01,
    )
    first = run_benchmark_with_adapter(**run)
    require(
        next(replies, None) is None
        and first["accounted_usd"] == 0
        and not first["stopped_at_cost_cap"],
        "Incomplete offline trial",
    )
    resumed = run_benchmark_with_adapter(**run)
    require(
        resumed["research_completed_now"]
        == resumed["parsing_batches_completed_now"]
        == 0
        and first["calls"] == resumed["calls"],
        "Resume repeated a request",
    )
    primary = grade_saved_run(store.root, fast=False)["scorecard"]
    locked = fingerprint(read(store.root / "verdicts.json"))
    alternate = rescore_run(store.root, performance_weight=0.4)["scorecard"]
    results = read(store.root / "verdicts.json")
    require(
        fingerprint(results) == locked
        and primary == read(store.root / "scorecard.json"),
        "Reweighting changed a saved result",
    )
    passed = sum(r["verified_success"] for r in results["research"])
    locked_count = sum(
        entry["decisions"]
        for r in results["research"]
        for entry in r["lock_stream_audits"]
    )
    require(
        primary["complete_panel"] and passed == (71 if positive else 0),
        "Unexpected control verdicts",
    )
    if positive:
        require(
            primary["n_objectives_executed"] == 40
            and primary["parsing_mean"] == 100
            and locked_count == 36818,
            "Incomplete reference replay",
        )
    else:
        require(
            primary["panel_score"] == alternate["panel_score"] == 0,
            "Negative control received credit",
        )
    return dict(
        calls=first["calls"],
        verified_research=passed,
        decisions=locked_count,
        score=primary["panel_score"],
        score_at_40pct=alternate["panel_score"],
    )


def check(dest):
    dest.mkdir(mode=0o700, parents=True, exist_ok=False)
    report = {"type": "offline controls only", "accounted_usd": 0}
    for positive in (False, True):
        label = "positive" if positive else "negative"
        print(f"Replaying {label} controls", file=sys.stderr, flush=True)
        report[label] = exercise(dest, positive=positive)
    pair = compare(dest / "control-negative", dest / "control-positive")
    require(
        pair["candidate_minus_reference"] == report["positive"]["score"],
        "Control difference mismatch",
    )
    save(dest / "paired.json", pair)
    save(dest / "checks.json", report)
    return report


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument(
        "dest", type=Path, help="New operator-only directory, such as runs/controls-1"
    )
    print(canonical(check(cli.parse_args().dest)))
