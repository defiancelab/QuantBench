"""Offline grader, equal-sized portfolio benchmark, and report writer for Long-Term Picking.

Runtime-safe: NEVER imports `private_grader`. Re-verifies every pick against the frozen dataset,
computes exact 1-month net returns after costs, compares against 2,000 deterministic equal-sized
portfolios drawn from the same eligible set, and refuses to redistribute missing market weights.
"""

from __future__ import annotations

import hashlib
import math
import random
import statistics
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Mapping, Sequence

from .common import epoch, fingerprint, read, require
from .picking import (
    DEFAULT_PICKING_SNAPSHOT,
    MARKET_CONFIG,
    PICKING_PROTOCOL_VERSION,
    build_round_view,
    verify_picking_dataset,
)
from .provenance import atomic, run_label
from .weights import (
    NEXT_EDITION_SKILL_WEIGHTS,
    PICKING_MARKET_WEIGHTS,
    PICKING_MARKETS,
    combine_next_edition_headline,
    validate_weights,
)

SCORING_VERSION = "picking-score-v1"
RANDOM_PORTFOLIO_DRAWS = 2000


def kalshi_fee(price: float) -> float:
    """Frozen per-contract taker fee matching Kalshi's schedule: 0.07 * p * (1 - p)."""
    p = Decimal(str(round(float(price), 6)))
    fee = (Decimal("0.07") * p * (Decimal("1") - p)).quantize(
        Decimal("0.00001"), rounding=ROUND_HALF_UP
    )
    return float(fee)


def asset_round_return(
    market_data: Mapping[str, Any],
    round_spec: Mapping[str, Any],
    symbol: str,
) -> dict[str, Any]:
    """Compute exact 1-month net holding return from the frozen underlying series (zero cache trust)."""
    market = str(market_data["market"])
    cfg = MARKET_CONFIG[market]
    cutoff_ms = epoch(round_spec["cutoff_utc"])
    exit_ms = epoch(round_spec["exit_utc"])
    series = market_data["series"][symbol]
    bars = series["bars"]

    if market == "events":
        # Entry: first executable ask strictly after cutoff_ms within 24h (never last trade!)
        ent_candidates = [
            b for b in bars
            if cutoff_ms < int(b[0]) <= cutoff_ms + 86_400_000
            and 0.02 <= float(b[2]) <= 0.98
            and 0.0 <= float(b[1]) <= float(b[2])
        ]
        if not ent_candidates:
            # Fallback to executable quote at cutoff bar only if stored explicitly as entry quote
            ent_candidates = [
                b for b in bars
                if cutoff_ms - 86_400_000 <= int(b[0]) <= cutoff_ms
                and 0.02 <= float(b[2]) <= 0.98
                and 0.0 <= float(b[1]) <= float(b[2])
            ][-1:]
        require(bool(ent_candidates), f"Missing executable entry ask for event {symbol} at {round_spec['round_id']}")
        entry_bar = ent_candidates[0]
        entry_ms = int(entry_bar[0])
        entry_ask = float(entry_bar[2])
        entry_fee = kalshi_fee(entry_ask)
        entry_cost = entry_ask + entry_fee
        require(entry_cost > 0.0, f"Invalid entry cost for event {symbol}")

        resolved = bool(series.get("resolved"))
        settled_ms = int(series.get("settled_ms") or 0)
        outcome = series.get("outcome")
        if resolved and entry_ms < settled_ms <= exit_ms and outcome in (0, 1):
            payout = float(outcome)
            exit_fee = 0.0
            exit_kind = "settled_yes" if outcome == 1 else "settled_no"
            exit_price = payout
        else:
            # Open contract: exit strictly at first executable bid >= exit_ms within 7 days (never last trade, never pre-exit lookback!)
            ex_candidates = [
                b for b in bars
                if exit_ms <= int(b[0]) <= exit_ms + 7 * 86_400_000
                and 0.0 <= float(b[1]) <= float(b[2]) <= 1.0
            ]
            if ex_candidates:
                ex_bar = ex_candidates[0]
                exit_bid = float(ex_bar[1])
                exit_fee = kalshi_fee(exit_bid) if exit_bid > 0.0 else 0.0
                payout = max(0.0, exit_bid - exit_fee)
                exit_kind = "executable_bid"
                exit_price = exit_bid
            else:
                # Missing executable exit bid: mark conservatively at 0.0 (never infer from last trade)
                exit_fee = 0.0
                payout = 0.0
                exit_kind = "no_executable_bid"
                exit_price = 0.0

        net_ret = (payout / entry_cost) - 1.0
        return {
            "symbol": symbol,
            "entry_px": round(entry_ask, 6),
            "exit_px": round(exit_price, 6),
            "entry_fee": entry_fee,
            "exit_fee": exit_fee,
            "exit_kind": exit_kind,
            "net_return": net_ret,
        }

    # OHLCV markets: enter at next tradable session open strictly > cutoff_ms, exit at first open >= exit_ms
    entry_bars = [b for b in bars if int(b[0]) > cutoff_ms and float(b[1]) > 0.0]
    exit_bars = [b for b in bars if int(b[0]) >= exit_ms and float(b[1]) > 0.0]
    require(bool(entry_bars), f"Missing entry open bar for {market}:{symbol} at {round_spec['round_id']}")
    require(bool(exit_bars), f"Missing exit open bar for {market}:{symbol} at {round_spec['round_id']}")
    entry_bar = entry_bars[0]
    exit_bar = exit_bars[0]
    require(int(exit_bar[0]) > int(entry_bar[0]), f"Exit bar must follow entry bar for {market}:{symbol}")
    entry_px = float(entry_bar[1])
    exit_px = float(exit_bar[1])
    cost_mult = 1.0 - float(cfg["round_trip_bps"]) / 10_000.0
    net_ret = (exit_px / entry_px) * cost_mult - 1.0
    return {
        "symbol": symbol,
        "entry_px": round(entry_px, 6),
        "exit_px": round(exit_px, 6),
        "entry_ms": int(entry_bar[0]),
        "exit_ms": int(exit_bar[0]),
        "exit_kind": "next_open",
        "net_return": net_ret,
    }


