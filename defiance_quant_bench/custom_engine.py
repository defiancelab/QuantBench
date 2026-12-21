"""Restricted quant Python engine and causal-prefix-verified strategy backtester.

Allows models to run real numpy/pandas/scipy/sklearn research over point-in-time clamped
market and execution tables, and to submit custom strategy code (`compute_weights`) that
is automatically verified for zero lookahead via a causal prefix test before execution.
"""
from __future__ import annotations

import copy
import math
import statistics
from typing import Any, Callable, Mapping, Sequence

from .common import fingerprint, iso, require


class CausalLeakError(ValueError):
    """Raised when a candidate strategy's weights at bar t depend on bars after t."""


FORBIDDEN_TOKENS: tuple[str, ...] = (
    "__import__",
    "__subclasses__",
    "__builtins__",
    "__globals__",
    "__code__",
    "__class__",
    "open(",
    "exec(",
    "eval(",
    "compile(",
    "globals(",
    "locals(",
    "getattr(",
    "setattr(",
    "delattr(",
    "os.",
    "sys.",
    "subprocess",
    "pathlib",
    "shutil",
    "socket",
    "urllib",
    "http.",
    "private_grader",
    "import os",
    "import sys",
    "import subprocess",
    "import pathlib",
    "import urllib",
    "import socket",
    "import shutil",
    "import importlib",
    "from os ",
    "from sys ",
    "from pathlib ",
    "from private_grader",
)

SAFE_BUILTINS: dict[str, Any] = {
    "abs": abs,
    "all": all,
    "any": any,
    "bool": bool,
    "dict": dict,
    "divmod": divmod,
    "enumerate": enumerate,
    "filter": filter,
    "float": float,
    "int": int,
    "isinstance": isinstance,
    "iter": iter,
    "len": len,
    "list": list,
    "map": map,
    "max": max,
    "min": min,
    "next": next,
    "pow": pow,
    "range": range,
    "reversed": reversed,
    "round": round,
    "set": set,
    "slice": slice,
    "sorted": sorted,
    "str": str,
    "sum": sum,
    "tuple": tuple,
    "zip": zip,
    "Exception": Exception,
    "IndexError": IndexError,
    "KeyError": KeyError,
    "TypeError": TypeError,
    "ValueError": ValueError,
    "ZeroDivisionError": ZeroDivisionError,
}


def _check_safe_code(code: str) -> None:
    require(isinstance(code, str) and 1 <= len(code) <= 25_000, "Code length out of bounds")
    for tok in FORBIDDEN_TOKENS:
        if tok in code:
            raise ValueError(f"Disallowed token in quant sandbox: {tok}")


def _optional_quant_libs() -> dict[str, Any]:
    libs: dict[str, Any] = {"math": math, "statistics": statistics}
    for alias, mod_name in (("np", "numpy"), ("pd", "pandas")):
        try:
            libs[alias] = __import__(mod_name)
            libs[mod_name] = libs[alias]
        except Exception:
            pass
    return libs


def run_quant_python(
    code: str,
    *,
    observations: Mapping[str, Any],
    load_table_fn: Callable[[str], Any],
    list_tables_fn: Callable[[], list[str]],
) -> dict[str, Any]:
    """Execute read-only research Python with numpy/pandas + clamped `load_table(name)`."""
    _check_safe_code(code)
    env: dict[str, Any] = {
        "__builtins__": SAFE_BUILTINS,
        **_optional_quant_libs(),
        "obs": copy.deepcopy(dict(observations)),
        "load_table": load_table_fn,
        "list_tables": list_tables_fn,
        "result": None,
    }
    exec(compile(code, "<quant_sandbox>", "exec"), env, env)  # noqa: S102
    res = env.get("result")
    return {"result": _json_safe(res)}


