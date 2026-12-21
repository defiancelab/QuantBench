"""Paired stability checks on two complete, already graded API runs. Operator only."""

from __future__ import annotations

import argparse
from collections import defaultdict
from math import fsum
from pathlib import Path
from random import Random
from statistics import quantiles
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from defiance_quant_bench.common import canonical, require, save
from defiance_quant_bench.grader import rescore
from defiance_quant_bench.objectives import WEIGHT, blend
from defiance_quant_bench.reporting import _verified_verdicts
from defiance_quant_bench.runs import RunStore
from defiance_quant_bench.spend import Journal
from defiance_quant_bench.weights import MARKETS, SKILL_WEIGHTS

DRAWS, SEED = 10_000, 20261220


def load_run(path):
    store = RunStore(path)
    m = store.load_manifest()
    require(m["backend"] == "api", "Use controlled API runs only")
    v = _verified_verdicts(store, m)
    sc = rescore(v["research"], v["parsing"])
    require(sc["complete_panel"], "Both runs must cover the full panel")
    usage = Journal(store.root, m).summary()
    require(
        len(usage["reported_models"]) == 1
        and usage["reported_models"][0] not in ("", "unreported"),
        "Need a stable provider-reported model ID",
    )
    meta = {
        k: m[k]
        for k in ("run_id", "model", "effort", "provider", "git_sha", "manifest_sha256")
    }
    meta.update(usage, score=sc["panel_score"], verdicts_sha256=v["verdicts_sha256"])
    identity = {
        "panel_sha256": m["panel_sha256"],
        "grading_sha256": v["grading_sha256"],
        "environment": m["environment"],
        "temperature": m["api_config"]["temperature"],
    }
    rows = {}
    for record in v["research"]:
        cid = record["case_id"]
        rows[cid] = (
            record["skill"],
            record["market"],
            cid,
            blend(record["process_score"], record["performance_score"]),
        )
    for record in v["parsing"]:
        rows[record["case_id"]] = (
            "parsing",
            record["market"],
            record["batch_id"],
            record["score"],
        )
    require(len(rows) == len(v["research"]) + len(v["parsing"]), "Repeated question ID")
    return identity, meta, rows


def weighted(groups):
    if set(groups) != set(SKILL_WEIGHTS) or not all(groups.values()):
        return None
    return (
        fsum(w * fsum(groups[s]) / len(groups[s]) for s, w in SKILL_WEIGHTS.items())
        / 100
    )


def stability(left, right, *, draws=DRAWS):
    """Joint draws of whole matched families or equal-size parsing batches, within skill."""
    require(left.keys() == right.keys(), "Different questions")
    groups = defaultdict(list)
    blocks = defaultdict(lambda: defaultdict(list))
    markets = defaultdict(lambda: defaultdict(list))
    for cid in sorted(left):
        skill, market, block, x = left[cid]
        require(
            right[cid][:3] == (skill, market, block) and market in MARKETS,
            "Mismatched question metadata",
        )
        delta = right[cid][3] - x
        groups[skill].append(delta)
        blocks[skill][block].append(delta)
        markets[market][skill].append(delta)

    observed = weighted(groups)
    require(observed is not None, "Missing skill")
    means = {}
    by_skill = {}
    for skill, items in groups.items():
        units = list(blocks[skill].values())
        require(
            len(units) >= 2 and len({len(unit) for unit in units}) == 1,
            "Need equal-size independent units within each skill",
        )
        means[skill] = [fsum(unit) / len(unit) for unit in units]
        by_skill[skill] = {
            "items": len(items),
            "blocks": len(units),
            "mean_difference": round(fsum(items) / len(items), 4),
            "higher": sum(d > 0 for d in items),
            "same": items.count(0),
            "lower": sum(d < 0 for d in items),
        }
    rng = Random(SEED)
    samples = [
        weighted({s: rng.choices(ms, k=len(ms)) for s, ms in means.items()})
        for _ in range(draws)
    ]
    cuts = quantiles(samples, n=40, method="inclusive")
    excluded = {}
    for omitted in sorted(markets):
        remaining = defaultdict(list)
        for market, cells in markets.items():
            if market != omitted:
                for skill, items in cells.items():
                    remaining[skill].extend(items)
        estimate = weighted(remaining)
        excluded[omitted] = {
            "omitted_research": sum(
                len(v) for s, v in markets[omitted].items() if s != "parsing"
            ),
            "omitted_parsing": len(markets[omitted].get("parsing", [])),
            "difference": round(estimate, 4) if estimate is not None else None,
        }
    return {
        "candidate_minus_reference": round(observed, 4),
        "middle_95pct_resampled_points": [round(cuts[0], 4), round(cuts[-1], 4)],
        "by_skill": by_skill,
        "omit_one_market": excluded,
    }


def compare(reference, candidate):
    ident, a, left = load_run(reference)
    other, b, right = load_run(candidate)
    require(ident == other, "Different panels, environments, grading or temperature")
    require(a["run_id"] != b["run_id"], "Use two distinct runs")
    controls = a["provider"] == "offline-control"
    require(
        controls == (b["provider"] == "offline-control"),
        "Keep controls out of model comparisons",
    )
    result = stability(left, right)
    require(
        abs(result["candidate_minus_reference"] - (b["score"] - a["score"])) <= 0.00011,
        "Score discrepancy",
    )
    return {
        "method": "paired-panel-v1",
        "controls_only": controls,
        "draws": DRAWS,
        "seed": SEED,
        "weights": SKILL_WEIGHTS,
        "performance_weight": WEIGHT,
        "reference": a,
        "candidate": b,
        **ident,
        **result,
        "limits": "Sensitivity to these questions only. Shared market histories and model randomness limit inference. Repeat with independent runs and new data.",
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reference")
    parser.add_argument("candidate")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    report = compare(args.reference, args.candidate)
    if args.out:
        save(args.out, report)
    print(canonical(report))
