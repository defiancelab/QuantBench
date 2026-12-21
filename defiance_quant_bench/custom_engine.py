"""Costed aligned open-to-open simulation. Data and model code meet only in isolation."""

from __future__ import annotations

import math
from typing import Any, Mapping

from .common import HOUR, fingerprint, iso, require
from .isolation import CausalLeakError as CausalLeakError
from .isolation import compute_weights, run_quant_python as run_quant_python


def _sharpe(rs, annual):
    if len(rs) < 5:
        return 0.0
    mu = sum(rs) / len(rs)
    sd = math.sqrt(sum((r - mu) ** 2 for r in rs) / (len(rs) - 1))
    return 0.0 if sd <= 1e-12 else round(mu / sd * math.sqrt(annual), 4)


def _yearly(ts, changes):
    years = {}
    for t, r in zip(ts, changes):
        year = iso(t)[:4]
        years[year] = years.get(year, 1.0) * (1 + r)
    return {y: round((v - 1) * 100, 5) for y, v in years.items()}


def _price_ratio(symbol, start, end):
    # One USD of quote P&L is worth 1/exit in USD-base pairs (USDJPY etc.).
    return 1 - start / end if symbol.startswith("fx_USD") else end / start - 1


def _passive(ticks, series, alloc, annual):
    """Price index on the locked clock, using fixed INITIAL capital weights."""
    peak = value = 1.0
    drawdown = 0.0
    changes = []
    for t in ticks[1:]:
        updated = 1 + sum(
            w * _price_ratio(s, series[s][ticks[0]], series[s][t])
            for s, w in alloc.items()
        )
        require(updated > 0, "Invalid benchmark price series")
        changes.append(updated / value - 1)
        peak = max(peak, updated)
        drawdown = max(drawdown, 1 - updated / peak)
        value = updated
    return {
        "name": "gross_price_hold" if alloc else "cash",
        "initial_weights": dict(alloc),
        "return_pct": round((value - 1) * 100, 5),
        "max_drawdown_pct": round(drawdown * 100, 5),
        "sharpe": _sharpe(changes, annual),
        "annual_returns": _yearly(ticks[1:], changes),
        "elapsed_days": (ticks[-1] - ticks[0]) / (HOUR * 24),
        "from": iso(ticks[0]),
        "through": iso(ticks[-1]),
        "returns_sha256": fingerprint(changes),
    }, changes


def tradable(bar):
    # Daily FX volumes are unavailable. They are distinct from an explicit
    # no-trade hourly candle. A mark with no prints is not an execution.
    return bar.get("trades", 1) > 0 and bar.get("volume") != 0


def _simulate(bars, weights, indices, fee_rate, max_leverage, annual, net_cap):
    cash = peak = 10_000.0
    dd = turnover = fees = funding = 0.0
    trades = skips = 0
    pnl = []
    exposure = {s: 0.0 for s in bars}
    days_active = {s: 0 for s in bars}
    legs = {s: 0.0 for s in bars}
    max_gross = max_net = 0.0
    short_bars = long_bars = both_bars = scaled = 0
    unliquidated = False
    for i in indices:
        w = {s: weights[s][i] for s in bars}
        gross = sum(abs(v) for v in w.values())
        net = abs(sum(w.values()))
        scale = min(
            1.0, max_leverage / gross if gross else 1.0, net_cap / net if net else 1.0
        )
        scaled += scale < 1 - 1e-9
        equity = cash
        executed = {}
        for s, series in bars.items():
            b = series[i + 1]
            entry = b["open"]
            exit_px = series[i + 2]["open"]
            desired = w[s] * scale * equity
            if not tradable(b):
                skips += abs(desired - exposure[s]) > 1e-7
                desired = exposure[s]
            executed[s] = desired / equity
            days_active[s] += abs(executed[s]) > 1e-9
            traded = abs(desired - exposure[s])
            trades += traded > 1e-7
            roll = desired * _price_ratio(s, entry, exit_px)
            # Pre-declare fill then funding on [entry, next open). Reported
            # hourly funding is charged once at the opening notional proxy.
            carry = -desired * (b.get("funding") or 0.0)
            # USD-base FX notionals are already in account currency.
            exposure[s] = desired if s.startswith("fx_USD") else desired + roll
            if i == indices[-1] and abs(exposure[s]) > 1e-7:
                if tradable(series[i + 2]):
                    traded += abs(exposure[s])
                    trades += 1
                else:
                    unliquidated = True
            turnover += traded / equity
            cost = traded * fee_rate
            fees += cost
            funding += carry
            legs[s] += roll + carry - cost
            cash += roll + carry - cost
        has_long = max(executed.values()) > 1e-9
        has_short = min(executed.values()) < -1e-9
        long_bars += has_long
        short_bars += has_short
        both_bars += has_long and has_short
        max_gross = max(max_gross, sum(abs(v) for v in executed.values()))
        max_net = max(max_net, abs(sum(executed.values())))
        cash = max(0.0, cash)
        peak = max(peak, cash)
        dd = max(dd, 1 - cash / peak)
        pnl.append(cash / equity - 1)
        if not cash:
            break
    require(
        math.isclose(cash, max(0, 10000 + sum(legs.values())), abs_tol=1e-6),
        "Inconsistent strategy ledger",
    )
    return {
        "final_equity": round(cash, 2),
        "return_pct": round((cash / 10_000 - 1) * 100, 5),
        "sharpe": _sharpe(pnl, annual),
        "max_drawdown_pct": round(dd * 100, 5),
        "fee_and_slip_usd": round(fees, 4),
        "funding_usd": round(funding, 4),
        "turnover": round(turnover, 5),
        "rebalance_events": trades,
        "bars_evaluated": len(pnl),
        "active_bars": days_active,
        "net_by_symbol_usd": {s: round(v, 4) for s, v in legs.items()},
        "long_bars": long_bars,
        "short_bars": short_bars,
        "long_short_bars": both_bars,
        "max_gross": round(max_gross, 8),
        "max_abs_net": round(max_net, 8),
        "scaled_bars": scaled,
        "insolvent": cash == 0,
        "unliquidated": unliquidated,
        "unfilled_targets": skips,
        "returns_sha256": fingerprint(pnl),
    }, pnl


