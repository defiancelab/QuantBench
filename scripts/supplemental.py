"""Pack point-in-time market summaries. Read only pinned, local exchange archives."""

from __future__ import annotations

import gzip

import numpy as np
import pyarrow.parquet as pq

from defiance_quant_bench.common import DAY, HOUR, epoch, require, strict
from defiance_quant_bench.data import csv_bytes
from defiance_quant_bench.integrity import (
    MICRO_FIELDS,
    LP_FIELDS,
    POOL_ADDRESS,
    JUP_MINT,
)


def pack_markouts(capture, archive, symbol):
    # One full day. L2 and trades carry different exchange and receipt times.
    day = "2026-12-18"
    start = epoch(day + "T00:00:00Z")
    src = "US100" if symbol == "XYZ100" else symbol

    def load(kind):
        path = capture(archive, f"{kind}/hyperliquid/{src}/date={day}.parquet")
        table = pq.ParquetFile(path).read()
        return {k: table[k].to_numpy() for k in table.column_names}

    books = load("l2-book")
    tape = load("trades-raw")
    trade = tape["ts_ms"]
    arrival = tape["available_ms"]
    require(
        np.all(arrival >= trade) and np.all(np.diff(trade) >= 0),
        "Invalid match or receipt clock",
    )
    require(len(np.unique(tape["trade_id"])) == len(trade), "Duplicate match")
    require(
        np.all(books["available_ms"] >= books["ts_ms"])
        and np.all(np.diff(books["ts_ms"]) > 0),
        "Invalid depth clock",
    )
    # Do not allow a delayed old packet to roll back a newer state.
    idx = np.argsort(books["available_ms"], kind="stable")
    recv = books["available_ms"][idx]
    latest = np.maximum.accumulate(idx)
    bid, ask = books["bid_px_1"], books["ask_px_1"]
    mid = (bid + ask) * 0.5
    valid = np.isin(books["depth_source"], [1, 2]) & (bid > 0) & (ask > bid)
    depth = np.zeros(len(mid))
    for side in ["bid", "ask"]:
        for level in range(1, 6):
            px, sz = (books[f"{side}_{what}_{level}"] for what in ["px", "sz"])
            valid &= (px > 0) & (sz > 0)
            depth += px * sz

    def sample(ts):
        k = np.searchsorted(recv, ts, side="right") - 1
        i = latest[k.clip(min=0)]
        return i, (k >= 0) & valid[i] & ((ts - books["ts_ms"][i]) <= 3000)

    # Observe the quote before the trade, not a future quote or the fill price.
    i, v = sample(trade - 1)
    j, v30 = sample(trade + 30000)
    k, v60 = sample(trade + 60000)
    epoch_id = np.cumsum(books["depth_source"] == 3)
    keep = v & v30 & v60 & (epoch_id[i] == epoch_id[k]) & (arrival <= trade + 3000)
    side = np.where(tape["is_buyer_maker"], -1.0, 1.0)
    result = []
    for t in range(1439):
        lo = start + t * 60000
        left, right = np.searchsorted(trade, [lo, lo + 60000])
        rows = np.flatnonzero(keep[left:right]) + left
        # Synchronize cross-asset prices at a known minute boundary. A gap
        # remains absent instead of filling a stale price through an outage.
        anchor, good = sample(np.array([lo + 59999]))
        if not good[0] or not len(rows):
            continue
        base = mid[i[rows]]
        signed = side[rows] * 1e4
        spread = (ask[i[rows]] - bid[i[rows]]) / base * 1e4
        q = lo % DAY // 60000
        us = (
            "us_open"
            if 870 <= q < 930
            else "us_rth"
            if 930 <= q < 1260
            else "overnight"
        )
        gold = (
            "asia"
            if q < 480
            else "london"
            if q < 800
            else "comex_open"
            if q < 860
            else "other"
        )
        avg = lambda a: round(float(np.mean(a)), 8)
        result.append(
            [
                lo,
                lo + 120000,
                symbol,
                us,
                gold,
                float(mid[anchor[0]]),
                avg(depth[i[rows]]),
                int(right - left),
                len(rows),
                avg(spread),
                avg(signed * (mid[j[rows]] / base - 1)),
                avg(signed * (mid[k[rows]] / base - 1)),
                round(float(np.sum(tape["qty"][rows] * side[rows])), 8),
            ]
        )
    return csv_bytes(MICRO_FIELDS, result)


def pack_lp(capture, archive, end, tables):
    path = capture(archive, "dlmm-1h.json.gz")
    data = strict(gzip.decompress(path.read_bytes()))
    require(
        data["version"] == 3 and data["kind"] == "dlmm" and data["timeframe"] == "1h",
        "Invalid pool capture",
    )
    selected = [p for p in data["pools"] if p["address"] == POOL_ADDRESS]
    require(len(selected) == 1, "Missing JUP-SOL pool")
    p = selected[0]
    require(
        p["tokenMint"] == JUP_MINT and p["solIsY"] and p["binStep"] == 80,
        "Wrong LP or quote direction",
    )
    by_time = {ts: (began, seen, tvl) for ts, began, seen, tvl, *_ in p["snapshots"]}
    require(len(by_time) == len(p["snapshots"]), "Duplicate membership timestamp")
    hl = {int(r["t"]): r for r in tables["perp_SOL.csv"]}
    out = []
    for ts, o, h, l, c, v, fees, protocol in p["bars"]:
        if ts not in by_time or ts * 1000 + HOUR > end:
            continue
        began, seen, tvl = by_time[ts]
        b = hl[ts * 1000]
        out.append(
            [
                ts * 1000,
                ts * 1000 + HOUR,
                seen * 1000,
                tvl,
                p["binStep"],
                o,
                h,
                l,
                c,
                v,
                fees,
                protocol,
                b["open"],
                b["close"],
                b["funding"],
                b["posted_ms"],
            ]
        )
    return csv_bytes(LP_FIELDS, out)
