"""Optional observed-book diagnostic. The production quote reader runs at capture.

Execution is an explicit taker proxy. No ability to submit orders. UP book only.
"""

from __future__ import annotations
from collections import defaultdict
import csv
from decimal import Decimal, ROUND_HALF_UP
import io
from math import isfinite
from .common import require, digest, fingerprint, epoch, iso
from .evidence import PINS

FILENAME = "pm5.csv"
BOUNDS = {
    "dev": (epoch("2026-12-08T00:00:00Z"), epoch("2026-12-11T00:00:00Z")),
    "val": (epoch("2026-12-11T00:00:00Z"), epoch("2026-12-16T00:00:00Z")),
    "in_sample": (epoch("2026-12-08T00:00:00Z"), epoch("2026-12-16T00:00:00Z")),
    "test": (epoch("2026-12-16T00:00:00Z"), epoch("2026-12-20T23:00:00Z")),
}
RULES = (
    "pm5.csv is one observed UP book per five-minute contract. run_backtest accepts the complete pm_rolling_touch draft. "
    "At t+180s take only the first valid quote received strictly after arrival and no later than t+190s. "
    "Buy at the UP ask if at or under the cap, up to 100 whole shares, bounded by displayed depth. "
    "Require at least $1 gross consideration. The receipt separates missing_ask, above_limit and below_minimum. Hold to settlement. Fees in USD equal shares × p × (1−p) × "
    "0.05 for BTC and 0.01 for ETH, rounded to 5 decimals. Research uses the Dec 8 and 12 samples. "
    "Windows dev and val each cover one sampled day. Initial capital $10,000. "
    "Unknown proceeds remain pending. Report the conservative floor for any unsettled inventory. "
    "These are historical quotes, not proof of a fill."
)


def load(root, source):
    for key, sha in PINS["rolling"].items():
        path = root / key
        require(
            not path.is_symlink() and digest(path.read_bytes()) == sha,
            "Changed rolling-book capture",
        )
    raw = (root / FILENAME).read_bytes()
    reference = {
        (symbol, int(r["open_ms"])): (r["resolved_ms"], r["up"])
        for symbol in ("btc", "eth")
        for r in source["rounds_" + symbol.upper() + ".csv"]
    }
    contracts = {}
    times = set()
    rows = []
    for item in csv.DictReader(io.StringIO(raw.decode())):
        sym = item["asset"]
        start = int(item["open_ms"])
        k = (sym, start)
        slug = f"{sym}-updown-5m-{start // 1000}"
        token = item["yes_token"]
        require(
            k in reference
            and start % 300000 == 0
            and slug == item["slug"]
            and token.isdecimal()
            and contracts.setdefault(slug, token) == token,
            "Ambiguous market identifier",
        )
        require(
            reference[k] == (item["resolved_ms"], item["outcome_up"])
            and start + 300000 == int(item["close_ms"]),
            "Wrong market result",
        )
        row = dict(
            asset=sym,
            slug=slug,
            yes_token=token,
            open_ms=start,
            close_ms=start + 300000,
            resolved_ms=int(item["resolved_ms"]) if item["resolved_ms"] else None,
            outcome_up=int(item["outcome_up"]) if item["outcome_up"] else None,
        )
        at = int(item["received_ms"]) if item["received_ms"] else None
        values = [
            float(item[k]) if item[k] else None
            for k in ("bid", "bid_size", "ask", "ask_size")
        ]
        b, q, a, v = values
        if at is not None:
            require(
                start <= at < start + 300000
                and (slug, at) not in times
                and all(isfinite(x) and x > 0 for x in values)
                and b < a < 1,
                "Bad quote or duplicate observation",
            )
            times.add((slug, at))
        else:
            require(not any(x is not None for x in values), "Incomplete quote")
        rows.append(dict(row, received_ms=at, bid=b, bid_size=q, ask=a, ask_size=v))
    require(
        len(contracts) == len(set(contracts.values())) == 288 and len(times) == 13413,
        "Rolling-book roster changed",
    )
    return rows


def visible(rows, as_of):
    out = []
    for r in rows:
        if (r["received_ms"] or r["close_ms"]) > as_of:
            continue
        out.append(
            r.copy()
            if r["resolved_ms"] and r["resolved_ms"] <= as_of
            else dict(r, resolved_ms=None, outcome_up=None)
        )
    return out


