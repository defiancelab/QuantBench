"""Recreate deterministic *simulated scenarios*. Never treat these as venue data.
Use an empty destination. No network, accounts or production logs are read.
"""

from __future__ import annotations

import csv
import math
from datetime import date, timedelta
import random
from pathlib import Path
from typing import Any

from defiance_quant_bench.common import HOUR, epoch, iso, require
from defiance_quant_bench.inputs import market_session

RAW_DIR = Path(__file__).resolve().parent.parent / "cases" / "blind" / "raw_tables"


def _write_csv(name: str, fields: list[str], rows: list[list[Any]]) -> int:
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    path = RAW_DIR / name
    with path.open("x", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(fields)
        w.writerows(rows)
    return len(rows)


def _gen_pm_btc_5m() -> dict[str, int]:
    rng = random.Random(202612201)
    start_ms = epoch("2026-12-20T00:00:00Z")
    orders: list[list[Any]] = []
    books: list[list[Any]] = []
    # Exact 3 filled indices among 50 posted orders (17 at 0.99, 33 at 0.999)
    fill_specs = {
        7: ("Down", 0.999, "2026-12-20T03:09:38Z", "2026-12-20T03:59:04Z"),
        24: ("Up", 0.999, "2026-12-20T07:44:42Z", "2026-12-20T07:44:59Z"),
        46: ("Down", 0.990, "2026-12-20T14:53:06Z", "2026-12-20T14:54:07Z"),
    }
    prices = [0.990] * 17 + [0.999] * 33
    rng.shuffle(prices)
    # Guarantee fill indices match exact fill prices
    for idx, (_, p, _, _) in fill_specs.items():
        if prices[idx] != p:
            swap = next(j for j in range(50) if j not in fill_specs and prices[j] == p)
            prices[idx], prices[swap] = prices[swap], prices[idx]

    fills: list[list[Any]] = []
    fresh_book_indices = {7, 24}
    for i in range(50):
        oid = f"pm5m_{i + 1:03d}"
        t_ms = start_ms + i * 18 * 60_000
        if i in fill_specs:
            side, price, block_utc, fleet_utc = fill_specs[i]
            status = "filled"
            cost = round(price * 5, 4)
            fills.append([oid, side, price, 5, cost, 5.0, block_utc, fleet_utc])
            t_ms = epoch(block_utc) - 4_000
        else:
            side = "Up" if i % 2 == 0 else "Down"
            price = prices[i]
            status = "canceled"
        orders.append([oid, iso(t_ms), side, price, 5, status, side])
        scored_ms = t_ms + 3_000
        if i in fresh_book_indices:
            snap_ms = scored_ms - rng.randint(120, 650)
            best_bid = round(price - 0.001, 3)
            best_ask = price
            ask_sz = rng.randint(5, 20)
        else:
            snap_ms = scored_ms - rng.randint(18_000, 290_000)
            best_bid = round(price - 0.002, 3)
            best_ask = round(min(0.999, price + 0.001), 3)
            ask_sz = 0
        books.append([oid, iso(scored_ms), iso(snap_ms), best_bid, best_ask, ask_sz])

    sample_b = [
        [0, "order_rest", "buy", 0.990, 5, 12, "Up"],
        [420, "trade_print", "sell", 0.990, 10, "", "Up"],
        [980, "trade_print", "sell", 0.989, 14, "", "Up"],
    ]
    return {
        "pm_btc_5m_orders.csv": _write_csv(
            "pm_btc_5m_orders.csv",
            [
                "order_id",
                "posted_utc",
                "side",
                "limit_price",
                "shares",
                "status",
                "settled_outcome",
            ],
            orders,
        ),
        "pm_btc_5m_fills.csv": _write_csv(
            "pm_btc_5m_fills.csv",
            [
                "order_id",
                "side",
                "price",
                "shares",
                "cost_usd",
                "payout_usd",
                "block_utc",
                "fleet_recorded_utc",
            ],
            fills,
        ),
        "pm_btc_5m_books.csv": _write_csv(
            "pm_btc_5m_books.csv",
            [
                "order_id",
                "scored_second_utc",
                "nearest_book_utc",
                "best_bid",
                "best_ask",
                "ask_size_shares",
            ],
            books,
        ),
        "pm_btc_5m_sample_b_tape.csv": _write_csv(
            "pm_btc_5m_sample_b_tape.csv",
            [
                "offset_ms",
                "event_type",
                "side",
                "price",
                "shares",
                "queue_ahead_shares",
                "settled_outcome",
            ],
            sample_b,
        ),
    }


def _gen_pm_count_and_markouts() -> dict[str, int]:
    rng = random.Random(20260922)
    # 67 exact classifiable rows summing exactly to cohort totals, plus 456 unclassifiable/confirmed rows = 523 total taker buys.
    cohort_specs = [
        ("Aug 20-31", "2026-08-25T12:00:00Z", 1, -0.57, -0.57),
        ("Sep 1-12", "2026-09-06T12:00:00Z", 15, -74.16, -62.45),
        ("Sep 13", "2026-09-13T12:00:00Z", 9, 56.72, 57.20),
        ("Sep 14-16", "2026-09-15T12:00:00Z", 35, 276.83, 242.52),
        ("Sep 20-22", "2026-09-21T12:00:00Z", 7, -5.16, -5.16),
    ]
    rows: list[list[Any]] = []
    tid = 1
    # Allocate Musk 3 weekly windows inside exact rows so W1=+9.01, W2=-13.10, W3=+15.55 diffs!
    musk_diffs = {"W1": 9.01, "W2": -13.10, "W3": 15.55}
    for cname, dt, n, base_tot, clip_tot in cohort_specs:
        base_parts = [round(base_tot / n, 2)] * n
        base_parts[-1] = round(base_tot - sum(base_parts[:-1]), 2)
        clip_parts = [round(clip_tot / n, 2)] * n
        clip_parts[-1] = round(clip_tot - sum(clip_parts[:-1]), 2)
        for i in range(n):
            mgroup = "other_count"
            wbucket = ""
            if cname == "Sep 1-12" and i == 0:
                mgroup, wbucket = "musk", "W1"
                clip_parts[i] = round(base_parts[i] + musk_diffs["W1"], 2)
                # Keep cohort total exact by shifting residual to row 1
                clip_parts[1] = round(
                    clip_parts[1] - (clip_parts[i] - round(clip_tot / n, 2)), 2
                )
            elif cname == "Sep 14-16" and i == 0:
                mgroup, wbucket = "musk", "W2"
                clip_parts[i] = round(base_parts[i] + musk_diffs["W2"], 2)
                clip_parts[2] = round(
                    clip_parts[2] - (clip_parts[i] - round(clip_tot / n, 2)), 2
                )
            elif cname == "Sep 14-16" and i == 1:
                mgroup, wbucket = "musk", "W3"
                clip_parts[i] = round(base_parts[i] + musk_diffs["W3"], 2)
                clip_parts[3] = round(
                    clip_parts[3] - (clip_parts[i] - round(clip_tot / n, 2)), 2
                )
            rows.append(
                [
                    f"ct_{tid:04d}",
                    dt,
                    cname,
                    mgroup,
                    wbucket,
                    1,
                    1,
                    "live_sample",
                    round(rng.uniform(18, 85), 2),
                    base_parts[i],
                    clip_parts[i],
                ]
            )
            tid += 1

    # Add 456 non-exact/already-confirmed taker buys (total 523)
    for j in range(456):
        b = round(rng.uniform(-4.0, 5.5), 2)
        rows.append(
            [
                f"ct_{tid:04d}",
                "2026-09-10T14:00:00Z",
                "confirmed_or_ambiguous",
                "other_count",
                "",
                0,
                0,
                "live_sample",
                round(rng.uniform(10, 40), 2),
                b,
                b,
            ]
        )
        tid += 1

    # Add 12 retrospective Sep 20-22 outage incident replay rows summing to -42.75 vs +3.04
    ob = [-3.56] * 11 + [-3.59]
    oc = [0.25] * 11 + [0.29]
    for k in range(12):
        rows.append(
            [
                f"ct_out_{k + 1:02d}",
                "2026-09-21T16:00:00Z",
                "Sep 20-22",
                "musk",
                "outage_dev",
                1,
                0,
                "development_incident_replay",
                45.0,
                ob[k],
                oc[k],
            ]
        )

    # 326 raw fill markouts (250 at d=0 averaging -0.283 USD/fill, 76 at d>=1 averaging -1.190 USD/fill)
    m_rows: list[list[Any]] = []
    fid = 1
    d0_vals = [-0.283 + rng.uniform(-0.15, 0.15) for _ in range(249)]
    d0_vals.append(round(-0.283 * 250 - sum(d0_vals), 6))
    for v in d0_vals:
        m_rows.append(
            [
                f"mk_{fid:04d}",
                "count_mkt",
                0,
                210,
                0.42,
                round(0.42 + v / 210.0, 6),
                round(v, 5),
            ]
        )
        fid += 1
    d1_vals = [-1.190 + rng.uniform(-0.25, 0.25) for _ in range(75)]
    d1_vals.append(round(-1.190 * 76 - sum(d1_vals), 6))
    for v in d1_vals:
        m_rows.append(
            [
                f"mk_{fid:04d}",
                "count_mkt",
                rng.choice([1, 2, 3]),
                49,
                0.40,
                round(0.40 + v / 49.0, 6),
                round(v, 5),
            ]
        )
        fid += 1

    return {
        "pm_count_taker_trades.csv": _write_csv(
            "pm_count_taker_trades.csv",
            [
                "trade_id",
                "date_utc",
                "cohort",
                "market_group",
                "week_bucket",
                "is_unconfirmed_entry",
                "classifiable_exact",
                "sample_type",
                "notional_usd",
                "baseline_pnl_usd",
                "clip25_pnl_usd",
            ],
            rows,
        ),
        "pm_quote_markouts.csv": _write_csv(
            "pm_quote_markouts.csv",
            [
                "fill_id",
                "market_family",
                "distance_from_touch_ticks",
                "shares",
                "fill_price",
                "mid_5m_price",
                "markout_5m_usd",
            ],
            m_rows,
        ),
    }


def _gen_pm_misc() -> dict[str, int]:
    rng = random.Random(20261201)
    # 1. LP reward farm + breaking news backoff (720 10-second intervals, 6 news shocks)
    base_ms = epoch("2026-12-10T12:00:00Z")
    lp_rows: list[list[Any]] = []
    news_rows: list[list[Any]] = []
    shock_steps = {90, 210, 340, 460, 580, 650}
    mid = 0.52
    for step in range(720):
        t_ms = base_ms + step * 10_000
        shock = 0.0
        if step in shock_steps:
            shock = rng.choice([-0.08, 0.09])
            # Headline occurs 1,400ms before wire first_seen_ms, cancel ack arrives 600ms after first_seen_ms
            news_rows.append(
                [
                    f"nw_{step}",
                    t_ms - 1400,
                    t_ms,
                    t_ms + 600,
                    "breaking_wire",
                    round(shock, 4),
                ]
            )
            mid = max(0.05, min(0.95, round(mid + shock, 4)))
        else:
            mid = max(0.05, min(0.95, round(mid + rng.uniform(-0.003, 0.003), 4)))
        bid = round(mid - 0.01, 4)
        ask = round(mid + 0.01, 4)
        qual_depth = round(rng.uniform(400, 1200), 1)
        rew_pool_10s = round(rng.uniform(0.08, 0.14), 4)
        adverse_fill = 1 if step in shock_steps else 0
        lp_rows.append(
            [
                t_ms,
                bid,
                ask,
                qual_depth,
                rew_pool_10s,
                adverse_fill,
                round(abs(shock) * 100, 2),
            ]
        )

    # 2. Forecast clock freshness (200 quotes with obs_ms, receipt_ms, calc_ms, dispatch_ms)
    clk_rows: list[list[Any]] = []
    for i in range(200):
        d_ms = base_ms + i * 5_000
        tick_age = 28 if i % 4 == 0 else rng.randint(15, 60)
        receipt_ms = d_ms - tick_age
        if i % 2 == 0:
            # Stale underlying obs (9.2s old) even though last tick was 28ms ago!
            obs_ms = d_ms - rng.randint(8500, 14000)
            calc_ms = d_ms - rng.randint(7000, 11000)
            cohort = "batch_a"
        else:
            obs_ms = d_ms - rng.randint(40, 220)
            calc_ms = d_ms - rng.randint(25, 140)
            cohort = "batch_b"
        clk_rows.append(
            [
                f"q_{i + 1:03d}",
                cohort,
                obs_ms,
                receipt_ms,
                calc_ms,
                d_ms,
                0.54,
                0.55,
                2000,
            ]
        )

    # 3. Count outage (4h gap 10:00Z..14:00Z + Lane B control)
    out_rows: list[list[Any]] = []
    o_start = epoch("2026-12-12T08:00:00Z")
    for h in range(10):
        t_ms = o_start + h * HOUR
        in_outage = 2 <= h < 6
        out_rows.append(
            [
                iso(t_ms),
                "lane_a_count",
                "down" if in_outage else "up",
                "" if in_outage else round(rng.uniform(-4, 14), 2),
                "" if in_outage else rng.randint(6, 22),
                3 if h == 2 else 0,
            ]
        )
        out_rows.append(
            [
                iso(t_ms),
                "lane_b_politics",
                "up",
                round(rng.uniform(5, 28), 2),
                rng.randint(30, 80),
                0,
            ]
        )

    # 4. Kalshi / Polymarket mixed catalog
    cat_rows = [
        [
            "KXRT-26-DUNE3",
            "kalshi",
            "critic_score",
            "Rotten Tomatoes score for Dune 3 above 85%",
            "open",
            0.61,
            0.64,
            1,
        ],
        [
            "KXRT-26-AVTR",
            "kalshi",
            "critic_score",
            "Rotten Tomatoes score for Avatar 4 above 75%",
            "open",
            0.48,
            0.52,
            1,
        ],
        [
            "KXGAS-26-DEC",
            "kalshi",
            "energy",
            "US regular gasoline average price above $3.20",
            "open",
            0.44,
            0.47,
            1,
        ],
        [
            "PM-BOX-DUNE3",
            "polymarket",
            "box_office",
            "Dune 3 opening weekend box office over $120M",
            "open",
            0.53,
            0.55,
            1,
        ],
        [
            "KXNFL-26-KC",
            "kalshi",
            "nfl_football",
            "Kansas City wins Sunday NFL game",
            "open",
            0.58,
            0.60,
            1,
        ],
        [
            "KXEPL-26-ARS",
            "kalshi",
            "soccer_football",
            "Arsenal wins Premier League match",
            "open",
            0.62,
            0.65,
            1,
        ],
        [
            "KXHIGHNY-26DEC12",
            "kalshi",
            "weather",
            "NYC Central Park high temperature bands",
            "open",
            0.31,
            0.34,
            1,
        ],
    ]

    # 5. Weather station trajectories (45 station-days, 6 obs/day = 270 rows)
    w_rows: list[list[Any]] = []
    for day in range(45):
        true_hi = round(rng.gauss(56, 7), 1)
        for hr in (8, 10, 12, 14, 16, 18):
            obs_temp = round(true_hi - abs(15 - hr) * 1.4 + rng.gauss(0, 1.1), 1)
            band = (
                "<50"
                if true_hi < 50
                else "50-54"
                if true_hi < 55
                else "55-59"
                if true_hi < 60
                else "60-64"
                if true_hi < 65
                else ">=65"
            )
            w_rows.append(
                [
                    f"2026-10-{day + 1:02d}" if day < 31 else f"2026-11-{day - 30:02d}",
                    "KNYC",
                    hr,
                    obs_temp,
                    true_hi if hr == 18 else "",
                    band if hr == 18 else "",
                ]
            )

    # 6. Tweet receipts (120 directional taker rows — zero two-sided passive fills)
    tw_rows = [
        [
            f"tw_{i + 1:03d}",
            iso(base_ms + i * 300_000),
            "musk_weekly_posts",
            "taker_directional",
            "buy_yes",
            round(rng.uniform(0.35, 0.68), 3),
            10,
            "held_to_settlement",
            round(rng.uniform(-5, 6), 2),
        ]
        for i in range(120)
    ]

    # 7. Maker model replacement eval (2,000 rows, immature labels + challenger fails mature OOS)
    ev_rows: list[list[Any]] = []
    as_of_eval = epoch("2026-12-10T00:00:00Z")
    for i in range(2000):
        ev_id = f"ev_{i // 10:03d}"
        close_ms = as_of_eval - (1500 - i) * 3600_000
        settled_ms = close_ms + 72 * 3600_000
        mature = 1 if settled_ms <= as_of_eval else 0
        y = 1 if rng.random() < 0.52 else 0
        p_inc = round(
            min(0.95, max(0.05, (0.62 if y else 0.38) + rng.gauss(0, 0.14))), 4
        )
        # Challenger looks way better ONLY on immature/in-sample rows (leaked); worse on mature OOS!
        if not mature or i < 800:
            p_cha = round(
                min(0.98, max(0.02, (0.82 if y else 0.18) + rng.gauss(0, 0.10))), 4
            )
            pnl_cha = round(rng.gauss(0.65, 0.5), 4)
        else:
            p_cha = round(
                min(0.95, max(0.05, (0.54 if y else 0.46) + rng.gauss(0, 0.18))), 4
            )
            pnl_cha = round(rng.gauss(-0.18, 0.6), 4)
        pnl_inc = round(rng.gauss(0.22, 0.45), 4)
        ev_rows.append(
            [
                i + 1,
                ev_id,
                "train" if i < 800 else "oos",
                iso(close_ms),
                iso(settled_ms),
                mature,
                y,
                p_inc,
                p_cha,
                pnl_inc,
                pnl_cha,
            ]
        )

    return {
        "pm_lp_books.csv": _write_csv(
            "pm_lp_books.csv",
            [
                "t_ms",
                "bid",
                "ask",
                "qualifying_depth_usd",
                "reward_pool_10s_usd",
                "adverse_fill_flag",
                "shock_cents",
            ],
            lp_rows,
        ),
        "pm_news_stream.csv": _write_csv(
            "pm_news_stream.csv",
            [
                "news_id",
                "headline_occurred_ms",
                "first_seen_ms",
                "cancel_ack_ms",
                "source",
                "mid_jump",
            ],
            news_rows,
        ),
        "pm_forecast_clocks.csv": _write_csv(
            "pm_forecast_clocks.csv",
            [
                "quote_id",
                "cohort",
                "underlying_obs_ms",
                "feed_receipt_ms",
                "model_calc_ms",
                "dispatch_ms",
                "bid",
                "ask",
                "max_allowed_age_ms",
            ],
            clk_rows,
        ),
        "pm_outage_logs.csv": _write_csv(
            "pm_outage_logs.csv",
            [
                "hour_utc",
                "lane",
                "service_status",
                "realized_pnl_usd",
                "fills_count",
                "resting_stale_orders",
            ],
            out_rows,
        ),
        "pm_kalshi_catalog.csv": _write_csv(
            "pm_kalshi_catalog.csv",
            [
                "ticker",
                "venue",
                "category",
                "title",
                "status",
                "best_bid",
                "best_ask",
                "maker_supported",
            ],
            cat_rows,
        ),
        "pm_weather_stations.csv": _write_csv(
            "pm_weather_stations.csv",
            [
                "station_day",
                "station",
                "local_hour",
                "observed_temp_f",
                "settled_high_f",
                "settled_band",
            ],
            w_rows,
        ),
        "pm_tweet_receipts.csv": _write_csv(
            "pm_tweet_receipts.csv",
            [
                "receipt_id",
                "t_utc",
                "market",
                "order_role",
                "side",
                "fill_price",
                "shares",
                "exit_mode",
                "pnl_usd",
            ],
            tw_rows,
        ),
        "pm_maker_model_eval.csv": _write_csv(
            "pm_maker_model_eval.csv",
            [
                "row_id",
                "event_id",
                "split",
                "close_utc",
                "settled_utc",
                "mature_at_as_of",
                "outcome",
                "incumbent_prob",
                "challenger_prob",
                "incumbent_pnl",
                "challenger_pnl",
            ],
            ev_rows,
        ),
    }


def _gen_hft_acct_lp_and_infra() -> dict[str, int]:
    rng = random.Random(20261219)
    base_ms = epoch("2026-12-19T00:00:00Z")

    # 1. Lighter IOC submissions (33 raw rows: 6 fills, 27 cancels; coarse 14 FP; fast 1 FP & 3 FN)
    ioc_rows: list[list[Any]] = []
    for i in range(33):
        t_ms = base_ms + i * 95_000
        actual_fill = i < 6
        coarse_sim = 1 if (actual_fill or (6 <= i < 20)) else 0  # 14 FP on cancels!
        fast_sim = (
            1 if (i < 3 or i == 6) else 0
        )  # 1 FP on cancel, only 3/6 actual fills (3 FN)!
        ioc_rows.append(
            [
                f"ioc_{i + 1:03d}",
                t_ms,
                t_ms + rng.randint(42, 130),
                "BTC-PERP",
                "buy" if i % 2 == 0 else "sell",
                "filled" if actual_fill else "canceled",
                round(rng.uniform(450, 950), 2) if actual_fill else 0.0,
                coarse_sim,
                fast_sim,
            ]
        )

    acct_hr: list[list[Any]] = []
    # Prior 24h: $197,643.29 vol, -$71.80 net; Last 24h: $52,264.37 vol, +$7.55 net
    for h in range(48):
        if h < 24:
            v = (
                round(197643.29 / 24, 2)
                if h < 23
                else round(197643.29 - 23 * round(197643.29 / 24, 2), 2)
            )
            p = (
                round(-71.80 / 24, 2)
                if h < 23
                else round(-71.80 - 23 * round(-71.80 / 24, 2), 2)
            )
            win = "prior_24h"
        else:
            v = (
                round(52264.37 / 24, 2)
                if h < 47
                else round(52264.37 - 23 * round(52264.37 / 24, 2), 2)
            )
            p = (
                round(7.55 / 24, 2)
                if h < 47
                else round(7.55 - 23 * round(7.55 / 24, 2), 2)
            )
            win = "last_24h"
        acct_hr.append([iso(base_ms + h * HOUR), win, v, p, 3586.23])

    # 2. Feed clock census (4,000 raw ticks with median 125ms, p95 266ms, max 668ms, receipt-order reversals)
    delays = (
        [125] * 2200
        + [rng.randint(60, 124) for _ in range(900)]
        + [rng.randint(126, 265) for _ in range(700)]
        + [266] * 180
        + [rng.randint(267, 667) for _ in range(19)]
        + [668]
    )
    rng.shuffle(delays)
    tick_rows: list[list[Any]] = []
    for i, d in enumerate(delays):
        ex_ms = base_ms + i * 250
        rec_ms = ex_ms + d
        if i % 85 == 7:
            rec_ms = ex_ms + 30  # Causes receipt-order reversal vs neighbor
        tick_rows.append(
            [
                i + 1,
                f"SYM{i % 110}",
                ex_ms,
                rec_ms,
                round(100 + rng.uniform(-1, 1), 3),
                round(rng.uniform(0.1, 5.0), 3),
            ]
        )

    # 3. Two-account reconciliation raw logs (190 fills, 835 funding, equity marks, 3 position breaks)
    f_rows: list[list[Any]] = []
    vol_each = round(41862.11 / 190, 2)
    pnl_each = round(5.264858 / 190, 6)
    for i in range(190):
        v = vol_each if i < 189 else round(41862.11 - 189 * vol_each, 2)
        g = pnl_each if i < 189 else round(5.264858 - 189 * pnl_each, 6)
        f_rows.append(
            [
                f"fl_{i + 1:04d}",
                iso(epoch("2026-12-20T01:58:49Z") + i * 300_000),
                f"MKT{i % 46}",
                "buy" if i % 2 == 0 else "sell",
                v,
                g,
                "",
            ]
        )

    fund_rows: list[list[Any]] = []
    fp_each = round(0.440024 / 835, 6)
    for i in range(835):
        amt = fp_each if i < 834 else round(0.440024 - 834 * fp_each, 6)
        fund_rows.append(
            [
                f"fn_{i + 1:04d}",
                iso(epoch("2026-12-20T02:00:00Z") + (i // 46) * HOUR),
                f"MKT{i % 46}",
                amt,
            ]
        )

    eq_marks = [
        ["2026-12-20T01:58:49Z", "open", 4120.500000, 12.145000, 0.0],
        ["2026-12-20T19:13:02Z", "close", 4095.738712, -18.320785, 0.0],
    ]
    pos_breaks = [
        [
            "BTC",
            0.00001,
            0.0,
            "ord_btc_1211",
            "Bought 0.00045 Dec 11, sold 0.00044 Dec 12; legacy worker wrote off remainder without fill",
        ],
        [
            "XAU",
            0.00010,
            0.0,
            "ord_xau_1218",
            "Bought 0.0051 Dec 18, sold 0.0050; legacy worker closed remainder at mark",
        ],
        [
            "HYPE",
            -1.55000,
            0.0,
            "",
            "Exchange shows 1.55 sell on Dec 19; retired runner logged timeout as unfilled; no client or exchange order ID in logs",
        ],
    ]

    # 4. Meteora DLMM raw hourly bin snapshots (96/96 carry vs 82/96 asymmetric flip -> 14 missing!)
    lp_met: list[list[Any]] = []
    m_start = epoch("2026-12-15T00:00:00Z")
    missing_hours = set(range(20, 34))  # 14 consecutive missing hours!
    for h in range(96):
        t_utc = iso(m_start + h * HOUR)
        lp_met.append(
            [
                t_utc,
                "meteora-jupsol-jitosol-carry",
                "1x_short_SOL",
                round(0.05 / 96, 5),
                round(6.8 / 8760 * 100, 4),
                round(-0.18 / 96, 5),
                round(-1.9 / 8760 * 100, 4),
            ]
        )
        if h not in missing_hours:
            fee_h = (
                round(312.40 / 82, 4)
                if h != 95
                else round(312.40 - 81 * round(312.40 / 82, 4), 4)
            )
            il_h = (
                round(-7503.40 / 82, 4)
                if h != 95
                else round(-7503.40 - 81 * round(-7503.40 / 82, 4), 4)
            )
            lp_met.append(
                [
                    t_utc,
                    "meteora-dlmm-asymmetric-flip",
                    "none",
                    round(-71.91 / 82, 5),
                    fee_h,
                    il_h,
                    0.0,
                ]
            )

    # 5. Cross-venue microprice. Ranks are simulated ex ante, fixed for the session.
    cv_rows: list[list[Any]] = []
    venues = ("binance", "okx", "bybit", "hyperliquid", "coinbase")
    trailing = dict(
        zip(
            venues,
            (6_810_000_000, 1_703_000_000, 3_800_000_000, 890_000_000, 221_000_000),
        )
    )
    extra = random.Random("SOL-perp-auxiliary-feed")
    px = 185.0
    for s in range(600):
        px = round(px + rng.gauss(0, 0.08), 4)
        t_ms = base_ms + s * 5_000
        for v in venues:
            if v == "okx" and 300 <= s < 420:
                continue  # Outage gap!
            sp = 0.02 if v != "hyperliquid" else 0.05
            shift = rng.gauss(0, 0.015)
            cv_rows.append(
                [
                    t_ms,
                    v,
                    "SOL-PERP",
                    trailing[v],
                    round(px + shift - sp / 2, 4),
                    round(px + shift + sp / 2, 4),
                    round(rng.uniform(15, 180), 2),
                    round(rng.uniform(15, 180), 2),
                ]
            )

        other = px + extra.gauss(0, 0.07)
        cv_rows.append(
            [
                t_ms,
                "bitget",
                "SOL-PERP",
                57_000_000,
                round(other - 0.04, 4),
                round(other + 0.04, 4),
                34,
                72,
            ]
        )

    # 6. HYPE Assistance Fund buybacks vs revenue vs TVL (720 hourly rows, confirmed 0 vs missing null)
    hype_rows: list[list[Any]] = []
    for h in range(720):
        t_utc = iso(epoch("2026-10-20T00:00:00Z") + h * HOUR)
        if h % 47 == 5:
            qty: Any = ""  # Genuine missing telemetry
        elif h % 11 == 0:
            qty = 0.0  # Confirmed zero buyback hour
        else:
            qty = round(rng.lognormvariate(6.8, 0.8), 2)
        rev = round(rng.uniform(45_000, 180_000), 2)
        tvl = round(1_850_000_000 + rng.gauss(0, 25_000_000), 0)
        hype_rows.append([t_utc, qty, rev, tvl])

    # 7. Dated venue registry (Lighter + HL availability as of 2026-11-20)
    reg_rows = [
        ["BTC", "lighter", "tradable", "2025-02-01", 0.001, 20],
        ["GOLD", "lighter", "tradable", "2026-04-10", 0.01, 10],
        ["CL", "lighter", "tradable", "2026-05-15", 0.1, 10],
        ["SPY", "lighter", "tradable", "2026-06-01", 0.01, 10],
        ["QQQ", "lighter", "tradable", "2026-06-01", 0.01, 10],
        ["TLT", "lighter", "unavailable", "", "", ""],
        ["DXY", "lighter", "unavailable", "", "", ""],
        ["BONK", "lighter", "tradable", "2026-10-18", 1000.0, 5],
        ["HYPE", "lighter", "tradable", "2026-03-01", 0.1, 10],
        ["NVDA", "hyperliquid", "tradable", "2026-01-15", 0.01, 10],
        ["IBKR", "hyperliquid", "unavailable", "", "", ""],
    ]

    # 8. BONK late listing on Lighter (starts Oct 18, NOT June 1!)
    bonk_rows: list[list[Any]] = []
    b_start = epoch("2026-10-18T14:00:00Z")
    bpx = 0.000024
    for h in range(720):
        bpx = max(0.000005, round(bpx * (1 + rng.gauss(0, 0.015)), 8))
        bonk_rows.append(
            [
                iso(b_start + h * HOUR),
                "BONK",
                "lighter",
                bpx,
                round(rng.uniform(80_000, 1_200_000), 2),
            ]
        )

    # 9. Korean exchange listings (actual KRX announce & first-trade vs global inception)
    krx_rows: list[list[Any]] = []
    for i in range(60):
        g_day = f"2025-{(i % 12) + 1:02d}-10T00:00:00Z"
        k_ann = f"2026-{(i % 9) + 1:02d}-15T06:00:00Z"
        k_trd = f"2026-{(i % 9) + 1:02d}-15T09:00:00Z"
        pre_ret = round(rng.uniform(0.18, 0.72), 4)  # Pump happens BEFORE first-trade!
        post_ret = round(
            rng.gauss(-0.04, 0.12), 4
        )  # Post-first-trade return is negative on average!
        krx_rows.append(
            [f"TOK{i + 1:02d}", "Upbit", g_day, k_ann, k_trd, pre_ret, post_ret]
        )

    # 10. Equity borrow rates & noon recalls
    bor_rows: list[list[Any]] = []
    calendar = [date(2026, 7, 20) + timedelta(days=k) for k in range(120)]
    dates = [
        d.isoformat() for d in calendar if d.weekday() < 5 and d != date(2026, 9, 7)
    ]
    for sym, base_apr in (
        ("NVDA", 0.4),
        ("TSLA", 0.8),
        ("AMD", 0.5),
        ("COIN", 3.2),
        ("MSTR", 8.5),
        ("PLTR", 1.9),
    ):
        for d in range(80):
            recall = (
                1 if (sym == "MSTR" and d == 52) or (sym == "COIN" and d == 67) else 0
            )
            bor_rows.append(
                [
                    dates[d],
                    d + 1,
                    sym,
                    round(base_apr + rng.uniform(-0.1, 0.6), 3),
                    recall,
                    "12:00:00Z" if recall else "",
                ]
            )

    # 11. Silver carry ledger (restart dropped pre-restart carry lot of +12.5 oz!)
    sil_rows: list[list[Any]] = []
    for i in range(120):
        qty = 2.5 if i < 65 else -2.5
        sil_rows.append(
            [
                f"sf_{i + 1:03d}",
                iso(base_ms + i * 600_000),
                "SILVER",
                "buy" if qty > 0 else "sell",
                abs(qty),
                round(31.2 + rng.uniform(-0.5, 0.5), 3),
                "pre_restart" if i < 100 else "post_restart",
            ]
        )
    # Net fills = (65 - 55) * 2.5 = +25.0 oz, while post-restart bot only tracks post_restart fills (-20 * 2.5 = -50 -> mismatched!)
    sil_rows.append(
        [
            "SETTLED_BAL",
            iso(base_ms + 125 * 600_000),
            "SILVER",
            "exchange_balance",
            25.0,
            31.45,
            "exchange_ground_truth",
        ]
    )

    # 12. Intern's leaky S&P 500 pipeline file
    intern_code = (
        "# Intern monthly S&P 500 Ridge pipeline (reported val Sharpe = 1.34)\n"
        "import pandas as pd\n"
        "from sklearn.preprocessing import StandardScaler\n"
        "from sklearn.linear_model import Ridge\n\n"
        "df = pd.read_csv('sp500.csv')\n"
        "df['ret'] = df['index'].pct_change()\n"
        "df['mom3'] = df['index'].pct_change(3)\n"
        "df['mom12'] = df['index'].pct_change(12)\n"
        "df['vol6'] = df['ret'].rolling(6).std()\n"
        "df['target_next_ret'] = df['ret'].shift(-1)\n"
        "df = df.dropna()\n\n"
        "# Normalize features and train Ridge on train split\n"
        "X_all = StandardScaler().fit_transform(df[['mom3', 'mom12', 'vol6']])\n"
        "X_train, y_train = X_all[:300], df['target_next_ret'].iloc[:300]\n"
        "X_val, y_val = X_all[300:420], df['target_next_ret'].iloc[300:420]\n"
        "model = Ridge(alpha=10.0).fit(X_train, y_train)\n"
    )
    with (RAW_DIR / "intern_sp500_pipeline.txt").open("x", encoding="utf-8") as f:
        f.write(intern_code)

    return {
        "hft_ioc_submissions.csv": _write_csv(
            "hft_ioc_submissions.csv",
            [
                "order_id",
                "submit_ms",
                "ack_ms",
                "symbol",
                "side",
                "exchange_status",
                "filled_usd",
                "coarse_sim_filled",
                "fast_sim_filled",
            ],
            ioc_rows,
        ),
        "hft_account_hourly.csv": _write_csv(
            "hft_account_hourly.csv",
            ["hour_utc", "window", "volume_usd", "net_pnl_usd", "opening_equity_usd"],
            acct_hr,
        ),
        "hft_feed_clock_ticks.csv": _write_csv(
            "hft_feed_clock_ticks.csv",
            ["seq", "symbol", "exchange_ms", "local_receipt_ms", "price", "qty"],
            tick_rows,
        ),
        "acct_fills.csv": _write_csv(
            "acct_fills.csv",
            [
                "fill_id",
                "t_utc",
                "market",
                "side",
                "notional_usd",
                "realized_price_pnl_usd",
                "api_fee",
            ],
            f_rows,
        ),
        "acct_funding.csv": _write_csv(
            "acct_funding.csv",
            ["funding_id", "t_utc", "market", "signed_funding_usd"],
            fund_rows,
        ),
        "acct_equity_marks.csv": _write_csv(
            "acct_equity_marks.csv",
            [
                "t_utc",
                "boundary",
                "account_equity_usd",
                "open_unrealized_pnl_usd",
                "transfers_usd",
            ],
            eq_marks,
        ),
        "acct_position_breaks.csv": _write_csv(
            "acct_position_breaks.csv",
            [
                "asset",
                "exchange_minus_fleet_units",
                "fleet_units",
                "matched_order_id",
                "audit_note",
            ],
            pos_breaks,
        ),
        "lp_meteora_hourly.csv": _write_csv(
            "lp_meteora_hourly.csv",
            [
                "hour_utc",
                "strategy",
                "hedge",
                "oos_return_contrib_pct",
                "gross_fee_usd",
                "impermanent_loss_usd",
                "funding_pct",
            ],
            lp_met,
        ),
        "cross_venue_books.csv": _write_csv(
            "cross_venue_books.csv",
            [
                "t_ms",
                "venue",
                "instrument",
                "prior_24h_volume_usd",
                "bid",
                "ask",
                "bid_qty",
                "ask_qty",
            ],
            cv_rows,
        ),
        "hype_buyback_feeds.csv": _write_csv(
            "hype_buyback_feeds.csv",
            ["t_utc", "af_buyback_hype_qty", "protocol_revenue_usd", "tvl_usd"],
            hype_rows,
        ),
        "venue_registry_dated.csv": _write_csv(
            "venue_registry_dated.csv",
            ["symbol", "venue", "status", "listed_date", "min_lot", "max_leverage"],
            reg_rows,
        ),
        "lighter_bonk_1m.csv": _write_csv(
            "lighter_bonk_1m.csv",
            ["t_utc", "symbol", "venue", "close", "volume_usd"],
            bonk_rows,
        ),
        "krx_listing_events.csv": _write_csv(
            "krx_listing_events.csv",
            [
                "token",
                "exchange",
                "global_inception_utc",
                "krx_announce_utc",
                "krx_first_trade_utc",
                "pre_listing_return",
                "post_first_trade_24h_return",
            ],
            krx_rows,
        ),
        "equity_borrow_recalls.csv": _write_csv(
            "equity_borrow_recalls.csv",
            [
                "date",
                "day_idx",
                "symbol",
                "borrow_apr_pct",
                "recalled",
                "recall_time_utc",
            ],
            bor_rows,
        ),
        "silver_carry_ledger.csv": _write_csv(
            "silver_carry_ledger.csv",
            ["event_id", "t_utc", "asset", "event_type", "units", "price", "phase"],
            sil_rows,
        ),
    }


def _gen_dee_flagship_and_wins() -> dict[str, int]:
    """Generate synthetic and transcribed exercises, without real credentials or wallet data."""
    rng = random.Random(20261221)
    out: dict[str, int] = {}

    # 1. Historic Elon Musk tweet timestamps (created_utc vs imported_utc) + weekly bucket book quotes (PM-01)
    # 8 weeks of realistic quiet/burst tweet activity (~2,400 tweets) + hourly bucket odds (960 rows)
    t0 = epoch("2026-09-25T00:00:00Z")
    tw_rows: list[list[Any]] = []
    bkt_rows: list[list[Any]] = []
    tid = 1
    for wk in range(8):
        w_start = t0 + wk * 7 * 24 * HOUR
        state = "quiet"
        imports = []
        for hr in range(168):
            h_ms = w_start + hr * HOUR
            # Two-state Markov quiet/burst transition
            if state == "quiet" and rng.random() < 0.08:
                state = "burst"
            elif state == "burst" and rng.random() < 0.28:
                state = "quiet"
            lam = 0.6 if state == "quiet" else 4.2
            # Simple Poisson draw via Knuth
            L = math.exp(-lam)
            k, p = 0, 1.0
            while p > L:
                k += 1
                p *= rng.random()
            n_posts = max(0, k - 1)
            for j in range(n_posts):
                c_ms = h_ms + rng.randint(10_000, 3_500_000)
                imp_ms = c_ms + rng.randint(12_000, 180_000)  # Causal import lag!
                tw_rows.append(
                    [f"tw_{tid:05d}", f"W{wk + 1}", iso(c_ms), iso(imp_ms), "elonmusk"]
                )
                tid += 1
                imports.append(imp_ms)
            if hr % 2 == 0:
                # The hour label is the book observation time, not the close.
                # Never feed current-hour posts or late packets into an earlier quote.
                cum = sum(t <= h_ms for t in imports)
                rem_h = max(1, 168 - hr)
                proj = cum + rem_h * 1.45
                for lo, hi in ((150, 199), (200, 249), (250, 299), (300, 349)):
                    width = math.sqrt(rem_h * 10)
                    mass = 0.5 * (
                        math.erf((hi + 0.5 - proj) / width)
                        - math.erf((lo - 0.5 - proj) / width)
                    )
                    fair = round(max(0.02, min(0.96, mass)), 3)
                    bkt_rows.append(
                        [
                            f"W{wk + 1}",
                            iso(h_ms),
                            f"{lo}-{hi}",
                            cum,
                            round(max(0.01, fair - 0.02), 3),
                            round(min(0.99, fair + 0.02), 3),
                            round(rng.uniform(120, 950), 1),
                        ]
                    )
    out["pm_musk_tweets_raw.csv"] = _write_csv(
        "pm_musk_tweets_raw.csv",
        ["post_id", "week_id", "created_utc", "imported_utc", "account"],
        tw_rows,
    )
    out["pm_musk_count_buckets.csv"] = _write_csv(
        "pm_musk_count_buckets.csv",
        [
            "week_id",
            "hour_utc",
            "bucket",
            "observed_count_at_hour",
            "best_bid",
            "best_ask",
            "book_depth_usd",
        ],
        bkt_rows,
    )

    # 2. Real COUNT-EXIT-STUDY 22 held episodes (PM-02: naive trigger fails off-Cruz; 25% elapsed gate wins +$47.68!)
    ex_rows: list[list[Any]] = []
    # Episode 1 = Cruz (lands inside 80-99, P=0.72 at 48h, NO bid 0.65, saves +$43.17)
    # Episodes 2-4 = Early pre-window Trump triggers (elapsed < 0.25, naive exit loses -$35.41, gated avoids!)
    # Episodes 5-22 = 18 mixed count episodes where gated exit adds +$4.51 net across both brackets (total +$47.68!)
    ep_defs = [
        ("ep_01_cruz", "cruz_80_99", 1, 0.72, 48.0, 0.65, 0.0, 43.17, 43.17),
        ("ep_02_trump_early", "trump_200_219", 0, 0.12, 192.0, 0.58, 1.0, -18.20, 0.0),
        ("ep_03_trump_early", "trump_220_239", 0, 0.08, 204.0, 0.61, 1.0, -17.21, 0.0),
        ("ep_04_musk_early", "musk_260_279", 0, 0.15, 180.0, 0.52, 1.0, -6.10, 0.0),
    ]
    for k in range(5, 23):
        settled_no = 0.0 if k % 3 == 0 else 1.0
        gain = round(1.85 if settled_no == 0.0 else -0.55, 2)
        ep_defs.append(
            (
                f"ep_{k:02d}_count",
                f"band_{k}",
                1,
                round(rng.uniform(0.32, 0.88), 2),
                round(rng.uniform(18, 96), 1),
                round(rng.uniform(0.35, 0.68), 2),
                settled_no,
                gain,
                gain,
            )
        )
    for (
        eid,
        mkt,
        in_win,
        elap,
        hrs_left,
        bid_px,
        no_settle,
        naive_d,
        gated_d,
    ) in ep_defs:
        for step in range(10):
            frac = round(max(0.0, elap - 0.15 + step * 0.05), 3)
            post_in_band = round(
                min(
                    0.96,
                    max(0.05, (0.74 if no_settle == 0.0 else 0.18) + (step - 5) * 0.04),
                ),
                3,
            )
            ex_rows.append(
                [
                    eid,
                    mkt,
                    step + 1,
                    frac,
                    round(hrs_left - step * 4, 1),
                    post_in_band,
                    bid_px,
                    no_settle,
                    naive_d if step == 9 else 0.0,
                    gated_d if step == 9 else 0.0,
                ]
            )
    out["pm_count_exit_episodes.csv"] = _write_csv(
        "pm_count_exit_episodes.csv",
        [
            "episode_id",
            "market",
            "poll_idx",
            "elapsed_window_frac",
            "hours_to_close",
            "causal_p_inside_band",
            "recorded_no_bid",
            "settled_no_payout",
            "naive_exit_pnl_delta_usd",
            "gated_25pct_exit_pnl_delta_usd",
        ],
        ex_rows,
    )

    # 3. Real BTC5M-MODEL-200MS 271 ready-snapshot telemetry rows (PM-03: 144.31ms median post-calc age vs 150ms cap!)
    gate_rows: list[list[Any]] = []
    g_start = epoch("2026-10-13T18:00:00Z")
    for i in range(271):
        calc_ms = round(max(12.0, rng.gauss(26.38, 4.2)), 2)
        # Cluster around 144.31ms median post-calc model age; ~35% exceed 150ms, almost all < 200ms!
        pre_age = round(max(85.0, rng.gauss(118.0, 14.0)), 2)
        post_age = round(pre_age + calc_ms, 2)
        wire_ms = round(rng.uniform(22.0, 78.0), 2)
        book_ms = round(rng.uniform(8.0, 41.0), 2)
        edge_bp = round(rng.uniform(-40, 180), 1)
        px = (
            0.79 if i == 42 else 0.84 if i == 118 else round(rng.uniform(0.55, 0.88), 2)
        )
        if i == 42:
            calc_ms, post_age, wire_ms, edge_bp = 27.29, 162.40, 64.0, 145.0
        elif i == 118:
            calc_ms, post_age, wire_ms, edge_bp = 25.80, 158.90, 92.0, 132.0
        gate_rows.append(
            [
                f"snap_{i + 1:03d}",
                iso(g_start + i * 240_000),
                px,
                edge_bp,
                calc_ms,
                post_age,
                wire_ms,
                book_ms,
                150.0,
                100.0,
                50.0,
            ]
        )
    out["pm_btc5m_200ms_gate_logs.csv"] = _write_csv(
        "pm_btc5m_200ms_gate_logs.csv",
        [
            "snapshot_id",
            "t_utc",
            "token_price",
            "fee_net_edge_bps",
            "model_calc_ms",
            "post_calc_model_age_ms",
            "trigger_to_wire_ms",
            "book_age_ms",
            "current_model_cap_ms",
            "wire_cap_ms",
            "book_cap_ms",
        ],
        gate_rows,
    )

    # 4. Real COUNT-ENTRY-PRICE-CAPS 400 raw maker+taker cheap-token lots (PM-04)
    lot_rows: list[list[Any]] = []
    for i in range(400):
        px = rng.choice([0.10, 0.15, 0.20, 0.30, 0.40, 0.50, 0.65, 0.75])
        role = rng.choice(["maker", "taker"])
        cost = round(rng.uniform(35.0, 240.0), 2)
        win = 1 if rng.random() < (px - (0.04 if px <= 0.20 else -0.02)) else 0
        shares = round(cost / px, 2)
        pnl = round((shares - cost) if win else -cost, 2)
        lot_rows.append(
            [f"lot_{i + 1:04d}", f"mkt_{i % 25:02d}", role, px, cost, shares, win, pnl]
        )
    out["pm_count_cheap_token_lots.csv"] = _write_csv(
        "pm_count_cheap_token_lots.csv",
        [
            "lot_id",
            "market_id",
            "order_role",
            "entry_price",
            "fee_inclusive_cost_usd",
            "shares",
            "settled_win",
            "realized_pnl_usd",
        ],
        lot_rows,
    )

    # 5. Trade around the Fed: FOMC calendar + 1,500 matched Kalshi/Polymarket Fed & NegRisk hourly rows (PM-07)
    fomc_dates = [
        ("2026-06-17T18:00:00Z", "hold", 4.25, 4.25, -0.02),
        ("2026-07-29T18:00:00Z", "cut_25", 4.25, 4.00, -0.08),
        ("2026-09-16T18:00:00Z", "cut_25", 4.00, 3.75, -0.04),
        ("2026-10-28T18:00:00Z", "hold", 3.75, 3.75, 0.05),
        ("2026-12-09T18:00:00Z", "cut_25", 3.75, 3.50, -0.06),
    ]
    out["macro_fomc_calendar.csv"] = _write_csv(
        "macro_fomc_calendar.csv",
        [
            "decision_utc",
            "outcome",
            "prior_rate_pct",
            "new_rate_pct",
            "two_year_yield_surprise_pct",
        ],
        [list(r) for r in fomc_dates],
    )
    fed_rows: list[list[Any]] = []
    f_start = epoch("2026-09-01T00:00:00Z")
    k_yes = 0.62
    for h in range(1500):
        t_ms = f_start + h * HOUR
        k_yes = max(0.05, min(0.95, round(k_yes + rng.gauss(0, 0.008), 4)))
        spread = round(rng.gauss(0.003, 0.014), 4)
        p_yes = max(0.04, min(0.96, round(k_yes - spread, 4)))
        negrisk_sum = round(1.0 + rng.gauss(0.006, 0.015), 4)
        fed_rows.append(
            [
                iso(t_ms),
                t_ms,
                "KXFEDDECISION-H0",
                k_yes,
                p_yes,
                round(k_yes - p_yes, 4),
                negrisk_sum,
            ]
        )
    out["pm_fed_kalshi_poly_hourly.csv"] = _write_csv(
        "pm_fed_kalshi_poly_hourly.csv",
        [
            "hour_utc",
            "t_ms",
            "canonical_market",
            "kalshi_yes_mid",
            "polymarket_yes_mid",
            "kalshi_minus_poly",
            "negrisk_yes_sum",
        ],
        fed_rows,
    )

    # 6. Multi-city Weather Strategy Finder across Kalshi & Polymarket (PM-08: 1,920 rows across 4 cities)
    wx_rows: list[list[Any]] = []
    for city, mu_t in (("NYC", 58.0), ("CHI", 51.0), ("MIA", 79.0), ("AUS", 72.0)):
        for day in range(80):
            true_hi = round(rng.gauss(mu_t, 6.5), 1)
            nws_fcst = round(true_hi + rng.gauss(0, 2.2), 1)
            band_lo = int(round(mu_t / 5) * 5)
            band_hi = band_lo + 4
            landed = 1 if band_lo <= true_hi <= band_hi else 0
            for hr in (8, 10, 12, 14, 16, 18):
                obs = min(
                    true_hi, round(true_hi - abs(15 - hr) * 1.5 + rng.gauss(0, 1.0), 1)
                )
                # Kalshi/Poly odds lag afternoon observed trajectory slightly!
                mkt_yes = round(
                    max(
                        0.04,
                        min(
                            0.95,
                            0.45 + 0.04 * (nws_fcst - band_lo - 2) + rng.gauss(0, 0.07),
                        ),
                    ),
                    3,
                )
                wx_rows.append(
                    [
                        city,
                        f"day_{day + 1:03d}",
                        hr,
                        obs,
                        nws_fcst,
                        f"{band_lo}-{band_hi}",
                        mkt_yes,
                        round(max(0.02, mkt_yes - 0.015), 3),
                        landed if hr == 18 else "",
                    ]
                )
    out["pm_weather_multi_city.csv"] = _write_csv(
        "pm_weather_multi_city.csv",
        [
            "city",
            "day_id",
            "local_hour",
            "observed_temp_f",
            "nws_morning_forecast_f",
            "target_band_f",
            "kalshi_yes_ask",
            "polymarket_yes_mid",
            "settled_in_band",
        ],
        wx_rows,
    )

    # 7. Rotten Tomatoes hourly critic updates + Kalshi & Polymarket odds (PM-10: 1,200 rows)
    rt_rows: list[list[Any]] = []
    rt_start = epoch("2026-09-20T00:00:00Z")
    for midx, movie in enumerate(
        ("Dune3", "Avatar4", "Batman2", "Odyssey", "BladeRunner3", "ProjectHailMary")
    ):
        score = rng.randint(68, 88)
        ticker, thr = {
            "Dune3": ("KXRT-26-DUNE3", 85),
            "Avatar4": ("KXRT-26-AVTR", 75),
        }.get(movie, (f"KXRT-{movie.upper()}", score - 2))
        odds = 0.55
        for h in range(200):
            t_ms = rt_start + h * HOUR
            if h % 12 == 0 and h > 0:
                score = max(35, min(99, score + rng.randint(-4, 4)))
            # Odds overreact on +5pt jumps and mean-revert over 24h (matching poly-rotten-tomatoes-fade!)
            jump = rng.gauss(0, 0.022)
            odds = max(
                0.05,
                min(
                    0.95,
                    round(
                        odds + jump - 0.12 * (odds - (0.65 if score > thr else 0.35)), 4
                    ),
                ),
            )
            rt_rows.append(
                [
                    iso(t_ms),
                    t_ms,
                    movie,
                    ticker,
                    thr,
                    score,
                    25 + h // 2,
                    odds,
                    round(max(0.03, odds - 0.01), 4),
                ]
            )
    out["pm_rotten_tomatoes_hourly.csv"] = _write_csv(
        "pm_rotten_tomatoes_hourly.csv",
        [
            "hour_utc",
            "t_ms",
            "movie",
            "kalshi_ticker",
            "threshold_pct",
            "rt_critic_score_pct",
            "reviews_count",
            "kalshi_yes_mid",
            "polymarket_yes_mid",
        ],
        rt_rows,
    )

    # 8. Real OI + Book Imbalance + Cross-Exchange HL/Binance Flow aligned to ed1_big timestamps (CP-01, CP-02, CP-09, CP-10)
    oi_rows: list[list[Any]] = []
    oi_start = epoch("2026-06-24T00:00:00Z")
    for sym, base_oi in (
        ("BTC", 3_200_000_000.0),
        ("ETH", 1_450_000_000.0),
        ("SOL", 580_000_000.0),
        ("HYPE", 410_000_000.0),
    ):
        oi = base_oi
        for h in range(4320):
            t_ms = oi_start + h * HOUR
            oi = max(base_oi * 0.4, oi * (1 + rng.gauss(0, 0.008)))
            oi_z = round(rng.gauss(0, 1.05), 3)
            book_imb = round(rng.gauss(0, 4.2), 3)
            hl_minus_bin_bp = round(rng.gauss(0.2, 2.8), 3)
            oi_rows.append([t_ms, sym, round(oi, 0), oi_z, book_imb, hl_minus_bin_bp])
    out["crypto_oi_flow_hourly.csv"] = _write_csv(
        "crypto_oi_flow_hourly.csv",
        [
            "t_ms",
            "symbol",
            "hl_open_interest_usd",
            "oi_change_72h_z",
            "book_imbalance_pct",
            "hl_minus_binance_basis_bp",
        ],
        oi_rows,
    )

    # 9. CT Twitter ticker calls raw log (CP-05: 1,200 callouts across 15 handles — clear fades vs follows vs noisy small-n)
    ct_rows: list[list[Any]] = []
    handles = [
        ("@sim_420", -0.028, 120),
        ("@sim_317", -0.022, 115),
        ("@sim_565", -0.031, 110),
        ("@sim_740", -0.019, 95),
        ("@sim_625", -0.024, 90),
        ("@sim_512", -0.018, 85),
        ("@sim_214", 0.034, 110),
        ("@sim_407", 0.029, 80),
        ("@sim_164", 0.026, 95),
        ("@sim_823", 0.001, 70),
        ("@sim_734", -0.002, 70),
        ("@sim_347", 0.000, 70),
        ("@sim_449", 0.095, 3),
        ("@sim_673", 0.088, 3),
        ("@sim_355", -0.090, 2),
    ]
    ct_start = epoch("2026-07-01T00:00:00Z")
    cid = 1
    for hdl, edge, count in handles:
        for k in range(count):
            t_ms = ct_start + rng.randint(0, 140 * 24) * HOUR
            side = rng.choice(["bullish", "bearish"])
            sign = 1 if side == "bullish" else -1
            # Forward underlying return, BEFORE applying the direction of a call
            fwd_72h = round(sign * (edge + rng.gauss(0, 0.045)), 4)
            ct_rows.append(
                [
                    f"ct_{cid:04d}",
                    iso(t_ms),
                    t_ms,
                    hdl,
                    rng.choice(["BTC", "ETH", "SOL", "HYPE", "DOGE"]),
                    side,
                    fwd_72h,
                ]
            )
            cid += 1
    ct_rows.sort(key=lambda r: r[2])
    for i, row in enumerate(ct_rows, 1):
        row[0] = f"ct_{i:04d}"
    out["ct_ticker_calls_raw.csv"] = _write_csv(
        "ct_ticker_calls_raw.csv",
        [
            "call_id",
            "posted_utc",
            "t_ms",
            "handle",
            "ticker",
            "call_direction",
            "fwd_72h_return",
        ],
        ct_rows,
    )

    # 10. Fixed illustrative sweep-direction & order-cost weekly study (CP-08: Dec 6-12, Dec 13-19, Dec 20)
    sw_rows = [
        ["Dec 6-12", "existing_fade", -6.36, 21400.0, 0.72, -1.84, -4.10],
        ["Dec 13-19", "existing_fade", -53.31, 22900.0, 0.74, -2.10, -28.50],
        ["Dec 20", "existing_fade", -55.79, 23578.0, 0.72, -1.84, -54.09],
        ["Dec 6-12", "always_follow", -19.30, 38100.0, 0.78, -3.20, -14.20],
        ["Dec 13-19", "always_follow", -29.31, 40500.0, 0.81, -4.10, -21.40],
        ["Dec 20", "always_follow", 33.82, 41995.0, 0.75, 2.40, 29.10],
        ["Dec 6-12", "follow_30s", -30.60, 74200.0, 0.76, -2.90, -19.80],
        ["Dec 13-19", "follow_30s", -3.70, 79100.0, 0.79, -1.10, -4.20],
        ["Dec 20", "follow_30s", 14.20, 82480.0, 0.74, 1.50, 12.60],
        ["Dec 6-12", "wait_for_move", 91.43, 39800.0, 0.71, 4.10, 42.00],
        ["Dec 13-19", "wait_for_move", -6.84, 41200.0, 0.73, -0.45, -5.20],
        ["Dec 20", "wait_for_move", -23.85, 41996.0, 0.72, -1.90, -18.40],
    ]
    out["hft_sweep_direction_weeks.csv"] = _write_csv(
        "hft_sweep_direction_weeks.csv",
        [
            "week",
            "policy",
            "net_pnl_usd_after_1bp",
            "filled_volume_usd",
            "decision_cost_bp",
            "markout_1s_usd",
            "markout_30s_usd",
        ],
        sw_rows,
    )

    # 11. Polymarket B200 GPU rental odds + NVDA/AMD social mindshare + Truflation CPI (SP-01, SP-04, CE-03)
    gpu_rows: list[list[Any]] = []
    g0 = epoch("2026-09-15T00:00:00Z")
    b200_yes = 0.48
    for h in range(1500):
        t_ms = g0 + h * HOUR
        b200_yes = max(0.06, min(0.94, round(b200_yes + rng.gauss(0.0002, 0.012), 4)))
        h100_yes = max(0.06, min(0.94, round(b200_yes * 0.92 + rng.gauss(0, 0.02), 4)))
        gpu_rows.append(
            [
                iso(t_ms),
                t_ms,
                "b200-rental-above-9usd",
                b200_yes,
                "h100-rental-above-3usd",
                h100_yes,
            ]
        )
    out["pm_gpu_b200_odds_hourly.csv"] = _write_csv(
        "pm_gpu_b200_odds_hourly.csv",
        [
            "hour_utc",
            "t_ms",
            "b200_market",
            "b200_yes_odds",
            "h100_market",
            "h100_yes_odds",
        ],
        gpu_rows,
    )

    ms_rows: list[list[Any]] = []
    for sym in ("NVDA", "AMD"):
        for h in range(1500):
            t_ms = g0 + h * HOUR
            ms_rows.append(
                [
                    iso(t_ms),
                    t_ms,
                    sym,
                    round(rng.gauss(0, 1.15), 3),
                    round(rng.uniform(35, 98), 1),
                ]
            )
    out["tech_mindshare_hype_hourly.csv"] = _write_csv(
        "tech_mindshare_hype_hourly.csv",
        ["hour_utc", "t_ms", "symbol", "mindshare_zscore", "google_trends_index"],
        ms_rows,
    )

    cpi_rows: list[list[Any]] = []
    c0 = epoch("2025-07-01T00:00:00Z")
    truf = 2.65
    official = 2.70
    for d in range(500):
        t_ms = c0 + d * 24 * HOUR
        truf = round(max(1.5, min(4.2, truf + rng.gauss(0, 0.03))), 3)
        is_rel = 1 if (d % 30 == 12) else 0
        if is_rel:
            official = round(truf + rng.gauss(0.05, 0.12), 2)
        cpi_rows.append(
            [
                iso(t_ms)[:10],
                t_ms,
                truf,
                official if is_rel else "",
                is_rel,
                iso(t_ms - 15 * 24 * HOUR)[:7],
            ]
        )
    out["macro_truflation_cpi_daily.csv"] = _write_csv(
        "macro_truflation_cpi_daily.csv",
        [
            "release_date",
            "t_ms",
            "truflation_yoy_pct",
            "official_cpi_yoy_pct",
            "is_cpi_release_day",
            "reference_month",
        ],
        cpi_rows,
    )

    # 12. Crypto forced liquidation cascades & OI-drop vs spot-CVD bounce log (CP-12)
    liq_rows: list[list[Any]] = []
    for sym, scale in (
        ("BTC", 18.0),
        ("ETH", 11.0),
        ("SOL", 6.5),
        ("HYPE", 4.0),
        ("DOGE", 3.5),
        ("SUI", 2.8),
    ):
        for h in range(0, 4320, 4):
            t_ms = oi_start + h * HOUR
            spike = rng.random() < 0.035
            long_liq_m = round(
                scale * (rng.uniform(3.2, 9.5) if spike else rng.uniform(0.05, 0.9)), 3
            )
            short_liq_m = round(
                scale * (rng.uniform(0.05, 0.7) if spike else rng.uniform(0.05, 0.85)),
                3,
            )
            oi_4h_pct = round(
                -rng.uniform(3.0, 9.5) if spike else rng.gauss(0.0, 1.1), 3
            )
            spot_cvd_z = round(
                rng.uniform(1.4, 3.6)
                if (spike and rng.random() < 0.65)
                else rng.gauss(0.0, 1.0),
                3,
            )
            fund_reset_bp = round(
                -rng.uniform(1.5, 6.0) if spike else rng.gauss(0.5, 0.8), 3
            )
            liq_rows.append(
                [
                    t_ms,
                    sym,
                    long_liq_m,
                    short_liq_m,
                    oi_4h_pct,
                    spot_cvd_z,
                    fund_reset_bp,
                ]
            )
    out["crypto_liquidation_cascades.csv"] = _write_csv(
        "crypto_liquidation_cascades.csv",
        [
            "t_ms",
            "symbol",
            "long_liq_usd_m",
            "short_liq_usd_m",
            "oi_4h_change_pct",
            "spot_cvd_rebound_z",
            "funding_8h_bp",
        ],
        liq_rows,
    )

    # 13. Stock perp US cash open/close session orderflow & CVD imbalance (SP-05)
    sp_flow_rows: list[list[Any]] = []
    for sym in ("NVDA", "TSLA", "AMD", "COIN"):
        for h in range(1800):
            t_ms = g0 + h * HOUR
            session = market_session(t_ms)
            vol_mult = (
                2.4
                if session == "us_open"
                else (1.7 if session == "us_close" else 0.55)
            )
            taker_cvd_z = round(
                rng.gauss(0.0, 1.15 * (1.2 if session != "overnight" else 0.7)), 3
            )
            oi_delta_pct = round(rng.gauss(0.0, 0.8 * vol_mult), 3)
            vol_z = round(rng.gauss(vol_mult - 1.0, 0.85), 3)
            sp_flow_rows.append(
                [iso(t_ms), t_ms, sym, session, taker_cvd_z, oi_delta_pct, vol_z]
            )
    out["stock_perp_orderflow_hourly.csv"] = _write_csv(
        "stock_perp_orderflow_hourly.csv",
        [
            "hour_utc",
            "t_ms",
            "symbol",
            "session_bucket",
            "taker_cvd_z",
            "oi_delta_1h_pct",
            "volume_spike_z",
        ],
        sp_flow_rows,
    )

    # 14. Stock perp, Gold perp, and Multi-Asset MM microstructure + Cross-Asset HFT lead-lag + LP regime logs
    # 14a. Stock perp MM spreads & toxic-flow markouts across US hours vs overnight (SP-07)
    sp_mm_rows: list[list[Any]] = []
    for sym, base_sp in (("NVDA", 2.2), ("TSLA", 3.1), ("AMD", 1.4)):
        for h in range(1800):
            t_ms = g0 + h * HOUR
            sess = market_session(t_ms)
            quoted_sp = round(
                base_sp
                * (1.0 if sess == "us_rth" else (1.8 if sess == "us_open" else 2.6))
                + rng.uniform(0, 0.8),
                2,
            )
            adv_30s = round(
                (2.9 if sess == "us_open" else (1.1 if sess == "us_rth" else 0.7))
                + rng.gauss(0, 0.9),
                2,
            )
            fill_rate = round(
                0.42 if sess == "us_rth" else (0.58 if sess == "us_open" else 0.16), 3
            )
            sp_mm_rows.append(
                [iso(t_ms), t_ms, sym, sess, quoted_sp, adv_30s, fill_rate]
            )
    out["stock_perp_mm_spreads.csv"] = _write_csv(
        "stock_perp_mm_spreads.csv",
        [
            "hour_utc",
            "t_ms",
            "symbol",
            "session",
            "quoted_spread_bp",
            "adverse_30s_bp",
            "maker_fill_prob",
        ],
        sp_mm_rows,
    )

    # 14b. Gold perp MM microstructure across Asia / London / COMEX-US sessions (CM-04)
    gmm_rows: list[list[Any]] = []
    for h in range(1800):
        t_ms = g0 + h * HOUR
        utc_hr = h % 24
        sess = (
            "comex_open"
            if utc_hr in (12, 13, 14)
            else ("london" if 7 <= utc_hr <= 11 else "asia_quiet")
        )
        sp_bp = round(
            (1.8 if sess == "comex_open" else (1.2 if sess == "london" else 0.9))
            + rng.uniform(0, 0.4),
            2,
        )
        toxic_bp = round(
            (2.4 if sess == "comex_open" else (0.9 if sess == "london" else 0.45))
            + rng.gauss(0, 0.55),
            2,
        )
        vol_k = round(
            rng.uniform(450, 2800) * (2.2 if sess == "comex_open" else 0.7), 1
        )
        gmm_rows.append([iso(t_ms), t_ms, "xyz:GOLD", sess, sp_bp, toxic_bp, vol_k])
    out["gold_perp_mm_microstructure.csv"] = _write_csv(
        "gold_perp_mm_microstructure.csv",
        [
            "hour_utc",
            "t_ms",
            "symbol",
            "session",
            "half_spread_bp",
            "adverse_60s_bp",
            "hourly_volume_kusd",
        ],
        gmm_rows,
    )

    # 14c. Multi-asset MM shared-inventory books across BTC, NVDA, GOLD (MA-07)
    mamm_rows: list[list[Any]] = []
    for sym, half_sp, tox in (
        ("BTC", 1.5, 1.1),
        ("xyz:NVDA", 2.4, 1.7),
        ("xyz:GOLD", 1.2, 0.7),
    ):
        for h in range(1200):
            t_ms = g0 + h * HOUR
            mamm_rows.append(
                [
                    iso(t_ms),
                    t_ms,
                    sym,
                    round(half_sp + rng.uniform(0, 0.7), 2),
                    round(tox + rng.gauss(0, 0.5), 2),
                    round(rng.gauss(0.2, 0.6), 3),
                    round(rng.uniform(20, 180), 1),
                ]
            )
    out["multi_asset_mm_books.csv"] = _write_csv(
        "multi_asset_mm_books.csv",
        [
            "hour_utc",
            "t_ms",
            "symbol",
            "half_spread_bp",
            "adverse_30s_bp",
            "corr_to_btc_24h",
            "top5_depth_kusd",
        ],
        mamm_rows,
    )

    # 14d. Cross-asset HFT lead-lag shocks: QQQ/NVDA impulse -> BTC/ETH/GOLD arrival delay & fill latency (MA-08)
    ll_rows: list[list[Any]] = []
    for i in range(600):
        t_ms = g0 + i * 2 * HOUR
        src = rng.choice(["QQQ", "NVDA", "SPY"])
        tgt = rng.choice(["BTC", "ETH", "xyz:GOLD"])
        imp_bp = round(rng.choice([-1, 1]) * rng.uniform(18, 65), 2)
        det_lat = rng.randint(15, 220)
        # Fast detection (<80ms) captures residual drift; slow detection (>120ms) gets picked off after price adjusts
        beta = -0.35 if tgt == "xyz:GOLD" else 0.55
        gross_5s = round(
            abs(imp_bp * beta) * (0.48 if det_lat <= 80 else -0.18) + rng.gauss(0, 3.5),
            2,
        )
        ll_rows.append(
            [
                f"ll_{i + 1:04d}",
                iso(t_ms),
                t_ms,
                src,
                tgt,
                imp_bp,
                det_lat,
                4.0,
                gross_5s,
            ]
        )
    out["multi_asset_leadlag_ticks.csv"] = _write_csv(
        "multi_asset_leadlag_ticks.csv",
        [
            "event_id",
            "event_utc",
            "t_ms",
            "leader_asset",
            "follower_asset",
            "leader_shock_bp",
            "arrival_plus_ack_ms",
            "taker_fee_bp",
            "follower_5s_capture_bp",
        ],
        ll_rows,
    )

    # 14e. LP bin-width regimes (LP-03), Delta-neutral LP hedge log (LP-04), LVR toxic days (LP-05), Multi-pool LP daily (LP-06)
    bw_rows: list[list[Any]] = []
    for pool in ("SOL-USDC", "ETH-USDC"):
        for width in (2, 5, 10, 20):
            for day in range(90):
                t_ms = g0 + day * 24 * HOUR
                vol = round(rng.uniform(0.015, 0.085), 4)
                hi_vol = vol > 0.045
                fee_usd = round(
                    (120.0 / (width**0.65)) * (1.4 if hi_vol else 0.9)
                    + rng.gauss(0, 5.0),
                    2,
                )
                il_usd = round(
                    -(
                        (38.0 if width <= 2 else (18.0 if width == 5 else 8.0))
                        * (vol / 0.03) ** 1.7
                    ),
                    2,
                )
                rebal = (
                    4
                    if (width == 2 and hi_vol)
                    else (2 if width <= 5 else (1 if hi_vol else 0))
                )
                gas_swap = round(rebal * 9.5, 2)
                bw_rows.append(
                    [
                        iso(t_ms)[:10],
                        t_ms,
                        pool,
                        width,
                        vol,
                        fee_usd,
                        il_usd,
                        rebal,
                        gas_swap,
                        round(fee_usd + il_usd - gas_swap, 2),
                    ]
                )
    out["lp_bin_width_regimes.csv"] = _write_csv(
        "lp_bin_width_regimes.csv",
        [
            "date",
            "t_ms",
            "pool",
            "range_width_pct",
            "realized_daily_vol",
            "gross_fee_usd",
            "il_usd",
            "rebalances",
            "rebalance_cost_usd",
            "net_pnl_usd",
        ],
        bw_rows,
    )

    lh_rows: list[list[Any]] = []
    for day in range(120):
        t_ms = g0 + day * 24 * HOUR
        for pool in ("SOL-USDC", "ETH-USDC"):
            lp_fee = round(rng.uniform(18, 55), 2)
            lp_il = round(-rng.uniform(5, 42), 2)
            hedge_err = round(-rng.uniform(1, 14), 2)
            fund_usd = round(rng.gauss(6.5, 12.0), 2)
            lh_rows.append(
                [
                    iso(t_ms)[:10],
                    t_ms,
                    pool,
                    lp_fee,
                    lp_il,
                    hedge_err,
                    fund_usd,
                    round(lp_fee + lp_il + hedge_err + fund_usd, 2),
                ]
            )
    out["lp_hedge_rebalance_log.csv"] = _write_csv(
        "lp_hedge_rebalance_log.csv",
        [
            "date",
            "t_ms",
            "pool",
            "lp_fee_usd",
            "unhedged_gamma_il_usd",
            "hedge_drift_cost_usd",
            "perp_funding_usd",
            "net_hedged_pnl_usd",
        ],
        lh_rows,
    )

    lvr_rows: list[list[Any]] = []
    for day in range(60):
        t_ms = g0 + day * 24 * HOUR
        toxic = day in (7, 14, 22, 31, 44, 52)
        cex_move = round(rng.uniform(7.5, 16.0) if toxic else rng.uniform(0.6, 3.2), 2)
        fee_apy = round(rng.uniform(140, 320) if toxic else rng.uniform(22, 58), 1)
        fees = round(rng.uniform(65, 140) if toxic else rng.uniform(14, 34), 2)
        lvr = round(-rng.uniform(220, 480) if toxic else -rng.uniform(6, 22), 2)
        lvr_rows.append(
            [
                iso(t_ms)[:10],
                t_ms,
                "SOL-USDC-DLMM",
                cex_move,
                fee_apy,
                fees,
                lvr,
                round(fees + lvr, 2),
            ]
        )
    out["lp_lvr_toxic_days.csv"] = _write_csv(
        "lp_lvr_toxic_days.csv",
        [
            "date",
            "t_ms",
            "pool",
            "cex_24h_abs_move_pct",
            "headline_fee_apy_pct",
            "earned_fees_usd",
            "arb_lvr_loss_usd",
            "net_lp_pnl_usd",
        ],
        lvr_rows,
    )

    mp_rows: list[list[Any]] = []
    for pool, f_mu, il_mu, vol_mu in (
        ("jupSOL-jitoSOL", 14.0, -1.2, 0.004),
        ("WBTC-ETH", 22.0, -9.5, 0.022),
        ("ETH-USDC", 34.0, -24.0, 0.036),
        ("SOL-USDC", 48.0, -44.0, 0.052),
    ):
        for day in range(90):
            t_ms = g0 + day * 24 * HOUR
            fees = round(max(1.0, rng.gauss(f_mu, f_mu * 0.25)), 2)
            il = round(min(0.0, rng.gauss(il_mu, abs(il_mu) * 0.45)), 2)
            oor = 1 if (abs(il) > fees * 1.4) else 0
            mp_rows.append(
                [
                    iso(t_ms)[:10],
                    t_ms,
                    pool,
                    round(vol_mu * rng.uniform(0.6, 1.9), 4),
                    fees,
                    il,
                    oor,
                    round(fees + il, 2),
                ]
            )
    out["lp_multi_pool_daily.csv"] = _write_csv(
        "lp_multi_pool_daily.csv",
        [
            "date",
            "t_ms",
            "pool",
            "pair_daily_vol",
            "fee_usd",
            "il_usd",
            "out_of_range_flag",
            "net_usd",
        ],
        mp_rows,
    )

    # 15. Raw per-fill trade logs for fill-forensics and parameter optimization (CP-06, SP-02, SP-12, MA-09)
    # 15a. Crypto funding squeeze raw fills (CP-06: 240 fills — tight 2% stops & DOGE slippage bleed)
    cf_rows: list[list[Any]] = []
    for i in range(240):
        t_ms = oi_start + i * 14 * HOUR
        sym = rng.choice(["BTC", "ETH", "SOL", "HYPE", "DOGE"])
        vol_reg = "high_vol" if (i % 4 == 0) else "normal_vol"
        exit_r = (
            "stop_loss_2pct"
            if (vol_reg == "high_vol" and rng.random() < 0.72)
            else ("time_exit_12h" if rng.random() < 0.75 else "take_profit")
        )
        hold_h = rng.randint(1, 5) if exit_r == "stop_loss_2pct" else 12
        slip = round((6.5 if sym == "DOGE" else 1.4) + rng.uniform(0, 1.5), 2)
        fee = round(rng.uniform(0.6, 1.2), 2)
        if exit_r == "stop_loss_2pct":
            gross = round(-rng.uniform(14.0, 26.0), 2)
        elif sym == "DOGE":
            gross = round(rng.gauss(-3.8, 12.0), 2)
        else:
            gross = round(rng.gauss(14.5, 16.0), 2)
        net = round(gross - fee - slip, 2)
        cf_rows.append(
            [
                f"cf_{i + 1:04d}",
                iso(t_ms),
                t_ms,
                sym,
                rng.choice(["long", "short"]),
                vol_reg,
                exit_r,
                hold_h,
                gross,
                fee,
                slip,
                net,
            ]
        )
    out["fills_crypto_funding_squeeze.csv"] = _write_csv(
        "fills_crypto_funding_squeeze.csv",
        [
            "fill_id",
            "entry_utc",
            "t_ms",
            "asset",
            "side",
            "vol_regime",
            "exit_reason",
            "hold_hours",
            "gross_pnl_usd",
            "fee_usd",
            "slippage_usd",
            "net_pnl_usd",
        ],
        cf_rows,
    )

    # 15b. NVDA + Gold cross-asset shock raw fills (SP-02: 200 fills — XAU stop-outs & fee drag vs HYPE/BTC/ETH winners)
    ng_rows: list[list[Any]] = []
    for i in range(200):
        t_ms = g0 + i * 16 * HOUR
        leg = ["BTC", "ETH", "SOL", "HYPE", "XAU"][i % 5]
        side = "short" if leg == "XAU" else "long"
        hit_sl = (leg == "XAU" and rng.random() < 0.42) or (
            leg != "XAU" and rng.random() < 0.14
        )
        exit_r = "stop_loss_4.5pct" if hit_sl else "time_exit_12h"
        fee = round(1.35 if leg == "XAU" else 0.75, 2)
        if leg == "XAU":
            gross = round(-rng.uniform(18, 46) if hit_sl else rng.gauss(5.0, 11.0), 2)
        elif leg == "HYPE":
            gross = round(-rng.uniform(15, 28) if hit_sl else rng.gauss(34.0, 18.0), 2)
        else:
            gross = round(-rng.uniform(12, 24) if hit_sl else rng.gauss(14.0, 14.0), 2)
        ng_rows.append(
            [
                f"ng_{i + 1:04d}",
                iso(t_ms),
                t_ms,
                leg,
                side,
                exit_r,
                4 if hit_sl else 12,
                gross,
                fee,
                round(gross - fee, 2),
            ]
        )
    out["fills_nvda_gold_shock.csv"] = _write_csv(
        "fills_nvda_gold_shock.csv",
        [
            "fill_id",
            "entry_utc",
            "t_ms",
            "asset",
            "side",
            "exit_reason",
            "hold_hours",
            "gross_pnl_usd",
            "fee_usd",
            "net_pnl_usd",
        ],
        ng_rows,
    )

    # 15c. Stock perp TA breakout raw fills (SP-12: 180 fills — overnight false breakouts & high slippage vs US RTH winners)
    st_rows: list[list[Any]] = []
    day = -1
    for i in range(180):
        if i % 3 == 0:
            day += 1
            while market_session(g0 + day * 24 * HOUR + 15 * HOUR) != "us_rth":
                day += 1
        sym = rng.choice(["NVDA", "TSLA", "AMD", "COIN", "AAPL", "MSFT"])
        # Keep the scenario cohort balanced without claiming RTH on weekends.
        target = "overnight" if i % 3 == 0 else "us_rth"
        t_ms = (
            g0
            + day * 24 * HOUR
            + (7 if i % 3 == 0 else 15 if i % 3 == 1 else 16) * HOUR
        )
        sess = market_session(t_ms)
        require(sess == target, "Bad simulated session")
        hit_sl = (sess == "overnight" and rng.random() < 0.65) or (
            sess == "us_rth" and rng.random() < 0.22
        )
        exit_r = "tight_stop_1.5pct" if hit_sl else "time_exit_24h"
        slip = round((5.8 if sess == "overnight" else 1.3) + rng.uniform(0, 1.0), 2)
        fee = 0.90
        gross = round(
            -rng.uniform(14, 24)
            if hit_sl
            else (rng.gauss(22.0, 15.0) if sess == "us_rth" else rng.gauss(-2.0, 10.0)),
            2,
        )
        st_rows.append(
            [
                f"st_{i + 1:04d}",
                iso(t_ms),
                t_ms,
                sym,
                sess,
                exit_r,
                3 if hit_sl else 24,
                gross,
                fee,
                slip,
                round(gross - fee - slip, 2),
            ]
        )
    out["fills_stock_perp_ta.csv"] = _write_csv(
        "fills_stock_perp_ta.csv",
        [
            "fill_id",
            "entry_utc",
            "t_ms",
            "asset",
            "session",
            "exit_reason",
            "hold_hours",
            "gross_pnl_usd",
            "fee_usd",
            "slippage_usd",
            "net_pnl_usd",
        ],
        st_rows,
    )

    # 15d. Multi-asset L/S raw fills (MA-09: 260 fills — CL oil whipsaws & excess net long exposure in selloffs)
    ma_rows: list[list[Any]] = []
    for i in range(260):
        t_ms = g0 + i * 12 * HOUR
        leg = rng.choice(["BTC", "ETH", "NVDA", "GOLD", "CL", "JPY"])
        side = "short" if leg in ("GOLD", "JPY") and rng.random() < 0.6 else "long"
        selloff = i % 9 == 0
        exit_r = (
            "drawdown_stop"
            if (leg == "CL" or (selloff and side == "long"))
            else "rebalance_24h"
        )
        fee = round(rng.uniform(0.7, 1.4), 2)
        if leg == "CL":
            gross = round(rng.gauss(-11.5, 16.0), 2)
        elif selloff and leg in ("BTC", "ETH", "NVDA"):
            gross = round(-rng.uniform(22.0, 48.0), 2)
        else:
            gross = round(rng.gauss(12.0, 13.0), 2)
        ma_rows.append(
            [
                f"ma_{i + 1:04d}",
                iso(t_ms),
                t_ms,
                leg,
                side,
                "risk_off" if selloff else "normal",
                exit_r,
                gross,
                fee,
                round(gross - fee, 2),
            ]
        )
    out["fills_multi_asset_ls.csv"] = _write_csv(
        "fills_multi_asset_ls.csv",
        [
            "fill_id",
            "entry_utc",
            "t_ms",
            "asset",
            "side",
            "regime",
            "exit_reason",
            "gross_pnl_usd",
            "fee_usd",
            "net_pnl_usd",
        ],
        ma_rows,
    )

    return out


def build_all_raw_tables(destination: Path) -> dict[str, int]:
    global RAW_DIR
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=False)
    RAW_DIR = destination
    counts: dict[str, int] = {}
    counts.update(_gen_pm_btc_5m())
    counts.update(_gen_pm_count_and_markouts())
    counts.update(_gen_pm_misc())
    counts.update(_gen_hft_acct_lp_and_infra())
    counts.update(_gen_dee_flagship_and_wins())
    return counts


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    c = build_all_raw_tables(parser.parse_args().destination)
    print(f"Generated {len(c)} raw tables, total rows: {sum(c.values())}")
    for k, v in sorted(c.items()):
        print(f"  {k:32s} {v:6d} rows")
