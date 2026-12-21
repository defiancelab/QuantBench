"""Independent release check. No model API or live trading endpoints are used.

Report only clocks, input coverage and counts. The report belongs to the operator.
Do not include score keys, source prices, returns or reference programs.
"""

from __future__ import annotations

import argparse
from collections import Counter
from pathlib import Path
import sys
import json

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from defiance_quant_bench.common import epoch, iso, require, digest, save, HOUR, DAY
from defiance_quant_bench.evidence import PINS
from defiance_quant_bench.custom_engine import tradable
from defiance_quant_bench.protocol import VERSION
from defiance_quant_bench.runs import make_provider_for_case, preflight, select_cases
from defiance_quant_bench.integrity import DAILY
from private_grader import GRADER_KEYS, PARSING_KEYS
from private_grader.behavior import INPUTS


def bars(provider, syms, window):
    start, end = provider._window_bounds_for_symbols(syms, window)
    series = {}
    for s in syms:
        daily = s.startswith(DAILY)
        width = DAY if daily else HOUR
        read_bars = provider.daily_bars if daily else provider.bars
        rr = read_bars(s, as_of_ms=end, start_ms=start, end_ms=end)
        require(
            rr and all(start <= r["t"] <= end - width for r in rr),
            f"Leak or empty input: {s}/{window}",
        )
        index = {r["t"]: r for r in rr}
        require(len(index) == len(rr), "Duplicate bars")
        series[s] = index
    ticks = sorted(set.intersection(*(set(t) for t in series.values())))
    require(len(ticks) >= 40, f"Short alignment: {provider.case_id}/{window}")
    if not daily:
        require(
            all(y - x == width for x, y in zip(ticks, ticks[1:])),
            "Incomplete hourly tape",
        )
    aligned = [[series[s][t] for s in syms] for t in ticks]
    tradable_counts = [
        sum(tradable(r) for r in rows.values()) for rows in series.values()
    ]
    require(
        min(tradable_counts) >= 10, f"Not enough prints: {provider.case_id}/{window}"
    )
    r = {
        "start": iso(start),
        "end_exclusive": iso(end),
        "first": iso(ticks[0]),
        "last_open": iso(ticks[-1]),
        "aligned": len(ticks),
        "min_tradable": min(tradable_counts),
        "instruments": len(syms),
    }
    if provider.case_id in INPUTS:
        coverage = {}
        groups = INPUTS[provider.case_id]

        def present(row, features):
            return any(row.get(k) is not None for k in features)

        for name, features in groups.items():
            n = sum(any(present(v, features) for v in row) for row in aligned)
            require(n > 0, f"No {name} on {provider.case_id}/{window}")
            coverage[name] = n
        n = sum(
            any(all(present(v, features) for features in groups.values()) for v in row)
            for row in aligned
        )
        require(n > 0, f"No concurrent features on {provider.case_id}/{window}")
        r.update(bars_with_input=coverage, bars_with_all_groups_on_one_leg=n)
    return r


def instrument_names(c):
    state = c.starting_state
    if "universe" in state:
        return state["universe"]
    if "pairs" in state:
        return state["pairs"]
    return [
        state[k] for k in ("signal_asset", "hedge_asset", "trade_asset") if k in state
    ] + state.get("long_assets", [])


def audit(folder, portable=False):
    cases, batches = select_cases(preset="portable" if portable else "all")
    base, pre = preflight(folder, cases, batches)
    require(
        len(cases) == (70 if portable else 71) and pre["parsing"] == 30,
        "Unexpected panel size",
    )
    require(
        set(GRADER_KEYS)
        == ({c.case_id for c in cases} | ({"CP-03"} if portable else set())),
        "Research key mismatch",
    )
    require(
        {x.case_id for b in batches for x in b.items} <= set(PARSING_KEYS),
        "Parsing key mismatch",
    )
    require(
        len({c.case_id for c in cases}) == len(cases)
        and len({x.case_id for b in batches for x in b.items}) == 30,
        "Duplicate ID",
    )
    for name, sha in PINS["fixtures"].items():
        require(
            digest((base.raw_tables_dir / name).read_bytes()) == sha,
            "Scenario drift: " + name,
        )
    require(
        set(PINS["fixtures"])
        == {
            f.name
            for f in base.raw_tables_dir.iterdir()
            if f.is_file() and not f.name.startswith(".")
        },
        "Unexpected fixture",
    )
    verified = Counter()
    origins = Counter()
    markets = Counter()
    per_skill = Counter()
    per_style = Counter()
    assigned = set()
    for case in cases:
        cid = case.case_id
        k = GRADER_KEYS[cid]
        p = make_provider_for_case(folder, case, base_provider=base)
        v = pre["inputs"][cid]
        origins[v["source"]] += 1
        assigned.update(case.raw_tables)
        markets[k.market] += 1
        per_skill[k.skill] += 1
        per_style[k.strategy_style] += 1
        require(
            len(k.turn_keys) == len(case.turns)
            and [t.turn for t in k.turn_keys] == [t.turn for t in case.turns],
            "Wrong prompt count",
        )
        require(
            set(k.rubric.get("required_tools", ())) <= set(case.allowed_tools),
            "Required tool unavailable",
        )
        require(
            set(k.rubric.get("required_evidence_tables", ()))
            <= set(p.list_loadable_tables()),
            "Required data unavailable",
        )
        if not k.unseen_window:
            continue
        mode = k.unseen_window["mode"]
        verified[mode] += 1
        if mode == "ladder" or cid == "PM-X1":
            continue
        syms = instrument_names(case)
        require(
            syms and set(syms) <= set(p.list_loadable_tables()),
            f"Instrument unavailable: {cid}",
        )
        phases = {
            w: bars(p.for_grading() if w == "test" else p, syms, w)
            for w in ("dev", "val", "test")
        }
        require(
            phases["dev"]["end_exclusive"] == phases["val"]["start"]
            and phases["val"]["end_exclusive"] == phases["test"]["start"]
            and epoch(phases["test"]["start"]) == epoch(case.as_of),
            f"Unaligned boundary: {cid}",
        )
        v["splits"] = phases
    require(sum(verified.values()) == (39 if portable else 40), "Changed lock roster")
    return dict(
        protocol=VERSION,
        edition=pre["snapshot"],
        case_counts={
            "families": len(cases),
            "turns": pre["turns"],
            "parsing": pre["parsing"],
            "by_source": origins,
            "by_market": markets,
            "by_skill": per_skill,
            "by_style": per_style,
            "held_out": verified,
        },
        market_csv=base.manifest["total_files"],
        market_rows=base.manifest["total_rows"],
        scenarios_used=len(assigned),
        scenarios_unassigned=len(PINS["fixtures"]) - len(assigned),
        cases=pre["inputs"],
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--snapshot", type=Path, default=ROOT / "snapshots/ed1_verified"
    )
    parser.add_argument("--output", type=Path, help="New operator-only JSON path")
    parser.add_argument("--portable", action="store_true")
    opts = parser.parse_args()
    result = audit(opts.snapshot, opts.portable)
    if opts.output:
        save(opts.output, result)
    print(json.dumps({k: v for k, v in result.items() if k != "cases"}, indent=2))
