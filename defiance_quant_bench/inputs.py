"""Case-specific clocks, never parameter fit. Edges use source coverage only."""

from __future__ import annotations
from bisect import bisect_right
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from .common import HOUR, DAY, epoch, require
from .evidence import fixture, fixture_availability

# Cut at source coverage changes. Do not score on a calendar when a required
# feature has already stopped updating. Dev, validation and test are disjoint.
DATES = {
    "oi": ("2026-06-24", "2026-07-27", "2026-08-15", "2026-09-01"),
    "odds": ("2026-09-15", "2026-10-05", "2026-10-25", "2026-11-16"),
    "us_flow": ("2026-09-15", "2026-10-12", "2026-11-02", "2026-11-28"),
}
CUSTOM_SPLITS = {
    "CP-01": "oi",
    "CP-09": "oi",
    "SP-01": "odds",
    "SP-05": "us_flow",
    "SP-11": "us_flow",
}
OBSERVED_ANALYSIS = {
    "CP-13": (
        "hlmicro_ETH.csv",
        "hlmicro_SOL.csv",
        "hlprints_ETH.csv",
        "hlprints_SOL.csv",
    ),
    "CP-14": tuple(f"hlprints_{s}.csv" for s in ("BTC", "ETH", "SOL")),
    "SP-07": tuple(f"hlmicro_{s}.csv" for s in ("NVDA", "TSLA", "XYZ100")),
    "CM-04": ("hlmicro_GOLD.csv",),
    "MA-07": tuple(f"hlmicro_{s}.csv" for s in ("BTC", "NVDA", "GOLD")),
    "LP-02": ("lp_JUP_SOL.csv",),
}
SPECIAL = ("pm5.", "hlmicro_", "hlprints_", "lp_JUP_SOL.")
# Each feature must be released by the end of the bar that carries it.
FEATURES = {
    "crypto_liquidation_cascades.csv": (
        "long_liq_usd_m",
        "short_liq_usd_m",
        "oi_4h_change_pct",
        "spot_cvd_rebound_z",
    ),
    "pm_gpu_b200_odds_hourly.csv": ("b200_yes_odds", "h100_yes_odds"),
    "stock_perp_orderflow_hourly.csv": (
        "taker_cvd_z",
        "oi_delta_1h_pct",
        "volume_spike_z",
    ),
    "stock_perp_mm_spreads.csv": ("quoted_spread_bp", "adverse_30s_bp"),
    "macro_truflation_cpi_daily.csv": (
        "truflation_yoy_pct",
        "official_cpi_yoy_pct",
        "is_cpi_release_day",
    ),
}
NY = ZoneInfo("America/New_York")


def windows(name):
    a, b, c, d = (epoch(s + "T00:00:00Z") for s in DATES[name])
    return {"dev": (a, b), "val": (b, c), "in_sample": (a, c), "test": (c, d)}


def bind(provider, case):
    provider.case_id = case.case_id
    provider.mandate_universe = tuple(case.starting_state.get("universe", ()))
    provider.extra_tables = OBSERVED_ANALYSIS.get(case.case_id, ())
    provider._fixture_clock = max(provider.cutoff_ms, epoch(case.as_of))
    provider._feature_cache = {}
    if case.case_id == "PM-X1":
        from .rolling_books import BOUNDS, FILENAME, load

        provider.bounds = BOUNDS.copy()
        provider.extra_tables = (FILENAME,)
        provider.tables = {
            **provider.tables,
            FILENAME: load(
                provider.snapshot_dir.parent / "rolling-books", provider.tables
            ),
        }
    if case.case_id in CUSTOM_SPLITS:
        provider.bounds = windows(CUSTOM_SPLITS[case.case_id])
        require(
            provider.bounds["in_sample"][1] == epoch(case.as_of),
            "Inconsistent market/feature cutoff",
        )
    return provider


def market_session(t):
    # Hour containing the 09:30 cash open and final regular full hour ending
    # at 16:00 New York. Evening and holiday bars are not opening samples.
    local = datetime.fromtimestamp(t / 1000, timezone.utc).astimezone(NY)
    day = local.date().isoformat()
    if local.weekday() > 4 or day in ("2026-07-03", "2026-09-07", "2026-11-26"):
        return "closed"
    if local.hour == 9:
        return "us_open"
    last = 12 if day == "2026-11-27" else 15
    if local.hour == last:
        return "us_close"
    return "us_rth" if 10 <= local.hour < last else "overnight"


def _aux(provider, name):
    if name not in provider._feature_cache:
        rows, _ = fixture(provider.raw_tables_dir, name, provider.cutoff_ms)
        groups = {}
        for r in rows:
            sym = r.get("symbol", "*")
            available = fixture_availability(name, r)
            data = {k: float(r[k]) if r[k] else None for k in FEATURES[name]}
            times, vals = groups.setdefault(sym, ([], []))
            require(
                not times or available > times[-1],
                f"Duplicate or unordered feature: {name}/{sym}",
            )
            times.append(available)
            vals.append(data)
        provider._feature_cache[name] = groups
    return provider._feature_cache[name]


def join(provider, rows, table):
    """As-of join using only the latest released row, with bounded staleness."""
    equity = table.startswith("eq_")
    perp = table.startswith("perp_")
    sym = table.rsplit("_", 1)[-1].split(".")[0]
    if table.startswith("perp_xyz_"):
        for row in rows:
            row["ny_session"] = market_session(row["t"])
    for name in provider.allowed_raw_tables:
        if (
            name not in FEATURES
            or (name.startswith("macro") and not equity)
            or (not name.startswith("macro") and not perp)
        ):
            continue
        groups = _aux(provider, name)
        if not (sym in groups or "*" in groups):
            continue
        if name.startswith("pm_gpu") and sym not in ("NVDA", "AMD"):
            continue
        times, values = groups.get(sym, groups.get("*"))
        for row in rows:
            # Macro data use only completed *prior* release dates. A UTC daily
            # bucket can extend well past the stock market close.
            cutoff = row["t"] if equity else row["t"] + HOUR
            pos = bisect_right(times, cutoff) - 1
            ttl = (
                DAY
                if equity
                else 4 * HOUR
                if name.startswith("crypto_liquidation")
                else HOUR
            )
            present = pos >= 0 and cutoff - times[pos] < ttl
            for k in FEATURES[name]:
                row[k] = values[pos][k] if present else None
            row[name.split(".")[0] + "_available_ms"] = times[pos] if present else None
    return rows
