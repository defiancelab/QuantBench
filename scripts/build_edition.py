"""Build a new verified edition from read-only captures. Does not edit the source.

Run with PYTHONPATH=. See docs/INTEGRITY.md for input layout. No upstream access.
"""

import argparse
import json
import tempfile
from pathlib import Path

import pyarrow.parquet as pq

from defiance_quant_bench.common import (
    DAY,
    HOUR,
    digest,
    epoch,
    fingerprint,
    read,
    require,
    save,
)
from defiance_quant_bench.data import csv_bytes, rows_in
from defiance_quant_bench.integrity import (
    EDITION,
    LONG_FIELDS,
    OI_FIELDS,
    PRINT_FIELDS,
    PROVIDERS,
    ROUND_FIELDS,
    check_edition,
    identity,
    inside,
)


def produce(original, captures, archive, dest):
    from supplemental import MICRO, pack_lp, pack_markouts
    from defiance_quant_bench.integrity import BAR_FIELDS

    require(not dest.exists(), "Refusing to overwrite a frozen edition")
    m = read(original / "manifest.json")
    require(
        m["snapshot"] == "ed1_big" and not m["errors"],
        "Expected a complete legacy capture",
    )
    require(
        set(m["sources"])
        == {
            k
            for k in PROVIDERS
            if not k.startswith(("hlprints_", "hl_oi.", "hlmicro_", "lp_"))
        },
        "Original feed inventory changed",
    )
    require(
        sum(s["rows"] for s in m["sources"].values()) == m["total_rows"],
        "Bad original row total",
    )
    # Older collector appended eq20 and fx, but didn't recompute these two fields.
    legacy = {
        k: v for k, v in m["sources"].items() if not k.startswith(("eq20_", "fx_"))
    }
    require(
        (m["content_id"], m["total_files"])
        in [(fingerprint(s), len(s)) for s in (legacy, m["sources"])],
        "Unexpected original identity",
    )
    out_meta = {}
    inputs = {}
    quarantine = {}
    split, end = m["in_sample_as_of_ms"], m["cutoff_ms"]
    dest.parent.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        target = Path(tmp) / EDITION
        target.mkdir()

        def put(name, blob):
            (target / name).write_bytes(blob)
            out_meta[name] = dict(
                source=PROVIDERS[name],
                sha256=digest(blob),
                bytes=len(blob),
                rows=len(blob.splitlines()) - 1,
            )

        def capture(folder, name):
            f = folder / name
            inputs[name] = digest(f.read_bytes())
            return f

        for name, meta in sorted(m["sources"].items()):
            original_blob = inside(original, name).read_bytes()
            require(
                digest(original_blob) == meta["sha256"]
                and len(original_blob.splitlines()) - 1 == meta["rows"],
                f"Bad original input {name}",
            )
            blob = original_blob
            if name.startswith("tape_"):
                blob = capture(captures, name).read_bytes()
            elif name.startswith("rounds_"):
                prefix = rows_in(capture(captures, name).read_bytes(), ROUND_FIELDS)
                require(
                    all(int(x["resolved_ms"] or 0) <= split for x in prefix),
                    "Round label after cutoff",
                )
                blob = csv_bytes(
                    ROUND_FIELDS,
                    [r.values() for r in prefix + rows_in(original_blob, ROUND_FIELDS)],
                )
            elif name.startswith(("eq20_", "fx_")):
                base = rows_in(blob, LONG_FIELDS)
                if int(base[0]["date"][:4]) in (2006, 2016):
                    base = (
                        rows_in(capture(captures, name).read_bytes(), LONG_FIELDS)
                        + base
                    )
                if name.startswith("fx_"):
                    quarantine[name] = 0
                    for r in base:
                        r["volume"] = ""
                        o, h, l, c = (
                            float(r[k]) for k in ("open", "high", "low", "close")
                        )
                        if not (0 < l <= min(o, c) <= max(o, c) <= h):
                            r["high"] = r["low"] = ""
                            quarantine[name] += 1
                blob = csv_bytes(LONG_FIELDS, [r.values() for r in base])
            put(name, blob)

        oi = []
        for symbol in ("BTC", "SOL", "ETH", "HYPE"):
            f = capture(archive, f"hyperliquid-oi/{symbol}/1h/year=2026.parquet")
            rows = pq.ParquetFile(f).read().to_pylist()
            oi.extend(
                (r["open_ms"], symbol, r["oi_close"], r["oi_usd_close"], r["samples"])
                for r in rows
                if end - 180 * DAY <= r["open_ms"] < end
            )
        put("hl_oi.csv", csv_bytes(OI_FIELDS, sorted(oi)))
        # Two disjoint half hours (UTC). Keep native receipt and match clocks.
        day = "2026-12-18"
        start = epoch(day + "T00:00:00Z")
        for sym in ("BTC", "ETH", "SOL"):
            path = capture(archive, f"trades-raw/hyperliquid/{sym}/date={day}.parquet")
            output = []
            for hour in (0, 15):
                lo = start + hour * HOUR
                rows = pq.read_table(
                    path, filters=[("ts_ms", ">=", lo), ("ts_ms", "<", lo + HOUR // 2)]
                ).to_pylist()
                for r in rows:
                    output.append(
                        [
                            r["ts_ms"],
                            r["available_ms"],
                            r["trade_id"],
                            r["price"],
                            r["qty"],
                            int(r["is_buyer_maker"]),
                        ]
                    )
            put(f"hlprints_{sym}.csv", csv_bytes(PRINT_FIELDS, output))
        for sym in MICRO:
            put(f"hlmicro_{sym}.csv", pack_markouts(capture, archive, sym))
        put(
            "lp_JUP_SOL.csv",
            pack_lp(
                capture,
                archive,
                end,
                {
                    "perp_SOL.csv": rows_in(
                        (target / "perp_SOL.csv").read_bytes(), BAR_FIELDS
                    )
                },
            ),
        )
        audited = dict(
            snapshot=EDITION,
            version=2,
            cutoff=m["cutoff"],
            cutoff_ms=end,
            in_sample_as_of=m["in_sample_as_of"],
            in_sample_as_of_ms=split,
            sealed_test_days=30,
            total_files=len(out_meta),
            total_rows=sum(v["rows"] for v in out_meta.values()),
            sources=out_meta,
            errors=[],
            provenance=dict(
                original_manifest_sha256=digest(
                    (original / "manifest.json").read_bytes()
                ),
                supplemental_inputs=inputs,
                quarantined_fx_ranges=quarantine,
            ),
        )
        audited["content_id"] = identity(audited)
        save(target / "manifest.json", audited)
        check_edition(target)
        target.rename(dest)
    print(
        json.dumps(
            {k: v for k, v in audited.items() if k not in ("sources", "provenance")},
            indent=2,
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("original", "public_captures", "archive", "destination"):
        parser.add_argument(key, type=Path)
    args = parser.parse_args()
    produce(args.original, args.public_captures, args.archive, args.destination)
