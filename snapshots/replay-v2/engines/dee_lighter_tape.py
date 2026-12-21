"""Load bounded native event windows. Never fill missing Lighter books with another exchange."""

import hashlib
from datetime import datetime, timezone
import os
from pathlib import Path
from functools import lru_cache

import numpy as np
import pyarrow.parquet as pq

ROOT = (
    Path(os.environ.get("DEE_BACKTEST_CACHE_DIR", "/var/lib/dee-backtest-cache"))
    / "flow"
)


def _window(file, columns, clock, start, end):
    t = pq.read_table(
        file, columns=columns, filters=[(clock, ">=", start), (clock, "<", end)]
    )
    return {
        k: v.to_numpy(zero_copy_only=False) for k, v in zip(t.column_names, t.columns)
    }


def _recorded(base, dataset, venue, day):
    # A verified historical copy survives rotation of the collector's hot cache.
    # Never borrow another date, symbol, feed, or clock to fill a hole.
    key = Path(dataset) / venue / "BTC" / f"date={day}.parquet"
    hot = base / key
    return hot if hot.is_file() else base / "recorded-history" / key


def _file(base, dataset, venue, day):
    p = _recorded(base, dataset, venue, day)
    if not p.is_file():
        raise ValueError(f"Missing {venue} BTC {dataset} archive for {day}")
    return p


def _proof(clock, arrays, start, end):
    if len(clock) < 2 or len(clock) > 1_000_000:
        raise ValueError("Native replay event count is outside the supported range")
    indices = np.argsort(clock, kind="stable")
    times = clock[indices]
    maximum = int(np.max(np.diff(np.r_[start, times, end])))
    if maximum > 30_000:
        raise ValueError(
            f"Native archive gap of {maximum / 1000:.1f}s; select a more complete window"
        )
    digest = hashlib.sha256()
    for data in [times] + [v[indices] for v in arrays]:
        digest.update(data.tobytes())
    return dict(
        count=len(times),
        first=int(times[0]),
        last=int(times[-1]),
        max_gap_ms=maximum,
        sha256=digest.hexdigest(),
    )


def load_events(start, end, root=None):
    base = Path(root) if root else ROOT
    day = datetime.fromtimestamp(start / 1000, timezone.utc).date().isoformat()
    book = _file(base, "l2-book", "lighter", day)
    official = base / "lighter-official-trades" / "BTC" / f"date={day}.parquet"
    trades = (
        official if official.is_file() else _file(base, "trades-raw", "lighter", day)
    )
    # Complete Binance public aggTrade archive is an optional immutable backfill with a modeled receipt clock.
    backfill = base / "binance-agg-leader" / "BTC" / f"date={day}.parquet"
    native = _recorded(base, "trades-raw", "binance_futures", day)
    existing = [p for p in (native, backfill) if p.is_file()]
    versions = tuple(
        (str(p), p.stat().st_size, p.stat().st_mtime_ns)
        for p in [book, trades, *existing]
    )
    return _load(start, end, versions)


@lru_cache(maxsize=3)
def _load(start, end, versions):
    book, trades, *leaders = [Path(v[0]) for v in versions]
    recorded = "available_ms" in pq.read_schema(book).names
    columns = ["ts_ms", "bid_px_1", "ask_px_1", "sequence_verified"]
    if recorded:
        columns.append("available_ms")
    # A still-fresh snapshot can arrive just inside the window. Trade matches
    # stay on the exchange clock, but a decision must wait for its inputs.
    b = _window(book, columns, "ts_ms", start - 2000 if recorded else start, end)
    stamp = b["ts_ms"]
    receipt = b.get("available_ms", stamp)
    if stamp.dtype.kind not in "iu" or receipt.dtype.kind not in "iu" or np.any(receipt <= 0):
        raise ValueError("Invalid Lighter book receipt time")
    seen = np.maximum(stamp, receipt)
    use = (seen >= start) & (seen < end) & (seen - stamp <= 2000)
    book_clock = seen[use]
    b = {key: values[use] for key, values in b.items()}
    if b["sequence_verified"].dtype.kind != "b" or not np.all(b["sequence_verified"]) or not np.all(
        np.isfinite(b["bid_px_1"])
        & (b["bid_px_1"] > 0)
        & np.isfinite(b["ask_px_1"])
        & (b["ask_px_1"] > b["bid_px_1"])
    ):
        raise ValueError("Invalid or unverified Lighter book sequence")
    prints = _window(
        trades,
        ["ts_ms", "trade_id", "price", "qty", "is_buyer_maker"],
        "ts_ms",
        start,
        end,
    )
    if len(np.unique(prints["trade_id"])) != len(prints["trade_id"]) or not np.all(
        np.isfinite(prints["price"])
        & (prints["price"] > 0)
        & np.isfinite(prints["qty"])
        & (prints["qty"] > 0)
    ):
        raise ValueError("Invalid native Lighter prints")
    bid, ask = (
        np.rint(b["bid_px_1"] * 10).astype(np.int64),
        np.rint(b["ask_px_1"] * 10).astype(np.int64),
    )
    ticks = np.rint(prints["price"] * 10).astype(np.int64)
    amounts = np.where(prints["is_buyer_maker"], -prints["qty"], prints["qty"])
    evidence = {
        "book": _proof(book_clock, [b["ts_ms"], *([b["available_ms"]] if recorded else []), bid, ask], start, end),
        "trades": _proof(
            prints["ts_ms"], [prints["trade_id"], ticks, amounts], start, end
        ),
    }
    for leader in leaders:
        modeled = "binance-agg-leader" in leader.parts
        cols = ["ts_ms", "price"] if modeled else ["ts_ms", "available_ms", "price"]
        # On the live collector the receipt can arrive after the end of the requested interval.
        d = _window(leader, cols, "ts_ms", start - 2000, end)
        seen = d["ts_ms"] + 50 if modeled else np.maximum(d["ts_ms"], d["available_ms"])
        use = (seen >= start) & (seen < end)
        clock, prices = seen[use], d["price"][use]
        if not np.all(np.isfinite(prices) & (prices > 0)):
            raise ValueError("Invalid Binance leader price")
        try:
            evidence["leader"] = _proof(clock, [prices], start, end)
        except ValueError:
            continue
        evidence["leader"]["clock"] = (
            "Binance exchange timestamp + modeled 50 ms"
            if modeled
            else "recorded Binance receipt"
        )
        break
    else:
        raise ValueError("No continuous Binance BTC leader tape covers this window")
    times = np.r_[prints["ts_ms"], book_clock, clock]
    kinds = np.repeat([0, 1, 2], [len(ticks), len(bid), len(prices)])
    values = np.r_[ticks, bid, prices]
    sizes = np.r_[amounts, ask, np.zeros(len(prices))]
    seq = np.r_[prints["trade_id"], np.arange(len(bid)), np.arange(len(prices))]
    order = np.lexsort((seq, kinds, times))
    events = list(
        zip(
            times[order].tolist(),
            kinds[order].tolist(),
            values[order].tolist(),
            sizes[order].tolist(),
        )
    )
    evidence.update(
        trade_archive="Lighter public daily trades"
        if "lighter-official-trades" in trades.parts
        else "Defiance recorded Lighter trades",
        asset="BTC",
        instrument=1,
        price_tick=0.1,
        qty_step=0.00001,
        book_depth=5,
        book_clock="later of Lighter exchange and recorded receipt" if recorded else "modeled Lighter exchange time (no receipt clock)",
        trade_clock="exchange match",
        quota_usd_per_unit=2,
        free_write_interval_ms=15000,
    )
    return events, evidence
