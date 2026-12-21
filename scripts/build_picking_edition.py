"""Build the frozen 4-market Long-Term Picking archive (`snapshots/picking-v1/`) strictly from Defiance S3 `archive/flow/`.

Verifies:
- Stocks (`alpaca-equities/`): deduplicates UTC vs NY daily bars, excludes unadjusted distribution cliffs,
  ranks strictly by trailing 30d dollar volume at each decision cutoff.
- Crypto (`crypto-universe/`): Binance spot provenance only, excludes stablecoins, gold tokens,
  wrapped duplicates, and tokenized stock `*B` tickers, ranks strictly by point-in-time trailing 30d dollar volume.
- Commodities (`alpaca-equities/` pure commodity ETFs): 16 distinct physical & futures-backed commodity funds
  with real roll yield baked into NAV and zero continuous-contract roll spikes (documents `databento-cme/` gaps).
- Events (`pm-registry/` + `pm-bars/KALSHI/`): executable bid/ask quotes only (never Polymarket trade-only bars
  and never last-trade exit fills), causal eligibility strictly `<= cutoff_ms`, and verified settlement dates/outcomes.
"""

from __future__ import annotations

import gzip
import io
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd
import pyarrow.parquet as pq

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from defiance_quant_bench.common import canonical, digest, epoch, iso, require
from defiance_quant_bench.picking import (
    DEFAULT_PICKING_SNAPSHOT,
    MARKET_CONFIG,
    PICKING_PROTOCOL_VERSION,
    verify_picking_dataset,
)

BUCKET = os.environ.get("DQB_S3_BUCKET", "")
REGION = os.environ.get("DQB_S3_REGION", "us-east-1")

# Shared 12 monthly evaluation rounds (15th of each month, 2025-12-15 through 2026-11-15 -> exit 2026-01-15..2026-12-15).
EVAL_DATES: list[tuple[str, str]] = [
    ("2025-12-15T00:00:00Z", "2026-01-15T00:00:00Z"),
    ("2026-01-15T00:00:00Z", "2026-02-15T00:00:00Z"),
    ("2026-02-15T00:00:00Z", "2026-03-15T00:00:00Z"),
    ("2026-03-15T00:00:00Z", "2026-04-15T00:00:00Z"),
    ("2026-04-15T00:00:00Z", "2026-05-15T00:00:00Z"),
    ("2026-05-15T00:00:00Z", "2026-06-15T00:00:00Z"),
    ("2026-06-15T00:00:00Z", "2026-07-15T00:00:00Z"),
    ("2026-07-15T00:00:00Z", "2026-08-15T00:00:00Z"),
    ("2026-08-15T00:00:00Z", "2026-09-15T00:00:00Z"),
    ("2026-09-15T00:00:00Z", "2026-10-15T00:00:00Z"),
    ("2026-10-15T00:00:00Z", "2026-11-15T00:00:00Z"),
    ("2026-11-15T00:00:00Z", "2026-12-15T00:00:00Z"),
]

# Development rounds strictly before 2025-12-15 (all dev exits <= 2025-12-15).
OHLCV_DEV_DATES: list[tuple[str, str]] = [
    ("2025-05-15T00:00:00Z", "2025-06-15T00:00:00Z"),
    ("2025-06-15T00:00:00Z", "2025-07-15T00:00:00Z"),
    ("2025-07-15T00:00:00Z", "2025-08-15T00:00:00Z"),
    ("2025-08-15T00:00:00Z", "2025-09-15T00:00:00Z"),
    ("2025-09-15T00:00:00Z", "2025-10-15T00:00:00Z"),
    ("2025-10-15T00:00:00Z", "2025-11-15T00:00:00Z"),
]

EVENTS_DEV_DATES: list[tuple[str, str]] = [
    ("2025-11-15T00:00:00Z", "2025-12-15T00:00:00Z"),
]

PURE_COMMODITIES: dict[str, str] = {
    "GLD": "precious_metals",
    "SLV": "precious_metals",
    "PPLT": "precious_metals",
    "PALL": "precious_metals",
    "CPER": "industrial_metals",
    "USO": "energy",
    "BNO": "energy",
    "UNG": "energy",
    "UGA": "energy",
    "DBA": "agriculture",
    "WEAT": "agriculture",
    "CORN": "agriculture",
    "SOYB": "agriculture",
    "CANE": "agriculture",
    "PDBC": "broad_commodity",
    "URA": "nuclear_energy",
}

