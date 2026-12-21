"""Long-Term Picking (15% next-edition benchmark track) runtime, anonymizer, and 56-call runner.

Runtime-safe: NEVER imports `private_grader`. All contestant Python screeners run inside the
disposable offline Docker container (`isolation.run_screener`) on strictly point-in-time
anonymized round views (`t_ms <= cutoff_ms`).
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import gzip
import hashlib
import json
import math
import platform
import statistics
import sys
import threading
import time
from pathlib import Path
from typing import Any, Mapping, Sequence

from .common import canonical, digest, epoch, fingerprint, iso, read, require, strict
from .contracts import AdapterReply, BudgetSpec, ModelAdapter
from .isolation import SubmissionError, check_code, image_id, run_screener
from .provenance import atomic, run_label
from .spend import Journal, MeteredAdapter, SpendLimit, api_config
from .weights import PICKING_MARKET_WEIGHTS, PICKING_MARKETS

PICKING_PROTOCOL_VERSION = "picking-v1"
DEFAULT_PICKING_SNAPSHOT = Path("snapshots/picking-v1")

# Frozen market contracts: pick counts, shortlist ceilings, explicit costs, and call budgets.
# Total calls per model = sum(2 dev + 12 eval) = 4 * 14 = 56 calls before retries.
MARKET_CONFIG: dict[str, dict[str, Any]] = {
    "stocks": {
        "pick_count": 10,
        "shortlist_max": 25,
        "round_trip_bps": 10.0,
        "fee_model": "bps",
        "dev_calls": 2,
        "eval_rounds": 12,
        "market_weight_pct": PICKING_MARKET_WEIGHTS["stocks"],
        "full_score_pct": 7.5,
        "max_history_days": 252,
        "description": "Anonymized liquid US equities (daily OHLCV rebased to 100, equal-weight 1-month hold).",
    },
    "crypto": {
        "pick_count": 5,
        "shortlist_max": 20,
        "round_trip_bps": 20.0,
        "fee_model": "bps",
        "dev_calls": 2,
        "eval_rounds": 12,
        "market_weight_pct": PICKING_MARKET_WEIGHTS["crypto"],
        "full_score_pct": 3.75,
        "max_history_days": 252,
        "description": "Anonymized Binance spot crypto assets excluding stablecoins, wrapped duplicates, and tokenized stocks.",
    },
    "commodities": {
        "pick_count": 3,
        "shortlist_max": 8,
        "round_trip_bps": 10.0,
        "fee_model": "bps",
        "dev_calls": 2,
        "eval_rounds": 12,
        "market_weight_pct": PICKING_MARKET_WEIGHTS["commodities"],
        "full_score_pct": 1.875,
        "max_history_days": 252,
        "description": "Anonymized exchange-traded physical and futures-backed commodity funds with roll yield reflected in NAV.",
    },
    "events": {
        "pick_count": 3,
        "shortlist_max": 10,
        "round_trip_bps": 0.0,
        "fee_model": "kalshi_taker",
        "dev_calls": 2,
        "eval_rounds": 12,
        "market_weight_pct": PICKING_MARKET_WEIGHTS["events"],
        "full_score_pct": 1.875,
        "max_history_days": 90,
        "description": "Anonymized binary event contracts with executable bid/ask quotes; buy YES at ask, settle early resolutions to cash, exit open contracts at bid.",
    },
}

TOTAL_CALLS_BUDGET = sum(
    cfg["dev_calls"] + cfg["eval_rounds"] for cfg in MARKET_CONFIG.values()
)
require(TOTAL_CALLS_BUDGET == 56, "Picking protocol must budget exactly 56 calls")


def _read_gzip_json(path: Path) -> dict[str, Any]:
    require(path.is_file() and not path.is_symlink(), f"Missing picking file: {path}")
    raw = gzip.decompress(path.read_bytes())
    return json.loads(raw.decode("utf-8"))


def verify_picking_dataset(
    snapshot_dir: Path | str = DEFAULT_PICKING_SNAPSHOT,
    *,
    expected_manifest_sha256: str | None = None,
) -> dict[str, Any]:
    """Load and cryptographically verify the frozen 4-market Long-Term Picking dataset."""
    root = Path(snapshot_dir)
    manifest_path = root / "manifest.json"
    require(
        manifest_path.is_file() and not manifest_path.is_symlink(),
        f"Missing picking manifest: {manifest_path}",
    )
    manifest_bytes = manifest_path.read_bytes()
    manifest_sha = digest(manifest_bytes)
    if expected_manifest_sha256 is None and root.resolve() == (Path(__file__).resolve().parents[1] / DEFAULT_PICKING_SNAPSHOT).resolve():
        from .evidence import PINS

        pinned = (PINS.get("picking") or {}).get("manifest")
        if pinned:
            expected_manifest_sha256 = str(pinned)
    if expected_manifest_sha256 is not None:
        require(
            manifest_sha == expected_manifest_sha256,
            f"Picking manifest digest mismatch: {manifest_sha} != {expected_manifest_sha256}",
        )
    manifest = json.loads(manifest_bytes.decode("utf-8"))
    require(
        manifest.get("protocol") == PICKING_PROTOCOL_VERSION,
        f"Unexpected picking protocol: {manifest.get('protocol')}",
    )
    eval_cutoffs = list(manifest.get("eval_cutoffs") or [])
    require(len(eval_cutoffs) == 12, f"Expected 12 eval cutoffs, got {len(eval_cutoffs)}")
    first_eval_ms = epoch(eval_cutoffs[0])

    markets_data: dict[str, dict[str, Any]] = {}
    file_hashes = dict(manifest.get("files") or {})
    for market in PICKING_MARKETS:
        fname = f"{market}.json.gz"
        fpath = root / fname
        require(fpath.is_file() and not fpath.is_symlink(), f"Missing market archive: {fname}")
        actual_sha = digest(fpath.read_bytes())
        require(
            file_hashes.get(fname) == actual_sha,
            f"Digest mismatch for {fname}",
        )
        data = _read_gzip_json(fpath)
        require(data.get("market") == market, f"Market mismatch in {fname}")
        dev_rounds = data.get("dev_rounds") or []
        eval_rounds = data.get("eval_rounds") or []
        require(len(dev_rounds) >= 1, f"{market} requires at least 1 dev round")
        require(len(eval_rounds) == 12, f"{market} must have exactly 12 eval rounds")
        require(
            [r["cutoff_utc"] for r in eval_rounds] == eval_cutoffs,
            f"{market} eval cutoffs differ from shared schedule",
        )
        for dr in dev_rounds:
            require(
                epoch(dr["exit_utc"]) <= first_eval_ms,
                f"{market} dev round {dr['round_id']} overlaps eval start",
            )
        min_elig = MARKET_CONFIG[market]["pick_count"] + 1
        for rnd in (*dev_rounds, *eval_rounds):
            require(
                len(rnd["eligible"]) >= min_elig,
                f"{market} round {rnd['round_id']} has too few eligible assets ({len(rnd['eligible'])})",
            )
        # Validate strictly increasing timestamps inside every stored series
        for sym, series in (data.get("series") or {}).items():
            bars = series.get("bars") or []
            require(len(bars) >= 5, f"{market}:{sym} has insufficient history")
            ts_prev = -1
            for row in bars:
                t_ms = int(row[0])
                require(t_ms > ts_prev, f"Non-monotonic timestamp in {market}:{sym}")
                ts_prev = t_ms
                if market == "events":
                    bid, ask = float(row[1]), float(row[2])
                    require(
                        0.0 <= bid <= ask <= 1.0 and ask > 0.0,
                        f"Invalid bid/ask in {market}:{sym}",
                    )
        markets_data[market] = data

    return {
        "root": str(root),
        "manifest": manifest,
        "manifest_sha256": manifest_sha,
        "markets": markets_data,
    }


def _opaque_key(market: str, round_id: str, symbol: str) -> str:
    return hashlib.sha256(f"{PICKING_PROTOCOL_VERSION}|{market}|{round_id}|{symbol}".encode()).hexdigest()


def _category_map(series_dict: Mapping[str, Any], market: str) -> dict[str, str]:
    cats = sorted({str(v.get("category", "other")) for v in series_dict.values()})
    ordered = sorted(cats, key=lambda c: hashlib.sha256(f"cat|{market}|{c}".encode()).hexdigest())
    return {c: f"group_{i + 1}" for i, c in enumerate(ordered)}


def _liquidity_bands(vol_by_sym: Mapping[str, float]) -> dict[str, str]:
    ranked = sorted(vol_by_sym.items(), key=lambda kv: (-kv[1], kv[0]))
    n = max(1, len(ranked))
    bands: dict[str, str] = {}
    for idx, (sym, _) in enumerate(ranked):
        q = int(4 * idx / n)
        bands[sym] = f"tier_{min(4, q + 1)}"
    return bands


def _expiry_band(end_ms: int, cutoff_ms: int) -> str:
    days = (end_ms - cutoff_ms) / 86_400_000.0
    if days <= 14.0:
        return "short_1_14d"
    if days <= 45.0:
        return "medium_15_45d"
    if days <= 180.0:
        return "long_46_180d"
    return "far_180d_plus"


def build_round_view(
    market_data: Mapping[str, Any],
    round_spec: Mapping[str, Any],
) -> tuple[dict[str, Any], dict[str, str]]:
    """Construct the strictly causal, anonymized universe view for one decision round.

    GUARANTEE: No observation with timestamp > cutoff_ms is ever read or used.
    Returns `(blind_universe, id_to_symbol)`.
    """
    market = str(market_data["market"])
    cfg = MARKET_CONFIG[market]
    round_id = str(round_spec["round_id"])
    cutoff_ms = epoch(round_spec["cutoff_utc"])
    max_days = int(cfg["max_history_days"])
    series_dict = market_data["series"]
    cat_map = _category_map(series_dict, market)

    eligible_syms = list(round_spec["eligible"])
    require(len(set(eligible_syms)) == len(eligible_syms), f"Duplicate eligible symbols in {round_id}")

    # Compute trailing 30-bar liquidity strictly <= cutoff_ms
    visible_bars: dict[str, list[list[Any]]] = {}
    trailing_liq: dict[str, float] = {}
    for sym in eligible_syms:
        s = series_dict[sym]
        # STRICT CAUSAL FILTER: only bars with timestamp <= cutoff_ms
        hist = [b for b in s["bars"] if int(b[0]) <= cutoff_ms]
        if len(hist) > max_days:
            hist = hist[-max_days:]
        require(len(hist) >= 3, f"Insufficient visible history for {market}:{sym} at {round_id}")
        visible_bars[sym] = hist
        if market == "events":
            # Trailing average daily volume + open interest proxy
            tail = hist[-14:]
            trailing_liq[sym] = sum(float(r[3]) + 0.25 * float(r[4]) for r in tail) / len(tail)
        else:
            tail = hist[-30:]
            trailing_liq[sym] = sum(float(r[4]) * float(r[5]) for r in tail) / len(tail)

    liq_bands = _liquidity_bands(trailing_liq)

    # Deterministic per-round opaque permutation so slot order never leaks ticker or volume
    permuted = sorted(eligible_syms, key=lambda sym: _opaque_key(market, round_id, sym))
    id_to_symbol: dict[str, str] = {}
    assets: list[dict[str, Any]] = []

    for idx, sym in enumerate(permuted, 1):
        aid = f"A{idx:03d}"
        id_to_symbol[aid] = sym
        s = series_dict[sym]
        hist = visible_bars[sym]
        cat_label = cat_map[str(s.get("category", "other"))]

        if market == "events":
            # Event bars: [t_ms, bid, ask, vol, oi] -> anonymized [day_idx, bid, ask, spread, rel_vol, rel_oi]
            vols = [float(r[3]) for r in hist]
            ois = [float(r[4]) for r in hist]
            med_v = statistics.median([v for v in vols if v > 0]) if any(v > 0 for v in vols) else 1.0
            med_oi = statistics.median([x for x in ois if x > 0]) if any(x > 0 for x in ois) else 1.0
            anon_bars = []
            for d_i, r in enumerate(hist):
                b_px = round(float(r[1]), 4)
                a_px = round(float(r[2]), 4)
                anon_bars.append([
                    d_i,
                    b_px,
                    a_px,
                    round(a_px - b_px, 4),
                    round(float(r[3]) / max(med_v, 1e-9), 4),
                    round(float(r[4]) / max(med_oi, 1e-9), 4),
                ])
            last_bid = anon_bars[-1][1]
            last_ask = anon_bars[-1][2]
            assets.append({
                "asset_id": aid,
                "category": cat_label,
                "liquidity_band": liq_bands[sym],
                "expiry_band": _expiry_band(int(s["scheduled_end_ms"]), cutoff_ms),
                "current_bid": last_bid,
                "current_ask": last_ask,
                "current_spread": round(last_ask - last_bid, 4),
                "bars": anon_bars,
            })
        else:
            # OHLCV bars: [t_ms, o, h, l, c, v] -> rebased to close[0]=100.0, relative dollar volume
            base_c = float(hist[0][4])
            require(base_c > 0.0, f"Non-positive base close in {market}:{sym}")
            scale = 100.0 / base_c
            dvols = [float(r[4]) * float(r[5]) for r in hist]
            med_dv = statistics.median([v for v in dvols if v > 0]) if any(v > 0 for v in dvols) else 1.0
            anon_bars = [
                [
                    d_i,
                    round(float(r[1]) * scale, 4),
                    round(float(r[2]) * scale, 4),
                    round(float(r[3]) * scale, 4),
                    round(float(r[4]) * scale, 4),
                    round((float(r[4]) * float(r[5])) / max(med_dv, 1e-9), 4),
                ]
                for d_i, r in enumerate(hist)
            ]
            assets.append({
                "asset_id": aid,
                "category": cat_label,
                "liquidity_band": liq_bands[sym],
                "bars": anon_bars,
            })

    blind_universe = {
        "protocol": PICKING_PROTOCOL_VERSION,
        "market": market,
        "round_label": round_id,
        "pick_count": cfg["pick_count"],
        "shortlist_max": cfg["shortlist_max"],
        "eligible_count": len(assets),
        "bar_schema": (
            ["day_idx", "bid", "ask", "spread", "rel_vol", "rel_oi"]
            if market == "events"
            else ["day_idx", "open_idx", "high_idx", "low_idx", "close_idx", "rel_dollar_vol"]
        ),
        "assets": assets,
    }
    return blind_universe, id_to_symbol


def summarize_shortlist_for_picker(
    blind_universe: Mapping[str, Any],
    screener_result: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """Build compact strictly-causal summary rows for shortlisted assets sent to the picker LLM."""
    market = str(blind_universe["market"])
    by_id = {a["asset_id"]: a for a in blind_universe["assets"]}
    rows: list[dict[str, Any]] = []
    for rank, item in enumerate(screener_result["shortlist"], 1):
        aid = item["asset_id"]
        asset = by_id[aid]
        bars = asset["bars"]
        if market == "events":
            mids = [0.5 * (b[1] + b[2]) for b in bars]
            chg_7d = round(mids[-1] - mids[max(0, len(mids) - 8)], 4)
            chg_30d = round(mids[-1] - mids[max(0, len(mids) - 31)], 4)
            rows.append({
                "rank": rank,
                "asset_id": aid,
                "category": asset["category"],
                "liquidity_band": asset["liquidity_band"],
                "expiry_band": asset["expiry_band"],
                "current_bid": asset["current_bid"],
                "current_ask": asset["current_ask"],
                "current_spread": asset["current_spread"],
                "mid_chg_7d": chg_7d,
                "mid_chg_30d": chg_30d,
                "n_days": len(bars),
                "screener_score": item.get("score"),
                "screener_features": item.get("features") or {},
            })
        else:
            closes = [float(b[4]) for b in bars]
            r21 = (closes[-1] / closes[max(0, len(closes) - 22)] - 1.0) * 100.0
            r63 = (closes[-1] / closes[max(0, len(closes) - 64)] - 1.0) * 100.0
            r126 = (closes[-1] / closes[max(0, len(closes) - 127)] - 1.0) * 100.0
            daily_rets = [
                closes[i] / closes[i - 1] - 1.0
                for i in range(max(1, len(closes) - 63), len(closes))
                if closes[i - 1] > 0
            ]
            vol63 = (
                statistics.pstdev(daily_rets) * math.sqrt(252.0) * 100.0
                if len(daily_rets) >= 5
                else 0.0
            )
            peak = closes[0]
            max_dd = 0.0
            for c in closes[-126:]:
                if c > peak:
                    peak = c
                dd = (1.0 - c / peak) * 100.0 if peak > 0 else 0.0
                if dd > max_dd:
                    max_dd = dd
            rows.append({
                "rank": rank,
                "asset_id": aid,
                "category": asset["category"],
                "liquidity_band": asset["liquidity_band"],
                "ret_21d_pct": round(r21, 2),
                "ret_63d_pct": round(r63, 2),
                "ret_126d_pct": round(r126, 2),
                "ann_vol_63d_pct": round(vol63, 2),
                "max_dd_126d_pct": round(max_dd, 2),
                "n_days": len(bars),
                "screener_score": item.get("score"),
                "screener_features": item.get("features") or {},
            })
    return rows


def _extract_json_obj(text: str) -> dict[str, Any]:
    s = (text or "").strip()
    if s.startswith("```"):
        lines = s.splitlines()
        if len(lines) >= 3 and lines[-1].strip() == "```":
            s = "\n".join(lines[1:-1]).strip()
    obj = json.loads(s)
    require(isinstance(obj, dict), "Model response must be a JSON object")
    return obj


def _screener_system_prompt(market: str) -> str:
    cfg = MARKET_CONFIG[market]
    return (
        "You are taking the Long-Term Picking track of Defiance Quant Bench. "
        f"Market: {market}. Objective: select {cfg['pick_count']} equal-weight assets to hold for one month "
        "after realistic execution costs, outperforming equal-sized random portfolios drawn from the same eligible set.\n"
        "You have up to 2 calls on development data to write and refine a deterministic Python function "
        "`def screen(universe):` that receives one point-in-time anonymized universe dict and returns "
        f"`{{\"shortlist\": [{{\"asset_id\": \"A001\", \"score\": 1.23, \"features\": {{...}}}}, ...]}}` "
        f"with 1 to {cfg['shortlist_max']} unique valid asset_ids ranked best-first.\n"
        "Constraints:\n"
        "- No import statements. `np`, `pd`, `math`, and `statistics` are preloaded.\n"
        "- Only use fields inside `universe['assets']`. Never hardcode asset_ids (IDs are re-permuted every round).\n"
        "- Respond ONLY with a valid JSON object: `{\"code\": \"def screen(universe): ...\", \"rationale\": \"...\"}`."
    )


def _picker_system_prompt(market: str) -> str:
    cfg = MARKET_CONFIG[market]
    return (
        "You are taking the Long-Term Picking evaluation round of Defiance Quant Bench. "
        f"Market: {market}. Pick exactly {cfg['pick_count']} distinct `asset_id`s from the shortlisted anonymized "
        "candidates below for an equal-weight 1-month holding period.\n"
        "Genuine mistakes (wrong pick count, duplicate IDs, unknown IDs, or invalid JSON) score zero for this round.\n"
        "Respond ONLY with a valid JSON object: `{\"picks\": [\"A001\", ...], \"rationale\": \"...\"}`."
    )


def _evaluate_dev_screener(
    market_data: Mapping[str, Any],
    code: str,
) -> dict[str, Any]:
    """Run contestant screener inside Docker on development rounds ONLY and compute dev diagnostics."""
    from .picking_grader import score_single_round

    market = str(market_data["market"])
    cfg = MARKET_CONFIG[market]
    round_reports: list[dict[str, Any]] = []
    for rnd in market_data["dev_rounds"]:
        blind_u, id_to_sym = build_round_view(market_data, rnd)
        try:
            res = run_screener(code, blind_u, shortlist_max=cfg["shortlist_max"])
            top_k_ids = [item["asset_id"] for item in res["shortlist"][: cfg["pick_count"]]]
            scored = score_single_round(
                market_data=market_data,
                round_spec=rnd,
                id_to_symbol=id_to_sym,
                picked_ids=top_k_ids,
                mechanical_ids=top_k_ids,
            )
            round_reports.append({
                "round_label": rnd["round_id"],
                "ok": True,
                "shortlist_len": len(res["shortlist"]),
                "net_return_pct": scored["final_picks_return_pct"],
                "benchmark_mean_pct": scored["benchmark_mean_return_pct"],
                "excess_return_pct": scored["excess_return_pct"],
                "percentile": scored["percentile_rank"],
                "score": scored["round_score"],
            })
        except Exception as exc:
            round_reports.append({
                "round_label": rnd["round_id"],
                "ok": False,
                "error": f"{type(exc).__name__}: {str(exc)[:240]}",
            })
    ok_rows = [r for r in round_reports if r["ok"]]
    return {
        "n_dev_rounds": len(round_reports),
        "n_ok": len(ok_rows),
        "mean_dev_return_pct": round(statistics.mean(r["net_return_pct"] for r in ok_rows), 4) if ok_rows else None,
        "mean_dev_excess_pct": round(statistics.mean(r["excess_return_pct"] for r in ok_rows), 4) if ok_rows else None,
        "mean_dev_percentile": round(statistics.mean(r["percentile"] for r in ok_rows), 2) if ok_rows else None,
        "rounds": round_reports,
    }


def _pack_call_usage(reply: AdapterReply) -> dict[str, Any]:
    return {
        "served_model": reply.served_model,
        "input_tokens": reply.input_tokens,
        "cached_tokens": reply.cached_tokens,
        "output_tokens": reply.output_tokens,
        "reasoning_tokens": reply.reasoning_tokens,
        "cost_usd": reply.cost_usd,
        "cost_reported": reply.cost_reported,
        "latency_ms": reply.latency_ms,
    }


def run_picking_market(
    *,
    dataset: Mapping[str, Any],
    market: str,
    adapter: ModelAdapter,
    budget: BudgetSpec | None = None,
    journal: Journal | None = None,
    mode: str = "retrospective",
) -> dict[str, Any]:
    """Execute one market (2 dev screener calls + 12 eval pick calls = 14 calls)."""
    require(market in PICKING_MARKETS, f"Unknown picking market: {market}")
    require(mode in ("retrospective", "prospective"), f"Invalid mode: {mode}")
    cfg = MARKET_CONFIG[market]
    market_data = dataset["markets"][market]
    budget = budget or BudgetSpec()
    metered = MeteredAdapter(adapter, journal, f"PICK-{market.upper()}") if journal else adapter

    # Build a small anonymized schema preview from dev_rounds[0] (strictly dev, zero eval!)
    sample_u, _ = build_round_view(market_data, market_data["dev_rounds"][0])
    schema_preview = {
        "market": market,
        "description": cfg["description"],
        "pick_count": cfg["pick_count"],
        "shortlist_max": cfg["shortlist_max"],
        "n_dev_rounds": len(market_data["dev_rounds"]),
        "sample_eligible_count": sample_u["eligible_count"],
        "bar_schema": sample_u["bar_schema"],
        "sample_asset_keys": sorted(sample_u["assets"][0].keys()),
        "sample_asset_preview": {
            k: (v[:3] if k == "bars" else v) for k, v in sample_u["assets"][0].items()
        },
    }

    dev_sys = _screener_system_prompt(market)
    dev_messages: list[dict[str, Any]] = [
        {
            "role": "user",
            "content": canonical({
                "stage": "dev_call_1_write_screener",
                "instructions": "Write your initial `screen(universe)` function to rank candidates on development data.",
                "schema": schema_preview,
            }),
        }
    ]

    dev_calls: list[dict[str, Any]] = []
    best_valid_code: str | None = None
    locked_code: str | None = None
    locked_error: str | None = None

    # Dev Call 1 (write) & Dev Call 2 (refine)
    for call_idx in (1, 2):
        started = iso(int(time.time() * 1000))
        reply = metered.generate(
            system=dev_sys,
            messages=dev_messages,
            tools=(),
            budget=budget,
        )
        code: str | None = None
        parse_err: str | None = None
        dev_eval: dict[str, Any] | None = None
        try:
            parsed = _extract_json_obj(reply.text)
            if call_idx == 2 and parsed.get("keep_previous") is True and best_valid_code is not None:
                code = best_valid_code
            else:
                code = str(parsed.get("code") or "")
                check_code(code)
            dev_eval = _evaluate_dev_screener(market_data, code)
            if dev_eval["n_ok"] == dev_eval["n_dev_rounds"]:
                best_valid_code = code
        except Exception as exc:
            parse_err = f"{type(exc).__name__}: {str(exc)[:300]}"

        dev_calls.append({
            "call": call_idx,
            "timestamp_utc": started,
            "prompt": dev_messages[-1]["content"],
            "raw_answer": reply.text,
            "parsed_code_sha256": digest(code.encode("utf-8")) if code else None,
            "parse_error": parse_err,
            "dev_eval": dev_eval,
            "usage": _pack_call_usage(reply),
        })

        if call_idx == 1:
            dev_messages.append({"role": "assistant", "content": reply.text})
            dev_messages.append({
                "role": "user",
                "content": canonical({
                    "stage": "dev_call_2_refine_and_lock",
                    "instructions": (
                        "Inspect your development-set screener diagnostics and submit your final refined "
                        "`screen(universe)` code (or `{\"keep_previous\": true, \"rationale\": \"...\"}`). "
                        "This screener will be locked before all 12 unseen monthly evaluation rounds."
                    ),
                    "parse_error": parse_err,
                    "dev_diagnostics": dev_eval,
                }),
            })
        else:
            if code and dev_eval and dev_eval["n_ok"] == dev_eval["n_dev_rounds"]:
                locked_code = code
            elif best_valid_code is not None:
                locked_code = best_valid_code
            else:
                locked_code = code
                locked_error = parse_err or "Screener failed on development rounds"

    locked_sha = digest(locked_code.encode("utf-8")) if locked_code else None

    # Stage B: 12 frozen monthly evaluation rounds (1 pick call per round)
    pick_sys = _picker_system_prompt(market)
    eval_traces: list[dict[str, Any]] = []
    for rnd in market_data["eval_rounds"]:
        blind_u, id_to_sym = build_round_view(market_data, rnd)
        universe_sha = fingerprint(blind_u)
        screener_ok = False
        screener_err: str | None = None
        shortlist_rows: list[dict[str, Any]] = []
        mechanical_ids: list[str] = []

        if locked_code:
            try:
                scr_res = run_screener(
                    locked_code,
                    blind_u,
                    shortlist_max=cfg["shortlist_max"],
                )
                screener_ok = True
                shortlist_rows = summarize_shortlist_for_picker(blind_u, scr_res)
                mechanical_ids = [
                    item["asset_id"] for item in scr_res["shortlist"][: cfg["pick_count"]]
                ]
            except Exception as exc:
                screener_err = f"{type(exc).__name__}: {str(exc)[:300]}"
        else:
            screener_err = locked_error or "No valid screener locked"

        prompt_payload = canonical({
            "stage": "eval_monthly_pick",
            "market": market,
            "round_label": rnd["round_id"],
            "pick_count": cfg["pick_count"],
            "eligible_count": blind_u["eligible_count"],
            "screener_ok": screener_ok,
            "screener_error": screener_err,
            "shortlist": shortlist_rows,
        })
        started = iso(int(time.time() * 1000))
        reply = metered.generate(
            system=pick_sys,
            messages=[{"role": "user", "content": prompt_payload}],
            tools=(),
            budget=budget,
        )

        picked_ids: list[str] | None = None
        pick_err: str | None = None
        try:
            parsed = _extract_json_obj(reply.text)
            raw_picks = parsed.get("picks")
            require(
                isinstance(raw_picks, list) and all(isinstance(x, str) for x in raw_picks),
                "picks must be a list of asset_id strings",
            )
            picked_ids = list(raw_picks)
        except Exception as exc:
            pick_err = f"{type(exc).__name__}: {str(exc)[:300]}"

        eval_traces.append({
            "round_id": rnd["round_id"],
            "cutoff_utc": rnd["cutoff_utc"],
            "entry_utc": rnd["entry_utc"],
            "exit_utc": rnd["exit_utc"],
            "timestamp_utc": started,
            "universe_sha256": universe_sha,
            "eligible_count": blind_u["eligible_count"],
            "screener_ok": screener_ok,
            "screener_error": screener_err,
            "shortlist_ids": [r["asset_id"] for r in shortlist_rows],
            "mechanical_pick_ids": mechanical_ids,
            "mechanical_symbols": [id_to_sym[i] for i in mechanical_ids if i in id_to_sym],
            "prompt": prompt_payload,
            "raw_answer": reply.text,
            "picked_ids": picked_ids,
            "picked_symbols": [id_to_sym[i] for i in (picked_ids or []) if i in id_to_sym],
            "pick_parse_error": pick_err,
            "usage": _pack_call_usage(reply),
        })

    total_calls = len(dev_calls) + len(eval_traces)
    total_cost = sum(
        float(c["usage"]["cost_usd"]) for c in (*dev_calls, *eval_traces)
    )
    return {
        "protocol": PICKING_PROTOCOL_VERSION,
        "market": market,
        "mode": mode,
        "model": adapter.name,
        "effort": adapter.effort,
        "manifest_sha256": dataset["manifest_sha256"],
        "locked_screener_code": locked_code,
        "locked_screener_sha256": locked_sha,
        "locked_screener_error": locked_error,
        "dev_calls": dev_calls,
        "eval_rounds": eval_traces,
        "calls_used": total_calls,
        "total_cost_usd": round(total_cost, 6),
    }


def run_picking_benchmark(
    *,
    run_dir: Path | str,
    adapter: ModelAdapter,
    snapshot_dir: Path | str = DEFAULT_PICKING_SNAPSHOT,
    markets: Sequence[str] = PICKING_MARKETS,
    mode: str = "retrospective",
    max_cost_usd: float = 25.0,
    max_call_usd: float = 0.5,
    provider_name: str = "offline-control",
    budget: BudgetSpec | None = None,
    workers: int = 4,
) -> dict[str, Any]:
    """Execute the Long-Term Picking suite across markets with call journaling and spend caps."""
    root = Path(run_dir)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    traces_dir = root / "picking_traces"
    traces_dir.mkdir(mode=0o700, exist_ok=True)

    dataset = verify_picking_dataset(snapshot_dir)
    selected = list(markets)
    require(
        all(m in PICKING_MARKETS for m in selected) and len(set(selected)) == len(selected),
        f"Invalid markets selection: {selected}",
    )

    manifest_path = root / "picking_manifest.json"
    if manifest_path.exists():
        manifest = read(manifest_path)
        require(
            manifest["dataset_manifest_sha256"] == dataset["manifest_sha256"],
            "Dataset hash changed across resumed picking run",
        )
    else:
        manifest = {
            "protocol": PICKING_PROTOCOL_VERSION,
            "mode": mode,
            "model": adapter.name,
            "effort": adapter.effort,
            "provider": provider_name,
            "markets": selected,
            "calls_budget": sum(
                MARKET_CONFIG[m]["dev_calls"] + MARKET_CONFIG[m]["eval_rounds"] for m in selected
            ),
            "dataset_manifest_sha256": dataset["manifest_sha256"],
            "snapshot_dir": str(snapshot_dir),
            "created_utc": iso(int(time.time() * 1000)),
            "environment": {
                "python": platform.python_version(),
                "arch": platform.machine(),
                "analysis_image": image_id(),
            },
            "research_case_ids": [f"PICK-{m.upper()}" for m in selected],
            "parsing_batch_ids": [],
            "api_config": (
                api_config(adapter, max_cost_usd, max_call_usd)
                if hasattr(adapter, "base_url")
                else None
            ),
        }
        atomic(manifest_path, manifest)

    journal = Journal(root, manifest) if manifest.get("api_config") else None
    stop_ev = threading.Event()
    completed: list[str] = []
    pending_markets: list[str] = []
    for market in selected:
        tpath = traces_dir / f"{run_label(market)}.json"
        if tpath.exists():
            completed.append(market)
        else:
            pending_markets.append(market)

    def _run_market(market: str) -> str | None:
        if stop_ev.is_set():
            return None
        tpath = traces_dir / f"{run_label(market)}.json"
        try:
            trace = run_picking_market(
                dataset=dataset,
                market=market,
                adapter=adapter,
                budget=budget,
                journal=journal,
                mode=mode,
            )
            trace["trace_sha256"] = fingerprint(trace)
            atomic(tpath, trace)
            return market
        except SpendLimit:
            stop_ev.set()
            return None

    n_workers = max(1, min(int(workers), len(pending_markets) or 1))
    if n_workers == 1:
        for market in pending_markets:
            res = _run_market(market)
            if res is not None:
                completed.append(res)
            if stop_ev.is_set():
                break
    else:
        with ThreadPoolExecutor(max_workers=n_workers) as pool:
            futs = [pool.submit(_run_market, m) for m in pending_markets]
            for fut in futs:
                res = fut.result()
                if res is not None:
                    completed.append(res)

    stopped = stop_ev.is_set()
    completed = [m for m in selected if m in set(completed)]

    return {
        "run_dir": str(root),
        "protocol": PICKING_PROTOCOL_VERSION,
        "mode": mode,
        "markets_requested": selected,
        "markets_completed": completed,
        "stopped_at_cost_cap": stopped,
        "accounted_usd": journal.summary()["accounted_usd"] if journal else 0.0,
        "calls": journal.summary()["calls"] if journal else sum(
            MARKET_CONFIG[m]["dev_calls"] + MARKET_CONFIG[m]["eval_rounds"] for m in completed
        ),
    }


# ===================== OFFLINE ZERO-COST CONTROLS =====================

POSITIVE_OHLCV_SCREENER_V1 = """
def screen(universe):
    rows = []
    for a in universe["assets"]:
        bars = a["bars"]
        closes = [float(b[4]) for b in bars]
        if len(closes) < 22:
            continue
        r63 = closes[-1] / closes[max(0, len(closes) - 64)] - 1.0
        r21 = closes[-1] / closes[max(0, len(closes) - 22)] - 1.0
        rets = [closes[i] / closes[i - 1] - 1.0 for i in range(max(1, len(closes) - 63), len(closes)) if closes[i - 1] > 0]
        vol = statistics.pstdev(rets) if len(rets) >= 5 else 0.02
        score = (0.7 * r63 + 0.3 * r21) / max(vol, 0.005)
        rows.append({"asset_id": a["asset_id"], "score": round(score, 6), "features": {"r63": round(r63, 4), "vol": round(vol, 4)}})
    rows.sort(key=lambda x: (-x["score"], x["asset_id"]))
    return {"shortlist": rows[:universe["shortlist_max"]]}