def _json_safe(val: Any, depth: int = 0) -> Any:
    if depth > 6:
        return str(val)
    if val is None or isinstance(val, (bool, int, str)):
        return val
    if isinstance(val, float):
        return None if not math.isfinite(val) else round(val, 8)
    if hasattr(val, "item") and callable(val.item):
        try:
            return _json_safe(val.item(), depth + 1)
        except Exception:
            pass
    if hasattr(val, "to_dict") and callable(val.to_dict):
        try:
            return _json_safe(val.head(50).to_dict(orient="records") if hasattr(val, "head") else val.to_dict(), depth + 1)
        except Exception:
            pass
    if isinstance(val, Mapping):
        return {str(k): _json_safe(v, depth + 1) for k, v in list(val.items())[:100]}
    if isinstance(val, (list, tuple)):
        return [_json_safe(x, depth + 1) for x in val[:200]]
    return str(val)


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
    annual_bars: float = 8760.0,
    engine_version: str = "defiance-custom-causal-v1",
    data_hash: str = "",
) -> dict[str, Any]:
    """Run candidate `compute_weights(bars)` with an automated causal prefix anti-lookahead test.

    1. Executes `compute_weights(bars_by_symbol)` on the full slice (warmup + window).
    2. Re-executes `compute_weights` on a truncated prefix (65% of bars) and verifies bit-level
       causality (`|w_full[i] - w_prefix[i]| <= 1e-6` for every bar `i` in the prefix).
    3. Replays strictly next-bar open-to-open returns with realistic fees, slippage, posted
       funding, leverage cap, 2x cost stress, and equal-weight buy-and-hold baseline comparison.
    """
    _check_safe_code(code)
    require(fee_bps >= 0 and slip_bps >= 0 and 0 < max_leverage <= 5.0, "Invalid cost or leverage bounds")
    syms = sorted(bars_by_symbol.keys())
    require(len(syms) >= 1, "At least one symbol is required")

    # Align all symbols to common timestamps so multi-asset portfolios never misalign clocks.
    common_ts = sorted(set.intersection(*(set(b["t"] for b in bars_by_symbol[s]) for s in syms)))
    require(len(common_ts) >= 40, f"Insufficient aligned bars ({len(common_ts)})")
    aligned: dict[str, list[dict[str, Any]]] = {
        s: [m[t] for m in ({b["t"]: b for b in bars_by_symbol[s]},) for t in common_ts]
        for s in syms
    }

    def _invoke(data: dict[str, list[dict[str, Any]]]) -> dict[str, list[float]]:
        env: dict[str, Any] = {"__builtins__": SAFE_BUILTINS, **_optional_quant_libs()}
        exec(compile(code, "<custom_strategy>", "exec"), env, env)  # noqa: S102
        fn = env.get("compute_weights")
        require(callable(fn), "Custom strategy code must define `def compute_weights(bars):`")
        raw_w = fn(copy.deepcopy(data))
        require(isinstance(raw_w, Mapping), "compute_weights must return a dict mapping symbol -> weight list")
        n = len(next(iter(data.values())))
        out: dict[str, list[float]] = {}
        for s in syms:
            seq = list(raw_w.get(s, [0.0] * n))
            require(len(seq) == n, f"Weight length mismatch for {s}: expected {n}, got {len(seq)}")
            cleaned: list[float] = []
            for x in seq:
                fx = float(x) if x is not None and math.isfinite(float(x)) else 0.0
                cleaned.append(fx)
            out[s] = cleaned
        return out

    w_full = _invoke(aligned)

    # Automated causal prefix check: removing future bars MUST NOT change past weights!
    prefix_n = max(30, int(len(common_ts) * 0.65))
    prefix_data = {s: aligned[s][:prefix_n] for s in syms}
    w_pref = _invoke(prefix_data)
    for s in syms:
        for i in range(prefix_n):
            if abs(w_full[s][i] - w_pref[s][i]) > 1e-6:
                raise CausalLeakError(
                    f"Lookahead leakage detected on {s} at bar {i}: full={w_full[s][i]:.6f} vs prefix={w_pref[s][i]:.6f}"
                )

    def _sim(cost_mult: float) -> dict[str, Any]:
        eq = 10_000.0
        peak = eq
        max_dd = 0.0
        bar_rets: list[float] = []
        total_fee = 0.0
        total_fund = 0.0
        turnover = 0.0
        trades = 0
        prev_w = {s: 0.0 for s in syms}
        fee_rate = (fee_bps + slip_bps) * cost_mult / 10_000.0

        # Equal-weight buy-and-hold reference on the exact same evaluation bars.
        bh_eq = 10_000.0
        bh_rets: list[float] = []

        for i in range(len(common_ts) - 2):
            t_dec = common_ts[i]
            if t_dec < win_start_ms or common_ts[i + 2] > win_end_ms:
                continue
            # Scale gross exposure down to max_leverage if exceeded.
            raw_sum = sum(abs(w_full[s][i]) for s in syms)
            scale = (max_leverage / raw_sum) if raw_sum > max_leverage else 1.0
            cur_w = {s: w_full[s][i] * scale for s in syms}

            step_gross = 0.0
            step_fund = 0.0
            step_turn = 0.0
            bh_step = 0.0
            for s in syms:
                dw = abs(cur_w[s] - prev_w[s])
                step_turn += dw
                if dw > 1e-4:
                    trades += 1
                p_in = float(aligned[s][i + 1]["open"])
                p_out = float(aligned[s][i + 2]["open"])
                r = (p_out - p_in) / p_in if p_in > 0 else 0.0
                step_gross += cur_w[s] * r
                bh_step += r / len(syms)
                f_rate = aligned[s][i + 1].get("funding")
                if f_rate is not None:
                    step_fund -= cur_w[s] * float(f_rate)

            step_cost = step_turn * fee_rate
            step_net = step_gross + step_fund - step_cost
            total_fee += eq * step_cost
            total_fund += eq * step_fund
            turnover += step_turn
            eq *= max(0.01, 1.0 + step_net)
            bh_eq *= max(0.01, 1.0 + bh_step)
            bar_rets.append(step_net)
            bh_rets.append(bh_step)
            if eq > peak:
                peak = eq
            dd = (peak - eq) / peak if peak > 0 else 0.0
            if dd > max_dd:
                max_dd = dd
            prev_w = cur_w

        def _sharpe(rs: list[float]) -> float:
            if len(rs) < 5:
                return 0.0
            mu = sum(rs) / len(rs)
            var = sum((x - mu) ** 2 for x in rs) / len(rs)
            sd = math.sqrt(var)
            return 0.0 if sd <= 1e-12 else round((mu / sd) * math.sqrt(annual_bars), 4)

        return {
            "final_equity": round(eq, 2),
            "return_pct": round((eq / 10_000.0 - 1.0) * 100.0, 4),
            "sharpe": _sharpe(bar_rets),
            "max_drawdown_pct": round(max_dd * 100.0, 4),
            "fee_and_slip_usd": round(total_fee, 2),
            "funding_usd": round(total_fund, 2),
            "turnover": round(turnover, 3),
            "rebalance_events": trades,
            "bars_evaluated": len(bar_rets),
            "bh_return_pct": round((bh_eq / 10_000.0 - 1.0) * 100.0, 4),
            "bh_sharpe": _sharpe(bh_rets),
        }

    base = _sim(1.0)
    stress = _sim(2.0)
    out = {
        "engine_version": engine_version,
        "data_hash": data_hash,
        "code_sha256": fingerprint({"code": code, "symbols": syms, "fee_bps": fee_bps, "slip_bps": slip_bps}),
        "causal_prefix_verified": True,
        "symbols": syms,
        "window": window,
        "from": iso(win_start_ms),
        "through": iso(win_end_ms),
        "fee_bps": fee_bps,
        "slip_bps": slip_bps,
        "max_leverage": max_leverage,
        **base,
        "stress_2x_return_pct": stress["return_pct"],
        "stress_2x_sharpe": stress["sharpe"],
    }
    out["receipt_id"] = "cstr_" + fingerprint(out)[:12]
    return out
