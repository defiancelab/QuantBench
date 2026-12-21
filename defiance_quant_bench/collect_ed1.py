"""Capture a new public-source candidate. Never overwrite a pinned or partial capture.

This is a maintenance tool. Its output must be audited, supplemented and assigned
a new edition identifier before evaluation. Normal tests never call providers.
"""

from __future__ import annotations

import concurrent.futures
import csv
import io
import json
import math
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from .common import DAY, HOUR, canonical, digest, iso, require, save

BINANCE = "https://data-api.binance.vision/api/v3/"
HL = "https://api.hyperliquid.xyz/info"
GAMMA = "https://gamma-api.polymarket.com/markets"
YAHOO = "https://query1.finance.yahoo.com/v8/finance/chart/"

SPOT_COINS = ("BTC", "ETH", "SOL", "DOGE", "SUI", "AVAX", "LINK", "PAXG")
HL_CRYPTO = ("BTC", "ETH", "SOL", "HYPE", "DOGE", "SUI", "AVAX", "LINK", "ARB")
HL_STOCKS = (
    "xyz:NVDA",
    "xyz:TSLA",
    "xyz:AAPL",
    "xyz:MSFT",
    "xyz:AMD",
    "xyz:COIN",
    "xyz:XYZ100",
)
HL_FX_COMM = ("xyz:EUR", "xyz:JPY", "xyz:GOLD", "xyz:SILVER", "xyz:CL")
YAHOO_EQUITIES = (
    "SPY",
    "QQQ",
    "TLT",
    "GLD",
    "SLV",
    "USO",
    "NVDA",
    "TSLA",
    "AAPL",
    "MSFT",
    "AMD",
    "IBKR",
    "AVGO",
    "MU",
    "TSM",
    "PLTR",
)
TAPE_COINS = ("BTC", "ETH", "SOL")

N_HOURS = 180 * 24  # 4,320 hourly bars (180 days)
BAR_FIELDS = (
    "t",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "trades",
    "buy_base",
    "funding",
    "posted_ms",
)
DAILY_FIELDS = ("date", "t", "open", "high", "low", "close", "volume")
TICK_FIELDS = ("event_ms", "sequence", "price", "qty", "buyer_maker")
ROUND_FIELDS = ("open_ms", "close_ms", "resolved_ms", "up")


def _http_json(
    url: str, body: dict[str, Any] | None = None, *, retries: int = 4
) -> Any:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) defiance-quant-bench/0.1",
        "Accept": "application/json",
    }
    if data is not None:
        headers["Content-Type"] = "application/json"
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, data=data, headers=headers)
            with urllib.request.urlopen(req, timeout=25) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception:
            if attempt == retries - 1:
                raise
            time.sleep(0.6 * (attempt + 1))


def _csv_bytes(fields: tuple[str, ...], rows: list[list[Any]]) -> bytes:
    buf = io.StringIO(newline="")
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(fields)
    w.writerows(rows)
    return buf.getvalue().encode("utf-8")


def _fetch_binance_spot(
    coin: str, start_ms: int, end_ms: int
) -> tuple[str, bytes, int]:
    rows: list[list[Any]] = []
    cur = start_ms
    while cur < end_ms:
        q = urllib.parse.urlencode(
            {
                "symbol": f"{coin}USDT",
                "interval": "1h",
                "startTime": cur,
                "endTime": end_ms - 1,
                "limit": 1000,
            }
        )
        batch = _http_json(f"{BINANCE}klines?{q}")
        if not batch:
            break
        for k in batch:
            t = int(k[0])
            if start_ms <= t < end_ms:
                rows.append([t, k[1], k[2], k[3], k[4], k[5], int(k[8]), k[9], "", ""])
        nxt = int(batch[-1][0]) + HOUR
        if nxt <= cur:
            break
        cur = nxt
    dedup = {r[0]: r for r in rows}
    ordered = [dedup[t] for t in sorted(dedup)]
    return f"spot_{coin}.csv", _csv_bytes(BAR_FIELDS, ordered), len(ordered)


