"""Edition integrity checks shared by capture, preflight and the offline runner.

Hashes assert byte identity, not truth or publication time. Validate each feed's
own clock, grain and semantics before allowing it to produce receipts.
"""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path

from .collect_20y import EQUITIES_20Y, FOREX_PAIRS
from .collect_ed1 import (
    BAR_FIELDS,
    DAILY_FIELDS,
    HL_CRYPTO,
    HL_FX_COMM,
    HL_STOCKS,
    ROUND_FIELDS,
    SPOT_COINS,
    TAPE_COINS,
    YAHOO_EQUITIES,
)
from .common import DAY, HOUR, digest, epoch, fingerprint, iso, read, require
from .data import TICK_FIELDS, number, rows_in, validate

EDITION = "ed1_verified"
DEFAULT_SNAPSHOT = "snapshots/" + EDITION
LONG_DAILY = ("eq20_", "fx_")
DAILY = (*LONG_DAILY, "eq_")
LONG_SPLIT = epoch("2026-01-01T00:00:00Z")
OHLC = ("open", "high", "low", "close")
LONG_FIELDS = ("date", "t", *OHLC, "adj_close", "volume")
PRINT_FIELDS = ("event_ms", "available_ms", "sequence", "price", "qty", "buyer_maker")
OI_FIELDS = ("t", "symbol", "open_interest", "open_interest_usd", "samples")
MICRO = ("BTC", "ETH", "SOL", "GOLD", "NVDA", "TSLA", "XYZ100")
MICRO_FIELDS = (
    "t",
    "available_ms",
    "symbol",
    "session",
    "gold_session",
    "mid_at_minute_end",
    "top5_depth_usd",
    "trades",
    "matched",
    "spread_bp",
    "adverse_30s_bp",
    "adverse_60s_bp",
    "signed_volume",
)
JUP_MINT = "JUPyiwrYJFskUPiHa7hkeR8VUtAeFoSYbKedZNsDvCN"
POOL_ADDRESS = "C8Gr6AUuq9hEdSYJzoEpNcdjpojPZwqG5MtQbeouNNwg"
LP_FIELDS = (
    "t",
    "available_ms",
    "snapshot_ms",
    "tvl_at_open_usd",
    "bin_step_bp",
    "open",
    "high",
    "low",
    "close",
    "volume_usd",
    "lp_fees_usd",
    "protocol_fees_usd",
    "sol_perp_open",
    "sol_perp_close",
    "funding",
    "posted_ms",
)
PROVIDERS = {
    **{f"hlmicro_{sym}.csv": "hyperliquid_markouts" for sym in MICRO},
    "lp_JUP_SOL.csv": "meteora_pool",
    **{f"spot_{s}.csv": "binance_spot" for s in SPOT_COINS},
    **{
        f"perp_{s.replace(':', '_')}.csv": "hyperliquid_perp"
        for s in (*HL_CRYPTO, *HL_STOCKS, *HL_FX_COMM)
    },
    **{f"eq_{s}.csv": "yahoo_daily" for s in YAHOO_EQUITIES},
    **{f"eq20_{s}.csv": "yahoo_long" for s in EQUITIES_20Y},
    **{f"fx_{s}.csv": "yahoo_fx" for s, _ in FOREX_PAIRS},
    **{f"rounds_{s}.csv": "polymarket_gamma" for s in ("BTC", "ETH")},
    **{f"tape_{s}.csv": "binance_spot_aggtrades" for s in TAPE_COINS},
    **{f"hlprints_{s}.csv": "hyperliquid_prints" for s in TAPE_COINS},
    "hl_oi.csv": "hyperliquid_open_interest",
    "sp500.csv": "sp500_monthly",
}
SCHEMAS = {
    "hyperliquid_markouts": MICRO_FIELDS,
    "meteora_pool": LP_FIELDS,
    "binance_spot": BAR_FIELDS,
    "hyperliquid_perp": BAR_FIELDS,
    "yahoo_daily": DAILY_FIELDS,
    "yahoo_long": LONG_FIELDS,
    "yahoo_fx": LONG_FIELDS,
    "binance_spot_aggtrades": TICK_FIELDS,
    "hyperliquid_prints": PRINT_FIELDS,
    "hyperliquid_open_interest": OI_FIELDS,
    "polymarket_gamma": ROUND_FIELDS,
    "sp500_monthly": ("month", "index"),
}