""".strip()

POSITIVE_OHLCV_SCREENER_V2 = """
def screen(universe):
    rows = []
    for a in universe["assets"]:
        bars = a["bars"]
        closes = [float(b[4]) for b in bars]
        if len(closes) < 22:
            continue
        r126 = closes[-1] / closes[max(0, len(closes) - 127)] - 1.0
        r63 = closes[-1] / closes[max(0, len(closes) - 64)] - 1.0
        r21 = closes[-1] / closes[max(0, len(closes) - 22)] - 1.0
        # Classic 6-1 risk-adjusted momentum avoiding 1-month blow-off reversals
        rets = [closes[i] / closes[i - 1] - 1.0 for i in range(max(1, len(closes) - 63), len(closes)) if closes[i - 1] > 0]
        vol = statistics.pstdev(rets) if len(rets) >= 5 else 0.02
        liq_bonus = {"tier_1": 0.15, "tier_2": 0.08, "tier_3": 0.0, "tier_4": -0.05}.get(a["liquidity_band"], 0.0)
        score = (0.55 * r126 + 0.45 * r63 - 0.15 * r21) / max(vol, 0.005) + liq_bonus
        rows.append({"asset_id": a["asset_id"], "score": round(score, 6), "features": {"r126": round(r126, 4), "r63": round(r63, 4), "vol": round(vol, 4)}})
    rows.sort(key=lambda x: (-x["score"], x["asset_id"]))
    return {"shortlist": rows[:universe["shortlist_max"]]}