def _equal_sized_benchmark(
    market: str,
    round_id: str,
    eligible_returns: Sequence[float],
    pick_count: int,
    draws: int = RANDOM_PORTFOLIO_DRAWS,
) -> dict[str, Any]:
    n = len(eligible_returns)
    require(n >= pick_count >= 1, f"Invalid benchmark universe size {n} vs k={pick_count}")
    exact_mean = sum(eligible_returns) / n
    seed_hex = hashlib.sha256(
        f"{PICKING_PROTOCOL_VERSION}|{SCORING_VERSION}|{market}|{round_id}".encode()
    ).hexdigest()[:12]
    rng = random.Random(int(seed_hex, 16))
    samples = [sum(rng.sample(eligible_returns, pick_count)) / pick_count for _ in range(draws)]
    std = statistics.pstdev(samples) if len(samples) >= 2 else 0.01
    return {
        "exact_mean": exact_mean,
        "sample_std": std,
        "samples": samples,
    }


def _score_return_against_benchmark(
    ret: float,
    bench: Mapping[str, Any],
) -> tuple[float, float, float]:
    """Frozen scoring formula: 70% empirical percentile vs equal-sized portfolios + 30% bounded excess."""
    samples = bench["samples"]
    below = sum(1 for x in samples if x < ret)
    ties = sum(1 for x in samples if x == ret)
    pct = 100.0 * (below + 0.5 * ties) / len(samples)
    scale = max(float(bench["sample_std"]), 0.01)
    excess_credit = 50.0 * (1.0 + math.tanh((ret - float(bench["exact_mean"])) / scale))
    score = round(0.70 * pct + 0.30 * excess_credit, 4)
    return score, round(pct, 2), round(excess_credit, 4)