def identity(manifest):
    # Include split clocks, capture identities, kind and all input hashes.
    return fingerprint({k: v for k, v in manifest.items() if k != "content_id"})


def inside(root: Path, name: str) -> Path:
    require(
        isinstance(name, str)
        and Path(name).name == name
        and name not in ("", ".", ".."),
        "Invalid table name",
    )
    path = root / name
    require(path.is_file() and not path.is_symlink(), f"Missing or linked table {name}")
    return path


def _price(row):
    o, h, l, c = (number(row[k]) for k in OHLC)
    require(0 < l <= min(o, c) <= max(o, c) <= h, "Invalid OHLC envelope")
    require(number(row["volume"]) >= 0, "Negative volume")
    return o, h, l, c


def _validate_table(name, blob, end, split):
    kind = PROVIDERS[name]
    rows = rows_in(blob, SCHEMAS[kind])
    if name == "sp500.csv":
        return validate(name, blob, end)
    if name.startswith(("perp_", "spot_")):
        require(len(rows) == 180 * 24, "Incomplete 180-day panel")
        for i, r in enumerate(rows):
            t = int(r["t"])
            require(
                t == end - (len(rows) - i) * HOUR,
                "Misaligned, open, missing or duplicate candle",
            )
            _price(r)
            require(int(r["trades"]) >= 0, "Negative trade count")
            if kind == "binance_spot":
                require(
                    0 <= number(r["buy_base"]) <= number(r["volume"])
                    and r["funding"] == r["posted_ms"] == "",
                    "Invalid spot flow",
                )
            else:
                require(
                    r["buy_base"] == ""
                    and -1 < number(r["funding"]) < 1
                    and t <= int(r["posted_ms"]) < t + HOUR,
                    "Invalid funding clock or rate",
                )
    elif name.startswith(DAILY):
        prev = 0
        for r in rows:
            t = int(r["t"])
            require(
                t > prev and iso(t)[:10] == r["date"] and t + DAY <= end,
                "Bad daily clock",
            )
            require(
                not prev or (iso(prev)[:10] < r["date"] and t - prev <= 8 * DAY),
                "Gap or duplicate session date",
            )
            prev = t
            if name.startswith("fx_"):
                # Yahoo can report a daily open or close outside the range.
                # Quarantine both extrema. Never manufacture highs, lows or volume.
                require(r["volume"] == "", "FX volume must be unavailable")
                require(
                    min(number(r[k]) for k in ("open", "close")) > 0, "Invalid FX price"
                )
                if r["high"] or r["low"]:
                    _price({**r, "volume": "0"})
            else:
                _price(r)
            if "adj_close" in r:
                require(number(r["adj_close"]) > 0, "Invalid adjustment")
        require(end - prev < 8 * DAY, "Stale daily history")
    elif name.startswith("rounds_"):
        times = [int(r["open_ms"]) for r in rows]
        grid = sorted(
            stop - k * 300_000
            for anchor in (split, end)
            for stop in [anchor - d * 4 * DAY for d in range(8)]
            for k in range(1, 37)
        )
        require(times == grid, "Incomplete five-minute round grid")
        for t, r in zip(times, rows):
            require(int(r["close_ms"]) == t + 300_000, "Bad round boundary")
            require(
                (r["up"] == r["resolved_ms"] == "")
                or (
                    r["up"] in ("0", "1")
                    and t + 300_000 <= int(r["resolved_ms"]) <= end
                ),
                "Premature or invalid resolution",
            )
        for lo, hi in ((0, split), (split, end)):
            require(
                sum(lo < int(r["resolved_ms"]) <= hi for r in rows if r["resolved_ms"])
                >= 280,
                "Too few mature resolutions",
            )
    elif name.startswith(("tape_", "hlprints_")):
        prev = -1
        keys = set()
        parts = defaultdict(list)
        for r in rows:
            t = int(r["event_ms"])
            k = int(r["sequence"])
            require(
                0 < t < end and t >= prev and k not in keys and k >= 0,
                "Duplicate or unordered print",
            )
            require(
                r["buyer_maker"] in ("0", "1")
                and min(number(r["qty"]), number(r["price"])) > 0,
                "Invalid trade print",
            )
            keys.add(k)
            prev = t
            if kind == "hyperliquid_prints":
                require(t <= int(r["available_ms"]) <= end, "Invalid print receipt")
            else:
                parts[r["period"]].append((t, k))
        if kind == "hyperliquid_prints":
            day = epoch("2026-12-18T00:00:00Z")
            for start in (day, day + 15 * HOUR):
                subset = [
                    int(r["event_ms"])
                    for r in rows
                    if start <= int(r["event_ms"]) < start + HOUR // 2
                ]
                edges = [start, *subset, start + HOUR // 2]
                require(
                    len(subset) >= 100
                    and max(b - a for a, b in zip(edges, edges[1:])) <= 30_000,
                    "Insufficient native tape coverage",
                )
            require(
                all((int(r["event_ms"]) - day) // (HOUR // 2) in (0, 30) for r in rows),
                "Unexpected print window",
            )
        else:
            require(
                set(parts) == {f"sample{i}" for i in range(5)}, "Missing print sample"
            )
            for label, seq in parts.items():
                stop = split - (4 - int(label[-1])) * 12 * HOUR
                require(
                    len(seq) >= 20 and stop - 180000 <= seq[0][0] < seq[-1][0] < stop,
                    "Short or mistimed tape sample",
                )
                require(
                    all(v[1] == u[1] + 1 for u, v in zip(seq, seq[1:])),
                    "Missing trade ID within sample",
                )
    elif kind == "hyperliquid_markouts":
        prev = 0
        count = total = 0
        for r in rows:
            t = int(r["t"])
            require(
                t > prev
                and t % 60000 == 0
                and iso(t).startswith("2026-12-18")
                and t + 120000 == int(r["available_ms"]) <= end,
                "Invalid markout clock",
            )
            prev = t
            require(
                name == f"hlmicro_{r['symbol']}.csv"
                and 0 < int(r["matched"]) <= int(r["trades"]),
                "Bad match count",
            )
            require(
                r["session"] in ("us_open", "us_rth", "overnight")
                and r["gold_session"] in ("asia", "comex_open", "london", "other"),
                "Bad session",
            )
            require(
                all(
                    number(r[k]) > 0
                    for k in ("top5_depth_usd", "spread_bp", "mid_at_minute_end")
                ),
                "Bad mark or spread",
            )
            for k in ("signed_volume", "adverse_30s_bp", "adverse_60s_bp"):
                number(r[k])
            count += int(r["matched"])
            total += int(r["trades"])
        require(
            len(rows) > 360 and count >= total * 0.75, "Incomplete quote/print overlap"
        )
    elif kind == "meteora_pool":
        prev = 0
        for r in rows:
            t = int(r["t"])
            require(
                t > prev
                and t % HOUR == 0
                and t + HOUR == int(r["available_ms"]) <= end
                and 0 <= t - int(r["snapshot_ms"]) < HOUR,
                "Invalid LP clock",
            )
            require(
                t <= int(r["posted_ms"]) < t + HOUR and -1 < number(r["funding"]) < 1,
                "Invalid hedge funding",
            )
            require(
                min(
                    number(r[k])
                    for k in ("tvl_at_open_usd", "sol_perp_open", "sol_perp_close")
                )
                > 0
                and int(r["bin_step_bp"]) == 80,
                "Bad hedge or pool",
            )
            require(
                min(number(r[k]) for k in ("lp_fees_usd", "protocol_fees_usd")) >= 0
                and number(r["lp_fees_usd"]) + number(r["protocol_fees_usd"])
                <= number(r["volume_usd"]) + 0.0001,
                "Bad pool fees",
            )
            _price({**r, "volume": r["volume_usd"]})
            prev = t
        require(len(rows) > 300, "Too few paired LP observations")
    elif name == "hl_oi.csv":
        seen = {}
        for r in rows:
            t = int(r["t"])
            s = r["symbol"]
            require(
                t % HOUR == 0
                and seen.get(s, 0) < t <= end - HOUR
                and int(r["samples"]) > 0,
                "Invalid OI clock",
            )
            require(
                min(number(r[k]) for k in ("open_interest", "open_interest_usd")) > 0,
                "Invalid OI",
            )
            seen[s] = t
        require(set(seen) == {"BTC", "ETH", "SOL", "HYPE"}, "Missing OI instrument")
    else:
        raise ValueError(f"Unrecognized feed {name}")
    return rows


def check_table(name, blob, end, split):
    try:
        return _validate_table(name, blob, end, split)
    except (TypeError, ValueError, KeyError, OverflowError) as exc:
        raise ValueError(f"{name}: {exc}") from exc


def check_edition(root: Path, manifest=None):
    m = read(root / "manifest.json") if manifest is None else manifest
    require(
        m["snapshot"] == EDITION and m["version"] == 2,
        "Legacy inputs need audit and repacking",
    )
    require(identity(m) == m["content_id"], "Stale snapshot content_id")
    require(not m.get("errors"), "Incomplete capture")
    split, end = (m[f"{key}_ms"] for key in ("in_sample_as_of", "cutoff"))
    require(
        type(split) is int
        and type(end) is int
        and end % HOUR == 0
        and iso(split) == m["in_sample_as_of"]
        and iso(end) == m["cutoff"],
        "Bad split clock",
    )
    require(
        end - split == 30 * DAY and m["sealed_test_days"] == 30 and split > LONG_SPLIT,
        "Wrong holdout boundary",
    )
    require(
        set(m["sources"]) == set(PROVIDERS) and m["total_files"] == len(PROVIDERS),
        "File inventory mismatch",
    )
    require(
        set(f.name for f in root.glob("*.csv")) == set(PROVIDERS),
        "Unlisted or missing CSV",
    )
    tables = {}
    for name, meta in m["sources"].items():
        blob = inside(root, name).read_bytes()
        require(
            meta["source"] == PROVIDERS[name]
            and len(blob) == meta["bytes"]
            and digest(blob) == meta["sha256"],
            f"Source, length or digest mismatch for {name}",
        )
        rows = check_table(name, blob, end, split)
        require(len(rows) == meta["rows"], f"Bad row count on {name}")
        tables[name] = rows
    require(sum(map(len, tables.values())) == m["total_rows"], "Bad snapshot row total")
    for name, vals in tables.items():
        if name.startswith("eq20_") and name.replace("eq20_", "eq_") in tables:
            history = {v["date"]: v for v in vals}
            for r in tables[name.replace("eq20_", "eq_")]:
                other = history.get(r["date"])
                require(
                    other is not None
                    and other["t"] == r["t"]
                    and all(abs(number(other[k]) - number(r[k])) <= 1e-5 for k in OHLC),
                    f"Overlapping daily captures disagree for {name} on {r['date']}",
                )
    hedge = {v["t"]: v for v in tables["perp_SOL.csv"]}
    for r in tables["lp_JUP_SOL.csv"]:
        ref = hedge[r["t"]]
        require(
            all(
                r[k] == ref[h]
                for k, h in (
                    ("sol_perp_open", "open"),
                    ("sol_perp_close", "close"),
                    ("funding", "funding"),
                    ("posted_ms", "posted_ms"),
                )
            ),
            "LP hedge differs from benchmark",
        )
    return m, tables