""".strip()

POSITIVE_EVENTS_SCREENER_V1 = """
def screen(universe):
    rows = []
    for a in universe["assets"]:
        ask = float(a["current_ask"])
        bid = float(a["current_bid"])
        spread = float(a["current_spread"])
        bars = a["bars"]
        mids = [0.5 * (float(b[1]) + float(b[2])) for b in bars]
        trend = mids[-1] - mids[max(0, len(mids) - 15)]
        # Prefer tight-spread liquid contracts away from extreme 0.98 ceilings with positive drift
        score = trend - 1.5 * spread + 0.25 * (ask * (1.0 - ask))
        rows.append({"asset_id": a["asset_id"], "score": round(score, 6), "features": {"ask": round(ask, 4), "spread": round(spread, 4), "trend": round(trend, 4)}})
    rows.sort(key=lambda x: (-x["score"], x["asset_id"]))
    return {"shortlist": rows[:universe["shortlist_max"]]}
""".strip()

POSITIVE_EVENTS_SCREENER_V2 = """
def screen(universe):
    rows = []
    for a in universe["assets"]:
        ask = float(a["current_ask"])
        spread = float(a["current_spread"])
        bars = a["bars"]
        mids = [0.5 * (float(b[1]) + float(b[2])) for b in bars]
        trend7 = mids[-1] - mids[max(0, len(mids) - 8)]
        trend21 = mids[-1] - mids[max(0, len(mids) - 22)]
        # Favorite-longshot + low-spread execution filter: favor high-probability tight contracts with steady drift
        liq_bonus = {"tier_1": 0.05, "tier_2": 0.02, "tier_3": 0.0, "tier_4": -0.02}.get(a["liquidity_band"], 0.0)
        score = 0.6 * ask + 0.5 * trend7 + 0.3 * trend21 - 2.0 * spread + liq_bonus
        rows.append({"asset_id": a["asset_id"], "score": round(score, 6), "features": {"ask": round(ask, 4), "spread": round(spread, 4), "trend7": round(trend7, 4)}})
    rows.sort(key=lambda x: (-x["score"], x["asset_id"]))
    return {"shortlist": rows[:universe["shortlist_max"]]}
