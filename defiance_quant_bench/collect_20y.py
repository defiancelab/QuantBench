"""Extend a new candidate with Yahoo daily data in a separate output directory."""

from __future__ import annotations

import csv
import io
import json
import time
import urllib.request
from pathlib import Path
from typing import Any

from .common import DAY, HOUR, digest, iso, read, save, require, fingerprint


EQUITIES_20Y: tuple[str, ...] = (
    "SPY",
    "QQQ",
    "TLT",
    "GLD",
    "SLV",
    "USO",
    "IWM",
    "XLE",
    "XLK",
    "XLF",
    "NVDA",
    "AMD",
    "AVGO",
    "MU",
    "TSM",
    "AAPL",
    "MSFT",
    "AMZN",
    "GOOGL",
    "META",
    "TSLA",
    "JPM",
    "XOM",
    "UNH",
    "LLY",
    "COST",
    "CAT",
)

FOREX_PAIRS: tuple[tuple[str, str], ...] = (
    ("EURUSD", "EURUSD=X"),
    ("USDJPY", "JPY=X"),
    ("GBPUSD", "GBPUSD=X"),
    ("AUDUSD", "AUDUSD=X"),
    ("USDCAD", "CAD=X"),
    ("USDCHF", "CHF=X"),
)


def _fetch_yahoo_daily(
    yahoo_ticker: str, *, range_str: str = "20y"
) -> list[dict[str, Any]]:
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{yahoo_ticker}?range={range_str}&interval=1d"
    req = urllib.request.Request(
        url, headers={"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X)"}
    )
    with urllib.request.urlopen(req, timeout=25) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    res = (data.get("chart") or {}).get("result") or []
    if not res:
        raise ValueError(f"Empty Yahoo result for {yahoo_ticker}")
    r0 = res[0]
    ts = r0.get("timestamp") or []
    q = ((r0.get("indicators") or {}).get("quote") or [{}])[0]
    opens = q.get("open") or []
    highs = q.get("high") or []
    lows = q.get("low") or []
    closes = q.get("close") or []
    vols = q.get("volume") or []
    adj = ((r0.get("indicators") or {}).get("adjclose") or [{}])[0].get(
        "adjclose"
    ) or closes

    rows: list[dict[str, Any]] = []
    seen_dates: set[str] = set()
    for i, t_s in enumerate(ts):
        if i >= len(closes):
            break
        o, h, l, c = opens[i], highs[i], lows[i], closes[i]
        a = adj[i] if i < len(adj) and adj[i] is not None else c
        if o is None or h is None or l is None or c is None or c <= 0 or o <= 0:
            continue
        t_ms = int(t_s) * 1000
        dt = iso(t_ms)[:10]
        if dt in seen_dates:
            continue
        seen_dates.add(dt)
        v = float(vols[i]) if i < len(vols) and vols[i] is not None else 0.0
        rows.append(
            {
                "date": dt,
                "t": t_ms,
                "open": round(float(o), 6),
                "high": round(float(h), 6),
                "low": round(float(l), 6),
                "close": round(float(c), 6),
                "adj_close": round(float(a), 6),
                "volume": round(v, 2),
            }
        )
    return rows


def _write_table(path: Path, rows: list[dict[str, Any]]) -> tuple[str, int]:
    buf = io.StringIO()
    w = csv.DictWriter(
        buf,
        fieldnames=["date", "t", "open", "high", "low", "close", "adj_close", "volume"],
    )
    w.writeheader()
    w.writerows(rows)
    raw = buf.getvalue().encode("utf-8")
    require(rows, "No usable daily records")
    with path.open("xb") as dst:
        dst.write(raw)
    return digest(raw), len(rows)


def collect_20y_and_fx(source: Path, snap_dir: Path) -> dict[str, Any]:
    """Do not append to old manifests or reuse partial downloads."""
    manifest = read(source / "manifest.json")
    require(
        manifest["snapshot"] == "ed1_candidate" and not manifest["errors"],
        "Expected a complete candidate",
    )
    require(
        manifest["content_id"] == fingerprint(manifest["sources"]), "Changed candidate"
    )
    require(
        snap_dir.name not in ("ed1_verified", "ed1_big"),
        "Use a new candidate directory",
    )
    snap_dir.mkdir(parents=True, exist_ok=False)
    for name, meta in manifest["sources"].items():
        require(Path(name).name == name and name.endswith(".csv"), "Unexpected series")
        blob = (source / name).read_bytes()
        require(digest(blob) == meta["sha256"], "Candidate changed: " + name)
        with (snap_dir / name).open("xb") as dst:
            dst.write(blob)
    mpath = snap_dir / "manifest.json"

    cutoff_ms = int(manifest["cutoff_ms"])

    added: dict[str, int] = {}
    errors: list[str] = []

    for sym in EQUITIES_20Y:
        try:
            rows = [
                r
                for r in _fetch_yahoo_daily(sym, range_str="20y")
                if r["t"] + 7 * HOUR <= cutoff_ms
            ]
            fname = f"eq20_{sym}.csv"
            sha, n = _write_table(snap_dir / fname, rows)
            manifest["sources"][fname] = {
                "source": f"yahoo_finance_20y:{sym}",
                "sha256": sha,
                "rows": n,
                "start_date": rows[0]["date"] if rows else "",
                "end_date": rows[-1]["date"] if rows else "",
            }
            added[fname] = n
        except Exception as exc:
            errors.append(f"eq20_{sym}: {exc}")
        time.sleep(0.15)

    for pair, ytick in FOREX_PAIRS:
        try:
            rows = [
                r
                for r in _fetch_yahoo_daily(ytick, range_str="10y")
                if r["t"] + DAY <= cutoff_ms
            ]
            fname = f"fx_{pair}.csv"
            sha, n = _write_table(snap_dir / fname, rows)
            manifest["sources"][fname] = {
                "source": f"yahoo_finance_fx_10y:{ytick}",
                "sha256": sha,
                "rows": n,
                "start_date": rows[0]["date"] if rows else "",
                "end_date": rows[-1]["date"] if rows else "",
            }
            added[fname] = n
        except Exception as exc:
            errors.append(f"fx_{pair}: {exc}")
        time.sleep(0.15)

    manifest["total_rows"] = sum(int(v["rows"]) for v in manifest["sources"].values())
    manifest.update(
        total_files=len(manifest["sources"]),
        errors=errors,
        content_id=fingerprint(manifest["sources"]),
        snapshot="ed1_big",
    )
    save(mpath, manifest)
    return {
        "added_files": len(added),
        "added_rows": sum(added.values()),
        "total_files": len(manifest["sources"]),
        "total_rows": manifest["total_rows"],
        "errors": errors,
    }


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    summary = collect_20y_and_fx(args.candidate, args.destination)
    print(json.dumps(summary, indent=2))
    if summary["errors"]:
        raise SystemExit(1)
