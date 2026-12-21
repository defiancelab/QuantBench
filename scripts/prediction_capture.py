"""Operator-only optional diagnostic on a fixed rolling-book sample.

Use matching public Gamma outcomes and the pinned production read_epoch_quotes
filter. Consume only closed archive files. Retain unknown outcomes and missing
quotes. Writes historical observations, never simulated fills or expected results.
"""

from __future__ import annotations
import argparse
import csv
import sys
import time
import urllib.parse
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from defiance_quant_bench.collect_ed1 import GAMMA, _http_json
from defiance_quant_bench.common import digest, require, strict, epoch, save
from defiance_quant_bench.data import csv_bytes

ENGINE_SHA = "0b403e76a0082ab73de7ed541f2f4a3ed8f89dfd3ea0627b40a7ac7cf05efc97"
FIELDS = (
    "asset",
    "slug",
    "yes_token",
    "open_ms",
    "close_ms",
    "resolved_ms",
    "outcome_up",
    "received_ms",
    "bid",
    "bid_size",
    "ask",
    "ask_size",
)


def contract_map(asset, day, src):
    t = epoch(f"2026-12-{day:02d}T20:00:00Z")
    observed = {
        int(r["open_ms"]): r
        for r in csv.DictReader((src / ("rounds_" + asset.upper() + ".csv")).open())
    }
    return {
        f"{asset}-updown-5m-{at // 1000}": observed[at]
        for at in range(t, t + 10800000, 300000)
    }


def capture(asset, day, src, cache):
    targets = contract_map(asset, day, src)
    path = cache / f"{asset}-{day}.json"
    if path.exists():
        return strict(path.read_bytes())
    req = urllib.parse.urlencode(
        {"slug": list(targets), "closed": "true", "limit": 50}, doseq=True
    )
    resp = _http_json(GAMMA + "?" + req)
    tokens = {}

    def array(x):
        return strict(x) if isinstance(x, str) else x

    for m in resp:
        slug = m["slug"]
        require(
            slug in targets and slug not in tokens, "Unexpected contract or duplicate"
        )
        row = targets[slug]
        outcomes = array(m["outcomes"])
        ids = array(m["clobTokenIds"])
        prices = list(map(float, array(m["outcomePrices"])))
        require(
            sorted(outcomes) == ["Down", "Up"]
            and sorted(prices) == [0.0, 1.0]
            and len(set(ids)) == len(ids) == 2,
            "Unexpected binary contract",
        )
        i = outcomes.index("Up")
        closed = m["closedTime"]
        require(epoch(m["endDate"]) == int(row["close_ms"]), "Window mismatch")
        if row["up"]:
            require(
                int(row["up"]) == prices[i]
                and epoch(closed + (":00" if closed.endswith("+00") else ""))
                == int(row["resolved_ms"]),
                "Resolution mismatch",
            )
        tokens[slug] = ids[i]
    require(tokens.keys() == targets.keys(), "Missing outcome tokens")
    save(path, tokens)
    time.sleep(0.2)
    return tokens


def build(src, flow, engine, cache, out):
    cache.mkdir(parents=True, exist_ok=True)
    require(not out.exists(), "Destination already exists")
    code = (engine / "dee_pm_rolling_books.py").read_bytes()
    require(digest(code) == ENGINE_SHA, "Unverified PM reader")
    reader = {"__name__": "_qb_rolling"}
    exec(compile(code, "dee_pm_rolling_books.py", "exec"), reader)
    provenance = {"reader": ENGINE_SHA, "contracts": {}, "hours": {}}
    rows = []
    for asset in ("btc", "eth"):
        for day in (8, 12, 16, 20):
            for hour in (20, 21, 22):
                rel = (
                    f"pm-rolling-books/{asset}/2026-12/2026-12-{day:02d}T{hour}.parquet"
                )
                provenance["hours"][rel] = digest((flow / rel).read_bytes())
            targets = contract_map(asset, day, src)
            tokens = capture(asset, day, src, cache)
            provenance["contracts"][f"{asset}-{day}"] = digest(
                (cache / f"{asset}-{day}.json").read_bytes()
            )
            req = {"contracts": [{"slug": s, "token": tokens[s]} for s in targets]}
            quotes = reader["read_epoch_quotes"](flow, req)
            for slug, r in targets.items():
                # A missing book has a row with null quotes. Never remove a
                # contract from the denominator for lack of an observation.
                for q in quotes[slug] or [[""] * 5]:
                    rows.append(
                        [
                            asset,
                            slug,
                            tokens[slug],
                            r["open_ms"],
                            r["close_ms"],
                            r["resolved_ms"],
                            r["up"],
                            *q,
                        ]
                    )
    rows.sort(key=lambda r: (int(r[3]), r[0], int(r[7] or 0)))
    blob = csv_bytes(FIELDS, rows)
    out.mkdir(parents=True)
    with (out / "pm5.csv").open("xb") as fh:
        fh.write(blob)
    save(out / "provenance.json", provenance)
    print(len(rows), digest(blob))


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    for key in ("snapshot", "flow", "engine", "cache", "destination"):
        ap.add_argument(key, type=Path)
    a = ap.parse_args()
    build(a.snapshot, a.flow, a.engine, a.cache, a.destination)