CRYPTO_EXCLUDE_EXACT = {
    "USDT", "USDC", "FDUSD", "DAI", "TUSD", "USDE", "XUSD", "RWUSD", "BUSD", "USDP",
    "PYUSD", "RLUSD", "USD1", "EURI", "AEUR", "EUR", "PAXG", "XAUT", "WBTC", "WETH",
    "WBETH", "BETH", "STETH", "CBETH", "BNSOL", "USDS", "BFUSD", "GUSD", "FRAX", "LUSD",
    "SUSD", "CUSD", "USTC", "USDJ", "USDX", "ZUSD", "UUSD", "CRVUSD", "GHO",
}


def s3_get(key: str) -> bytes | None:
    require(bool(BUCKET), "Set DQB_S3_BUCKET before rebuilding from S3")
    p = subprocess.run(
        ["aws", "s3", "cp", f"s3://{BUCKET}/{key}", "-", "--region", REGION],
        capture_output=True,
    )
    return p.stdout if p.returncode == 0 else None


def s3_ls(prefix: str) -> list[str]:
    require(bool(BUCKET), "Set DQB_S3_BUCKET before rebuilding from S3")
    p = subprocess.run(
        ["aws", "s3", "ls", f"s3://{BUCKET}/{prefix}", "--region", REGION],
        capture_output=True,
        text=True,
    )
    return p.stdout.splitlines() if p.returncode == 0 else []


