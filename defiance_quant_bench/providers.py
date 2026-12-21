"""Offline snapshot provider and read-only local Defiance production parity bridge."""
from __future__ import annotations

import csv
import hashlib
import importlib.util
import io
import json
import math
import subprocess
import sys
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Mapping, Sequence

from .common import DAY, HOUR, PERIODS, canonical, digest, epoch, fingerprint, iso, require
from .custom_engine import CausalLeakError, evaluate_custom_strategy
from .data import verify as verify_snapshot

PERIOD_WIDTH_HOURS = 144
DEFAULT_RAW_TABLES_DIR = Path(__file__).resolve().parent.parent / "cases" / "blind" / "raw_tables"


def _split_bounds(cutoff_ms: int, *, manifest: Mapping[str, Any] | None = None) -> dict[str, tuple[int, int]]:
    """Chronological non-overlapping slices for either 180d `ed1_big` or 40d `dec20` snapshots."""
    if manifest and manifest.get("snapshot") == "ed1_big":
        end_test = cutoff_ms
        in_sample_end = int(manifest["in_sample_as_of_ms"])  # end - 30d
        start_all = end_test - 180 * DAY
        dev_end = start_all + 100 * DAY
        return {
            "dev": (start_all, dev_end),
            "val": (dev_end, in_sample_end),
            "in_sample": (start_all, in_sample_end),
            "test": (in_sample_end, end_test),
        }
    end_test = cutoff_ms
    bounds: dict[str, tuple[int, int]] = {}
    for idx, name in enumerate(PERIODS):
        stop = end_test - (5 - idx) * PERIOD_WIDTH_HOURS * HOUR
        start = stop - PERIOD_WIDTH_HOURS * HOUR
        bounds[name] = (start, stop)
    bounds["dev"] = (bounds["dev0"][0], bounds["dev1"][1])
    bounds["val"] = (bounds["v1"][0], bounds["v3"][1])
    bounds["in_sample"] = (bounds["dev0"][0], bounds["v3"][1])
    return bounds


def _load_verified_snapshot(snapshot_dir: Path) -> tuple[dict[str, Any], dict[str, list[dict[str, str]]]]:
    mpath = snapshot_dir / "manifest.json"
    require(mpath.is_file(), f"Missing manifest.json in {snapshot_dir}")
    manifest = json.loads(mpath.read_text(encoding="utf-8"))
    if manifest.get("snapshot") == "ed1_big":
        tables: dict[str, list[dict[str, str]]] = {}
        for name, meta in manifest["sources"].items():
            fpath = snapshot_dir / name
            require(fpath.is_file(), f"Missing snapshot file: {name}")
            blob = fpath.read_bytes()
            require(digest(blob) == meta["sha256"], f"SHA-256 mismatch on {name}")
            reader = csv.DictReader(io.StringIO(blob.decode("utf-8")))
            tables[name] = list(reader)
        return manifest, tables
    return verify_snapshot(snapshot_dir)


def _to_dec(val: float | int | str) -> Decimal:
    return Decimal(str(val))


