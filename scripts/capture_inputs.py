"""Optional public-only backfill of historical calendar prefixes, rounds and tape.
No overwrite. Point at an empty private capture directory, never the frozen edition.
"""

import argparse
import csv
import io
import time
import urllib.parse
from pathlib import Path

from defiance_quant_bench.collect_ed1 import (
    BINANCE,
    YAHOO,
    _http_json,
    _fetch_pm_rounds,
)
from defiance_quant_bench.collect_20y import FOREX_PAIRS, EQUITIES_20Y
from defiance_quant_bench.common import HOUR, epoch, iso, require, read
from defiance_quant_bench.data import csv_bytes, TICK_FIELDS


def prefix(source, out):
    symbols = [(f"eq20_{s}", s, 2006) for s in EQUITIES_20Y]
    symbols += [(f"fx_{s}", ticker, 2016) for s, ticker in FOREX_PAIRS]
    for stem, ticker, year in symbols:
        filename = stem + ".csv"
        path = out / filename
        if path.exists():
            continue
        with (source / filename).open(newline="") as fp:
            first = next(csv.DictReader(fp))
        if int(first["date"][:4]) != year:
            continue  # do not backfill pre-IPO dates
        start = epoch(f"{year}-01-01T00:00:00Z")
        end = epoch(first["date"] + "T00:00:00Z")
        if start == end:
            continue
        params = urllib.parse.urlencode(
            dict(period1=start // 1000, period2=end // 1000, interval="1d")
        )
        result = _http_json(YAHOO + urllib.parse.quote(ticker) + "?" + params)["chart"][
            "result"
        ][0]
        require(
            result["meta"]["symbol"]
            in {ticker, stem[3:] + "=X" if stem.startswith("fx_") else ticker},
            f"Wrong symbol for {stem}",
        )
        quote = result["indicators"]["quote"][0]
        adj = result["indicators"]["adjclose"][0]["adjclose"]
        rows = []
        for i, ts in enumerate(result["timestamp"]):
            t = int(ts) * 1000
            vals = [quote[k][i] for k in ("open", "high", "low", "close")] + [
                adj[i],
                quote["volume"][i],
            ]
            if start <= t < end and all(v is not None for v in vals):
                rows.append([iso(t)[:10], t, *[round(float(v), 6) for v in vals]])
        require(rows, f"Empty prefix for {stem}")
        with path.open("xb") as fp:
            fp.write(
                csv_bytes(
                    (
                        "date",
                        "t",
                        "open",
                        "high",
                        "low",
                        "close",
                        "adj_close",
                        "volume",
                    ),
                    rows,
                )
            )
        print(stem, len(rows), flush=True)
        time.sleep(0.25)


def samples(stop, out):
    # Five fixed independent three-minute windows per symbol. Never treat gaps as continuity.
    for symbol in ("BTC", "ETH", "SOL"):
        path = out / f"tape_{symbol}.csv"
        if path.exists():
            continue
        rows = []
        for w in range(4, -1, -1):
            end = stop - w * 12 * HOUR
            start = end - 180_000
            params = dict(
                symbol=f"{symbol}USDT", startTime=start, endTime=end - 1, limit=1000
            )
            for _ in range(64):
                data = _http_json(
                    BINANCE + "aggTrades?" + urllib.parse.urlencode(params)
                )
                current = [x for x in data if start <= int(x["T"]) < end]
                rows.extend(
                    [
                        [
                            f"sample{4 - w}",
                            int(x["T"]),
                            int(x["a"]),
                            x["p"],
                            x["q"],
                            int(x["m"]),
                        ]
                        for x in current
                    ]
                )
                if len(current) < 1000:
                    break
                params = dict(
                    symbol=f"{symbol}USDT", fromId=int(data[-1]["a"]) + 1, limit=1000
                )
            else:
                raise ValueError("Trade sample truncated")
            time.sleep(0.15)
        require(rows, "No public aggTrades returned")
        with path.open("xb") as fp:
            fp.write(csv_bytes(TICK_FIELDS, rows))
        print(symbol, len(rows), flush=True)
    for symbol in ("BTC", "ETH"):
        path = out / f"rounds_{symbol}.csv"
        if not path.exists():
            _, blob, _ = _fetch_pm_rounds(symbol, stop)
            require(
                len(list(csv.DictReader(io.StringIO(blob.decode())))) == 288,
                "Incomplete round grid",
            )
            with path.open("xb") as fp:
                fp.write(blob)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("original", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    args.output.mkdir(exist_ok=True, parents=True)
    prefix(args.original, args.output)
    samples(read(args.original / "manifest.json")["in_sample_as_of_ms"], args.output)