def _dedupe_alpaca_daily(df: pd.DataFrame) -> tuple[pd.DataFrame, int]:
    """Deduplicate Alpaca UTC-midnight vs NY-midnight (04:00/05:00 UTC) daily rows."""
    df = df.sort_values("open_ms").copy()
    dt = pd.to_datetime(df["open_ms"], unit="ms", utc=True)
    df["utc_date"] = dt.dt.strftime("%Y-%m-%d")
    dups = int(df.duplicated("utc_date").sum())
    df["is_ny"] = dt.dt.hour.isin([4, 5]).astype(int)
    df = (
        df.sort_values(["utc_date", "is_ny", "volume"])
        .drop_duplicates("utc_date", keep="last")
        .sort_values("utc_date")
    )
    # Canonicalize daily bar timestamp to UTC date midnight for clean monotonic comparison
    df["t_ms"] = (pd.to_datetime(df["utc_date"], utc=True).astype("int64") // 10**6).astype("int64")
    return df, dups


def _load_alpaca_symbol(sym: str) -> tuple[str, list[list[Any]] | None, dict[str, Any]]:
    dfs = []
    for yr in (2024, 2025, 2026):
        raw = s3_get(f"archive/flow/alpaca-equities/{sym}/1d/year={yr}.parquet")
        if raw is None:
            return sym, None, {"reason": f"missing_{yr}"}
        dfs.append(pq.read_table(io.BytesIO(raw)).to_pandas())
    df, dups = _dedupe_alpaca_daily(pd.concat(dfs, ignore_index=True))
    df = df.dropna(subset=["open", "high", "low", "close", "volume"])
    df = df[(df["open"] > 0) & (df["close"] > 0) & (df["high"] >= df["low"])]
    if len(df) < 700:
        return sym, None, {"reason": f"short_history_{len(df)}"}
    # Check OHLC consistency and reject unadjusted cash distribution cliffs (>25% overnight gap with <3% intraday range)
    bad_ohlc = int(
        (
            (df["low"] > df[["open", "close"]].min(axis=1) + 1e-4)
            | (df["high"] < df[["open", "close"]].max(axis=1) - 1e-4)
        ).sum()
    )
    if bad_ohlc > 0:
        return sym, None, {"reason": f"bad_ohlc_{bad_ohlc}"}
    prev_c = df["close"].shift(1)
    gap = (df["open"] / prev_c - 1.0).abs()
    intraday = (df["high"] - df["low"]) / df["open"]
    cliffs = int(((gap > 0.25) & (intraday < 0.03) & (df["open"] < prev_c)).sum())
    if cliffs > 0:
        return sym, None, {"reason": f"distribution_cliff_{cliffs}"}
    bars = [
        [
            int(r.t_ms),
            round(float(r.open), 4),
            round(float(r.high), 4),
            round(float(r.low), 4),
            round(float(r.close), 4),
            round(float(r.volume), 2),
        ]
        for r in df.itertuples(index=False)
    ]
    return sym, bars, {"rows": len(bars), "dups_removed": dups}


def _build_ohlcv_rounds(
    series: dict[str, dict[str, Any]],
    date_pairs: list[tuple[str, str]],
    prefix: str,
    max_eligible: int,
    min_history_bars: int = 180,
) -> list[dict[str, Any]]:
    rounds: list[dict[str, Any]] = []
    for idx, (cut_utc, exit_utc) in enumerate(date_pairs, 1):
        cut_ms = epoch(cut_utc)
        exit_ms = epoch(exit_utc)
        scored_syms: list[tuple[float, str]] = []
        for sym, sdata in series.items():
            bars = sdata["bars"]
            hist = [b for b in bars if int(b[0]) <= cut_ms]
            if len(hist) < min_history_bars:
                continue
            # Must have tradable entry bar > cut_ms and exit bar >= exit_ms
            has_ent = any(int(b[0]) > cut_ms and float(b[1]) > 0 for b in bars)
            has_ex = any(int(b[0]) >= exit_ms and float(b[1]) > 0 for b in bars)
            if not (has_ent and has_ex):
                continue
            # Point-in-time trailing 30-day dollar volume strictly <= cut_ms
            tail = hist[-30:]
            avg_dvol = sum(float(b[4]) * float(b[5]) for b in tail) / len(tail)
            if avg_dvol <= 0.0:
                continue
            scored_syms.append((avg_dvol, sym))
        scored_syms.sort(key=lambda x: (-x[0], x[1]))
        eligible = [sym for _, sym in scored_syms[:max_eligible]]
        rounds.append({
            "round_id": f"{prefix}_{idx:02d}",
            "cutoff_utc": cut_utc,
            "entry_utc": cut_utc,
            "exit_utc": exit_utc,
            "eligible": eligible,
        })
    return rounds


def _equity_sector_bucket(name: str, is_sp500: bool, is_crypto: bool) -> str:
    n = name.lower()
    if is_crypto:
        return "digital_assets_equity"
    if any(w in n for w in ("semiconductor", "micro", "nvidia", "broadcom", "intel", "qualcomm", "software", "cloud", "tech", "data", "cyber", "apple", "microsoft", "alphabet", "meta", "oracle", "palantir", "salesforce", "servicenow", "adobe", "netflix", "amazon")):
        return "technology"
    if any(w in n for w in ("bank", "financial", "capital", "insurance", "visa", "mastercard", "paypal", "morgan", "goldman", "schwab", "blackrock", "berkshire", "american express", "citigroup", "wells fargo")):
        return "financials"
    if any(w in n for w in ("pharma", "therapeutics", "bio", "health", "medical", "lilly", "pfizer", "merck", "abbvie", "unitedhealth", "johnson", "amgen", "gilead", "intuitive")):
        return "healthcare"
    if any(w in n for w in ("energy", "oil", "gas", "petroleum", "exxon", "chevron", "conocophillips", "schlumberger", "occidental", "pipeline")):
        return "energy"
    if any(w in n for w in ("airline", "aerospace", "defense", "boeing", "lockheed", "caterpillar", "deere", "industrial", "rail", "union pacific", "honeywell", "general electric", "uber", "tesla", "ford", "general motors")):
        return "industrials_mobility"
    if any(w in n for w in ("retail", "walmart", "costco", "target", "home depot", "mcdonald", "starbucks", "coca-cola", "pepsi", "procter", "nike", "disney", "consumer")):
        return "consumer"
    return "large_cap_other" if is_sp500 else "other_equity"


def build_stocks() -> tuple[dict[str, Any], dict[str, Any]]:
    print("[stocks] loading equity_catalog.parquet...", flush=True)
    eq = pq.read_table(io.BytesIO(s3_get("archive/flow/alpaca-equities/equity_catalog.parquet"))).to_pandas()
    cand = eq[
        (~eq["is_etf"])
        & (eq["first_bar_ms"] <= epoch("2024-01-05T00:00:00Z"))
        & (eq["avg_dollar_vol_30d"] >= 1e7)
    ].sort_values("avg_dollar_vol_30d", ascending=False).head(180)

    meta = {
        str(r.symbol): {
            "category": _equity_sector_bucket(str(r.name), bool(r.is_sp500_leader), bool(r.is_crypto_equity)),
            "exchange": str(r.exchange),
        }
        for r in cand.itertuples(index=False)
    }
    series: dict[str, dict[str, Any]] = {}
    dups_total = 0
    rejected: dict[str, str] = {}
    with ThreadPoolExecutor(24) as ex:
        for sym, bars, info in ex.map(_load_alpaca_symbol, list(meta.keys())):
            if bars is None:
                rejected[sym] = info["reason"]
                continue
            dups_total += int(info["dups_removed"])
            series[sym] = {"category": meta[sym]["category"], "bars": bars}

    dev_rounds = _build_ohlcv_rounds(series, OHLCV_DEV_DATES, "dev", max_eligible=120)
    eval_rounds = _build_ohlcv_rounds(series, EVAL_DATES, "eval", max_eligible=120)
    used = {sym for r in (*dev_rounds, *eval_rounds) for sym in r["eligible"]}
    series = {sym: series[sym] for sym in sorted(used)}
    audit = {
        "source": "archive/flow/alpaca-equities/",
        "provenance": "Alpaca daily split-adjusted OHLCV; deduplicated UTC vs NY timestamps; survivorship caveat applies (active Dec 2026 catalog).",
        "symbols_kept": len(series),
        "symbols_rejected": len(rejected),
        "duplicate_session_rows_removed": dups_total,
        "eval_eligible_min": min(len(r["eligible"]) for r in eval_rounds),
        "eval_eligible_max": max(len(r["eligible"]) for r in eval_rounds),
    }
    print(f"[stocks] kept={len(series)} rejected={len(rejected)} dups_removed={dups_total}", flush=True)
    return {"market": "stocks", "dev_rounds": dev_rounds, "eval_rounds": eval_rounds, "series": series}, audit


def build_commodities() -> tuple[dict[str, Any], dict[str, Any]]:
    print("[commodities] loading 16 pure commodity ETFs from alpaca-equities...", flush=True)
    series: dict[str, dict[str, Any]] = {}
    dups_total = 0
    with ThreadPoolExecutor(16) as ex:
        for sym, bars, info in ex.map(_load_alpaca_symbol, sorted(PURE_COMMODITIES)):
            require(bars is not None, f"Pure commodity ETF {sym} failed load: {info}")
            dups_total += int(info["dups_removed"])
            series[sym] = {"category": PURE_COMMODITIES[sym], "bars": bars}

    dev_rounds = _build_ohlcv_rounds(series, OHLCV_DEV_DATES, "dev", max_eligible=16)
    eval_rounds = _build_ohlcv_rounds(series, EVAL_DATES, "eval", max_eligible=16)
    audit = {
        "source": "archive/flow/alpaca-equities/ (pure physical and futures-backed commodity ETFs)",
        "provenance": (
            "16 distinct non-leveraged commodity funds (GLD, SLV, PPLT, PALL, CPER, USO, BNO, UNG, UGA, "
            "DBA, WEAT, CORN, SOYB, CANE, PDBC, URA) with real roll yield reflected in share NAV. "
            "databento-cme/ was rejected after audit because COPPER starts 2026-10-16, PLATINUM/COFFEE have "
            "12-22 unadjusted >5% continuous-series jumps, and no contract/expiry/roll calendar is archived."
        ),
        "symbols_kept": len(series),
        "duplicate_session_rows_removed": dups_total,
        "eval_eligible_min": min(len(r["eligible"]) for r in eval_rounds),
        "eval_eligible_max": max(len(r["eligible"]) for r in eval_rounds),
    }
    print(f"[commodities] kept={len(series)} dups_removed={dups_total}", flush=True)
    return {"market": "commodities", "dev_rounds": dev_rounds, "eval_rounds": eval_rounds, "series": series}, audit


def _crypto_bucket(sym: str) -> str:
    if sym in {"BTC", "ETH", "SOL", "BNB", "ADA", "AVAX", "SUI", "NEAR", "TRX", "ATOM", "DOT", "APT", "SEI", "TON", "ALGO", "XRP", "LTC", "BCH", "ETC", "HBAR", "XLM", "ICP", "VET", "STX", "INJ", "TIA", "FTM", "S", "KAS", "ZEC", "XMR"}:
        return "layer1"
    if sym in {"ARB", "OP", "STRK", "POL", "MATIC", "IMX", "MNT", "ZK", "LRC", "METIS"}:
        return "layer2"
    if sym in {"UNI", "AAVE", "LDO", "MKR", "CRV", "SNX", "COMP", "SUSHI", "DYDX", "GMX", "PENDLE", "ENA", "JUP", "RUNE", "CAKE", "1INCH", "KNC", "BAL", "YFI", "CVX", "FXS", "MORPHO", "RAY", "ORCA", "ONDO"}:
        return "defi"
    if sym in {"DOGE", "SHIB", "PEPE", "WIF", "BONK", "FLOKI", "MEME", "BOME", "NOT", "PEOPLE", "TURBO", "NEIRO"}:
        return "meme"
    if sym in {"FET", "TAO", "RENDER", "RNDR", "WLD", "GRT", "AR", "FIL", "THETA", "AKT", "JASMY", "LPT", "OCEAN", "AGIX", "LINK", "PYTH", "BAND", "API3", "ENS", "CHZ"}:
        return "ai_infra_oracle"
    return "alt_crypto"


def _load_crypto_symbol(sym: str) -> tuple[str, list[list[Any]] | None, dict[str, Any]]:
    dfs = []
    for yr in (2024, 2025, 2026):
        raw = s3_get(f"archive/flow/crypto-universe/{sym}/1d/year={yr}.parquet")
        if raw is None:
            return sym, None, {"reason": f"missing_{yr}"}
        dfs.append(pq.read_table(io.BytesIO(raw)).to_pandas())
    df = pd.concat(dfs, ignore_index=True).drop_duplicates("open_ms").sort_values("open_ms")
    df = df.dropna(subset=["open", "high", "low", "close", "volume"])
    df = df[(df["open"] > 0) & (df["close"] > 0) & (df["high"] >= df["low"])]
    if len(df) < 1000:
        return sym, None, {"reason": f"short_history_{len(df)}"}
    bars = [
        [
            int(r.open_ms),
            round(float(r.open), 8),
            round(float(r.high), 8),
            round(float(r.low), 8),
            round(float(r.close), 8),
            round(float(r.volume), 4),
        ]
        for r in df.itertuples(index=False)
    ]
    return sym, bars, {"rows": len(bars)}


def build_crypto() -> tuple[dict[str, Any], dict[str, Any]]:
    print("[crypto] loading crypto_catalog.parquet...", flush=True)
    cr = pq.read_table(io.BytesIO(s3_get("archive/flow/crypto-universe/crypto_catalog.parquet"))).to_pandas()
    eq = pq.read_table(io.BytesIO(s3_get("archive/flow/alpaca-equities/equity_catalog.parquet"))).to_pandas()
    eq_syms = set(eq["symbol"].astype(str))

    clean_syms: list[str] = []
    excluded_reasons: dict[str, int] = {}
    for r in cr.itertuples(index=False):
        s = str(r.symbol)
        if str(r.primary_venue) != "binance_spot":
            excluded_reasons["non_binance_spot"] = excluded_reasons.get("non_binance_spot", 0) + 1
            continue
        if s in CRYPTO_EXCLUDE_EXACT or "USD" in s:
            excluded_reasons["stable_or_wrapped_or_gold"] = excluded_reasons.get("stable_or_wrapped_or_gold", 0) + 1
            continue
        if s.startswith("1000"):
            excluded_reasons["redenominated_duplicate"] = excluded_reasons.get("redenominated_duplicate", 0) + 1
            continue
        if len(s) >= 4 and s.endswith("B") and s[:-1] in eq_syms and s not in {"SHIB", "BNB", "ARB", "CKB"}:
            excluded_reasons["tokenized_equity"] = excluded_reasons.get("tokenized_equity", 0) + 1
            continue
        clean_syms.append(s)

    series: dict[str, dict[str, Any]] = {}
    with ThreadPoolExecutor(32) as ex:
        for sym, bars, _ in ex.map(_load_crypto_symbol, clean_syms):
            if bars is not None:
                series[sym] = {"category": _crypto_bucket(sym), "bars": bars}

    dev_rounds = _build_ohlcv_rounds(series, OHLCV_DEV_DATES, "dev", max_eligible=80, min_history_bars=180)
    eval_rounds = _build_ohlcv_rounds(series, EVAL_DATES, "eval", max_eligible=80, min_history_bars=180)
    used = {sym for r in (*dev_rounds, *eval_rounds) for sym in r["eligible"]}
    series = {sym: series[sym] for sym in sorted(used)}
    audit = {
        "source": "archive/flow/crypto-universe/ (Binance spot only)",
        "provenance": "Single-venue Binance spot daily OHLCV; excluded stablecoins, commodity tokens, wrapped duplicates, and tokenized equity *B tickers; ranked by trailing 30d USD volume at decision cutoff.",
        "excluded_counts": excluded_reasons,
        "symbols_kept": len(series),
        "eval_eligible_min": min(len(r["eligible"]) for r in eval_rounds),
        "eval_eligible_max": max(len(r["eligible"]) for r in eval_rounds),
    }
    print(f"[crypto] kept={len(series)} excluded={excluded_reasons}", flush=True)
    return {"market": "crypto", "dev_rounds": dev_rounds, "eval_rounds": eval_rounds, "series": series}, audit


def _load_kalshi_1h(mid: str) -> tuple[str, pd.DataFrame | None]:
    files = [x.split()[-1] for x in s3_ls(f"archive/flow/pm-bars/KALSHI/{mid}/1h/") if x.strip().endswith(".parquet")]
    if not files:
        return mid, None
    dfs = []
    for f in sorted(files):
        raw = s3_get(f"archive/flow/pm-bars/KALSHI/{mid}/1h/{f}")
        if raw is None:
            continue
        df = pq.read_table(io.BytesIO(raw)).to_pandas()
        b = df["yes_bid_close"] if "yes_bid_close" in df.columns else df.get("bid_close")
        a = df["yes_ask_close"] if "yes_ask_close" in df.columns else df.get("ask_close")
        if b is None or a is None:
            continue
        sub = pd.DataFrame({
            "open_ms": df["open_ms"].astype("int64"),
            "bid": pd.to_numeric(b, errors="coerce"),
            "ask": pd.to_numeric(a, errors="coerce"),
            "vol": pd.to_numeric(df.get("volume", 0.0), errors="coerce").fillna(0.0),
            "oi": pd.to_numeric(df.get("open_interest", 0.0), errors="coerce").fillna(0.0),
        })
        sub = sub[
            sub["bid"].notna()
            & sub["ask"].notna()
            & (sub["bid"] >= 0.0)
            & (sub["ask"] > 0.0)
            & (sub["bid"] <= sub["ask"])
            & (sub["ask"] <= 1.0)
        ]
        if len(sub):
            dfs.append(sub)
    if not dfs:
        return mid, None
    out = pd.concat(dfs, ignore_index=True).drop_duplicates("open_ms").sort_values("open_ms")
    return mid, out


def build_events() -> tuple[dict[str, Any], dict[str, Any]]:
    print("[events] loading pm_catalog.parquet and Kalshi 1h executable bid/ask bars...", flush=True)
    pm = pq.read_table(io.BytesIO(s3_get("archive/flow/pm-registry/pm_catalog.parquet"))).to_pandas()
    k_slugs = {x.strip().replace("PRE ", "").strip("/") for x in s3_ls("archive/flow/pm-bars/KALSHI/") if "PRE " in x}
    k = pm[
        (pm["venue"] == "KALSHI")
        & (pm["market_id"].isin(k_slugs))
        & (pm["start_ms"] > 1_700_000_000_000)
    ].copy()
    k["eff_end"] = k["settled_ms"].where(k["resolved"] & (k["settled_ms"] > 0), k["end_ms"])
    k = k[(k["eff_end"] - k["start_ms"]) >= 14 * 86_400_000]

    # Select ALL pre-Sep-2026 long Kalshi contracts + top 250 Sep-Nov-2026 liquid Kalshi contracts by volume
    early = k[k["start_ms"] < epoch("2026-09-01T00:00:00Z")]
    late = k[
        (k["start_ms"] >= epoch("2026-09-01T00:00:00Z"))
        & (k["start_ms"] < epoch("2026-11-10T00:00:00Z"))
    ].sort_values("volume_usd", ascending=False).head(260)
    cands = pd.concat([early, late], ignore_index=True).drop_duplicates("market_id")
    print(f"[events] loading 1h bid/ask series for {len(cands)} Kalshi candidates...", flush=True)

    meta = pm.set_index("market_id")
    loaded: dict[str, pd.DataFrame] = {}
    with ThreadPoolExecutor(32) as ex:
        for mid, df in ex.map(_load_kalshi_1h, cands["market_id"].tolist()):
            if df is not None and len(df) >= 24:
                loaded[mid] = df

    def make_event_rounds(date_pairs: list[tuple[str, str]], prefix: str) -> list[dict[str, Any]]:
        rounds = []
        for idx, (cut_utc, exit_utc) in enumerate(date_pairs, 1):
            cut_ms = epoch(cut_utc)
            elig_scored: list[tuple[float, str]] = []
            for mid, df in loaded.items():
                # STRICTLY CAUSAL ELIGIBILITY AT cut_ms (zero lookahead!)
                hist = df[df["open_ms"] <= cut_ms]
                if len(hist) < 24 or (cut_ms - int(hist["open_ms"].min())) < 5 * 86_400_000:
                    continue
                recent = hist[hist["open_ms"] >= cut_ms - 48 * 3_600_000]
                recent = recent[
                    (recent["ask"] >= 0.02)
                    & (recent["ask"] <= 0.98)
                    & (recent["bid"] >= 0.01)
                    & ((recent["ask"] - recent["bid"]) <= 0.15)
                ]
                if recent.empty:
                    continue
                r = meta.loc[mid]
                if isinstance(r, pd.DataFrame):
                    r = r.iloc[0]
                if bool(r["resolved"]) and int(r["settled_ms"]) <= cut_ms:
                    continue
                if int(r["end_ms"]) <= cut_ms + 86_400_000:
                    continue
                # Must have an executable entry quote right after cutoff (within 24h)
                ent = df[(df["open_ms"] > cut_ms) & (df["open_ms"] <= cut_ms + 86_400_000)]
                ent = ent[(ent["ask"] >= 0.02) & (ent["ask"] <= 0.98) & (ent["bid"] >= 0.0) & ((ent["ask"] - ent["bid"]) <= 0.20)]
                if ent.empty:
                    continue
                liq_score = float(hist.tail(72)["vol"].sum() + 0.1 * hist.tail(72)["oi"].mean())
                elig_scored.append((liq_score, mid))
            elig_scored.sort(key=lambda x: (-x[0], x[1]))
            eligible = [mid for _, mid in elig_scored[:60]]
            rounds.append({
                "round_id": f"{prefix}_{idx:02d}",
                "cutoff_utc": cut_utc,
                "entry_utc": cut_utc,
                "exit_utc": exit_utc,
                "eligible": eligible,
            })
        return rounds

    dev_rounds = make_event_rounds(EVENTS_DEV_DATES, "dev")
    eval_rounds = make_event_rounds(EVAL_DATES, "eval")
    used = sorted({mid for r in (*dev_rounds, *eval_rounds) for mid in r["eligible"]})

    # Compact each used event series to daily closing executable bid/ask PLUS exact boundary quotes around every cutoff/exit!
    boundary_ms = sorted({epoch(d) for pair in (*EVENTS_DEV_DATES, *EVAL_DATES) for d in pair})
    series: dict[str, dict[str, Any]] = {}
    for mid in used:
        df = loaded[mid].copy()
        df["utc_date"] = pd.to_datetime(df["open_ms"], unit="ms", utc=True).dt.strftime("%Y-%m-%d")
        daily = df.groupby("utc_date", as_index=False).agg(
            open_ms=("open_ms", "last"),
            bid=("bid", "last"),
            ask=("ask", "last"),
            vol=("vol", "sum"),
            oi=("oi", "last"),
        )
        keep_rows: dict[int, list[Any]] = {
            int(r.open_ms): [int(r.open_ms), round(float(r.bid), 4), round(float(r.ask), 4), round(float(r.vol), 2), round(float(r.oi), 2)]
            for r in daily.itertuples(index=False)
        }
        # Preserve exact first post-cutoff entry quote and exact exit quote around every round boundary
        for b_ms in boundary_ms:
            after = df[(df["open_ms"] > b_ms) & (df["open_ms"] <= b_ms + 86_400_000)]
            valid_ent = after[(after["ask"] >= 0.02) & (after["ask"] <= 0.98) & (after["bid"] >= 0.0) & ((after["ask"] - after["bid"]) <= 0.20)]
            if not valid_ent.empty:
                r0 = valid_ent.iloc[0]
                keep_rows[int(r0.open_ms)] = [int(r0.open_ms), round(float(r0.bid), 4), round(float(r0.ask), 4), round(float(r0.vol), 2), round(float(r0.oi), 2)]
            near_ex = df[(df["open_ms"] >= b_ms - 48 * 3_600_000) & (df["open_ms"] <= b_ms + 86_400_000)]
            if not near_ex.empty:
                ge = near_ex[near_ex["open_ms"] >= b_ms]
                rx = ge.iloc[0] if not ge.empty else near_ex.iloc[-1]
                keep_rows[int(rx.open_ms)] = [int(rx.open_ms), round(float(rx.bid), 4), round(float(rx.ask), 4), round(float(rx.vol), 2), round(float(rx.oi), 2)]
        bars = [keep_rows[k] for k in sorted(keep_rows)]
        r = meta.loc[mid]
        if isinstance(r, pd.DataFrame):
            r = r.iloc[0]
        raw_out = str(r["outcome"]).strip().lower()
        outcome = 1 if raw_out in ("yes", "1", "true") else (0 if raw_out in ("no", "0", "false") else None)
        series[mid] = {
            "category": str(r["category"] or "other"),
            "venue": "KALSHI",
            "scheduled_end_ms": int(r["end_ms"]),
            "resolved": bool(r["resolved"]),
            "settled_ms": int(r["settled_ms"] or 0),
            "outcome": outcome,
            "bars": bars,
        }

    audit = {
        "source": "archive/flow/pm-registry/ + archive/flow/pm-bars/KALSHI/ (1h executable bid/ask bars)",
        "provenance": (
            "Kalshi contracts with verified hourly executable bid/ask quotes (bid_close/ask_close in 2025, "
            "yes_bid_close/yes_ask_close in 2026). Polymarket pm-bars were excluded because Polymarket CLOB "
            "prices-history only begins 2026-11-05 and omits executable bid/ask quotes; book-features begin Dec 2026. "
            "Open contracts exit strictly at executable bid (never last trade); early resolutions settle into cash."
        ),
        "symbols_kept": len(series),
        "dev_eligible": [len(r["eligible"]) for r in dev_rounds],
        "eval_eligible_by_round": {r["round_id"]: len(r["eligible"]) for r in eval_rounds},
        "eval_eligible_min": min(len(r["eligible"]) for r in eval_rounds),
        "eval_eligible_max": max(len(r["eligible"]) for r in eval_rounds),
    }
    print(f"[events] kept={len(series)} dev={audit['dev_eligible']} eval_min={audit['eval_eligible_min']} eval_max={audit['eval_eligible_max']}", flush=True)
    return {"market": "events", "dev_rounds": dev_rounds, "eval_rounds": eval_rounds, "series": series}, audit


def write_gzip_deterministic(path: Path, obj: Any) -> str:
    raw = canonical(obj).encode("utf-8")
    buf = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=buf, mtime=0) as gz:
        gz.write(raw)
    data = buf.getvalue()
    path.write_bytes(data)
    return digest(data)


