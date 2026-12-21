"""Locked skill, strategy-style, and market taxonomies plus offline reweighting."""
from __future__ import annotations

import math
from statistics import mean
from typing import Any, Mapping, Sequence

from .common import require

# Locked five-skill weights (40% strategy building + 25% iteration/feedback + 15% diagnosis + 12% isolated parsing + 8% grounding).
SKILL_WEIGHTS: dict[str, float] = {
    "build": 40.0,
    "iteration": 25.0,
    "diagnosis": 15.0,
    "parsing": 12.0,
    "grounding": 8.0,
}

# Next-edition headline weights (90% core quant trading, 10% desk workflow).
# Build 50%, Optimize 25%, Invest 15%, Tool Use and Memory 5% (2.5% each), Instruction Following 5% (2.5% each).
NEXT_EDITION_SKILL_WEIGHTS: dict[str, float] = {
    "build": 50.0,
    "optimize": 25.0,
    "long_term_picking": 15.0,
    "diagnosis_grounding": 2.5,
    "editing": 2.5,
    "parsing": 2.5,
    "memory": 2.5,
}

# Explicit next-edition skill partition over the 71 core research families (Edition 1 keys stay frozen).
NEXT_EDITION_OPTIMIZE_IDS: frozenset[str] = frozenset({
    "PM-X1",
    "CP-03",
    "CP-06",
    "SP-02",
    "SP-12",
    "MA-09",
    "SC-02",
    "LP-03",
    "LP-04",
})
NEXT_EDITION_EDITING_IDS: frozenset[str] = frozenset({
    "FX-06",
    "SP-10",
    "CE-10",
    "CP-04",
    "PM-05",
    "CE-04",
    "LP-06",
})
NEXT_EDITION_MEMORY_IDS: frozenset[str] = frozenset({
    "CM-02",
    "MA-03",
})


def next_edition_skill_for_case(case_id: str, edition1_skill: str) -> str:
    """Map an Edition 1 research family to its next-edition seven-skill bucket."""
    if case_id in NEXT_EDITION_OPTIMIZE_IDS:
        return "optimize"
    if case_id in NEXT_EDITION_EDITING_IDS:
        return "editing"
    if case_id in NEXT_EDITION_MEMORY_IDS:
        return "memory"
    if edition1_skill in ("diagnosis", "grounding"):
        return "diagnosis_grounding"
    require(edition1_skill == "build", f"Unmapped case {case_id} with Edition 1 skill {edition1_skill}")
    return "build"

# Long-Term Picking internal market weights summing to 100% (= 7.5%, 3.75%, 1.875%, 1.875% of full next-edition score).
PICKING_MARKETS: tuple[str, ...] = (
    "stocks",
    "crypto",
    "commodities",
    "events",
)

PICKING_MARKET_WEIGHTS: dict[str, float] = {
    "stocks": 50.0,
    "crypto": 25.0,
    "commodities": 12.5,
    "events": 12.5,
}

# Alternative 20% parsing sensitivity preset preserved for offline reweighting comparisons.
EARLIER_SKILL_WEIGHTS: dict[str, float] = {
    "build": 35.0,
    "iteration": 23.0,
    "diagnosis": 14.0,
    "parsing": 20.0,
    "grounding": 8.0,
}

# Historical six-skill and five-skill packet presets preserved as dated baselines.
HISTORICAL_SIX_SKILL_WEIGHTS: dict[str, float] = {
    "parsing": 12.0,
    "grounding": 8.0,
    "build": 12.0,
    "diagnosis": 20.0,
    "editing": 20.0,
    "improvement": 28.0,
}

HISTORICAL_FIVE_SKILL_WEIGHTS: dict[str, float] = {
    "grounding": 10.0,
    "build": 15.0,
    "diagnosis": 20.0,
    "editing": 25.0,
    "improvement": 30.0,
}

