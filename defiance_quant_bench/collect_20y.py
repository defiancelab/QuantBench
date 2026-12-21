"""Incremental 20-year US equities/ETFs + G6 Forex collector for snapshots/ed1_big.

Fetches real 20-year daily OHLCV via public Yahoo Finance chart endpoints (zero auth,
zero anti-bot gates), validates timestamps and positivity, writes `eq20_<SYM>.csv` and
`fx_<PAIR>.csv` into `snapshots/ed1_big`, and updates `manifest.json` SHA-256 digests.
"""
from __future__ import annotations

import csv
import io
import json
import time
import urllib.request
from pathlib import Path
from typing import Any

from .common import digest, iso

SNAP_DIR = Path(__file__).resolve().parent.parent / "snapshots" / "ed1_big"

EQUITIES_20Y: tuple[str, ...] = (
    "SPY", "QQQ", "TLT", "GLD", "SLV", "USO", "IWM", "XLE", "XLK", "XLF",
    "NVDA", "AMD", "AVGO", "MU", "TSM", "AAPL", "MSFT", "AMZN", "GOOGL", "META",
    "TSLA", "JPM", "XOM", "UNH", "LLY", "COST", "CAT",
)

FOREX_PAIRS: tuple[tuple[str, str], ...] = (
    ("EURUSD", "EURUSD=X"),
    ("USDJPY", "JPY=X"),
    ("GBPUSD", "GBPUSD=X"),
    ("AUDUSD", "AUDUSD=X"),
    ("USDCAD", "CAD=X"),
    ("USDCHF", "CHF=X"),
)


def _fetch_yahoo_daily(yahoo_ticker: str, *, range_str: str = "20y") -> list[dict[str, Any]]:
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{yahoo_ticker}?range={range_str}&interval=1d"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X)"})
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
    adj = ((r0.get("indicators") or {}).get("adjclose") or [{}])[0].get("adjclose") or closes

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
        rows.append({
            "date": dt,
            "t": t_ms,
            "open": round(float(o), 6),
            "high": round(float(h), 6),
            "low": round(float(l), 6),
            "close": round(float(c), 6),
            "adj_close": round(float(a), 6),
            "volume": round(v, 2),
        })
    return rows


def _write_table(path: Path, rows: list[dict[str, Any]]) -> tuple[str, int]:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=["date", "t", "open", "high", "low", "close", "adj_close", "volume"])
    w.writeheader()
    w.writerows(rows)
    raw = buf.getvalue().encode("utf-8")
    path.write_bytes(raw)
    return digest(raw), len(rows)


def collect_20y_and_fx(snap_dir: Path = SNAP_DIR) -> dict[str, Any]:
    mpath = snap_dir / "manifest.json"
    manifest = json.loads(mpath.read_text(encoding="utf-8"))
    cutoff_ms = int(manifest["cutoff_ms"])

    added: dict[str, int] = {}
    errors: list[str] = []

    for sym in EQUITIES_20Y:
        try:
            rows = [r for r in _fetch_yahoo_daily(sym, range_str="20y") if r["t"] <= cutoff_ms]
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
            rows = [r for r in _fetch_yahoo_daily(ytick, range_str="10y") if r["t"] <= cutoff_ms]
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
    mpath.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return {"added_files": len(added), "added_rows": sum(added.values()), "total_files": len(manifest["sources"]), "total_rows": manifest["total_rows"], "errors": errors}


if __name__ == "__main__":
    print(json.dumps(collect_20y_and_fx(), indent=2))