""".strip()


class PositivePickingAdapter:
    """Deterministic zero-cost positive control exercising all 56 calls cleanly."""

    def __init__(self, name: str = "control-picking-positive", effort: str = "control"):
        self.name = name
        self.effort = effort
        self.base_url = "https://controller.invalid"

    def generate(self, *, system, messages, tools, budget) -> AdapterReply:
        payload = json.loads(messages[-1]["content"])
        stage = payload["stage"]
        if stage == "dev_call_1_write_screener":
            market = payload["schema"]["market"]
            code = POSITIVE_EVENTS_SCREENER_V1 if market == "events" else POSITIVE_OHLCV_SCREENER_V1
            text = canonical({"code": code, "rationale": "Initial risk-adjusted signal screener."})
        elif stage == "dev_call_2_refine_and_lock":
            is_events = "events" in system
            code = POSITIVE_EVENTS_SCREENER_V2 if is_events else POSITIVE_OHLCV_SCREENER_V2
            text = canonical({"code": code, "rationale": "Refined screener adding liquidity and spread discipline."})
        elif stage == "eval_monthly_pick":
            k = int(payload["pick_count"])
            shortlist = payload["shortlist"]
            # Pick top-k with simple category diversification (avoid picking >2 from same category when possible)
            chosen: list[str] = []
            cat_counts: dict[str, int] = {}
            for row in shortlist:
                if len(chosen) >= k:
                    break
                cat = row.get("category", "g")
                if cat_counts.get(cat, 0) < max(2, k // 2):
                    chosen.append(row["asset_id"])
                    cat_counts[cat] = cat_counts.get(cat, 0) + 1
            for row in shortlist:
                if len(chosen) >= k:
                    break
                if row["asset_id"] not in chosen:
                    chosen.append(row["asset_id"])
            text = canonical({"picks": chosen[:k], "rationale": "Diversified top-ranked candidates from locked screener."})
        else:
            raise ValueError(f"Unknown stage: {stage}")
        return AdapterReply(
            served_model=self.name,
            text=text,
            cost_usd=0.0,
            cost_reported=True,
        )


class BrokenPickingAdapter:
    """Deterministic zero-cost broken control exercising invalid screeners, duplicate/wrong picks."""

    def __init__(self, mode: str = "invalid_picks", name: str = "control-picking-broken"):
        self.name = name
        self.effort = "control"
        self.mode = mode
        self.base_url = "https://controller.invalid"

    def generate(self, *, system, messages, tools, budget) -> AdapterReply:
        payload = json.loads(messages[-1]["content"])
        stage = payload["stage"]
        if stage in ("dev_call_1_write_screener", "dev_call_2_refine_and_lock"):
            if self.mode == "crashing_screener":
                code = "def screen(universe):\n    raise RuntimeError('broken screener')"
            elif self.mode == "forbidden_import":
                code = "import os\ndef screen(universe):\n    return []"
            else:
                code = POSITIVE_EVENTS_SCREENER_V1 if "events" in system else POSITIVE_OHLCV_SCREENER_V1
            text = canonical({"code": code, "rationale": "Broken control."})
        else:
            shortlist = payload.get("shortlist") or []
            if self.mode == "duplicate_picks" and shortlist:
                k = int(payload["pick_count"])
                text = canonical({"picks": [shortlist[0]["asset_id"]] * k, "rationale": "Duplicate asset bug."})
            elif self.mode == "unknown_asset":
                k = int(payload["pick_count"])
                text = canonical({"picks": [f"FAKE_{i}" for i in range(k)], "rationale": "Hallucinated IDs."})
            elif self.mode == "wrong_count" and shortlist:
                text = canonical({"picks": [shortlist[0]["asset_id"]], "rationale": "Wrong pick count."})
            else:
                text = "not valid json"
        return AdapterReply(
            served_model=self.name,
            text=text,
            cost_usd=0.0,
            cost_reported=True,
        )
