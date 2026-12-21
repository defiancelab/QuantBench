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
