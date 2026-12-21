"""Offline snapshot provider and read-only local Defiance production parity bridge."""

from __future__ import annotations

import copy
from bisect import bisect_right
import importlib.util
import io
import json
import math
import subprocess
import sys
import os
import tempfile
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Mapping, Sequence

from .common import (
    DAY,
    HOUR,
    PERIODS,
    canonical,
    digest,
    epoch,
    fingerprint,
    iso,
    require,
)
from .custom_engine import evaluate_custom_strategy, tradable
from .objectives import comparator
from .data import verify as verify_snapshot, csv_bytes
from .integrity import EDITION, DAILY, LONG_SPLIT, check_edition
from .evidence import PINS, fixture
from .common import read
from .inputs import SPECIAL, FEATURES, join

PERIOD_WIDTH_HOURS = 144
DEFAULT_RAW_TABLES_DIR = (
    Path(__file__).resolve().parent.parent / "cases" / "blind" / "raw_tables"
)


def _split_bounds(
    cutoff_ms: int, *, manifest: Mapping[str, Any] | None = None
) -> dict[str, tuple[int, int]]:
    """Chronological non-overlapping slices for either 180d `ed1_big` or 40d `dec20` snapshots."""
    if manifest and manifest.get("snapshot") == EDITION:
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


def _load_verified_snapshot(
    snapshot_dir: Path,
) -> tuple[dict[str, Any], dict[str, list[dict[str, str]]]]:
    mpath = snapshot_dir / "manifest.json"
    require(mpath.is_file(), f"Missing manifest.json in {snapshot_dir}")
    manifest = read(mpath)
    if manifest.get("snapshot") == EDITION:
        checked = check_edition(snapshot_dir, manifest)
        require(
            manifest["content_id"] == PINS["edition"],
            "Edition differs from the pinned release",
        )
        return checked
    require(
        manifest.get("snapshot") != "ed1_big",
        "Unaudited legacy edition. Use snapshots/ed1_verified",
    )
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


def _macd_hist(
    closes: Sequence[float], fast: int = 12, slow: int = 26, sig: int = 9
) -> list[float]:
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


def _filled_leg(bars, entry, hold, side, notional, fee, slip, stop):
    """Next-open leg. A gap through a stop pays the worse open, not the old trigger."""
    require(tradable(bars[entry]), "Entry cannot fill on a no-trade bar")
    ep = _to_dec(bars[entry]["open"])
    exit_index = entry + hold
    planned_exit = exit_index
    while exit_index < len(bars) - 1 and not tradable(bars[exit_index]):
        exit_index += 1
    xp = _to_dec(bars[exit_index]["open"])
    eff_in = ep * (1 + side * slip)
    qty = notional / eff_in
    carry = Decimal(0)
    stopped = False
    for k in range(entry, exit_index):
        b = bars[k]
        if "funding" in b:
            require(
                b["funding"] is not None and b["t"] <= b["posted_ms"] < b["t"] + HOUR,
                "Incomplete funding history",
            )
            carry -= side * qty * _to_dec(b["open"]) * _to_dec(b["funding"])
        if stop is not None and tradable(b):
            limit = ep * (1 - side * stop)
            extreme = _to_dec(b["low" if side > 0 else "high"])
            if side * (extreme - limit) <= 0:
                op = _to_dec(b["open"])
                xp = min(op, limit) if side > 0 else max(op, limit)
                exit_index = k + 1
                stopped = True
                break
    unliquidated = not stopped and not tradable(bars[exit_index])
    eff_out = xp if unliquidated else xp * (1 - side * slip)
    costs = qty * (eff_in + (0 if unliquidated else eff_out)) * fee
    return dict(
        entry_px=eff_in,
        exit_px=eff_out,
        exit_ms=bars[exit_index]["t"],
        stopped=stopped,
        unliquidated=unliquidated,
        late_bars=max(0, exit_index - planned_exit),
        exit_index=exit_index,
        fee=costs,
        slip=qty * (ep + (0 if unliquidated else xp)) * slip,
        funding=carry,
        net=side * qty * (eff_out - eff_in) + carry - costs,
    )