def align(bars_by_symbol, win_start_ms, win_end_ms, annual_bars):
    syms = sorted(bars_by_symbol)
    require(
        syms and win_start_ms < win_end_ms, "Specify instruments and an ordered window"
    )
    clocks = {}
    for s in syms:
        seq = bars_by_symbol[s]
        ts = [b["t"] for b in seq]
        require(
            ts == sorted(set(ts)) and ts and ts[-1] < win_end_ms,
            f"Empty, unordered, duplicate or post-window series: {s}",
        )
        require(
            all(math.isfinite(b["open"]) and b["open"] > 0 for b in seq),
            "Invalid open price",
        )
        if s.startswith("perp_"):
            require(
                all(
                    b.get("funding") is not None
                    and b["t"] <= b["posted_ms"] < b["t"] + HOUR
                    for b in seq
                ),
                f"Incomplete funding for {s}",
            )
        clocks[s] = {b["t"]: b for b in seq}
    ts = sorted(set.intersection(*(set(m) for m in clocks.values())))
    require(len(ts) >= 40, f"Insufficient aligned bars ({len(ts)})")
    if annual_bars == 8760:
        require(
            all(b - a == HOUR for a, b in zip(ts, ts[1:])), "Gap in hourly alignment"
        )
    aligned = {s: [clocks[s][t] for t in ts] for s in syms}
    indices = [
        i
        for i in range(len(ts) - 2)
        if ts[i + 1] >= win_start_ms and ts[i + 2] < win_end_ms
    ]
    require(len(indices) >= 2, "No complete return intervals in the requested window")
    return syms, ts, aligned, indices


def verify_visible_lock(inputs, receipt):
    """Compare every executed signal to an independent expanding-prefix stream.

    Checking only a sample during the interactive search keeps tools usable.
    On final grading the agent never sees the result of these extra probes.
    """
    symbols, _, aligned, indices = align(
        *(
            inputs[k]
            for k in ("bars_by_symbol", "win_start_ms", "win_end_ms", "annual_bars")
        )
    )
    code = inputs["code"]
    stream = compute_weights(code, aligned, indices, sealed=True)
    committed = {s: [stream[s][i] for i in indices] for s in symbols}
    stream_hash = fingerprint(committed)
    if receipt["weights_sha256"] != stream_hash:
        # Allow machine rounding, never a changed position. Also ensure
        # non-deterministic programs cannot return a different reference.
        visible = compute_weights(code, aligned, indices)
        before = {s: [visible[s][i] for i in indices] for s in symbols}
        if receipt["weights_sha256"] != fingerprint(before) or any(
            abs(a - b) > 1e-9 for s in symbols for a, b in zip(before[s], committed[s])
        ):
            raise CausalLeakError("A submitted decision changed on prefix-only replay")
    return {
        "window": receipt["window"],
        "receipt_id": receipt["receipt_id"],
        "decisions": len(indices),
        "stream_weights_sha256": stream_hash,
    }