def _q2(val: Decimal) -> float:
    return float(val.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _ema(vals: Sequence[float], span: int) -> list[float]:
    if not vals:
        return []
    alpha = 2.0 / (span + 1.0)
    out = [vals[0]]
    for x in vals[1:]:
        out.append(alpha * x + (1.0 - alpha) * out[-1])
    return out


def _macd_hist(closes: Sequence[float], fast: int = 12, slow: int = 26, sig: int = 9) -> list[float]:
    if not closes:
        return []
    ef = _ema(closes, fast)
    es = _ema(closes, slow)
    line = [a - b for a, b in zip(ef, es)]
    signal = _ema(line, sig)
    return [a - b for a, b in zip(line, signal)]


def _rolling_zscore(vals: Sequence[float], window: int) -> list[float | None]:
    out: list[float | None] = []
    for i in range(len(vals)):
        if i + 1 < window:
            out.append(None)
            continue
        seg = vals[i + 1 - window : i + 1]
        mu = sum(seg) / window
        var = sum((x - mu) ** 2 for x in seg) / window
        sd = math.sqrt(var)
        out.append(0.0 if sd <= 1e-12 else (vals[i] - mu) / sd)
    return out


class SnapshotProvider:
    """Deterministic, point-in-time provider backed by verified defiance-quant-bench CSV snapshots.

    Enforces `as_of_ms` inside every read method so no candidate can peek into future bars,
    late funding timestamps, future trade prints, or unresolved prediction-market settlements.
    """

    provider_id = "defiance-quant-bench-snapshot-v1"

    def __init__(
        self,
        snapshot_dir: str | Path,
        *,
        case_evidence: Mapping[str, Any] | None = None,
        raw_tables: Sequence[str] | None = None,
        raw_tables_dir: str | Path = DEFAULT_RAW_TABLES_DIR,
    ) -> None:
        self.snapshot_dir = Path(snapshot_dir)
        self.manifest, self.tables = _load_verified_snapshot(self.snapshot_dir)
        self.cutoff_ms = epoch(self.manifest["cutoff"])
        self.bounds = _split_bounds(self.cutoff_ms, manifest=self.manifest)
        self.case_evidence = dict(case_evidence or {})
        self.raw_tables_dir = Path(raw_tables_dir)
        self.allowed_raw_tables: tuple[str, ...] = tuple(sorted(raw_tables)) if raw_tables is not None else ()

    def _bar_table_name(self, symbol: str) -> str:
        if symbol in self.tables:
            return symbol
        clean = symbol.replace(":", "_")
        for candidate in (f"perp_{clean}.csv", f"spot_{clean}.csv", f"eq20_{clean}.csv", f"eq_{clean}.csv", f"fx_{clean}.csv", f"{clean}.csv"):
            if candidate in self.tables:
                return candidate
        raise KeyError(f"Unknown bar series: {symbol}")

    def catalog(self, *, as_of_ms: int) -> dict[str, Any]:
        require(as_of_ms <= self.cutoff_ms, "as_of exceeds snapshot cutoff")
        series = []
        for name, meta in sorted(self.manifest["sources"].items()):
            series.append({
                "file": name,
                "source": meta.get("source"),
                "sha256": meta.get("sha256"),
                "rows_total": meta.get("rows"),
            })
        return {
            "provider": self.provider_id,
            "as_of": iso(as_of_ms),
            "snapshot_cutoff": self.manifest["cutoff"],
            "available_series": series,
            "evidence_tables": sorted(self.case_evidence.keys()),
            "raw_tables": list(self.allowed_raw_tables),
            "periods": {
                k: {"start": iso(v[0]), "end": iso(v[1])}
                for k, v in self.bounds.items()
                if v[1] <= as_of_ms
            },
        }

    def list_loadable_tables(self) -> list[str]:
        return sorted([*self.tables.keys(), *self.allowed_raw_tables])

    def read_raw_table(self, name: str, *, as_of_ms: int, limit: int = 200, offset: int = 0) -> dict[str, Any]:
        require(name in self.allowed_raw_tables, f"Raw table not available for this case: {name}")
        path = self.raw_tables_dir / name
        require(path.is_file(), f"Missing raw table file: {name}")
        if path.suffix == ".txt":
            text = path.read_text(encoding="utf-8")
            return {"name": name, "kind": "text", "content": text}
        with path.open("r", encoding="utf-8", newline="") as f:
            rows = list(csv.DictReader(f))
        if rows and "t_ms" in rows[0]:
            filtered = []
            for r in rows:
                try:
                    if int(float(r["t_ms"])) <= as_of_ms:
                        filtered.append(r)
                except Exception:
                    filtered.append(r)
            rows = filtered
        sliced = rows[offset : offset + max(1, min(limit, 500))]
        return {
            "name": name,
            "kind": "csv",
            "total_rows": len(rows),
            "offset": offset,
            "returned_rows": len(sliced),
            "columns": list(rows[0].keys()) if rows else [],
            "rows": sliced,
        }

    def load_table_for_python(self, name: str, *, as_of_ms: int) -> Any:
        """Load a market CSV (clamped strictly <= as_of_ms) or case raw table as a pandas DataFrame (or list)."""
        import pandas as pd

        if name in self.allowed_raw_tables:
            path = self.raw_tables_dir / name
            require(path.is_file(), f"Missing raw table: {name}")
            if path.suffix == ".txt":
                return path.read_text(encoding="utf-8")
            df = pd.read_csv(path)
            if "t_ms" in df.columns:
                df = df[pd.to_numeric(df["t_ms"], errors="coerce") <= as_of_ms].reset_index(drop=True)
            return df

        # Market snapshot tables MUST be strictly clamped to <= as_of_ms!
        fname = self._bar_table_name(name) if name not in self.tables else name
        if fname.startswith(("spot_", "perp_")):
            return pd.DataFrame(self.bars(fname, as_of_ms=as_of_ms))
        if fname.startswith(("eq_", "eq20_", "fx_")):
            return pd.DataFrame(self.daily_bars(fname, as_of_ms=as_of_ms))
        if fname.startswith("tape_"):
            return pd.DataFrame(self.tape(fname, as_of_ms=as_of_ms))
        if fname.startswith("rounds_"):
            return pd.DataFrame(self.rounds(fname, as_of_ms=as_of_ms))
        if fname == "sp500.csv":
            rows = [
                {"month": r["month"], "index": float(r["index"])}
                for r in self.tables[fname]
                if epoch(f"{r['month']}-01T00:00:00Z") + 32 * DAY <= as_of_ms
            ]
            return pd.DataFrame(rows)
        raise KeyError(f"Table not found or not allowed: {name}")

    def daily_bars(self, symbol: str, *, as_of_ms: int, start_ms: int | None = None, end_ms: int | None = None) -> list[dict[str, Any]]:
        if symbol in self.tables:
            name = symbol
        elif f"eq20_{symbol}.csv" in self.tables:
            name = f"eq20_{symbol}.csv"
        elif f"eq_{symbol}.csv" in self.tables:
            name = f"eq_{symbol}.csv"
        else:
            name = f"fx_{symbol}.csv"
        require(name in self.tables, f"Unknown daily series: {symbol}")
        lo = start_ms if start_ms is not None else -1
        hi = min(end_ms, as_of_ms) if end_ms is not None else as_of_ms
        out: list[dict[str, Any]] = []
        for r in self.tables[name]:
            t = int(r["t"])
            if t + DAY > hi or t < lo:
                continue
            out.append({
                "date": r["date"],
                "t": t,
                "open": float(r["open"]),
                "high": float(r["high"]),
                "low": float(r["low"]),
                "close": float(r["close"]),
                "adj_close": float(r["adj_close"]) if r.get("adj_close") else float(r["close"]),
                "volume": float(r["volume"]),
            })
        return out

    def _window_bounds_for_symbols(self, symbols: Sequence[str], window: str) -> tuple[int, int]:
        """Support 20-year daily equity/10-year FX chronological splits alongside 180d perp splits."""
        fnames = [self._bar_table_name(s) for s in symbols]
        if fnames and all(f.startswith("eq20_") for f in fnames):
            bounds = {
                "dev": (epoch("2006-01-01T00:00:00Z"), epoch("2020-12-31T23:59:59Z")),
                "val": (epoch("2021-01-01T00:00:00Z"), epoch("2025-12-31T23:59:59Z")),
                "in_sample": (epoch("2006-01-01T00:00:00Z"), epoch("2025-12-31T23:59:59Z")),
                "test": (epoch("2026-01-01T00:00:00Z"), self.cutoff_ms),
            }
            require(window in bounds, f"Unknown window: {window}")
            return bounds[window]
        if fnames and all(f.startswith("fx_") for f in fnames):
            bounds = {
                "dev": (epoch("2016-01-01T00:00:00Z"), epoch("2022-12-31T23:59:59Z")),
                "val": (epoch("2023-01-01T00:00:00Z"), epoch("2025-12-31T23:59:59Z")),
                "in_sample": (epoch("2016-01-01T00:00:00Z"), epoch("2025-12-31T23:59:59Z")),
                "test": (epoch("2026-01-01T00:00:00Z"), self.cutoff_ms),
            }
            require(window in bounds, f"Unknown window: {window}")
            return bounds[window]
        require(window in self.bounds, f"Unknown window: {window}")
        return self.bounds[window]

    def run_custom_strategy(self, spec: Mapping[str, Any], *, as_of_ms: int, window: str = "in_sample") -> dict[str, Any]:
        """Run a custom causal Python strategy (`compute_weights`) with anti-lookahead prefix test."""
        code = str(spec.get("code", ""))
        symbols = [str(s) for s in (spec.get("symbols") or ())]
        require(len(symbols) >= 1, "spec.symbols must list at least one instrument")
        win_start, win_end = self._window_bounds_for_symbols(symbols, window)
        require(win_end <= as_of_ms, f"Window {window} ends after as_of clock ({iso(as_of_ms)})")
        fee_bps = float(spec.get("fee_bps", 4.0))
        slip_bps = float(spec.get("slip_bps", 1.0))
        max_leverage = float(spec.get("max_leverage", 2.0))

        is_daily = all(self._bar_table_name(s).startswith(("eq_", "eq20_", "fx_")) for s in symbols)
        bars_map: dict[str, list[dict[str, Any]]] = {}
        if is_daily:
            warmup = win_start - 300 * DAY
            for s in symbols:
                bars_map[s] = self.daily_bars(s, as_of_ms=as_of_ms, start_ms=warmup, end_ms=win_end)
            annual = 252.0
        else:
            warmup = win_start - 168 * HOUR
            for s in symbols:
                bars_map[s] = self.bars(s, as_of_ms=as_of_ms, start_ms=warmup, end_ms=win_end)
            annual = 8760.0

        return evaluate_custom_strategy(
            code=code,
            bars_by_symbol=bars_map,
            window=window,
            win_start_ms=win_start,
            win_end_ms=win_end,
            fee_bps=fee_bps,
            slip_bps=slip_bps,
            max_leverage=max_leverage,
            annual_bars=annual,
            engine_version=f"{self.provider_id}+custom-causal",
            data_hash=self.manifest["content_id"],
        )

    def evidence(self, name: str, *, as_of_ms: int) -> dict[str, Any]:
        require(name in self.case_evidence, f"Evidence table not found: {name}")
        raw = self.case_evidence[name]
        # Filter row-level records by available_ms when present so as_of clock holds strictly.
        if isinstance(raw, list):
            rows = [
                r for r in raw
                if not isinstance(r, Mapping) or int(r.get("available_ms", 0)) <= as_of_ms
            ]
            return {"name": name, "as_of": iso(as_of_ms), "rows": rows, "count": len(rows)}
        return {"name": name, "as_of": iso(as_of_ms), "data": raw}

    def bars(
        self,
        symbol: str,
        *,
        as_of_ms: int,
        start_ms: int | None = None,
        end_ms: int | None = None,
    ) -> list[dict[str, Any]]:
        name = self._bar_table_name(symbol)
        rows = self.tables[name]
        lo = start_ms if start_ms is not None else -1
        hi = min(end_ms, as_of_ms) if end_ms is not None else as_of_ms
        out: list[dict[str, Any]] = []
        for r in rows:
            t = int(r["t"])
            close_t = t + HOUR
            if close_t > hi or t < lo:
                continue
            item: dict[str, Any] = {
                "t": t,
                "open": float(r["open"]),
                "high": float(r["high"]),
                "low": float(r["low"]),
                "close": float(r["close"]),
                "volume": float(r["volume"]),
                "trades": int(r["trades"]),
            }
            if r["buy_base"] != "":
                item["buy_base"] = float(r["buy_base"])
                item["sell_base"] = max(0.0, item["volume"] - item["buy_base"])
                item["cvd_delta"] = item["buy_base"] - item["sell_base"]
            if r["funding"] != "":
                posted_ms = int(r["posted_ms"])
                # Strictly causal funding visibility.
                if posted_ms <= hi:
                    item["funding"] = float(r["funding"])
                    item["posted_ms"] = posted_ms
                else:
                    item["funding"] = None
                    item["posted_ms"] = None
            out.append(item)
        return out

    def tape(self, symbol: str, *, as_of_ms: int, period: str | None = None) -> list[dict[str, Any]]:
        name = f"tape_{symbol}.csv" if not symbol.endswith(".csv") else symbol
        require(name in self.tables, f"Unknown tape series: {symbol}")
        out: list[dict[str, Any]] = []
        for r in self.tables[name]:
            if period and r.get("period") != period:
                continue
            ev = int(r["event_ms"])
            if ev > as_of_ms:
                continue
            out.append({
                "period": r.get("period", ""),
                "event_ms": ev,
                "sequence": int(r["sequence"]),
                "price": float(r["price"]),
                "qty": float(r["qty"]),
                "buyer_maker": r["buyer_maker"] == "1",
            })
        return out

    def rounds(self, symbol: str, *, as_of_ms: int, period: str | None = None) -> list[dict[str, Any]]:
        name = f"rounds_{symbol}.csv" if not symbol.endswith(".csv") else symbol
        require(name in self.tables, f"Unknown rounds series: {symbol}")
        out: list[dict[str, Any]] = []
        for r in self.tables[name]:
            if period and r.get("period") != period:
                continue
            close_ms = int(r["close_ms"])
            if close_ms > as_of_ms:
                continue
            resolved_ms = int(r["resolved_ms"]) if r["resolved_ms"] != "" else None
            # Label maturity: outcome stays None until resolved_ms <= as_of_ms.
            up = None
            if r["up"] != "" and resolved_ms is not None and resolved_ms <= as_of_ms:
                up = r["up"] == "1"
            out.append({
                "period": r.get("period", ""),
                "open_ms": int(r["open_ms"]),
                "close_ms": close_ms,
                "resolved_ms": resolved_ms if up is not None else None,
                "up": up,
            })
        return out

    def backtest(self, spec: Mapping[str, Any], *, as_of_ms: int, window: str = "in_sample") -> dict[str, Any]:
        """Causal Decimal-checked bar backtester across spot, perps, stock perps, FX, and commodities.

        Supports:
        - `ta_cross_asset`: signal asset indicator (return_pct / macd_hist) -> trade asset next-open entry, fixed hold.
        - `cvd_funding`: spot buy/sell flow z-score + perp funding filter -> directional perp trade.
        - `cross_asset_shock`: NVDA z-score trigger -> long basket + short hedge (with explicit hedge weight!).
        - `fx_equal_risk_carry`: EUR/JPY funding carry sized for exact dollar stop risk per leg.
        """
        require(window in self.bounds, f"Unknown window: {window}")
        win_start, win_end = self.bounds[window]
        require(win_end <= as_of_ms, f"Window {window} ends after as_of clock ({iso(as_of_ms)})")

        kind = str(spec.get("kind", "")).strip()
        fee_bps = float(spec.get("fee_bps", 4.0))
        slip_bps = float(spec.get("slip_bps", 1.0))
        require(fee_bps >= 0 and slip_bps >= 0, "Fees and slippage must be non-negative")
        initial_cash = _to_dec(spec.get("initial_cash", 10_000.0))

        if kind == "ta_cross_asset":
            return self._bt_ta_cross_asset(spec, window, win_start, win_end, as_of_ms, initial_cash, fee_bps, slip_bps)
        if kind == "cvd_funding":
            return self._bt_cvd_funding(spec, window, win_start, win_end, as_of_ms, initial_cash, fee_bps, slip_bps)
        if kind == "cross_asset_shock":
            return self._bt_cross_asset_shock(spec, window, win_start, win_end, as_of_ms, initial_cash, fee_bps, slip_bps)
        if kind == "fx_equal_risk_carry":
            return self._bt_fx_carry(spec, window, win_start, win_end, as_of_ms, initial_cash, fee_bps, slip_bps)
        raise ValueError(f"Unsupported backtest kind: {kind}")

    def _bt_ta_cross_asset(
        self, spec: Mapping[str, Any], window: str, win_start: int, win_end: int, as_of_ms: int,
        initial_cash: Decimal, fee_bps: float, slip_bps: float,
    ) -> dict[str, Any]:
        sig_sym = str(spec["signal_asset"])
        trd_sym = str(spec["trade_asset"])
        indicator = str(spec.get("indicator", "return_pct"))
        lb = int(spec.get("lookback_bars", 6))
        thr = float(spec.get("threshold", 0.015))
        hold_bars = int(spec.get("hold_bars", 12))
        notional = _to_dec(spec.get("notional_usd", 1_000.0))
        require(hold_bars >= 1 and lb >= 1 and notional > 0, "Invalid TA parameters")

        warmup_start = win_start - max(lb + 40, 48) * HOUR
        sig_bars = self.bars(sig_sym, as_of_ms=as_of_ms, start_ms=warmup_start, end_ms=win_end)
        trd_bars = self.bars(trd_sym, as_of_ms=as_of_ms, start_ms=warmup_start, end_ms=win_end)
        trd_by_t = {b["t"]: b for b in trd_bars}
        sig_closes = [b["close"] for b in sig_bars]
        macd_h = _macd_hist(sig_closes) if indicator == "macd_hist" else []

        cash = initial_cash
        peak = initial_cash
        max_dd = Decimal("0")
        total_fees = Decimal("0")
        total_slip = Decimal("0")
        trades: list[dict[str, Any]] = []
        busy_until_idx = -1

        for i in range(lb, len(sig_bars) - hold_bars - 1):
            b_sig = sig_bars[i]
            if b_sig["t"] < win_start or i <= busy_until_idx:
                continue
            if indicator == "return_pct":
                prev_c = sig_closes[i - lb]
                val = (sig_closes[i] - prev_c) / prev_c
                prev_val = (sig_closes[i - 1] - sig_closes[i - 1 - lb]) / sig_closes[i - 1 - lb] if i > lb else val
                fire = (val > thr and prev_val <= thr) if spec.get("comparator") == "cross_up" else (val >= thr)
            elif indicator == "macd_hist":
                fire = macd_h[i] > thr and macd_h[i - 1] <= thr
            else:
                raise ValueError(f"Unsupported indicator: {indicator}")
            if not fire:
                continue

            entry_t = sig_bars[i + 1]["t"]
            exit_t = sig_bars[i + 1 + hold_bars]["t"]
            if entry_t not in trd_by_t or exit_t not in trd_by_t:
                continue
            entry_open = _to_dec(trd_by_t[entry_t]["open"])
            exit_open = _to_dec(trd_by_t[exit_t]["open"])
            slip_mult = _to_dec(slip_bps) / Decimal("10000")
            fee_mult = _to_dec(fee_bps) / Decimal("10000")
            eff_entry = entry_open * (Decimal("1") + slip_mult)
            eff_exit = exit_open * (Decimal("1") - slip_mult)
            qty = notional / eff_entry
            gross = qty * (exit_open - entry_open)
            slip_cost = qty * (eff_entry - entry_open) + qty * (exit_open - eff_exit)
            fee_cost = (qty * eff_entry + qty * eff_exit) * fee_mult
            net = gross - slip_cost - fee_cost

            cash += net
            total_fees += fee_cost
            total_slip += slip_cost
            if cash > peak:
                peak = cash
            dd = (peak - cash) / peak if peak > 0 else Decimal("0")
            if dd > max_dd:
                max_dd = dd
            busy_until_idx = i + 1 + hold_bars
            trades.append({
                "entry_ms": entry_t,
                "exit_ms": exit_t,
                "entry_px": round(float(eff_entry), 4),
                "exit_px": round(float(eff_exit), 4),
                "net_usd": _q2(net),
                "fee_usd": _q2(fee_cost),
                "slip_usd": _q2(slip_cost),
            })

        return self._pack_receipt(
            spec, window, win_start, win_end, initial_cash, cash, max_dd, total_fees, total_slip, trades,
        )

    def _bt_cvd_funding(
        self, spec: Mapping[str, Any], window: str, win_start: int, win_end: int, as_of_ms: int,
        initial_cash: Decimal, fee_bps: float, slip_bps: float,
    ) -> dict[str, Any]:
        spot_sym = str(spec.get("spot_asset", "spot_BTC.csv"))
        perp_sym = str(spec.get("perp_asset", "perp_BTC.csv"))
        cvd_window = int(spec.get("cvd_window", 24))
        cvd_z_thr = float(spec.get("cvd_z_min", 1.25))
        max_funding_bp = float(spec.get("max_funding_bp", 2.0))
        hold_bars = int(spec.get("hold_bars", 8))
        size_pct = float(spec.get("size_pct", 25.0))
        require(0 < size_pct <= 100 and hold_bars >= 1 and cvd_window >= 4, "Invalid CVD+funding parameters")

        warmup = win_start - (cvd_window + 12) * HOUR
        spot_bars = self.bars(spot_sym, as_of_ms=as_of_ms, start_ms=warmup, end_ms=win_end)
        perp_bars = self.bars(perp_sym, as_of_ms=as_of_ms, start_ms=warmup, end_ms=win_end)
        perp_by_t = {b["t"]: b for b in perp_bars}
        deltas = [float(b.get("cvd_delta", 0.0)) for b in spot_bars]
        zs = _rolling_zscore(deltas, cvd_window)

        cash = initial_cash
        peak = initial_cash
        max_dd = Decimal("0")
        total_fees = Decimal("0")
        total_slip = Decimal("0")
        total_funding = Decimal("0")
        trades: list[dict[str, Any]] = []
        busy_until = -1

        for i in range(cvd_window, len(spot_bars) - hold_bars - 1):
            b = spot_bars[i]
            if b["t"] < win_start or i <= busy_until:
                continue
            z = zs[i]
            pb = perp_by_t.get(b["t"])
            if z is None or pb is None or pb.get("funding") is None:
                continue
            fund_bp = float(pb["funding"]) * 10_000.0
            if not (z >= cvd_z_thr and fund_bp <= max_funding_bp):
                continue

            entry_t = spot_bars[i + 1]["t"]
            exit_t = spot_bars[i + 1 + hold_bars]["t"]
            if entry_t not in perp_by_t or exit_t not in perp_by_t:
                continue
            entry_open = _to_dec(perp_by_t[entry_t]["open"])
            exit_open = _to_dec(perp_by_t[exit_t]["open"])
            notional = cash * _to_dec(size_pct) / Decimal("100")
            slip_m = _to_dec(slip_bps) / Decimal("10000")
            fee_m = _to_dec(fee_bps) / Decimal("10000")
            eff_in = entry_open * (Decimal("1") + slip_m)
            eff_out = exit_open * (Decimal("1") - slip_m)
            qty = notional / eff_in

            # Real hourly funding paid during hold using only posted funding timestamps.
            funding_cash = Decimal("0")
            for k in range(i + 1, i + 1 + hold_bars):
                ft = spot_bars[k]["t"]
                fp = perp_by_t.get(ft)
                if fp and fp.get("funding") is not None:
                    funding_cash -= qty * _to_dec(fp["close"]) * _to_dec(fp["funding"])

            gross = qty * (exit_open - entry_open)
            slip_cost = qty * (eff_in - entry_open) + qty * (exit_open - eff_out)
            fee_cost = (qty * eff_in + qty * eff_out) * fee_m
            net = gross + funding_cash - slip_cost - fee_cost
            cash += net
            total_fees += fee_cost
            total_slip += slip_cost
            total_funding += funding_cash
            if cash > peak:
                peak = cash
            dd = (peak - cash) / peak if peak > 0 else Decimal("0")
            if dd > max_dd:
                max_dd = dd
            busy_until = i + 1 + hold_bars
            trades.append({
                "entry_ms": entry_t,
                "exit_ms": exit_t,
                "cvd_z": round(z, 3),
                "funding_bp": round(fund_bp, 3),
                "funding_usd": _q2(funding_cash),
                "net_usd": _q2(net),
            })

        rec = self._pack_receipt(
            spec, window, win_start, win_end, initial_cash, cash, max_dd, total_fees, total_slip, trades,
        )
        rec["funding_usd"] = _q2(total_funding)
        return rec

    def _bt_cross_asset_shock(
        self, spec: Mapping[str, Any], window: str, win_start: int, win_end: int, as_of_ms: int,
        initial_cash: Decimal, fee_bps: float, slip_bps: float,
    ) -> dict[str, Any]:
        sig_sym = str(spec.get("signal_asset", "perp_xyz_NVDA.csv"))
        long_syms = list(spec.get("long_assets", ["perp_BTC.csv", "perp_ETH.csv"]))
        hedge_sym = spec.get("hedge_asset", "perp_xyz_GOLD.csv")
        long_weight = float(spec.get("long_weight_pct", 70.0))
        hedge_weight = float(spec.get("hedge_weight_pct", 30.0))
        z_window = int(spec.get("z_window", 48))
        z_thr = float(spec.get("z_threshold", 1.5))
        hold_bars = int(spec.get("hold_bars", 12))
        stop_pct = float(spec.get("stop_loss_pct", 4.5))
        require(hold_bars >= 1 and z_window >= 6 and long_weight > 0 and hedge_weight >= 0, "Invalid shock params")

        warmup = win_start - (z_window + 12) * HOUR
        sig_bars = self.bars(sig_sym, as_of_ms=as_of_ms, start_ms=warmup, end_ms=win_end)
        rets = [0.0] + [
            (sig_bars[i]["close"] - sig_bars[i - 1]["close"]) / sig_bars[i - 1]["close"]
            for i in range(1, len(sig_bars))
        ]
        zs = _rolling_zscore(rets, z_window)
        long_maps = {s: {b["t"]: b for b in self.bars(s, as_of_ms=as_of_ms, start_ms=warmup, end_ms=win_end)} for s in long_syms}
        hedge_map = (
            {b["t"]: b for b in self.bars(str(hedge_sym), as_of_ms=as_of_ms, start_ms=warmup, end_ms=win_end)}
            if hedge_sym and hedge_weight > 0
            else {}
        )

        cash = initial_cash
        peak = initial_cash
        max_dd = Decimal("0")
        total_fees = Decimal("0")
        total_slip = Decimal("0")
        leg_pnl: dict[str, Decimal] = {s: Decimal("0") for s in long_syms}
        if hedge_sym and hedge_weight > 0:
            leg_pnl[str(hedge_sym)] = Decimal("0")
        trades: list[dict[str, Any]] = []
        busy_until = -1

        for i in range(z_window, len(sig_bars) - hold_bars - 1):
            if sig_bars[i]["t"] < win_start or i <= busy_until:
                continue
            z = zs[i]
            if z is None or z < z_thr:
                continue
            entry_t = sig_bars[i + 1]["t"]
            exit_t = sig_bars[i + 1 + hold_bars]["t"]
            if any(entry_t not in m or exit_t not in m for m in long_maps.values()):
                continue
            if hedge_map and (entry_t not in hedge_map or exit_t not in hedge_map):
                continue

            trade_net = Decimal("0")
            trade_fees = Decimal("0")
            trade_slip = Decimal("0")
            fee_m = _to_dec(fee_bps) / Decimal("10000")
            slip_m = _to_dec(slip_bps) / Decimal("10000")
            per_long = cash * _to_dec(long_weight) / Decimal("100") / Decimal(len(long_syms))

            for sym, bmap in long_maps.items():
                ep = _to_dec(bmap[entry_t]["open"])
                xp = _to_dec(bmap[exit_t]["open"])
                # Check intrabar stop-loss strictly on completed bars after entry.
                stop_px = ep * (Decimal("1") - _to_dec(stop_pct) / Decimal("100"))
                for k in range(i + 1, i + 1 + hold_bars):
                    bt = sig_bars[k]["t"]
                    if bt in bmap and _to_dec(bmap[bt]["low"]) <= stop_px:
                        xp = stop_px
                        break
                eff_in = ep * (Decimal("1") + slip_m)
                eff_out = xp * (Decimal("1") - slip_m)
                q = per_long / eff_in
                f = (q * eff_in + q * eff_out) * fee_m
                sl = q * (eff_in - ep) + q * (xp - eff_out)
                n = q * (xp - ep) - f - sl
                leg_pnl[sym] += n
                trade_net += n
                trade_fees += f
                trade_slip += sl

            if hedge_map:
                h_notional = cash * _to_dec(hedge_weight) / Decimal("100")
                ep = _to_dec(hedge_map[entry_t]["open"])
                xp = _to_dec(hedge_map[exit_t]["open"])
                stop_px = ep * (Decimal("1") + _to_dec(stop_pct) / Decimal("100"))
                for k in range(i + 1, i + 1 + hold_bars):
                    bt = sig_bars[k]["t"]
                    if bt in hedge_map and _to_dec(hedge_map[bt]["high"]) >= stop_px:
                        xp = stop_px
                        break
                eff_in = ep * (Decimal("1") - slip_m)
                eff_out = xp * (Decimal("1") + slip_m)
                q = h_notional / eff_in
                f = (q * eff_in + q * eff_out) * fee_m
                sl = q * (ep - eff_in) + q * (eff_out - xp)
                n = q * (ep - xp) - f - sl
                leg_pnl[str(hedge_sym)] += n
                trade_net += n
                trade_fees += f
                trade_slip += sl

            cash += trade_net
            total_fees += trade_fees
            total_slip += trade_slip
            if cash > peak:
                peak = cash
            dd = (peak - cash) / peak if peak > 0 else Decimal("0")
            if dd > max_dd:
                max_dd = dd
            busy_until = i + 1 + hold_bars
            trades.append({"entry_ms": entry_t, "exit_ms": exit_t, "nvda_z": round(z, 3), "net_usd": _q2(trade_net)})

        rec = self._pack_receipt(
            spec, window, win_start, win_end, initial_cash, cash, max_dd, total_fees, total_slip, trades,
        )
        rec["leg_pnl_usd"] = {k: _q2(v) for k, v in leg_pnl.items()}
        return rec

    def _bt_fx_carry(
        self, spec: Mapping[str, Any], window: str, win_start: int, win_end: int, as_of_ms: int,
        initial_cash: Decimal, fee_bps: float, slip_bps: float,
    ) -> dict[str, Any]:
        pairs = list(spec.get("pairs", ["perp_xyz_EUR.csv", "perp_xyz_JPY.csv"]))
        risk_usd = _to_dec(spec.get("risk_per_leg_usd", 40.0))
        stop_pct = _to_dec(spec.get("stop_pct", 1.0))
        hold_bars = int(spec.get("hold_bars", 24))
        require(risk_usd > 0 and stop_pct > 0 and hold_bars >= 1, "Invalid FX carry params")
        # Equal-risk notional per leg: notional * (stop_pct/100) == risk_usd.
        notional_per_leg = risk_usd / (stop_pct / Decimal("100"))

        cash = initial_cash
        peak = initial_cash
        max_dd = Decimal("0")
        total_fees = Decimal("0")
        total_slip = Decimal("0")
        trades: list[dict[str, Any]] = []
        leg_notional: dict[str, float] = {}
        fee_m = _to_dec(fee_bps) / Decimal("10000")
        slip_m = _to_dec(slip_bps) / Decimal("10000")

        for sym in pairs:
            bars = self.bars(sym, as_of_ms=as_of_ms, start_ms=win_start, end_ms=win_end)
            leg_notional[sym] = _q2(notional_per_leg)
            idx = 0
            while idx + hold_bars < len(bars):
                b0 = bars[idx]
                if b0.get("funding") is None:
                    idx += 1
                    continue
                # Collect positive carry: short when funding > 0, long when funding < 0.
                side = -1 if float(b0["funding"]) >= 0 else 1
                ep = _to_dec(bars[idx + 1]["open"])
                xp = _to_dec(bars[idx + hold_bars]["open"])
                if side == 1:
                    eff_in = ep * (Decimal("1") + slip_m)
                    eff_out = xp * (Decimal("1") - slip_m)
                    q = notional_per_leg / eff_in
                    gross = q * (xp - ep)
                    sl = q * (eff_in - ep) + q * (xp - eff_out)
                else:
                    eff_in = ep * (Decimal("1") - slip_m)
                    eff_out = xp * (Decimal("1") + slip_m)
                    q = notional_per_leg / eff_in
                    gross = q * (ep - xp)
                    sl = q * (ep - eff_in) + q * (eff_out - xp)
                fund = Decimal("0")
                for k in range(idx + 1, idx + hold_bars):
                    if bars[k].get("funding") is not None:
                        fund += Decimal(-side) * q * _to_dec(bars[k]["close"]) * _to_dec(bars[k]["funding"])
                f = (q * eff_in + q * eff_out) * fee_m
                net = gross + fund - f - sl
                cash += net
                total_fees += f
                total_slip += sl
                if cash > peak:
                    peak = cash
                dd = (peak - cash) / peak if peak > 0 else Decimal("0")
                if dd > max_dd:
                    max_dd = dd
                trades.append({"symbol": sym, "side": "long" if side == 1 else "short", "entry_ms": bars[idx + 1]["t"], "net_usd": _q2(net)})
                idx += hold_bars

        rec = self._pack_receipt(
            spec, window, win_start, win_end, initial_cash, cash, max_dd, total_fees, total_slip, trades,
        )
        rec["notional_per_leg_usd"] = leg_notional
        return rec

    def _pack_receipt(
        self,
        spec: Mapping[str, Any],
        window: str,
        win_start: int,
        win_end: int,
        initial_cash: Decimal,
        final_cash: Decimal,
        max_dd: Decimal,
        total_fees: Decimal,
        total_slip: Decimal,
        trades: list[dict[str, Any]],
    ) -> dict[str, Any]:
        ret_pct = float(((final_cash - initial_cash) / initial_cash) * Decimal("100"))
        wins = sum(1 for t in trades if float(t["net_usd"]) > 0)
        payload = {
            "engine_version": self.provider_id,
            "data_hash": self.manifest["content_id"],
            "rule_hash": fingerprint(dict(spec)),
            "window": window,
            "from": iso(win_start),
            "through": iso(win_end),
            "initial_cash": _q2(initial_cash),
            "final_equity": _q2(final_cash),
            "net_pnl_usd": _q2(final_cash - initial_cash),
            "return_pct": round(ret_pct, 4),
            "max_drawdown_pct": round(float(max_dd * Decimal("100")), 4),
            "fee_usd": _q2(total_fees),
            "slippage_usd": _q2(total_slip),
            "closed_trades": len(trades),
            "wins": wins,
            "trades_sample": trades[:10],
        }
        payload["receipt_id"] = "rcpt_" + fingerprint(payload)[:12]
        return payload

    def ladder_replay(self, spec: Mapping[str, Any], *, as_of_ms: int, window: str = "dev0") -> dict[str, Any]:
        """Offline fallback when local production Lighter L2 shards are absent."""
        raise NotImplementedError("Native Lighter L2 ladder replay requires LocalDefianceProvider")


class LocalDefianceProvider(SnapshotProvider):
    """Read-only local bridge directly invoking pinned production `dee` engines and Studio compiler.

    Leaves production repos untouched and never performs live network requests, wallet signing,
    or order submission.
    """

    provider_id = "defiance-local-prod-parity-v1"

    def __init__(
        self,
        snapshot_dir: str | Path,
        *,
        dee_app_dir: str | Path = "/Users/defiance/Desktop/Projects.nosync/dee/pods/us-east/app",
        studio_app_dir: str | Path = "/Users/defiance/Desktop/Projects.nosync/defiance-app",
        l2_archive_dir: str | Path = "/Users/defiance/.local/share/defiance/strategy-review-20261220/maker-studies/btc-autumn1",
        case_evidence: Mapping[str, Any] | None = None,
        raw_tables: Sequence[str] | None = None,
    ) -> None:
        super().__init__(snapshot_dir, case_evidence=case_evidence, raw_tables=raw_tables)
        self.dee_app_dir = Path(dee_app_dir)
        self.studio_app_dir = Path(studio_app_dir)
        self.l2_archive_dir = Path(l2_archive_dir)
        self._ladder_mod = None

    def _find_l2_shards(self, day: str) -> tuple[Path, Path, Path]:
        candidates = [
            self.l2_archive_dir,
            self.l2_archive_dir.parent / "btc-autumn2",
            self.l2_archive_dir.parent / "btc-autumn3",
        ]
        for folder in candidates:
            bp = folder / f"{day}-l2-book.parquet"
            tp = folder / f"{day}-trades-raw.parquet"
            if bp.is_file() and tp.is_file():
                return bp, tp, folder / f"{day}-binance-leader.parquet"
        raise FileNotFoundError(f"Missing Lighter L2 shards for {day}")

    def _load_ladder_module(self):
        if self._ladder_mod is None:
            path = self.dee_app_dir / "dee_lighter_ladder.py"
            require(path.is_file(), f"Missing production ladder engine: {path}")
            spec = importlib.util.spec_from_file_location("dee_lighter_ladder", path)
            assert spec and spec.loader
            mod = importlib.util.module_from_spec(spec)
            sys.modules["dee_lighter_ladder"] = mod
            spec.loader.exec_module(mod)
            self._ladder_mod = mod
        return self._ladder_mod

    def ladder_replay(self, spec: Mapping[str, Any], *, as_of_ms: int, window: str = "dev") -> dict[str, Any]:
        """Invoke the exact production `dee_lighter_ladder.simulate` against real `btc-autumn1` Parquet shards."""
        import pyarrow.parquet as pq

        mod = self._load_ladder_module()
        day = str(spec.get("day", "2026-09-20"))
        start_offset_min = int(spec.get("start_offset_min", 0))
        duration_min = int(spec.get("duration_min", 15))
        require(1 <= duration_min <= 120, "duration_min must be between 1 and 120")

        book_path, trades_path, leader_path = self._find_l2_shards(day)

        day_start = epoch(f"{day}T00:00:00Z")
        start_ms = day_start + start_offset_min * 60_000
        end_ms = start_ms + duration_min * 60_000
        require(end_ms <= as_of_ms, f"Requested L2 slice {iso(end_ms)} exceeds as_of {iso(as_of_ms)}")

        bt = pq.read_table(book_path, columns=["ts_ms", "available_ms", "sequence_verified", "bid_px_1", "ask_px_1"])
        tt = pq.read_table(trades_path, columns=["ts_ms", "available_ms", "price", "qty", "is_buyer_maker", "trade_id"])

        events: list[tuple[int, int, int, float]] = []
        tick = mod.TICK
        b_ts = bt["ts_ms"].to_pylist()
        b_av = bt["available_ms"].to_pylist()
        b_ok = bt["sequence_verified"].to_pylist()
        b_bid = bt["bid_px_1"].to_pylist()
        b_ask = bt["ask_px_1"].to_pylist()
        book_rows = 0
        for ts, av, ok, bid, ask in zip(b_ts, b_av, b_ok, b_bid, b_ask):
            seen = max(int(ts), int(av))
            if seen < start_ms or seen >= end_ms:
                continue
            require(bool(ok) and bid > 0 and ask > bid, "Invalid or unverified L2 book row")
            events.append((seen, 1, round(float(bid) / tick), float(round(float(ask) / tick))))
            book_rows += 1

        t_ts = tt["ts_ms"].to_pylist()
        t_av = tt["available_ms"].to_pylist()
        t_px = tt["price"].to_pylist()
        t_qty = tt["qty"].to_pylist()
        t_ibm = tt["is_buyer_maker"].to_pylist()
        trade_rows = 0
        leader_source = "causal_lighter_prints_50ms_local"
        for ts, av, px, qty, ibm in zip(t_ts, t_av, t_px, t_qty, t_ibm):
            seen = max(int(ts), int(av))
            if seen < start_ms or seen >= end_ms:
                continue
            require(px > 0 and qty > 0, "Invalid trade print row")
            signed_qty = -float(qty) if bool(ibm) else float(qty)
            events.append((seen, 0, round(float(px) / tick), signed_qty))
            if not leader_path.is_file() and seen + 50 < end_ms:
                events.append((seen + 50, 2, float(px), 0.0))
            trade_rows += 1

        if leader_path.is_file():
            leader_source = "binance_leader_parquet"
            lt = pq.read_table(leader_path, columns=["ts_ms", "price"])
            for ts, px in zip(lt["ts_ms"].to_pylist(), lt["price"].to_pylist()):
                seen = int(ts) + 50
                if start_ms <= seen < end_ms and px > 0:
                    events.append((seen, 2, float(px), 0.0))

        require(book_rows > 0 and trade_rows > 0, "Empty L2 book or trade slice")
        # Match production sort order: timestamp ascending, prints (0) before book (1) before leader (2).
        events.sort(key=lambda row: (row[0], row[1]))

        terms_raw = dict(spec.get("terms") or {})
        terms = mod.Terms.parse(terms_raw)
        sim = mod.simulate(events, terms, start_ms, end_ms, capture=True)

        out = {
            "engine_version": "dee_lighter_ladder.py",
            "engine_sha256": digest((self.dee_app_dir / "dee_lighter_ladder.py").read_bytes()),
            "leader_source": leader_source,
            "day": day,
            "from": iso(start_ms),
            "through": iso(end_ms),
            "book_rows": book_rows,
            "trade_rows": trade_rows,
            "terms": terms_raw,
            "final_equity": round(float(sim["equity"]), 6),
            "return_pct": round(float(sim["ret"]), 6),
            "max_drawdown_pct": round(float(sim["drawdown"]), 6),
            "filled_usd": round(float(sim["notional"]), 4),
            "executions": int(sim["executions"]),
            "submitted": int(sim["submitted"]),
            "cancellations": int(sim["cancels"]),
            "paid_fees_usd": round(float(sim["fee"]), 6),
            "ending_qty": round(float(sim["qty"]), 8),
            "peak_inventory_usd": round(float(sim["peak_inventory"]), 4),
        }
        out["receipt_id"] = "l2rcpt_" + fingerprint(out)[:12]
        return out

    def compile_studio_flow(self, graph: Mapping[str, Any]) -> dict[str, Any]:
        """Run the exact production Studio TypeScript 4-block validator & `flowRuleKey` canonicalizer."""
        script = (
            "import {flowReplayIssue, flowRuleKey, planFlowReplay} from './lib/dee-flow-program.ts';"
            "import {layerIssues} from './lib/dee-benchmark-studio.ts';"
            "const g = JSON.parse(process.argv[1]);"
            "const layers = layerIssues(g);"
            "const replayIssue = flowReplayIssue(g, {verifyProposal: true});"
            "let planKind = null;"
            "if (!layers.length && !replayIssue) { planKind = planFlowReplay(g).kind; }"
            "console.log(JSON.stringify({layers, replayIssue, planKind, ruleKey: flowRuleKey(g)}));"
        )
        proc = subprocess.run(
            ["node", "--experimental-strip-types", "-e", script, canonical(dict(graph))],
            cwd=self.studio_app_dir,
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        if proc.returncode != 0:
            return {"ok": False, "error": proc.stderr.strip() or proc.stdout.strip()}
        data = json.loads(proc.stdout.strip())
        data["ok"] = (not data["layers"]) and (not data["replayIssue"])
        return data