class SnapshotProvider:
    """Deterministic, point-in-time provider backed by verified defiance-quant-bench CSV snapshots.

    Enforces `as_of_ms` inside every read method so no candidate can peek into future bars,
    late funding timestamps, future trade prints, or unresolved prediction-market settlements.
    """

    provider_id = "defiance-quant-bench-snapshot-v2"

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
        self.allowed_raw_tables: tuple[str, ...] = (
            tuple(sorted(raw_tables)) if raw_tables is not None else ()
        )

        self._sealed = False
        self.extra_tables = ()
        self.case_id = None
        self.mandate_universe = ()
        self._feature_cache = {}
        self._fixture_clock = self.cutoff_ms
        self._clocks = {
            s: [int(r["t"]) for r in rr]
            for s, rr in self.tables.items()
            if s.startswith(("spot_", "perp_", *DAILY))
        }
        self._oi = {
            (row["symbol"], int(row["t"])): row
            for row in self.tables.get("hl_oi.csv", [])
        }
        self._spot = {
            k[5:-4]: {int(row["t"]): row for row in vv}
            for k, vv in self.tables.items()
            if k.startswith("spot_")
        }

    def _bar_table_name(self, symbol: str) -> str:
        if symbol in self.tables:
            return symbol
        clean = symbol.replace(":", "_")
        hits = [
            s
            for s in (
                f"perp_{clean}.csv",
                f"spot_{clean}.csv",
                f"eq20_{clean}.csv",
                f"eq_{clean}.csv",
                f"fx_{clean}.csv",
                f"{clean}.csv",
            )
            if s in self.tables
        ]
        require(
            len(hits) == 1, f"Use an unambiguous catalog filename for {symbol}: {hits}"
        )
        return hits[0]

    def for_grading(self):
        """Return a distinct view. Never unlock the provider attached to the agent."""
        unlocked = copy.copy(self)
        unlocked._sealed = True
        return unlocked

    def _asof(self, name, clock):
        require(
            type(clock) is int and clock <= self._fixture_clock, "Invalid as_of clock"
        )
        clock = min(clock, self.cutoff_ms)
        if self._sealed:
            return clock
        if name.startswith(SPECIAL):
            require(
                name in self.extra_tables, "This series is unavailable in this episode"
            )
            return (
                min(clock, self.bounds["in_sample"][1]) if name == "pm5.csv" else clock
            )
        if name.startswith(DAILY):
            if self.case_id == "PM-02" and name in ("eq_SPY.csv", "eq_TLT.csv"):
                # Isolated event study, with no access to other episodes or
                # strategy replays in the diagnostic extension.
                return clock
            return min(clock, LONG_SPLIT)
        return min(clock, self.bounds["in_sample"][1])

    def _bounds(self, name):
        if name.startswith("eq20_"):
            start, split = epoch("2006-01-01T00:00:00Z"), epoch("2021-01-01T00:00:00Z")
        elif name.startswith("eq_"):
            start, split = epoch("2025-01-01T00:00:00Z"), epoch("2025-10-01T00:00:00Z")
            if self.case_id == "CE-03":
                start = epoch("2025-07-02T00:00:00Z")
        elif name.startswith("fx_"):
            start, split = epoch("2016-01-01T00:00:00Z"), epoch("2023-01-01T00:00:00Z")
        else:
            return self.bounds
        test_end = (
            epoch("2026-11-13T00:00:00Z")
            if self.case_id == "CE-03" and name.startswith("eq_")
            else self.cutoff_ms
        )
        return {
            "dev": (start, split),
            "val": (split, LONG_SPLIT),
            "in_sample": (start, LONG_SPLIT),
            "test": (LONG_SPLIT, test_end),
        }

    def _window_bounds_for_symbols(self, symbols, window):
        require(
            window != "test" or self._sealed,
            "Sealed period unavailable during research",
        )
        bounds = [self._bounds(self._bar_table_name(s)) for s in symbols]
        require(
            all(x == bounds[0] for x in bounds),
            "Mixed clocks require an explicit causal resampling policy",
        )
        require(window in bounds[0], f"Unknown window: {window}")
        return bounds[0][window]

    def _visible_rows(self, name, clock):
        hi = self._asof(name, clock)
        if name == "pm5.csv":
            from .rolling_books import visible

            return visible(self.tables[name], hi)
        if name.startswith(("perp_", "spot_")):
            return self.bars(name, as_of_ms=clock)
        if name.startswith(DAILY):
            return self.daily_bars(name, as_of_ms=clock)
        if name.startswith(("tape_", "hlprints_")):
            return self.tape(name, as_of_ms=clock)
        if name.startswith("rounds_"):
            return self.rounds(name, as_of_ms=clock)
        if name.startswith(("hlmicro_", "lp_JUP_SOL.")):
            # These are diagnostics, never signals. A markout is a future label.
            out = []
            rates = {}
            if name.startswith("hlmicro_") and self.case_id == "CP-13":
                instrument = "perp_" + name[len("hlmicro_") :]
                rates = {int(b["t"]): b for b in self.tables[instrument]}
            for row in self.tables[name]:
                if int(row["available_ms"]) <= hi:
                    out.append(
                        {
                            k: (
                                v
                                if k in ("session", "symbol", "gold_session")
                                else int(v)
                                if k.endswith("_ms") or k in ("t", "trades", "matched")
                                else float(v)
                            )
                            for k, v in row.items()
                        }
                    )
                    if rates:
                        # Last posted funding at minute start, independent of any later markout.
                        t = int(row["t"])
                        bar = rates.get(t // HOUR * HOUR)
                        if not bar or int(bar["posted_ms"]) > t:
                            bar = rates.get(t // HOUR * HOUR - HOUR)
                        require(
                            bar and int(bar["posted_ms"]) <= t,
                            "Missing funding for aligned diagnostic",
                        )
                        out[-1].update(
                            funding=float(bar["funding"]),
                            posted_ms=int(bar["posted_ms"]),
                        )
            return out
        if name == "hl_oi.csv":
            return [
                dict(
                    t=int(r["t"]),
                    symbol=r["symbol"],
                    open_interest=float(r["open_interest"]),
                    open_interest_usd=float(r["open_interest_usd"]),
                    samples=int(r["samples"]),
                )
                for r in self.tables[name]
                if int(r["t"]) + HOUR <= hi
            ]
        if name == "sp500.csv":
            return [
                {"month": r["month"], "index": float(r["index"])}
                for r in self.tables[name]
                if epoch(r["month"] + "-01T00:00:00Z") + 32 * DAY <= hi
            ]
        raise KeyError(f"Unrecognized dataset: {name}")

    def catalog(self, *, as_of_ms: int) -> dict[str, Any]:
        series = []
        for name in self.list_loadable_tables():
            if name in self.allowed_raw_tables:
                continue
            rows = self.tables[name]
            limit = self._asof(name, as_of_ms)
            # Use sample-only counts and dates, never the size/hash of the hidden suffix.
            if name.startswith(("perp_", "spot_", *DAILY)):
                shift = DAY if name.startswith(DAILY) else HOUR
                last = bisect_right(self._clocks[name], limit - shift)
                if last:
                    series.append(
                        {
                            "file": name,
                            "source": self.manifest["sources"][name]["source"],
                            "rows": last,
                            "start": iso(int(rows[0]["t"])),
                            "last_open": iso(int(rows[last - 1]["t"])),
                        }
                    )
            else:
                n = len(self._visible_rows(name, as_of_ms))
                if n:
                    series.append(
                        {
                            "file": name,
                            "source": "observed_polymarket_up_book"
                            if name == "pm5.csv"
                            else self.manifest["sources"][name]["source"],
                            "rows": n,
                        }
                    )

        def periods(table):
            return {
                k: {"start": iso(v[0]), "end_exclusive": iso(v[1])}
                for k, v in self._bounds(table).items()
                if k != "test" and v[1] <= as_of_ms
            }

        return {
            "provider": self.provider_id,
            "as_of": iso(as_of_ms),
            "available_series": series,
            "evidence_tables": sorted(self.case_evidence),
            "raw_tables": list(self.allowed_raw_tables),
            "scenario_fixtures": list(self.allowed_raw_tables),
            "joined_scenario_columns": {
                n: list(FEATURES[n]) for n in self.allowed_raw_tables if n in FEATURES
            },
            "diagnostic_tables": list(self.extra_tables),
            "periods": periods("perp_"),
            "calendar_periods": {s: periods(s) for s in DAILY},
            "notes": [
                "Scenario fixtures are simulated retrospective exercises. Never claim live fills from them.",
                "Hourly bars are complete at t+1h. Historical OHLC and open interest use modeled availability. Missing OI and CVD are unknown.",
                "Perps include synchronized spot_close, spot_cvd, basis_bp and open_interest_usd where observed. Inspect coverage before use.",
                "Daily data are retrospective, price-only. No dividend, FX rollover or borrow model. Missing FX ranges are null.",
                "tape_ = five separate Binance spot samples. hlprints_ = Hyperliquid matches. Act only at available_ms and do not bridge gaps.",
                "hlmicro_ = one day of observed quote/trade markouts, minute summaries. Means are matched trade weighted. Positive adverse_30s_bp and adverse_60s_bp hurt passive quotes. Not fill records. US open 14:30-15:30 UTC, COMEX 13:20-14:20 UTC.",
                "lp_JUP_SOL = one JUP/SOL DLMM pool. Price is SOL per JUP. Pool LP fees exclude protocol fees. No position or bin data.",
                "For run_custom_strategy the joined scenario columns are pre-aligned to the clock. ny_session on xyz perps uses New York time, not a synthetic session label. CPI is sparse. Daily bar t is the open time (UTC milliseconds).",
            ],
        }

    def list_loadable_tables(self):
        return sorted(
            [
                *(
                    s
                    for s in self.tables
                    if s in self.extra_tables or not s.startswith(SPECIAL)
                ),
                *self.allowed_raw_tables,
            ]
        )

    def read_raw_table(
        self, name: str, *, as_of_ms: int, limit: int = 200, offset: int = 0
    ):
        require(
            name in self.allowed_raw_tables,
            f"Raw table not available for this case: {name}",
        )
        require(0 <= offset and 1 <= limit <= 500, "Invalid raw table range")
        require(as_of_ms <= self._fixture_clock, "Invalid as_of clock")
        rows, fields = fixture(self.raw_tables_dir, name, as_of_ms)
        if isinstance(rows, str):
            return dict(
                name=name, kind="text", source="simulation_fixture", content=rows
            )
        sliced = rows[offset : offset + limit]
        return dict(
            name=name,
            kind="csv",
            source="simulation_fixture",
            total_rows=len(rows),
            offset=offset,
            returned_rows=len(sliced),
            columns=fields,
            rows=sliced,
        )

    def python_table(self, name, *, as_of_ms):
        """JSON-only IPC. Worker has no direct filesystem access to the snapshot."""
        require(as_of_ms <= self._fixture_clock, "Invalid as_of clock")
        if name in self.allowed_raw_tables:
            rows, fields = fixture(self.raw_tables_dir, name, as_of_ms)
            if isinstance(rows, str):
                return {"type": "text", "value": rows, "source": name, "rows": 1}
            return {
                "type": "csv",
                "value": csv_bytes(fields, [r.values() for r in rows]).decode(),
                "source": name,
                "rows": len(rows),
            }
        source = self._bar_table_name(name)
        rows = self._visible_rows(source, as_of_ms)
        require(bool(rows), f"No observations visible for {source} at this clock")
        return {"type": "records", "value": rows, "source": source, "rows": len(rows)}

    def load_table_for_python(self, name: str, *, as_of_ms: int):
        import pandas as pd

        d = self.python_table(name, as_of_ms=as_of_ms)
        if d["type"] == "csv":
            return pd.read_csv(io.StringIO(d["value"]))
        if d["type"] == "text":
            return d["value"]
        return pd.DataFrame(d["value"])

    def daily_bars(
        self,
        symbol: str,
        *,
        as_of_ms: int,
        start_ms: int | None = None,
        end_ms: int | None = None,
    ):
        name = self._bar_table_name(symbol)
        require(name.startswith(DAILY), f"Not a daily series: {name}")
        lo = start_ms if start_ms is not None else -1
        hi = self._asof(name, as_of_ms)
        if end_ms is not None:
            hi = min(hi, end_ms)
        out = []
        for r in self.tables[name]:
            t = int(r["t"])
            if t + DAY > hi or t < lo:
                continue
            # Retrospectively adjusted levels can encode future dividends.
            out.append(
                {
                    "date": r["date"],
                    "t": t,
                    **{
                        k: float(r[k]) if r[k] else None
                        for k in ("open", "high", "low", "close", "volume")
                    },
                }
            )
        return join(self, out, name)

    def run_custom_strategy(
        self, spec: Mapping[str, Any], *, as_of_ms: int, window: str = "in_sample"
    ) -> dict[str, Any]:
        """Run a custom causal Python strategy (`compute_weights`) with anti-lookahead prefix test."""
        return evaluate_custom_strategy(
            **self.strategy_inputs(spec, as_of_ms=as_of_ms, window=window)
        )

    def strategy_inputs(self, spec, *, as_of_ms, window):
        """Single source of aligned data for visible adapter and post-lock audits."""
        from .protocol import CUSTOM_FIELDS

        require(
            not set(spec) - set(CUSTOM_FIELDS),
            "Pass only executable spec fields and implement additional rules in compute_weights",
        )
        require(
            isinstance(spec.get("symbols"), list)
            and all(isinstance(x, str) for x in spec["symbols"]),
            "Pass a symbol list",
        )
        require(
            all(
                type(spec[k]) in (int, float)
                for k in ("fee_bps", "slip_bps", "max_leverage", "net_exposure_cap")
                if k in spec
            ),
            "Use numeric fees and limits",
        )
        code = str(spec.get("code", ""))
        symbols = [str(s) for s in (spec.get("symbols") or ())]
        require(
            1 <= len(symbols) <= 32
            and len(set(self._bar_table_name(s) for s in symbols)) == len(symbols),
            "Use 1 to 32 distinct instruments",
        )
        win_start, win_end = self._window_bounds_for_symbols(symbols, window)
        require(
            win_end <= as_of_ms,
            f"Window {window} ends after as_of clock ({iso(as_of_ms)})",
        )
        fee_bps = float(spec.get("fee_bps", 4.0))
        slip_bps = float(spec.get("slip_bps", 1.0))
        max_leverage = float(spec.get("max_leverage", 2.0))

        is_daily = all(
            self._bar_table_name(s).startswith(("eq_", "eq20_", "fx_")) for s in symbols
        )
        bars_map: dict[str, list[dict[str, Any]]] = {}
        if is_daily:
            warmup = win_start - 300 * DAY
            for s in symbols:
                bars_map[s] = self.daily_bars(
                    s, as_of_ms=as_of_ms, start_ms=warmup, end_ms=win_end
                )
            annual = 252.0
        else:
            warmup = win_start - 168 * HOUR
            for s in symbols:
                bars_map[s] = self.bars(
                    s, as_of_ms=as_of_ms, start_ms=warmup, end_ms=win_end
                )
            annual = 8760.0

        universe = self.mandate_universe
        alloc = (
            comparator(self.case_id, universe) if set(symbols) <= set(universe) else {}
        )
        passive = {
            s: (self.daily_bars if is_daily else self.bars)(
                s, as_of_ms=as_of_ms, start_ms=win_start, end_ms=win_end
            )
            for s in alloc
            if s not in bars_map
        }
        return dict(
            benchmark_weights=alloc,
            benchmark_bars=passive,
            code=code,
            bars_by_symbol=bars_map,
            window=window,
            win_start_ms=win_start,
            win_end_ms=win_end,
            fee_bps=fee_bps,
            slip_bps=slip_bps,
            max_leverage=max_leverage,
            net_exposure_cap=spec.get("net_exposure_cap"),
            annual_bars=annual,
            engine_version=f"{self.provider_id}+custom-causal-v3",
            data_hash=fingerprint(bars_map),
        )

    def evidence(self, name: str, *, as_of_ms: int) -> dict[str, Any]:
        require(name in self.case_evidence, f"Evidence table not found: {name}")
        raw = self.case_evidence[name]
        # Filter row-level records by available_ms when present so as_of clock holds strictly.
        if isinstance(raw, list):
            rows = [
                r
                for r in raw
                if not isinstance(r, Mapping)
                or int(r.get("available_ms", 0)) <= as_of_ms
            ]
            return {
                "name": name,
                "as_of": iso(as_of_ms),
                "rows": rows,
                "count": len(rows),
            }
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
        if name.startswith(DAILY):
            return self.daily_bars(
                name, as_of_ms=as_of_ms, start_ms=start_ms, end_ms=end_ms
            )
        require(name.startswith(("spot_", "perp_")), "Expected a bar series")
        as_of_ms = self._asof(name, as_of_ms)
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
                if posted_ms <= close_t:
                    item["funding"] = float(r["funding"])
                    item["posted_ms"] = posted_ms
                else:
                    item["funding"] = None
                    item["posted_ms"] = None
            if name.startswith("perp_"):
                coin = name[5:-4]
                spot = self._spot.get(coin, {}).get(t)
                info = self._oi.get((coin, t))
                item["open_interest_usd"] = (
                    float(info["open_interest_usd"]) if info else None
                )
                item["spot_close"] = float(spot["close"]) if spot else None
                item["spot_cvd"] = (
                    2 * float(spot["buy_base"]) - float(spot["volume"])
                    if spot
                    else None
                )
                item["basis_bp"] = (
                    10000 * (item["close"] / item["spot_close"] - 1) if spot else None
                )
            out.append(item)
        return join(self, out, name)

    def tape(
        self, symbol: str, *, as_of_ms: int, period: str | None = None
    ) -> list[dict[str, Any]]:
        name = f"tape_{symbol}.csv" if not symbol.endswith(".csv") else symbol
        require(
            name in self.tables and name.startswith(("tape_", "hlprints_")),
            f"Unknown tape series: {symbol}",
        )
        as_of_ms = self._asof(name, as_of_ms)
        out: list[dict[str, Any]] = []
        for r in self.tables[name]:
            if period and r.get("period") != period:
                continue
            ev = int(r["event_ms"])
            if max(ev, int(r.get("available_ms", ev))) > as_of_ms:
                continue
            out.append(
                {
                    "period": r.get("period", ""),
                    "event_ms": ev,
                    "available_ms": int(r.get("available_ms", ev)),
                    "venue": "hyperliquid"
                    if name.startswith("hlprints_")
                    else "binance_spot",
                    "sequence": int(r["sequence"]),
                    "price": float(r["price"]),
                    "qty": float(r["qty"]),
                    "buyer_maker": r["buyer_maker"] == "1",
                }
            )
        return out

    def rounds(
        self, symbol: str, *, as_of_ms: int, period: str | None = None
    ) -> list[dict[str, Any]]:
        name = f"rounds_{symbol}.csv" if not symbol.endswith(".csv") else symbol
        require(
            name in self.tables and name.startswith("rounds_"),
            f"Unknown rounds series: {symbol}",
        )
        as_of_ms = self._asof(name, as_of_ms)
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
            out.append(
                {
                    "period": r.get("period", ""),
                    "open_ms": int(r["open_ms"]),
                    "close_ms": close_ms,
                    "resolved_ms": resolved_ms if up is not None else None,
                    "up": up,
                }
            )
        return out

    def backtest(self, spec, *, as_of_ms, window="in_sample"):
        """Trade at the open after a completed hourly signal. No implicit cross-venue joins."""
        require(
            window in self.bounds and (window != "test" or self._sealed),
            "Window unavailable",
        )
        start, end = self.bounds[window]
        require(end <= as_of_ms <= self.cutoff_ms, "Window exceeds research clock")
        kind = spec.get("kind")
        if self.case_id == "PM-X1":
            from .rolling_books import replay

            return replay(self.tables["pm5.csv"], spec, window)
        supported = {
            "ta_cross_asset": {
                "signal_asset",
                "trade_asset",
                "indicator",
                "comparator",
                "lookback_bars",
                "threshold",
                "notional_usd",
            },
            "cvd_funding": {
                "spot_asset",
                "perp_asset",
                "cvd_window",
                "cvd_z_min",
                "max_funding_bp",
                "size_pct",
            },
            "cross_asset_shock": {
                "signal_asset",
                "long_assets",
                "hedge_asset",
                "long_weight_pct",
                "hedge_weight_pct",
                "z_window",
                "z_threshold",
                "stop_loss_pct",
            },
            "fx_equal_risk_carry": {"pairs", "risk_per_leg_usd", "stop_pct"},
        }
        require(kind in supported, "Unknown bar strategy kind")
        unknown = (
            set(spec)
            - supported[kind]
            - {"kind", "initial_cash", "hold_bars", "fee_bps", "slip_bps"}
        )
        require(not unknown, f"Unsupported parameters: {sorted(unknown)}")

        def number_param(key, default):
            value = spec.get(key, default)
            require(type(value) in (int, float) and math.isfinite(value), f"Bad {key}")
            return _to_dec(value)

        def bars_param(key, default):
            val = spec.get(key, default)
            require(type(val) is int and 1 <= val <= 2160, f"Bad {key}")
            return val

        cash = initial = number_param("initial_cash", 10000)
        fee = number_param("fee_bps", 4) / 10000
        slip = number_param("slip_bps", 1) / 10000
        require(
            initial > 0 and 0 <= fee < 1 and 0 <= slip < 1,
            "Invalid capital or trading costs",
        )
        hold = bars_param(
            "hold_bars", {"cvd_funding": 8, "fx_equal_risk_carry": 24}.get(kind, 12)
        )
        warmup = 168
        extra = {}
        if kind == "ta_cross_asset":
            signal, symbols = spec["signal_asset"], [spec["trade_asset"]]
            lb = bars_param("lookback_bars", 6)
            warmup = max(warmup, lb + 40)
            trigger = spec.get("indicator", "return_pct")
            cmp = spec.get(
                "comparator", "cross_up" if trigger == "macd_hist" else "gte"
            )
            require(
                trigger in ("return_pct", "macd_hist") and cmp in ("gte", "cross_up"),
                "Unsupported indicator or comparator",
            )
            threshold = float(number_param("threshold", 0.015))
            size = number_param("notional_usd", 1000)
            require(size > 0, "Invalid size")
        elif kind == "cvd_funding":
            signal, symbols = (
                spec.get("spot_asset", "spot_BTC.csv"),
                [spec.get("perp_asset", "perp_BTC.csv")],
            )
            require(
                signal.startswith("spot_") and symbols[0].startswith("perp_"),
                "Expected spot flow and perp funding",
            )
            lb = bars_param("cvd_window", 24)
            warmup = max(warmup, lb + 1)
            threshold = float(number_param("cvd_z_min", 1.25))
            ceiling = float(number_param("max_funding_bp", 2))
            size = number_param("size_pct", 25) / 100
            require(0 < size <= 1 and lb >= 4, "Invalid CVD settings")
        elif kind == "cross_asset_shock":
            signal = spec.get("signal_asset", "perp_xyz_NVDA.csv")
            longs = spec.get("long_assets", ["perp_BTC.csv", "perp_ETH.csv"])
            hedge = spec.get("hedge_asset", "perp_xyz_GOLD.csv")
            pos = number_param("long_weight_pct", 70) / 100
            neg = number_param("hedge_weight_pct", 30) / 100
            require(
                isinstance(longs, list)
                and longs
                and pos > 0
                and neg >= 0
                and pos + neg <= 5
                and (not neg or hedge),
                "Invalid basket",
            )
            symbols = longs + ([hedge] if neg else [])
            lb = bars_param("z_window", 48)
            threshold = float(number_param("z_threshold", 1.5))
            warmup = max(warmup, lb + 1)
            stop = number_param("stop_loss_pct", 4.5) / 100
            require(0 < stop < 1 and lb >= 6, "Invalid shock settings")
        else:
            symbols = spec.get("pairs", ["perp_xyz_EUR.csv", "perp_xyz_JPY.csv"])
            require(
                isinstance(symbols, list)
                and symbols
                and all(s.startswith("perp_") for s in symbols),
                "Specify funded perpetual legs",
            )
            signal = symbols[0]
            stop = number_param("stop_pct", 1) / 100
            risk = number_param("risk_per_leg_usd", 40)
            require(0 < stop < 1 and risk > 0, "Invalid FX risk limits")
            size = risk / stop
            extra["notional_per_leg_usd"] = {s: _q2(size) for s in symbols}
        require(
            len(symbols) == len({self._bar_table_name(s) for s in symbols}) <= 32,
            "Use distinct instruments",
        )
        table = {}
        for sym in sorted({signal, *symbols}):
            require(
                sym.startswith(("spot_", "perp_")),
                "Supply explicit spot/perp table filenames",
            )
            table[sym] = self.bars(
                sym, as_of_ms=as_of_ms, start_ms=start - warmup * HOUR, end_ms=end
            )
        bars = table[signal]
        grid = [b["t"] for b in bars]
        require(
            grid
            and all([b["t"] for b in rows] == grid for rows in table.values())
            and all(b - a == HOUR for a, b in zip(grid, grid[1:])),
            "Incomplete clock alignment",
        )
        active = [i for i, t in enumerate(grid) if t >= start]
        require(len(active) > hold + 1, "Requested hold longer than replay window")
        closes = [b["close"] for b in bars]
        if kind == "ta_cross_asset":
            series = (
                _macd_hist(closes)
                if trigger == "macd_hist"
                else [
                    c / closes[i - lb] - 1 if i >= lb else None
                    for i, c in enumerate(closes)
                ]
            )
        if kind == "cvd_funding":
            series = _rolling_zscore([b["cvd_delta"] for b in bars], lb)
        if kind == "cross_asset_shock":
            series = _rolling_zscore(
                [0.0] + [y / x - 1 for x, y in zip(closes, closes[1:])], lb
            )

        trades = []
        no_print = delayed = 0
        unliquidated = False
        total_fee = total_slip = total_carry = dd = Decimal(0)
        leg_pnl = {s: Decimal(0) for s in symbols}
        peak = initial
        next_free = -1
        for i in range(max(0, active[0] - 1), len(bars) - hold - 1):
            if cash <= 0 or i + 1 < next_free:
                continue
            if kind == "fx_equal_risk_carry":
                orders = [
                    (s, -1 if table[s][i]["funding"] >= 0 else 1, size, stop)
                    for s in symbols
                ]
            else:
                val = series[i]
                if val is None or val < threshold:
                    continue
                if kind == "ta_cross_asset":
                    if cmp == "cross_up" and (
                        not i
                        or series[i - 1] is None
                        or not series[i - 1] <= threshold < val
                    ):
                        continue
                    orders = [(symbols[0], 1, size, None)]
                elif kind == "cvd_funding":
                    if table[symbols[0]][i]["funding"] * 10000 > ceiling:
                        continue
                    orders = [(symbols[0], 1, cash * size, None)]
                else:
                    orders = [(s, 1, cash * pos / len(longs), stop) for s in longs]
                    if neg:
                        orders.append((hedge, -1, cash * neg, stop))
            # A synchronous ticket can only execute where all legs print.
            if not all(tradable(table[s][i + 1]) for s, _, _, _ in orders):
                no_print += 1
                continue
            # All legs are sized from the same equity before any has closed.
            # Never permit more than a 5x gross ticket or a leveraged spot leg.
            if (
                sum(o[2] for o in orders) > 5 * cash
                or sum(o[2] for o in orders if o[0].startswith("spot_")) > cash
            ):
                require(bool(trades), "Insufficient collateral")
                break
            next_free = i + 1 + hold
            by_exit = {}
            for sym, side, qty_usd, barrier in orders:
                leg = _filled_leg(
                    table[sym], i + 1, hold, side, qty_usd, fee, slip, barrier
                )
                delayed += leg["late_bars"] > 0
                unliquidated |= leg["unliquidated"]
                next_free = max(next_free, leg["exit_index"])
                leg_pnl[sym] += leg["net"]
                total_fee += leg["fee"]
                total_slip += leg["slip"]
                total_carry += leg["funding"]
                by_exit[leg["exit_ms"]] = by_exit.get(leg["exit_ms"], 0) + leg["net"]
                trades.append(
                    dict(
                        symbol=sym,
                        side="long" if side == 1 else "short",
                        entry_ms=grid[i + 1],
                        exit_ms=leg["exit_ms"],
                        stopped=leg["stopped"],
                        terminal_mark=leg["unliquidated"],
                        net_usd=_q2(leg["net"]),
                        fee_usd=_q2(leg["fee"]),
                        slip_usd=_q2(leg["slip"]),
                        funding_usd=_q2(leg["funding"]),
                        entry_px=float(leg["entry_px"]),
                        exit_px=float(leg["exit_px"]),
                    )
                )
            for k in sorted(by_exit):
                cash += by_exit[k]
                peak = max(peak, cash)
                dd = max(dd, (peak - cash) / peak)
        require(
            abs(cash - initial - sum(leg_pnl.values())) < Decimal("1e-12"),
            "Ledger mismatch",
        )
        trades.sort(key=lambda x: (x["exit_ms"], x["symbol"]))
        out = dict(
            engine_version="hourly-net-v3",
            data_hash=fingerprint(table),
            rule_hash=fingerprint(dict(spec)),
            window=window,
            through=iso(end),
            initial_cash=_q2(initial),
            final_equity=_q2(cash),
            net_pnl_usd=_q2(cash - initial),
            return_pct=round(float((cash / initial - 1) * 100), 4),
            max_drawdown_pct=round(float(dd * 100), 4),
            drawdown_basis="realized_at_exit",
            fee_usd=_q2(total_fee),
            slippage_usd=_q2(total_slip),
            funding_usd=_q2(total_carry),
            leg_pnl_usd={s: _q2(v) for s, v in leg_pnl.items()},
            closed_trades=sum(not t["terminal_mark"] for t in trades),
            unfilled_tickets=no_print,
            delayed_exits=delayed,
            unliquidated=unliquidated,
            wins=sum(t["net_usd"] > 0 and not t["terminal_mark"] for t in trades),
            trades_sample=trades[:10],
            ledger_sha256=fingerprint(trades),
            **extra,
        )
        out["from"] = iso(start)
        out["receipt_id"] = "rcpt_" + fingerprint(out)[:12]
        return out

    def ladder_replay(
        self, spec: Mapping[str, Any], *, as_of_ms: int, window: str = "dev0"
    ) -> dict[str, Any]:
        """Offline fallback when local production Lighter L2 shards are absent."""
        raise NotImplementedError(
            "Native Lighter L2 ladder replay requires LocalDefianceProvider"
        )


class LocalDefianceProvider(SnapshotProvider):
    """Read-only local bridge directly invoking pinned production `dee` engines and Studio compiler.

    Leaves production repos untouched and never performs live network requests, wallet signing,
    or order submission.
    """

    provider_id = "defiance-native-ladder-v2"

    def __init__(
        self,
        snapshot_dir,
        *,
        dee_app_dir=None,
        studio_app_dir=None,
        l2_archive_dir=None,
        case_evidence=None,
        raw_tables=None,
    ):
        super().__init__(
            snapshot_dir, case_evidence=case_evidence, raw_tables=raw_tables
        )
        workspace = Path(__file__).resolve().parents[2]
        pinned = self.snapshot_dir.parent / "replay-v2/engines"
        self.dee_app_dir = Path(
            dee_app_dir
            or os.environ.get(
                "DQB_DEE_APP",
                pinned
                if pinned.exists()
                else Path(__file__).resolve().parents[1]
                / "snapshots/replay-v2/engines",
            )
        )
        self.studio_app_dir = Path(
            studio_app_dir
            or os.environ.get("DQB_STUDIO_APP", workspace / "defiance-app")
        )
        self.l2_archive_dir = Path(
            l2_archive_dir
            or os.environ.get("DQB_FLOW", self.snapshot_dir.parent / "replay-v2/flow")
        )
        self._native_cache = {}

    def _pinned_module(self, name):
        path = self.dee_app_dir / (name + ".py")
        require(
            path.is_file() and not path.is_symlink(), "Missing or linked native module"
        )
        code = path.read_bytes()
        require(
            digest(code) == PINS["engines"][path.name],
            f"Native engine pin mismatch: {name}",
        )
        if name not in self._native_cache:
            qualified = "_dqb_pinned_" + name
            spec = importlib.util.spec_from_file_location(qualified, path)
            require(spec is not None and spec.loader is not None, "Cannot load engine")
            mod = importlib.util.module_from_spec(spec)
            sys.modules[qualified] = mod
            # Run exactly the verified bytes, never an adjacent compiled cache.
            exec(compile(code, str(path), "exec"), mod.__dict__)
            self._native_cache[name] = mod
        return self._native_cache[name]

    def ladder_replay(self, spec, *, as_of_ms, window="in_sample"):
        """Native Dee event ordering, time/gap checks, fee and queue simulation."""
        require(
            window in ("dev", "in_sample", "test"), "Use the native research slice only"
        )
        require((window == "test") == self._sealed, "Wrong ladder replay phase")
        require(
            not set(spec) - {"day", "duration_min", "start_offset_min", "terms"},
            "Pass configuration under terms",
        )
        day = spec.get("day", "2026-09-20")
        require(
            day == ("2026-09-21" if self._sealed else "2026-09-20"),
            "Wrong ladder date for this clock",
        )
        offset = spec.get("start_offset_min", 0)
        duration = spec.get("duration_min", 10)
        require(
            type(offset) is type(duration) is int
            and 0 <= offset
            and 1 <= duration <= 120
            and offset + duration <= 1440,
            "Invalid single-day L2 slice",
        )
        start = epoch(day + "T00:00:00Z") + offset * 60000
        end = start + duration * 60000
        require(end <= as_of_ms <= self.cutoff_ms, "Ladder slice outside clock")
        inputs = {}
        for sub in ("l2-book/lighter", "trades-raw/lighter", "binance-agg-leader"):
            key = f"{sub}/BTC/date={day}.parquet"
            path = self.l2_archive_dir / key
            require(
                path.is_file() and not path.is_symlink(), f"Missing replay input: {key}"
            )
            inputs[key] = digest(path.read_bytes())
            require(
                inputs[key] == PINS["native"][key], f"Unverified replay input: {key}"
            )
        ladder = self._pinned_module("dee_lighter_ladder")
        tape = self._pinned_module("dee_lighter_tape")
        # Only the three pinned files. Do not let an extra hot-cache file silently
        # supersede one of them. Use the production loader and its proof as-is.
        with tempfile.TemporaryDirectory() as tmp:
            for key in inputs:
                link = Path(tmp) / key
                link.parent.mkdir(parents=True, exist_ok=True)
                link.symlink_to((self.l2_archive_dir / key).resolve())
            events, proof = tape.load_events(start, end, tmp)
        require(
            proof["leader"]["clock"] == "Binance exchange timestamp + modeled 50 ms",
            "Unexpected leader clock",
        )
        terms = ladder.Terms.parse(spec.get("terms", {}))
        sim = ladder.simulate(events, terms, start, end, capture=True)
        out = {
            "engine_version": "dee_lighter_ladder.py",
            "engine_sha256": PINS["engines"]["dee_lighter_ladder.py"],
            "loader_sha256": PINS["engines"]["dee_lighter_tape.py"],
            "data_hash": fingerprint(inputs),
            "evidence": proof,
            "leader_source": "binance_usdm_aggtrades",
            "day": day,
            "from": iso(start),
            "through": iso(end),
            "book_rows": proof["book"]["count"],
            "trade_rows": proof["trades"]["count"],
            "terms": vars(terms),
            "final_equity": round(float(sim["equity"]), 6),
            "return_pct": round(float(sim["ret"]), 6),
            "max_drawdown_pct": round(float(sim["drawdown"]), 6),
            "filled_usd": round(float(sim["notional"]), 4),
            "executions": int(sim["executions"]),
            "submitted": int(sim["submitted"]),
            "cancellations": int(sim["cancels"]),
            "net_pnl_usd": round(float(sim["pnl"]), 8),
            "realized_usd": round(float(sim["realized"]), 8),
            "open_lots": int(sim["open_lots"]),
            "closing_basis": "terminal mark; not forced liquidation",
            "closed_lot_count": len(sim["fills"]),
            "closed_lots_sha256": fingerprint(sim["fills"]),
            "closed_net_usd": round(sum(float(r["pnl"]) for r in sim["fills"]), 8),
            "paid_fees_usd": round(float(sim["fee"]), 6),
            "ending_qty": round(float(sim["qty"]), 8),
            "peak_inventory_usd": round(float(sim["peak_inventory"]), 4),
            "quota_blocked": int(sim["blocked"]),
            "quota_end": float(sim["quota_end"]),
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
            [
                "node",
                "--experimental-strip-types",
                "-e",
                script,
                canonical(dict(graph)),
            ],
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