# Eight primary strategy-style weights (one primary style per family; tuned to Defiance/Dee edge).
STRATEGY_WEIGHTS: dict[str, float] = {
    "cvd_oi_multifactor": 15.0,
    "hft_latency": 15.0,
    "market_making": 15.0,
    "arb_hedge_rv": 14.0,
    "event_alt": 11.0,
    "portfolio": 10.0,
    "stat_ml": 10.0,
    "simple_ta": 10.0,
}

# Clean five-group strategy display rollups for shareable leaderboards (plus long_term picking).
# Event/alt, portfolio, and stat/ML families roll into their natural trading style below.
STRATEGY_DISPLAY_GROUPS: dict[str, tuple[str, ...]] = {
    "cvd_flow": ("cvd_oi_multifactor",),
    "simple_ta": ("simple_ta",),
    "hft_latency": ("hft_latency",),
    "market_making": ("market_making",),
    "arb_hedge": ("arb_hedge_rv",),
}

STRATEGY_DISPLAY_CASE_OVERRIDES: dict[str, str] = {
    # Arb and hedge (cross-market, pairs, dollar-neutral, carry, multi-pool LP)
    "SP-01": "arb_hedge",
    "PM-05": "arb_hedge",
    "PM-03": "arb_hedge",
    "CE-08": "arb_hedge",
    "MA-05": "arb_hedge",
    "MA-09": "arb_hedge",
    "FX-02": "arb_hedge",
    "FX-01": "arb_hedge",
    "LP-06": "arb_hedge",
    # CVD, OI and multi-factor (macro/alt-data/regime factors and multi-asset pipelines)
    "CE-03": "cvd_flow",
    "CP-05": "cvd_flow",
    "CE-06": "cvd_flow",
    "CE-09": "cvd_flow",
    "CM-01": "cvd_flow",
    "CE-02": "cvd_flow",
    "MA-02": "cvd_flow",
    "CM-02": "cvd_flow",
    "MA-03": "cvd_flow",
    # Simple TA (trend, momentum, breakout)
    "FX-04": "simple_ta",
    "CE-10": "simple_ta",
    "CE-05": "simple_ta",
}

MARKET_DISPLAY_GROUPS: dict[str, tuple[str, ...]] = {
    "prediction_markets": ("prediction_markets",),
    "stocks": ("stock_perps", "cash_equities"),
    "crypto": ("crypto_perps", "spot_crypto", "liquidity_pools"),
    "forex": ("forex",),
    "multi_asset": ("commodities", "multi_asset"),
}

PICKING_MARKET_TO_DISPLAY_GROUP: dict[str, str] = {
    "events": "prediction_markets",
    "stocks": "stocks",
    "crypto": "crypto",
    "commodities": "multi_asset",
}

# Independent market breakdown (cash and derivative instruments stay separate).
MARKETS: tuple[str, ...] = (
    "prediction_markets",
    "crypto_perps",
    "spot_crypto",
    "stock_perps",
    "cash_equities",
    "forex",
    "commodities",
    "multi_asset",
    "liquidity_pools",
)

RESEARCH_SKILLS: tuple[str, ...] = (
    "build",
    "iteration",
    "diagnosis",
    "grounding",
)


def validate_weights(weights: Mapping[str, float], expected_keys: Sequence[str]) -> dict[str, float]:
    out = dict(weights)
    require(set(out) == set(expected_keys), f"Weight keys must match {sorted(expected_keys)}")
    for k, v in out.items():
        require(
            type(v) in (int, float) and math.isfinite(v) and 0.0 <= float(v) <= 100.0,
            f"Invalid weight for {k}: {v}",
        )
    total = math.fsum(float(v) for v in out.values())
    require(math.isclose(total, 100.0, rel_tol=0.0, abs_tol=1e-9), f"Weights must sum to 100, got {total}")
    return {k: float(v) for k, v in out.items()}