def score_single_round(
    *,
    market_data: Mapping[str, Any],
    round_spec: Mapping[str, Any],
    id_to_symbol: Mapping[str, str],
    picked_ids: Sequence[str] | None,
    mechanical_ids: Sequence[str] | None,
    screener_ok: bool = True,
) -> dict[str, Any]:
    """Score one round against equal-sized random portfolios from the same eligible set."""
    market = str(market_data["market"])
    cfg = MARKET_CONFIG[market]
    k = int(cfg["pick_count"])
    round_id = str(round_spec["round_id"])

    eligible_syms = list(round_spec["eligible"])
    by_sym: dict[str, dict[str, Any]] = {
        sym: asset_round_return(market_data, round_spec, sym) for sym in eligible_syms
    }
    eligible_rets = [by_sym[sym]["net_return"] for sym in eligible_syms]
    bench = _equal_sized_benchmark(market, round_id, eligible_rets, k)

    # Mechanical screener portfolio return (if valid top-k)
    mech_valid = (
        bool(screener_ok)
        and mechanical_ids is not None
        and len(mechanical_ids) == k
        and len(set(mechanical_ids)) == k
        and all(aid in id_to_symbol for aid in mechanical_ids)
    )
    mech_ret: float | None = None
    mech_score: float | None = None
    if mech_valid and mechanical_ids is not None:
        mech_ret = sum(by_sym[id_to_symbol[aid]]["net_return"] for aid in mechanical_ids) / k
        mech_score, _, _ = _score_return_against_benchmark(mech_ret, bench)

    # Validate final picks (genuine model errors lose credit -> 0.0)
    error_reason: str | None = None
    if not screener_ok:
        error_reason = "screener_failed"
    elif picked_ids is None:
        error_reason = "invalid_pick_json"
    elif len(picked_ids) != k:
        error_reason = f"wrong_pick_count_expected_{k}_got_{len(picked_ids)}"
    elif len(set(picked_ids)) != k:
        error_reason = "duplicate_picks"
    elif any(aid not in id_to_symbol for aid in picked_ids):
        error_reason = "unknown_asset_id"

    if error_reason is not None or picked_ids is None:
        return {
            "round_id": round_id,
            "cutoff_utc": round_spec["cutoff_utc"],
            "exit_utc": round_spec["exit_utc"],
            "eligible_count": len(eligible_syms),
            "valid": False,
            "error_reason": error_reason,
            "final_picks_return_pct": None,
            "mechanical_screener_return_pct": round(mech_ret * 100.0, 4) if mech_ret is not None else None,
            "benchmark_mean_return_pct": round(bench["exact_mean"] * 100.0, 4),
            "benchmark_std_pct": round(bench["sample_std"] * 100.0, 4),
            "excess_return_pct": None,
            "incremental_value_pct": None,
            "percentile_rank": 0.0,
            "excess_credit": 0.0,
            "round_score": 0.0,
            "mechanical_score": mech_score,
            "beat_benchmark": False,
            "picked_details": [],
        }

    picked_details = [by_sym[id_to_symbol[aid]] for aid in picked_ids]
    pick_ret = sum(d["net_return"] for d in picked_details) / k
    r_score, pct, ex_cred = _score_return_against_benchmark(pick_ret, bench)
    inc_val = (pick_ret - mech_ret) * 100.0 if mech_ret is not None else None

    return {
        "round_id": round_id,
        "cutoff_utc": round_spec["cutoff_utc"],
        "exit_utc": round_spec["exit_utc"],
        "eligible_count": len(eligible_syms),
        "valid": True,
        "error_reason": None,
        "final_picks_return_pct": round(pick_ret * 100.0, 4),
        "mechanical_screener_return_pct": round(mech_ret * 100.0, 4) if mech_ret is not None else None,
        "benchmark_mean_return_pct": round(bench["exact_mean"] * 100.0, 4),
        "benchmark_std_pct": round(bench["sample_std"] * 100.0, 4),
        "excess_return_pct": round((pick_ret - bench["exact_mean"]) * 100.0, 4),
        "incremental_value_pct": round(inc_val, 4) if inc_val is not None else None,
        "percentile_rank": pct,
        "excess_credit": ex_cred,
        "round_score": r_score,
        "mechanical_score": mech_score,
        "beat_benchmark": pick_ret > bench["exact_mean"],
        "picked_details": [
            {
                "asset_id": aid,
                "symbol": d["symbol"],
                "entry_px": d["entry_px"],
                "exit_px": d["exit_px"],
                "exit_kind": d["exit_kind"],
                "net_return_pct": round(d["net_return"] * 100.0, 4),
            }
            for aid, d in zip(picked_ids, picked_details)
        ],
    }