def fee(asset, qty, ask):
    # Frozen Studio fee convention for the two rolling slugs. The same
    # contract category and rate are used for every candidate and baseline.
    p = Decimal(str(ask))
    rate = {"btc": Decimal("0.05"), "eth": Decimal("0.01")}[asset]
    return float(
        (qty * rate * p * (1 - p)).quantize(Decimal("0.00001"), rounding=ROUND_HALF_UP)
    )


def replay(rows, spec, window):
    require(
        set(spec)
        == {"kind", "assets", "side", "shares", "limit_cents", "delay_ms", "decision_s"}
        and spec["kind"] == "pm_rolling_touch"
        and spec["assets"] == ["btc", "eth"]
        and spec["side"] == "up"
        and spec["decision_s"] == 180
        and spec["shares"] == 100,
        "Preserve the market, decision time, size and side",
    )
    cap, delay = spec["limit_cents"], spec["delay_ms"]
    require(
        type(cap) is type(delay) is int and 1 <= cap <= 35 and delay in (0, 2000),
        "Use an integer limit from 1 to 35 cents and delay_ms 0 or 2000",
    )
    start, end = BOUNDS[window]
    groups = defaultdict(list)
    for r in visible(rows, end):
        if start <= r["open_ms"] < end:
            groups[r["slug"]].append(r)
    events = []
    fills = []
    missed = wide = thin = 0
    for slug, quotes in groups.items():
        decision = quotes[0]["open_ms"] + 180000
        q = min(
            (
                x
                for x in quotes
                if x["received_ms"]
                and decision + delay < x["received_ms"] <= decision + 10000
            ),
            key=lambda row: row["received_ms"],
            default=None,
        )
        if not q:
            missed += 1
            continue
        price = q["ask"]
        if price > cap / 100:
            wide += 1
            continue
        qty = min(100, int(q["ask_size"]))
        if qty * price < 1:
            thin += 1
            continue
        paid = fee(q["asset"], qty, price)
        cost = qty * price + paid
        events.append((q["received_ms"], 1, -cost))
        payout = None
        if q["outcome_up"] is not None:
            payout = qty * q["outcome_up"]
            events.append((q["resolved_ms"], 0, payout))
        fills.append(
            dict(
                slug=slug,
                t=q["received_ms"],
                ask=price,
                qty=qty,
                cost=cost,
                fee=paid,
                proceeds=payout,
            )
        )
    require(
        len(groups) == missed + wide + thin + len(fills) and groups,
        "Incomplete event ledger",
    )
    cash = peak = 10000.0
    dd = 0.0
    # Conservative equity floor: never spend unsettled payouts. The fixed
    # maximum exposure on this sample fits the starting bankroll.
    for _, _, amt in sorted(events):
        cash += amt
        require(cash >= 0, "Insufficient starting equity")
        peak = max(peak, cash)
        dd = max(dd, 100 * (1 - cash / peak))
    settled = [x for x in fills if x["proceeds"] is not None]
    pending = [x for x in fills if x["proceeds"] is None]
    realized = sum(x["proceeds"] - x["cost"] for x in settled)
    reserve = sum(x["cost"] for x in pending)
    require(abs(cash - 10000 - realized + reserve) < 1e-6, "PM cash mismatch")
    result = dict(
        window=window,
        from_utc=iso(start),
        end_exclusive=iso(end),
        engine_version="rolling-touch-proxy-v1",
        contracts=len(groups),
        missing_ask=missed,
        above_limit=wide,
        below_minimum=thin,
        entries=len(fills),
        closed_trades=len(settled),
        unsettled=len(pending),
        pending_cost_usd=round(reserve, 5),
        realized_net_usd=round(realized, 5),
        fees_usd=round(sum(x["fee"] for x in fills), 5),
        final_equity=round(cash, 5),
        return_pct=round((cash - 10000) / 100, 7),
        max_drawdown_pct=round(dd, 7),
        upper_equity=round(cash + sum(x["qty"] for x in pending), 5),
        equity_basis="cash floor, excludes pending proceeds",
        fills_sha256=fingerprint(fills),
        spec=spec,
        data_sha256=fingerprint([q for book in groups.values() for q in book]),
        examples=fills[:4],
    )
    result["receipt_id"] = "pm5_" + fingerprint(result)[:12]
    return result