def _fetch_hl_perp(coin: str, start_ms: int, end_ms: int) -> tuple[str, bytes, int]:
    candles = _http_json(
        HL,
        {
            "type": "candleSnapshot",
            "req": {
                "coin": coin,
                "interval": "1h",
                "startTime": start_ms,
                "endTime": end_ms - 1,
            },
        },
    )
    # Paginate funding history across 180 days (max ~500 entries per call).
    funding_map: dict[int, tuple[str, int]] = {}
    cur = start_ms
    while cur < end_ms:
        f_batch = _http_json(
            HL,
            {
                "type": "fundingHistory",
                "coin": coin,
                "startTime": cur,
                "endTime": end_ms,
            },
        )
        if not f_batch:
            break
        last_t = cur
        for f in f_batch:
            ft = int(f["time"])
            hour_t = (ft // HOUR) * HOUR
            funding_map[hour_t] = (str(f["fundingRate"]), ft)
            if ft > last_t:
                last_t = ft
        if len(f_batch) < 400 or last_t <= cur:
            break
        cur = last_t + 1

    rows: list[list[Any]] = []
    for k in sorted(candles, key=lambda x: int(x["t"])):
        t = int(k["t"])
        if not (start_ms <= t < end_ms):
            continue
        fr, pms = funding_map.get(t, ("", ""))
        rows.append(
            [t, k["o"], k["h"], k["l"], k["c"], k["v"], int(k["n"]), "", fr, pms]
        )
    fname = f"perp_{coin.replace(':', '_')}.csv"
    return fname, _csv_bytes(BAR_FIELDS, rows), len(rows)


def _fetch_yahoo_daily(ticker: str, end_ms: int) -> tuple[str, bytes, int]:
    data = _http_json(f"{YAHOO}{urllib.parse.quote(ticker)}?range=2y&interval=1d")
    res = data["chart"]["result"][0]
    ts = res.get("timestamp") or []
    q = (res.get("indicators") or {}).get("quote", [{}])[0]
    opens, highs, lows, closes, vols = (
        q.get("open", []),
        q.get("high", []),
        q.get("low", []),
        q.get("close", []),
        q.get("volume", []),
    )
    rows: list[list[Any]] = []
    for i, sec in enumerate(ts):
        o, h, l, c, v = opens[i], highs[i], lows[i], closes[i], vols[i]
        if None in (o, h, l, c, v):
            continue
        if not all(math.isfinite(float(x)) for x in (o, h, l, c, v)) or float(c) <= 0:
            continue
        t_ms = int(sec) * 1000
        if t_ms + 7 * HOUR > end_ms:
            continue
        d_str = iso(t_ms)[:10]
        rows.append(
            [
                d_str,
                t_ms,
                round(float(o), 6),
                round(float(h), 6),
                round(float(l), 6),
                round(float(c), 6),
                int(v),
            ]
        )
    return f"eq_{ticker}.csv", _csv_bytes(DAILY_FIELDS, rows), len(rows)


def _fetch_binance_tape(coin: str, end_ms: int) -> tuple[str, bytes, int]:
    rows: list[list[Any]] = []
    for k in range(4, -1, -1):
        end = end_ms - k * 12 * HOUR
        start = end - 180_000
        params = dict(
            symbol=coin + "USDT", startTime=start, endTime=end - 1, limit=1000
        )
        prev = None
        for page in range(64):
            batch = _http_json(BINANCE + "aggTrades?" + urllib.parse.urlencode(params))
            visible = [r for r in batch if start <= int(r["T"]) < end]
            for r in visible:
                seq = int(r["a"])
                require(prev is None or prev + 1 == seq, "Non-contiguous Binance tape")
                prev = seq
                rows.append([int(r["T"]), seq, r["p"], r["q"], int(r["m"])])
            if len(visible) < 1000:
                break
            params = dict(symbol=coin + "USDT", fromId=prev + 1, limit=1000)
        else:
            raise ValueError("Trade sample truncated")
        require(prev is not None, "Empty Binance tape interval")
        time.sleep(0.15)
    ordered = rows
    return f"tape_{coin}.csv", _csv_bytes(TICK_FIELDS, ordered), len(ordered)


def _fetch_pm_rounds(coin: str, end_ms: int) -> tuple[str, bytes, int]:
    rows: list[list[Any]] = []
    round_ms = 300_000
    anchor = (end_ms // round_ms) * round_ms
    # Sample 36 rounds at each of 8 multi-day anchors across the last 30 days = 288 real rounds!
    anchors = [anchor - d * 4 * DAY for d in range(8)]
    for stop in anchors:
        grid = range(stop - round_ms * 36, stop, round_ms)
        expected = {f"{coin.lower()}-updown-5m-{t // 1000}": t for t in grid}
        q = (
            "&".join(f"slug={urllib.parse.quote(s)}" for s in expected)
            + "&closed=true&limit=50"
        )
        batch = _http_json(f"{GAMMA}?{q}")
        require(isinstance(batch, list), "Unexpected resolution response")
        labels: dict[str, tuple[str, str]] = {}
        for m in batch or []:
            slug = str(m.get("slug") or "")
            if slug not in expected:
                continue
            try:
                names = (
                    json.loads(m["outcomes"])
                    if isinstance(m.get("outcomes"), str)
                    else m.get("outcomes")
                )
                values = [
                    float(x)
                    for x in (
                        json.loads(m["outcomePrices"])
                        if isinstance(m.get("outcomePrices"), str)
                        else m.get("outcomePrices")
                    )
                ]
                resolved = m.get("closedTime")
                if (
                    sorted(names) == ["Down", "Up"]
                    and sorted(values) == [0.0, 1.0]
                    and resolved
                ):
                    if str(resolved).endswith("+00"):
                        resolved = str(resolved) + ":00"
                    from .common import epoch as _ep

                    rep_ms = _ep(resolved)
                    if expected[slug] + round_ms <= rep_ms <= end_ms:
                        labels[slug] = (
                            str(rep_ms),
                            str(int(values[names.index("Up")])),
                        )
            except (ValueError, TypeError, KeyError) as exc:
                raise ValueError(f"Malformed resolution for {slug}") from exc
        for slug, t in expected.items():
            rep, up = labels.get(slug, ("", ""))
            rows.append([t, t + round_ms, rep, up])
        time.sleep(0.15)
    dedup = {r[0]: r for r in rows}
    ordered = [dedup[k] for k in sorted(dedup)]
    require(
        len(ordered) == 288 and sum(bool(row[2]) for row in ordered) >= 280,
        "Insufficient closed rounds",
    )
    return f"rounds_{coin}.csv", _csv_bytes(ROUND_FIELDS, ordered), len(ordered)


def collect_ed1(out_dir: str | Path = "snapshots/ed1_candidate") -> dict[str, Any]:
    out = Path(out_dir)
    require(
        out.name not in ("ed1_verified", "ed1_big"),
        "Choose an unoccupied candidate directory",
    )
    out.mkdir(parents=True, exist_ok=False)
    mpath = out / "manifest.json"
    end_ms = int(time.time() * 1000) // HOUR * HOUR - HOUR
    start_ms = end_ms - N_HOURS * HOUR
    in_sample_as_of_ms = end_ms - 30 * DAY

    sources: dict[str, dict[str, Any]] = {}
    errors: list[str] = []

    # 1. Parallel Binance spot + Yahoo equities + Binance tapes (no HL rate limit).
    parallel_tasks: list[tuple[str, str, Any, tuple[Any, ...]]] = []
    for c in SPOT_COINS:
        parallel_tasks.append(
            (f"spot_{c}.csv", f"spot_{c}", _fetch_binance_spot, (c, start_ms, end_ms))
        )
    for t in YAHOO_EQUITIES:
        parallel_tasks.append(
            (f"eq_{t}.csv", f"eq_{t}", _fetch_yahoo_daily, (t, end_ms))
        )
    for c in TAPE_COINS:
        parallel_tasks.append(
            (f"tape_{c}.csv", f"tape_{c}", _fetch_binance_tape, (c, end_ms))
        )

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
        fut_map = {}
        for fname, label, fn, args in parallel_tasks:
            fut_map[ex.submit(fn, *args)] = label
        for fut in concurrent.futures.as_completed(fut_map):
            label = fut_map[fut]
            try:
                fname, blob, nrows = fut.result()
                if nrows > 0:
                    (out / fname).write_bytes(blob)
                    sources[fname] = {
                        "rows": nrows,
                        "bytes": len(blob),
                        "sha256": digest(blob),
                    }
                else:
                    errors.append(f"{label}: empty")
            except Exception as exc:
                errors.append(f"{label}: {exc}")

    # 2. Sequential Hyperliquid perps with polite throttle to avoid 429s.
    for c in (*HL_CRYPTO, *HL_STOCKS, *HL_FX_COMM):
        fname = f"perp_{c.replace(':', '_')}.csv"
        try:
            _, blob, nrows = _fetch_hl_perp(c, start_ms, end_ms)
            if nrows > 0:
                (out / fname).write_bytes(blob)
                sources[fname] = {
                    "rows": nrows,
                    "bytes": len(blob),
                    "sha256": digest(blob),
                }
            else:
                errors.append(f"hl_{c}: empty")
        except Exception as exc:
            errors.append(f"hl_{c}: {exc}")
        time.sleep(0.45)

    # 3. Polymarket 5m rounds.
    for c in ("BTC", "ETH"):
        fname = f"rounds_{c}.csv"
        try:
            _, blob, nrows = _fetch_pm_rounds(c, end_ms)
            if nrows > 0:
                (out / fname).write_bytes(blob)
                sources[fname] = {
                    "rows": nrows,
                    "bytes": len(blob),
                    "sha256": digest(blob),
                }
            else:
                errors.append(f"rounds_{c}: empty")
        except Exception as exc:
            errors.append(f"rounds_{c}: {exc}")

    # Copy committed sp500.csv (480 monthly observations).
    sp_src = Path(__file__).resolve().parent / "resources" / "example" / "sp500.csv"
    sp_blob = sp_src.read_bytes()
    (out / "sp500.csv").write_bytes(sp_blob)
    sources["sp500.csv"] = {
        "rows": len(sp_blob.splitlines()) - 1,
        "bytes": len(sp_blob),
        "sha256": digest(sp_blob),
    }

    manifest = {
        "snapshot": "ed1_candidate",
        "cutoff": iso(end_ms),
        "cutoff_ms": end_ms,
        "in_sample_as_of": iso(in_sample_as_of_ms),
        "in_sample_as_of_ms": in_sample_as_of_ms,
        "sealed_test_days": 30,
        "total_files": len(sources),
        "total_rows": sum(v["rows"] for v in sources.values()),
        "sources": dict(sorted(sources.items())),
        "errors": errors,
    }
    manifest["content_id"] = digest(canonical(manifest["sources"]).encode("utf-8"))
    save(mpath, manifest)
    return manifest


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory")
    m = collect_ed1(parser.parse_args().directory)
    print(
        json.dumps(
            {
                "cutoff": m["cutoff"],
                "in_sample_as_of": m["in_sample_as_of"],
                "total_files": m["total_files"],
                "total_rows": m["total_rows"],
                "errors": m["errors"],
            },
            indent=2,
        )
    )
    if m["errors"]:
        raise SystemExit(1)