def combine_headline(
    parsing_score: float,
    research_means: Mapping[str, float],
    weights: Mapping[str, float] | None = None,
) -> dict[str, Any]:
    """Compute weighted five-skill headline score without rounding drift."""
    w = validate_weights(SKILL_WEIGHTS if weights is None else weights, list(SKILL_WEIGHTS))
    require(set(research_means) == set(RESEARCH_SKILLS), "Missing research skills")
    merged = {**{k: float(research_means[k]) for k in RESEARCH_SKILLS}, "parsing": float(parsing_score)}
    for k, v in merged.items():
        require(type(v) in (int, float) and math.isfinite(v) and 0.0 <= v <= 100.0, f"Bad score {k}={v}")
    weighted = math.fsum(w[k] * merged[k] for k in w) / 100.0
    return {
        "headline": round(weighted, 4),
        "equal_weight_headline": round(mean(merged.values()), 4),
        "by_skill_used": {k: round(v, 4) for k, v in merged.items()},
        "weights": w,
    }


# Backward-compatible alias.
combine_six_skill = combine_headline


def combine_next_edition_headline(
    edition1_scorecard: Mapping[str, Any],
    picking_scorecard: Mapping[str, Any],
    *,
    research_verdicts: Sequence[Mapping[str, Any]] | None = None,
    skill_weights: Mapping[str, float] | None = None,
) -> dict[str, Any]:
    """Combine a complete Edition 1 run and a complete Long-Term Picking scorecard under the 7-skill next-edition weights.

    Pass `research_verdicts` (the 70 graded research verdicts from `verdicts.json`) to bucket each family
    into `build` (32%), `optimize` (20%), `editing` (8%), `memory` (5%), and `diagnosis_grounding` (10%).
    Never redistributes missing market or skill weights: if either track or any skill is incomplete,
    `complete` is False and `headline` is None.
    """
    w = validate_weights(
        NEXT_EDITION_SKILL_WEIGHTS if skill_weights is None else skill_weights,
        list(NEXT_EDITION_SKILL_WEIGHTS),
    )
    ed1_complete = bool(edition1_scorecard.get("complete_panel"))
    pick_complete = bool(picking_scorecard.get("complete"))
    ed1_skills = dict((edition1_scorecard.get("headline") or {}).get("by_skill_used") or {})
    pick_score = picking_scorecard.get("overall_score")

    buckets: dict[str, list[float]] = {
        "build": [],
        "optimize": [],
        "editing": [],
        "diagnosis_grounding": [],
        "memory": [],
    }
    if research_verdicts is not None:
        for row in research_verdicts:
            cid = str(row["case_id"])
            ed1_sk = str(row["skill"])
            ne_sk = next_edition_skill_for_case(cid, ed1_sk)
            buckets[ne_sk].append(float(row["score"]))

    merged: dict[str, float | None] = {
        "build": mean(buckets["build"]) if buckets["build"] else None,
        "optimize": mean(buckets["optimize"]) if buckets["optimize"] else None,
        "editing": mean(buckets["editing"]) if buckets["editing"] else None,
        "diagnosis_grounding": (
            mean(buckets["diagnosis_grounding"]) if buckets["diagnosis_grounding"] else None
        ),
        "memory": mean(buckets["memory"]) if buckets["memory"] else None,
        "parsing": float(ed1_skills["parsing"]) if ed1_skills.get("parsing") is not None else None,
        "long_term_picking": float(pick_score) if (pick_complete and pick_score is not None) else None,
    }
    counts = {k: len(v) for k, v in buckets.items()}
    complete = (
        ed1_complete
        and pick_complete
        and research_verdicts is not None
        and all(v is not None for v in merged.values())
    )
    headline: float | None = None
    equal_weight: float | None = None
    if complete:
        for k, v in merged.items():
            require(
                v is not None and math.isfinite(v) and 0.0 <= v <= 100.0,
                f"Invalid next-edition skill score {k}={v}",
            )
        headline = round(math.fsum(w[k] * float(merged[k]) for k in w) / 100.0, 4)
        equal_weight = round(mean(float(v) for v in merged.values() if v is not None), 4)
    return {
        "complete": complete,
        "edition1_complete": ed1_complete,
        "picking_complete": pick_complete,
        "picking_mode": picking_scorecard.get("mode", "retrospective"),
        "headline": headline,
        "equal_weight_headline": equal_weight,
        "by_skill_used": {
            k: (round(v, 4) if v is not None else None) for k, v in merged.items()
        },
        "research_counts": counts,
        "weights": w,
        "picking_market_weights": dict(PICKING_MARKET_WEIGHTS),
    }