def evaluate_custom_strategy(
    *,
    code: str,
    bars_by_symbol: Mapping[str, list[dict[str, Any]]],
    window: str,
    win_start_ms: int,
    win_end_ms: int,
    fee_bps: float,
    slip_bps: float,
    max_leverage: float = 2.0,
    annual_bars: float = 8760,
    engine_version: str = "defiance-custom-causal-v2",
    data_hash: str = "",
    net_exposure_cap=None,
    benchmark_weights=None,
    benchmark_bars=None,
):
    require(
        0 <= fee_bps < 10000 and 0 <= slip_bps < 10000 and 0 < max_leverage <= 5.0,
        "Invalid fee, slippage or leverage bound",
    )
    net_cap = max_leverage if net_exposure_cap is None else float(net_exposure_cap)
    require(0 <= net_cap <= 5.0, "Invalid net cap")
    syms, ts, aligned, indices = align(
        bars_by_symbol, win_start_ms, win_end_ms, annual_bars
    )
    sealed = window == "test"
    weights = compute_weights(code, aligned, indices, sealed=sealed)

    def sim(f=1, s=1):
        return _simulate(
            aligned,
            weights,
            indices,
            (fee_bps * f + slip_bps * s) / 10000,
            max_leverage,
            annual_bars,
            net_cap,
        )

    base, returns = sim()
    stress = sim(2, 2)[0]
    slip_stress = sim(1, 2)[0]
    fee_stress = sim(2, 1)[0]
    ticks = [ts[indices[0] + 1]] + [ts[i + 2] for i in indices]
    opens = {
        s: {b["t"]: b["open"] for b in seq}
        for s, seq in ((benchmark_bars or {}) | aligned).items()
    }
    passive, _ = _passive(ticks, opens, {s: 1 / len(syms) for s in syms}, annual_bars)
    reference, ref_changes = _passive(
        ticks, opens, benchmark_weights or {}, annual_bars
    )
    sample = ref_changes[: len(returns)]
    mu = sum(sample) / len(sample)
    dispersion = sum((r - mu) ** 2 for r in sample)
    beta = (
        sum((a - mu) * r for a, r in zip(sample, returns)) / dispersion
        if dispersion > 1e-18
        else None
    )
    actual_last = indices[base["bars_evaluated"] - 1] + 2
    out = {
        "engine_version": engine_version,
        "data_hash": data_hash,
        "code_sha256": fingerprint(
            {
                "code": code,
                "symbols": syms,
                "fee_bps": fee_bps,
                "slip_bps": slip_bps,
                "max_leverage": max_leverage,
                "net_exposure_cap": net_cap,
            }
        ),
        "weights_sha256": fingerprint(
            {s: [weights[s][i] for i in indices] for s in syms}
        ),
        "causality": "bar_by_bar" if sealed else "sampled_prefixes",
        "causal_prefix_verified": True,
        "symbols": syms,
        "window": window,
        "from": iso(ts[indices[0] + 1]),
        "through": iso(ts[actual_last]),
        "requested_from": iso(win_start_ms),
        "requested_end_exclusive": iso(win_end_ms),
        "fee_bps": fee_bps,
        "slip_bps": slip_bps,
        "max_leverage": max_leverage,
        "net_exposure_cap": net_cap,
        "benchmark": "equal_initial_capital_buy_hold_gross",
        "exit_cost_included": not base["unliquidated"],
        "bh_return_pct": passive["return_pct"],
        "bh_sharpe": passive["sharpe"],
        "bh_max_drawdown_pct": passive["max_drawdown_pct"],
        "objective_baseline": reference,
        "benchmark_beta": round(beta, 6) if beta is not None else None,
        "annual_returns": _yearly(ticks[1:], returns),
        "stress_2x_dd_pct": stress["max_drawdown_pct"],
        "stress_2x_turnover": stress["turnover"],
        **base,
        "stress_2x_return_pct": stress["return_pct"],
        "stress_2x_sharpe": stress["sharpe"],
        "stress_fee_2x_return_pct": fee_stress["return_pct"],
        "stress_slip_2x_return_pct": slip_stress["return_pct"],
        "stress_2x_insolvent": stress["insolvent"],
    }
    out["receipt_id"] = "cstr_" + fingerprint(out)[:12]
    return out