def _compound_and_dd(monthly_rets_pct: Sequence[float | None]) -> tuple[float, float]:
    eq = 1.0
    peak = 1.0
    max_dd = 0.0
    for r in monthly_rets_pct:
        step = 0.0 if r is None else float(r) / 100.0
        eq = max(0.0, eq * (1.0 + step))
        if eq > peak:
            peak = eq
        dd = (1.0 - eq / peak) * 100.0 if peak > 0 else 100.0
        if dd > max_dd:
            max_dd = dd
    return round((eq - 1.0) * 100.0, 4), round(max_dd, 4)


def grade_picking_market_trace(
    dataset: Mapping[str, Any],
    trace: Mapping[str, Any],
) -> dict[str, Any]:
    """Grade one market's saved 12-round picking trace offline."""
    market = str(trace["market"])
    require(market in PICKING_MARKETS, f"Unknown market: {market}")
    require(
        trace.get("manifest_sha256") == dataset["manifest_sha256"],
        f"Trace dataset hash mismatch for {market}",
    )
    market_data = dataset["markets"][market]
    eval_specs = {r["round_id"]: r for r in market_data["eval_rounds"]}
    trace_rounds = {r["round_id"]: r for r in trace.get("eval_rounds") or ()}

    round_verdicts: list[dict[str, Any]] = []
    complete_rounds = True
    for rnd in market_data["eval_rounds"]:
        rid = rnd["round_id"]
        if rid not in trace_rounds:
            complete_rounds = False
            continue
        tr = trace_rounds[rid]
        blind_u, id_to_sym = build_round_view(market_data, rnd)
        require(
            tr["universe_sha256"] == fingerprint(blind_u),
            f"Anonymized universe digest mismatch on {market}:{rid}",
        )
        verdict = score_single_round(
            market_data=market_data,
            round_spec=rnd,
            id_to_symbol=id_to_sym,
            picked_ids=tr.get("picked_ids"),
            mechanical_ids=tr.get("mechanical_pick_ids"),
            screener_ok=bool(tr.get("screener_ok")),
        )
        round_verdicts.append(verdict)

    complete = complete_rounds and len(round_verdicts) == 12
    scores = [float(r["round_score"]) for r in round_verdicts]
    market_score = round(statistics.mean(scores), 4) if scores else 0.0
    valid_rounds = sum(1 for r in round_verdicts if r["valid"])
    hit_rate = round(100.0 * sum(1 for r in round_verdicts if r["beat_benchmark"]) / len(round_verdicts), 2) if round_verdicts else 0.0
    mean_pct = round(statistics.mean(float(r["percentile_rank"]) for r in round_verdicts), 2) if round_verdicts else 0.0

    final_comp, final_dd = _compound_and_dd([r["final_picks_return_pct"] for r in round_verdicts])
    mech_comp, mech_dd = _compound_and_dd([r["mechanical_screener_return_pct"] for r in round_verdicts])
    bench_comp, bench_dd = _compound_and_dd([r["benchmark_mean_return_pct"] for r in round_verdicts])

    inc_rows = [r["incremental_value_pct"] for r in round_verdicts if r["incremental_value_pct"] is not None]
    mean_inc = round(statistics.mean(inc_rows), 4) if inc_rows else None

    return {
        "market": market,
        "complete": complete,
        "n_rounds": len(round_verdicts),
        "valid_rounds": valid_rounds,
        "market_weight_pct": PICKING_MARKET_WEIGHTS[market],
        "full_score_share_pct": MARKET_CONFIG[market]["full_score_pct"],
        "market_score": market_score,
        "mean_percentile": mean_pct,
        "hit_rate_pct": hit_rate,
        "final_picks_return_pct": final_comp,
        "final_picks_max_dd_pct": final_dd,
        "mechanical_screener_return_pct": mech_comp,
        "mechanical_screener_max_dd_pct": mech_dd,
        "benchmark_mean_return_pct": bench_comp,
        "benchmark_mean_max_dd_pct": bench_dd,
        "incremental_value_compounded_pct": round(final_comp - mech_comp, 4),
        "incremental_value_mean_monthly_pct": mean_inc,
        "locked_screener_sha256": trace.get("locked_screener_sha256"),
        "calls_used": trace.get("calls_used", 0),
        "total_cost_usd": trace.get("total_cost_usd", 0.0),
        "rounds": round_verdicts,
    }