def slice_summary(
    records: Sequence[Mapping[str, Any]],
    group_field: str,
    universe: Sequence[str],
) -> dict[str, dict[str, Any]]:
    """Aggregate raw family scores by skill, strategy style, or market, preserving empty cells."""
    buckets: dict[str, list[Mapping[str, Any]]] = {k: [] for k in universe}
    for rec in records:
        key = str(rec.get(group_field, ""))
        require(key in buckets, f"Unknown {group_field}: {key}")
        buckets[key].append(rec)

    summary: dict[str, dict[str, Any]] = {}
    for key in universe:
        items = buckets[key]
        if not items:
            summary[key] = {
                "n": 0,
                "mean_score": None,
                "verified_pass_rate": None,
                "fatal_count": 0,
                "status": "missing_cell",
            }
            continue
        scores = [float(x["score"]) for x in items]
        verified = [bool(x["verified_success"]) for x in items]
        fatals = sum(1 for x in items if x.get("fatal_override"))
        summary[key] = {
            "n": len(items),
            "mean_score": round(mean(scores), 4),
            "verified_pass_rate": round(100.0 * sum(verified) / len(items), 2),
            "fatal_count": fatals,
            "status": "covered",
        }
    return summary


def summarize_next_edition_groups(
    research_verdicts: Sequence[Mapping[str, Any]],
    picking_scorecard: Mapping[str, Any] | None = None,
    *,
    skill_weights: Mapping[str, float] | None = None,
) -> dict[str, dict[str, Any]]:
    """Roll up research verdicts and Long-Term Picking into 5 strategy groups and 4 market groups.

    Each research family receives its exact next-edition point weight (W_skill / N_skill in the run)
    and each complete Long-Term Picking market receives its exact point weight
    (W_long_term_picking * W_market / 100). On a complete panel, both the 5 strategy groups and the
    4 market groups partition the exact 90 non-parsing headline points.
    """
    w = validate_weights(
        NEXT_EDITION_SKILL_WEIGHTS if skill_weights is None else skill_weights,
        list(NEXT_EDITION_SKILL_WEIGHTS),
    )
    skill_counts: dict[str, int] = {}
    enriched: list[dict[str, Any]] = []
    for row in research_verdicts:
        ne_sk = next_edition_skill_for_case(str(row["case_id"]), str(row["skill"]))
        skill_counts[ne_sk] = skill_counts.get(ne_sk, 0) + 1
        enriched.append(
            {
                "case_id": str(row["case_id"]),
                "ne_skill": ne_sk,
                "strategy_style": str(row["strategy_style"]),
                "market": str(row["market"]),
                "score": float(row["score"]),
            }
        )
    for item in enriched:
        item["weight"] = w[item["ne_skill"]] / skill_counts[item["ne_skill"]]

    strategy_groups: dict[str, dict[str, Any]] = {}
    for gname, styles in STRATEGY_DISPLAY_GROUPS.items():
        rows = [
            it
            for it in enriched
            if STRATEGY_DISPLAY_CASE_OVERRIDES.get(it["case_id"]) == gname
            or (
                it["case_id"] not in STRATEGY_DISPLAY_CASE_OVERRIDES
                and it["strategy_style"] in styles
            )
        ]
        if not rows:
            strategy_groups[gname] = {
                "n_research": 0,
                "weight_pct": 0.0,
                "score": None,
                "unweighted_mean": None,
            }
            continue
        wsum = math.fsum(it["weight"] for it in rows)
        wscore = math.fsum(it["weight"] * it["score"] for it in rows) / wsum
        strategy_groups[gname] = {
            "n_research": len(rows),
            "weight_pct": round(wsum, 4),
            "score": round(wscore, 4),
            "unweighted_mean": round(mean(it["score"] for it in rows), 4),
        }

    pick_complete = bool(picking_scorecard and picking_scorecard.get("complete"))
    pick_overall = (
        float(picking_scorecard["overall_score"])
        if pick_complete and picking_scorecard is not None and picking_scorecard.get("overall_score") is not None
        else None
    )
    strategy_groups["long_term"] = {
        "n_markets": len(PICKING_MARKETS) if pick_complete else 0,
        "weight_pct": round(w["long_term_picking"], 4) if pick_overall is not None else 0.0,
        "score": round(pick_overall, 4) if pick_overall is not None else None,
    }

    pick_by_market = dict((picking_scorecard or {}).get("by_market") or {})
    pick_mweights = dict((picking_scorecard or {}).get("weights") or PICKING_MARKET_WEIGHTS)
    display_to_pick = {dg: pm for pm, dg in PICKING_MARKET_TO_DISPLAY_GROUP.items()}

    market_groups: dict[str, dict[str, Any]] = {}
    for gname, mkts in MARKET_DISPLAY_GROUPS.items():
        rows = [it for it in enriched if it["market"] in mkts]
        r_wsum = math.fsum(it["weight"] for it in rows)
        r_num = math.fsum(it["weight"] * it["score"] for it in rows)
        r_mean = round(mean(it["score"] for it in rows), 4) if rows else None

        pm = display_to_pick.get(gname)
        pm_row = (pick_by_market.get(pm) or {}) if pm else {}
        pm_ok = bool(pm and pm_row.get("complete")) and pm_row.get("market_score") is not None
        pm_score = float(pm_row["market_score"]) if pm_ok else None
        pm_weight = (
            w["long_term_picking"] * float(pick_mweights[pm]) / 100.0 if (pm_ok and pm) else 0.0
        )

        total_w = r_wsum + pm_weight
        total_num = r_num + (pm_weight * pm_score if pm_score is not None else 0.0)
        market_groups[gname] = {
            "n_research": len(rows),
            "research_mean": r_mean,
            "picking_market": pm,
            "picking_score": round(pm_score, 4) if pm_score is not None else None,
            "weight_pct": round(total_w, 4),
            "score": round(total_num / total_w, 4) if total_w > 0.0 else None,
        }

    return {
        "by_strategy_group": strategy_groups,
        "by_market_group": market_groups,
        "by_market_skill": _summarize_market_skills(
            enriched, pick_by_market, display_to_pick
        ),
    }


def _summarize_market_skills(
    enriched: Sequence[Mapping[str, Any]],
    pick_by_market: Mapping[str, Mapping[str, Any]],
    display_to_pick: Mapping[str, str],
) -> dict[str, dict[str, float | None]]:
    """Compute per-market mean scores for each next-edition skill (empty cells stay None)."""
    research_skills = ("build", "optimize", "diagnosis_grounding", "editing", "memory")
    out: dict[str, dict[str, float | None]] = {}
    for gname, mkts in MARKET_DISPLAY_GROUPS.items():
        mrows = [it for it in enriched if it["market"] in mkts]
        cell: dict[str, float | None] = {}
        for sk in research_skills:
            vals = [float(it["score"]) for it in mrows if it["ne_skill"] == sk]
            cell[sk] = round(mean(vals), 4) if vals else None
        pm = display_to_pick.get(gname)
        pm_row = (pick_by_market.get(pm) or {}) if pm else {}
        cell["long_term_picking"] = (
            round(float(pm_row["market_score"]), 4)
            if pm and pm_row.get("complete") and pm_row.get("market_score") is not None
            else None
        )
        out[gname] = cell
    return out