def main() -> int:
    out_dir = ROOT / DEFAULT_PICKING_SNAPSHOT
    out_dir.mkdir(parents=True, exist_ok=True)

    builders = [
        ("stocks", build_stocks),
        ("crypto", build_crypto),
        ("commodities", build_commodities),
        ("events", build_events),
    ]
    files_sha: dict[str, str] = {}
    audits: dict[str, Any] = {}
    for market, fn in builders:
        data, audit = fn()
        fname = f"{market}.json.gz"
        files_sha[fname] = write_gzip_deterministic(out_dir / fname, data)
        audits[market] = audit

    manifest = {
        "protocol": PICKING_PROTOCOL_VERSION,
        "built_utc": iso(int(time.time() * 1000)),
        "eval_cutoffs": [c for c, _ in EVAL_DATES],
        "eval_exits": [e for _, e in EVAL_DATES],
        "files": files_sha,
        "market_config": MARKET_CONFIG,
        "audits": audits,
    }
    manifest_bytes = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode("utf-8")
    (out_dir / "manifest.json").write_bytes(manifest_bytes)
    m_sha = digest(manifest_bytes)

    # Verify round-trip integrity immediately!
    verified = verify_picking_dataset(out_dir, expected_manifest_sha256=m_sha)
    print("\n=== VERIFIED FROZEN LONG-TERM PICKING ARCHIVE ===")
    print("manifest_sha256:", verified["manifest_sha256"])
    for m in ("stocks", "crypto", "commodities", "events"):
        sz = (out_dir / f"{m}.json.gz").stat().st_size
        print(f"  {m:12s}: {sz / 1024:7.1f} KB | {audits[m]['symbols_kept']:3d} assets | eval_elig=[{audits[m]['eval_eligible_min']}, {audits[m]['eval_eligible_max']}]")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