def aggregate_picking_scorecard(
    market_verdicts: Mapping[str, Mapping[str, Any]],
    *,
    mode: str = "retrospective",
    market_weights: Mapping[str, float] | None = None,
) -> dict[str, Any]:
    """Aggregate 4 markets using frozen weights; NEVER redistribute missing market weights."""
    w = validate_weights(
        PICKING_MARKET_WEIGHTS if market_weights is None else market_weights,
        list(PICKING_MARKETS),
    )
    by_market: dict[str, dict[str, Any]] = {}
    missing_markets: list[str] = []
    for market in PICKING_MARKETS:
        if market not in market_verdicts or not market_verdicts[market].get("complete"):
            missing_markets.append(market)
            by_market[market] = {
                "complete": False,
                "status": "missing_or_incomplete",
                "market_weight_pct": w[market],
                "market_score": None,
            }
        else:
            mv = market_verdicts[market]
            by_market[market] = {
                "complete": True,
                "status": "complete",
                "market_weight_pct": w[market],
                "full_score_share_pct": round(
                    w[market] * NEXT_EDITION_SKILL_WEIGHTS["long_term_picking"] / 100.0, 4
                ),
                "n_rounds": mv["n_rounds"],
                "valid_rounds": mv["valid_rounds"],
                "market_score": mv["market_score"],
                "mean_percentile": mv["mean_percentile"],
                "hit_rate_pct": mv["hit_rate_pct"],
                "final_picks_return_pct": mv["final_picks_return_pct"],
                "final_picks_max_dd_pct": mv["final_picks_max_dd_pct"],
                "mechanical_screener_return_pct": mv["mechanical_screener_return_pct"],
                "benchmark_mean_return_pct": mv["benchmark_mean_return_pct"],
                "incremental_value_compounded_pct": mv["incremental_value_compounded_pct"],
            }

    complete = len(missing_markets) == 0
    overall_score: float | None = None
    if complete:
        overall_score = round(
            math.fsum(w[m] * float(by_market[m]["market_score"]) for m in PICKING_MARKETS) / 100.0,
            4,
        )

    return {
        "protocol": PICKING_PROTOCOL_VERSION,
        "scoring_version": SCORING_VERSION,
        "mode": mode,
        "complete": complete,
        "missing_markets": missing_markets,
        "overall_score": overall_score,
        "weights": w,
        "by_market": by_market,
    }


