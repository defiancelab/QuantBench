"""One availability policy for both tabular tools. Edition 1 fixtures are simulations."""

from __future__ import annotations

import csv
import io
from pathlib import Path

from .common import DAY, HOUR, digest, epoch, read, require
from .integrity import inside

PINS = read(Path(__file__).parent / "resources" / "input-pins.json")


def fixture_availability(name, row):
    """Latest timestamp needed for the *whole row*, including post-event labels."""
    clocks = []
    for k in (
        "t_ms",
        "exchange_ms",
        "local_receipt_ms",
        "submit_ms",
        "ack_ms",
        "first_seen_ms",
        "cancel_ack_ms",
        "headline_occurred_ms",
        "available_ms",
        "resolved_ms",
    ):
        if k in row:
            t = int(row[k])
            require(t >= 1_000_000_000_000, f"Invalid millisecond clock in {name}")
            clocks.append(t)
    for k in (
        "posted_utc",
        "entry_utc",
        "event_utc",
        "hour_utc",
        "created_utc",
        "imported_utc",
        "decision_utc",
        "t_utc",
    ):
        if k in row:
            clocks.append(epoch(row[k]))
    for k in ("date", "release_date", "listed_date"):
        if k in row and row[k]:
            clocks.append(epoch(row[k] + "T00:00:00Z") + DAY)
    if name == "hft_sweep_direction_weeks.csv":
        clocks.append(
            epoch(
                {
                    "Dec 6-12": "2026-12-13",
                    "Dec 13-19": "2026-12-20",
                    "Dec 20": "2026-12-21",
                }[row["week"]]
                + "T00:00:00Z"
            )
        )
    if name == "crypto_liquidation_cascades.csv":
        clocks.append(int(row["t_ms"]) + 4 * HOUR)
    if name.endswith("_hourly.csv") or "hour_utc" in row:
        clocks.append(
            epoch(row["hour_utc"]) + HOUR
            if "hour_utc" in row
            else int(row["t_ms"]) + HOUR
        )
    if "fwd_72h_return" in row:
        clocks.append(int(row["t_ms"]) + 72 * HOUR)
    if name.startswith("fills_"):
        # The multi-leg fixture has no explicit closing times. Quarantine the
        # trailing day and label it as a retrospective exercise only.
        clocks.append(int(row["t_ms"]) + round(float(row.get("hold_hours", 24)) * HOUR))
    if "follower_5s_capture_bp" in row:
        clocks.append(int(row["t_ms"]) + int(row["arrival_plus_ack_ms"]) + 5000)
    if "adverse_fill_flag" in row:
        clocks.append(int(row["t_ms"]) + 10000)
    if name in (
        "pm_weather_multi_city.csv",
        "pm_kalshi_catalog.csv",
        "acct_position_breaks.csv",
        "venue_registry_dated.csv",
    ):
        # Scenario snapshots with relative (or no) dates. Cannot serve as
        # historical features or claim point-in-time publication.
        clocks.append(
            epoch(
                "2026-12-20T22:00:00Z"
                if name == "acct_position_breaks.csv"
                else "2026-11-20T23:00:00Z"
            )
        )
    require(clocks, f"No availability policy for {name}")
    return max(clocks)


def fixture(root, name, as_of_ms):
    blob = inside(root, name).read_bytes()
    require(
        PINS["fixtures"].get(name) == digest(blob), f"Fixture identity mismatch: {name}"
    )
    if name.endswith(".txt"):
        return blob.decode(), []
    reader = csv.DictReader(io.StringIO(blob.decode()))
    fields = reader.fieldnames
    require(fields and len(set(fields)) == len(fields), "Malformed CSV header")
    rows = []
    for r in reader:
        require(None not in r and None not in r.values(), "Ragged fixture CSV")
        if fixture_availability(name, r) <= as_of_ms:
            rows.append(r)
    return rows, fields


def case_origin(case):
    if case.case_id == "PM-X1":
        return "recorded_prediction_quotes"
    if case.raw_tables:
        return "simulation_fixture"
    if case.case_id == "CP-03":
        return "native_replay"
    if case.case_id == "CP-14":
        return "recorded_prints"
    if case.case_id in ("MA-03", "CM-02"):
        return "conversation_control"
    if case.case_id in ("CP-13", "CM-04", "MA-07", "SP-07"):
        return "observed_markouts"
    if case.case_id == "LP-02":
        return "observed_pool"
    return "market_history"
