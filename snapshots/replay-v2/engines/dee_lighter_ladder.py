"""Replay post-only Lighter quotes against native BTC prints and a causal Binance leader."""

from __future__ import annotations

import hashlib
import json
import math
from collections import deque
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone

HOUR = 3_600_000
TICK = 0.1
LOT = 0.00001
INITIAL_CASH = 10_000


def iso(ms):
    return (
        datetime.fromtimestamp(ms / 1000, timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


@dataclass(frozen=True)
class Terms:
    levels: int = 15
    spacing: float = 0.5
    retreat: float = 2.0
    trigger: float = 1.0
    refresh: int = 250
    size: float = 100.0
    quota: int = 1000
    latency: int = 50
    inventory: float = 3000.0
    opening: float = 0.5
    fee: float = 0.4
    reprice: float = 0.5
    write_cap: int = 4000

    @classmethod
    def parse(cls, raw):
        bounds = dict(
            levels=(1, 32),
            spacing=(0.05, 100),
            retreat=(0, 100),
            trigger=(0.05, 100),
            refresh=(50, 60_000),
            size=(10, 10_000),
            quota=(0, 15_000_000),
            latency=(1, 5000),
            inventory=(10, 10_000),
            opening=(0.05, 100),
            fee=(0, 10),
            reprice=(0, 100),
            write_cap=(2, 4000),
        )
        if not isinstance(raw, dict) or set(raw) - bounds.keys():
            raise ValueError("Unknown ladder setting")
        terms = cls(**raw)
        for key, (lo, hi) in bounds.items():
            value = getattr(terms, key)
            if (
                type(value) not in (int, float)
                or not math.isfinite(value)
                or not lo <= value <= hi
            ):
                raise ValueError(f"Invalid {key}")
            if (
                key in ("levels", "refresh", "quota", "latency", "write_cap")
                and type(value) is not int
            ):
                raise ValueError(f"{key} must be a whole number")
        return terms


def simulate(events, t, start, end, *, capture=True):
    """Events (available ms, kind, price/bid, qty/ask), sorted with prints before book decisions.
    Lighter bids/asks and prints are integer price ticks. Sell aggressors have negative size.
    Market-by-price snapshots cannot identify the position of a hypothetical resting order.
    """
    bid = ask = bid_at = leader_at = 0
    anchor = 0.0
    direction = 0
    retreat_until = refresh_at = 0
    orders = {}  # (side, level) -> (integer tick price, remaining BTC)
    pending = {}  # one outstanding post-only create/modify/cancel per level
    arrival = end + 1
    qty = cost_basis = cash_pnl = paid = filled_usd = 0.0
    money = float(t.quota)
    write_times = deque()
    transport_blocked = 0
    pacing_skips = 0
    free_at = 0
    spent = earned = free = blocked = executions = submitted = cancellations = (
        rejected
    ) = 0
    first_block = None
    pos_peak = drawdown = 0.0
    high = INITIAL_CASH
    curve = []
    candles = []
    quota_curve = []
    closed_lots = []
    lots = deque()
    native_volume = {}
    net_cash = 0.0
    last_mark = None
    last_bucket = None
    bucket_ohlc = None
    settled = wins = 0

    def snapshot(at):
        if not bid or not ask:
            return
        mark = (bid + ask) * TICK / 2
        equity = INITIAL_CASH + cash_pnl + qty * (mark - cost_basis) - paid
        point = [iso(at), round(equity, 8)]
        if curve and curve[-1][0] == point[0]:
            curve[-1] = point
            quota_curve[-1][1] = round(money, 3)
        else:
            curve.append(point)
            quota_curve.append([point[0], round(money, 3)])

    for stamp, kind, px, size in events:
        if stamp < start or stamp >= end:
            continue
        # Orders acknowledged at the same millisecond as a print cannot claim priority over it.
        if pending and arrival < stamp:
            for key, (target, order_qty, modify) in pending.items():
                side = key[0]
                if not order_qty:
                    orders.pop(key, None)
                elif modify and key not in orders:
                    rejected += 1  # A replace cannot recreate a fully filled order.
                elif (
                    bid
                    and stamp - bid_at <= 2000
                    and (target < ask if side == 1 else target > bid)
                ):
                    orders[key] = (target, order_qty)
                else:
                    rejected += 1
            pending.clear()
        if kind == 0:  # one real aggressor print, shared across all touched levels
            bucket = stamp // 60_000
            native_volume[bucket] = native_volume.get(bucket, 0.0) + abs(size)
            if not bid or not orders:
                continue
            side = 1 if size < 0 else -1
            remaining = abs(size)
            eligible = sorted(
                (
                    (-side * price, level)
                    for (s, level), (price, _) in orders.items()
                    if s == side and side * (price - px) > 0
                )
            )
            for _, level in eligible:
                key = (side, level)
                price, offered = orders[key]
                # Crossed strictly through our price. An equal-price touch alone cannot establish a fill.
                fill = min(offered, remaining)
                if fill <= 1e-10:
                    continue
                fill_px = price * TICK
                notional = fill * fill_px
                fee = notional * t.fee / 10_000
                paid += fee
                filled_usd += notional
                # BTC volume earns one unit per USD 2. A fill is the only source of earned units.
                before = money
                money = min(15_000_000, money + notional / 2)
                earned += money - before
                signed = side * fill
                net_cash -= signed * fill_px + fee
                left = fill
                while left > 1e-10 and lots and lots[0][0] != side:
                    entry_side, entry_qty, entry_px, entry_at = lots[0]
                    matched = min(left, entry_qty)
                    fees = matched * (entry_px + fill_px) * t.fee / 10_000
                    net = entry_side * matched * (fill_px - entry_px) - fees
                    settled += 1
                    wins += int(net > 0)
                    if capture:
                        closed_lots.append(
                            dict(
                                entry=iso(entry_at),
                                exit=iso(stamp),
                                side="long" if entry_side == 1 else "short",
                                entry_price=entry_px,
                                exit_price=fill_px,
                                price=fill_px,
                                qty=matched,
                                fee=fees,
                                pnl=net,
                                venue="Lighter",
                                instrument="BTC",
                                reason="Maker inventory closed FIFO",
                            )
                        )
                    left -= matched
                    if entry_qty - matched < 1e-10:
                        lots.popleft()
                    else:
                        lots[0] = (entry_side, entry_qty - matched, entry_px, entry_at)
                if left > 1e-10:
                    lots.append((side, left, fill_px, stamp))
                realized = 0.0
                closing = qty * signed < 0
                if closing:
                    closed_qty = min(abs(qty), fill)
                    realized = (
                        closed_qty * (fill_px - cost_basis) * (1 if qty > 0 else -1)
                    )
                    cash_pnl += realized
                if not closing:
                    cost_basis = (abs(qty) * cost_basis + notional) / (abs(qty) + fill)
                elif fill > abs(qty):
                    cost_basis = fill_px
                qty += signed
                if abs(qty) < 1e-10:
                    qty = cost_basis = 0.0
                executions += 1
                mark = (bid + ask) * TICK / 2
                marked = INITIAL_CASH + net_cash + qty * mark
                high = max(high, marked)
                drawdown = max(drawdown, (1 - marked / high) * 100)
                pos_peak = max(pos_peak, abs(qty) * mark)
                remaining -= fill
                if offered - fill < 1e-9:
                    del orders[key]
                else:
                    orders[key] = (price, offered - fill)
                if remaining < 1e-9:
                    break
        elif kind == 1:
            bid, ask, bid_at = int(px), int(size), stamp
            mid = (bid + ask) * TICK / 2
            last_mark = mid
            peak_now = INITIAL_CASH + cash_pnl + qty * (mid - cost_basis) - paid
            high = max(high, peak_now)
            drawdown = max(drawdown, (1 - peak_now / high) * 100)
            pos_peak = max(pos_peak, abs(qty) * mid)
            bucket = stamp // 60_000
            if bucket != last_bucket:
                if bucket_ohlc:
                    candles.append(bucket_ohlc)
                snapshot(stamp)
                last_bucket, bucket_ohlc = (
                    bucket,
                    [iso(bucket * 60000), mid, mid, mid, mid, 0],
                )
            bucket_ohlc[2] = max(bucket_ohlc[2], mid)
            bucket_ohlc[3] = min(bucket_ohlc[3], mid)
            bucket_ohlc[4] = mid
        else:  # observable Binance BTC futures price, used only after arrival
            leader = px
            if not anchor or stamp - leader_at > 2000:
                anchor, direction, retreat_until = leader, 0, 0
            move = (leader / anchor - 1) * 10_000
            if abs(move) >= t.trigger:
                direction = 1 if move > 0 else -1
                anchor, retreat_until = leader, stamp + 1000
            leader_at = stamp

        if kind == 0 or not bid or not leader_at or stamp < refresh_at or pending:
            continue
        stale = stamp - bid_at > 2000 or stamp - leader_at > 2000
        refresh_at = stamp + t.refresh
        while write_times and write_times[0] <= stamp - 60000:
            write_times.popleft()
        mid_ticks = (bid + ask) / 2
        # Starting from the original outstanding orders also covers fills while a replace is in transit.
        rooms = {s: max(0, t.inventory / (mid_ticks * TICK) - s * qty) for s in (1, -1)}
        for level in range(t.levels):
            for side in (1, -1):
                room = rooms[side]
                key = (side, level)
                retreat = (
                    t.retreat if stamp < retreat_until and side == -direction else 0
                )
                offset = t.opening + level * t.spacing + retreat
                raw = mid_ticks * (1 - side * offset / 10_000)
                target = (
                    min(ask - 1, math.floor(raw))
                    if side == 1
                    else max(bid + 1, math.ceil(raw))
                )
                clip = math.floor(min(room, t.size / (target * TICK)) / LOT) * LOT
                minimum = math.ceil(10 / (target * TICK * LOT)) * LOT
                if clip < minimum <= room and t.size >= 10:
                    clip = minimum
                old = orders.get(key)
                if stale or clip * target * TICK < 10 or clip < 0.00007:
                    if old:
                        pending[key] = (0, 0, True)
                        cancellations += (
                            1  # Single-order cancellation consumes no volume quota.
                        )
                    continue
                if (
                    old
                    and old[1] <= room + 1e-10
                    and abs(target - old[0]) / old[0] * 10_000 <= t.reprice
                ):
                    rooms[side] -= old[1]
                    continue
                if len(write_times) >= 4000:
                    transport_blocked += 1
                    if old:
                        rooms[side] -= old[1]
                    continue
                if len(write_times) >= t.write_cap:
                    pacing_skips += 1
                    if old:
                        rooms[side] -= old[1]
                    continue
                if stamp >= free_at:
                    free_at = stamp + 15_000
                    free += 1
                elif money >= 1:
                    spent += 1
                    money -= 1
                else:
                    blocked += 1
                    if first_block is None:
                        first_block = stamp
                    if old:
                        rooms[side] -= old[1]
                    continue
                submitted += 1
                write_times.append(stamp)
                rooms[side] -= clip
                pending[key] = (target, clip, old is not None)
        if pending:
            arrival = stamp + t.latency
    if last_mark is None or not leader_at:
        raise ValueError("Missing overlapping Lighter books, prints or Binance leader")
    if bucket_ohlc:
        candles.append(bucket_ohlc)
    snapshot(end - 1)
    equity = INITIAL_CASH + cash_pnl + qty * (last_mark - cost_basis) - paid
    if not math.isclose(
        equity, INITIAL_CASH + net_cash + qty * last_mark, abs_tol=1e-6
    ):
        raise ArithmeticError("Wallet cash and marked inventory do not reconcile")
    for candle in candles:
        bucket = (
            int(datetime.fromisoformat(candle[0].replace("Z", "+00:00")).timestamp())
            // 60
        )
        candle[5] = native_volume.get(bucket, 0.0)
    if capture:
        open_pnl = sum(
            side * n * (last_mark - px) - n * px * t.fee / 10_000
            for side, n, px, _ in lots
        )
        if not math.isclose(
            equity - INITIAL_CASH,
            sum(x["pnl"] for x in closed_lots) + open_pnl,
            abs_tol=1e-6,
        ):
            raise ArithmeticError("FIFO closes and open inventory do not reconcile")
    return dict(
        equity=equity,
        ret=(equity / INITIAL_CASH - 1) * 100,
        drawdown=drawdown,
        pnl=equity - INITIAL_CASH,
        qty=qty,
        fee=paid,
        notional=filled_usd,
        executions=executions,
        realized=cash_pnl,
        submitted=submitted,
        free=free,
        spent=spent,
        earned=earned,
        quota_end=money,
        blocked=blocked,
        pacing_skips=pacing_skips,
        transport_blocked=transport_blocked,
        first_block=first_block,
        cancels=cancellations,
        rejected=rejected,
        peak_inventory=pos_peak,
        closed=settled,
        wins=wins,
        fills=closed_lots,
        open_lots=len(lots),
        curve=curve,
        candles=candles,
        quota_curve=quota_curve,
    )


def quote_metrics(sim):
    return {
        k: sim[k]
        for k in (
            "equity",
            "ret",
            "drawdown",
            "executions",
            "notional",
            "fee",
            "submitted",
            "spent",
            "earned",
            "free",
            "quota_end",
            "blocked",
            "first_block",
            "transport_blocked",
            "pacing_skips",
            "cancels",
            "peak_inventory",
        )
    }


def candidates(base):
    """Generate neighbors of the requested rule. Session capital, fees, clip and exposure stay fixed."""
    choices = [base]
    for scale, pace in ((0.75, 2), (1.5, 2), (1.0, 4), (2.0, 4), (1.5, 1)):
        other = replace(
            base,
            spacing=round(max(0.05, min(100.0, base.spacing * scale)), 3),
            refresh=min(60_000, int(base.refresh * pace)),
            reprice=round(min(100.0, max(0.05, base.reprice * pace)), 3),
        )
        if other not in choices:
            choices.append(other)
    for cap in (40, 120, 300):
        other = replace(
            base,
            write_cap=min(cap, base.write_cap),
            refresh=max(500, base.refresh),
            reprice=max(1, base.reprice),
        )
        if other not in choices:
            choices.append(other)
    return choices


def evaluate(events, terms, start, end, evidence, optimize=False):
    full = simulate(events, terms, start, end)
    alternatives, sweep = [], None
    if optimize:
        midpoint = start + ((end - start) // 120_000) * 60_000
        training = [e for e in events if e[0] < midpoint]
        holdout = [e for e in events if e[0] >= midpoint]
        rows = [
            (candidate, simulate(training, candidate, start, midpoint, capture=False))
            for candidate in candidates(terms)
        ]
        # Select only on the first half. Rank executable (no blocked writes) first, then net P&L.
        chosen, trained = max(
            rows,
            key=lambda pair: (
                pair[1]["closed"] > 0
                and not (pair[1]["blocked"] or pair[1]["transport_blocked"]),
                pair[1]["closed"] > 0,
                pair[1]["equity"],
                -pair[1]["spent"],
            ),
        )
        hold = simulate(holdout, chosen, midpoint, end, capture=False)
        control = simulate(holdout, terms, midpoint, end, capture=False)
        sweep = dict(
            train_through=iso(midpoint),
            holdout_through=iso(end),
            selected=asdict(chosen),
            train=[dict(terms=asdict(a), **quote_metrics(b)) for a, b in rows],
            training_quota_feasible=trained["closed"] > 0
            and not (trained["blocked"] or trained["transport_blocked"]),
            holdout=quote_metrics(hold),
            baseline_holdout=quote_metrics(control),
        )
        alternatives = [
            dict(
                days=(end - midpoint) / 86_400_000,
                rule=name,
                equity=r["equity"],
                return_pct=r["ret"],
                max_drawdown_pct=r["drawdown"],
                wins=r["wins"],
                closed=r["closed"],
            )
            for name, r in (
                ("Original · untouched later window", control),
                ("Training winner · untouched later window", hold),
            )
        ]
    rule = (
        f"{terms.levels} post-only BTC quotes per side, {terms.spacing:g} bp apart; retreat {terms.retreat:g} bp "
        f"for one second on the exposed side after a {terms.trigger:g} bp Binance USD-M trade-price move. "
        f"Check every {terms.refresh} ms; modify changed orders past {terms.reprice:g} bp. "
        f"{full['executions']} modeled executions; {full['spent']:,} quota spent, {full['earned']:,.1f} earned, "
        f"{full['blocked']:,} quote writes blocked."
    )
    if sweep:
        sel = sweep["selected"]
        rule += (
            f" Training selected {sel['spacing']:g} bp spacing, {sel['refresh']} ms refresh and up to {sel['write_cap']} creates/modifies per minute. "
            f"Later window: {sweep['holdout']['ret']:+.3f}% versus {sweep['baseline_holdout']['ret']:+.3f}% for the original."
        )
    fills = full["fills"]
    ledger_hash = hashlib.sha256(
        json.dumps(fills, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    digest = hashlib.sha256(
        json.dumps(
            ["lighter-ladder-v1", evidence, asdict(terms), optimize, start, end],
            sort_keys=True,
        ).encode()
    ).hexdigest()
    return dict(
        reply=rule,
        report=dict(
            plan=dict(
                market="BTC",
                instrument="Lighter BTC perpetual",
                initial_cash=INITIAL_CASH,
                hold_days=0,
                cost_bps=terms.fee,
            ),
            rule=rule,
            from_=iso(start),
            through=iso(end - 1),
            days=(end - start) / 86_400_000,
            equity=full["equity"],
            pnl=full["pnl"],
            return_pct=full["ret"],
            max_drawdown_pct=full["drawdown"],
            closed=full["closed"],
            wins=full["wins"],
            open=full["open_lots"],
            skipped=full["blocked"],
            signals=full["submitted"],
            buy_hold=INITIAL_CASH * full["candles"][-1][4] / full["candles"][0][1],
            source="Lighter native L2 and aggressor trades; Binance USD-M trades. Strict trade-through, shared print size, "
            "post-only acceptance, FIFO lot matching and ending inventory at midpoint. Chart shows midpoint OHLC and native trade volume. "
            "One transaction per write; no rebates, liquidation or funding crossing. Queue identity and private acknowledgments are unobserved.",
            engine_version="lighter-ladder-v1",
            fill_model_version="native-strict-through-v1",
            data_hash=digest,
            curve=full["curve"],
            ohlcv=full["candles"],
            interval="1m",
            fills=fills[-500:],
            indicator_plot=dict(
                label="Remaining Lighter quota", overlay=False, data=full["quota_curve"]
            ),
            alternatives=alternatives,
            ladder=dict(
                terms=asdict(terms),
                **quote_metrics(full),
                ending_btc=full["qty"],
                ledger_hash=ledger_hash,
                closed_lots=len(fills),
                displayed_closed_lots=min(500, len(fills)),
                evidence=evidence,
                sweep=sweep,
            ),
        ),
    )


def replay(terms, start, minutes, optimize, root=None, *, recent=False):
    from dee_lighter_tape import load_events

    if (
        type(minutes) is not int
        or not 4 <= minutes <= 55
        or type(start) is not int
        or type(optimize) is not bool
        or type(recent) is not bool
    ):
        raise ValueError("Use a 4–55 minute native book window")
    end = start + minutes * 60_000
    if (
        start < 1_700_000_000_000
        or start % 60_000
        or start // HOUR != (end - 1) // HOUR
    ):
        raise ValueError(
            "Choose one continuous window between hourly funding settlements"
        )
    parsed = Terms.parse(terms)
    if recent:
        # Bounded search across liquid sessions, with no outcome or fill information entering selection.
        day = start // (24 * HOUR) * 24 * HOUR
        for which in (0, 1, 2):
            for hour in (23, 12, 0):
                candidate = day - which * 24 * HOUR + hour * HOUR + 5 * 60000
                try:
                    events, evidence = load_events(
                        candidate, candidate + minutes * 60000, root
                    )
                except ValueError:
                    continue
                start, end = candidate, candidate + minutes * 60000
                break
            else:
                continue
            break
        else:
            raise ValueError(
                "No continuous native window across the last three completed UTC days"
            )
    else:
        events, evidence = load_events(start, end, root)
    result = evaluate(events, parsed, start, end, evidence, optimize)
    result["report"]["from"] = result["report"].pop("from_")
    result["report"]["ladder"]["window_selection"] = (
        "recent complete archive" if recent else "requested exact window"
    )
    return result