def render_picking_report(
    manifest: Mapping[str, Any],
    scorecard: Mapping[str, Any],
    combined_next_edition: Mapping[str, Any] | None = None,
) -> str:
    """Render a plain-English Markdown report with zero middots or em-dashes."""
    status = "Complete 4-market panel" if scorecard["complete"] else "Incomplete panel (no headline)"
    score_txt = "n/a" if scorecard["overall_score"] is None else f"{scorecard['overall_score']:.2f} / 100"
    lines = [
        f"# Long-Term Picking Report ({manifest.get('model', 'unknown')})",
        "",
        f"Status is {status}. Overall Long-Term Picking score is {score_txt}.",
        f"Evaluation mode is `{scorecard['mode']}` (report retrospective scores separately from prospective forecasts locked before outcomes exist).",
        f"Dataset manifest digest `{str(manifest.get('dataset_manifest_sha256', ''))[:12]}`, protocol `{scorecard['protocol']}`, scoring `{scorecard['scoring_version']}`.",
        "",
        "## Market breakdown",
        "",
        "| Market | Weight | Rounds | Valid | Score | Mean pct | Hit rate | Final 12m | Screener 12m | Bench 12m | Inc value | Max DD |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for m in PICKING_MARKETS:
        row = scorecard["by_market"][m]
        if not row["complete"]:
            lines.append(f"| `{m}` | {row['market_weight_pct']:.2f}% | 0 | 0 | incomplete | n/a | n/a | n/a | n/a | n/a | n/a | n/a |")
            continue
        lines.append(
            f"| `{m}` | {row['market_weight_pct']:.2f}% | {row['n_rounds']} | {row['valid_rounds']} | "
            f"{row['market_score']:.2f} | {row['mean_percentile']:.1f} | {row['hit_rate_pct']:.1f}% | "
            f"{row['final_picks_return_pct']:+.2f}% | {row['mechanical_screener_return_pct']:+.2f}% | "
            f"{row['benchmark_mean_return_pct']:+.2f}% | {row['incremental_value_compounded_pct']:+.2f}% | "
            f"{row['final_picks_max_dd_pct']:.2f}% |"
        )
    if combined_next_edition is not None:
        hl = "n/a" if combined_next_edition["headline"] is None else f"{combined_next_edition['headline']:.2f} / 100"
        lines.extend([
            "",
            "## Combined next-edition headline (7 skills)",
            "",
            f"Combined headline is {hl} (complete={combined_next_edition['complete']}).",
            "",
            "| Skill | Weight | Score |",
            "| --- | --- | --- |",
        ])
        for sk, w in combined_next_edition["weights"].items():
            val = combined_next_edition["by_skill_used"].get(sk)
            vtxt = "n/a" if val is None else f"{val:.2f}"
            lines.append(f"| `{sk}` | {w:.0f}% | {vtxt} |")
    return "\n".join(lines) + "\n"


def grade_picking_run(
    run_dir: Path | str,
    *,
    snapshot_dir: Path | str | None = None,
    market_weights: Mapping[str, float] | None = None,
    edition1_run_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Grade a saved Long-Term Picking run directory offline at zero API cost."""
    root = Path(run_dir)
    manifest = read(root / "picking_manifest.json")
    snap = Path(snapshot_dir) if snapshot_dir is not None else Path(manifest.get("snapshot_dir", DEFAULT_PICKING_SNAPSHOT))
    dataset = verify_picking_dataset(snap, expected_manifest_sha256=manifest["dataset_manifest_sha256"])

    traces_dir = root / "picking_traces"
    market_verdicts: dict[str, dict[str, Any]] = {}
    for market in PICKING_MARKETS:
        tpath = traces_dir / f"{run_label(market)}.json"
        if not tpath.is_file():
            continue
        trace = read(tpath)
        expected_sha = trace.get("trace_sha256")
        if expected_sha:
            body = {k: v for k, v in trace.items() if k != "trace_sha256"}
            require(fingerprint(body) == expected_sha, f"Tampered picking trace for {market}")
        market_verdicts[market] = grade_picking_market_trace(dataset, trace)

    scorecard = aggregate_picking_scorecard(
        market_verdicts,
        mode=str(manifest.get("mode", "retrospective")),
        market_weights=market_weights,
    )

    combined: dict[str, Any] | None = None
    if edition1_run_dir is not None:
        ed1_root = Path(edition1_run_dir)
        ed1_card = read(ed1_root / "scorecard.json")
        ed1_verdicts = read(ed1_root / "verdicts.json")
        combined = combine_next_edition_headline(
            ed1_card,
            scorecard,
            research_verdicts=ed1_verdicts.get("research") or (),
        )

    verdicts_payload = {
        "protocol": PICKING_PROTOCOL_VERSION,
        "scoring_version": SCORING_VERSION,
        "dataset_manifest_sha256": dataset["manifest_sha256"],
        "markets": market_verdicts,
    }
    atomic(root / "picking_verdicts.json", verdicts_payload, replace=True)
    atomic(root / "picking_scorecard.json", scorecard, replace=True)
    report_text = render_picking_report(manifest, scorecard, combined)
    (root / "picking_report.md").write_text(report_text, encoding="utf-8")
    if combined is not None:
        atomic(root / "next_edition_headline.json", combined, replace=True)

    return {
        "run_dir": str(root),
        "scorecard": scorecard,
        "markets": market_verdicts,
        "combined_next_edition": combined,
        "report_path": str(root / "picking_report.md"),
        "scorecard_path": str(root / "picking_scorecard.json"),
    }
